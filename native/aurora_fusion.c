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
} FusionRuntime;

/* ---- Replay: application-window shortcuts, indicator and capture (ADR-020) ---- */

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
    replay_update_label(rt);
    if (!rt->replay.recording) {
        rt->replay_tick_id = 0;
        return G_SOURCE_REMOVE;
    }
    return G_SOURCE_CONTINUE;
}

static void replay_start(FusionRuntime *rt) {
    if (aurora_replay_session_open(rt->replay_cfg, &rt->replay) != AURORA_REPLAY_OK) {
        fprintf(stderr, "[aurora:replay] could not start a recording session (directory or permissions)\n");
        return;
    }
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
    char path[700];
    int32_t rc;
} ExportJob;

typedef struct {
    const AuroraReplayConfig *cfg;
    char path[700];
    int32_t rc;
} SendJob;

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
    g_task_return_boolean(task, TRUE);
}

/* Starts the export on a worker thread once no capture is pending. The window thread only logs the result. */
static void replay_start_export(FusionRuntime *rt) {
    rt->replay_export_wanted = 0;
    ExportJob *job = g_new0(ExportJob, 1);
    job->cfg = rt->replay_cfg;
    snprintf(job->dir, sizeof(job->dir), "%s", rt->replay.dir);
    job->dropped = rt->replay.dropped_events;
    job->refused = rt->replay.refused_shots;
    job->include_shots = rt->replay_include_shots;
    GTask *task = g_task_new(rt->window, NULL, export_done, rt);
    g_task_set_task_data(task, job, g_free);
    g_task_run_in_thread(task, export_thread);
    g_object_unref(task);
}

static void send_thread(GTask *task, gpointer src, gpointer data, GCancellable *cancellable) {
    (void)src;
    (void)cancellable;
    SendJob *job = data;
    job->rc = aurora_replay_send_run(job->cfg, job->path);
    g_task_return_boolean(task, TRUE);
}

static void send_done(GObject *src, GAsyncResult *res, gpointer user_data) {
    (void)src;
    (void)user_data;
    SendJob *job = g_task_get_task_data(G_TASK(res));
    FusionRuntime *rt = g_object_get_data(G_OBJECT(res), "aurora-rt");
    if (job->rc == AURORA_REPLAY_OK) {
        fprintf(stderr, "[aurora:replay] report sent to the developer\n");
        if (rt) replay_message(rt, GTK_MESSAGE_INFO, "The report was sent to the app's developer.");
    } else {
        fprintf(stderr, "[aurora:replay] report not sent; kept at %s\n", job->path);
        if (rt) {
            char text[900];
            snprintf(text, sizeof(text), "The report could not be sent. It is saved at:\n%s\n\n"
                     "You can send that file to the developer yourself.", job->path);
            replay_message(rt, GTK_MESSAGE_WARNING, text);
        }
    }
}

/* Export finished (window thread). Shows where the report is saved. If the developer turned on auto_send, sends
 * it on a worker thread; otherwise the user shares the file. Nothing is uploaded by default. */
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
    fprintf(stderr, "[aurora:replay] recording stopped; export ready at %s\n", job->path);
    if (rt->replay_cfg && rt->replay_cfg->auto_send) {
        SendJob *send = g_new0(SendJob, 1);
        send->cfg = rt->replay_cfg;
        snprintf(send->path, sizeof(send->path), "%s", job->path);
        GTask *task = g_task_new(rt->window, NULL, send_done, NULL);
        g_object_set_data(G_OBJECT(task), "aurora-rt", rt);
        g_task_set_task_data(task, send, g_free);
        g_task_run_in_thread(task, send_thread);
        g_object_unref(task);
        return;
    }
    char text[900];
    snprintf(text, sizeof(text), "Report saved:\n%s\n\nSend this file to the app's developer yourself. "
             "Nothing has been uploaded.", job->path);
    replay_message(rt, GTK_MESSAGE_INFO, text);
}

/* Optional note from the user, shown when they stop recording. Nothing is uploaded; the note is saved with the
 * report on this computer. Skipping is always possible. */
static int replay_ask_note(FusionRuntime *rt) {
    GtkWidget *dlg = gtk_dialog_new_with_buttons("Add a note to this report?", rt->window, GTK_DIALOG_MODAL,
                                                 "Skip", GTK_RESPONSE_CANCEL, "Save note", GTK_RESPONSE_OK, NULL);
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
    GtkWidget *shots = gtk_check_button_new_with_label("Include screenshots in the report (off by default)");
    gtk_box_pack_start(GTK_BOX(box), shots, FALSE, FALSE, 6);
    gtk_widget_show_all(dlg);
    gint response = gtk_dialog_run(GTK_DIALOG(dlg));
    int include = gtk_toggle_button_get_active(GTK_TOGGLE_BUTTON(shots)) ? 1 : 0;
    if (response == GTK_RESPONSE_OK) {
        GtkTextBuffer *buf = gtk_text_view_get_buffer(GTK_TEXT_VIEW(view));
        GtkTextIter start, end;
        gtk_text_buffer_get_bounds(buf, &start, &end);
        gchar *text = gtk_text_buffer_get_text(buf, &start, &end, FALSE);
        if (text) {
            aurora_replay_write_note(&rt->replay, text);   /* cleaned and size-limited in the core */
            g_free(text);
        }
    }
    gtk_widget_destroy(dlg);
    return include;
}

/* Toggle used by the keyboard shortcut and by the developer's button (capability replay.toggle). */
static void replay_toggle(FusionRuntime *rt) {
    if (!rt->replay_cfg || !rt->replay_cfg->enabled) return;
    if (rt->replay.recording) replay_stop(rt, "user stopped recording", 0);
    else replay_start(rt);
}

/* Stops recording. sync = 1 is used only while the window is closing: it waits for pending captures to
 * finish, then exports on the calling thread. Otherwise the export runs on a worker thread. */
static void replay_stop(FusionRuntime *rt, const char *reason, int sync) {
    if (!rt->replay.recording) return;
    aurora_replay_event(&rt->replay, "recording", "COMPLETED", reason);
    aurora_replay_session_stop(&rt->replay);
    replay_update_label(rt);
    if (rt->replay_tick_id != 0) {
        g_source_remove(rt->replay_tick_id);
        rt->replay_tick_id = 0;
    }
    rt->replay_include_shots = sync ? 0 : replay_ask_note(rt);
    rt->replay_export_wanted = 1;
    if (sync) {
        if (rt->replay_pending > 0) {
            fprintf(stderr, "[aurora:replay] window closed with %d capture(s) still processing; they are not kept\n",
                    rt->replay_pending);
        }
        char path[700];
        if (aurora_replay_export(rt->replay_cfg, &rt->replay, rt->replay_include_shots, path, sizeof(path)) == AURORA_REPLAY_OK) {
            fprintf(stderr, "[aurora:replay] recording stopped; export ready at %s\n", path);
        } else {
            fprintf(stderr, "[aurora:replay] recording stopped; export refused, session kept at %s\n", rt->replay.dir);
        }
        rt->replay_export_wanted = 0;
    } else if (rt->replay_pending == 0) {
        replay_start_export(rt);
    }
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
    if (rt->replay_export_wanted && rt->replay_pending == 0) {
        replay_start_export(rt);
    }
}

/* Snapshot ready (window thread). The PNG goes to a worker thread for sanitising, so the window never waits on
 * the Python helper. The result is written back on the window thread. */
static void on_replay_snapshot_ready(GObject *source, GAsyncResult *result, gpointer user_data) {
    FusionRuntime *rt = (FusionRuntime *)user_data;
    GError *err = NULL;
    cairo_surface_t *surface = webkit_web_view_get_snapshot_finish(WEBKIT_WEB_VIEW(source), result, &err);
    if (!surface) {
        aurora_replay_event(&rt->replay, "screenshot", "FAILED", "webview snapshot unavailable");
        if (err) g_error_free(err);
        replay_update_label(rt);
        return;
    }
    GByteArray *png = g_byte_array_new();
    cairo_status_t cs = cairo_surface_write_to_png_stream(surface, replay_png_writer, png);
    cairo_surface_destroy(surface);
    if (cs != CAIRO_STATUS_SUCCESS || png->len == 0) {
        aurora_replay_event(&rt->replay, "screenshot", "FAILED", "image too large or not encodable");
        rt->replay.refused_shots++;
        g_byte_array_free(png, TRUE);
        replay_update_label(rt);
        return;
    }
    ShotJob *job = g_new0(ShotJob, 1);
    job->rt = rt;
    job->png = png;
    rt->replay_pending++;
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
    push_window_state(rt);
    return FALSE;
}

static gboolean on_configure_event(GtkWidget *widget, GdkEventConfigure *event, gpointer user_data) {
    (void)widget;
    (void)event;
    FusionRuntime *rt = (FusionRuntime *)user_data;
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
    } else if (load_event == WEBKIT_LOAD_COMMITTED) {
        rt->t_load_committed_ms = now;
    } else if (load_event == WEBKIT_LOAD_FINISHED) {
        rt->t_load_finished_ms = now;
        push_window_state(rt);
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
        g_free(cap_str);
        return;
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
                    push_js_event(rt, "aurora:settings-saved", "{\"ok\":false}");
                } else {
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
        g_signal_connect(window, "key-press-event", G_CALLBACK(on_replay_key_press), &rt);
        g_signal_connect(window, "destroy", G_CALLBACK(on_replay_window_destroy), &rt);
        gtk_container_add(GTK_CONTAINER(window), overlay);
    } else {
        gtk_container_add(GTK_CONTAINER(window), webview);
    }
    if (opts && opts->start_fullscreen) {
        gtk_window_fullscreen(GTK_WINDOW(window));
    }
    webkit_web_view_load_uri(WEBKIT_WEB_VIEW(webview), cfg->start_url);
    gtk_widget_show_all(window);

    guint timer_id = 0;
    if (opts && opts->auto_close_ms > 0) {
        timer_id = g_timeout_add(opts->auto_close_ms, on_auto_close_timer, &rt);
    }

    gtk_main();

    if (timer_id > 0) {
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
