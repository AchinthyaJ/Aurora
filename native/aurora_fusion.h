#ifndef AURORA_FUSION_H
#define AURORA_FUSION_H

#include <stddef.h>
#include <stdint.h>

#include "aurora_replay_ui.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Status codes for Aurora Fusion desktop policy & WebView bridge. */
#define AURORA_FUSION_OK               0
#define AURORA_FUSION_ERR_INVALID_ARG -3001
#define AURORA_FUSION_ERR_DENIED      -3002
#define AURORA_FUSION_ERR_TOO_LARGE   -3003
#define AURORA_FUSION_ERR_UNSUPPORTED -3004
#define AURORA_FUSION_ERR_IO          -3005

#define AURORA_FUSION_MAX_IPC_BYTES      65536u
#define AURORA_FUSION_MAX_SETTINGS_BYTES 8192u
#define AURORA_FUSION_MAX_ORIGINS        32u
#define AURORA_FUSION_MAX_CAPS           64u
#define AURORA_FUSION_MAX_ASSET_BYTES    (16u * 1024u * 1024u)

typedef struct {
    const char *title;
    const char *start_url;
    int32_t width;
    int32_t height;
    uint8_t resizable;
    uint8_t dev_mode;
    uint8_t allow_clipboard;
    uint8_t allow_notifications;
    const char *const *allowed_origins;
    size_t allowed_origin_count;
    const char *const *allowed_capabilities;
    size_t allowed_capability_count;
} AuroraFusionConfig;

typedef struct {
    int32_t min_width;
    int32_t min_height;
    uint8_t borderless;         /* 1 = request undecorated window; falls back cleanly if unsupported */
    uint8_t rounded_corners;    /* 1 = enable RGBA visual when compositor supports alpha */
    uint8_t start_fullscreen;   /* 1 = start fullscreen */
    uint8_t perf_log;           /* 1 = emit JSON startup-stage timestamps to stderr */
    const char *assets_dir;     /* confined root dir served via aurora://app/ (zero open TCP port) */
    const char *icon_path;      /* optional path to native window icon */
    const char *app_id;         /* strict [a-zA-Z0-9_-]{1,48} for isolated settings storage */
    const char *csp_header;     /* optional CSP override for aurora:// HTML responses */
    uint32_t auto_close_ms;     /* 0 = normal lifetime; >0 = close cleanly after N ms (automated tests) */
    uint32_t _pad;
} AuroraFusionDesktopOpts;

/* Pure policy & settings checks (compiled & ASan/UBSan tested independently of GTK/WebKit). */
int32_t aurora_fusion_validate_config(const AuroraFusionConfig *cfg);
int32_t aurora_fusion_validate_app_id(const char *app_id);

/* Returns AURORA_FUSION_OK only if target_url matches an explicitly allowlisted
 * origin (http://, https://, or aurora://app exact origin match) and rejects
 * userinfo@, mismatched ports, javascript:/data:/vbscript:/file: bypasses. */
int32_t aurora_fusion_check_navigation(const AuroraFusionConfig *cfg, const char *target_url);

/* Enforces strict capability allowlist and byte size cap for WebView IPC messages.
 * Explicitly blocks shell/exec/system/eval/process.* capability names regardless of config. */
int32_t aurora_fusion_check_capability(const AuroraFusionConfig *cfg,
                                       const char *capability_id,
                                       size_t payload_len);

/* Strict MIME resolver for local custom-URI assets. */
const char *aurora_fusion_mime_for_path(const char *rel_path);

/* Validates bounded UTF-8 JSON object settings payload (rejects control chars,
 * non-objects, unbalanced braces/strings, and payloads > AURORA_FUSION_MAX_SETTINGS_BYTES). */
int32_t aurora_fusion_settings_validate_json(const char *json, size_t len);

/* Resolves isolated settings path ($XDG_CONFIG_HOME/aurora/<app_id>/settings.json). */
int32_t aurora_fusion_settings_path(const char *app_id, char *out_path, size_t cap);

/* Safely loads persisted settings (O_NOFOLLOW, regular-file check, size cap).
 * If missing or corrupted, copies fallback_json into out_buf and returns AURORA_FUSION_OK
 * (sets *out_recovered = 1 when recovery occurred). */
int32_t aurora_fusion_settings_load_safe(const char *app_id,
                                         const char *fallback_json,
                                         char *out_buf,
                                         size_t out_cap,
                                         int32_t *out_recovered);

/* Atomically writes validated settings JSON (0600 temp file + fsync + rename). */
int32_t aurora_fusion_settings_save_atomic(const char *app_id, const char *json, size_t len);

/* Monotonic timestamp helper (milliseconds) for startup-stage instrumentation. */
double aurora_fusion_monotonic_ms(void);

/* Launches a hardened Linux WebKit2GTK 4.1 desktop window when built with
 * -DAURORA_FUSION_ENABLE_WEBKIT. Returns AURORA_FUSION_ERR_UNSUPPORTED otherwise. */
int32_t aurora_fusion_run(const AuroraFusionConfig *cfg);
int32_t aurora_fusion_run_v2(const AuroraFusionConfig *cfg, const AuroraFusionDesktopOpts *opts);

/* Same window as run_v2, with Aurora Replay (ADR-020) enabled when replay != NULL and replay->enabled.
 * Shortcuts only work while this window has focus. Compiled out when AURORA_FUSION_ENABLE_WEBKIT is off. */
int32_t aurora_fusion_run_recording(const AuroraFusionConfig *cfg, const AuroraFusionDesktopOpts *opts,
                                    const AuroraReplayConfig *replay);

#ifdef __cplusplus
}
#endif

#endif /* AURORA_FUSION_H */
