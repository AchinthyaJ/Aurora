/* Aurora Fusion Windows Desktop Launcher.
 *
 * MSVC C++17 console launcher (wmain) targeting the existing Aurora Fusion C ABI
 * (`aurora_fusion.h`) plus CLI-generated `fusion_config.h`:
 *   - Default mode: serves sibling `<name>-assets\public\index.html` for
 *     `<name>-desktop.exe` under the `https://app.aurora.invalid` origin, passing
 *     `<name>-assets\public` in `opts.assets_dir` and
 *     `https://app.aurora.invalid/index.html` as `cfg.start_url`.
 *   - `--backend` mode: spawns sibling `<name>.exe` on `127.0.0.1:0` (matching
 *     the Linux launcher), reads its bound port from stderr within a bounded
 *     startup window, assigns the child to a kill-on-close Job Object before
 *     resuming it, and cleans up the job on exit or console control events.
 *   - `--auto-close-ms N` (or `--auto-close-ms=N`): passes `opts.auto_close_ms`
 *     for automated smoke runs.
 */

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>

#include "aurora_fusion.h"
#include "fusion_config.h"

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>
#include <limits>
#include <string>

namespace {

constexpr ULONGLONG kBackendStartupTimeoutMs = 15000ULL;
constexpr DWORD kBackendStopWaitMs = 3000UL;
constexpr DWORD kPipePollSleepMs = 20UL;
constexpr size_t kMaxStderrLineBuffer = 8192U;

constexpr const char *kLocalAssetsOrigin = "https://app.aurora.invalid";
constexpr const char *kLocalAssetsStartUrl = "https://app.aurora.invalid/index.html";

std::atomic<HANDLE> g_job_handle{nullptr};

BOOL WINAPI console_ctrl_handler(DWORD ctrl_type) {
    switch (ctrl_type) {
    case CTRL_C_EVENT:
    case CTRL_BREAK_EVENT:
    case CTRL_CLOSE_EVENT:
    case CTRL_LOGOFF_EVENT:
    case CTRL_SHUTDOWN_EVENT: {
        HANDLE job = g_job_handle.load(std::memory_order_acquire);
        if (job != nullptr) {
            (void)TerminateJobObject(job, 1U);
        }
        return FALSE;
    }
    default:
        return FALSE;
    }
}

struct ScopedEnvVar {
    const wchar_t *name;
    std::wstring prev_value;
    bool had_prev = false;
    bool active = false;

    ScopedEnvVar(const wchar_t *var_name, const wchar_t *new_value) : name(var_name) {
        DWORD needed = GetEnvironmentVariableW(name, nullptr, 0);
        if (needed > 0) {
            std::wstring buf(needed, L'\0');
            DWORD got = GetEnvironmentVariableW(name, &buf[0], needed);
            if (got > 0 && got < needed) {
                buf.resize(got);
                prev_value = std::move(buf);
                had_prev = true;
            }
        }
        if (SetEnvironmentVariableW(name, new_value)) {
            active = true;
        }
    }

    ~ScopedEnvVar() {
        if (!active) {
            return;
        }
        if (had_prev) {
            (void)SetEnvironmentVariableW(name, prev_value.c_str());
        } else {
            (void)SetEnvironmentVariableW(name, nullptr);
        }
    }

    ScopedEnvVar(const ScopedEnvVar &) = delete;
    ScopedEnvVar &operator=(const ScopedEnvVar &) = delete;
};

struct BackendProcess {
    HANDLE job = nullptr;
    HANDLE process = nullptr;
    HANDLE err_read = nullptr;

    BackendProcess() = default;
    ~BackendProcess() { stop(); }

    BackendProcess(const BackendProcess &) = delete;
    BackendProcess &operator=(const BackendProcess &) = delete;

    void close_stderr() {
        if (err_read != nullptr) {
            CloseHandle(err_read);
            err_read = nullptr;
        }
    }

    void stop() {
        close_stderr();
        if (job != nullptr) {
            HANDLE expected = job;
            (void)g_job_handle.compare_exchange_strong(expected, nullptr, std::memory_order_acq_rel);
            (void)TerminateJobObject(job, 0U);
        }
        if (process != nullptr) {
            (void)WaitForSingleObject(process, kBackendStopWaitMs);
            CloseHandle(process);
            process = nullptr;
        }
        if (job != nullptr) {
            CloseHandle(job);
            job = nullptr;
        }
    }
};

struct CliOptions {
    bool backend_mode = false;
    uint32_t auto_close_ms = 0;
};

bool parse_u32_strict(const wchar_t *s, uint32_t *out) {
    if (s == nullptr || s[0] == L'\0' || out == nullptr) {
        return false;
    }
    uint64_t acc = 0;
    const uint64_t max_val = static_cast<uint64_t>(std::numeric_limits<uint32_t>::max());
    for (const wchar_t *p = s; *p != L'\0'; ++p) {
        if (*p < L'0' || *p > L'9') {
            return false;
        }
        acc = acc * 10ULL + static_cast<uint64_t>(*p - L'0');
        if (acc > max_val) {
            return false;
        }
    }
    *out = static_cast<uint32_t>(acc);
    return true;
}

bool parse_args(int argc, wchar_t **argv, CliOptions *opts) {
    const wchar_t *eq_prefix = L"--auto-close-ms=";
    const size_t eq_prefix_len = std::wcslen(eq_prefix);

    for (int i = 1; i < argc; ++i) {
        const wchar_t *arg = argv[i];
        if (std::wcscmp(arg, L"--backend") == 0) {
            opts->backend_mode = true;
        } else if (std::wcscmp(arg, L"--auto-close-ms") == 0) {
            if (i + 1 >= argc || !parse_u32_strict(argv[i + 1], &opts->auto_close_ms)) {
                std::fprintf(stderr, "[aurora:fusion] error: invalid or missing value for --auto-close-ms\n");
                return false;
            }
            ++i;
        } else if (std::wcsncmp(arg, eq_prefix, eq_prefix_len) == 0) {
            if (!parse_u32_strict(arg + eq_prefix_len, &opts->auto_close_ms)) {
                std::fprintf(stderr, "[aurora:fusion] error: invalid value for --auto-close-ms\n");
                return false;
            }
        } else {
            std::fwprintf(stderr, L"[aurora:fusion] error: unknown argument '%s'\n", arg);
            std::fprintf(stderr, "usage: <name>-desktop.exe [--backend] [--auto-close-ms N]\n");
            return false;
        }
    }
    return true;
}

bool get_self_exe_path(std::wstring &out) {
    std::wstring buf(512, L'\0');
    for (;;) {
        DWORD n = GetModuleFileNameW(nullptr, &buf[0], static_cast<DWORD>(buf.size()));
        if (n == 0) {
            return false;
        }
        if (n < static_cast<DWORD>(buf.size())) {
            buf.resize(n);
            out = std::move(buf);
            return true;
        }
        if (buf.size() >= 32768U) {
            return false;
        }
        buf.resize(buf.size() * 2U);
    }
}

bool resolve_base_path(std::wstring &base_path_out) {
    std::wstring self_path;
    if (!get_self_exe_path(self_path)) {
        return false;
    }

    size_t sep = self_path.find_last_of(L"\\/");
    size_t name_start = (sep == std::wstring::npos) ? 0U : (sep + 1U);
    std::wstring filename = self_path.substr(name_start);

    const wchar_t *suffix = L"-desktop.exe";
    const size_t suffix_len = std::wcslen(suffix);
    if (filename.size() <= suffix_len) {
        return false;
    }
    if (_wcsicmp(filename.c_str() + (filename.size() - suffix_len), suffix) != 0) {
        return false;
    }

    base_path_out = self_path.substr(0, self_path.size() - suffix_len);
    return true;
}

bool is_existing_dir(const std::wstring &path) {
    DWORD attr = GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_REPARSE_POINT) &&
           (attr & FILE_ATTRIBUTE_DIRECTORY) != 0;
}

bool is_existing_file(const std::wstring &path) {
    DWORD attr = GetFileAttributesW(path.c_str());
    return attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_REPARSE_POINT) &&
           (attr & FILE_ATTRIBUTE_DIRECTORY) == 0;
}

bool wide_to_utf8(const std::wstring &src, std::string &out) {
    if (src.empty()) {
        out.clear();
        return true;
    }
    if (src.size() > static_cast<size_t>(std::numeric_limits<int>::max())) {
        return false;
    }
    int len = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS,
                                  src.data(), static_cast<int>(src.size()),
                                  nullptr, 0, nullptr, nullptr);
    if (len <= 0) {
        return false;
    }
    std::string buf(static_cast<size_t>(len), '\0');
    int written = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS,
                                      src.data(), static_cast<int>(src.size()),
                                      &buf[0], len, nullptr, nullptr);
    if (written != len) {
        return false;
    }
    out = std::move(buf);
    return true;
}

HANDLE get_inheritable_std_handle(DWORD std_id) {
    HANDLE h = GetStdHandle(std_id);
    if (h == nullptr || h == INVALID_HANDLE_VALUE) {
        return nullptr;
    }
    DWORD flags = 0;
    if (!GetHandleInformation(h, &flags) || (flags & HANDLE_FLAG_INHERIT) == 0) {
        return nullptr;
    }
    return h;
}

bool is_port_delimiter(char c) {
    return c == '\0' || c == '\r' || c == '\n' || c == ' ' || c == '\t' ||
           c == '/' || c == ')' || c == ']' || c == ',' || c == ';';
}

int parse_loopback_port_from_line(const std::string &line) {
    constexpr const char *kMarker = "http://127.0.0.1:";
    const size_t marker_len = std::strlen(kMarker);

    size_t pos = 0;
    while ((pos = line.find(kMarker, pos)) != std::string::npos) {
        size_t i = pos + marker_len;
        if (i < line.size() && line[i] >= '0' && line[i] <= '9') {
            uint32_t port = 0;
            bool overflow = false;
            while (i < line.size() && line[i] >= '0' && line[i] <= '9') {
                port = port * 10U + static_cast<uint32_t>(line[i] - '0');
                if (port > 65535U) {
                    overflow = true;
                    break;
                }
                ++i;
            }
            if (!overflow && port >= 1U && port <= 65535U) {
                char next = (i < line.size()) ? line[i] : '\0';
                if (is_port_delimiter(next)) {
                    return static_cast<int>(port);
                }
            }
        }
        pos += marker_len;
    }
    return 0;
}

bool spawn_backend(const std::wstring &web_bin, const std::wstring &assets_root, BackendProcess &bp) {
    HANDLE job = CreateJobObjectW(nullptr, nullptr);
    if (job == nullptr) {
        std::fprintf(stderr, "[aurora:fusion] error: CreateJobObjectW failed (%lu)\n", GetLastError());
        return false;
    }
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION jeli{};
    jeli.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, &jeli, sizeof(jeli))) {
        std::fprintf(stderr, "[aurora:fusion] error: SetInformationJobObject failed (%lu)\n", GetLastError());
        CloseHandle(job);
        return false;
    }
    bp.job = job;

    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;

    HANDLE err_read = nullptr;
    HANDLE err_write = nullptr;
    if (!CreatePipe(&err_read, &err_write, &sa, 0)) {
        std::fprintf(stderr, "[aurora:fusion] error: CreatePipe failed (%lu)\n", GetLastError());
        return false;
    }
    if (!SetHandleInformation(err_read, HANDLE_FLAG_INHERIT, 0)) {
        std::fprintf(stderr, "[aurora:fusion] error: SetHandleInformation failed (%lu)\n", GetLastError());
        CloseHandle(err_read);
        CloseHandle(err_write);
        return false;
    }
    bp.err_read = err_read;

    STARTUPINFOW si{};
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = get_inheritable_std_handle(STD_INPUT_HANDLE);
    si.hStdOutput = get_inheritable_std_handle(STD_OUTPUT_HANDLE);
    si.hStdError = err_write;

    const wchar_t *child_cwd = nullptr;
    if (is_existing_dir(assets_root)) {
        child_cwd = assets_root.c_str();
    } else {
        std::fwprintf(stderr, L"[aurora:fusion] warning: assets dir '%s' not found; inheriting cwd\n",
                      assets_root.c_str());
    }

    std::wstring cmdline = L"\"" + web_bin + L"\"";
    PROCESS_INFORMATION pi{};
    BOOL created = FALSE;
    {
        ScopedEnvVar host_env(L"AURORA_HOST", L"127.0.0.1");
        ScopedEnvVar port_env(L"AURORA_PORT", L"0");
        if (!host_env.active || !port_env.active) {
            std::fprintf(stderr, "[aurora:fusion] error: failed to configure backend environment\n");
            CloseHandle(err_write);
            return false;
        }
        created = CreateProcessW(web_bin.c_str(),
                                 &cmdline[0],
                                 nullptr,
                                 nullptr,
                                 TRUE,
                                 CREATE_SUSPENDED,
                                 nullptr,
                                 child_cwd,
                                 &si,
                                 &pi);
    }

    CloseHandle(err_write);

    if (!created) {
        std::fprintf(stderr, "[aurora:fusion] error: CreateProcessW failed (%lu)\n", GetLastError());
        return false;
    }

    bp.process = pi.hProcess;
    if (!AssignProcessToJobObject(bp.job, bp.process)) {
        std::fprintf(stderr, "[aurora:fusion] error: AssignProcessToJobObject failed (%lu)\n", GetLastError());
        (void)TerminateProcess(bp.process, 1U);
        CloseHandle(pi.hThread);
        return false;
    }

    g_job_handle.store(bp.job, std::memory_order_release);

    if (ResumeThread(pi.hThread) == static_cast<DWORD>(-1)) {
        std::fprintf(stderr, "[aurora:fusion] error: ResumeThread failed (%lu)\n", GetLastError());
        CloseHandle(pi.hThread);
        return false;
    }
    CloseHandle(pi.hThread);
    return true;
}

int wait_for_backend_port(BackendProcess &bp) {
    const ULONGLONG deadline = GetTickCount64() + kBackendStartupTimeoutMs;
    std::string line_buf;
    char chunk[512];
    bool timed_out = false;

    for (;;) {
        DWORD avail = 0;
        if (!PeekNamedPipe(bp.err_read, nullptr, 0, nullptr, &avail, nullptr)) {
            break;
        }

        if (avail > 0) {
            DWORD to_read = std::min<DWORD>(avail, static_cast<DWORD>(sizeof(chunk)));
            DWORD got = 0;
            if (!ReadFile(bp.err_read, chunk, to_read, &got, nullptr) || got == 0) {
                break;
            }
            line_buf.append(chunk, got);

            size_t nl_pos = 0;
            while ((nl_pos = line_buf.find('\n')) != std::string::npos) {
                std::string line = line_buf.substr(0, nl_pos + 1U);
                line_buf.erase(0, nl_pos + 1U);
                int port = parse_loopback_port_from_line(line);
                if (port > 0) {
                    return port;
                }
                std::fwrite(line.data(), 1, line.size(), stderr);
            }

            if (line_buf.size() > kMaxStderrLineBuffer) {
                int port = parse_loopback_port_from_line(line_buf);
                if (port > 0) {
                    return port;
                }
                std::fwrite(line_buf.data(), 1, line_buf.size(), stderr);
                line_buf.clear();
            }
            continue;
        }

        if (WaitForSingleObject(bp.process, 0) == WAIT_OBJECT_0) {
            DWORD trailing = 0;
            if (!PeekNamedPipe(bp.err_read, nullptr, 0, nullptr, &trailing, nullptr) || trailing == 0) {
                break;
            }
            continue;
        }

        ULONGLONG now = GetTickCount64();
        if (now >= deadline) {
            timed_out = true;
            break;
        }
        DWORD sleep_ms = static_cast<DWORD>(std::min<ULONGLONG>(deadline - now, kPipePollSleepMs));
        Sleep(sleep_ms);
    }

    if (!line_buf.empty()) {
        int port = parse_loopback_port_from_line(line_buf);
        if (port > 0) {
            return port;
        }
        std::fwrite(line_buf.data(), 1, line_buf.size(), stderr);
    }

    if (timed_out) {
        std::fprintf(stderr, "[aurora:fusion] error: backend startup timed out after %llu ms\n",
                     static_cast<unsigned long long>(kBackendStartupTimeoutMs));
    } else {
        DWORD exit_code = 0;
        if (GetExitCodeProcess(bp.process, &exit_code) && exit_code != STILL_ACTIVE) {
            std::fprintf(stderr, "[aurora:fusion] error: backend exited before reporting a port (code %lu)\n",
                         exit_code);
        } else {
            std::fprintf(stderr, "[aurora:fusion] error: backend server did not report a listening port\n");
        }
    }
    return 0;
}

size_t count_fusion_caps() {
    size_t count = 0;
    while (fusion_caps[count] != nullptr) {
        ++count;
    }
    return count;
}

}  // namespace

int wmain(int argc, wchar_t **argv) {
    CliOptions cli{};
    if (!parse_args(argc, argv, &cli)) {
        return 1;
    }
    if (!(cli.backend_mode ? FUSION_BACKEND : FUSION_LOCAL)) {
        std::fprintf(stderr, "[aurora:fusion] selected mode denied by fusion.allowed_origins\n");
        return 1;
    }

    std::wstring base_path;
    if (!resolve_base_path(base_path)) {
        std::fprintf(stderr, "[aurora:fusion] error: expected launcher named <name>-desktop.exe\n");
        return 1;
    }

    std::wstring assets_root = base_path + L"-assets";
    std::wstring assets_public = assets_root + L"\\public";
    std::wstring index_html = assets_public + L"\\index.html";

    std::string origin_str;
    std::string start_url_str;
    std::string assets_dir_utf8;
    BackendProcess backend;

    if (cli.backend_mode) {
        std::wstring web_bin = base_path + L".exe";
        if (!is_existing_file(web_bin)) {
            std::fwprintf(stderr, L"[aurora:fusion] error: paired backend binary '%s' not found\n",
                          web_bin.c_str());
            return 1;
        }

        (void)SetConsoleCtrlHandler(console_ctrl_handler, TRUE);

        if (!spawn_backend(web_bin, assets_root, backend)) {
            return 1;
        }

        int port = wait_for_backend_port(backend);
        backend.close_stderr();
        if (port <= 0) {
            return 1;
        }

        origin_str = "http://127.0.0.1:" + std::to_string(port);
        start_url_str = origin_str + "/";
    } else {
        if (!is_existing_dir(assets_root) || !is_existing_dir(assets_public) || !is_existing_file(index_html)) {
            std::fwprintf(stderr, L"[aurora:fusion] error: local assets not found at '%s'\n",
                          index_html.c_str());
            return 1;
        }
        if (!wide_to_utf8(assets_public, assets_dir_utf8)) {
            std::fprintf(stderr, "[aurora:fusion] error: failed to encode assets directory as UTF-8\n");
            return 1;
        }

        origin_str = kLocalAssetsOrigin;
        start_url_str = kLocalAssetsStartUrl;
    }

    const size_t cap_count = count_fusion_caps();
    const char *origins[1] = { origin_str.c_str() };

    AuroraFusionConfig cfg{};
    cfg.title = FUSION_TITLE;
    cfg.start_url = start_url_str.c_str();
    cfg.width = static_cast<int32_t>(FUSION_WIDTH);
    cfg.height = static_cast<int32_t>(FUSION_HEIGHT);
    cfg.resizable = static_cast<uint8_t>(FUSION_RESIZABLE ? 1U : 0U);
    cfg.dev_mode = 0;
    cfg.allow_clipboard = 0;
    cfg.allow_notifications = 0;
    cfg.allowed_origins = origins;
    cfg.allowed_origin_count = 1;
    cfg.allowed_capabilities = (cap_count > 0) ? fusion_caps : nullptr;
    cfg.allowed_capability_count = cap_count;

    AuroraFusionDesktopOpts opts{};
    opts.min_width = FUSION_MIN_WIDTH;
    opts.min_height = FUSION_MIN_HEIGHT;
    opts.borderless = FUSION_BORDERLESS;
    opts.rounded_corners = FUSION_ROUNDED;
    opts.assets_dir = cli.backend_mode ? nullptr : assets_dir_utf8.c_str();
    opts.app_id = FUSION_APP_ID;
    opts.auto_close_ms = cli.auto_close_ms;
    opts.perf_log = cli.auto_close_ms != 0;

    int32_t rc = aurora_fusion_run_v2(&cfg, &opts);
    backend.stop();
    if (rc != AURORA_FUSION_OK) {
        std::fprintf(stderr, "[aurora:fusion] error: aurora_fusion_run_v2 failed (%d)\n", rc);
        return 1;
    }
    return 0;
}
