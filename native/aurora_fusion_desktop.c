/* Aurora Fusion desktop host (ADR-017, zero-port). One native binary per app: it opens the window
 * in-process and serves the app's AOT-built assets through the confined aurora:// scheme. It opens no
 * TCP listener, spawns no web backend, and contains no application logic. Window settings, capabilities
 * and Replay configuration come from aurora_generated.h, which the build writes from aurora.toml. */
#include "aurora_fusion.h"
#include "aurora_generated.h"

#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

/* Platform boundary: the directory of the running executable. Windows and macOS hosts provide their own
 * implementation of this function; it is the only place that depends on the operating system here. */
static int host_executable_dir(char *out, size_t cap) {
    char link[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", link, sizeof(link) - 1);
    if (n <= 0) return -1;
    link[n] = '\0';
    char *slash = strrchr(link, '/');
    if (!slash || slash == link) return -1;
    *slash = '\0';
    if (strlen(link) + 1 > cap) return -1;
    memcpy(out, link, strlen(link) + 1);
    return 0;
}

static int join_path(char *out, size_t cap, const char *a, const char *b) {
    int n = snprintf(out, cap, "%s/%s", a, b);
    return (n > 0 && (size_t)n < cap) ? 0 : -1;
}

static int is_real_dir(const char *path) {
    struct stat st;
    return lstat(path, &st) == 0 && S_ISDIR(st.st_mode);
}

static uint32_t env_u32(const char *name) {
    const char *v = getenv(name);
    if (!v || !*v) return 0;
    char *end = NULL;
    unsigned long x = strtoul(v, &end, 10);
    if (!end || *end != '\0' || x > 3600000UL) return 0;
    return (uint32_t)x;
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
    char dir[PATH_MAX], assets[PATH_MAX], icon[PATH_MAX];
    if (host_executable_dir(dir, sizeof(dir)) != 0 || join_path(assets, sizeof(assets), dir, AURORA_GEN_ASSETS_REL) != 0
        || !is_real_dir(assets)) {
        fprintf(stderr, "[aurora:fusion] assets directory missing next to the executable; rebuild with aurora build --desktop\n");
        return 1;
    }
    const char *icon_path = NULL;
    const char *icon_rel = AURORA_GEN_ICON_REL;
    if (icon_rel && join_path(icon, sizeof(icon), assets, icon_rel) == 0) {
        icon_path = icon;
    }

    const char *origins[] = { AURORA_GEN_ORIGIN };
    AuroraFusionConfig cfg = {
        .title = AURORA_GEN_TITLE,
        .start_url = AURORA_GEN_START_URL,
        .width = AURORA_GEN_WIDTH,
        .height = AURORA_GEN_HEIGHT,
        .resizable = AURORA_GEN_RESIZABLE,
        .dev_mode = getenv("AURORA_DEV_MODE") && strcmp(getenv("AURORA_DEV_MODE"), "1") == 0,
        .allow_clipboard = 0,
        .allow_notifications = 0,
        .allowed_origins = origins,
        .allowed_origin_count = 1,
        .allowed_capabilities = aurora_gen_caps,
        .allowed_capability_count = AURORA_GEN_CAP_COUNT,
    };
    AuroraFusionDesktopOpts opts = {
        .min_width = AURORA_GEN_MIN_WIDTH,
        .min_height = AURORA_GEN_MIN_HEIGHT,
        .borderless = AURORA_GEN_BORDERLESS,
        .rounded_corners = AURORA_GEN_ROUNDED_CORNERS,
        .start_fullscreen = AURORA_GEN_START_FULLSCREEN,
        .perf_log = getenv("AURORA_FUSION_PERF") && strcmp(getenv("AURORA_FUSION_PERF"), "1") == 0,
        .assets_dir = assets,
        .icon_path = icon_path,
        .app_id = AURORA_GEN_APP_ID,
        .csp_header = NULL,
        .auto_close_ms = env_u32("AURORA_FUSION_AUTO_CLOSE_MS"),
        ._pad = 0,
    };

    /* Replay (ADR-020): compiled in always, active only when aurora.toml enables it. A missing or unsafe
     * session root turns Replay off for this run and is reported; the application still starts. */
    AuroraReplayConfig replay = aurora_replay_gen;
    char capture[PATH_MAX], export_path[PATH_MAX];
    if (replay.enabled && !replay.helper_python) {
        if (join_path(capture, sizeof(capture), dir, "aurora-replay-capture") ||
            join_path(export_path, sizeof(export_path), dir, "aurora-replay-export") ||
            access(capture, X_OK) || access(export_path, X_OK)) {
            fprintf(stderr, "[aurora:replay] missing native helpers beside the executable\n");
            return 1;
        }
        replay.helper_script = capture;
        replay.export_script = export_path;
    }
    char replay_root[PATH_MAX];
    if (replay.enabled && replay_session_root(replay_root, sizeof(replay_root)) == 0) {
        replay.session_root = replay_root;
        return aurora_fusion_run_recording(&cfg, &opts, &replay) == AURORA_FUSION_OK ? 0 : 1;
    }
    if (replay.enabled) {
        fprintf(stderr, "[aurora:replay] disabled for this run: no private session directory available\n");
    }
    return aurora_fusion_run_recording(&cfg, &opts, NULL) == AURORA_FUSION_OK ? 0 : 1;
}
