/* Aurora Fusion Linux Desktop Launcher (ADR-017).
 * Spawns the paired Aurora Web binary on 127.0.0.1:0, reads its exact bound port
 * from stderr ("Aurora listening on http://127.0.0.1:<port>"), opens a hardened
 * WebKit2GTK 4.1 window restricted strictly to that single origin, and terminates
 * the child server cleanly on exit.
 */

#include "aurora_fusion.h"
#include "aurora_replay_generated.h"

#include <errno.h>
#include <limits.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

static volatile sig_atomic_t g_child_pid = -1;

static void forward_signal(int sig) {
    pid_t cp = (pid_t)g_child_pid;
    if (cp > 0) {
        (void)kill(cp, SIGTERM);
    }
    _exit(128 + sig);
}

static int find_sibling_web_bin(char *out, size_t cap) {
    char self_path[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", self_path, sizeof(self_path) - 1);
    if (n <= 0) return -1;
    self_path[n] = '\0';
    const char *suffix = "-desktop";
    size_t slen = strlen(self_path);
    size_t xlen = strlen(suffix);
    if (slen <= xlen || strcmp(self_path + slen - xlen, suffix) != 0) {
        return -1;
    }
    size_t base_len = slen - xlen;
    if (base_len + 1 > cap) return -1;
    memcpy(out, self_path, base_len);
    out[base_len] = '\0';
    return 0;
}

/* Creates dir if needed with the given mode and requires it to be a real directory owned by us. */
static int ensure_owned_dir(const char *path, mode_t mode) {
    struct stat st;
    if (mkdir(path, mode) != 0 && errno != EEXIST) return -1;
    if (lstat(path, &st) != 0 || !S_ISDIR(st.st_mode)) return -1;
    if (st.st_uid != getuid()) return -1;
    return 0;
}

/* Replay session root: $XDG_STATE_HOME/aurora/replay, else $HOME/.local/state/aurora/replay. Returns 0 on success. */
static int replay_session_root(char *out, size_t cap) {
    const char *state = getenv("XDG_STATE_HOME");
    const char *home = getenv("HOME");
    char base[PATH_MAX];
    if (state && state[0] == '/') {
        snprintf(base, sizeof(base), "%s", state);
    } else if (home && home[0] == '/') {
        snprintf(base, sizeof(base), "%s/.local/state", home);
    } else {
        return -1;
    }
    char aurora_dir[PATH_MAX], replay_dir[PATH_MAX];
    snprintf(aurora_dir, sizeof(aurora_dir), "%s/aurora", base);
    snprintf(replay_dir, sizeof(replay_dir), "%s/replay", aurora_dir);
    if (ensure_owned_dir(base, 0755) != 0) return -1;
    if (ensure_owned_dir(aurora_dir, 0755) != 0) return -1;
    if (ensure_owned_dir(replay_dir, 0700) != 0) return -1;
    struct stat rst;
    if (lstat(replay_dir, &rst) != 0 || (rst.st_mode & 077) != 0) return -1;   /* recordings: owner only */
    if (strlen(replay_dir) + 1 > cap) return -1;
    memcpy(out, replay_dir, strlen(replay_dir) + 1);
    return 0;
}

int main(void) {
    char web_bin[PATH_MAX];
    if (find_sibling_web_bin(web_bin, sizeof(web_bin)) != 0) {
        fprintf(stderr, "[aurora:fusion] error: could not locate paired web binary\n");
        return 1;
    }

    int pipefd[2];
    if (pipe(pipefd) != 0) {
        perror("pipe");
        return 1;
    }

    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        close(pipefd[0]);
        close(pipefd[1]);
        return 1;
    }
    if (pid == 0) {
        /* Ensure backend terminates automatically if desktop shell dies unexpectedly. */
        (void)prctl(PR_SET_PDEATHSIG, SIGTERM);
        if (getppid() == 1) {
            _exit(0);
        }
        close(pipefd[0]);
        dup2(pipefd[1], STDERR_FILENO);
        close(pipefd[1]);
        /* chdir into "<exe-dir>/<base>-assets" so relative "public" resolves identically
         * for both openat static serving and Landlock FS confinement. */
        char assets_dir[PATH_MAX];
        int aw = snprintf(assets_dir, sizeof(assets_dir), "%s-assets", web_bin);
        if (aw > 0 && (size_t)aw < sizeof(assets_dir)) {
            if (chdir(assets_dir) != 0) {
                fprintf(stderr, "[aurora:fusion] warning: chdir(%s) failed: %s\n", assets_dir, strerror(errno));
            }
        }
        setenv("AURORA_HOST", "127.0.0.1", 1);
        setenv("AURORA_PORT", "0", 1);
        char *argv[] = { web_bin, NULL };
        execv(web_bin, argv);
        _exit(127);
    }

    g_child_pid = (sig_atomic_t)pid;
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = forward_signal;
    sigemptyset(&sa.sa_mask);
    (void)sigaction(SIGTERM, &sa, NULL);
    (void)sigaction(SIGINT, &sa, NULL);

    close(pipefd[1]);
    FILE *fp = fdopen(pipefd[0], "r");
    if (!fp) {
        kill(pid, SIGTERM);
        waitpid(pid, NULL, 0);
        return 1;
    }

    char line[512];
    int port = 0;
    while (fgets(line, sizeof(line), fp) != NULL) {
        const char *marker = "http://127.0.0.1:";
        char *p = strstr(line, marker);
        if (p) {
            port = atoi(p + strlen(marker));
            if (port > 0 && port <= 65535) {
                break;
            }
        }
        fprintf(stderr, "%s", line);
    }
    fclose(fp);

    if (port <= 0) {
        fprintf(stderr, "[aurora:fusion] error: backend server did not report a listening port\n");
        kill(pid, SIGTERM);
        waitpid(pid, NULL, 0);
        return 1;
    }

    char origin[128];
    char start_url[128];
    snprintf(origin, sizeof(origin), "http://127.0.0.1:%d", port);
    snprintf(start_url, sizeof(start_url), "http://127.0.0.1:%d/", port);
    const char *origins[] = { origin };

    /* Window title, size and capability list come from [fusion] in aurora.toml (generated header). */
    AuroraFusionConfig cfg = {
        .title = AURORA_GEN_TITLE,
        .start_url = start_url,
        .width = AURORA_GEN_WIDTH,
        .height = AURORA_GEN_HEIGHT,
        .resizable = AURORA_GEN_RESIZABLE,
        .dev_mode = 0,
        .allow_clipboard = 0,
        .allow_notifications = 0,
        .allowed_origins = origins,
        .allowed_origin_count = 1,
        .allowed_capabilities = aurora_gen_caps,
        .allowed_capability_count = AURORA_GEN_CAP_COUNT,
    };

    /* Replay (ADR-020): compiled in always, active only when aurora.toml enables it. A missing or unsafe
     * session root turns Replay off for this run and is reported; the application still starts. */
    AuroraReplayConfig replay = aurora_replay_gen;
    char replay_root[PATH_MAX];
    int32_t rc;
    if (replay.enabled && replay_session_root(replay_root, sizeof(replay_root)) == 0) {
        replay.session_root = replay_root;
        rc = aurora_fusion_run_recording(&cfg, NULL, &replay);
    } else {
        if (replay.enabled) {
            fprintf(stderr, "[aurora:replay] disabled for this run: no private session directory available\n");
        }
        rc = aurora_fusion_run_recording(&cfg, NULL, NULL);
    }
    kill(pid, SIGTERM);
    waitpid(pid, NULL, 0);
    return rc == AURORA_FUSION_OK ? 0 : 1;
}
