#include "aurora_platform.h"

#include <assert.h>
#include <string.h>

int main(void) {
    char buf[256];

    /* Status codes stay aligned with aurora_fusion.h. */
    assert(AURORA_PLATFORM_OK == 0);
    assert(AURORA_PLATFORM_ERR_INVALID_ARG == -3001);
    assert(AURORA_PLATFORM_ERR_UNSUPPORTED == -3004);

    /* Invalid arguments are rejected, not dereferenced. */
    assert(aurora_platform_check_target(NULL) == AURORA_PLATFORM_ERR_INVALID_ARG);
    assert(aurora_platform_check_target("") == AURORA_PLATFORM_ERR_INVALID_ARG);
    assert(aurora_platform_diagnostic(NULL, buf, sizeof buf) == AURORA_PLATFORM_ERR_INVALID_ARG);
    assert(aurora_platform_diagnostic("x86_64-unknown-linux-gnu", NULL, 0) == AURORA_PLATFORM_ERR_INVALID_ARG);
    assert(aurora_platform_diagnostic("x86_64-unknown-linux-gnu", buf, 0) == AURORA_PLATFORM_ERR_INVALID_ARG);

    /* Windows and macOS are explicitly unsupported, never silently accepted. */
    assert(aurora_platform_check_target("x86_64-pc-windows-msvc") == AURORA_PLATFORM_ERR_UNSUPPORTED);
    assert(aurora_platform_check_target("aarch64-apple-darwin") == AURORA_PLATFORM_ERR_UNSUPPORTED);
    assert(aurora_platform_check_target("x86_64-apple-darwin") == AURORA_PLATFORM_ERR_UNSUPPORTED);

    /* No prefix or substring matching: near-miss triples are rejected. */
    assert(aurora_platform_check_target("x86_64-unknown-linux-gnu-evil") == AURORA_PLATFORM_ERR_UNSUPPORTED);
    assert(aurora_platform_check_target("x86_64-unknown-linux") == AURORA_PLATFORM_ERR_UNSUPPORTED);

#if defined(__linux__) && defined(__x86_64__)
    /* On this host the Linux triple is the only accepted desktop target. */
    assert(strcmp(aurora_platform_host_adapter(), "webkit2gtk-4.1") == 0);
    assert(aurora_platform_check_target("x86_64-unknown-linux-gnu") == AURORA_PLATFORM_OK);
#else
    assert(strcmp(aurora_platform_host_adapter(), "none") == 0);
    assert(aurora_platform_check_target("x86_64-unknown-linux-gnu") == AURORA_PLATFORM_ERR_UNSUPPORTED);
#endif

    /* Diagnostics name the blocker and are bounded to cap. */
    assert(aurora_platform_diagnostic("x86_64-pc-windows-msvc", buf, sizeof buf) == AURORA_PLATFORM_OK);
    assert(strstr(buf, "WebView2") != NULL);
    assert(strstr(buf, "CROSS_PLATFORM.md") != NULL);

    assert(aurora_platform_diagnostic("aarch64-apple-darwin", buf, sizeof buf) == AURORA_PLATFORM_OK);
    assert(strstr(buf, "WKWebView") != NULL);

    assert(aurora_platform_diagnostic("riscv64-unknown-linux-gnu", buf, sizeof buf) == AURORA_PLATFORM_OK);
    assert(strstr(buf, "Unknown target triple") != NULL);

    char tiny[8];
    assert(aurora_platform_diagnostic("x86_64-pc-windows-msvc", tiny, sizeof tiny) == AURORA_PLATFORM_OK);
    assert(strlen(tiny) < sizeof tiny);
    assert(tiny[sizeof tiny - 1] == '\0');

    return 0;
}
