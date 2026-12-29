#include "aurora_platform.h"

#include <string.h>

/* Adapter is selected by the host the native objects are compiled for. The
 * Linux adapter exists only for x86-64 Linux (ADR-017). Windows and macOS have
 * no adapter yet: they are DEFERRED until arthac gains their targets. */
#if defined(__linux__) && defined(__x86_64__)
#define AURORA_PLATFORM_HOST_ADAPTER "webkit2gtk-4.1"
#else
#define AURORA_PLATFORM_HOST_ADAPTER "none"
#endif

const char *aurora_platform_host_adapter(void) {
    return AURORA_PLATFORM_HOST_ADAPTER;
}

static int triple_is(const char *triple, const char *expected) {
    return strcmp(triple, expected) == 0;
}

int32_t aurora_platform_check_target(const char *triple) {
    if (triple == NULL || triple[0] == '\0') {
        return AURORA_PLATFORM_ERR_INVALID_ARG;
    }
    /* Only the Linux x86-64 target is compilable by arthac 0.2.0 today, and only
     * it has an adapter. Match exactly; no prefix or substring matching. */
    if (triple_is(triple, AURORA_PLATFORM_TRIPLE_LINUX_X86_64)
        && strcmp(AURORA_PLATFORM_HOST_ADAPTER, "none") != 0) {
        return AURORA_PLATFORM_OK;
    }
    return AURORA_PLATFORM_ERR_UNSUPPORTED;
}

static const char *reason_for(const char *triple) {
    if (triple_is(triple, AURORA_PLATFORM_TRIPLE_WINDOWS_X86_64)) {
        return "Windows x86-64 (WebView2): arthac can emit COFF objects with --target, but no "
               "Win32 link step or WebView2 adapter exists yet; adapter DEFERRED (docs/CROSS_PLATFORM.md).";
    }
    if (triple_is(triple, AURORA_PLATFORM_TRIPLE_MACOS_ARM64)
        || triple_is(triple, AURORA_PLATFORM_TRIPLE_MACOS_X86_64)) {
        return "macOS (WKWebView): arthac can emit Mach-O objects with --target, but no "
               "Apple link step or WKWebView adapter exists yet; adapter DEFERRED (docs/CROSS_PLATFORM.md).";
    }
    if (triple_is(triple, AURORA_PLATFORM_TRIPLE_LINUX_X86_64)) {
        return "Linux x86-64 target has no desktop adapter on this host "
               "(aurora_platform_host_adapter() == \"none\").";
    }
    return "Unknown target triple: not a supported Aurora desktop target.";
}

int32_t aurora_platform_diagnostic(const char *triple, char *out, size_t cap) {
    if (triple == NULL || triple[0] == '\0' || out == NULL || cap == 0) {
        return AURORA_PLATFORM_ERR_INVALID_ARG;
    }
    const char *msg = reason_for(triple);
    size_t n = strlen(msg);
    if (n >= cap) {
        n = cap - 1u;
    }
    memcpy(out, msg, n);
    out[n] = '\0';
    return AURORA_PLATFORM_OK;
}
