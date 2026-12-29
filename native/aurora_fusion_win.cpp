/* Aurora Fusion Windows WebView2 Win32 Host (native/aurora_fusion_win.cpp).
 *
 * Compiles with MSVC C++17 (/std:c++17), WRL, Windows.Data.Json (WinRT ABI),
 * and the Microsoft Edge WebView2 static loader (WebView2LoaderStatic.lib).
 *
 * Exports only the existing C ABI entry points declared in aurora_fusion.h:
 *   - aurora_fusion_run
 *   - aurora_fusion_run_v2
 *
 * Policy validation, navigation/capability checks, settings load/save, and
 * monotonic timing come from aurora_fusion.c and aurora_fusion_settings_win.cpp.
 *
 * Security hardening:
 *   - Virtual host mapping for local assets strictly on https://app.aurora.invalid/
 *     with DENY_CORS access kind, bound only when opts->assets_dir is set and
 *     https://app.aurora.invalid is allowlisted in cfg->allowed_origins.
 *   - Exact origin allowlist enforcement on NavigationStarting,
 *     FrameNavigationStarting, WebResourceRequested, and WebMessageReceived.
 *   - Popups/new windows blocked (NewWindowRequested handled & suppressed).
 *   - Downloads canceled (DownloadStarting).
 *   - Permissions denied by default; clipboard/notifications allowed only when
 *     explicitly enabled in cfg AND requested from an allowlisted origin.
 *   - DevTools, default context menus, browser accelerator keys, host objects,
 *     autofill, password autosave, zoom, pinch zoom, swipe navigation, built-in
 *     error pages, status bar, default script dialogs, SSO, and CSS non-client
 *     drag regions hardened/disabled in production mode.
 *   - IPC accepts only JSON objects (via Windows.Data.Json IJsonObjectStatics::TryParse),
 *     enforces AURORA_FUSION_MAX_IPC_BYTES before parsing, verifies message Source
 *     origin, requires a string "capability" field, and enforces
 *     aurora_fusion_check_capability().
 *   - Isolated per-app WebView2 user data folder under %LOCALAPPDATA%\Aurora\<app_id>\WebView2.
 */

#include "aurora_fusion.h"

#ifdef _WIN32

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif

#include <windows.h>
#include <dwmapi.h>
#include <objbase.h>
#include <roapi.h>
#include <shlobj.h>
#include <winstring.h>
#include <windows.data.json.h>
#include <wrl.h>
#include <wrl/wrappers/corewrappers.h>

#include <WebView2.h>
#include <WebView2EnvironmentOptions.h>

#include <algorithm>
#include <cctype>
#include <climits>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <memory>
#include <string>
#include <vector>

#pragma comment(lib, "user32.lib")
#pragma comment(lib, "gdi32.lib")
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "shell32.lib")
#pragma comment(lib, "dwmapi.lib")
#pragma comment(lib, "runtimeobject.lib")

namespace {

using Microsoft::WRL::Callback;
using Microsoft::WRL::ComPtr;
using Microsoft::WRL::Make;
using Microsoft::WRL::Wrappers::HString;
using Microsoft::WRL::Wrappers::HStringReference;

namespace JsonAbi = ABI::Windows::Data::Json;

constexpr const wchar_t *kWindowClassName = L"AuroraFusionWebView2Window";
constexpr const wchar_t *kAuroraVirtualHost = L"app.aurora.invalid";
constexpr const char *kAuroraVirtualOrigin = "https://app.aurora.invalid";
constexpr const char *kAuroraVirtualRootUrl = "https://app.aurora.invalid/";
constexpr const char *kDefaultAppId = "aurora-app";
constexpr UINT_PTR kAutoCloseTimerId = 0x4155u;
constexpr size_t kMaxAlertCharsUtf8 = 4096u;
constexpr size_t kMaxEventNameLen = 64u;
constexpr int kDefaultResizeBorderPx = 6;

#ifndef DWMWA_WINDOW_CORNER_PREFERENCE
#define DWMWA_WINDOW_CORNER_PREFERENCE 33
#endif
#ifndef DWMWCP_ROUND
#define DWMWCP_ROUND 2
#endif

struct CoTaskMemString {
    LPWSTR ptr = nullptr;
    CoTaskMemString() = default;
    ~CoTaskMemString() { reset(); }
    CoTaskMemString(const CoTaskMemString &) = delete;
    CoTaskMemString &operator=(const CoTaskMemString &) = delete;
    LPWSTR *put() {
        reset();
        return &ptr;
    }
    void reset() {
        if (ptr) {
            CoTaskMemFree(ptr);
            ptr = nullptr;
        }
    }
    const wchar_t *get() const { return ptr ? ptr : L""; }
};

bool utf8_to_wide_strict(const char *src, size_t len, std::wstring &out) {
    out.clear();
    if (!src) {
        return len == 0;
    }
    if (len == 0) {
        return true;
    }
    if (len > static_cast<size_t>(INT_MAX)) {
        return false;
    }
    if (std::memchr(src, '\0', len) != nullptr) {
        return false;
    }
    int needed = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, src, static_cast<int>(len), nullptr, 0);
    if (needed <= 0) {
        return false;
    }
    out.resize(static_cast<size_t>(needed));
    int written = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, src, static_cast<int>(len), out.data(), needed);
    if (written != needed) {
        out.clear();
        return false;
    }
    return true;
}

bool utf8_to_wide_strict(const char *src, std::wstring &out) {
    if (!src) {
        out.clear();
        return false;
    }
    return utf8_to_wide_strict(src, std::strlen(src), out);
}

bool wide_to_utf8_strict(const wchar_t *src, size_t len, std::string &out) {
    out.clear();
    if (!src) {
        return len == 0;
    }
    if (len == 0) {
        return true;
    }
    if (len > static_cast<size_t>(INT_MAX)) {
        return false;
    }
    if (std::wmemchr(src, L'\0', len) != nullptr) {
        return false;
    }
    int needed = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, src, static_cast<int>(len), nullptr, 0, nullptr, nullptr);
    if (needed <= 0) {
        return false;
    }
    out.resize(static_cast<size_t>(needed));
    int written = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, src, static_cast<int>(len), out.data(), needed, nullptr, nullptr);
    if (written != needed) {
        out.clear();
        return false;
    }
    return true;
}

bool wide_to_utf8_strict(const wchar_t *src, std::string &out) {
    if (!src) {
        out.clear();
        return false;
    }
    return wide_to_utf8_strict(src, std::wcslen(src), out);
}

bool ascii_starts_with_ci(const char *s, const char *prefix) {
    if (!s || !prefix) {
        return false;
    }
    while (*prefix) {
        if (!*s || std::tolower(static_cast<unsigned char>(*s)) != std::tolower(static_cast<unsigned char>(*prefix))) {
            return false;
        }
        ++s;
        ++prefix;
    }
    return true;
}

bool is_valid_event_name(const char *name) {
    if (!name || name[0] == '\0') {
        return false;
    }
    size_t n = std::strlen(name);
    if (n > kMaxEventNameLen) {
        return false;
    }
    for (size_t i = 0; i < n; ++i) {
        unsigned char c = static_cast<unsigned char>(name[i]);
        if (!(std::isalnum(c) || c == ':' || c == '_' || c == '-')) {
            return false;
        }
    }
    return true;
}

std::string json_escape_utf8(const std::string &input) {
    std::string out;
    out.reserve(input.size() + 8);
    for (size_t i = 0; i < input.size(); ++i) {
        unsigned char c = static_cast<unsigned char>(input[i]);
        /* Escape U+2028 (E2 80 A8) and U+2029 (E2 80 A9) for safe JS string literals. */
        if (c == 0xE2u && i + 2 < input.size() &&
            static_cast<unsigned char>(input[i + 1]) == 0x80u &&
            (static_cast<unsigned char>(input[i + 2]) == 0xA8u ||
             static_cast<unsigned char>(input[i + 2]) == 0xA9u)) {
            out += (static_cast<unsigned char>(input[i + 2]) == 0xA8u) ? "\\u2028" : "\\u2029";
            i += 2;
            continue;
        }
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20u) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned>(c));
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
                break;
        }
    }
    return out;
}

bool is_safe_virtual_host_uri(const std::string &uri) {
    if (!ascii_starts_with_ci(uri.c_str(), kAuroraVirtualOrigin)) {
        return true;
    }
    size_t origin_len = std::strlen(kAuroraVirtualOrigin);
    char after = uri[origin_len];
    if (after != '\0' && after != '/' && after != '?' && after != '#') {
        return false;
    }
    if (after != '/') {
        return true;
    }
    size_t path_end = uri.find_first_of("?#", origin_len);
    std::string path = (path_end == std::string::npos)
                           ? uri.substr(origin_len)
                           : uri.substr(origin_len, path_end - origin_len);
    if (path.find('\\') != std::string::npos) {
        return false;
    }
    /* Reject encoded separators or dot-dot traversal segments as defense-in-depth. */
    std::string lower;
    lower.reserve(path.size());
    for (char c : path) {
        lower.push_back(static_cast<char>(std::tolower(static_cast<unsigned char>(c))));
    }
    if (lower.find("%5c") != std::string::npos ||
        lower.find("%2f") != std::string::npos ||
        lower.find("%2e%2e") != std::string::npos ||
        lower.find("%00") != std::string::npos) {
        return false;
    }
    size_t pos = 0;
    while (pos < path.size()) {
        size_t next = path.find('/', pos);
        size_t seg_end = (next == std::string::npos) ? path.size() : next;
        std::string_view seg(path.data() + pos, seg_end - pos);
        if (seg == "..") {
            return false;
        }
        if (next == std::string::npos) {
            break;
        }
        pos = next + 1;
    }
    return true;
}

bool resolve_existing_directory(const std::wstring &input, std::wstring &out_abs) {
    out_abs.clear();
    if (input.empty()) {
        return false;
    }
    DWORD needed = GetFullPathNameW(input.c_str(), 0, nullptr, nullptr);
    if (needed == 0 || needed > 32768u) {
        return false;
    }
    std::wstring buf(needed, L'\0');
    DWORD written = GetFullPathNameW(input.c_str(), needed, buf.data(), nullptr);
    if (written == 0 || written >= needed) {
        return false;
    }
    buf.resize(written);
    DWORD attrs = GetFileAttributesW(buf.c_str());
    if (attrs == INVALID_FILE_ATTRIBUTES || (attrs & FILE_ATTRIBUTE_DIRECTORY) == 0) {
        return false;
    }
    out_abs = std::move(buf);
    return true;
}

std::wstring build_user_data_dir(const char *app_id) {
    std::string id = (app_id && app_id[0] != '\0') ? app_id : kDefaultAppId;
    if (aurora_fusion_validate_app_id(id.c_str()) != AURORA_FUSION_OK) {
        return {};
    }
    std::wstring id_w;
    if (!utf8_to_wide_strict(id.c_str(), id.size(), id_w)) {
        return {};
    }

    std::wstring base;
    PWSTR local_app_data = nullptr;
    if (SUCCEEDED(SHGetKnownFolderPath(FOLDERID_LocalAppData, KF_FLAG_CREATE, nullptr, &local_app_data)) &&
        local_app_data && local_app_data[0] != L'\0') {
        base = local_app_data;
    }
    if (local_app_data) {
        CoTaskMemFree(local_app_data);
    }

    if (base.empty()) {
        return {};
    }

    std::wstring p1 = base + L"\\Aurora";
    std::wstring p2 = p1 + L"\\" + id_w;
    std::wstring p3 = p2 + L"\\WebView2";
    for (const auto *path : {&p1, &p2, &p3}) {
        if (!CreateDirectoryW(path->c_str(), nullptr) && GetLastError() != ERROR_ALREADY_EXISTS) {
            return {};
        }
        DWORD attrs = GetFileAttributesW(path->c_str());
        if (attrs == INVALID_FILE_ATTRIBUTES || !(attrs & FILE_ATTRIBUTE_DIRECTORY) ||
            (attrs & FILE_ATTRIBUTE_REPARSE_POINT)) {
            return {};
        }
    }
    return p3;
}

bool create_json_object_statics(ComPtr<JsonAbi::IJsonObjectStatics> &out) {
    HStringReference class_id(RuntimeClass_Windows_Data_Json_JsonObject);
    HRESULT hr = RoGetActivationFactory(class_id.Get(), IID_PPV_ARGS(&out));
    return SUCCEEDED(hr) && out;
}

bool json_try_get_string(JsonAbi::IJsonObject *obj, const wchar_t *key, std::string &out_utf8, bool &out_present) {
    out_utf8.clear();
    out_present = false;
    if (!obj || !key) {
        return false;
    }
    HStringReference key_ref(key);
    ComPtr<JsonAbi::IJsonValue> val;
    if (FAILED(obj->GetNamedValue(key_ref.Get(), &val)) || !val) {
        return false;
    }
    out_present = true;
    JsonAbi::JsonValueType vtype = JsonAbi::JsonValueType_Null;
    if (FAILED(val->get_ValueType(&vtype)) || vtype != JsonAbi::JsonValueType_String) {
        return false;
    }
    HString hstr;
    if (FAILED(val->GetString(hstr.GetAddressOf()))) {
        return false;
    }
    UINT32 len = 0;
    const wchar_t *raw = hstr.GetRawBuffer(&len);
    return wide_to_utf8_strict(raw, static_cast<size_t>(len), out_utf8);
}

bool json_try_get_object_json(JsonAbi::IJsonObject *obj, const wchar_t *key, std::string &out_utf8) {
    out_utf8.clear();
    if (!obj || !key) {
        return false;
    }
    HStringReference key_ref(key);
    ComPtr<JsonAbi::IJsonValue> val;
    if (FAILED(obj->GetNamedValue(key_ref.Get(), &val)) || !val) {
        return false;
    }
    JsonAbi::JsonValueType vtype = JsonAbi::JsonValueType_Null;
    if (FAILED(val->get_ValueType(&vtype)) || vtype != JsonAbi::JsonValueType_Object) {
        return false;
    }
    HString hstr;
    if (FAILED(val->Stringify(hstr.GetAddressOf()))) {
        return false;
    }
    UINT32 len = 0;
    const wchar_t *raw = hstr.GetRawBuffer(&len);
    return wide_to_utf8_strict(raw, static_cast<size_t>(len), out_utf8);
}

struct FusionRuntime : std::enable_shared_from_this<FusionRuntime> {
    const AuroraFusionConfig *cfg = nullptr;
    const AuroraFusionDesktopOpts *opts = nullptr;
    std::wstring start_url_w;
    std::wstring title_w;
    std::wstring assets_dir_w;
    std::string app_id;
    std::string browser_version = "unknown";

    HWND hwnd = nullptr;
    HICON hicon = nullptr;
    ComPtr<ICoreWebView2Environment> env;
    ComPtr<ICoreWebView2Controller> controller;
    ComPtr<ICoreWebView2> webview;
    ComPtr<JsonAbi::IJsonObjectStatics> json_statics;

    EventRegistrationToken tok_nav_starting{};
    EventRegistrationToken tok_frame_nav_starting{};
    EventRegistrationToken tok_content_loading{};
    EventRegistrationToken tok_nav_completed{};
    EventRegistrationToken tok_new_window{};
    EventRegistrationToken tok_permission{};
    EventRegistrationToken tok_script_dialog{};
    EventRegistrationToken tok_web_message{};
    EventRegistrationToken tok_web_resource{};
    EventRegistrationToken tok_process_failed{};
    EventRegistrationToken tok_download_starting{};
    EventRegistrationToken tok_context_menu{};

    bool has_nav_starting = false;
    bool has_frame_nav_starting = false;
    bool has_content_loading = false;
    bool has_nav_completed = false;
    bool has_new_window = false;
    bool has_permission = false;
    bool has_script_dialog = false;
    bool has_web_message = false;
    bool has_web_resource = false;
    bool has_process_failed = false;
    bool has_download_starting = false;
    bool has_context_menu = false;

    bool closing = false;
    bool in_modal_dialog = false;
    bool pending_close = false;
    bool virtual_host_mapped = false;
    bool borderless_active = false;
    bool decoration_fallback = false;
    bool is_maximized = false;
    bool is_fullscreen = false;
    bool is_focused = false;
    bool perf_emitted = false;
    bool timer_active = false;

    DWORD saved_style = 0;
    DWORD saved_ex_style = 0;
    WINDOWPLACEMENT saved_placement{};

    double t_start_ms = 0.0;
    double t_win32_init_ms = 0.0;
    double t_webview_init_ms = 0.0;
    double t_load_started_ms = 0.0;
    double t_load_committed_ms = 0.0;
    double t_load_finished_ms = 0.0;
    double t_app_ready_ms = 0.0;

    int32_t result_code = AURORA_FUSION_OK;

    void emit_perf_json() {
        if (!opts || !opts->perf_log || perf_emitted) {
            return;
        }
        perf_emitted = true;
        double base = t_start_ms;
        std::fprintf(
            stderr,
            "{\"event\":\"aurora_fusion_perf\",\"win32_init_ms\":%.2f,\"webview_init_ms\":%.2f,"
            "\"load_started_ms\":%.2f,\"load_committed_ms\":%.2f,\"load_finished_ms\":%.2f,"
            "\"app_ready_ms\":%.2f,\"borderless_active\":%u,\"decoration_fallback\":%u}\n",
            t_win32_init_ms - base,
            t_webview_init_ms > 0.0 ? t_webview_init_ms - base : -1.0,
            t_load_started_ms > 0.0 ? t_load_started_ms - base : -1.0,
            t_load_committed_ms > 0.0 ? t_load_committed_ms - base : -1.0,
            t_load_finished_ms > 0.0 ? t_load_finished_ms - base : -1.0,
            t_app_ready_ms > 0.0 ? t_app_ready_ms - base : -1.0,
            borderless_active ? 1u : 0u,
            decoration_fallback ? 1u : 0u);
        std::fflush(stderr);
    }

    void push_js_event(const char *event_name, const std::string &json_payload) {
        if (closing || !webview || !is_valid_event_name(event_name)) {
            return;
        }
        std::string escaped_json = json_escape_utf8(json_payload);
        std::string script;
        script.reserve(std::strlen(event_name) + escaped_json.size() + 80);
        script += "window.dispatchEvent(new CustomEvent('";
        script += event_name;
        script += "',{detail:JSON.parse(\"";
        script += escaped_json;
        script += "\")}));";

        std::wstring script_w;
        if (!utf8_to_wide_strict(script.c_str(), script.size(), script_w)) {
            return;
        }
        webview->ExecuteScript(script_w.c_str(), nullptr);
    }

    void push_window_state() {
        if (closing || !hwnd) {
            return;
        }
        RECT rc{};
        GetClientRect(hwnd, &rc);
        int w = rc.right - rc.left;
        int h = rc.bottom - rc.top;
        is_maximized = (IsZoomed(hwnd) != FALSE);

        char json[256];
        std::snprintf(
            json, sizeof(json),
            "{\"maximized\":%s,\"fullscreen\":%s,\"focused\":%s,\"width\":%d,\"height\":%d,"
            "\"borderless\":%s,\"decorationFallback\":%s,\"backend\":\"win32-webview2\"}",
            is_maximized ? "true" : "false",
            is_fullscreen ? "true" : "false",
            is_focused ? "true" : "false",
            w, h,
            borderless_active ? "true" : "false",
            decoration_fallback ? "true" : "false");
        push_js_event("aurora:window-state", json);
    }

    void resize_controller() {
        if (closing || !controller || !hwnd) {
            return;
        }
        if (IsIconic(hwnd)) {
            controller->put_IsVisible(FALSE);
            return;
        }
        RECT rc{};
        GetClientRect(hwnd, &rc);
        controller->put_IsVisible(TRUE);
        controller->put_Bounds(rc);
    }

    void set_fullscreen(bool enable) {
        if (closing || !hwnd || is_fullscreen == enable) {
            return;
        }
        if (enable) {
            saved_style = static_cast<DWORD>(GetWindowLongPtrW(hwnd, GWL_STYLE));
            saved_ex_style = static_cast<DWORD>(GetWindowLongPtrW(hwnd, GWL_EXSTYLE));
            saved_placement.length = sizeof(WINDOWPLACEMENT);
            GetWindowPlacement(hwnd, &saved_placement);

            MONITORINFO mi{};
            mi.cbSize = sizeof(mi);
            HMONITOR mon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
            if (!GetMonitorInfoW(mon, &mi)) {
                return;
            }
            DWORD fs_style = (saved_style & ~(WS_OVERLAPPEDWINDOW)) | WS_POPUP;
            SetWindowLongPtrW(hwnd, GWL_STYLE, static_cast<LONG_PTR>(fs_style));
            SetWindowPos(hwnd, HWND_TOP,
                         mi.rcMonitor.left, mi.rcMonitor.top,
                         mi.rcMonitor.right - mi.rcMonitor.left,
                         mi.rcMonitor.bottom - mi.rcMonitor.top,
                         SWP_NOOWNERZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW);
            is_fullscreen = true;
        } else {
            SetWindowLongPtrW(hwnd, GWL_STYLE, static_cast<LONG_PTR>(saved_style));
            SetWindowLongPtrW(hwnd, GWL_EXSTYLE, static_cast<LONG_PTR>(saved_ex_style));
            if (saved_placement.length == sizeof(WINDOWPLACEMENT)) {
                SetWindowPlacement(hwnd, &saved_placement);
            }
            SetWindowPos(hwnd, nullptr, 0, 0, 0, 0,
                         SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOOWNERZORDER | SWP_FRAMECHANGED);
            is_fullscreen = false;
        }
        resize_controller();
        push_window_state();
    }

    void harden_settings() {
        if (!webview) {
            return;
        }
        ComPtr<ICoreWebView2Settings> s;
        if (FAILED(webview->get_Settings(&s)) || !s) {
            return;
        }
        BOOL dev = (cfg && cfg->dev_mode) ? TRUE : FALSE;
        s->put_IsScriptEnabled(TRUE);
        s->put_IsWebMessageEnabled(TRUE);
        s->put_AreDefaultScriptDialogsEnabled(FALSE);
        s->put_IsStatusBarEnabled(FALSE);
        s->put_AreDevToolsEnabled(dev);
        s->put_AreDefaultContextMenusEnabled(dev);
        s->put_AreHostObjectsAllowed(FALSE);
        s->put_IsZoomControlEnabled(FALSE);
        s->put_IsBuiltInErrorPageEnabled(FALSE);

        ComPtr<ICoreWebView2Settings3> s3;
        if (SUCCEEDED(s.As(&s3)) && s3) {
            s3->put_AreBrowserAcceleratorKeysEnabled(dev);
        }
        ComPtr<ICoreWebView2Settings4> s4;
        if (SUCCEEDED(s.As(&s4)) && s4) {
            s4->put_IsPasswordAutosaveEnabled(FALSE);
            s4->put_IsGeneralAutofillEnabled(FALSE);
        }
        ComPtr<ICoreWebView2Settings5> s5;
        if (SUCCEEDED(s.As(&s5)) && s5) {
            s5->put_IsPinchZoomEnabled(FALSE);
        }
        ComPtr<ICoreWebView2Settings6> s6;
        if (SUCCEEDED(s.As(&s6)) && s6) {
            s6->put_IsSwipeNavigationEnabled(FALSE);
        }
        ComPtr<ICoreWebView2Settings7> s7;
        if (SUCCEEDED(s.As(&s7)) && s7) {
            s7->put_HiddenPdfToolbarItems(COREWEBVIEW2_PDF_TOOLBAR_ITEMS_NONE);
        }
        ComPtr<ICoreWebView2Settings9> s9;
        if (SUCCEEDED(s.As(&s9)) && s9) {
            s9->put_IsNonClientRegionSupportEnabled(FALSE);
        }
    }

    void handle_ipc_message(ICoreWebView2WebMessageReceivedEventArgs *args) {
        if (closing || !args || !cfg) {
            return;
        }
        CoTaskMemString source_w;
        if (FAILED(args->get_Source(source_w.put()))) {
            std::fprintf(stderr, "[aurora:fusion] rejected IPC message without source URI\n");
            return;
        }
        std::string source_utf8;
        if (!wide_to_utf8_strict(source_w.get(), source_utf8) ||
            aurora_fusion_check_navigation(cfg, source_utf8.c_str()) != AURORA_FUSION_OK) {
            std::fprintf(stderr, "[aurora:fusion] rejected IPC message from disallowed origin: %s\n",
                         source_utf8.empty() ? "(invalid)" : source_utf8.c_str());
            return;
        }

        CoTaskMemString raw_json_w;
        if (FAILED(args->get_WebMessageAsJson(raw_json_w.put()))) {
            std::fprintf(stderr, "[aurora:fusion] rejected malformed IPC payload (not JSON)\n");
            return;
        }
        std::string payload_utf8;
        if (!wide_to_utf8_strict(raw_json_w.get(), payload_utf8)) {
            std::fprintf(stderr, "[aurora:fusion] rejected IPC payload with invalid UTF-8\n");
            return;
        }
        if (payload_utf8.empty() || payload_utf8.size() > AURORA_FUSION_MAX_IPC_BYTES) {
            std::fprintf(stderr, "[aurora:fusion] rejected IPC message with invalid/oversized payload (%zu bytes)\n",
                         payload_utf8.size());
            return;
        }

        if (!json_statics && !create_json_object_statics(json_statics)) {
            std::fprintf(stderr, "[aurora:fusion] Windows.Data.Json activation failed; rejecting IPC\n");
            return;
        }

        std::wstring raw_w_str(raw_json_w.get());
        HStringReference json_ref(raw_w_str.c_str(), static_cast<UINT32>(raw_w_str.size()));
        ComPtr<JsonAbi::IJsonObject> obj;
        boolean parsed = FALSE;
        if (FAILED(json_statics->TryParse(json_ref.Get(), &obj, &parsed)) || !parsed || !obj) {
            std::fprintf(stderr, "[aurora:fusion] rejected malformed IPC payload (expected JSON object)\n");
            return;
        }

        std::string cap;
        bool cap_present = false;
        if (!json_try_get_string(obj.Get(), L"capability", cap, cap_present) || !cap_present) {
            std::fprintf(stderr, "[aurora:fusion] rejected IPC message missing string capability id\n");
            return;
        }

        int32_t ok = aurora_fusion_check_capability(cfg, cap.c_str(), payload_utf8.size());
        if (ok != AURORA_FUSION_OK) {
            std::fprintf(stderr, "[aurora:fusion] denied IPC capability '%s' (%d)\n", cap.c_str(), ok);
            return;
        }

        if (cap == "window.minimize") {
            if (hwnd) {
                ShowWindow(hwnd, SW_MINIMIZE);
            }
        } else if (cap == "window.toggle_maximize") {
            if (hwnd) {
                ShowWindow(hwnd, IsZoomed(hwnd) ? SW_RESTORE : SW_MAXIMIZE);
            }
        } else if (cap == "window.toggle_fullscreen") {
            set_fullscreen(!is_fullscreen);
        } else if (cap == "window.close") {
            if (hwnd) {
                PostMessageW(hwnd, WM_CLOSE, 0, 0);
            }
        } else if (cap == "window.begin_drag") {
            if (hwnd && !is_maximized && !is_fullscreen &&
                (GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0) {
                ReleaseCapture();
                SendMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0);
            }
        } else if (cap == "window.get_state") {
            push_window_state();
        } else if (cap == "app.ready") {
            t_app_ready_ms = aurora_fusion_monotonic_ms();
            emit_perf_json();
            push_window_state();
        } else if (cap == "app.get_info") {
            std::string esc_ver = json_escape_utf8(browser_version);
            char info[512];
            std::snprintf(
                info, sizeof(info),
                "{\"framework\":\"Aurora Fusion\",\"platform\":\"windows\","
                "\"webview2\":\"%s\",\"borderless\":%s,\"decorationFallback\":%s,"
                "\"transport\":\"%s\"}",
                esc_ver.c_str(),
                borderless_active ? "true" : "false",
                decoration_fallback ? "true" : "false",
                virtual_host_mapped ? kAuroraVirtualOrigin : "loopback");
            push_js_event("aurora:app-info", info);
        } else if (cap == "settings.load") {
            char buf[AURORA_FUSION_MAX_SETTINGS_BYTES + 1];
            int32_t recovered = 0;
            if (aurora_fusion_settings_load_safe(app_id.c_str(), "{}", buf, sizeof(buf), &recovered) == AURORA_FUSION_OK) {
                std::string ev;
                ev.reserve(std::strlen(buf) + 48);
                ev += "{\"data\":";
                ev += buf;
                ev += ",\"recovered\":";
                ev += (recovered ? "true" : "false");
                ev += "}";
                push_js_event("aurora:settings", ev);
            }
        } else if (cap == "settings.save") {
            std::string data_json;
            if (!json_try_get_object_json(obj.Get(), L"data", data_json)) {
                std::fprintf(stderr, "[aurora:fusion] rejected settings.save missing object data\n");
                push_js_event("aurora:settings-saved", "{\"ok\":false}");
            } else if (data_json.size() > AURORA_FUSION_MAX_SETTINGS_BYTES) {
                std::fprintf(stderr, "[aurora:fusion] rejected oversized settings.save (%zu bytes)\n", data_json.size());
                push_js_event("aurora:settings-saved", "{\"ok\":false}");
            } else {
                int32_t src = aurora_fusion_settings_save_atomic(app_id.c_str(), data_json.c_str(), data_json.size());
                if (src != AURORA_FUSION_OK) {
                    std::fprintf(stderr, "[aurora:fusion] rejected settings.save (%d)\n", src);
                    push_js_event("aurora:settings-saved", "{\"ok\":false}");
                } else {
                    push_js_event("aurora:settings-saved", "{\"ok\":true}");
                }
            }
        } else if (cap == "dialog.alert") {
            if (in_modal_dialog || !hwnd) {
                return;
            }
            std::string msg_utf8;
            bool msg_present = false;
            bool msg_ok = json_try_get_string(obj.Get(), L"message", msg_utf8, msg_present);
            if (msg_present && !msg_ok) {
                std::fprintf(stderr, "[aurora:fusion] rejected dialog.alert with non-string message\n");
                return;
            }
            if (msg_utf8.size() > kMaxAlertCharsUtf8) {
                std::fprintf(stderr, "[aurora:fusion] rejected oversized dialog.alert (%zu bytes)\n", msg_utf8.size());
                return;
            }
            std::wstring msg_w;
            if (!msg_utf8.empty() && !utf8_to_wide_strict(msg_utf8.c_str(), msg_utf8.size(), msg_w)) {
                return;
            }
            in_modal_dialog = true;
            MessageBoxW(hwnd, msg_w.c_str(), title_w.c_str(), MB_OK | MB_ICONINFORMATION);
            in_modal_dialog = false;
            if (pending_close && hwnd && !closing) {
                pending_close = false;
                PostMessageW(hwnd, WM_CLOSE, 0, 0);
            }
        }
    }

    void unregister_handlers() {
        if (!webview) {
            return;
        }
        if (has_nav_starting) {
            webview->remove_NavigationStarting(tok_nav_starting);
            has_nav_starting = false;
        }
        if (has_frame_nav_starting) {
            webview->remove_FrameNavigationStarting(tok_frame_nav_starting);
            has_frame_nav_starting = false;
        }
        if (has_content_loading) {
            webview->remove_ContentLoading(tok_content_loading);
            has_content_loading = false;
        }
        if (has_nav_completed) {
            webview->remove_NavigationCompleted(tok_nav_completed);
            has_nav_completed = false;
        }
        if (has_new_window) {
            webview->remove_NewWindowRequested(tok_new_window);
            has_new_window = false;
        }
        if (has_permission) {
            webview->remove_PermissionRequested(tok_permission);
            has_permission = false;
        }
        if (has_script_dialog) {
            webview->remove_ScriptDialogOpening(tok_script_dialog);
            has_script_dialog = false;
        }
        if (has_web_message) {
            webview->remove_WebMessageReceived(tok_web_message);
            has_web_message = false;
        }
        if (has_web_resource) {
            webview->remove_WebResourceRequested(tok_web_resource);
            has_web_resource = false;
        }
        if (has_process_failed) {
            webview->remove_ProcessFailed(tok_process_failed);
            has_process_failed = false;
        }
        ComPtr<ICoreWebView2_4> wv4;
        if (has_download_starting && SUCCEEDED(webview.As(&wv4)) && wv4) {
            wv4->remove_DownloadStarting(tok_download_starting);
            has_download_starting = false;
        }
        ComPtr<ICoreWebView2_11> wv11;
        if (has_context_menu && SUCCEEDED(webview.As(&wv11)) && wv11) {
            wv11->remove_ContextMenuRequested(tok_context_menu);
            has_context_menu = false;
        }
    }

    void cleanup() {
        closing = true;
        if (timer_active && hwnd) {
            KillTimer(hwnd, kAutoCloseTimerId);
            timer_active = false;
        }
        emit_perf_json();
        unregister_handlers();
        if (controller) {
            controller->Close();
            controller.Reset();
        }
        webview.Reset();
        env.Reset();
        json_statics.Reset();
        if (hicon) {
            DestroyIcon(hicon);
            hicon = nullptr;
        }
        hwnd = nullptr;
    }

    HRESULT on_controller_created(HRESULT hr, ICoreWebView2Controller *created) {
        if (closing || !hwnd) {
            if (created) {
                created->Close();
            }
            return S_OK;
        }
        if (FAILED(hr) || !created) {
            std::fprintf(stderr, "[aurora:fusion] error: CreateCoreWebView2Controller failed (0x%08lx)\n",
                         static_cast<unsigned long>(hr));
            result_code = AURORA_FUSION_ERR_IO;
            DestroyWindow(hwnd);
            return hr;
        }

        controller = created;
        if (FAILED(controller->get_CoreWebView2(&webview)) || !webview) {
            std::fprintf(stderr, "[aurora:fusion] error: get_CoreWebView2 failed\n");
            result_code = AURORA_FUSION_ERR_IO;
            DestroyWindow(hwnd);
            return E_FAIL;
        }

        ComPtr<ICoreWebView2Controller2> c2;
        if (SUCCEEDED(controller.As(&c2)) && c2) {
            /* Dark startup background matching Linux shell {0.06, 0.05, 0.06}. */
            COREWEBVIEW2_COLOR bg{ 255, 15, 13, 15 };
            c2->put_DefaultBackgroundColor(bg);
        }

        harden_settings();

        /* Map local assets strictly on https://app.aurora.invalid/ when requested and allowlisted. */
        if (!assets_dir_w.empty() &&
            aurora_fusion_check_navigation(cfg, kAuroraVirtualRootUrl) == AURORA_FUSION_OK) {
            ComPtr<ICoreWebView2_3> wv3;
            if (FAILED(webview.As(&wv3)) || !wv3) {
                std::fprintf(stderr, "[aurora:fusion] error: WebView2 runtime lacks ICoreWebView2_3 virtual host support\n");
                result_code = AURORA_FUSION_ERR_UNSUPPORTED;
                DestroyWindow(hwnd);
                return E_NOINTERFACE;
            }
            HRESULT mhr = wv3->SetVirtualHostNameToFolderMapping(
                kAuroraVirtualHost,
                assets_dir_w.c_str(),
                COREWEBVIEW2_HOST_RESOURCE_ACCESS_KIND_DENY_CORS);
            if (FAILED(mhr)) {
                std::fprintf(stderr, "[aurora:fusion] error: SetVirtualHostNameToFolderMapping failed (0x%08lx)\n",
                             static_cast<unsigned long>(mhr));
                result_code = AURORA_FUSION_ERR_IO;
                DestroyWindow(hwnd);
                return mhr;
            }
            virtual_host_mapped = true;
        }

        auto self = shared_from_this();

        auto nav_guard = [self](ICoreWebView2NavigationStartingEventArgs *args, bool top_level) -> HRESULT {
            if (self->closing || !args || !self->cfg) {
                return S_OK;
            }
            if (top_level) {
                self->t_load_started_ms = aurora_fusion_monotonic_ms();
            }
            CoTaskMemString uri_w;
            if (FAILED(args->get_Uri(uri_w.put()))) {
                args->put_Cancel(TRUE);
                return S_OK;
            }
            std::string uri_utf8;
            if (!wide_to_utf8_strict(uri_w.get(), uri_utf8) ||
                !is_safe_virtual_host_uri(uri_utf8) ||
                aurora_fusion_check_navigation(self->cfg, uri_utf8.c_str()) != AURORA_FUSION_OK) {
                std::fprintf(stderr, "[aurora:fusion] blocked %snavigation to disallowed URI: %s\n",
                             top_level ? "" : "frame ",
                             uri_utf8.empty() ? "(invalid)" : uri_utf8.c_str());
                args->put_Cancel(TRUE);
            }
            return S_OK;
        };

        has_nav_starting = SUCCEEDED(webview->add_NavigationStarting(
            Callback<ICoreWebView2NavigationStartingEventHandler>(
                [nav_guard](ICoreWebView2 *, ICoreWebView2NavigationStartingEventArgs *args) -> HRESULT {
                    return nav_guard(args, true);
                }).Get(),
            &tok_nav_starting));

        has_frame_nav_starting = SUCCEEDED(webview->add_FrameNavigationStarting(
            Callback<ICoreWebView2NavigationStartingEventHandler>(
                [nav_guard](ICoreWebView2 *, ICoreWebView2NavigationStartingEventArgs *args) -> HRESULT {
                    return nav_guard(args, false);
                }).Get(),
            &tok_frame_nav_starting));

        has_content_loading = SUCCEEDED(webview->add_ContentLoading(
            Callback<ICoreWebView2ContentLoadingEventHandler>(
                [self](ICoreWebView2 *, ICoreWebView2ContentLoadingEventArgs *) -> HRESULT {
                    if (!self->closing) {
                        self->t_load_committed_ms = aurora_fusion_monotonic_ms();
                    }
                    return S_OK;
                }).Get(),
            &tok_content_loading));

        has_nav_completed = SUCCEEDED(webview->add_NavigationCompleted(
            Callback<ICoreWebView2NavigationCompletedEventHandler>(
                [self](ICoreWebView2 *, ICoreWebView2NavigationCompletedEventArgs *) -> HRESULT {
                    if (!self->closing) {
                        self->t_load_finished_ms = aurora_fusion_monotonic_ms();
                        self->push_window_state();
                    }
                    return S_OK;
                }).Get(),
            &tok_nav_completed));

        has_new_window = SUCCEEDED(webview->add_NewWindowRequested(
            Callback<ICoreWebView2NewWindowRequestedEventHandler>(
                [self](ICoreWebView2 *, ICoreWebView2NewWindowRequestedEventArgs *args) -> HRESULT {
                    if (!args) {
                        return S_OK;
                    }
                    CoTaskMemString uri_w;
                    std::string uri_utf8;
                    if (SUCCEEDED(args->get_Uri(uri_w.put()))) {
                        wide_to_utf8_strict(uri_w.get(), uri_utf8);
                    }
                    std::fprintf(stderr, "[aurora:fusion] blocked popup/new window: %s\n",
                                 uri_utf8.empty() ? "(unknown)" : uri_utf8.c_str());
                    args->put_Handled(TRUE);
                    return S_OK;
                }).Get(),
            &tok_new_window));

        has_permission = SUCCEEDED(webview->add_PermissionRequested(
            Callback<ICoreWebView2PermissionRequestedEventHandler>(
                [self](ICoreWebView2 *, ICoreWebView2PermissionRequestedEventArgs *args) -> HRESULT {
                    if (!args) {
                        return S_OK;
                    }
                    COREWEBVIEW2_PERMISSION_STATE state = COREWEBVIEW2_PERMISSION_STATE_DENY;
                    COREWEBVIEW2_PERMISSION_KIND kind = COREWEBVIEW2_PERMISSION_KIND_UNKNOWN_PERMISSION;
                    CoTaskMemString uri_w;
                    std::string uri_utf8;
                    bool origin_ok = false;
                    if (SUCCEEDED(args->get_Uri(uri_w.put())) &&
                        wide_to_utf8_strict(uri_w.get(), uri_utf8) &&
                        self->cfg &&
                        aurora_fusion_check_navigation(self->cfg, uri_utf8.c_str()) == AURORA_FUSION_OK) {
                        origin_ok = true;
                    }
                    if (origin_ok && SUCCEEDED(args->get_PermissionKind(&kind)) && self->cfg) {
                        if (kind == COREWEBVIEW2_PERMISSION_KIND_CLIPBOARD_READ && self->cfg->allow_clipboard) {
                            state = COREWEBVIEW2_PERMISSION_STATE_ALLOW;
                        } else if (kind == COREWEBVIEW2_PERMISSION_KIND_NOTIFICATIONS && self->cfg->allow_notifications) {
                            state = COREWEBVIEW2_PERMISSION_STATE_ALLOW;
                        }
                    }
                    if (state == COREWEBVIEW2_PERMISSION_STATE_DENY) {
                        std::fprintf(stderr, "[aurora:fusion] denied permission kind=%d for URI=%s\n",
                                     static_cast<int>(kind),
                                     uri_utf8.empty() ? "(unknown)" : uri_utf8.c_str());
                    }
                    args->put_State(state);
                    ComPtr<ICoreWebView2PermissionRequestedEventArgs2> args2;
                    if (SUCCEEDED(args->QueryInterface(IID_PPV_ARGS(&args2))) && args2) {
                        args2->put_Handled(TRUE);
                    }
                    return S_OK;
                }).Get(),
            &tok_permission));

        has_script_dialog = SUCCEEDED(webview->add_ScriptDialogOpening(
            Callback<ICoreWebView2ScriptDialogOpeningEventHandler>(
                [](ICoreWebView2 *, ICoreWebView2ScriptDialogOpeningEventArgs *) -> HRESULT {
                    /* Default script dialogs are disabled; leave unaccepted. */
                    return S_OK;
                }).Get(),
            &tok_script_dialog));

        has_web_message = SUCCEEDED(webview->add_WebMessageReceived(
            Callback<ICoreWebView2WebMessageReceivedEventHandler>(
                [self](ICoreWebView2 *, ICoreWebView2WebMessageReceivedEventArgs *args) -> HRESULT {
                    self->handle_ipc_message(args);
                    return S_OK;
                }).Get(),
            &tok_web_message));

        if (SUCCEEDED(webview->AddWebResourceRequestedFilter(L"*", COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL))) {
            has_web_resource = SUCCEEDED(webview->add_WebResourceRequested(
                Callback<ICoreWebView2WebResourceRequestedEventHandler>(
                    [self](ICoreWebView2 *, ICoreWebView2WebResourceRequestedEventArgs *args) -> HRESULT {
                        if (self->closing || !args || !self->cfg || !self->env) {
                            return S_OK;
                        }
                        ComPtr<ICoreWebView2WebResourceRequest> req;
                        if (FAILED(args->get_Request(&req)) || !req) {
                            return S_OK;
                        }
                        CoTaskMemString uri_w;
                        if (FAILED(req->get_Uri(uri_w.put()))) {
                            return S_OK;
                        }
                        std::string uri_utf8;
                        bool allowed = false;
                        if (wide_to_utf8_strict(uri_w.get(), uri_utf8)) {
                            COREWEBVIEW2_WEB_RESOURCE_CONTEXT ctx = COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL;
                            args->get_ResourceContext(&ctx);
                            if (ascii_starts_with_ci(uri_utf8.c_str(), "data:")) {
                                allowed = (ctx == COREWEBVIEW2_WEB_RESOURCE_CONTEXT_IMAGE ||
                                           ctx == COREWEBVIEW2_WEB_RESOURCE_CONTEXT_FONT);
                            } else {
                                allowed = is_safe_virtual_host_uri(uri_utf8) &&
                                          (aurora_fusion_check_navigation(self->cfg, uri_utf8.c_str()) == AURORA_FUSION_OK);
                            }
                        }
                        if (!allowed) {
                            std::fprintf(stderr, "[aurora:fusion] blocked resource request: %s\n",
                                         uri_utf8.empty() ? "(invalid)" : uri_utf8.c_str());
                            ComPtr<ICoreWebView2WebResourceResponse> resp;
                            if (SUCCEEDED(self->env->CreateWebResourceResponse(
                                    nullptr, 403, L"Forbidden",
                                    L"Content-Type: text/plain; charset=utf-8\r\n"
                                    L"X-Content-Type-Options: nosniff\r\n",
                                    &resp)) && resp) {
                                args->put_Response(resp.Get());
                            }
                        }
                        return S_OK;
                    }).Get(),
                &tok_web_resource));
        }

        has_process_failed = SUCCEEDED(webview->add_ProcessFailed(
            Callback<ICoreWebView2ProcessFailedEventHandler>(
                [self](ICoreWebView2 *, ICoreWebView2ProcessFailedEventArgs *args) -> HRESULT {
                    COREWEBVIEW2_PROCESS_FAILED_KIND kind = COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED;
                    if (args) {
                        args->get_ProcessFailedKind(&kind);
                    }
                    std::fprintf(stderr, "[aurora:fusion] WebView2 process failed (kind=%d)\n", static_cast<int>(kind));
                    if (!self->closing && self->hwnd &&
                        kind == COREWEBVIEW2_PROCESS_FAILED_KIND_BROWSER_PROCESS_EXITED) {
                        self->result_code = AURORA_FUSION_ERR_IO;
                        DestroyWindow(self->hwnd);
                    }
                    return S_OK;
                }).Get(),
            &tok_process_failed));

        bool download_guard_required = false;
        ComPtr<ICoreWebView2_4> wv4;
        if (SUCCEEDED(webview.As(&wv4)) && wv4) {
            download_guard_required = true;
            has_download_starting = SUCCEEDED(wv4->add_DownloadStarting(
                Callback<ICoreWebView2DownloadStartingEventHandler>(
                    [](ICoreWebView2 *, ICoreWebView2DownloadStartingEventArgs *args) -> HRESULT {
                        if (args) {
                            std::fprintf(stderr, "[aurora:fusion] blocked download\n");
                            args->put_Cancel(TRUE);
                            args->put_Handled(TRUE);
                        }
                        return S_OK;
                    }).Get(),
                &tok_download_starting));
        }

        bool context_guard_required = false;
        ComPtr<ICoreWebView2_11> wv11;
        if (SUCCEEDED(webview.As(&wv11)) && wv11) {
            context_guard_required = (cfg && !cfg->dev_mode);
            has_context_menu = SUCCEEDED(wv11->add_ContextMenuRequested(
                Callback<ICoreWebView2ContextMenuRequestedEventHandler>(
                    [self](ICoreWebView2 *, ICoreWebView2ContextMenuRequestedEventArgs *args) -> HRESULT {
                        if (args && self->cfg && !self->cfg->dev_mode) {
                            args->put_Handled(TRUE);
                        }
                        return S_OK;
                    }).Get(),
                &tok_context_menu));
        }

        if (!has_nav_starting || !has_frame_nav_starting || !has_new_window ||
            !has_permission || !has_script_dialog || !has_web_message ||
            !has_web_resource || !has_process_failed ||
            (download_guard_required && !has_download_starting) ||
            (context_guard_required && !has_context_menu)) {
            std::fprintf(stderr,
                         "[aurora:fusion] error: failed to register one or more critical WebView2 security guards\n");
            result_code = AURORA_FUSION_ERR_IO;
            DestroyWindow(hwnd);
            return E_FAIL;
        }

        t_webview_init_ms = aurora_fusion_monotonic_ms();
        resize_controller();

        HRESULT nhr = webview->Navigate(start_url_w.c_str());
        if (FAILED(nhr)) {
            std::fprintf(stderr, "[aurora:fusion] error: Navigate failed (0x%08lx)\n",
                         static_cast<unsigned long>(nhr));
            result_code = AURORA_FUSION_ERR_IO;
            DestroyWindow(hwnd);
            return nhr;
        }
        return S_OK;
    }

    HRESULT on_environment_created(HRESULT hr, ICoreWebView2Environment *created) {
        if (closing || !hwnd) {
            return S_OK;
        }
        if (FAILED(hr) || !created) {
            std::fprintf(stderr, "[aurora:fusion] error: CreateCoreWebView2EnvironmentWithOptions failed (0x%08lx)\n",
                         static_cast<unsigned long>(hr));
            result_code = AURORA_FUSION_ERR_UNSUPPORTED;
            DestroyWindow(hwnd);
            return hr;
        }
        env = created;
        CoTaskMemString ver_w;
        if (SUCCEEDED(env->get_BrowserVersionString(ver_w.put()))) {
            std::string ver_utf8;
            if (wide_to_utf8_strict(ver_w.get(), ver_utf8) && !ver_utf8.empty()) {
                browser_version = std::move(ver_utf8);
            }
        }
        auto self = shared_from_this();
        HRESULT chr = env->CreateCoreWebView2Controller(
            hwnd,
            Callback<ICoreWebView2CreateCoreWebView2ControllerCompletedHandler>(
                [self](HRESULT c_hr, ICoreWebView2Controller *c) -> HRESULT {
                    return self->on_controller_created(c_hr, c);
                }).Get());
        if (FAILED(chr)) {
            std::fprintf(stderr, "[aurora:fusion] error: CreateCoreWebView2Controller dispatch failed (0x%08lx)\n",
                         static_cast<unsigned long>(chr));
            result_code = AURORA_FUSION_ERR_IO;
            DestroyWindow(hwnd);
        }
        return chr;
    }
};

LRESULT CALLBACK aurora_wnd_proc(HWND hwnd, UINT msg, WPARAM wparam, LPARAM lparam) {
    FusionRuntime *rt = reinterpret_cast<FusionRuntime *>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
    if (msg == WM_NCCREATE) {
        auto *cs = reinterpret_cast<CREATESTRUCTW *>(lparam);
        rt = reinterpret_cast<FusionRuntime *>(cs->lpCreateParams);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(rt));
        if (rt) {
            rt->hwnd = hwnd;
        }
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }

    if (!rt) {
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }

    switch (msg) {
        case WM_ERASEBKGND:
            return 1;

        case WM_NCCALCSIZE:
            if (rt->borderless_active && wparam == TRUE) {
                if (IsZoomed(hwnd)) {
                    auto *params = reinterpret_cast<NCCALCSIZE_PARAMS *>(lparam);
                    HMONITOR mon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
                    MONITORINFO mi{};
                    mi.cbSize = sizeof(mi);
                    if (GetMonitorInfoW(mon, &mi)) {
                        params->rgrc[0] = mi.rcWork;
                    }
                }
                return 0;
            }
            break;

        case WM_NCHITTEST:
            if (rt->borderless_active && rt->cfg && rt->cfg->resizable &&
                !IsZoomed(hwnd) && !rt->is_fullscreen) {
                POINT pt{ static_cast<LONG>(static_cast<short>(LOWORD(lparam))),
                          static_cast<LONG>(static_cast<short>(HIWORD(lparam))) };
                RECT wr{};
                GetWindowRect(hwnd, &wr);
                UINT dpi = GetDpiForWindow(hwnd);
                int border = MulDiv(kDefaultResizeBorderPx, dpi > 0 ? static_cast<int>(dpi) : 96, 96);
                bool left = pt.x >= wr.left && pt.x < wr.left + border;
                bool right = pt.x < wr.right && pt.x >= wr.right - border;
                bool top = pt.y >= wr.top && pt.y < wr.top + border;
                bool bottom = pt.y < wr.bottom && pt.y >= wr.bottom - border;
                if (top && left) return HTTOPLEFT;
                if (top && right) return HTTOPRIGHT;
                if (bottom && left) return HTBOTTOMLEFT;
                if (bottom && right) return HTBOTTOMRIGHT;
                if (left) return HTLEFT;
                if (right) return HTRIGHT;
                if (top) return HTTOP;
                if (bottom) return HTBOTTOM;
            }
            break;

        case WM_GETMINMAXINFO:
            if (rt->opts && rt->opts->min_width > 0 && rt->opts->min_height > 0) {
                auto *mmi = reinterpret_cast<MINMAXINFO *>(lparam);
                mmi->ptMinTrackSize.x = rt->opts->min_width;
                mmi->ptMinTrackSize.y = rt->opts->min_height;
                return 0;
            }
            break;

        case WM_SIZE:
            rt->is_maximized = (wparam == SIZE_MAXIMIZED);
            rt->resize_controller();
            if (!rt->closing) {
                rt->push_window_state();
            }
            return 0;

        case WM_ACTIVATE:
            rt->is_focused = (LOWORD(wparam) != WA_INACTIVE);
            if (!rt->closing) {
                rt->push_window_state();
            }
            return 0;

        case WM_SETFOCUS:
            rt->is_focused = true;
            if (!rt->closing && rt->controller) {
                rt->controller->MoveFocus(COREWEBVIEW2_MOVE_FOCUS_REASON_PROGRAMMATIC);
            }
            return 0;

        case WM_KILLFOCUS:
            rt->is_focused = false;
            return 0;

        case WM_DPICHANGED: {
            auto *suggested = reinterpret_cast<const RECT *>(lparam);
            if (suggested) {
                SetWindowPos(hwnd, nullptr,
                             suggested->left, suggested->top,
                             suggested->right - suggested->left,
                             suggested->bottom - suggested->top,
                             SWP_NOZORDER | SWP_NOACTIVATE);
            }
            return 0;
        }

        case WM_TIMER:
            if (wparam == kAutoCloseTimerId) {
                KillTimer(hwnd, kAutoCloseTimerId);
                rt->timer_active = false;
                rt->emit_perf_json();
                if (rt->in_modal_dialog) {
                    rt->pending_close = true;
                } else {
                    DestroyWindow(hwnd);
                }
                return 0;
            }
            break;

        case WM_CLOSE:
            DestroyWindow(hwnd);
            return 0;

        case WM_DESTROY:
            rt->cleanup();
            PostQuitMessage(0);
            return 0;

        case WM_NCDESTROY:
            SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0);
            return DefWindowProcW(hwnd, msg, wparam, lparam);

        default:
            break;
    }

    return DefWindowProcW(hwnd, msg, wparam, lparam);
}

bool ensure_window_class(HINSTANCE hinstance) {
    WNDCLASSEXW existing{};
    if (GetClassInfoExW(hinstance, kWindowClassName, &existing)) {
        return true;
    }
    WNDCLASSEXW wc{};
    wc.cbSize = sizeof(wc);
    wc.style = CS_HREDRAW | CS_VREDRAW;
    wc.lpfnWndProc = aurora_wnd_proc;
    wc.hInstance = hinstance;
    wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
    wc.hbrBackground = nullptr;
    wc.lpszClassName = kWindowClassName;
    if (!RegisterClassExW(&wc)) {
        if (GetLastError() != ERROR_CLASS_ALREADY_EXISTS) {
            return false;
        }
    }
    return true;
}

} /* namespace */

extern "C" int32_t aurora_fusion_run_v2(const AuroraFusionConfig *cfg,
                                        const AuroraFusionDesktopOpts *opts) {
    double t_start = aurora_fusion_monotonic_ms();

    int32_t vc = aurora_fusion_validate_config(cfg);
    if (vc != AURORA_FUSION_OK) {
        return vc;
    }
    if (opts && opts->app_id && aurora_fusion_validate_app_id(opts->app_id) != AURORA_FUSION_OK) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    if (ascii_starts_with_ci(cfg->start_url, "aurora://")) {
        std::fprintf(stderr,
                     "[aurora:fusion] error: aurora:// scheme is unsupported on Windows WebView2; "
                     "use %s/ with opts->assets_dir or loopback http://127.0.0.1:<port>/\n",
                     kAuroraVirtualOrigin);
        return AURORA_FUSION_ERR_UNSUPPORTED;
    }

    auto rt = std::make_shared<FusionRuntime>();
    rt->cfg = cfg;
    rt->opts = opts;
    rt->t_start_ms = t_start;
    rt->app_id = (opts && opts->app_id && opts->app_id[0] != '\0') ? opts->app_id : kDefaultAppId;

    if (!utf8_to_wide_strict(cfg->start_url, rt->start_url_w) ||
        !utf8_to_wide_strict(cfg->title, rt->title_w)) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    if (!is_safe_virtual_host_uri(cfg->start_url)) {
        return AURORA_FUSION_ERR_DENIED;
    }

    if (opts && opts->assets_dir && opts->assets_dir[0] != '\0') {
        std::wstring raw_assets_w;
        if (!utf8_to_wide_strict(opts->assets_dir, raw_assets_w) ||
            !resolve_existing_directory(raw_assets_w, rt->assets_dir_w)) {
            std::fprintf(stderr, "[aurora:fusion] error: assets_dir '%s' could not be resolved\n",
                         opts->assets_dir);
            return AURORA_FUSION_ERR_IO;
        }
    }

    HRESULT ro_hr = RoInitialize(RO_INIT_SINGLETHREADED);
    bool did_ro_init = false;
    if (ro_hr == S_OK || ro_hr == S_FALSE) {
        did_ro_init = true;
    } else if (ro_hr == RPC_E_CHANGED_MODE) {
        std::fprintf(stderr, "[aurora:fusion] error: thread is already initialized in MTA mode; WebView2 requires STA\n");
        return AURORA_FUSION_ERR_UNSUPPORTED;
    } else {
        std::fprintf(stderr, "[aurora:fusion] error: RoInitialize failed (0x%08lx)\n",
                     static_cast<unsigned long>(ro_hr));
        return AURORA_FUSION_ERR_IO;
    }

    struct RoUninitGuard {
        bool active;
        ~RoUninitGuard() {
            if (active) {
                RoUninitialize();
            }
        }
    } ro_guard{ did_ro_init };

    /* Best-effort per-monitor DPI v2; fails benignly if caller already configured DPI mode. */
    SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);

    HINSTANCE hinstance = GetModuleHandleW(nullptr);
    if (!ensure_window_class(hinstance)) {
        std::fprintf(stderr, "[aurora:fusion] error: RegisterClassExW failed (%lu)\n", GetLastError());
        return AURORA_FUSION_ERR_IO;
    }

    bool borderless = (opts && opts->borderless != 0);
    DWORD style = 0;
    if (borderless) {
        style = WS_POPUP | WS_MINIMIZEBOX | WS_SYSMENU;
        if (cfg->resizable) {
            style |= WS_THICKFRAME | WS_MAXIMIZEBOX;
        }
    } else {
        style = WS_OVERLAPPEDWINDOW;
        if (!cfg->resizable) {
            style &= ~(WS_THICKFRAME | WS_MAXIMIZEBOX);
        }
    }

    int win_w = cfg->width;
    int win_h = cfg->height;
    if (!borderless) {
        RECT adj{ 0, 0, cfg->width, cfg->height };
        if (AdjustWindowRectEx(&adj, style, FALSE, 0)) {
            win_w = adj.right - adj.left;
            win_h = adj.bottom - adj.top;
        }
    }

    RECT work_rc{ 0, 0, GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN) };
    POINT origin{ 0, 0 };
    HMONITOR mon = MonitorFromPoint(origin, MONITOR_DEFAULTTOPRIMARY);
    MONITORINFO mi{};
    mi.cbSize = sizeof(mi);
    if (GetMonitorInfoW(mon, &mi)) {
        work_rc = mi.rcWork;
    }
    int pos_x = work_rc.left + ((work_rc.right - work_rc.left) - win_w) / 2;
    int pos_y = work_rc.top + ((work_rc.bottom - work_rc.top) - win_h) / 2;

    rt->borderless_active = borderless;
    HWND hwnd = CreateWindowExW(
        0,
        kWindowClassName,
        rt->title_w.c_str(),
        style,
        pos_x, pos_y, win_w, win_h,
        nullptr, nullptr, hinstance, rt.get());
    if (!hwnd) {
        std::fprintf(stderr, "[aurora:fusion] error: CreateWindowExW failed (%lu)\n", GetLastError());
        return AURORA_FUSION_ERR_IO;
    }

    if (opts && opts->icon_path && opts->icon_path[0] != '\0') {
        std::wstring icon_w;
        if (utf8_to_wide_strict(opts->icon_path, icon_w)) {
            HICON ico = reinterpret_cast<HICON>(
                LoadImageW(nullptr, icon_w.c_str(), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE));
            if (ico) {
                rt->hicon = ico;
                SendMessageW(hwnd, WM_SETICON, ICON_BIG, reinterpret_cast<LPARAM>(ico));
                SendMessageW(hwnd, WM_SETICON, ICON_SMALL, reinterpret_cast<LPARAM>(ico));
            } else {
                std::fprintf(stderr, "[aurora:fusion] warning: icon load failed for '%s' (Win32 LoadImageW supports .ico)\n",
                             opts->icon_path);
            }
        }
    }

    if (borderless && opts && opts->rounded_corners) {
        DWORD pref = DWMWCP_ROUND;
        (void)DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, &pref, sizeof(pref));
    }

    rt->t_win32_init_ms = aurora_fusion_monotonic_ms();

    ShowWindow(hwnd, SW_SHOW);
    UpdateWindow(hwnd);
    if (opts && opts->start_fullscreen) {
        rt->set_fullscreen(true);
    }

    if (opts && opts->auto_close_ms > 0) {
        if (SetTimer(hwnd, kAutoCloseTimerId, opts->auto_close_ms, nullptr) != 0) {
            rt->timer_active = true;
        }
    }

    std::wstring user_data_dir = build_user_data_dir(rt->app_id.c_str());
    if (user_data_dir.empty()) {
        std::fprintf(stderr, "[aurora:fusion] cannot create isolated WebView2 profile\n");
        DestroyWindow(hwnd);
        return AURORA_FUSION_ERR_IO;
    }
    auto env_opts = Make<CoreWebView2EnvironmentOptions>();
    if (env_opts) {
        env_opts->put_AllowSingleSignOnUsingOSPrimaryAccount(FALSE);
    }

    HRESULT ehr = CreateCoreWebView2EnvironmentWithOptions(
        nullptr,
        user_data_dir.c_str(),
        env_opts.Get(),
        Callback<ICoreWebView2CreateCoreWebView2EnvironmentCompletedHandler>(
            [rt](HRESULT hr, ICoreWebView2Environment *env) -> HRESULT {
                return rt->on_environment_created(hr, env);
            }).Get());
    if (FAILED(ehr)) {
        std::fprintf(stderr, "[aurora:fusion] error: CreateCoreWebView2EnvironmentWithOptions failed (0x%08lx)\n",
                     static_cast<unsigned long>(ehr));
        rt->result_code = AURORA_FUSION_ERR_UNSUPPORTED;
        DestroyWindow(hwnd);
    }

    MSG msg{};
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    return rt->result_code;
}

extern "C" int32_t aurora_fusion_run(const AuroraFusionConfig *cfg) {
    return aurora_fusion_run_v2(cfg, nullptr);
}

#endif /* _WIN32 */
