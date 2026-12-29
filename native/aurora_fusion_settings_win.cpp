#if !defined(_WIN32)
#error "native/aurora_fusion_settings_win.cpp is Windows-only."
#endif

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "aurora_fusion.h"

#include <windows.h>
#include <sddl.h>

#include <atomic>
#include <climits>
#include <cstdint>
#include <cstring>
#include <cwchar>
#include <string>
#include <vector>

#if defined(_MSC_VER)
#pragma comment(lib, "advapi32.lib")
#endif

namespace {

constexpr wchar_t kAuroraDirName[] = L"aurora";
constexpr wchar_t kSettingsFileName[] = L"settings.json";
constexpr wchar_t kLocalAppDataRel[] = L"AppData\\Local";
constexpr DWORD kMaxReadChunk = 65536u;
constexpr int kMaxTempAttempts = 8;

struct UniqueHandle {
    HANDLE value = INVALID_HANDLE_VALUE;

    UniqueHandle() noexcept = default;
    explicit UniqueHandle(HANDLE h) noexcept : value(h) {}
    UniqueHandle(const UniqueHandle &) = delete;
    UniqueHandle &operator=(const UniqueHandle &) = delete;

    UniqueHandle(UniqueHandle &&other) noexcept : value(other.value) {
        other.value = INVALID_HANDLE_VALUE;
    }

    UniqueHandle &operator=(UniqueHandle &&other) noexcept {
        if (this != &other) {
            reset();
            value = other.value;
            other.value = INVALID_HANDLE_VALUE;
        }
        return *this;
    }

    ~UniqueHandle() noexcept { reset(); }

    bool valid() const noexcept {
        return value != INVALID_HANDLE_VALUE && value != nullptr;
    }

    HANDLE release() noexcept {
        HANDLE h = value;
        value = INVALID_HANDLE_VALUE;
        return h;
    }

    void reset(HANDLE h = INVALID_HANDLE_VALUE) noexcept {
        if (valid()) {
            CloseHandle(value);
        }
        value = h;
    }
};

struct LocalMem {
    void *ptr = nullptr;

    LocalMem() noexcept = default;
    explicit LocalMem(void *p) noexcept : ptr(p) {}
    LocalMem(const LocalMem &) = delete;
    LocalMem &operator=(const LocalMem &) = delete;

    ~LocalMem() noexcept {
        if (ptr != nullptr) {
            LocalFree(ptr);
        }
    }
};

struct TempFileGuard {
    std::wstring path;
    bool armed = false;

    explicit TempFileGuard(std::wstring p) : path(std::move(p)), armed(true) {}
    TempFileGuard(const TempFileGuard &) = delete;
    TempFileGuard &operator=(const TempFileGuard &) = delete;

    ~TempFileGuard() noexcept {
        if (armed && !path.empty()) {
            DeleteFileW(path.c_str());
        }
    }

    void disarm() noexcept { armed = false; }
};

static bool is_ascii_alpha(wchar_t c) noexcept {
    return (c >= L'A' && c <= L'Z') || (c >= L'a' && c <= L'z');
}

static bool ascii_iequals(const char *a, const char *b) noexcept {
    while (*a != '\0' && *b != '\0') {
        char ca = *a;
        char cb = *b;
        if (ca >= 'A' && ca <= 'Z') ca = static_cast<char>(ca + ('a' - 'A'));
        if (cb >= 'A' && cb <= 'Z') cb = static_cast<char>(cb + ('a' - 'A'));
        if (ca != cb) return false;
        ++a;
        ++b;
    }
    return *a == '\0' && *b == '\0';
}

/* Windows-specific path safety beyond the shared aurora_fusion_validate_app_id check. */
static bool is_win_reserved_name(const char *app_id) noexcept {
    if (!app_id) return true;
    static const char *const kReserved[] = {
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"
    };
    for (const char *name : kReserved) {
        if (ascii_iequals(app_id, name)) {
            return true;
        }
    }
    return false;
}

static bool is_valid_utf8(const char *data, size_t len) noexcept {
    if (!data || len == 0 || len > static_cast<size_t>(INT_MAX)) {
        return false;
    }
    return MultiByteToWideChar(
               CP_UTF8, MB_ERR_INVALID_CHARS, data, static_cast<int>(len), nullptr, 0) > 0;
}

static bool utf8_to_wide(const char *data, size_t len, std::wstring &out) {
    out.clear();
    if (!data || len == 0) {
        return len == 0;
    }
    if (len > static_cast<size_t>(INT_MAX)) {
        return false;
    }
    const int needed = MultiByteToWideChar(
        CP_UTF8, MB_ERR_INVALID_CHARS, data, static_cast<int>(len), nullptr, 0);
    if (needed <= 0) {
        return false;
    }
    out.assign(static_cast<size_t>(needed), L'\0');
    const int written = MultiByteToWideChar(
        CP_UTF8, MB_ERR_INVALID_CHARS, data, static_cast<int>(len), &out[0], needed);
    if (written != needed) {
        out.clear();
        return false;
    }
    if (out.find(L'\0') != std::wstring::npos) {
        out.clear();
        return false;
    }
    return true;
}

static bool wide_to_utf8(const std::wstring &in, std::string &out) {
    out.clear();
    if (in.empty()) {
        return true;
    }
    if (in.size() > static_cast<size_t>(INT_MAX)) {
        return false;
    }
    if (in.find(L'\0') != std::wstring::npos) {
        return false;
    }
    const int needed = WideCharToMultiByte(
        CP_UTF8, WC_ERR_INVALID_CHARS, in.data(), static_cast<int>(in.size()),
        nullptr, 0, nullptr, nullptr);
    if (needed <= 0) {
        return false;
    }
    out.assign(static_cast<size_t>(needed), '\0');
    const int written = WideCharToMultiByte(
        CP_UTF8, WC_ERR_INVALID_CHARS, in.data(), static_cast<int>(in.size()),
        &out[0], needed, nullptr, nullptr);
    if (written != needed) {
        out.clear();
        return false;
    }
    if (out.find('\0') != std::string::npos) {
        out.clear();
        return false;
    }
    return true;
}

static bool is_invalid_path_char(wchar_t c) noexcept {
    if (c < 0x20u) return true;
    switch (c) {
        case L'<':
        case L'>':
        case L'"':
        case L'|':
        case L'?':
        case L'*':
        case L':':
            return true;
        default:
            return false;
    }
}

/* Validates and normalizes an absolute drive-letter Windows path (X:\...).
 * Rejects relative paths, UNC/device prefixes, ADS colons, control chars,
 * wildcard/reserved characters, and '.' / '..' segments. */
static bool normalize_drive_abs_path(const std::wstring &raw, std::wstring &out) {
    out.clear();
    if (raw.size() < 3) {
        return false;
    }
    if (!is_ascii_alpha(raw[0]) || raw[1] != L':' || (raw[2] != L'\\' && raw[2] != L'/')) {
        return false;
    }

    std::wstring norm;
    norm.reserve(raw.size());
    norm.push_back(raw[0]);
    norm.push_back(L':');
    norm.push_back(L'\\');

    size_t i = 3;
    while (i < raw.size()) {
        while (i < raw.size() && (raw[i] == L'\\' || raw[i] == L'/')) {
            ++i;
        }
        if (i >= raw.size()) {
            break;
        }
        const size_t seg_start = i;
        while (i < raw.size() && raw[i] != L'\\' && raw[i] != L'/') {
            if (is_invalid_path_char(raw[i])) {
                return false;
            }
            ++i;
        }
        const size_t seg_len = i - seg_start;
        if (seg_len == 1 && raw[seg_start] == L'.') {
            return false;
        }
        if (seg_len == 2 && raw[seg_start] == L'.' && raw[seg_start + 1] == L'.') {
            return false;
        }
        if (norm.size() > 3) {
            norm.push_back(L'\\');
        }
        norm.append(raw, seg_start, seg_len);
    }

    out = std::move(norm);
    return true;
}

static std::wstring join_path(const std::wstring &parent, const wchar_t *child) {
    std::wstring out = parent;
    if (!out.empty() && out.back() != L'\\') {
        out.push_back(L'\\');
    }
    out.append(child);
    return out;
}

/* Extended-length prefix bypasses MAX_PATH limits and Win32 normalization quirks.
 * Callers must only pass paths normalized by normalize_drive_abs_path. */
static std::wstring to_extended_path(const std::wstring &normalized) {
    std::wstring out;
    out.reserve(normalized.size() + 4);
    out.append(L"\\\\?\\");
    out.append(normalized);
    return out;
}

static bool get_env_var_wide(const wchar_t *name, std::wstring &out) {
    out.clear();
    for (int attempt = 0; attempt < 4; ++attempt) {
        const DWORD needed = GetEnvironmentVariableW(name, nullptr, 0);
        if (needed == 0) {
            return false;
        }
        std::wstring buf(static_cast<size_t>(needed), L'\0');
        const DWORD written = GetEnvironmentVariableW(name, &buf[0], needed);
        if (written == 0) {
            return false;
        }
        if (written < needed) {
            buf.resize(static_cast<size_t>(written));
            if (buf.find(L'\0') != std::wstring::npos) {
                return false;
            }
            out = std::move(buf);
            return !out.empty();
        }
    }
    return false;
}

struct SettingsPaths {
    std::wstring base_dir;
    std::wstring aurora_dir;
    std::wstring app_dir;
    std::wstring settings_file;
};

static int32_t resolve_settings_base_dir(std::wstring &out_base) {
    out_base.clear();
    std::wstring raw;
    if (get_env_var_wide(L"LOCALAPPDATA", raw) && normalize_drive_abs_path(raw, out_base)) {
        return AURORA_FUSION_OK;
    }
    if (get_env_var_wide(L"USERPROFILE", raw)) {
        std::wstring profile_norm;
        if (normalize_drive_abs_path(raw, profile_norm)) {
            out_base = join_path(profile_norm, kLocalAppDataRel);
            return AURORA_FUSION_OK;
        }
    }
    return AURORA_FUSION_ERR_UNSUPPORTED;
}

static int32_t resolve_settings_paths(const char *app_id, SettingsPaths &out) {
    if (aurora_fusion_validate_app_id(app_id) != AURORA_FUSION_OK || is_win_reserved_name(app_id)) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    std::wstring app_id_w;
    if (!utf8_to_wide(app_id, std::strlen(app_id), app_id_w) || app_id_w.empty()) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    const int32_t base_rc = resolve_settings_base_dir(out.base_dir);
    if (base_rc != AURORA_FUSION_OK) {
        return base_rc;
    }
    out.aurora_dir = join_path(out.base_dir, kAuroraDirName);
    out.app_dir = join_path(out.aurora_dir, app_id_w.c_str());
    out.settings_file = join_path(out.app_dir, kSettingsFileName);
    return AURORA_FUSION_OK;
}

static bool build_private_sd(bool for_directory, LocalMem &out_sd) {
    HANDLE raw_token = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &raw_token)) {
        return false;
    }
    UniqueHandle token(raw_token);

    DWORD needed = 0;
    GetTokenInformation(token.value, TokenUser, nullptr, 0, &needed);
    if (needed == 0 || GetLastError() != ERROR_INSUFFICIENT_BUFFER) {
        return false;
    }
    std::vector<uint8_t> token_buf(needed);
    if (!GetTokenInformation(token.value, TokenUser, token_buf.data(), needed, &needed)) {
        return false;
    }
    const auto *token_user = reinterpret_cast<const TOKEN_USER *>(token_buf.data());
    LPWSTR sid_raw = nullptr;
    if (!ConvertSidToStringSidW(token_user->User.Sid, &sid_raw) || sid_raw == nullptr) {
        return false;
    }
    LocalMem sid_guard(sid_raw);

    std::wstring sddl = for_directory
                            ? L"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;"
                            : L"D:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;";
    sddl.append(sid_raw);
    sddl.push_back(L')');

    PSECURITY_DESCRIPTOR sd = nullptr;
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl.c_str(), SDDL_REVISION_1, &sd, nullptr) ||
        sd == nullptr) {
        return false;
    }
    out_sd.ptr = sd;
    return true;
}

static bool is_not_found_error(DWORD err) noexcept {
    return err == ERROR_FILE_NOT_FOUND || err == ERROR_PATH_NOT_FOUND;
}

enum class DirOpenResult {
    Ok,
    NotFound,
    DeniedReparseOrNotDir,
    IoError
};

/* Opens a directory without following reparse points and pins it against rename/delete
 * by omitting FILE_SHARE_DELETE while the returned handle remains open. */
static DirOpenResult open_dir_no_reparse_pinned(const std::wstring &normalized_path,
                                                UniqueHandle &out_handle) {
    out_handle.reset();
    const std::wstring ext = to_extended_path(normalized_path);
    HANDLE h = CreateFileW(
        ext.c_str(),
        FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        nullptr,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
        nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        const DWORD err = GetLastError();
        if (is_not_found_error(err)) {
            return DirOpenResult::NotFound;
        }
        return DirOpenResult::IoError;
    }
    UniqueHandle guard(h);

    BY_HANDLE_FILE_INFORMATION info{};
    if (!GetFileInformationByHandle(guard.value, &info)) {
        return DirOpenResult::IoError;
    }
    if ((info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 ||
        (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) == 0) {
        return DirOpenResult::DeniedReparseOrNotDir;
    }
    out_handle = std::move(guard);
    return DirOpenResult::Ok;
}

static int32_t ensure_and_pin_dir(const std::wstring &normalized_path,
                                  PSECURITY_DESCRIPTOR sd,
                                  UniqueHandle &out_handle) {
    const std::wstring ext = to_extended_path(normalized_path);
    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(sa);
    sa.lpSecurityDescriptor = sd;
    sa.bInheritHandle = FALSE;

    if (!CreateDirectoryW(ext.c_str(), &sa)) {
        const DWORD err = GetLastError();
        if (err != ERROR_ALREADY_EXISTS) {
            return AURORA_FUSION_ERR_IO;
        }
    }

    const DirOpenResult rc = open_dir_no_reparse_pinned(normalized_path, out_handle);
    if (rc == DirOpenResult::Ok) {
        return AURORA_FUSION_OK;
    }
    if (rc == DirOpenResult::DeniedReparseOrNotDir) {
        return AURORA_FUSION_ERR_DENIED;
    }
    return AURORA_FUSION_ERR_IO;
}

static int32_t check_target_not_reparse_or_dir(const std::wstring &normalized_file) {
    const std::wstring ext = to_extended_path(normalized_file);
    HANDLE h = CreateFileW(
        ext.c_str(),
        FILE_READ_ATTRIBUTES,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        nullptr,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
        nullptr);
    if (h == INVALID_HANDLE_VALUE) {
        const DWORD err = GetLastError();
        if (is_not_found_error(err)) {
            return AURORA_FUSION_OK;
        }
        return AURORA_FUSION_ERR_IO;
    }
    UniqueHandle guard(h);

    BY_HANDLE_FILE_INFORMATION info{};
    if (!GetFileInformationByHandle(guard.value, &info)) {
        return AURORA_FUSION_ERR_IO;
    }
    if ((info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 ||
        (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0) {
        return AURORA_FUSION_ERR_DENIED;
    }
    return AURORA_FUSION_OK;
}

static std::wstring make_temp_file_path(const std::wstring &app_dir) {
    static std::atomic<uint64_t> g_seq{1};
    LARGE_INTEGER qpc{};
    QueryPerformanceCounter(&qpc);
    const uint64_t seq = g_seq.fetch_add(1, std::memory_order_relaxed);
    const DWORD pid = GetCurrentProcessId();
    const DWORD tid = GetCurrentThreadId();
    const uint64_t nonce = static_cast<uint64_t>(qpc.QuadPart) ^ (seq * 0x9e3779b97f4a7c15ULL);

    wchar_t name[128];
    const int n = swprintf_s(
        name, L"settings.json.tmp.%lu.%lu.%08lx%08lx",
        static_cast<unsigned long>(pid),
        static_cast<unsigned long>(tid),
        static_cast<unsigned long>((nonce >> 32) & 0xffffffffu),
        static_cast<unsigned long>(nonce & 0xffffffffu));
    if (n <= 0) {
        return std::wstring();
    }
    return join_path(app_dir, name);
}

static bool write_all(HANDLE h, const char *data, size_t len) noexcept {
    size_t written_total = 0;
    while (written_total < len) {
        const size_t rem = len - written_total;
        const DWORD chunk = rem > kMaxReadChunk ? kMaxReadChunk : static_cast<DWORD>(rem);
        DWORD written = 0;
        if (!WriteFile(h, data + written_total, chunk, &written, nullptr) || written == 0) {
            return false;
        }
        written_total += static_cast<size_t>(written);
    }
    return true;
}

static void write_fallback(const char *fallback_json,
                           size_t fb_len,
                           char *out_buf,
                           int32_t *out_recovered,
                           int32_t recovered) noexcept {
    std::memcpy(out_buf, fallback_json, fb_len + 1);
    if (out_recovered != nullptr) {
        *out_recovered = recovered;
    }
}

}  // namespace

extern "C" double aurora_fusion_monotonic_ms(void) {
    static const int64_t freq_hz = []() noexcept -> int64_t {
        LARGE_INTEGER freq{};
        if (!QueryPerformanceFrequency(&freq) || freq.QuadPart <= 0) {
            return 0;
        }
        return freq.QuadPart;
    }();
    if (freq_hz <= 0) {
        return 0.0;
    }
    LARGE_INTEGER counter{};
    if (!QueryPerformanceCounter(&counter) || counter.QuadPart < 0) {
        return 0.0;
    }
    const int64_t q = counter.QuadPart;
    const int64_t whole_s = q / freq_hz;
    const int64_t rem = q % freq_hz;
    return static_cast<double>(whole_s) * 1000.0 +
           (static_cast<double>(rem) * 1000.0) / static_cast<double>(freq_hz);
}

extern "C" int32_t aurora_fusion_settings_path(const char *app_id, char *out_path, size_t cap) {
    if (!out_path || cap < 32) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    try {
        SettingsPaths paths;
        const int32_t rc = resolve_settings_paths(app_id, paths);
        if (rc != AURORA_FUSION_OK) {
            return rc;
        }
        std::string utf8;
        if (!wide_to_utf8(paths.settings_file, utf8)) {
            return AURORA_FUSION_ERR_INVALID_ARG;
        }
        if (utf8.size() + 1 > cap) {
            return AURORA_FUSION_ERR_INVALID_ARG;
        }
        std::memcpy(out_path, utf8.c_str(), utf8.size() + 1);
        return AURORA_FUSION_OK;
    } catch (...) {
        return AURORA_FUSION_ERR_IO;
    }
}

extern "C" int32_t aurora_fusion_settings_load_safe(const char *app_id,
                                                    const char *fallback_json,
                                                    char *out_buf,
                                                    size_t out_cap,
                                                    int32_t *out_recovered) {
    if (out_recovered != nullptr) {
        *out_recovered = 0;
    }
    if (!fallback_json || !out_buf || out_cap < 4) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }
    const size_t fb_len = std::strlen(fallback_json);
    if (fb_len + 1 > out_cap) {
        return AURORA_FUSION_ERR_TOO_LARGE;
    }

    try {
        SettingsPaths paths;
        if (resolve_settings_paths(app_id, paths) != AURORA_FUSION_OK) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 1);
            return AURORA_FUSION_OK;
        }

        /* Pin each ancestor dir against reparse-point / rename swaps while reading. */
        UniqueHandle base_dir_h;
        UniqueHandle aurora_dir_h;
        UniqueHandle app_dir_h;

        const DirOpenResult base_rc = open_dir_no_reparse_pinned(paths.base_dir, base_dir_h);
        if (base_rc == DirOpenResult::NotFound) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 0);
            return AURORA_FUSION_OK;
        }
        if (base_rc != DirOpenResult::Ok) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 1);
            return AURORA_FUSION_OK;
        }

        const DirOpenResult aurora_rc = open_dir_no_reparse_pinned(paths.aurora_dir, aurora_dir_h);
        if (aurora_rc == DirOpenResult::NotFound) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 0);
            return AURORA_FUSION_OK;
        }
        if (aurora_rc != DirOpenResult::Ok) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 1);
            return AURORA_FUSION_OK;
        }

        const DirOpenResult app_rc = open_dir_no_reparse_pinned(paths.app_dir, app_dir_h);
        if (app_rc == DirOpenResult::NotFound) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 0);
            return AURORA_FUSION_OK;
        }
        if (app_rc != DirOpenResult::Ok) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 1);
            return AURORA_FUSION_OK;
        }

        const std::wstring ext_file = to_extended_path(paths.settings_file);
        HANDLE raw_file = CreateFileW(
            ext_file.c_str(),
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_DELETE,
            nullptr,
            OPEN_EXISTING,
            FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_SEQUENTIAL_SCAN,
            nullptr);
        if (raw_file == INVALID_HANDLE_VALUE) {
            const DWORD err = GetLastError();
            write_fallback(fallback_json, fb_len, out_buf, out_recovered,
                           is_not_found_error(err) ? 0 : 1);
            return AURORA_FUSION_OK;
        }
        UniqueHandle file_h(raw_file);

        if (GetFileType(file_h.value) != FILE_TYPE_DISK) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 1);
            return AURORA_FUSION_OK;
        }

        BY_HANDLE_FILE_INFORMATION info{};
        if (!GetFileInformationByHandle(file_h.value, &info) ||
            (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 ||
            (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 1);
            return AURORA_FUSION_OK;
        }

        const uint64_t file_size =
            (static_cast<uint64_t>(info.nFileSizeHigh) << 32) |
            static_cast<uint64_t>(info.nFileSizeLow);
        if (file_size == 0 ||
            file_size > AURORA_FUSION_MAX_SETTINGS_BYTES ||
            file_size + 1 > static_cast<uint64_t>(out_cap)) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 1);
            return AURORA_FUSION_OK;
        }

        const size_t expected = static_cast<size_t>(file_size);
        size_t total = 0;
        while (total < expected) {
            const size_t rem = expected - total;
            const DWORD to_read = rem > kMaxReadChunk ? kMaxReadChunk : static_cast<DWORD>(rem);
            DWORD got = 0;
            if (!ReadFile(file_h.value, out_buf + total, to_read, &got, nullptr) || got == 0) {
                break;
            }
            total += static_cast<size_t>(got);
        }
        out_buf[total] = '\0';

        if (total != expected ||
            !is_valid_utf8(out_buf, total) ||
            aurora_fusion_settings_validate_json(out_buf, total) != AURORA_FUSION_OK) {
            write_fallback(fallback_json, fb_len, out_buf, out_recovered, 1);
        }
        return AURORA_FUSION_OK;
    } catch (...) {
        write_fallback(fallback_json, fb_len, out_buf, out_recovered, 1);
        return AURORA_FUSION_OK;
    }
}

extern "C" int32_t aurora_fusion_settings_save_atomic(const char *app_id,
                                                      const char *json,
                                                      size_t len) {
    const int32_t v = aurora_fusion_settings_validate_json(json, len);
    if (v != AURORA_FUSION_OK) {
        return v;
    }
    if (!is_valid_utf8(json, len)) {
        return AURORA_FUSION_ERR_INVALID_ARG;
    }

    try {
        SettingsPaths paths;
        const int32_t prc = resolve_settings_paths(app_id, paths);
        if (prc != AURORA_FUSION_OK) {
            return prc;
        }

        LocalMem dir_sd;
        LocalMem file_sd;
        if (!build_private_sd(true, dir_sd) || !build_private_sd(false, file_sd)) {
            return AURORA_FUSION_ERR_IO;
        }

        UniqueHandle base_dir_h;
        const DirOpenResult base_rc = open_dir_no_reparse_pinned(paths.base_dir, base_dir_h);
        if (base_rc == DirOpenResult::DeniedReparseOrNotDir) {
            return AURORA_FUSION_ERR_DENIED;
        }
        if (base_rc != DirOpenResult::Ok) {
            return AURORA_FUSION_ERR_IO;
        }

        UniqueHandle aurora_dir_h;
        int32_t rc = ensure_and_pin_dir(paths.aurora_dir, dir_sd.ptr, aurora_dir_h);
        if (rc != AURORA_FUSION_OK) {
            return rc;
        }

        UniqueHandle app_dir_h;
        rc = ensure_and_pin_dir(paths.app_dir, dir_sd.ptr, app_dir_h);
        if (rc != AURORA_FUSION_OK) {
            return rc;
        }

        rc = check_target_not_reparse_or_dir(paths.settings_file);
        if (rc != AURORA_FUSION_OK) {
            return rc;
        }

        SECURITY_ATTRIBUTES file_sa{};
        file_sa.nLength = sizeof(file_sa);
        file_sa.lpSecurityDescriptor = file_sd.ptr;
        file_sa.bInheritHandle = FALSE;

        std::wstring ext_tmp;
        UniqueHandle tmp_h;
        for (int attempt = 0; attempt < kMaxTempAttempts; ++attempt) {
            const std::wstring tmp_norm = make_temp_file_path(paths.app_dir);
            if (tmp_norm.empty()) {
                return AURORA_FUSION_ERR_IO;
            }
            ext_tmp = to_extended_path(tmp_norm);
            HANDLE h = CreateFileW(
                ext_tmp.c_str(),
                GENERIC_WRITE,
                0,
                &file_sa,
                CREATE_NEW,
                FILE_ATTRIBUTE_NORMAL | FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_WRITE_THROUGH,
                nullptr);
            if (h != INVALID_HANDLE_VALUE) {
                tmp_h.reset(h);
                break;
            }
            if (GetLastError() != ERROR_FILE_EXISTS) {
                return AURORA_FUSION_ERR_IO;
            }
        }
        if (!tmp_h.valid()) {
            return AURORA_FUSION_ERR_IO;
        }

        TempFileGuard tmp_cleanup(ext_tmp);

        if (!write_all(tmp_h.value, json, len) || !FlushFileBuffers(tmp_h.value)) {
            tmp_h.reset();
            return AURORA_FUSION_ERR_IO;
        }
        const HANDLE raw_to_close = tmp_h.release();
        if (!CloseHandle(raw_to_close)) {
            return AURORA_FUSION_ERR_IO;
        }

        rc = check_target_not_reparse_or_dir(paths.settings_file);
        if (rc != AURORA_FUSION_OK) {
            return rc;
        }

        const std::wstring ext_final = to_extended_path(paths.settings_file);
        if (!MoveFileExW(ext_tmp.c_str(), ext_final.c_str(),
                         MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
            return AURORA_FUSION_ERR_IO;
        }
        tmp_cleanup.disarm();
        return AURORA_FUSION_OK;
    } catch (...) {
        return AURORA_FUSION_ERR_IO;
    }
}
