#include "aurora_fusion.h"
#include "aurora_replay_ui.h"

#include <ctype.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#define strcasecmp _stricmp
#define strncasecmp _strnicmp
#else
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

double aurora_fusion_monotonic_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) {
        return 0.0;
    }
    return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1000000.0;
}
#endif

static int ascii_starts_with_ci(const char *s, const char *prefix) {
    while (*prefix) {
        if (!*s || tolower((unsigned char)*s) != tolower((unsigned char)*prefix)) {
            return 0;
        }
        s++;
        prefix++;
    }
    return 1;
}

static int is_supported_scheme(const char *url) {
    return ascii_starts_with_ci(url, "http://") ||
           ascii_starts_with_ci(url, "https://") ||
           ascii_starts_with_ci(url, "aurora://");
}

static int is_forbidden_scheme(const char *url) {
    if (ascii_starts_with_ci(url, "javascript:")) return 1;
    if (ascii_starts_with_ci(url, "data:")) return 1;
    if (ascii_starts_with_ci(url, "vbscript:")) return 1;
    if (ascii_starts_with_ci(url, "file:")) return 1;
    return 0;
}

static int is_forbidden_capability(const char *cap) {
    if (!cap || cap[0] == '\0') return 1;
    if (strchr(cap, '*') != NULL) return 1;
    /* Never allow arbitrary shell/process/eval capabilities through the WebView bridge. */
    if (ascii_starts_with_ci(cap, "shell") ||
        ascii_starts_with_ci(cap, "exec") ||
        ascii_starts_with_ci(cap, "system") ||
        ascii_starts_with_ci(cap, "eval") ||
        ascii_starts_with_ci(cap, "process.") ||
        ascii_starts_with_ci(cap, "fs.")) {
        return 1;
    }
    for (const char *p = cap; *p; p++) {
        unsigned char c = (unsigned char)*p;
        if (!(isalnum(c) || c == '.' || c == '_' || c == '-')) {
            return 1;
        }
    }
    return 0;
}

int32_t aurora_fusion_validate_app_id(const char *app_id) {
    if (!app_id || app_id[0] == '\0') {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    size_t n = strlen(app_id);
    if (n > 48) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)app_id[i];
        if (!(isalnum(c) || c == '-' || c == '_')) {
            return AURORA_FUSION_ERR_INVALID_ARG;
        }
    }
    return AURORA_FUSION_OK;
}

int32_t aurora_fusion_validate_config(const AuroraFusionConfig *cfg) {
    if (!cfg || !cfg->title || !cfg->start_url) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    if (cfg->width < 200 || cfg->width > 8192 || cfg->height < 150 || cfg->height > 8192) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    if (cfg->allowed_origin_count > AURORA_FUSION_MAX_ORIGINS ||
        (cfg->allowed_origin_count > 0 && !cfg->allowed_origins)) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    if (cfg->allowed_capability_count > AURORA_FUSION_MAX_CAPS ||
        (cfg->allowed_capability_count > 0 && !cfg->allowed_capabilities)) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    for (size_t i = 0; i < cfg->allowed_origin_count; i++) {
        const char *o = cfg->allowed_origins[i];
        if (!o || o[0] == '\0' || strchr(o, '*') != NULL || is_forbidden_scheme(o)) {
            return AURORA_FUSION_ERR_DENIED;
        }
        if (!is_supported_scheme(o)) {
            return AURORA_FUSION_ERR_INVALID_ARG;
        }
    }
    for (size_t i = 0; i < cfg->allowed_capability_count; i++) {
        if (is_forbidden_capability(cfg->allowed_capabilities[i])) {
            return AURORA_FUSION_ERR_DENIED;
        }
    }
    return aurora_fusion_check_navigation(cfg, cfg->start_url);
}

static int url_has_userinfo(const char *url) {
    const char *p = strstr(url, "://");
    if (!p) return 0;
    p += 3;
    while (*p && *p != '/' && *p != '?' && *p != '#') {
        if (*p == '@') return 1;
        p++;
    }
    return 0;
}

int32_t aurora_fusion_check_navigation(const AuroraFusionConfig *cfg, const char *target_url) {
    if (!cfg || !target_url || target_url[0] == '\0') {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    if (is_forbidden_scheme(target_url)) {
        return AURORA_FUSION_ERR_DENIED;
    }
    if (!is_supported_scheme(target_url)) {
        return AURORA_FUSION_ERR_DENIED;
    }
    if (url_has_userinfo(target_url)) {
        return AURORA_FUSION_ERR_DENIED;
    }
    for (size_t i = 0; i < cfg->allowed_origin_count; i++) {
        const char *origin = cfg->allowed_origins[i];
        if (!origin) continue;
        size_t olen = strlen(origin);
        if (olen == 0) continue;
        /* Exact origin match (including exact port if present in origin). */
        if (strncasecmp(target_url, origin, olen) == 0) {
            char next = target_url[olen];
            if (next == '\0' || next == '/' || next == '?' || next == '#') {
                return AURORA_FUSION_OK;
            }
        }
    }
    return AURORA_FUSION_ERR_DENIED;
}

int32_t aurora_fusion_check_capability(const AuroraFusionConfig *cfg,
                                       const char *capability_id,
                                       size_t payload_len) {
    if (!cfg || !capability_id) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    if (payload_len > AURORA_FUSION_MAX_IPC_BYTES) {
        return AURORA_FUSION_ERR_TOO_LARGE;
    }
    if (is_forbidden_capability(capability_id)) {
        return AURORA_FUSION_ERR_DENIED;
    }
    for (size_t i = 0; i < cfg->allowed_capability_count; i++) {
        if (cfg->allowed_capabilities[i] &&
            strcmp(cfg->allowed_capabilities[i], capability_id) == 0) {
            return AURORA_FUSION_OK;
        }
    }
    return AURORA_FUSION_ERR_DENIED;
}

const char *aurora_fusion_mime_for_path(const char *rel_path) {
    if (!rel_path) return "application/octet-stream";
    const char *dot = strrchr(rel_path, '.');
    const char *slash = strrchr(rel_path, '/');
    if (!dot || (slash && dot < slash)) {
        return "application/octet-stream";
    }
    const char *ext = dot + 1;
    if (strcasecmp(ext, "html") == 0 || strcasecmp(ext, "htm") == 0) return "text/html; charset=utf-8";
    if (strcasecmp(ext, "css") == 0) return "text/css; charset=utf-8";
    if (strcasecmp(ext, "js") == 0 || strcasecmp(ext, "mjs") == 0) return "text/javascript; charset=utf-8";
    if (strcasecmp(ext, "json") == 0) return "application/json; charset=utf-8";
    if (strcasecmp(ext, "svg") == 0) return "image/svg+xml";
    if (strcasecmp(ext, "png") == 0) return "image/png";
    if (strcasecmp(ext, "jpg") == 0 || strcasecmp(ext, "jpeg") == 0) return "image/jpeg";
    if (strcasecmp(ext, "webp") == 0) return "image/webp";
    if (strcasecmp(ext, "ico") == 0) return "image/x-icon";
    if (strcasecmp(ext, "woff2") == 0) return "font/woff2";
    if (strcasecmp(ext, "txt") == 0) return "text/plain; charset=utf-8";
    return "application/octet-stream";
}

int32_t aurora_fusion_settings_validate_json(const char *json, size_t len) {
    if (!json || len == 0) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    if (len > AURORA_FUSION_MAX_SETTINGS_BYTES) {
        return AURORA_FUSION_ERR_TOO_LARGE;
    }
    size_t start = 0;
    while (start < len && isspace((unsigned char)json[start])) start++;
    size_t end = len;
    while (end > start && isspace((unsigned char)json[end - 1])) end--;
    if (end <= start + 1 || json[start] != '{' || json[end - 1] != '}') {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    int depth = 0;
    int in_str = 0;
    int escaped = 0;
    for (size_t i = start; i < end; i++) {
        unsigned char c = (unsigned char)json[i];
        if (c == 0 || (c < 0x20 && c != '\t' && c != '\n' && c != '\r')) {
            return AURORA_FUSION_ERR_INVALID_ARG;
        }
        if (in_str) {
            if (escaped) {
                escaped = 0;
            } else if (c == '\\') {
                escaped = 1;
            } else if (c == '"') {
                in_str = 0;
            }
            continue;
        }
        if (c == '"') {
            in_str = 1;
        } else if (c == '{' || c == '[') {
            depth++;
            if (depth > 8) return AURORA_FUSION_ERR_INVALID_ARG;
        } else if (c == '}' || c == ']') {
            depth--;
            if (depth < 0) return AURORA_FUSION_ERR_INVALID_ARG;
            if (depth == 0 && i != end - 1) return AURORA_FUSION_ERR_INVALID_ARG;
        }
    }
    if (in_str || depth != 0) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    return AURORA_FUSION_OK;
}

#ifndef _WIN32

static int32_t resolve_settings_dir(const char *app_id, char *out_dir, size_t cap) {
    if (aurora_fusion_validate_app_id(app_id) != AURORA_FUSION_OK || !out_dir || cap < 32) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    const char *xdg = getenv("XDG_CONFIG_HOME");
    int w;
    if (xdg && xdg[0] == '/') {
        w = snprintf(out_dir, cap, "%s/aurora/%s", xdg, app_id);
    } else {
        const char *home = getenv("HOME");
        if (!home || home[0] != '/') {
            return AURORA_FUSION_ERR_UNSUPPORTED;
        }
        w = snprintf(out_dir, cap, "%s/.config/aurora/%s", home, app_id);
    }
    if (w < 0 || (size_t)w >= cap) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    return AURORA_FUSION_OK;
}

int32_t aurora_fusion_settings_path(const char *app_id, char *out_path, size_t cap) {
    char dir[PATH_MAX];
    int32_t rc = resolve_settings_dir(app_id, dir, sizeof(dir));
    if (rc != AURORA_FUSION_OK) return rc;
    int w = snprintf(out_path, cap, "%s/settings.json", dir);
    if (w < 0 || (size_t)w >= cap) return AURORA_FUSION_ERR_INVALID_ARG;
    return AURORA_FUSION_OK;
}

static int ensure_dir_recursive(const char *path) {
    char tmp[PATH_MAX];
    size_t len = strlen(path);
    if (len == 0 || len >= sizeof(tmp)) return -1;
    memcpy(tmp, path, len + 1);
    for (char *p = tmp + 1; *p; p++) {
        if (*p == '/') {
            *p = '\0';
            if (mkdir(tmp, 0700) != 0 && errno != EEXIST) return -1;
            *p = '/';
        }
    }
    if (mkdir(tmp, 0700) != 0 && errno != EEXIST) return -1;
    return 0;
}

int32_t aurora_fusion_settings_load_safe(const char *app_id,
                                         const char *fallback_json,
                                         char *out_buf,
                                         size_t out_cap,
                                         int32_t *out_recovered) {
    if (out_recovered) *out_recovered = 0;
    if (!fallback_json || !out_buf || out_cap < 4) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    size_t fb_len = strlen(fallback_json);
    if (fb_len + 1 > out_cap) {
        return AURORA_FUSION_ERR_TOO_LARGE;
    }

    char path[PATH_MAX];
    int32_t prc = aurora_fusion_settings_path(app_id, path, sizeof(path));
    if (prc != AURORA_FUSION_OK) {
        memcpy(out_buf, fallback_json, fb_len + 1);
        if (out_recovered) *out_recovered = 1;
        return AURORA_FUSION_OK;
    }

    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) {
        memcpy(out_buf, fallback_json, fb_len + 1);
        if (errno != ENOENT && out_recovered) *out_recovered = 1;
        return AURORA_FUSION_OK;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0 ||
        (uint64_t)st.st_size > AURORA_FUSION_MAX_SETTINGS_BYTES ||
        (size_t)st.st_size + 1 > out_cap) {
        close(fd);
        memcpy(out_buf, fallback_json, fb_len + 1);
        if (out_recovered) *out_recovered = 1;
        return AURORA_FUSION_OK;
    }
    size_t total = 0;
    while (total < (size_t)st.st_size) {
        ssize_t n = read(fd, out_buf + total, (size_t)st.st_size - total);
        if (n <= 0) break;
        total += (size_t)n;
    }
    close(fd);
    out_buf[total] = '\0';

    if (total != (size_t)st.st_size || aurora_fusion_settings_validate_json(out_buf, total) != AURORA_FUSION_OK) {
        memcpy(out_buf, fallback_json, fb_len + 1);
        if (out_recovered) *out_recovered = 1;
    }
    return AURORA_FUSION_OK;
}

int32_t aurora_fusion_settings_save_atomic(const char *app_id, const char *json, size_t len) {
    int32_t v = aurora_fusion_settings_validate_json(json, len);
    if (v != AURORA_FUSION_OK) return v;

    char dir[PATH_MAX];
    char final_path[PATH_MAX];
    char tmp_path[PATH_MAX];
    int32_t rc = resolve_settings_dir(app_id, dir, sizeof(dir));
    if (rc != AURORA_FUSION_OK) return rc;
    if (ensure_dir_recursive(dir) != 0) return AURORA_FUSION_ERR_IO;

    int wf = snprintf(final_path, sizeof(final_path), "%s/settings.json", dir);
    int wt = snprintf(tmp_path, sizeof(tmp_path), "%s/settings.json.tmp.%ld", dir, (long)getpid());
    if (wf < 0 || (size_t)wf >= sizeof(final_path) || wt < 0 || (size_t)wt >= sizeof(tmp_path)) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }

    int fd = open(tmp_path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return AURORA_FUSION_ERR_IO;

    size_t written = 0;
    while (written < len) {
        ssize_t n = write(fd, json + written, len - written);
        if (n < 0) {
            if (errno == EINTR) continue;
            close(fd);
            unlink(tmp_path);
            return AURORA_FUSION_ERR_IO;
        }
        written += (size_t)n;
    }
    if (fsync(fd) != 0 || close(fd) != 0) {
        unlink(tmp_path);
        return AURORA_FUSION_ERR_IO;
    }
    if (rename(tmp_path, final_path) != 0) {
        unlink(tmp_path);
        return AURORA_FUSION_ERR_IO;
    }
    return AURORA_FUSION_OK;
}

#ifdef AURORA_FUSION_ENABLE_WEBKIT

#include "aurora_sys.h"
#include <gtk/gtk.h>
#include <time.h>
#include <webkit2/webkit2.h>

static const char *DEFAULT_FUSION_CSP =
    "default-src 'self' aurora:; img-src 'self' aurora: data:; "
    "style-src 'self' aurora:; script-src 'self' aurora:; "
    "font-src 'self' aurora:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'";

typedef struct {
    const AuroraFusionConfig *cfg;
    const AuroraFusionDesktopOpts *opts;
    GtkWindow *window;
    WebKitWebView *webview;
    int32_t assets_root_fd;
    uint8_t borderless_active;
    uint8_t decoration_fallback;
    uint8_t is_maximized;
    uint8_t is_fullscreen;
    uint8_t is_focused;
    uint32_t last_press_button;
    gint last_press_root_x;
    gint last_press_root_y;
    guint32 last_press_time;
    /* Startup-stage monotonic timestamps (ms). */
    double t_start_ms;
    double t_gtk_init_ms;
    double t_webview_init_ms;
    double t_load_started_ms;
    double t_load_committed_ms;
    double t_load_finished_ms;
    double t_app_ready_ms;
    uint8_t perf_emitted;
    /* Replay (ADR-020). replay_cfg is NULL unless Replay is compiled in and enabled. */
    const AuroraReplayConfig *replay_cfg;
    AuroraReplaySession replay;
    GtkWidget *replay_label;
    guint replay_tick_id;
    int replay_pending;         /* captures being sanitised on worker threads */
    int replay_export_wanted;   /* stop requested; export once no capture is pending */
    int replay_include_shots;   /* the user ticked "Include screenshots" in the note popup (off by default) */
    double replay_last_resize_ms;
    gint replay_last_w;
    gint replay_last_h;
    char replay_started_utc[32];
    char replay_dest_path[PATH_MAX];
} FusionRuntime;

/* ---- Replay: application-window shortcuts, indicator and capture (ADR-020) ---- */

static void replay_format_utc(char *buf, size_t cap) {
    if (!buf || cap < 21) return;
    time_t now = time(NULL);
    struct tm utc;
    if (!gmtime_r(&now, &utc)) {
        buf[0] = '\0';
        return;
    }
    snprintf(buf, cap, "%04d-%02d-%02dT%02d:%02d:%02dZ",
             utc.tm_year + 1900, utc.tm_mon + 1, utc.tm_mday,
             utc.tm_hour, utc.tm_min, utc.tm_sec);
}

static const char *replay_display_backend(FusionRuntime *rt) {
    GdkDisplay *disp = rt->window ? gtk_widget_get_display(GTK_WIDGET(rt->window)) : NULL;
    if (disp) {
        const char *dn = G_OBJECT_TYPE_NAME(disp);
        if (dn && strstr(dn, "Wayland")) return "wayland";
        if (dn && strstr(dn, "X11")) return "x11";
    }
    return "unknown";
}

static unsigned int replay_count_regions(const AuroraReplayConfig *cfg) {
    if (!cfg || !cfg->regions_json) return 0u;
    unsigned int count = 0u;
    for (const char *p = cfg->regions_json; *p; p++) {
        if (*p == '{') count++;
    }
    return count;
}

static void replay_write_session_meta(FusionRuntime *rt, const char *stop_reason) {
    if (!rt->replay_cfg || rt->replay.dir[0] == '\0') return;
    gint w = 0, h = 0, scale = 1;
    gboolean composited = FALSE;
    if (rt->window) {
        gtk_window_get_size(rt->window, &w, &h);
        scale = gtk_widget_get_scale_factor(GTK_WIDGET(rt->window));
        GdkScreen *screen = gtk_widget_get_screen(GTK_WIDGET(rt->window));
        if (screen) composited = gdk_screen_is_composited(screen);
    }
    gint mon_w = 0, mon_h = 0, mon_scale = 0;
    GdkDisplay *disp = rt->window ? gtk_widget_get_display(GTK_WIDGET(rt->window)) : NULL;
    if (disp) {
        GdkMonitor *mon = gdk_display_get_primary_monitor(disp);
        if (!mon && gdk_display_get_n_monitors(disp) > 0) {
            mon = gdk_display_get_monitor(disp, 0);
        }
        if (mon) {
            GdkRectangle geom;
            gdk_monitor_get_geometry(mon, &geom);
            mon_w = geom.width;
            mon_h = geom.height;
            mon_scale = gdk_monitor_get_scale_factor(mon);
        }
    }
    double base = rt->t_start_ms;
    double dur_s = rt->replay.started_ms > 0.0 ? (aurora_fusion_monotonic_ms() - rt->replay.started_ms) / 1000.0 : 0.0;
    if (dur_s < 0.0) dur_s = 0.0;
    char stopped_utc[32] = "";
    if (stop_reason && stop_reason[0] != '\0') {
        replay_format_utc(stopped_utc, sizeof(stopped_utc));
    }
    char safe_reason[96];
    size_t ro = 0;
    for (size_t i = 0; stop_reason && stop_reason[i] && ro + 1 < sizeof(safe_reason); i++) {
        unsigned char c = (unsigned char)stop_reason[i];
        safe_reason[ro++] = (c < 0x20 || c > 0x7e || c == '"' || c == '\\') ? ' ' : (char)c;
    }
    safe_reason[ro] = '\0';
    char json[1536];
    int n = snprintf(
        json, sizeof(json),
        "{\"schema\":1,\"framework\":\"Aurora Fusion\","
        "\"gtk_version\":\"%u.%u.%u\",\"webkit_version\":\"%u.%u.%u\","
        "\"display_backend\":\"%s\",\"dev_mode\":%s,"
        "\"started_utc\":\"%s\",\"stopped_utc\":\"%s\",\"duration_s\":%.3f,"
        "\"stop_reason\":\"%s\","
        "\"window\":{\"width\":%d,\"height\":%d,\"maximized\":%s,\"fullscreen\":%s,"
        "\"focused\":%s,\"borderless\":%s,\"decoration_fallback\":%s,"
        "\"composited\":%s,\"scale_factor\":%d,\"resizable\":%s},"
        "\"screen\":{\"width\":%d,\"height\":%d,\"scale_factor\":%d},"
        "\"startup_ms\":{\"gtk_init\":%.2f,\"webview_init\":%.2f,"
        "\"load_started\":%.2f,\"load_committed\":%.2f,"
        "\"load_finished\":%.2f,\"app_ready\":%.2f},"
        "\"replay\":{\"screenshots_disabled\":%s,\"note_disabled\":%s,"
        "\"auto_send\":%s,\"masked_regions_count\":%u},"
        "\"capabilities_count\":%zu}",
        gtk_get_major_version(), gtk_get_minor_version(), gtk_get_micro_version(),
        webkit_get_major_version(), webkit_get_minor_version(), webkit_get_micro_version(),
        replay_display_backend(rt),
        (rt->cfg && rt->cfg->dev_mode) ? "true" : "false",
        rt->replay_started_utc, stopped_utc, dur_s,
        safe_reason,
        (int)w, (int)h,
        rt->is_maximized ? "true" : "false",
        rt->is_fullscreen ? "true" : "false",
        rt->is_focused ? "true" : "false",
        rt->borderless_active ? "true" : "false",
        rt->decoration_fallback ? "true" : "false",
        composited ? "true" : "false",
        (int)scale,
        (rt->cfg && rt->cfg->resizable) ? "true" : "false",
        (int)mon_w, (int)mon_h, (int)mon_scale,
        rt->t_gtk_init_ms - base,
        rt->t_webview_init_ms - base,
        rt->t_load_started_ms > 0.0 ? rt->t_load_started_ms - base : -1.0,
        rt->t_load_committed_ms > 0.0 ? rt->t_load_committed_ms - base : -1.0,
        rt->t_load_finished_ms > 0.0 ? rt->t_load_finished_ms - base : -1.0,
        rt->t_app_ready_ms > 0.0 ? rt->t_app_ready_ms - base : -1.0,
        rt->replay_cfg->disable_shots ? "true" : "false",
        rt->replay_cfg->disable_note ? "true" : "false",
        rt->replay_cfg->auto_send ? "true" : "false",
        replay_count_regions(rt->replay_cfg),
        rt->cfg ? rt->cfg->allowed_capability_count : (size_t)0);
    if (n > 0 && (size_t)n < sizeof(json)) {
        aurora_replay_write_meta(&rt->replay, json);
    }
}

static void replay_update_label(FusionRuntime *rt) {
    if (!rt->replay_label) return;
    if (!rt->replay.recording) {
        gtk_widget_set_visible(rt->replay_label, FALSE);
        return;
    }
    double secs = 0.0;
    if (rt->replay.started_ms > 0.0) {
        secs = (aurora_fusion_monotonic_ms() - rt->replay.started_ms) / 1000.0;
    }
    unsigned total = (unsigned)secs;
    char text[160];
    snprintf(text, sizeof(text), "\u25CF REC %02u:%02u   events %u   screenshots %u   F10 capture",
             (total / 60u) % 100u, total % 60u, rt->replay.events, rt->replay.shots);
    gtk_label_set_text(GTK_LABEL(rt->replay_label), text);
    gtk_widget_set_visible(rt->replay_label, TRUE);
}

static gboolean replay_tick(gpointer user_data) {
    FusionRuntime *rt = (FusionRuntime *)user_data;
    aurora_replay_sample(&rt->replay);
    replay_update_label(rt);
    if (!rt->replay.recording) {
        rt->replay_tick_id = 0;
        return G_SOURCE_REMOVE;
    }
    return G_SOURCE_CONTINUE;
}

static void replay_start(FusionRuntime *rt) {
    if (rt->replay_pending || rt->replay_export_wanted) return;
    if (aurora_replay_session_open(rt->replay_cfg, &rt->replay) != AURORA_REPLAY_OK) {
        fprintf(stderr, "[aurora:replay] could not start a recording session (directory or permissions)\n");
        return;
    }
    replay_format_utc(rt->replay_started_utc, sizeof(rt->replay_started_utc));
    rt->replay_last_resize_ms = 0.0;
    rt->replay_last_w = 0;
    rt->replay_last_h = 0;
    replay_write_session_meta(rt, "");
    aurora_replay_sample(&rt->replay);
    aurora_replay_event(&rt->replay, "recording", "STARTED", "user started recording");
    replay_update_label(rt);
    if (rt->replay_tick_id == 0) {
        rt->replay_tick_id = g_timeout_add_seconds(1, replay_tick, rt);
    }
}

static void replay_stop(FusionRuntime *rt, const char *reason, int sync);

typedef struct {
    FusionRuntime *rt;
    GByteArray *png;
    uint8_t *clean;
    size_t clean_len;
    int32_t rc;
} ShotJob;

typedef struct {
    const AuroraReplayConfig *cfg;
    char dir[512];
    uint32_t dropped;
    uint32_t refused;
    int include_shots;
    char dest[PATH_MAX];
    char path[PATH_MAX];
    int copy_failed;
    int32_t rc;
} ExportJob;

typedef struct {
    GtkWindow *parent;
    GtkEntry *entry;
} SaveBrowseCtx;

static int replay_copy_atomic_private(const char *src, const char *dst) {
    if (!src || !dst || src[0] != '/' || dst[0] != '/') return -1;
    struct stat st;
    if (lstat(dst, &st) == 0 && (S_ISLNK(st.st_mode) || S_ISDIR(st.st_mode))) return -1;
    int in_fd = open(src, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (in_fd < 0) return -1;
    if (fstat(in_fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(in_fd);
        return -1;
    }
    char tmpl[PATH_MAX];
    int tn = snprintf(tmpl, sizeof(tmpl), "%s.tmp-XXXXXX", dst);
    if (tn <= 0 || (size_t)tn >= sizeof(tmpl)) {
        close(in_fd);
        return -1;
    }
    int out_fd = mkstemp(tmpl);
    if (out_fd < 0) {
        close(in_fd);
        return -1;
    }
    (void)fchmod(out_fd, 0600);
    uint8_t buf[16384];
    int ok = 1;
    for (;;) {
        ssize_t r = read(in_fd, buf, sizeof(buf));
        if (r < 0) {
            if (errno == EINTR) continue;
            ok = 0;
            break;
        }
        if (r == 0) break;
        size_t off = 0;
        while (off < (size_t)r) {
            ssize_t w = write(out_fd, buf + off, (size_t)r - off);
            if (w < 0) {
                if (errno == EINTR) continue;
                ok = 0;
                break;
            }
            off += (size_t)w;
        }
        if (!ok) break;
    }
    close(in_fd);
    if (ok && fsync(out_fd) != 0) ok = 0;
    if (close(out_fd) != 0) ok = 0;
    if (!ok) {
        unlink(tmpl);
        return -1;
    }
    if (rename(tmpl, dst) != 0) {
        unlink(tmpl);
        return -1;
    }
    return 0;
}

static void replay_default_dest(FusionRuntime *rt, char *out, size_t cap) {
    const char *dir = g_get_user_special_dir(G_USER_DIRECTORY_DOWNLOAD);
    if (!dir || !g_file_test(dir, G_FILE_TEST_IS_DIR)) dir = g_get_home_dir();
    if (!dir || !g_file_test(dir, G_FILE_TEST_IS_DIR)) dir = rt->replay.dir;
    time_t now = time(NULL);
    struct tm tmb;
    char stamp[32];
    if (gmtime_r(&now, &tmb)) {
        snprintf(stamp, sizeof(stamp), "%04d%02d%02d-%02d%02d%02d",
                 tmb.tm_year + 1900, tmb.tm_mon + 1, tmb.tm_mday,
                 tmb.tm_hour, tmb.tm_min, tmb.tm_sec);
    } else {
        snprintf(stamp, sizeof(stamp), "export");
    }
    snprintf(out, cap, "%s/aurora-report-%s.aurbug", dir, stamp);
}

static void on_replay_browse_save(GtkButton *btn, gpointer user_data) {
    (void)btn;
    SaveBrowseCtx *ctx = (SaveBrowseCtx *)user_data;
    GtkWidget *fc = gtk_file_chooser_dialog_new(
        "Save Bug Report",
        ctx->parent,
        GTK_FILE_CHOOSER_ACTION_SAVE,
        "Cancel", GTK_RESPONSE_CANCEL,
        "Select", GTK_RESPONSE_ACCEPT,
        NULL);
    gtk_file_chooser_set_do_overwrite_confirmation(GTK_FILE_CHOOSER(fc), TRUE);
    GtkFileFilter *f_bug = gtk_file_filter_new();
    gtk_file_filter_set_name(f_bug, "Aurora Bug Reports (*.aurbug)");
    gtk_file_filter_add_pattern(f_bug, "*.aurbug");
    gtk_file_chooser_add_filter(GTK_FILE_CHOOSER(fc), f_bug);
    GtkFileFilter *f_all = gtk_file_filter_new();
    gtk_file_filter_set_name(f_all, "All files");
    gtk_file_filter_add_pattern(f_all, "*");
    gtk_file_chooser_add_filter(GTK_FILE_CHOOSER(fc), f_all);

    const gchar *cur = gtk_entry_get_text(ctx->entry);
    if (cur && cur[0] == '/') {
        gchar *dname = g_path_get_dirname(cur);
        gchar *bname = g_path_get_basename(cur);
        if (dname && g_file_test(dname, G_FILE_TEST_IS_DIR)) {
            gtk_file_chooser_set_current_folder(GTK_FILE_CHOOSER(fc), dname);
        }
        if (bname && bname[0] != '\0') {
            gtk_file_chooser_set_current_name(GTK_FILE_CHOOSER(fc), bname);
        }
        g_free(dname);
        g_free(bname);
    }

    if (gtk_dialog_run(GTK_DIALOG(fc)) == GTK_RESPONSE_ACCEPT) {
        gchar *chosen = gtk_file_chooser_get_filename(GTK_FILE_CHOOSER(fc));
        if (chosen) {
            if (!g_str_has_suffix(chosen, ".aurbug")) {
                gchar *with_ext = g_strconcat(chosen, ".aurbug", NULL);
                gtk_entry_set_text(ctx->entry, with_ext);
                g_free(with_ext);
            } else {
                gtk_entry_set_text(ctx->entry, chosen);
            }
            g_free(chosen);
        }
    }
    gtk_widget_destroy(fc);
}

/* Non-blocking message to the user (the window keeps running). */
static void replay_message(FusionRuntime *rt, GtkMessageType type, const char *text) {
    GtkWidget *dlg = gtk_message_dialog_new(GTK_WINDOW(rt->window), GTK_DIALOG_DESTROY_WITH_PARENT, type,
                                            GTK_BUTTONS_OK, "%s", text);
    g_signal_connect(dlg, "response", G_CALLBACK(gtk_widget_destroy), NULL);
    gtk_widget_show_all(dlg);
}

static void export_done(GObject *src, GAsyncResult *res, gpointer user_data);

static void export_thread(GTask *task, gpointer src, gpointer data, GCancellable *cancellable) {
    (void)src;
    (void)cancellable;
    ExportJob *job = data;
    job->rc = aurora_replay_export_run(job->cfg, job->dir, job->dropped, job->refused, job->include_shots,
                                       job->path, sizeof(job->path));
    if (job->rc == AURORA_REPLAY_OK && job->dest[0] != '\0' && strcmp(job->dest, job->path) != 0) {
        if (replay_copy_atomic_private(job->path, job->dest) == 0) {
            snprintf(job->path, sizeof(job->path), "%s", job->dest);
        } else {
            job->copy_failed = 1;
        }
    }
    g_task_return_boolean(task, TRUE);
}

/* Starts the export on a worker thread once no capture is pending. The window thread only logs the result. */
static void replay_start_export(FusionRuntime *rt) {
    rt->replay_export_wanted = 0;
    ExportJob *job = g_new0(ExportJob, 1);
    job->cfg = rt->replay_cfg;
    snprintf(job->dir, sizeof(job->dir), "%s", rt->replay.dir);
    snprintf(job->dest, sizeof(job->dest), "%s", rt->replay_dest_path);
    job->dropped = rt->replay.dropped_events;
    job->refused = rt->replay.refused_shots;
    job->include_shots = rt->replay_include_shots;
    GTask *task = g_task_new(rt->window, NULL, export_done, rt);
    g_task_set_task_data(task, job, g_free);
    g_task_run_in_thread(task, export_thread);
    g_object_unref(task);
}

static void export_done(GObject *src, GAsyncResult *res, gpointer user_data) {
    (void)src;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    ExportJob *job = g_task_get_task_data(G_TASK(res));
    if (job->rc != AURORA_REPLAY_OK) {
        fprintf(stderr, "[aurora:replay] recording stopped; export refused, session kept at %s\n", rt->replay.dir);
        replay_message(rt, GTK_MESSAGE_WARNING, "The report could not be created. The recording was kept on this "
                       "computer but nothing was packaged.");
        return;
    }
    if (job->copy_failed) {
        fprintf(stderr, "[aurora:replay] could not save to %s; report kept at %s\n", job->dest, job->path);
        char text[PATH_MAX * 2 + 256];
        snprintf(text, sizeof(text),
                 "Could not save to:\n%s\n\nThe report was safely kept at:\n%s",
                 job->dest, job->path);
        replay_message(rt, GTK_MESSAGE_WARNING, text);
        return;
    }
    fprintf(stderr, "[aurora:replay] recording stopped; export ready at %s\n", job->path);
    char text[PATH_MAX + 256];
    snprintf(text, sizeof(text), "Report saved:\n%s\n\nSend this file to the app's developer yourself. "
             "Nothing has been uploaded.", job->path);
    replay_message(rt, GTK_MESSAGE_INFO, text);
}

/* Optional note from the user, shown when they stop recording. Nothing is uploaded; the note is saved with the
 * report on this computer. Skipping is always possible. */
static int replay_ask_note(FusionRuntime *rt) {
    GtkWidget *dlg = gtk_dialog_new_with_buttons("Review recording", rt->window, GTK_DIALOG_MODAL,
                                                 "Cancel export", GTK_RESPONSE_CANCEL, "Save report", GTK_RESPONSE_OK, NULL);
    gtk_dialog_set_default_response(GTK_DIALOG(dlg), GTK_RESPONSE_OK);
    GtkWidget *box = gtk_dialog_get_content_area(GTK_DIALOG(dlg));
    gtk_container_set_border_width(GTK_CONTAINER(box), 12);
    GtkWidget *hint = gtk_label_new("Describe what went wrong (optional). The report stays on this computer. "
                                    "Nothing is uploaded.");
    gtk_label_set_line_wrap(GTK_LABEL(hint), TRUE);
    gtk_label_set_xalign(GTK_LABEL(hint), 0.0);
    gtk_box_pack_start(GTK_BOX(box), hint, FALSE, FALSE, 6);
    GtkWidget *scroll = gtk_scrolled_window_new(NULL, NULL);
    gtk_widget_set_size_request(scroll, 460, 160);
    GtkWidget *view = gtk_text_view_new();
    gtk_text_view_set_wrap_mode(GTK_TEXT_VIEW(view), GTK_WRAP_WORD_CHAR);
    gtk_container_add(GTK_CONTAINER(scroll), view);
    gtk_box_pack_start(GTK_BOX(box), scroll, TRUE, TRUE, 6);
    char summary[200];
    snprintf(summary, sizeof(summary), "%u events, %u dropped, %u masked screenshots. Includes system and resource diagnostics.",
             rt->replay.events, rt->replay.dropped_events, rt->replay.shots);
    gtk_box_pack_start(GTK_BOX(box), gtk_label_new(summary), FALSE, FALSE, 6);
    if (rt->replay.shots) {
        GtkWidget *strip = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
        GtkWidget *viewport = gtk_scrolled_window_new(NULL, NULL);
        gtk_widget_set_size_request(viewport, 460, 128);
        gtk_container_add(GTK_CONTAINER(viewport), strip);
        gtk_box_pack_start(GTK_BOX(box), viewport, FALSE, FALSE, 6);
        for (uint32_t i = 1; i <= rt->replay.shots; i++) {
            char path[700];
            snprintf(path, sizeof(path), "%s/shot-%03u.png", rt->replay.dir, i);
            GdkPixbuf *preview = gdk_pixbuf_new_from_file_at_scale(path, 180, 100, TRUE, NULL);
            if (preview) {
                gtk_box_pack_start(GTK_BOX(strip), gtk_image_new_from_pixbuf(preview), FALSE, FALSE, 0);
                g_object_unref(preview);
            }
        }
    }
    GtkWidget *shots = gtk_check_button_new_with_label("Include screenshots in the report (off by default)");
    gtk_box_pack_start(GTK_BOX(box), shots, FALSE, FALSE, 6);

    char default_dest[PATH_MAX];
    replay_default_dest(rt, default_dest, sizeof(default_dest));
    GtkWidget *dest_row = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
    GtkWidget *dest_label = gtk_label_new("Save to:");
    GtkWidget *dest_entry = gtk_entry_new();
    gtk_entry_set_text(GTK_ENTRY(dest_entry), default_dest);
    GtkWidget *browse_btn = gtk_button_new_with_label("Browse…");
    SaveBrowseCtx browse_ctx = { .parent = GTK_WINDOW(dlg), .entry = GTK_ENTRY(dest_entry) };
    g_signal_connect(browse_btn, "clicked", G_CALLBACK(on_replay_browse_save), &browse_ctx);
    gtk_box_pack_start(GTK_BOX(dest_row), dest_label, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(dest_row), dest_entry, TRUE, TRUE, 0);
    gtk_box_pack_start(GTK_BOX(dest_row), browse_btn, FALSE, FALSE, 0);
    gtk_box_pack_start(GTK_BOX(box), dest_row, FALSE, FALSE, 6);

    gtk_widget_show_all(dlg);
    if (rt->replay_cfg->disable_note) gtk_widget_hide(scroll);
    if (rt->replay_cfg->disable_shots) gtk_widget_hide(shots);
    gint response = gtk_dialog_run(GTK_DIALOG(dlg));
    int include = gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(shots)) ? 1 : 0;
    rt->replay_dest_path[0] = '\0';
    if (response == GTK_RESPONSE_OK) {
        const gchar *raw_dest = gtk_entry_get_text(GTK_ENTRY(dest_entry));
        if (raw_dest) {
            gchar *trimmed = g_strstrip(g_strdup(raw_dest));
            if (trimmed[0] == '/') {
                snprintf(rt->replay_dest_path, sizeof(rt->replay_dest_path), "%s", trimmed);
            }
            g_free(trimmed);
        }
        if (!rt->replay_cfg->disable_note) {
            GtkTextBuffer *buf = gtk_text_view_get_buffer(GTK_TEXT_VIEW(view));
            GtkTextIter start, end;
            gtk_text_buffer_get_bounds(buf, &start, &end);
            gchar *text = gtk_text_buffer_get_text(buf, &start, &end, FALSE);
            if (text) {
                aurora_replay_write_note(&rt->replay, text);   /* cleaned and size-limited in the core */
                g_free(text);
            }
        }
    }
    gtk_widget_destroy(dlg);
    return response == GTK_RESPONSE_OK ? include : -1;
}

/* Toggle used by the keyboard shortcut and by the developer's button (capability replay.toggle). */
static void replay_toggle(FusionRuntime *rt) {
    if (!rt->replay_cfg || !rt->replay_cfg->enabled) return;
    if (rt->replay.recording) replay_stop(rt, "user stopped recording", 0);
    else replay_start(rt);
}

/* Keep the session locked while the nested GTK review loop is active. */
static void replay_review(FusionRuntime *rt) {
    if (!rt->replay_export_wanted || rt->replay_pending) return;
    rt->replay_include_shots = replay_ask_note(rt);
    if (rt->replay_include_shots < 0) rt->replay_export_wanted = 0;
    else replay_start_export(rt);
}

/* Closing the window never implies consent. */
static void replay_stop(FusionRuntime *rt, const char *reason, int sync) {
    if (!rt->replay.recording) return;
    aurora_replay_sample(&rt->replay);
    aurora_replay_event(&rt->replay, "recording", "COMPLETED", reason);
    replay_write_session_meta(rt, reason);
    aurora_replay_session_stop(&rt->replay);
    replay_update_label(rt);
    if (rt->replay_tick_id != 0) {
        g_source_remove(rt->replay_tick_id);
        rt->replay_tick_id = 0;
    }
    if (sync) return;  /* No export without a review. */
    rt->replay_export_wanted = 1;
    replay_review(rt);
}

static cairo_status_t replay_png_writer(void *closure, const unsigned char *data, unsigned int length) {
    GByteArray *buf = (GByteArray *)closure;
    if (buf->len + length > AURORA_REPLAY_MAX_PNG_BYTES) {
        return CAIRO_STATUS_WRITE_ERROR;   /* bounded: a larger image is never stored */
    }
    g_byte_array_append(buf, data, length);
    return CAIRO_STATUS_SUCCESS;
}

static void shot_thread(GTask *task, gpointer src, gpointer data, GCancellable *cancellable) {
    (void)src;
    (void)cancellable;
    ShotJob *job = data;
    job->rc = aurora_replay_sanitise(job->rt->replay_cfg, job->png->data, job->png->len, &job->clean, &job->clean_len);
    g_task_return_boolean(task, TRUE);
}

static void shot_done(GObject *src, GAsyncResult *res, gpointer user_data) {
    (void)src;
    (void)user_data;
    ShotJob *job = g_task_get_task_data(G_TASK(res));
    FusionRuntime *rt = job->rt;
    rt->replay_pending--;
    if (job->rc != AURORA_REPLAY_OK) {
        aurora_replay_event(&rt->replay, "screenshot", "FAILED", "refused by the sanitiser; nothing stored");
    } else if (aurora_replay_commit_shot(&rt->replay, job->clean, job->clean_len) == AURORA_REPLAY_OK) {
        aurora_replay_event(&rt->replay, "screenshot", "COMPLETED", "screenshot of the application window stored");
    } else {
        aurora_replay_event(&rt->replay, "screenshot", "FAILED", "could not store the screenshot");
    }
    free(job->clean);
    g_byte_array_free(job->png, TRUE);
    g_free(job);
    replay_update_label(rt);
    replay_review(rt);
}

/* Snapshot ready (window thread). The PNG goes to a worker thread for sanitising, so the window never waits on
 * the capture helper. The result is written back on the window thread. */
static void on_replay_snapshot_ready(GObject *source, GAsyncResult *result, gpointer user_data) {
    FusionRuntime *rt = (FusionRuntime *)user_data;
    GError *err = NULL;
    cairo_surface_t *surface = webkit_web_view_get_snapshot_finish(WEBKIT_WEB_VIEW(source), result, &err);
    if (!surface) {
        aurora_replay_event(&rt->replay, "screenshot", "FAILED", "webview snapshot unavailable");
        if (err) g_error_free(err);
        rt->replay_pending--;
        replay_update_label(rt);
        replay_review(rt);
        return;
    }
    GByteArray *png = g_byte_array_new();
    cairo_status_t cs = cairo_surface_write_to_png_stream(surface, replay_png_writer, png);
    cairo_surface_destroy(surface);
    if (cs != CAIRO_STATUS_SUCCESS || png->len == 0) {
        aurora_replay_event(&rt->replay, "screenshot", "FAILED", "image too large or not encodable");
        rt->replay.refused_shots++;
        g_byte_array_free(png, TRUE);
        rt->replay_pending--;
        replay_update_label(rt);
        replay_review(rt);
        return;
    }
    ShotJob *job = g_new0(ShotJob, 1);
    job->rt = rt;
    job->png = png;
    GTask *task = g_task_new(rt->window, NULL, shot_done, rt);
    g_task_set_task_data(task, job, NULL);
    g_task_run_in_thread(task, shot_thread);
    g_object_unref(task);
    replay_update_label(rt);
}

static gboolean on_replay_key_press(GtkWidget *widget, GdkEventKey *event, gpointer user_data) {
    (void)widget;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    int32_t action = AURORA_REPLAY_ACTION_NONE;
    if (aurora_replay_match(rt->replay_cfg, event->keyval, event->state, &action) != AURORA_REPLAY_OK) {
        return FALSE;
    }
    if (action == AURORA_REPLAY_ACTION_TOGGLE) {
        if (rt->replay.recording) replay_stop(rt, "user stopped recording", 0);
        else replay_start(rt);
        return TRUE;
    }
    if (action == AURORA_REPLAY_ACTION_SHOT && rt->replay.recording) {
        if (rt->replay_pending || rt->replay.shots >= AURORA_REPLAY_MAX_SHOTS) {
            rt->replay.refused_shots++;
            return TRUE;
        }
        rt->replay_pending++;
        webkit_web_view_get_snapshot(rt->webview, WEBKIT_SNAPSHOT_REGION_VISIBLE, WEBKIT_SNAPSHOT_OPTIONS_NONE,
                                     NULL, on_replay_snapshot_ready, rt);
        return TRUE;
    }
    return FALSE;   /* not ours: the page receives the key as usual */
}

static void on_replay_window_destroy(GtkWidget *widget, gpointer user_data) {
    (void)widget;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    if (rt->replay.recording) {
        aurora_replay_event(&rt->replay, "application_shutdown", "INTERRUPTED",
                            "window closed during recording; kept for review");
        replay_stop(rt, "recording ended with the window", 1);
    }
}

static void emit_perf_json(FusionRuntime *rt) {
    if (!rt->opts || !rt->opts->perf_log || rt->perf_emitted) return;
    rt->perf_emitted = 1;
    double base = rt->t_start_ms;
    fprintf(stderr,
            "{\"event\":\"aurora_fusion_perf\",\"gtk_init_ms\":%.2f,\"webview_init_ms\":%.2f,"
            "\"load_started_ms\":%.2f,\"load_committed_ms\":%.2f,\"load_finished_ms\":%.2f,"
            "\"app_ready_ms\":%.2f,\"borderless_active\":%u,\"decoration_fallback\":%u}\n",
            rt->t_gtk_init_ms - base,
            rt->t_webview_init_ms - base,
            rt->t_load_started_ms > 0 ? rt->t_load_started_ms - base : -1.0,
            rt->t_load_committed_ms > 0 ? rt->t_load_committed_ms - base : -1.0,
            rt->t_load_finished_ms > 0 ? rt->t_load_finished_ms - base : -1.0,
            rt->t_app_ready_ms > 0 ? rt->t_app_ready_ms - base : -1.0,
            (unsigned)rt->borderless_active,
            (unsigned)rt->decoration_fallback);
    fflush(stderr);
}

static void push_js_event(FusionRuntime *rt, const char *event_name, const char *json_payload) {
    if (!rt->webview || !event_name || !json_payload) return;
    size_t buf_len = strlen(event_name) + strlen(json_payload) + 128;
    char *script = (char *)malloc(buf_len);
    if (!script) return;
    snprintf(script, buf_len,
             "window.dispatchEvent(new CustomEvent('%s',{detail:%s}));",
             event_name, json_payload);
    webkit_web_view_evaluate_javascript(rt->webview, script, -1, NULL, NULL, NULL, NULL, NULL);
    free(script);
}

static void push_window_state(FusionRuntime *rt) {
    gint w = 0, h = 0;
    gtk_window_get_size(rt->window, &w, &h);
    const char *backend = "unknown";
    GdkDisplay *disp = gtk_widget_get_display(GTK_WIDGET(rt->window));
    if (disp) {
        const char *dn = G_OBJECT_TYPE_NAME(disp);
        if (dn && strstr(dn, "Wayland")) backend = "wayland";
        else if (dn && strstr(dn, "X11")) backend = "x11";
    }
    char json[256];
    snprintf(json, sizeof(json),
             "{\"maximized\":%s,\"fullscreen\":%s,\"focused\":%s,\"width\":%d,\"height\":%d,"
             "\"borderless\":%s,\"decorationFallback\":%s,\"backend\":\"%s\"}",
             rt->is_maximized ? "true" : "false",
             rt->is_fullscreen ? "true" : "false",
             rt->is_focused ? "true" : "false",
             w, h,
             rt->borderless_active ? "true" : "false",
             rt->decoration_fallback ? "true" : "false",
             backend);
    push_js_event(rt, "aurora:window-state", json);
}

static gboolean on_window_state_event(GtkWidget *widget, GdkEventWindowState *event, gpointer user_data) {
    (void)widget;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    rt->is_maximized = (event->new_window_state & GDK_WINDOW_STATE_MAXIMIZED) ? 1u : 0u;
    rt->is_fullscreen = (event->new_window_state & GDK_WINDOW_STATE_FULLSCREEN) ? 1u : 0u;
    rt->is_focused = (event->new_window_state & GDK_WINDOW_STATE_FOCUSED) ? 1u : 0u;
    if (rt->replay.recording) {
        gint w = 0, h = 0;
        gtk_window_get_size(rt->window, &w, &h);
        char det[128];
        snprintf(det, sizeof(det), "maximized=%u fullscreen=%u focused=%u size=%dx%d",
                 (unsigned)rt->is_maximized, (unsigned)rt->is_fullscreen, (unsigned)rt->is_focused,
                 (int)w, (int)h);
        aurora_replay_event(&rt->replay, "window_state", "COMPLETED", det);
    }
    push_window_state(rt);
    return FALSE;
}

static gboolean on_configure_event(GtkWidget *widget, GdkEventConfigure *event, gpointer user_data) {
    (void)widget;
    (void)event;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    if (rt->replay.recording) {
        gint w = 0, h = 0;
        gtk_window_get_size(rt->window, &w, &h);
        double now = aurora_fusion_monotonic_ms();
        if ((w != rt->replay_last_w || h != rt->replay_last_h) && (now - rt->replay_last_resize_ms >= 300.0)) {
            rt->replay_last_w = w;
            rt->replay_last_h = h;
            rt->replay_last_resize_ms = now;
            char det[64];
            snprintf(det, sizeof(det), "size=%dx%d", (int)w, (int)h);
            aurora_replay_event(&rt->replay, "window_resize", "COMPLETED", det);
        }
    }
    push_window_state(rt);
    return FALSE;
}

static gboolean on_button_press(GtkWidget *widget, GdkEventButton *event, gpointer user_data) {
    (void)widget;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    rt->last_press_button = event->button;
    rt->last_press_root_x = (gint)event->x_root;
    rt->last_press_root_y = (gint)event->y_root;
    rt->last_press_time = event->time;
    return FALSE; /* NEVER swallow clicks so interactive titlebar controls stay clickable! */
}

static void on_load_changed(WebKitWebView *web_view, WebKitLoadEvent load_event, gpointer user_data) {
    (void)web_view;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    double now = aurora_fusion_monotonic_ms();
    if (load_event == WEBKIT_LOAD_STARTED) {
        rt->t_load_started_ms = now;
        if (rt->replay.recording) aurora_replay_event(&rt->replay, "page_load", "STARTED", "load started");
    } else if (load_event == WEBKIT_LOAD_COMMITTED) {
        rt->t_load_committed_ms = now;
        if (rt->replay.recording) aurora_replay_event(&rt->replay, "page_load", "COMPLETED", "load committed");
    } else if (load_event == WEBKIT_LOAD_FINISHED) {
        rt->t_load_finished_ms = now;
        if (rt->replay.recording) aurora_replay_event(&rt->replay, "page_load", "COMPLETED", "load finished");
        push_window_state(rt);
    }
}

static gboolean on_load_failed(WebKitWebView *web_view, WebKitLoadEvent load_event,
                               const gchar *failing_uri, GError *error, gpointer user_data) {
    (void)web_view;
    (void)load_event;
    (void)failing_uri;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    if (rt->replay.recording) {
        char det[128];
        snprintf(det, sizeof(det), "load failed (code=%d)", error ? error->code : -1);
        aurora_replay_event(&rt->replay, "page_load", "FAILED", det);
    }
    return FALSE;
}

static char g_crash_marker_path[PATH_MAX];

static void write_str_fd(int fd, const char *s) {
    size_t len = 0;
    while (s[len]) len++;
    size_t off = 0;
    while (off < len) {
        ssize_t w = write(fd, s + off, len - off);
        if (w <= 0) break;
        off += (size_t)w;
    }
}

/* Strictly async-signal-safe: records only the signal name, never memory, registers, or env. */
static void on_fatal_crash_signal(int sig) {
    if (g_crash_marker_path[0] == '/') {
        int fd = open(g_crash_marker_path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
        if (fd >= 0) {
            const char *msg = "{\"schema\":1,\"signal_name\":\"FATAL\"}\n";
            if (sig == SIGSEGV) msg = "{\"schema\":1,\"signal_name\":\"SIGSEGV\"}\n";
            else if (sig == SIGABRT) msg = "{\"schema\":1,\"signal_name\":\"SIGABRT\"}\n";
            else if (sig == SIGBUS) msg = "{\"schema\":1,\"signal_name\":\"SIGBUS\"}\n";
            else if (sig == SIGILL) msg = "{\"schema\":1,\"signal_name\":\"SIGILL\"}\n";
            else if (sig == SIGFPE) msg = "{\"schema\":1,\"signal_name\":\"SIGFPE\"}\n";
            write_str_fd(fd, msg);
            close(fd);
        }
    }
    signal(sig, SIG_DFL);
    raise(sig);
}

static void replay_install_crash_handler(const AuroraReplayConfig *replay) {
    if (!replay || !replay->enabled || !replay->session_root || replay->session_root[0] != '/') return;
    int n = snprintf(g_crash_marker_path, sizeof(g_crash_marker_path), "%s/crash-marker.json", replay->session_root);
    if (n <= 0 || (size_t)n >= sizeof(g_crash_marker_path)) {
        g_crash_marker_path[0] = '\0';
        return;
    }
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_fatal_crash_signal;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = SA_NODEFER;
    sigaction(SIGSEGV, &sa, NULL);
    sigaction(SIGABRT, &sa, NULL);
    sigaction(SIGBUS, &sa, NULL);
    sigaction(SIGILL, &sa, NULL);
    sigaction(SIGFPE, &sa, NULL);
}

static gboolean check_previous_crash_idle(gpointer user_data) {
    FusionRuntime *rt = (FusionRuntime *)user_data;
    if (!rt->replay_cfg || !rt->replay_cfg->enabled || g_crash_marker_path[0] != '/') return G_SOURCE_REMOVE;
    if (rt->replay.recording || rt->replay_export_wanted || rt->replay_pending) return G_SOURCE_REMOVE;
    struct stat st;
    if (lstat(g_crash_marker_path, &st) != 0 || !S_ISREG(st.st_mode) || st.st_uid != getuid() || st.st_size > 512) {
        return G_SOURCE_REMOVE;
    }
    char buf[512];
    memset(buf, 0, sizeof(buf));
    int fd = open(g_crash_marker_path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    ssize_t got = 0;
    if (fd >= 0) {
        got = read(fd, buf, sizeof(buf) - 1);
        close(fd);
    }
    unlink(g_crash_marker_path);
    if (got <= 0) return G_SOURCE_REMOVE;
    const char *signame = "FATAL";
    if (strstr(buf, "SIGSEGV")) signame = "SIGSEGV";
    else if (strstr(buf, "SIGABRT")) signame = "SIGABRT";
    else if (strstr(buf, "SIGBUS")) signame = "SIGBUS";
    else if (strstr(buf, "SIGILL")) signame = "SIGILL";
    else if (strstr(buf, "SIGFPE")) signame = "SIGFPE";
    if (aurora_replay_session_open(rt->replay_cfg, &rt->replay) != AURORA_REPLAY_OK) return G_SOURCE_REMOVE;
    replay_format_utc(rt->replay_started_utc, sizeof(rt->replay_started_utc));
    replay_write_session_meta(rt, "previous run crashed");
    aurora_replay_sample(&rt->replay);
    char det[128];
    snprintf(det, sizeof(det), "previous run crashed (%s)", signame);
    aurora_replay_event(&rt->replay, "application_crash", "FAILED", det);
    replay_stop(rt, "previous run crashed", 0);
    return G_SOURCE_REMOVE;
}

static void on_web_process_terminated(WebKitWebView *web_view,
                                      WebKitWebProcessTerminationReason reason,
                                      gpointer user_data) {
    (void)web_view;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    if (!rt->replay_cfg || !rt->replay_cfg->enabled) return;
    const char *detail = "web process terminated";
    if (reason == WEBKIT_WEB_PROCESS_CRASHED) detail = "web process crashed";
    else if (reason == WEBKIT_WEB_PROCESS_EXCEEDED_MEMORY_LIMIT) detail = "web process exceeded memory limit";
    else if (reason == WEBKIT_WEB_PROCESS_TERMINATED_BY_API) detail = "web process terminated by api";
    if (!rt->replay.recording) {
        if (rt->replay_export_wanted || rt->replay_pending) return;
        if (aurora_replay_session_open(rt->replay_cfg, &rt->replay) != AURORA_REPLAY_OK) return;
        replay_format_utc(rt->replay_started_utc, sizeof(rt->replay_started_utc));
        replay_write_session_meta(rt, detail);
        aurora_replay_sample(&rt->replay);
    }
    aurora_replay_event(&rt->replay, "web_process", "FAILED", detail);
    if (reason != WEBKIT_WEB_PROCESS_TERMINATED_BY_API) {
        replay_stop(rt, detail, 0);
    }
}

static gboolean on_context_menu(WebKitWebView *web_view,
                                WebKitContextMenu *context_menu,
                                GdkEvent *event,
                                WebKitHitTestResult *hit_test_result,
                                gpointer user_data) {
    (void)web_view;
    (void)context_menu;
    (void)event;
    (void)hit_test_result;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    /* Suppress default context menu (incl. Inspect Element) in production mode. */
    return rt->cfg->dev_mode ? FALSE : TRUE;
}

static gboolean on_decide_policy(WebKitWebView *web_view,
                                 WebKitPolicyDecision *decision,
                                 WebKitPolicyDecisionType type,
                                 gpointer user_data) {
    (void)web_view;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    if (type == WEBKIT_POLICY_DECISION_TYPE_NEW_WINDOW_ACTION) {
        webkit_policy_decision_ignore(decision);
        return TRUE;
    }
    if (type == WEBKIT_POLICY_DECISION_TYPE_NAVIGATION_ACTION) {
        WebKitNavigationPolicyDecision *nd = WEBKIT_NAVIGATION_POLICY_DECISION(decision);
        WebKitNavigationAction *action = webkit_navigation_policy_decision_get_navigation_action(nd);
        WebKitURIRequest *req = webkit_navigation_action_get_request(action);
        const gchar *uri = webkit_uri_request_get_uri(req);
        if (!uri || aurora_fusion_check_navigation(rt->cfg, uri) != AURORA_FUSION_OK) {
            fprintf(stderr, "[aurora:fusion] blocked navigation to disallowed URI: %s\n", uri ? uri : "(null)");
            if (rt->replay.recording) {
                aurora_replay_event(&rt->replay, "navigation", "FAILED", "blocked navigation to disallowed URI");
            }
            webkit_policy_decision_ignore(decision);
            return TRUE;
        }
    }
    return FALSE;
}

/* Confined aurora://app/<path> URI scheme handler — ZERO TCP ports, ZERO HTTP bridge! */
static void on_aurora_uri_request(WebKitURISchemeRequest *request, gpointer user_data) {
    FusionRuntime *rt = (FusionRuntime *)user_data;
    if (rt->assets_root_fd < 0) {
        GError *err = g_error_new_literal(G_IO_ERROR, G_IO_ERROR_NOT_FOUND, "Assets root unavailable");
        webkit_uri_scheme_request_finish_error(request, err);
        g_error_free(err);
        return;
    }
    const gchar *raw_path = webkit_uri_scheme_request_get_path(request);
    if (!raw_path || raw_path[0] == '\0' || strcmp(raw_path, "/") == 0) {
        raw_path = "/index.html";
    }
    /* Strip leading '/' and reject query/fragment ambiguity. */
    while (*raw_path == '/') raw_path++;
    char rel[1024];
    size_t rlen = 0;
    while (raw_path[rlen] && raw_path[rlen] != '?' && raw_path[rlen] != '#' && rlen + 1 < sizeof(rel)) {
        rel[rlen] = raw_path[rlen];
        rlen++;
    }
    rel[rlen] = '\0';
    if (rlen == 0) {
        strcpy(rel, "index.html");
        rlen = strlen(rel);
    }

    AuroraFileStat st;
    int32_t fd = aurora_open_confined(rt->assets_root_fd, (const uint8_t *)rel, (uint64_t)rlen, 0, &st);
    if (fd < 0 || st.size > AURORA_FUSION_MAX_ASSET_BYTES) {
        if (fd >= 0) close(fd);
        if (rt->replay.recording) {
            aurora_replay_event(&rt->replay, "asset", "FAILED",
                                (fd == AURORA_OPEN_FORBIDDEN) ? "asset forbidden (403)" : "asset not found (404)");
        }
        const char *msg = "Not Found";
        GInputStream *stream = g_memory_input_stream_new_from_data(g_strdup(msg), (gssize)strlen(msg), g_free);
        WebKitURISchemeResponse *resp = webkit_uri_scheme_response_new(stream, (gint64)strlen(msg));
        webkit_uri_scheme_response_set_status(resp, (fd == AURORA_OPEN_FORBIDDEN) ? 403 : 404,
                                              (fd == AURORA_OPEN_FORBIDDEN) ? "Forbidden" : "Not Found");
        webkit_uri_scheme_response_set_content_type(resp, "text/plain; charset=utf-8");
        webkit_uri_scheme_request_finish_with_response(request, resp);
        g_object_unref(resp);
        g_object_unref(stream);
        return;
    }

    size_t fsize = (size_t)st.size;
    guint8 *buf = (guint8 *)g_malloc(fsize > 0 ? fsize : 1);
    size_t got = 0;
    while (got < fsize) {
        ssize_t n = read(fd, buf + got, fsize - got);
        if (n <= 0) break;
        got += (size_t)n;
    }
    close(fd);
    if (got != fsize) {
        g_free(buf);
        GError *err = g_error_new_literal(G_IO_ERROR, G_IO_ERROR_FAILED, "Asset read failed");
        webkit_uri_scheme_request_finish_error(request, err);
        g_error_free(err);
        return;
    }

    const char *mime = aurora_fusion_mime_for_path(rel);
    GInputStream *stream = g_memory_input_stream_new_from_data(buf, (gssize)fsize, g_free);
    WebKitURISchemeResponse *resp = webkit_uri_scheme_response_new(stream, (gint64)fsize);
    webkit_uri_scheme_response_set_status(resp, 200, "OK");
    webkit_uri_scheme_response_set_content_type(resp, mime);

    SoupMessageHeaders *hdrs = soup_message_headers_new(SOUP_MESSAGE_HEADERS_RESPONSE);
    soup_message_headers_append(hdrs, "Content-Type", mime);
    char clen[32];
    snprintf(clen, sizeof(clen), "%zu", fsize);
    soup_message_headers_append(hdrs, "Content-Length", clen);
    soup_message_headers_append(hdrs, "X-Content-Type-Options", "nosniff");
    soup_message_headers_append(hdrs, "Referrer-Policy", "no-referrer");
    if (strncmp(mime, "text/html", 9) == 0) {
        const char *csp = (rt->opts && rt->opts->csp_header) ? rt->opts->csp_header : DEFAULT_FUSION_CSP;
        soup_message_headers_append(hdrs, "Content-Security-Policy", csp);
    }
    webkit_uri_scheme_response_set_http_headers(resp, hdrs);
    webkit_uri_scheme_request_finish_with_response(request, resp);
    g_object_unref(resp);
    g_object_unref(stream);
}

/* Privacy-safe frontend telemetry injected ONLY when [replay] enabled = true.
 * Never captures input values, element text, console text, URLs, or stack dumps. */
static const char *AURORA_REPLAY_TELEMETRY_JS =
    "(function(){"
    "'use strict';"
    "var h=window.webkit&&window.webkit.messageHandlers&&window.webkit.messageHandlers.aurora_replay;"
    "if(!h)return;"
    "function safe(s){return typeof s==='string'?s.replace(/[^a-zA-Z0-9_-]/g,'').slice(0,32):'';}"
    "window.addEventListener('error',function(e){"
    "var n=(e&&e.error&&e.error.name)?safe(e.error.name):'Error';"
    "var ln=(e&&typeof e.lineno==='number')?(e.lineno|0):0;"
    "var col=(e&&typeof e.colno==='number')?(e.colno|0):0;"
    "h.postMessage({kind:'js_error',name:n||'Error',line:ln,col:col});"
    "},true);"
    "window.addEventListener('unhandledrejection',function(e){"
    "var r=e&&e.reason;"
    "var n=(r&&typeof r.name==='string')?safe(r.name):'UnhandledRejection';"
    "h.postMessage({kind:'promise_rejection',name:n||'UnhandledRejection'});"
    "});"
    "document.addEventListener('click',function(e){"
    "var t=e&&e.target;"
    "if(!t||!t.closest)return;"
    "var el=t.closest('button,a,[role=\"button\"],[role=\"tab\"],input,select,[data-instance]')||t;"
    "h.postMessage({kind:'ui_click',tag:safe((el.tagName||'').toLowerCase()),id:safe(el.id||''),role:safe(el.getAttribute&&el.getAttribute('role')||'')});"
    "},true);"
    "document.addEventListener('change',function(e){"
    "var el=e&&e.target;"
    "if(!el)return;"
    "h.postMessage({kind:'ui_change',tag:safe((el.tagName||'').toLowerCase()),id:safe(el.id||'')});"
    "},true);"
    "})();";

static void sanitize_js_token(const char *in, char *out, size_t cap) {
    size_t o = 0;
    for (size_t i = 0; in && in[i] && o + 1 < cap && i < 32; i++) {
        char c = in[i];
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-') {
            out[o++] = c;
        }
    }
    out[o] = '\0';
}

static void on_replay_telemetry_message(WebKitUserContentManager *mgr,
                                        WebKitJavascriptResult *js_result,
                                        gpointer user_data) {
    (void)mgr;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    if (!rt->replay_cfg || !rt->replay_cfg->enabled) return;
    JSCValue *val = webkit_javascript_result_get_js_value(js_result);
    if (!val || !jsc_value_is_object(val)) return;
    JSCValue *kv = jsc_value_object_get_property(val, "kind");
    if (!kv || !jsc_value_is_string(kv)) {
        if (kv) g_object_unref(kv);
        return;
    }
    gchar *kraw = jsc_value_to_string(kv);
    g_object_unref(kv);
    if (!kraw) return;

    if (strcmp(kraw, "js_error") == 0) {
        if (rt->replay.recording) {
            JSCValue *nv = jsc_value_object_get_property(val, "name");
            JSCValue *lv = jsc_value_object_get_property(val, "line");
            JSCValue *cv = jsc_value_object_get_property(val, "col");
            gchar *nraw = (nv && jsc_value_is_string(nv)) ? jsc_value_to_string(nv) : g_strdup("Error");
            int line = (lv && jsc_value_is_number(lv)) ? jsc_value_to_int32(lv) : 0;
            int col = (cv && jsc_value_is_number(cv)) ? jsc_value_to_int32(cv) : 0;
            char name[40];
            sanitize_js_token(nraw, name, sizeof(name));
            char det[128];
            snprintf(det, sizeof(det), "%s at line=%d col=%d", name[0] ? name : "Error", line, col);
            aurora_replay_event(&rt->replay, "js_error", "FAILED", det);
            g_free(nraw);
            if (nv) g_object_unref(nv);
            if (lv) g_object_unref(lv);
            if (cv) g_object_unref(cv);
        }
    } else if (strcmp(kraw, "promise_rejection") == 0) {
        if (rt->replay.recording) {
            JSCValue *nv = jsc_value_object_get_property(val, "name");
            gchar *nraw = (nv && jsc_value_is_string(nv)) ? jsc_value_to_string(nv) : g_strdup("UnhandledRejection");
            char name[40];
            sanitize_js_token(nraw, name, sizeof(name));
            char det[96];
            snprintf(det, sizeof(det), "unhandled %s", name[0] ? name : "Rejection");
            aurora_replay_event(&rt->replay, "promise_rejection", "FAILED", det);
            g_free(nraw);
            if (nv) g_object_unref(nv);
        }
    } else if (strcmp(kraw, "ui_click") == 0 && rt->replay.recording) {
        JSCValue *tv = jsc_value_object_get_property(val, "tag");
        JSCValue *iv = jsc_value_object_get_property(val, "id");
        JSCValue *rv = jsc_value_object_get_property(val, "role");
        gchar *traw = (tv && jsc_value_is_string(tv)) ? jsc_value_to_string(tv) : g_strdup("");
        gchar *iraw = (iv && jsc_value_is_string(iv)) ? jsc_value_to_string(iv) : g_strdup("");
        gchar *rraw = (rv && jsc_value_is_string(rv)) ? jsc_value_to_string(rv) : g_strdup("");
        char tag[40], id[40], role[40];
        sanitize_js_token(traw, tag, sizeof(tag));
        sanitize_js_token(iraw, id, sizeof(id));
        sanitize_js_token(rraw, role, sizeof(role));
        char det[160];
        if (id[0]) snprintf(det, sizeof(det), "click tag=%s id=%s", tag[0] ? tag : "el", id);
        else if (role[0]) snprintf(det, sizeof(det), "click tag=%s role=%s", tag[0] ? tag : "el", role);
        else snprintf(det, sizeof(det), "click tag=%s", tag[0] ? tag : "el");
        aurora_replay_event(&rt->replay, "ui_click", "COMPLETED", det);
        g_free(traw); g_free(iraw); g_free(rraw);
        if (tv) g_object_unref(tv);
        if (iv) g_object_unref(iv);
        if (rv) g_object_unref(rv);
    } else if (strcmp(kraw, "ui_change") == 0 && rt->replay.recording) {
        JSCValue *tv = jsc_value_object_get_property(val, "tag");
        JSCValue *iv = jsc_value_object_get_property(val, "id");
        gchar *traw = (tv && jsc_value_is_string(tv)) ? jsc_value_to_string(tv) : g_strdup("");
        gchar *iraw = (iv && jsc_value_is_string(iv)) ? jsc_value_to_string(iv) : g_strdup("");
        char tag[40], id[40];
        sanitize_js_token(traw, tag, sizeof(tag));
        sanitize_js_token(iraw, id, sizeof(id));
        char det[128];
        if (id[0]) snprintf(det, sizeof(det), "change tag=%s id=%s", tag[0] ? tag : "el", id);
        else snprintf(det, sizeof(det), "change tag=%s", tag[0] ? tag : "el");
        aurora_replay_event(&rt->replay, "ui_change", "COMPLETED", det);
        g_free(traw); g_free(iraw);
        if (tv) g_object_unref(tv);
        if (iv) g_object_unref(iv);
    }
    g_free(kraw);
}

static void on_ipc_message(WebKitUserContentManager *mgr,
                           WebKitJavascriptResult *js_result,
                           gpointer user_data) {
    (void)mgr;
    FusionRuntime *rt = (FusionRuntime *)user_data;
    JSCValue *val = webkit_javascript_result_get_js_value(js_result);
    if (!val || !jsc_value_is_object(val)) {
        fprintf(stderr, "[aurora:fusion] rejected malformed IPC payload (expected object)\n");
        return;
    }
    gchar *json_payload = jsc_value_to_json(val, 0);
    size_t payload_len = json_payload ? strlen(json_payload) : 0;
    if (json_payload) g_free(json_payload);
    if (payload_len == 0 || payload_len > AURORA_FUSION_MAX_IPC_BYTES) {
        fprintf(stderr, "[aurora:fusion] rejected IPC message with invalid/oversized payload (%zu bytes)\n", payload_len);
        return;
    }
    JSCValue *cap_val = jsc_value_object_get_property(val, "capability");
    if (!cap_val || !jsc_value_is_string(cap_val)) {
        if (cap_val) g_object_unref(cap_val);
        fprintf(stderr, "[aurora:fusion] rejected IPC message missing string capability id\n");
        return;
    }
    gchar *cap_str = jsc_value_to_string(cap_val);
    g_object_unref(cap_val);
    if (!cap_str) {
        return;
    }
    int32_t ok = aurora_fusion_check_capability(rt->cfg, cap_str, payload_len);
    if (ok != AURORA_FUSION_OK) {
        fprintf(stderr, "[aurora:fusion] denied IPC capability '%s'\n", cap_str);
        if (rt->replay.recording) {
            aurora_replay_event(&rt->replay, "ipc", "FAILED", "capability denied");
        }
        g_free(cap_str);
        return;
    }
    if (rt->replay.recording && strcmp(cap_str, "replay.toggle") != 0) {
        char idet[128];
        snprintf(idet, sizeof(idet), "capability=%s", cap_str);
        aurora_replay_event(&rt->replay, "ipc", "COMPLETED", idet);
    }

    if (strcmp(cap_str, "window.minimize") == 0) {
        gtk_window_iconify(rt->window);
    } else if (strcmp(cap_str, "window.toggle_maximize") == 0) {
        if (rt->is_maximized) gtk_window_unmaximize(rt->window);
        else gtk_window_maximize(rt->window);
    } else if (strcmp(cap_str, "window.toggle_fullscreen") == 0) {
        if (rt->is_fullscreen) gtk_window_unfullscreen(rt->window);
        else gtk_window_fullscreen(rt->window);
    } else if (strcmp(cap_str, "window.close") == 0) {
        gtk_widget_destroy(GTK_WIDGET(rt->window));
    } else if (strcmp(cap_str, "window.begin_drag") == 0) {
        if (!rt->is_maximized && !rt->is_fullscreen && rt->last_press_button == 1) {
            gtk_window_begin_move_drag(rt->window, 1,
                                       rt->last_press_root_x,
                                       rt->last_press_root_y,
                                       rt->last_press_time);
        }
    } else if (strcmp(cap_str, "window.get_state") == 0) {
        push_window_state(rt);
    } else if (strcmp(cap_str, "app.ready") == 0) {
        rt->t_app_ready_ms = aurora_fusion_monotonic_ms();
        emit_perf_json(rt);
        push_window_state(rt);
    } else if (strcmp(cap_str, "app.get_info") == 0) {
        char info[384];
        snprintf(info, sizeof(info),
                 "{\"framework\":\"Aurora Fusion\",\"webkit\":\"%u.%u.%u\",\"gtk\":\"%u.%u.%u\","
                 "\"borderless\":%s,\"decorationFallback\":%s}",
                 webkit_get_major_version(), webkit_get_minor_version(), webkit_get_micro_version(),
                 gtk_get_major_version(), gtk_get_minor_version(), gtk_get_micro_version(),
                 rt->borderless_active ? "true" : "false",
                 rt->decoration_fallback ? "true" : "false");
        push_js_event(rt, "aurora:app-info", info);
    } else if (strcmp(cap_str, "settings.load") == 0) {
        const char *app_id = (rt->opts && rt->opts->app_id) ? rt->opts->app_id : "aurora-app";
        char buf[AURORA_FUSION_MAX_SETTINGS_BYTES + 1];
        int32_t recovered = 0;
        const char *fb = "{}";
        if (aurora_fusion_settings_load_safe(app_id, fb, buf, sizeof(buf), &recovered) == AURORA_FUSION_OK) {
            if (rt->replay.recording) {
                aurora_replay_event(&rt->replay, "settings", "COMPLETED",
                                    recovered ? "settings recovered from fallback" : "settings loaded");
            }
            char ev[AURORA_FUSION_MAX_SETTINGS_BYTES + 64];
            snprintf(ev, sizeof(ev), "{\"data\":%s,\"recovered\":%s}", buf, recovered ? "true" : "false");
            push_js_event(rt, "aurora:settings", ev);
        }
    } else if (strcmp(cap_str, "settings.save") == 0) {
        const char *app_id = (rt->opts && rt->opts->app_id) ? rt->opts->app_id : "aurora-app";
        JSCValue *data_val = jsc_value_object_get_property(val, "data");
        if (data_val && jsc_value_is_object(data_val)) {
            gchar *data_json = jsc_value_to_json(data_val, 0);
            if (data_json) {
                int32_t src = aurora_fusion_settings_save_atomic(app_id, data_json, strlen(data_json));
                if (src != AURORA_FUSION_OK) {
                    fprintf(stderr, "[aurora:fusion] rejected settings.save (%d)\n", src);
                    if (rt->replay.recording) aurora_replay_event(&rt->replay, "settings", "FAILED", "save rejected");
                    push_js_event(rt, "aurora:settings-saved", "{\"ok\":false}");
                } else {
                    if (rt->replay.recording) aurora_replay_event(&rt->replay, "settings", "COMPLETED", "settings saved");
                    push_js_event(rt, "aurora:settings-saved", "{\"ok\":true}");
                }
                g_free(data_json);
            }
        } else {
            fprintf(stderr, "[aurora:fusion] rejected settings.save missing object data\n");
            push_js_event(rt, "aurora:settings-saved", "{\"ok\":false}");
        }
        if (data_val) g_object_unref(data_val);
    } else if (strcmp(cap_str, "replay.toggle") == 0) {
        replay_toggle(rt);
    } else if (strcmp(cap_str, "dialog.alert") == 0) {
        JSCValue *msg_val = jsc_value_object_get_property(val, "message");
        gchar *msg_str = (msg_val && jsc_value_is_string(msg_val)) ? jsc_value_to_string(msg_val) : g_strdup("");
        if (msg_val) g_object_unref(msg_val);
        GtkWidget *dlg = gtk_message_dialog_new(
            rt->window,
            GTK_DIALOG_DESTROY_WITH_PARENT,
            GTK_MESSAGE_INFO,
            GTK_BUTTONS_OK,
            "%s",
            msg_str ? msg_str : "");
        gtk_dialog_run(GTK_DIALOG(dlg));
        gtk_widget_destroy(dlg);
        g_free(msg_str);
    }
    g_free(cap_str);
}

static gboolean on_auto_close_timer(gpointer user_data) {
    FusionRuntime *rt = (FusionRuntime *)user_data;
    emit_perf_json(rt);
    gtk_widget_destroy(GTK_WIDGET(rt->window));
    return G_SOURCE_REMOVE;
}

static volatile sig_atomic_t g_dev_reload_requested = 0;

static void on_dev_reload_signal(int sig) {
    (void)sig;
    g_dev_reload_requested = 1;
}

static gboolean on_dev_reload_tick(gpointer user_data) {
    FusionRuntime *rt = (FusionRuntime *)user_data;
    if (g_dev_reload_requested) {
        g_dev_reload_requested = 0;
        if (rt->webview) {
            webkit_web_view_reload_bypass_cache(rt->webview);
        }
    }
    return G_SOURCE_CONTINUE;
}

int32_t aurora_fusion_run_recording(const AuroraFusionConfig *cfg, const AuroraFusionDesktopOpts *opts,
                                    const AuroraReplayConfig *replay) {
    double t_start = aurora_fusion_monotonic_ms();
    int32_t vc = aurora_fusion_validate_config(cfg);
    if (vc != AURORA_FUSION_OK) {
        return vc;
    }
    if (opts && opts->app_id && aurora_fusion_validate_app_id(opts->app_id) != AURORA_FUSION_OK) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    if (!gtk_init_check(NULL, NULL)) {
        return AURORA_FUSION_ERR_UNSUPPORTED;
    }
    double t_gtk = aurora_fusion_monotonic_ms();

    int32_t assets_root_fd = -1;
    if (opts && opts->assets_dir && opts->assets_dir[0] != '\0') {
        assets_root_fd = aurora_open_dir(opts->assets_dir);
        if (assets_root_fd < 0) {
            fprintf(stderr, "[aurora:fusion] error: assets_dir '%s' could not be opened\n", opts->assets_dir);
            return AURORA_FUSION_ERR_IO;
        }
    }

    GtkWidget *window = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(window), cfg->title);
    gtk_window_set_default_size(GTK_WINDOW(window), cfg->width, cfg->height);
    gtk_window_set_resizable(GTK_WINDOW(window), cfg->resizable ? TRUE : FALSE);
    gtk_window_set_position(GTK_WINDOW(window), GTK_WIN_POS_CENTER);

    if (opts && opts->min_width > 0 && opts->min_height > 0) {
        GdkGeometry geom;
        memset(&geom, 0, sizeof(geom));
        geom.min_width = opts->min_width;
        geom.min_height = opts->min_height;
        gtk_window_set_geometry_hints(GTK_WINDOW(window), NULL, &geom, GDK_HINT_MIN_SIZE);
    }

    if (opts && opts->icon_path && opts->icon_path[0] != '\0') {
        GError *ierr = NULL;
        if (!gtk_window_set_icon_from_file(GTK_WINDOW(window), opts->icon_path, &ierr)) {
            if (ierr) {
                fprintf(stderr, "[aurora:fusion] warning: icon load failed: %s\n", ierr->message);
                g_error_free(ierr);
            }
        }
    }

    uint8_t borderless_active = 0;
    uint8_t decoration_fallback = 0;
    if (opts && opts->borderless) {
        GdkScreen *screen = gtk_widget_get_screen(window);
        GdkVisual *visual = screen ? gdk_screen_get_rgba_visual(screen) : NULL;
        gboolean composited = screen ? gdk_screen_is_composited(screen) : FALSE;
        if (visual && composited && opts->rounded_corners) {
            gtk_widget_set_visual(window, visual);
            gtk_widget_set_app_paintable(window, TRUE);
        }
        gtk_window_set_decorated(GTK_WINDOW(window), FALSE);
        borderless_active = 1;
        if (!composited) {
            decoration_fallback = 0; /* borderless still active, corners fall back to square */
        }
    }

    WebKitWebContext *wctx = webkit_web_context_new();
    WebKitUserContentManager *ucm = webkit_user_content_manager_new();
    WebKitSettings *settings = webkit_settings_new();
    webkit_settings_set_enable_developer_extras(settings, cfg->dev_mode ? TRUE : FALSE);
    webkit_settings_set_javascript_can_access_clipboard(settings, cfg->allow_clipboard ? TRUE : FALSE);
    webkit_settings_set_javascript_can_open_windows_automatically(settings, FALSE);
    webkit_settings_set_allow_file_access_from_file_urls(settings, FALSE);
    webkit_settings_set_allow_universal_access_from_file_urls(settings, FALSE);
    webkit_settings_set_enable_page_cache(settings, FALSE);
    webkit_settings_set_enable_webgl(settings, FALSE);
    webkit_settings_set_enable_media_stream(settings, FALSE);
    webkit_settings_set_enable_write_console_messages_to_stdout(settings, cfg->dev_mode ? TRUE : FALSE);

    GtkWidget *webview = g_object_new(
        WEBKIT_TYPE_WEB_VIEW,
        "web-context", wctx,
        "user-content-manager", ucm,
        "settings", settings,
        NULL);

    GdkRGBA bg_col = { 0.06, 0.05, 0.06, (opts && opts->borderless && opts->rounded_corners) ? 0.0 : 1.0 };
    webkit_web_view_set_background_color(WEBKIT_WEB_VIEW(webview), &bg_col);

    FusionRuntime rt;
    memset(&rt, 0, sizeof(rt));
    rt.cfg = cfg;
    rt.opts = opts;
    rt.window = GTK_WINDOW(window);
    rt.webview = WEBKIT_WEB_VIEW(webview);
    rt.assets_root_fd = assets_root_fd;
    rt.borderless_active = borderless_active;
    rt.decoration_fallback = decoration_fallback;
    rt.t_start_ms = t_start;
    rt.t_gtk_init_ms = t_gtk;
    rt.t_webview_init_ms = aurora_fusion_monotonic_ms();

    /* Register zero-port confined aurora:// custom URI scheme. */
    if (assets_root_fd >= 0) {
        webkit_web_context_register_uri_scheme(wctx, "aurora", on_aurora_uri_request, &rt, NULL);
        WebKitSecurityManager *sm = webkit_web_context_get_security_manager(wctx);
        webkit_security_manager_register_uri_scheme_as_secure(sm, "aurora");
        webkit_security_manager_register_uri_scheme_as_cors_enabled(sm, "aurora");
    }

    g_signal_connect(ucm, "script-message-received::aurora", G_CALLBACK(on_ipc_message), &rt);
    webkit_user_content_manager_register_script_message_handler(ucm, "aurora");
    g_signal_connect(webview, "decide-policy", G_CALLBACK(on_decide_policy), &rt);
    g_signal_connect(webview, "context-menu", G_CALLBACK(on_context_menu), &rt);
    g_signal_connect(webview, "load-changed", G_CALLBACK(on_load_changed), &rt);
    g_signal_connect(webview, "button-press-event", G_CALLBACK(on_button_press), &rt);
    g_signal_connect(window, "window-state-event", G_CALLBACK(on_window_state_event), &rt);
    g_signal_connect(window, "configure-event", G_CALLBACK(on_configure_event), &rt);
    g_signal_connect(window, "destroy", G_CALLBACK(gtk_main_quit), NULL);

    if (replay && replay->enabled) {
        /* Replay is active only when the build enabled it. The indicator is a child of the web view overlay. */
        rt.replay_cfg = replay;
        GtkWidget *overlay = gtk_overlay_new();
        gtk_container_add(GTK_CONTAINER(overlay), webview);
        GtkWidget *label = gtk_label_new("");
        gtk_widget_set_halign(label, GTK_ALIGN_END);
        gtk_widget_set_valign(label, GTK_ALIGN_START);
        gtk_widget_set_margin_top(label, 8);
        gtk_widget_set_margin_end(label, 8);
        gtk_widget_set_can_focus(label, FALSE);
        gtk_widget_set_name(label, "aurora-replay-indicator");
        GtkCssProvider *css = gtk_css_provider_new();
        gtk_css_provider_load_from_data(css,
            "#aurora-replay-indicator { background-color: #b3261e; color: #ffffff; font-weight: bold;"
            " font-size: 13px; padding: 6px 12px; border-radius: 8px; }", -1, NULL);
        gtk_style_context_add_provider_for_screen(gdk_screen_get_default(), GTK_STYLE_PROVIDER(css),
                                                  GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
        g_object_unref(css);
        gtk_overlay_add_overlay(GTK_OVERLAY(overlay), label);
        gtk_widget_set_no_show_all(label, TRUE);
        rt.replay_label = label;
        g_signal_connect(ucm, "script-message-received::aurora_replay", G_CALLBACK(on_replay_telemetry_message), &rt);
        webkit_user_content_manager_register_script_message_handler(ucm, "aurora_replay");
        WebKitUserScript *rscript = webkit_user_script_new(
            AURORA_REPLAY_TELEMETRY_JS,
            WEBKIT_USER_CONTENT_INJECT_TOP_FRAME,
            WEBKIT_USER_SCRIPT_INJECT_AT_DOCUMENT_START,
            NULL, NULL);
        webkit_user_content_manager_add_script(ucm, rscript);
        webkit_user_script_unref(rscript);
        g_signal_connect(webview, "load-failed", G_CALLBACK(on_load_failed), &rt);
        g_signal_connect(webview, "web-process-terminated", G_CALLBACK(on_web_process_terminated), &rt);
        g_signal_connect(window, "key-press-event", G_CALLBACK(on_replay_key_press), &rt);
        g_signal_connect(window, "destroy", G_CALLBACK(on_replay_window_destroy), &rt);
        replay_install_crash_handler(replay);
        gtk_container_add(GTK_CONTAINER(window), overlay);
    } else {
        gtk_container_add(GTK_CONTAINER(window), webview);
    }
    if (opts && opts->start_fullscreen) {
        gtk_window_fullscreen(GTK_WINDOW(window));
    }
    webkit_web_view_load_uri(WEBKIT_WEB_VIEW(webview), cfg->start_url);
    gtk_widget_show_all(window);
    if (replay && replay->enabled) {
        g_idle_add(check_previous_crash_idle, &rt);
    }

    guint timer_id = 0;
    if (opts && opts->auto_close_ms > 0) {
        timer_id = g_timeout_add(opts->auto_close_ms, on_auto_close_timer, &rt);
    }
    guint reload_timer_id = 0;
    if (cfg->dev_mode) {
        struct sigaction rsa;
        memset(&rsa, 0, sizeof(rsa));
        rsa.sa_handler = on_dev_reload_signal;
        sigaction(SIGUSR1, &rsa, NULL);
        reload_timer_id = g_timeout_add(150, on_dev_reload_tick, &rt);
    }

    gtk_main();

    if (reload_timer_id > 0 && g_main_context_find_source_by_id(NULL, reload_timer_id)) {
        g_source_remove(reload_timer_id);
    }
    if (timer_id > 0 && g_main_context_find_source_by_id(NULL, timer_id)) {
        g_source_remove(timer_id);
    }
    if (rt.replay_tick_id != 0) {
        g_source_remove(rt.replay_tick_id);
        rt.replay_tick_id = 0;
    }
    if (assets_root_fd >= 0) {
        close(assets_root_fd);
    }
    g_object_unref(settings);
    g_object_unref(ucm);
    g_object_unref(wctx);
    return AURORA_FUSION_OK;
}

int32_t aurora_fusion_run_v2(const AuroraFusionConfig *cfg, const AuroraFusionDesktopOpts *opts) {
    return aurora_fusion_run_recording(cfg, opts, NULL);
}

int32_t aurora_fusion_run(const AuroraFusionConfig *cfg) {
    return aurora_fusion_run_v2(cfg, NULL);
}

#else

int32_t aurora_fusion_run_recording(const AuroraFusionConfig *cfg, const AuroraFusionDesktopOpts *opts,
                                    const AuroraReplayConfig *replay) {
    (void)cfg;
    (void)opts;
    (void)replay;
    return AURORA_FUSION_ERR_UNSUPPORTED;
}

int32_t aurora_fusion_run_v2(const AuroraFusionConfig *cfg, const AuroraFusionDesktopOpts *opts) {
    (void)cfg;
    (void)opts;
    return AURORA_FUSION_ERR_UNSUPPORTED;
}

int32_t aurora_fusion_run(const AuroraFusionConfig *cfg) {
    return aurora_fusion_run_v2(cfg, NULL);
}

#endif /* AURORA_FUSION_ENABLE_WEBKIT */

#endif /* !_WIN32 */
