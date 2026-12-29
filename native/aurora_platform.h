#ifndef AURORA_PLATFORM_H
#define AURORA_PLATFORM_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Shared status codes for the Aurora Fusion desktop platform layer.
 * OK and ERR_UNSUPPORTED use the same numeric values as aurora_fusion.h so
 * callers can compare results across both headers. */
#define AURORA_PLATFORM_OK               0
#define AURORA_PLATFORM_ERR_INVALID_ARG -3001
#define AURORA_PLATFORM_ERR_UNSUPPORTED -3004

/* Target triple the Aurora build is asked to produce. */
#define AURORA_PLATFORM_TRIPLE_LINUX_X86_64 "x86_64-unknown-linux-gnu"
#define AURORA_PLATFORM_TRIPLE_WINDOWS_X86_64 "x86_64-pc-windows-msvc"
#define AURORA_PLATFORM_TRIPLE_MACOS_ARM64 "aarch64-apple-darwin"
#define AURORA_PLATFORM_TRIPLE_MACOS_X86_64 "x86_64-apple-darwin"

/* Name of the desktop adapter compiled into this native build for the host
 * (for example "webkit2gtk-4.1"), or "none" when no adapter exists for it. */
const char *aurora_platform_host_adapter(void);

/* Returns AURORA_PLATFORM_OK only for a target triple that arthac 0.2.0 can
 * compile AND for which an Aurora desktop adapter exists. Any other triple
 * returns AURORA_PLATFORM_ERR_UNSUPPORTED (Windows/macOS: arthac has no backend,
 * see docs/CROSS_PLATFORM.md section 2.2). NULL or empty triple: ERR_INVALID_ARG. */
int32_t aurora_platform_check_target(const char *triple);

/* Writes a human-readable diagnostic for triple into out (NUL-terminated,
 * truncated to cap). Used by the aurora CLI so unsupported targets fail with
 * an explicit reason instead of a silent fallback. Returns AURORA_PLATFORM_OK
 * on success, ERR_INVALID_ARG on bad arguments. */
int32_t aurora_platform_diagnostic(const char *triple, char *out, size_t cap);

#ifdef __cplusplus
}
#endif

#endif /* AURORA_PLATFORM_H */
