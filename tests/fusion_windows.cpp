// Automated MSVC C++17 console test suite for Aurora Fusion shared policy
// and Windows settings ABI. Uses unique isolated app IDs and cleans up all
// files/directories it creates. Performs zero GUI or WebView2 calls.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>

#include "aurora_fusion.h"

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <string>
#include <system_error>
#include <vector>

namespace {

namespace fs = std::filesystem;

struct TestContext {
    int passed = 0;
    int failed = 0;
    int skipped = 0;

    void check_true(bool cond, const char *expr, int line) {
        if (cond) {
            ++passed;
        } else {
            ++failed;
            std::fprintf(stderr, "[FAIL] line %d: expected true: %s\n", line, expr);
        }
    }

    void check_eq_i32(int32_t actual, int32_t expected, const char *expr, int line) {
        if (actual == expected) {
            ++passed;
        } else {
            ++failed;
            std::fprintf(stderr,
                         "[FAIL] line %d: %s -> got %d, expected %d\n",
                         line, expr, static_cast<int>(actual), static_cast<int>(expected));
        }
    }

    void check_eq_str(const char *actual, const char *expected, const char *expr, int line) {
        if (actual != nullptr && expected != nullptr && std::strcmp(actual, expected) == 0) {
            ++passed;
        } else {
            ++failed;
            std::fprintf(stderr,
                         "[FAIL] line %d: %s -> got \"%s\", expected \"%s\"\n",
                         line, expr, actual ? actual : "(null)", expected ? expected : "(null)");
        }
    }

    void skip(const char *reason) {
        ++skipped;
        std::printf("[SKIP] %s\n", reason);
    }
};

#define CHECK(t, expr) (t).check_true((expr), #expr, __LINE__)
#define CHECK_I32(t, actual, expected) (t).check_eq_i32((actual), (expected), #actual, __LINE__)
#define CHECK_STR(t, actual, expected) (t).check_eq_str((actual), (expected), #actual, __LINE__)

AuroraFusionConfig make_valid_config(const char *const *origins,
                                     size_t origin_count,
                                     const char *const *caps,
                                     size_t cap_count) {
    AuroraFusionConfig cfg{};
    cfg.title = "Aurora Windows Test";
    cfg.start_url = "aurora://app/index.html";
    cfg.width = 1280;
    cfg.height = 720;
    cfg.resizable = 1;
    cfg.dev_mode = 0;
    cfg.allow_clipboard = 0;
    cfg.allow_notifications = 0;
    cfg.allowed_origins = origins;
    cfg.allowed_origin_count = origin_count;
    cfg.allowed_capabilities = caps;
    cfg.allowed_capability_count = cap_count;
    return cfg;
}

std::string make_unique_app_id(const char *tag, uint32_t seq) {
    static uint32_t counter = 0;
    ++counter;
    char buf[64];
    std::snprintf(buf,
                  sizeof(buf),
                  "aurora-wt-%s-%lx-%llx-%u-%u",
                  tag,
                  static_cast<unsigned long>(GetCurrentProcessId()),
                  static_cast<unsigned long long>(GetTickCount64()),
                  static_cast<unsigned>(seq),
                  static_cast<unsigned>(counter));
    return std::string(buf);
}

bool ends_with_settings_filename(const std::string &path) {
    const std::string suffix = "settings.json";
    if (path.size() <= suffix.size()) {
        return false;
    }
    const char sep = path[path.size() - suffix.size() - 1];
    if (sep != '\\' && sep != '/') {
        return false;
    }
    return path.compare(path.size() - suffix.size(), suffix.size(), suffix) == 0;
}

bool write_raw_bytes(const fs::path &p, const char *data, size_t len) {
    std::ofstream ofs(p, std::ios::binary | std::ios::trunc);
    if (!ofs.is_open()) {
        return false;
    }
    if (len > 0) {
        ofs.write(data, static_cast<std::streamsize>(len));
    }
    ofs.flush();
    return ofs.good();
}

std::string read_raw_bytes(const fs::path &p, bool *ok) {
    if (ok) *ok = false;
    std::ifstream ifs(p, std::ios::binary);
    if (!ifs.is_open()) {
        return {};
    }
    std::string out((std::istreambuf_iterator<char>(ifs)), std::istreambuf_iterator<char>());
    if (ok) *ok = true;
    return out;
}

struct IsolatedSettingsGuard {
    std::string app_id;
    fs::path settings_file;
    fs::path app_dir;
    bool resolved = false;

    explicit IsolatedSettingsGuard(const std::string &id) : app_id(id) {
        char path_buf[1024];
        std::memset(path_buf, 0, sizeof(path_buf));
        if (aurora_fusion_settings_path(app_id.c_str(), path_buf, sizeof(path_buf)) == AURORA_FUSION_OK) {
            settings_file = fs::path(path_buf);
            app_dir = settings_file.parent_path();
            resolved = !app_dir.empty() && app_dir.filename().string() == app_id;
        }
        cleanup();
    }

    ~IsolatedSettingsGuard() {
        cleanup();
    }

    IsolatedSettingsGuard(const IsolatedSettingsGuard &) = delete;
    IsolatedSettingsGuard &operator=(const IsolatedSettingsGuard &) = delete;

    void clear_contents() const {
        if (!resolved) return;
        std::error_code ec;
        if (!fs::exists(app_dir, ec)) return;
        for (const auto &entry : fs::directory_iterator(app_dir, ec)) {
            std::error_code rm_ec;
            fs::remove_all(entry.path(), rm_ec);
        }
    }

    void cleanup() const {
        if (!resolved) return;
        // Safety gate: only ever remove the exact isolated <app_id> leaf directory.
        if (app_dir.filename().string() != app_id) return;
        std::error_code ec;
        fs::remove_all(app_dir, ec);
    }
};

std::string make_valid_json_of_exact_len(size_t target_len) {
    // {"p":"aaa..."} -> overhead is 8 bytes
    const std::string prefix = "{\"p\":\"";
    const std::string suffix = "\"}";
    if (target_len < prefix.size() + suffix.size()) {
        return "{}";
    }
    return prefix + std::string(target_len - prefix.size() - suffix.size(), 'a') + suffix;
}

void test_monotonic_ms(TestContext &t) {
    const double t1 = aurora_fusion_monotonic_ms();
    CHECK(t, t1 >= 0.0);
    Sleep(10);
    const double t2 = aurora_fusion_monotonic_ms();
    CHECK(t, t2 >= t1);
    CHECK(t, (t2 - t1) < 60000.0);
}

void test_validate_app_id(TestContext &t) {
    // Happy paths
    CHECK_I32(t, aurora_fusion_validate_app_id("fugo-desktop"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_validate_app_id("A_1-z"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_validate_app_id("x"), AURORA_FUSION_OK);
    const std::string max_ok(48, 'a');
    CHECK_I32(t, aurora_fusion_validate_app_id(max_ok.c_str()), AURORA_FUSION_OK);

    // Adversarial paths
    const std::string too_long(49, 'a');
    CHECK_I32(t, aurora_fusion_validate_app_id(nullptr), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id(""), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id(too_long.c_str()), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("../evil"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("..\\evil"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("a/b"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("a\\b"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id(".."), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("app.id"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("C:settings"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("app id"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("app\nid"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("app*id"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("app?id"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("app:id"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("app$id"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_validate_app_id("caf\xc3\xa9"), AURORA_FUSION_ERR_INVALID_ARG);
}

void test_validate_config(TestContext &t) {
    const char *origins[] = {
        "http://127.0.0.1:8080",
        "https://app.example.org",
        "aurora://app"
    };
    const char *caps[] = {
        "dialog.alert",
        "clipboard.read",
        "window.minimize",
        "settings.load",
        "settings.save"
    };
    const AuroraFusionConfig base = make_valid_config(origins, 3, caps, 5);

    // Happy paths
    CHECK_I32(t, aurora_fusion_validate_config(&base), AURORA_FUSION_OK);

    AuroraFusionConfig min_dims = base;
    min_dims.width = 200;
    min_dims.height = 150;
    CHECK_I32(t, aurora_fusion_validate_config(&min_dims), AURORA_FUSION_OK);

    AuroraFusionConfig max_dims = base;
    max_dims.width = 8192;
    max_dims.height = 8192;
    CHECK_I32(t, aurora_fusion_validate_config(&max_dims), AURORA_FUSION_OK);

    AuroraFusionConfig no_caps = base;
    no_caps.allowed_capabilities = nullptr;
    no_caps.allowed_capability_count = 0;
    CHECK_I32(t, aurora_fusion_validate_config(&no_caps), AURORA_FUSION_OK);

    // Exact origin/cap limit boundaries
    std::vector<const char *> max_origins(AURORA_FUSION_MAX_ORIGINS, "aurora://app");
    std::vector<const char *> max_caps(AURORA_FUSION_MAX_CAPS, "window.minimize");
    AuroraFusionConfig maxed = make_valid_config(max_origins.data(), max_origins.size(),
                                                 max_caps.data(), max_caps.size());
    CHECK_I32(t, aurora_fusion_validate_config(&maxed), AURORA_FUSION_OK);

    // Adversarial: null / dimensions / counts
    CHECK_I32(t, aurora_fusion_validate_config(nullptr), AURORA_FUSION_ERR_INVALID_ARG);

    AuroraFusionConfig bad = base;
    bad.title = nullptr;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    bad = base;
    bad.start_url = nullptr;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    bad = base;
    bad.width = 199;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    bad = base;
    bad.width = 8193;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    bad = base;
    bad.height = 149;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    bad = base;
    bad.height = 8193;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    bad = base;
    bad.allowed_origins = nullptr;
    bad.allowed_origin_count = 1;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    bad = base;
    bad.allowed_origin_count = AURORA_FUSION_MAX_ORIGINS + 1;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    bad = base;
    bad.allowed_capabilities = nullptr;
    bad.allowed_capability_count = 1;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    bad = base;
    bad.allowed_capability_count = AURORA_FUSION_MAX_CAPS + 1;
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);

    // Adversarial: origins
    const char *denied_origins[] = {
        "https://*",
        "https://*.example.org",
        "",
        nullptr,
        "javascript:alert(1)",
        "data:text/html,<script>",
        "vbscript:msgbox(1)",
        "file:///C:/Windows/System32/cmd.exe"
    };
    for (const char *o : denied_origins) {
        const char *one[] = { o };
        bad = base;
        bad.allowed_origins = one;
        bad.allowed_origin_count = 1;
        CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_DENIED);
    }

    const char *unsupported_origins[] = {
        "ftp://example.org",
        "ws://127.0.0.1:8080"
    };
    for (const char *o : unsupported_origins) {
        const char *one[] = { o };
        bad = base;
        bad.allowed_origins = one;
        bad.allowed_origin_count = 1;
        CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_INVALID_ARG);
    }

    // Adversarial: capabilities
    const char *bad_caps[] = {
        "shell.exec",
        "SHELL.run",
        "exec.run",
        "system.cmd",
        "eval.js",
        "process.spawn",
        "fs.read",
        "fs.write",
        "dialog.*",
        "*",
        "",
        nullptr,
        "cap with space",
        "cap/slash"
    };
    for (const char *c : bad_caps) {
        const char *one[] = { c };
        bad = base;
        bad.allowed_capabilities = one;
        bad.allowed_capability_count = 1;
        CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_DENIED);
    }

    // Adversarial: start_url outside allowlist / forbidden scheme
    bad = base;
    bad.start_url = "https://evil.example.org/";
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_DENIED);

    bad = base;
    bad.start_url = "javascript:alert(1)";
    CHECK_I32(t, aurora_fusion_validate_config(&bad), AURORA_FUSION_ERR_DENIED);
}

void test_navigation_policy(TestContext &t) {
    const char *origins[] = {
        "http://127.0.0.1:8080",
        "https://app.example.org",
        "aurora://app"
    };
    const char *caps[] = { "dialog.alert" };
    const AuroraFusionConfig cfg = make_valid_config(origins, 3, caps, 1);

    // Happy paths
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "aurora://app"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "aurora://app/"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "aurora://app/index.html"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "aurora://app/page?a=1#top"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "AURORA://APP/index.html"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "http://127.0.0.1:8080/tasks"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "http://127.0.0.1:8080?x=1"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "http://127.0.0.1:8080#frag"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "https://app.example.org/home"), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, "https://APP.EXAMPLE.ORG/home"), AURORA_FUSION_OK);

    // Adversarial: invalid args
    CHECK_I32(t, aurora_fusion_check_navigation(nullptr, "aurora://app/"), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, nullptr), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_check_navigation(&cfg, ""), AURORA_FUSION_ERR_INVALID_ARG);

    // Adversarial: bypass attempts, mismatched ports, userinfo@, schemes
    const char *denied_urls[] = {
        "aurora://evil/index.html",
        "aurora://app.evil/index.html",
        "aurora://app:8080/index.html",
        "aurora://app@evil/",
        "http://127.0.0.1:9999/tasks",
        "http://127.0.0.1:80800/tasks",
        "http://127.0.0.1:8080@evil.com/",
        "http://127.0.0.1:8080\\@evil.com/",
        "https://user:pass@app.example.org/",
        "https://app.example.org:8443/home",
        "https://evil.example.org/",
        "https://app.example.org.evil.com/",
        "javascript:alert(1)",
        "JAVASCRIPT:alert(1)",
        "data:text/html,<script>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "file:///C:/Windows/win.ini",
        "about:blank",
        "ftp://app.example.org/",
        "//evil.example.org/"
    };
    for (const char *url : denied_urls) {
        CHECK_I32(t, aurora_fusion_check_navigation(&cfg, url), AURORA_FUSION_ERR_DENIED);
    }
}

void test_capability_policy(TestContext &t) {
    const char *origins[] = { "aurora://app" };
    const char *caps[] = { "dialog.alert", "window.minimize", "settings.save" };
    const AuroraFusionConfig cfg = make_valid_config(origins, 1, caps, 3);

    // Happy paths
    CHECK_I32(t, aurora_fusion_check_capability(&cfg, "dialog.alert", 0), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_capability(&cfg, "dialog.alert", 64), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_capability(&cfg, "dialog.alert", AURORA_FUSION_MAX_IPC_BYTES), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_capability(&cfg, "window.minimize", 64), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_check_capability(&cfg, "settings.save", 128), AURORA_FUSION_OK);

    // Adversarial: invalid args and size limits
    CHECK_I32(t, aurora_fusion_check_capability(nullptr, "dialog.alert", 1), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_check_capability(&cfg, nullptr, 1), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_check_capability(&cfg, "dialog.alert", AURORA_FUSION_MAX_IPC_BYTES + 1), AURORA_FUSION_ERR_TOO_LARGE);
    CHECK_I32(t, aurora_fusion_check_capability(&cfg, "dialog.alert", SIZE_MAX), AURORA_FUSION_ERR_TOO_LARGE);

    // Adversarial: denied / forbidden / case mismatch / wildcard
    const char *denied_caps[] = {
        "",
        "dialog.secret",
        "DIALOG.ALERT",
        "shell.exec",
        "SHELL.exec",
        "exec.run",
        "system.info",
        "eval.code",
        "process.exit",
        "fs.read",
        "fs.write",
        "dialog.*",
        "*"
    };
    for (const char *c : denied_caps) {
        CHECK_I32(t, aurora_fusion_check_capability(&cfg, c, 16), AURORA_FUSION_ERR_DENIED);
    }

    // Even if a caller forcefully injects a forbidden capability into config, runtime check must deny it.
    const char *injected[] = { "shell.exec", "fs.read" };
    const AuroraFusionConfig evil_cfg = make_valid_config(origins, 1, injected, 2);
    CHECK_I32(t, aurora_fusion_check_capability(&evil_cfg, "shell.exec", 16), AURORA_FUSION_ERR_DENIED);
    CHECK_I32(t, aurora_fusion_check_capability(&evil_cfg, "fs.read", 16), AURORA_FUSION_ERR_DENIED);
}

void test_mime_lookup(TestContext &t) {
    CHECK_STR(t, aurora_fusion_mime_for_path("index.html"), "text/html; charset=utf-8");
    CHECK_STR(t, aurora_fusion_mime_for_path("a/b.HTM"), "text/html; charset=utf-8");
    CHECK_STR(t, aurora_fusion_mime_for_path("styles/app.css"), "text/css; charset=utf-8");
    CHECK_STR(t, aurora_fusion_mime_for_path("APP.CSS"), "text/css; charset=utf-8");
    CHECK_STR(t, aurora_fusion_mime_for_path("scripts/app.js"), "text/javascript; charset=utf-8");
    CHECK_STR(t, aurora_fusion_mime_for_path("scripts/mod.mjs"), "text/javascript; charset=utf-8");
    CHECK_STR(t, aurora_fusion_mime_for_path("data.json"), "application/json; charset=utf-8");
    CHECK_STR(t, aurora_fusion_mime_for_path("assets/logo.svg"), "image/svg+xml");
    CHECK_STR(t, aurora_fusion_mime_for_path("assets/icon.png"), "image/png");
    CHECK_STR(t, aurora_fusion_mime_for_path("assets/bg.jpg"), "image/jpeg");
    CHECK_STR(t, aurora_fusion_mime_for_path("assets/bg.jpeg"), "image/jpeg");
    CHECK_STR(t, aurora_fusion_mime_for_path("assets/pic.webp"), "image/webp");
    CHECK_STR(t, aurora_fusion_mime_for_path("favicon.ico"), "image/x-icon");
    CHECK_STR(t, aurora_fusion_mime_for_path("fonts/inter.woff2"), "font/woff2");
    CHECK_STR(t, aurora_fusion_mime_for_path("notes.txt"), "text/plain; charset=utf-8");

    // Fallbacks & adversarial names
    CHECK_STR(t, aurora_fusion_mime_for_path(nullptr), "application/octet-stream");
    CHECK_STR(t, aurora_fusion_mime_for_path(""), "application/octet-stream");
    CHECK_STR(t, aurora_fusion_mime_for_path("Makefile"), "application/octet-stream");
    CHECK_STR(t, aurora_fusion_mime_for_path("dir.html/file"), "application/octet-stream");
    CHECK_STR(t, aurora_fusion_mime_for_path("unknown.bin"), "application/octet-stream");
    CHECK_STR(t, aurora_fusion_mime_for_path("payload.exe"), "application/octet-stream");
    CHECK_STR(t, aurora_fusion_mime_for_path("archive.html.bin"), "application/octet-stream");
}

void test_settings_json_validation(TestContext &t) {
    // Happy paths
    CHECK_I32(t, aurora_fusion_settings_validate_json("{}", 2), AURORA_FUSION_OK);
    const char *ws_json = "  { \"theme\" : \"warm\" , \"count\" : 42 } \n\t\r ";
    CHECK_I32(t, aurora_fusion_settings_validate_json(ws_json, std::strlen(ws_json)), AURORA_FUSION_OK);
    const char *esc_json = "{\"msg\":\"hello \\\"world\\\" { [ ] }\"}";
    CHECK_I32(t, aurora_fusion_settings_validate_json(esc_json, std::strlen(esc_json)), AURORA_FUSION_OK);
    const char *bs_json = "{\"a\":\"\\\\\"}";
    CHECK_I32(t, aurora_fusion_settings_validate_json(bs_json, std::strlen(bs_json)), AURORA_FUSION_OK);

    // Depth 8 should pass; depth 9 should fail
    const char *depth8 = "{\"a\":{\"b\":{\"c\":{\"d\":{\"e\":{\"f\":{\"g\":{}}}}}}}}";
    CHECK_I32(t, aurora_fusion_settings_validate_json(depth8, std::strlen(depth8)), AURORA_FUSION_OK);
    const char *depth9 = "{\"a\":{\"b\":{\"c\":{\"d\":{\"e\":{\"f\":{\"g\":{\"h\":{}}}}}}}}}";
    CHECK_I32(t, aurora_fusion_settings_validate_json(depth9, std::strlen(depth9)), AURORA_FUSION_ERR_INVALID_ARG);

    // Exact size limit boundary
    const std::string max_json = make_valid_json_of_exact_len(AURORA_FUSION_MAX_SETTINGS_BYTES);
    CHECK_I32(t, aurora_fusion_settings_validate_json(max_json.data(), max_json.size()), AURORA_FUSION_OK);
    const std::string over_json = make_valid_json_of_exact_len(AURORA_FUSION_MAX_SETTINGS_BYTES + 1);
    CHECK_I32(t, aurora_fusion_settings_validate_json(over_json.data(), over_json.size()), AURORA_FUSION_ERR_TOO_LARGE);

    // Adversarial cases
    CHECK_I32(t, aurora_fusion_settings_validate_json(nullptr, 10), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("{}", 0), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("   ", 3), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("{", 1), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("[]", 2), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("\"str\"", 5), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("123", 3), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("null", 4), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("{\"a\":1}junk", 11), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("{\"a\":1}{}", 9), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("{\"a\":\"\x01\"}", 9), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("{\"a\":\"\x1f\"}", 9), AURORA_FUSION_ERR_INVALID_ARG);
    const char embedded_nul[] = { '{', '"', 'a', '"', ':', '"', '\0', '"', '}' };
    CHECK_I32(t, aurora_fusion_settings_validate_json(embedded_nul, sizeof(embedded_nul)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("{\"unclosed", 10), AURORA_FUSION_ERR_INVALID_ARG);
    const char *unterm_str = "{\"a\":\"unterminated}";
    CHECK_I32(t, aurora_fusion_settings_validate_json(unterm_str, std::strlen(unterm_str)), AURORA_FUSION_ERR_INVALID_ARG);
    const char *esc_quote = "{\"a\":\"\\\"}";
    CHECK_I32(t, aurora_fusion_settings_validate_json(esc_quote, std::strlen(esc_quote)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("{\"a\":1}}", 8), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_validate_json("{\"a\":1,\"b\":\"ok\"}", 5), AURORA_FUSION_ERR_INVALID_ARG);
}

void test_windows_settings_abi(TestContext &t) {
    const std::string app_id_1 = make_unique_app_id("a", 1);
    const std::string app_id_2 = make_unique_app_id("b", 2);

    CHECK(t, app_id_1.size() <= 48);
    CHECK(t, app_id_2.size() <= 48);
    CHECK(t, app_id_1 != app_id_2);
    CHECK_I32(t, aurora_fusion_validate_app_id(app_id_1.c_str()), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_validate_app_id(app_id_2.c_str()), AURORA_FUSION_OK);

    IsolatedSettingsGuard guard1(app_id_1);
    IsolatedSettingsGuard guard2(app_id_2);

    // 1. Settings path resolution & buffer bounds
    char path1[1024];
    char path2[1024];
    std::memset(path1, 0xCC, sizeof(path1));
    std::memset(path2, 0xCC, sizeof(path2));

    CHECK_I32(t, aurora_fusion_settings_path(app_id_1.c_str(), path1, sizeof(path1)), AURORA_FUSION_OK);
    CHECK_I32(t, aurora_fusion_settings_path(app_id_2.c_str(), path2, sizeof(path2)), AURORA_FUSION_OK);
    const std::string p1(path1);
    const std::string p2(path2);
    CHECK(t, guard1.resolved);
    CHECK(t, guard2.resolved);
    CHECK(t, !p1.empty());
    CHECK(t, p1.find(app_id_1) != std::string::npos);
    CHECK(t, ends_with_settings_filename(p1));
    CHECK(t, p2.find(app_id_2) != std::string::npos);
    CHECK(t, ends_with_settings_filename(p2));
    CHECK(t, p1 != p2);

    // Path adversarial arguments
    CHECK_I32(t, aurora_fusion_settings_path(nullptr, path1, sizeof(path1)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_path("", path1, sizeof(path1)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_path("../evil", path1, sizeof(path1)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_path("..\\evil", path1, sizeof(path1)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_path("a\\b", path1, sizeof(path1)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_path(app_id_1.c_str(), nullptr, sizeof(path1)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_path(app_id_1.c_str(), path1, 0), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_path(app_id_1.c_str(), path1, 1), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_path(app_id_1.c_str(), path1, 31), AURORA_FUSION_ERR_INVALID_ARG);

    std::vector<char> exact_buf(p1.size() + 1, '\xCC');
    CHECK_I32(t, aurora_fusion_settings_path(app_id_1.c_str(), exact_buf.data(), p1.size()), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_path(app_id_1.c_str(), exact_buf.data(), exact_buf.size()), AURORA_FUSION_OK);
    CHECK_STR(t, exact_buf.data(), p1.c_str());

    // 2. Missing file loads fallback cleanly with recovered == 0
    const char *fallback = "{\"default\":true}";
    char buf[AURORA_FUSION_MAX_SETTINGS_BYTES + 16];
    std::memset(buf, 0xAA, sizeof(buf));
    int32_t recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, fallback);
    CHECK_I32(t, recovered, 0);

    // Null out_recovered must be safe
    std::memset(buf, 0xAA, sizeof(buf));
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), nullptr), AURORA_FUSION_OK);
    CHECK_STR(t, buf, fallback);

    // Load-safe adversarial arguments
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), nullptr, buf, sizeof(buf), &recovered), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, nullptr, sizeof(buf), &recovered), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, 0, &recovered), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, 3, &recovered), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, std::strlen(fallback), &recovered), AURORA_FUSION_ERR_TOO_LARGE);

    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe("../evil", fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, fallback);
    CHECK_I32(t, recovered, 1);

    // 3. Atomic save + disk check + no leftover temp files + round-trip
    const char *good1 = "{\"instance\":\"alpine\",\"profile\":\"Pilot\",\"nested\":{\"ok\":true}}";
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), good1, std::strlen(good1)), AURORA_FUSION_OK);

    std::error_code ec;
    CHECK(t, fs::is_regular_file(guard1.settings_file, ec));
    bool read_ok = false;
    const std::string disk1 = read_raw_bytes(guard1.settings_file, &read_ok);
    CHECK(t, read_ok);
    CHECK(t, disk1 == good1);

    size_t entry_count = 0;
    for (const auto &entry : fs::directory_iterator(guard1.app_dir, ec)) {
        (void)entry;
        ++entry_count;
    }
    CHECK(t, entry_count == 1);

    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, good1);
    CHECK_I32(t, recovered, 0);

    // Atomic overwrite with second payload
    const char *good2 = "{\"instance\":\"aurora\",\"count\":2}";
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), good2, std::strlen(good2)), AURORA_FUSION_OK);
    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, good2);
    CHECK_I32(t, recovered, 0);

    // Cross-app isolation: app_id_2 must still see missing file fallback
    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_2.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, fallback);
    CHECK_I32(t, recovered, 0);

    // 4. Adversarial save must fail without clobbering good2
    const std::string over_json = make_valid_json_of_exact_len(AURORA_FUSION_MAX_SETTINGS_BYTES + 1);
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), "[]", 2), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), "{bad", 4), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), "{\"a\":\"\x01\"}", 9), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), "{\"a\":1}junk", 11), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), nullptr, 4), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), "{}", 0), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), over_json.data(), over_json.size()), AURORA_FUSION_ERR_TOO_LARGE);
    CHECK_I32(t, aurora_fusion_settings_save_atomic("../evil", good1, std::strlen(good1)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_save_atomic("a\\b", good1, std::strlen(good1)), AURORA_FUSION_ERR_INVALID_ARG);
    CHECK_I32(t, aurora_fusion_settings_save_atomic("", good1, std::strlen(good1)), AURORA_FUSION_ERR_INVALID_ARG);

    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, good2);
    CHECK_I32(t, recovered, 0);

    // 5. Max-size valid payload round-trip + small out_cap recovery
    const std::string max_json = make_valid_json_of_exact_len(AURORA_FUSION_MAX_SETTINGS_BYTES);
    CHECK_I32(t, aurora_fusion_settings_save_atomic(app_id_1.c_str(), max_json.data(), max_json.size()), AURORA_FUSION_OK);

    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK(t, std::string(buf) == max_json);
    CHECK_I32(t, recovered, 0);

    char small_buf[64];
    std::memset(small_buf, 0xAA, sizeof(small_buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, small_buf, sizeof(small_buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, small_buf, fallback);
    CHECK_I32(t, recovered, 1);

    // 6. Corruption recovery tests
    CHECK(t, write_raw_bytes(guard1.settings_file, "{corrupt", 8));
    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, fallback);
    CHECK_I32(t, recovered, 1);

    CHECK(t, write_raw_bytes(guard1.settings_file, "", 0));
    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, fallback);
    CHECK_I32(t, recovered, 1);

    const char nul_file[] = { '{', '"', 'a', '"', ':', '"', '\0', '"', '}' };
    CHECK(t, write_raw_bytes(guard1.settings_file, nul_file, sizeof(nul_file)));
    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, fallback);
    CHECK_I32(t, recovered, 1);

    CHECK(t, write_raw_bytes(guard1.settings_file, over_json.data(), over_json.size()));
    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, fallback);
    CHECK_I32(t, recovered, 1);

    // 7. Non-regular file: directory placed at settings.json path
    fs::remove(guard1.settings_file, ec);
    CHECK(t, fs::create_directory(guard1.settings_file, ec));
    std::memset(buf, 0xAA, sizeof(buf));
    recovered = -1;
    CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
    CHECK_STR(t, buf, fallback);
    CHECK_I32(t, recovered, 1);
    fs::remove(guard1.settings_file, ec);

    // 8. Best-effort symlink/reparse point rejection (may require elevation/Developer Mode on Windows)
    const fs::path target_file = guard1.app_dir / "target.json";
    CHECK(t, write_raw_bytes(target_file, good1, std::strlen(good1)));
    const BOOL sym_ok = CreateSymbolicLinkA(guard1.settings_file.string().c_str(),
                                              target_file.string().c_str(),
                                              0 /* file symlink */);
    if (sym_ok) {
        std::memset(buf, 0xAA, sizeof(buf));
        recovered = -1;
        CHECK_I32(t, aurora_fusion_settings_load_safe(app_id_1.c_str(), fallback, buf, sizeof(buf), &recovered), AURORA_FUSION_OK);
        CHECK_STR(t, buf, fallback);
        CHECK_I32(t, recovered, 1);
        DeleteFileA(guard1.settings_file.string().c_str());
    } else {
        const DWORD err = GetLastError();
        if (err == ERROR_PRIVILEGE_NOT_HELD) {
            t.skip("symlink test requires elevated privileges or Windows Developer Mode");
        } else {
            char msg[128];
            std::snprintf(msg, sizeof(msg), "symlink creation unavailable (Win32 error %lu)", static_cast<unsigned long>(err));
            t.skip(msg);
        }
    }

    // Explicit cleanup check (RAII guards also protect against early returns).
    guard1.cleanup();
    guard2.cleanup();
    CHECK(t, !fs::exists(guard1.app_dir, ec));
    CHECK(t, !fs::exists(guard2.app_dir, ec));
}

} // namespace

int main() {
    TestContext t;

    test_monotonic_ms(t);
    test_validate_app_id(t);
    test_validate_config(t);
    test_navigation_policy(t);
    test_capability_policy(t);
    test_mime_lookup(t);
    test_settings_json_validation(t);
    test_windows_settings_abi(t);

    if (t.failed == 0) {
        std::printf("[ok] fusion_windows tests passed (%d checks, %d skipped)\n", t.passed, t.skipped);
        return 0;
    }
    std::fprintf(stderr, "[error] fusion_windows tests failed (%d failed, %d passed, %d skipped)\n",
                 t.failed, t.passed, t.skipped);
    return 1;
}
