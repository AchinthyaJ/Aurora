/* Aurora Replay Phase 3 native recording core (ADR-020). See aurora_replay_ui.h. */
#include "aurora_replay_ui.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define EVENT_KIND_MAX 32u
#define EVENT_DETAIL_MAX 200u
#define EVENT_LINE_MAX 512u
#define SESSION_FILE "events.jsonl"

static double now_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return 0.0;
    }
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1000000.0;
}

static int valid_kind(const char *s) {
    size_t n = 0;
    if (!s) return 0;
    for (; s[n]; n++) {
        char c = s[n];
        if (!((c >= 'a' && c <= 'z') || c == '_')) return 0;
    }
    return n >= 1 && n <= EVENT_KIND_MAX;
}

static int valid_status(const char *s) {
    static const char *const ok[] = {"STARTED", "COMPLETED", "FAILED", "TIMED_OUT", "INTERRUPTED", "UNKNOWN"};
    for (size_t i = 0; i < sizeof(ok) / sizeof(ok[0]); i++) {
        if (s && strcmp(s, ok[i]) == 0) return 1;
    }
    return 0;
}

/* Keeps printable ASCII, drops quotes, backslashes and control bytes, so the line is valid JSON. */
static void sanitise_detail(const char *in, char *out, size_t cap) {
    size_t o = 0;
    for (size_t i = 0; in && in[i] && o + 1 < cap && i < EVENT_DETAIL_MAX; i++) {
        unsigned char c = (unsigned char)in[i];
        if (c < 0x20 || c > 0x7e || c == '"' || c == '\\') {
            c = ' ';
        }
        out[o++] = (char)c;
    }
    out[o] = '\0';
}

static int safe_root(const char *root) {
    struct stat st;
    if (!root || root[0] != '/') return 0;
    if (lstat(root, &st) != 0 || !S_ISDIR(st.st_mode)) return 0;
    if (st.st_uid != getuid()) return 0;
    return (st.st_mode & 077) == 0;   /* owner-only */
}

int32_t aurora_replay_match(const AuroraReplayConfig *cfg, uint32_t keyval, uint32_t state, int32_t *action) {
    if (!cfg || !action) return AURORA_REPLAY_ERR_INVALID_ARG;
    *action = AURORA_REPLAY_ACTION_NONE;
    if (!cfg->enabled) return AURORA_REPLAY_OK;
    uint32_t held = state & cfg->relevant_mods;
    if (keyval == cfg->debug_keyval && held == cfg->debug_mods) {
        *action = AURORA_REPLAY_ACTION_TOGGLE;
    } else if (keyval == cfg->shot_keyval && held == cfg->shot_mods) {
        *action = AURORA_REPLAY_ACTION_SHOT;
    }
    return AURORA_REPLAY_OK;
}

int32_t aurora_replay_session_open(const AuroraReplayConfig *cfg, AuroraReplaySession *s) {
    if (!cfg || !s || !cfg->enabled) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (s->recording) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (!safe_root(cfg->session_root)) return AURORA_REPLAY_ERR_REFUSED;

    char tmpl[512];
    int n = snprintf(tmpl, sizeof(tmpl), "%s/aurora-rec-XXXXXX", cfg->session_root);
    if (n <= 0 || (size_t)n >= sizeof(tmpl)) return AURORA_REPLAY_ERR_LIMIT;
    if (!mkdtemp(tmpl)) return AURORA_REPLAY_ERR_IO;          /* mkdtemp creates the directory 0700 */

    char events_path[600];
    snprintf(events_path, sizeof(events_path), "%s/%s", tmpl, SESSION_FILE);
    int fd = open(events_path, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (fd < 0) {
        rmdir(tmpl);
        return AURORA_REPLAY_ERR_IO;
    }
    close(fd);

    memset(s, 0, sizeof(*s));
    strncpy(s->dir, tmpl, sizeof(s->dir) - 1);
    s->recording = 1;
    s->started_ms = now_ms();
    return AURORA_REPLAY_OK;
}

int32_t aurora_replay_event(AuroraReplaySession *s, const char *kind, const char *status, const char *detail) {
    if (!s || !s->recording || !valid_kind(kind) || !valid_status(status)) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (s->events >= AURORA_REPLAY_MAX_EVENTS) {
        s->dropped_events++;
        return AURORA_REPLAY_ERR_LIMIT;
    }
    char safe[EVENT_DETAIL_MAX + 1];
    sanitise_detail(detail, safe, sizeof(safe));
    double t = (now_ms() - s->started_ms) / 1000.0;
    if (t < 0.0) t = 0.0;

    char line[EVENT_LINE_MAX];
    int n = snprintf(line, sizeof(line),
                     "{\"id\":\"ev-%06u\",\"t_s\":%.3f,\"kind\":\"%s\",\"status\":\"%s\",\"detail\":\"%s\",\"confirmed\":true}\n",
                     s->events + 1, t, kind, status, safe);
    if (n <= 0 || (size_t)n >= sizeof(line)) return AURORA_REPLAY_ERR_LIMIT;

    char path[600];
    snprintf(path, sizeof(path), "%s/%s", s->dir, SESSION_FILE);
    int fd = open(path, O_WRONLY | O_APPEND | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return AURORA_REPLAY_ERR_IO;
    ssize_t w = write(fd, line, (size_t)n);
    close(fd);
    if (w != n) return AURORA_REPLAY_ERR_IO;
    s->events++;
    return AURORA_REPLAY_OK;
}

/* Runs the sanitiser: PNG on stdin, masked PNG on stdout. Returns 0 and fills out on success. */
static int run_sanitiser(const AuroraReplayConfig *cfg, const uint8_t *png, size_t len,
                         uint8_t **out, size_t *out_len) {
    int in_p[2], out_p[2];
    if (pipe(in_p) != 0) return -1;
    if (pipe(out_p) != 0) {
        close(in_p[0]);
        close(in_p[1]);
        return -1;
    }
    struct sigaction ign, old_pipe;
    memset(&ign, 0, sizeof(ign));
    ign.sa_handler = SIG_IGN;
    sigaction(SIGPIPE, &ign, &old_pipe);   /* a helper that exits early must not kill the window */

    pid_t pid = fork();
    if (pid < 0) {
        sigaction(SIGPIPE, &old_pipe, NULL);
        close(in_p[0]); close(in_p[1]); close(out_p[0]); close(out_p[1]);
        return -1;
    }
    if (pid == 0) {
        dup2(in_p[0], STDIN_FILENO);
        dup2(out_p[1], STDOUT_FILENO);
        /* stderr is inherited: the helper prints only short refusal reasons, never image bytes. */
        close(in_p[0]); close(in_p[1]); close(out_p[0]); close(out_p[1]);
        execl(cfg->helper_python, cfg->helper_python, "-I", cfg->helper_script,
              "mask", "--regions", cfg->regions_json, (char *)NULL);
        _exit(127);
    }
    close(in_p[0]);
    close(out_p[1]);

    size_t off = 0;
    int write_ok = 1;
    while (off < len) {
        ssize_t w = write(in_p[1], png + off, len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            write_ok = 0;
            break;
        }
        off += (size_t)w;
    }
    close(in_p[1]);

    uint8_t *buf = malloc(AURORA_REPLAY_MAX_HELPER_OUT);
    size_t got = 0;
    int read_ok = buf != NULL;
    while (read_ok && got < AURORA_REPLAY_MAX_HELPER_OUT) {
        ssize_t r = read(out_p[0], buf + got, AURORA_REPLAY_MAX_HELPER_OUT - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            read_ok = 0;
            break;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(out_p[0]);

    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
    }
    sigaction(SIGPIPE, &old_pipe, NULL);

    int ok = write_ok && read_ok && WIFEXITED(status) && WEXITSTATUS(status) == 0
             && got > 0 && got < AURORA_REPLAY_MAX_HELPER_OUT;
    if (!ok) {
        free(buf);
        return -1;
    }
    *out = buf;
    *out_len = got;
    return 0;
}

int32_t aurora_replay_store_shot(const AuroraReplayConfig *cfg, AuroraReplaySession *s,
                                 const uint8_t *png, size_t len) {
    if (!cfg || !s || !s->recording || !png || len == 0) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (s->shots >= AURORA_REPLAY_MAX_SHOTS) {
        s->refused_shots++;
        return AURORA_REPLAY_ERR_LIMIT;
    }
    if (len > AURORA_REPLAY_MAX_PNG_BYTES) {
        s->refused_shots++;
        return AURORA_REPLAY_ERR_LIMIT;
    }
    uint8_t *clean = NULL;
    size_t clean_len = 0;
    if (run_sanitiser(cfg, png, len, &clean, &clean_len) != 0) {
        s->refused_shots++;
        return AURORA_REPLAY_ERR_REFUSED;   /* nothing is stored when the sanitiser refuses */
    }
    char name[600];
    snprintf(name, sizeof(name), "%s/shot-%03u.png", s->dir, s->shots + 1);
    int fd = open(name, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW, 0600);
    if (fd < 0) {
        free(clean);
        return AURORA_REPLAY_ERR_IO;
    }
    size_t off = 0;
    int ok = 1;
    while (off < clean_len) {
        ssize_t w = write(fd, clean + off, clean_len - off);
        if (w < 0) {
            if (errno == EINTR) continue;
            ok = 0;
            break;
        }
        off += (size_t)w;
    }
    if (ok) ok = fsync(fd) == 0;
    close(fd);
    free(clean);
    if (!ok) {
        unlink(name);
        return AURORA_REPLAY_ERR_IO;
    }
    s->shots++;
    return AURORA_REPLAY_OK;
}

/* Runs the export helper with no input and reads back its one-line output. The helper must print a path inside
 * the session directory. Output is bounded, and the child's stderr goes to the host log. */
int32_t aurora_replay_export(const AuroraReplayConfig *cfg, AuroraReplaySession *s, char *out, size_t cap) {
    if (!cfg || !s || s->dir[0] == '\0' || !out || cap < 2 || !cfg->export_script) return AURORA_REPLAY_ERR_INVALID_ARG;
    if (s->recording) return AURORA_REPLAY_ERR_INVALID_ARG;   /* export only after stop */
    char dropped[16], refused[16];
    snprintf(dropped, sizeof(dropped), "%u", s->dropped_events);
    snprintf(refused, sizeof(refused), "%u", s->refused_shots);

    int out_p[2];
    if (pipe(out_p) != 0) return AURORA_REPLAY_ERR_IO;
    pid_t pid = fork();
    if (pid < 0) {
        close(out_p[0]);
        close(out_p[1]);
        return AURORA_REPLAY_ERR_IO;
    }
    if (pid == 0) {
        int devnull = open("/dev/null", O_RDONLY);
        if (devnull >= 0) dup2(devnull, STDIN_FILENO);
        dup2(out_p[1], STDOUT_FILENO);
        close(out_p[0]);
        close(out_p[1]);
        execl(cfg->helper_python, cfg->helper_python, "-I", cfg->export_script,
              "export", "--session", s->dir, "--dropped", dropped, "--refused", refused, (char *)NULL);
        _exit(127);
    }
    close(out_p[1]);
    size_t got = 0;
    for (;;) {
        if (got + 1 >= cap) {
            close(out_p[0]);
            (void)waitpid(pid, NULL, 0);
            return AURORA_REPLAY_ERR_LIMIT;
        }
        ssize_t r = read(out_p[0], out + got, cap - got - 1);
        if (r < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(out_p[0]);
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
    }
    out[got] = '\0';
    while (got > 0 && (out[got - 1] == '\n' || out[got - 1] == '\r')) out[--got] = '\0';
    if (!WIFEXITED(status) || WEXITSTATUS(status) != 0 || got == 0) return AURORA_REPLAY_ERR_REFUSED;
    /* The export must be inside this session directory, under its own name. */
    size_t dlen = strlen(s->dir);
    if (strncmp(out, s->dir, dlen) != 0 || out[dlen] != '/' || strcmp(out + dlen + 1, "report.aurbug") != 0) {
        return AURORA_REPLAY_ERR_REFUSED;
    }
    return AURORA_REPLAY_OK;
}

void aurora_replay_session_stop(AuroraReplaySession *s) {
    if (s) s->recording = 0;
}

int32_t aurora_replay_session_delete(AuroraReplaySession *s) {
    if (!s || s->dir[0] == '\0') return AURORA_REPLAY_OK;
    s->recording = 0;
    DIR *d = opendir(s->dir);
    if (d) {
        struct dirent *e;
        while ((e = readdir(d)) != NULL) {
            if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
            char p[700];
            snprintf(p, sizeof(p), "%s/%s", s->dir, e->d_name);
            struct stat st;
            if (lstat(p, &st) == 0 && S_ISREG(st.st_mode)) {
                unlink(p);   /* only regular files are ever created in a session */
            }
        }
        closedir(d);
    }
    int rc = rmdir(s->dir) == 0 ? AURORA_REPLAY_OK : AURORA_REPLAY_ERR_IO;
    s->dir[0] = '\0';
    s->events = 0;
    s->shots = 0;
    return rc;
}
