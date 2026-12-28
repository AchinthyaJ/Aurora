#include "aurora_fusion.h"

#include <assert.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

int main(void) {
    const char *origins[] = { "http://127.0.0.1:8080", "https://app.example.org", "aurora://app" };
    const char *caps[] = { "dialog.alert", "clipboard.read", "window.minimize", "settings.save" };

    AuroraFusionConfig cfg = {
        .title = "Aurora Test",
        .start_url = "aurora://app/index.html",
        .width = 1280,
        .height = 720,
        .resizable = 1,
        .dev_mode = 0,
        .allow_clipboard = 0,
        .allow_notifications = 0,
        .allowed_origins = origins,
        .allowed_origin_count = 3,
        .allowed_capabilities = caps,
        .allowed_capability_count = 4,
    };

    assert(aurora_fusion_validate_config(&cfg) == AURORA_FUSION_OK);

    /* Navigation allowlist, aurora://, exact port, userinfo@ & scheme defenses */
    assert(aurora_fusion_check_navigation(&cfg, "aurora://app/index.html") == AURORA_FUSION_OK);
    assert(aurora_fusion_check_navigation(&cfg, "aurora://app") == AURORA_FUSION_OK);
    assert(aurora_fusion_check_navigation(&cfg, "aurora://evil/index.html") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "aurora://app.evil/index.html") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "aurora://app@evil/") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "http://127.0.0.1:8080/tasks") == AURORA_FUSION_OK);
    assert(aurora_fusion_check_navigation(&cfg, "http://127.0.0.1:9999/tasks") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "http://127.0.0.1:8080@evil.com/") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "https://app.example.org/home") == AURORA_FUSION_OK);
    assert(aurora_fusion_check_navigation(&cfg, "https://app.example.org:8443/home") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "https://evil.example.org/") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "https://app.example.org.evil.com/") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "javascript:alert(1)") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "data:text/html,<script>") == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_navigation(&cfg, "file:///etc/passwd") == AURORA_FUSION_ERR_DENIED);

    /* Capability allowlist & shell/exec/fs block */
    assert(aurora_fusion_check_capability(&cfg, "dialog.alert", 64) == AURORA_FUSION_OK);
    assert(aurora_fusion_check_capability(&cfg, "window.minimize", 64) == AURORA_FUSION_OK);
    assert(aurora_fusion_check_capability(&cfg, "settings.save", 64) == AURORA_FUSION_OK);
    assert(aurora_fusion_check_capability(&cfg, "dialog.secret", 64) == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_capability(&cfg, "shell.exec", 16) == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_capability(&cfg, "exec.run", 16) == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_capability(&cfg, "fs.read", 16) == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_capability(&cfg, "dialog.*", 16) == AURORA_FUSION_ERR_DENIED);
    assert(aurora_fusion_check_capability(&cfg, "dialog.alert", AURORA_FUSION_MAX_IPC_BYTES + 1) == AURORA_FUSION_ERR_TOO_LARGE);

    /* Reject wildcard origins & forbidden capabilities in config */
    const char *bad_origins[] = { "https://*" };
    AuroraFusionConfig bad = cfg;
    bad.allowed_origins = bad_origins;
    bad.allowed_origin_count = 1;
    assert(aurora_fusion_validate_config(&bad) == AURORA_FUSION_ERR_DENIED);

    const char *bad_caps[] = { "fs.write" };
    bad = cfg;
    bad.allowed_capabilities = bad_caps;
    bad.allowed_capability_count = 1;
    assert(aurora_fusion_validate_config(&bad) == AURORA_FUSION_ERR_DENIED);

    /* MIME lookup */
    assert(strcmp(aurora_fusion_mime_for_path("index.html"), "text/html; charset=utf-8") == 0);
    assert(strcmp(aurora_fusion_mime_for_path("styles/app.css"), "text/css; charset=utf-8") == 0);
    assert(strcmp(aurora_fusion_mime_for_path("assets/bg.jpg"), "image/jpeg") == 0);
    assert(strcmp(aurora_fusion_mime_for_path("assets/logo.svg"), "image/svg+xml") == 0);
    assert(strcmp(aurora_fusion_mime_for_path("unknown.bin"), "application/octet-stream") == 0);

    /* app_id traversal defense */
    assert(aurora_fusion_validate_app_id("fugo-desktop") == AURORA_FUSION_OK);
    assert(aurora_fusion_validate_app_id("../evil") == AURORA_FUSION_ERR_INVALID_ARG);
    assert(aurora_fusion_validate_app_id("a/b") == AURORA_FUSION_ERR_INVALID_ARG);
    assert(aurora_fusion_validate_app_id("") == AURORA_FUSION_ERR_INVALID_ARG);

    /* Settings JSON validator + atomic save + corrupted recovery */
    assert(aurora_fusion_settings_validate_json("{\"theme\":\"warm\"}", 16) == AURORA_FUSION_OK);
    assert(aurora_fusion_settings_validate_json("[]", 2) == AURORA_FUSION_ERR_INVALID_ARG);
    assert(aurora_fusion_settings_validate_json("{\"a\":1}junk", 11) == AURORA_FUSION_ERR_INVALID_ARG);
    assert(aurora_fusion_settings_validate_json("{\"a\":\"\x01\"}", 8) == AURORA_FUSION_ERR_INVALID_ARG);
    assert(aurora_fusion_settings_validate_json("{\"unclosed", 10) == AURORA_FUSION_ERR_INVALID_ARG);

    char tmp_tpl[] = "/tmp/aurora_fusion_cfg_XXXXXX";
    char *tmp_cfg = mkdtemp(tmp_tpl);
    assert(tmp_cfg != NULL);
    assert(setenv("XDG_CONFIG_HOME", tmp_cfg, 1) == 0);

    char buf[256];
    int32_t recovered = 0;
    assert(aurora_fusion_settings_load_safe("fugo-test", "{\"default\":true}", buf, sizeof(buf), &recovered) == AURORA_FUSION_OK);
    assert(strcmp(buf, "{\"default\":true}") == 0 && recovered == 0);

    const char *good_json = "{\"instance\":\"alpine\",\"profile\":\"Pilot\"}";
    assert(aurora_fusion_settings_save_atomic("fugo-test", good_json, strlen(good_json)) == AURORA_FUSION_OK);
    assert(aurora_fusion_settings_load_safe("fugo-test", "{\"default\":true}", buf, sizeof(buf), &recovered) == AURORA_FUSION_OK);
    assert(strcmp(buf, good_json) == 0 && recovered == 0);

    /* Corrupt settings file -> must recover safely with fallback! */
    char spath[512];
    assert(aurora_fusion_settings_path("fugo-test", spath, sizeof(spath)) == AURORA_FUSION_OK);
    int fd = open(spath, O_WRONLY | O_TRUNC);
    assert(fd >= 0);
    assert(write(fd, "{corrupt", 8) == 8);
    close(fd);
    assert(aurora_fusion_settings_load_safe("fugo-test", "{\"default\":true}", buf, sizeof(buf), &recovered) == AURORA_FUSION_OK);
    assert(strcmp(buf, "{\"default\":true}") == 0 && recovered == 1);

    /* Cleanup temp settings dir */
    unlink(spath);
    char d1[512], d2[512];
    snprintf(d1, sizeof(d1), "%s/aurora/fugo-test", tmp_cfg);
    snprintf(d2, sizeof(d2), "%s/aurora", tmp_cfg);
    rmdir(d1);
    rmdir(d2);
    rmdir(tmp_cfg);

    /* Without AURORA_FUSION_ENABLE_WEBKIT, run honestly returns UNSUPPORTED */
    assert(aurora_fusion_run(&cfg) == AURORA_FUSION_ERR_UNSUPPORTED);

    printf("[ok] native fusion policy tests (aurora://, ports, userinfo@, IPC allowlist, fs/shell block, MIME, atomic settings & corruption recovery)\n");
    return 0;
}
