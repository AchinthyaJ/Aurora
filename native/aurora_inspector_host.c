/* Standalone Aurora Replay Inspector GUI host (zero-port, zero-arthac, zero-project).
 * Serves only trusted installed inspector UI assets and process-isolated decoded report data
 * over the confined aurora://app/ custom URI scheme. */
#include "aurora_sys.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <gtk/gtk.h>
#include <limits.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#include <webkit2/webkit2.h>

#define INSPECTOR_MAX_ASSET_BYTES (16u * 1024u * 1024u)
#define INSPECTOR_MAX_DATA_BYTES  (48u * 1024u * 1024u)

static const char *INSPECTOR_CSP =
    "default-src 'none'; style-src aurora:; script-src aurora:; img-src aurora:; "
    "connect-src aurora:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

static char g_insp_cleanup_dir[PATH_MAX];

static void on_insp_term_signal(int sig) {
    (void)sig;
    gtk_main_quit();
}

typedef struct {
    char self_exe[PATH_MAX];
    char assets_dir[PATH_MAX];
    char icon_path[PATH_MAX];
    char initial_report[PATH_MAX];
    char report_dir[PATH_MAX];
    int32_t assets_fd;
    int32_t report_fd;
    GtkWindow *window;
    WebKitWebView *webview;
    int ready;
    char pending_err[512];
} InspectorApp;

static int copy_slice(const uint8_t *ptr, size_t len, char *out, size_t cap) {
    if (len >= cap) return -1;
    if (len > 0 && ptr) memcpy(out, ptr, len);
    out[len] = '\0';
    return 0;
}

static void remove_temp_dir(const char *path) {
    if (!path || path[0] == '\0') return;
    DIR *d = opendir(path);
    if (d) {
        struct dirent *e;
        while ((e = readdir(d)) != NULL) {
            if (strcmp(e->d_name, ".") == 0 || strcmp(e->d_name, "..") == 0) continue;
            char p[PATH_MAX + 300];
            int n = snprintf(p, sizeof(p), "%s/%s", path, e->d_name);
            if (n > 0 && (size_t)n < sizeof(p)) unlink(p);
        }
        closedir(d);
    }
    rmdir(path);
}

static int is_shot_file(const char *rel) {
    if (strlen(rel) != 12) return 0;
    if (strncmp(rel, "shot-", 5) != 0 || strcmp(rel + 8, ".png") != 0) return 0;
    return rel[5] >= '0' && rel[5] <= '9' && rel[6] >= '0' && rel[6] <= '9' && rel[7] >= '0' && rel[7] <= '9';
}

static const char *mime_for_rel(const char *rel) {
    size_t n = strlen(rel);
    if (n >= 5 && strcmp(rel + n - 5, ".html") == 0) return "text/html; charset=utf-8";
    if (n >= 3 && strcmp(rel + n - 3, ".js") == 0) return "application/javascript; charset=utf-8";
    if (n >= 4 && strcmp(rel + n - 4, ".css") == 0) return "text/css; charset=utf-8";
    if (n >= 5 && strcmp(rel + n - 5, ".json") == 0) return "application/json; charset=utf-8";
    if (n >= 4 && strcmp(rel + n - 4, ".png") == 0) return "image/png";
    return "application/octet-stream";
}

static void push_event(InspectorApp *app, const char *name, const char *json_detail) {
    if (!app->webview || !name || !json_detail) return;
    size_t cap = strlen(name) + strlen(json_detail) + 128;
    char *script = malloc(cap);
    if (!script) return;
    snprintf(script, cap, "window.dispatchEvent(new CustomEvent('%s',{detail:%s}));", name, json_detail);
    webkit_web_view_evaluate_javascript(app->webview, script, -1, NULL, NULL, NULL, NULL, NULL);
    free(script);
}

static void push_error(InspectorApp *app, const char *msg) {
    char safe[640];
    size_t o = 0;
    safe[o++] = '{';
    const char *k = "\"message\":\"";
    memcpy(safe + o, k, strlen(k));
    o += strlen(k);
    for (size_t i = 0; msg && msg[i] && o + 8 < sizeof(safe); i++) {
        unsigned char c = (unsigned char)msg[i];
        if (c < 0x20 || c == 0x7f) c = ' ';
        if (c == '"' || c == '\\') safe[o++] = '\\';
        safe[o++] = (char)c;
    }
    safe[o++] = '"';
    safe[o++] = '}';
    safe[o] = '\0';
    if (app->ready) {
        push_event(app, "aurora:report-error", safe);
    } else {
        snprintf(app->pending_err, sizeof(app->pending_err), "%s", msg ? msg : "failed to load report");
    }
}

/* Process-isolated decoding: invokes <self_exe> --decode <path> <tmp_dir>. */
static int load_report_file(InspectorApp *app, const char *path) {
    if (!path || path[0] == '\0') return -1;
    char tmpl[] = "/tmp/aurora-insp-XXXXXX";
    if (!mkdtemp(tmpl)) {
        push_error(app, "could not create private temporary directory");
        return -1;
    }
    int err_p[2];
    if (pipe(err_p) != 0) {
        remove_temp_dir(tmpl);
        push_error(app, "pipe failed while launching decoder");
        return -1;
    }
    pid_t pid = fork();
    if (pid < 0) {
        close(err_p[0]);
        close(err_p[1]);
        remove_temp_dir(tmpl);
        push_error(app, "fork failed while launching decoder");
        return -1;
    }
    if (pid == 0) {
        dup2(err_p[1], STDOUT_FILENO);
        dup2(err_p[1], STDERR_FILENO);
        close(err_p[0]);
        close(err_p[1]);
        char *argv[] = { app->self_exe, "--decode", (char *)path, tmpl, NULL };
        execv(app->self_exe, argv);
        _exit(127);
    }
    close(err_p[1]);
    char errbuf[512];
    size_t got = 0;
    while (got + 1 < sizeof(errbuf)) {
        ssize_t r = read(err_p[0], errbuf + got, sizeof(errbuf) - 1 - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(err_p[0]);
    errbuf[got] = '\0';
    while (got > 0 && (errbuf[got - 1] == '\n' || errbuf[got - 1] == '\r')) errbuf[--got] = '\0';
    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
    }
    if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        remove_temp_dir(tmpl);
        push_error(app, got > 0 ? errbuf : "invalid or unreadable .aurbug report");
        return -1;
    }
    int32_t new_fd = aurora_open_dir(tmpl);
    if (new_fd < 0) {
        remove_temp_dir(tmpl);
        push_error(app, "could not open decoded report directory");
        return -1;
    }
    if (app->report_fd >= 0) close(app->report_fd);
    if (app->report_dir[0] != '\0') remove_temp_dir(app->report_dir);
    app->report_fd = new_fd;
    snprintf(app->report_dir, sizeof(app->report_dir), "%s", tmpl);
    snprintf(g_insp_cleanup_dir, sizeof(g_insp_cleanup_dir), "%s", tmpl);
    app->pending_err[0] = '\0';

    const char *base = strrchr(path, '/');
    base = base ? base + 1 : path;
    char title[300];
    snprintf(title, sizeof(title), "Aurora Replay Inspector — %s", base);
    if (app->window) gtk_window_set_title(app->window, title);
    if (app->ready) push_event(app, "aurora:report-loaded", "{\"ok\":true}");
    return 0;
}

static void open_file_dialog(InspectorApp *app) {
    GtkWidget *dlg = gtk_file_chooser_dialog_new(
        "Open Aurora Bug Report",
        app->window,
        GTK_FILE_CHOOSER_ACTION_OPEN,
        "Cancel", GTK_RESPONSE_CANCEL,
        "Open", GTK_RESPONSE_ACCEPT,
        NULL);
    GtkFileFilter *f_bug = gtk_file_filter_new();
    gtk_file_filter_set_name(f_bug, "Aurora Bug Reports (*.aurbug)");
    gtk_file_filter_add_pattern(f_bug, "*.aurbug");
    gtk_file_chooser_add_filter(GTK_FILE_CHOOSER(dlg), f_bug);
    GtkFileFilter *f_all = gtk_file_filter_new();
    gtk_file_filter_set_name(f_all, "All files");
    gtk_file_filter_add_pattern(f_all, "*");
    gtk_file_chooser_add_filter(GTK_FILE_CHOOSER(dlg), f_all);

    if (gtk_dialog_run(GTK_DIALOG(dlg)) == GTK_RESPONSE_ACCEPT) {
        char *chosen = gtk_file_chooser_get_filename(GTK_FILE_CHOOSER(dlg));
        if (chosen) {
            load_report_file(app, chosen);
            g_free(chosen);
        }
    }
    gtk_widget_destroy(dlg);
}

static void on_drag_data_received(GtkWidget *widget, GdkDragContext *ctx, gint x, gint y,
                                  GtkSelectionData *sel, guint info, guint time_ms, gpointer user_data) {
    (void)widget; (void)x; (void)y; (void)info;
    InspectorApp *app = (InspectorApp *)user_data;
    gboolean handled = FALSE;
    gchar **uris = gtk_selection_data_get_uris(sel);
    if (uris && uris[0]) {
        gchar *fname = g_filename_from_uri(uris[0], NULL, NULL);
        if (fname) {
            handled = TRUE;
            load_report_file(app, fname);
            g_free(fname);
        }
    }
    if (uris) g_strfreev(uris);
    gtk_drag_finish(ctx, handled, FALSE, time_ms);
}

static void finish_error_status(WebKitURISchemeRequest *req, int code, const char *reason) {
    GInputStream *stream = g_memory_input_stream_new_from_data(g_strdup(reason), (gssize)strlen(reason), g_free);
    WebKitURISchemeResponse *resp = webkit_uri_scheme_response_new(stream, (gint64)strlen(reason));
    webkit_uri_scheme_response_set_status(resp, code, reason);
    webkit_uri_scheme_response_set_content_type(resp, "text/plain; charset=utf-8");
    webkit_uri_scheme_request_finish_with_response(req, resp);
    g_object_unref(resp);
    g_object_unref(stream);
}

static void on_uri_request(WebKitURISchemeRequest *req, gpointer user_data) {
    InspectorApp *app = (InspectorApp *)user_data;
    const gchar *raw = webkit_uri_scheme_request_get_path(req);
    if (!raw || raw[0] == '\0' || strcmp(raw, "/") == 0) raw = "/index.html";
    while (*raw == '/') raw++;
    char rel[256];
    size_t rlen = 0;
    while (raw[rlen] && raw[rlen] != '?' && raw[rlen] != '#' && rlen + 1 < sizeof(rel)) {
        rel[rlen] = raw[rlen];
        rlen++;
    }
    rel[rlen] = '\0';
    if (rlen == 0) { strcpy(rel, "index.html"); rlen = 10; }

    int32_t root_fd = -1;
    const char *disk_name = rel;
    size_t max_bytes = INSPECTOR_MAX_ASSET_BYTES;
    if (strcmp(rel, "index.html") == 0 || strcmp(rel, "inspect.js") == 0 || strcmp(rel, "style.css") == 0) {
        root_fd = app->assets_fd;
    } else if (strcmp(rel, "report-data.json") == 0) {
        root_fd = app->report_fd;
        disk_name = "data.json";
        max_bytes = INSPECTOR_MAX_DATA_BYTES;
    } else if (is_shot_file(rel)) {
        root_fd = app->report_fd;
        max_bytes = INSPECTOR_MAX_ASSET_BYTES;
    } else {
        finish_error_status(req, 404, "Not Found");
        return;
    }
    if (root_fd < 0) {
        finish_error_status(req, 404, "No Report Loaded");
        return;
    }
    AuroraFileStat st;
    int32_t fd = aurora_open_confined(root_fd, (const uint8_t *)disk_name, (uint64_t)strlen(disk_name), 0, &st);
    if (fd < 0 || st.size > max_bytes) {
        if (fd >= 0) close(fd);
        finish_error_status(req, fd == AURORA_OPEN_FORBIDDEN ? 403 : 404, "Not Found");
        return;
    }
    size_t fsize = (size_t)st.size;
    guint8 *buf = g_malloc(fsize > 0 ? fsize : 1);
    size_t got = 0;
    while (got < fsize) {
        ssize_t n = read(fd, buf + got, fsize - got);
        if (n <= 0) break;
        got += (size_t)n;
    }
    close(fd);
    if (got != fsize) {
        g_free(buf);
        finish_error_status(req, 500, "Read Error");
        return;
    }
    const char *mime = mime_for_rel(rel);
    GInputStream *stream = g_memory_input_stream_new_from_data(buf, (gssize)fsize, g_free);
    WebKitURISchemeResponse *resp = webkit_uri_scheme_response_new(stream, (gint64)fsize);
    webkit_uri_scheme_response_set_status(resp, 200, "OK");
    webkit_uri_scheme_response_set_content_type(resp, mime);
    SoupMessageHeaders *hdrs = soup_message_headers_new(SOUP_MESSAGE_HEADERS_RESPONSE);
    soup_message_headers_append(hdrs, "Content-Type", mime);
    soup_message_headers_append(hdrs, "X-Content-Type-Options", "nosniff");
    soup_message_headers_append(hdrs, "Referrer-Policy", "no-referrer");
    if (strcmp(rel, "index.html") == 0) {
        soup_message_headers_append(hdrs, "Content-Security-Policy", INSPECTOR_CSP);
    } else if (strcmp(rel, "report-data.json") == 0) {
        soup_message_headers_append(hdrs, "Cache-Control", "no-store");
    }
    webkit_uri_scheme_response_set_http_headers(resp, hdrs);
    webkit_uri_scheme_request_finish_with_response(req, resp);
    g_object_unref(resp);
    g_object_unref(stream);
}

static void on_ipc(WebKitUserContentManager *mgr, WebKitJavascriptResult *res, gpointer user_data) {
    (void)mgr;
    InspectorApp *app = (InspectorApp *)user_data;
    JSCValue *val = webkit_javascript_result_get_js_value(res);
    if (!val || !jsc_value_is_object(val)) return;
    JSCValue *cap = jsc_value_object_get_property(val, "capability");
    if (!cap || !jsc_value_is_string(cap)) {
        if (cap) g_object_unref(cap);
        return;
    }
    gchar *cap_str = jsc_value_to_string(cap);
    g_object_unref(cap);
    if (!cap_str) return;
    if (strcmp(cap_str, "app.ready") == 0) {
        app->ready = 1;
        if (app->pending_err[0] != '\0') {
            push_error(app, app->pending_err);
            app->pending_err[0] = '\0';
        } else if (app->report_fd >= 0) {
            push_event(app, "aurora:report-loaded", "{\"ok\":true}");
        }
    } else if (strcmp(cap_str, "inspector.open_dialog") == 0) {
        open_file_dialog(app);
    }
    g_free(cap_str);
}

static gboolean on_policy(WebKitWebView *wv, WebKitPolicyDecision *dec, WebKitPolicyDecisionType type, gpointer user_data) {
    (void)wv; (void)user_data;
    if (type == WEBKIT_POLICY_DECISION_TYPE_NEW_WINDOW_ACTION) {
        webkit_policy_decision_ignore(dec);
        return TRUE;
    }
    if (type == WEBKIT_POLICY_DECISION_TYPE_NAVIGATION_ACTION) {
        WebKitNavigationPolicyDecision *nd = WEBKIT_NAVIGATION_POLICY_DECISION(dec);
        WebKitNavigationAction *act = webkit_navigation_policy_decision_get_navigation_action(nd);
        WebKitURIRequest *r = webkit_navigation_action_get_request(act);
        const gchar *uri = webkit_uri_request_get_uri(r);
        if (!uri || strncmp(uri, "aurora://app/", 13) != 0) {
            webkit_policy_decision_ignore(dec);
            return TRUE;
        }
    }
    return FALSE;
}

static gboolean on_context_menu(WebKitWebView *wv, WebKitContextMenu *m, GdkEvent *e, WebKitHitTestResult *h, gpointer u) {
    (void)wv; (void)m; (void)e; (void)h; (void)u;
    const char *dev = getenv("AURORA_INSPECTOR_DEV");
    return (dev && strcmp(dev, "1") == 0) ? FALSE : TRUE;
}

static gboolean on_auto_close(gpointer user_data) {
    InspectorApp *app = (InspectorApp *)user_data;
    if (app->window) gtk_widget_destroy(GTK_WIDGET(app->window));
    return G_SOURCE_REMOVE;
}

int32_t aurora_inspector_gui_run(const uint8_t *self_exe, size_t self_len,
                                 const uint8_t *assets_dir, size_t assets_len,
                                 const uint8_t *icon_path, size_t icon_len,
                                 const uint8_t *initial_report, size_t report_len) {
    InspectorApp app;
    memset(&app, 0, sizeof(app));
    app.assets_fd = -1;
    app.report_fd = -1;
    if (copy_slice(self_exe, self_len, app.self_exe, sizeof(app.self_exe)) != 0 ||
        copy_slice(assets_dir, assets_len, app.assets_dir, sizeof(app.assets_dir)) != 0 ||
        copy_slice(icon_path, icon_len, app.icon_path, sizeof(app.icon_path)) != 0 ||
        copy_slice(initial_report, report_len, app.initial_report, sizeof(app.initial_report)) != 0) {
        fprintf(stderr, "error: path exceeds system limit\n");
        return 1;
    }
    if (!gtk_init_check(NULL, NULL)) {
        fprintf(stderr, "error: cannot initialize display (GTK). Use 'aurora inspect --text' or '--json' for headless inspection.\n");
        return 1;
    }
    app.assets_fd = aurora_open_dir(app.assets_dir);
    if (app.assets_fd < 0) {
        fprintf(stderr, "error: inspector assets directory unreadable: %s\n", app.assets_dir);
        return 1;
    }

    GtkWidget *window = gtk_window_new(GTK_WINDOW_TOPLEVEL);
    gtk_window_set_title(GTK_WINDOW(window), "Aurora Replay Inspector");
    gtk_window_set_default_size(GTK_WINDOW(window), 1280, 860);
    gtk_window_set_position(GTK_WINDOW(window), GTK_WIN_POS_CENTER);
    if (app.icon_path[0] != '\0') {
        GError *ierr = NULL;
        if (!gtk_window_set_icon_from_file(GTK_WINDOW(window), app.icon_path, &ierr) && ierr) {
            g_error_free(ierr);
        }
    }

    WebKitWebContext *wctx = webkit_web_context_new();
    WebKitUserContentManager *ucm = webkit_user_content_manager_new();
    WebKitSettings *settings = webkit_settings_new();
    webkit_settings_set_javascript_can_open_windows_automatically(settings, FALSE);
    webkit_settings_set_allow_file_access_from_file_urls(settings, FALSE);
    webkit_settings_set_allow_universal_access_from_file_urls(settings, FALSE);
    webkit_settings_set_enable_page_cache(settings, FALSE);
    webkit_settings_set_enable_webgl(settings, FALSE);
    webkit_settings_set_enable_media_stream(settings, FALSE);

    GtkWidget *webview = g_object_new(WEBKIT_TYPE_WEB_VIEW,
                                      "web-context", wctx,
                                      "user-content-manager", ucm,
                                      "settings", settings, NULL);
    app.window = GTK_WINDOW(window);
    app.webview = WEBKIT_WEB_VIEW(webview);

    webkit_web_context_register_uri_scheme(wctx, "aurora", on_uri_request, &app, NULL);
    WebKitSecurityManager *sm = webkit_web_context_get_security_manager(wctx);
    webkit_security_manager_register_uri_scheme_as_secure(sm, "aurora");
    webkit_security_manager_register_uri_scheme_as_cors_enabled(sm, "aurora");

    g_signal_connect(ucm, "script-message-received::aurora", G_CALLBACK(on_ipc), &app);
    webkit_user_content_manager_register_script_message_handler(ucm, "aurora");
    g_signal_connect(webview, "decide-policy", G_CALLBACK(on_policy), &app);
    g_signal_connect(webview, "context-menu", G_CALLBACK(on_context_menu), &app);
    g_signal_connect(window, "destroy", G_CALLBACK(gtk_main_quit), NULL);

    GtkTargetEntry targets[] = { { (gchar *)"text/uri-list", 0, 0 } };
    gtk_drag_dest_set(window, GTK_DEST_DEFAULT_ALL, targets, 1, GDK_ACTION_COPY);
    gtk_drag_dest_set(webview, GTK_DEST_DEFAULT_ALL, targets, 1, GDK_ACTION_COPY);
    g_signal_connect(window, "drag-data-received", G_CALLBACK(on_drag_data_received), &app);
    g_signal_connect(webview, "drag-data-received", G_CALLBACK(on_drag_data_received), &app);

    gtk_container_add(GTK_CONTAINER(window), webview);

    if (app.initial_report[0] != '\0') {
        load_report_file(&app, app.initial_report);
    }

    webkit_web_view_load_uri(WEBKIT_WEB_VIEW(webview), "aurora://app/index.html");
    gtk_widget_show_all(window);

    const char *ac = getenv("AURORA_INSPECTOR_AUTO_CLOSE_MS");
    guint timer_id = 0;
    if (ac && *ac) {
        long ms = strtol(ac, NULL, 10);
        if (ms > 0 && ms <= 60000) timer_id = g_timeout_add((guint)ms, on_auto_close, &app);
    }

    signal(SIGTERM, on_insp_term_signal);
    signal(SIGINT, on_insp_term_signal);
    gtk_main();

    if (timer_id > 0 && g_main_context_find_source_by_id(NULL, timer_id)) g_source_remove(timer_id);
    if (app.report_fd >= 0) close(app.report_fd);
    if (app.assets_fd >= 0) close(app.assets_fd);
    if (app.report_dir[0] != '\0') remove_temp_dir(app.report_dir);
    g_insp_cleanup_dir[0] = '\0';
    g_object_unref(settings);
    g_object_unref(ucm);
    g_object_unref(wctx);
    return 0;
}
