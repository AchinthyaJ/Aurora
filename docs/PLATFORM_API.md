# Aurora Fusion — Common Platform Interface (`PLATFORM_API.md`)

**Status:** `PROPOSED` (Phase 1 interface design). Linux adapter conformance: `IMPLEMENTED` (existing code, re-described; no behavior change). Windows/macOS/Android/iOS adapters: `MISSING`, blocked per [CROSS_PLATFORM.md](CROSS_PLATFORM.md) §2.2.
**Why C-ABI structs, not an `interface`:** `arthac 0.2.0` has no `interface` construct (`AGENTS.md` §2 lists it among missing features). The interface therefore lives at the native-shim boundary, as plain C structs and function-pointer tables, in the same style as the existing `native/aurora_fusion.h`. Artha application code calls into exactly one adapter — selected at build time by the `aurora` CLI's target — through the existing `unsafe:`-wrapped FFI pattern used for `native/aurora_http.h` and `native/aurora_shield.h`. There is no runtime adapter-switching inside one binary.

## 0. Implemented so far

- `native/aurora_platform.{h,c}`: `IMPLEMENTED` shared status codes, host adapter name (`webkit2gtk-4.1` on x86-64 Linux, otherwise `none`), exact-match target check (`aurora_platform_check_target`), and explicit diagnostics for Windows/macOS/unknown triples (`aurora_platform_diagnostic`) that name the `arthac` blocker.
- Test: `tests/native/test_platform.c`, run by `make test-native` under ASan/UBSan.
- This is a target-selection and diagnostics layer only. It does not implement window, WebView, or IPC vtables, and it does not add Windows or macOS adapters.

## 1. Design rules

1. One header per interface area, each prefixed `aurora_platform_*`, mirroring `aurora_fusion_*` naming already in use.
2. Every function returns an `int32_t` status code from a shared `AURORA_PLATFORM_*` enum (`OK`, `ERR_INVALID_ARG`, `ERR_DENIED`, `ERR_UNSUPPORTED`, `ERR_IO`, `ERR_TOO_LARGE`) — `ERR_UNSUPPORTED` lets an adapter honestly decline a capability its OS/compositor does not offer, instead of silently no-op'ing (per the brief's "Incompatible platform capabilities produce explicit build-time/audit diagnostics rather than silently degrading," already a `FUSION.md` §1 rule, generalized here).
3. Ownership/lifetime: all `const char *` are borrowed, caller-owned, UTF-8, NUL-terminated, and bounds-checked by the adapter before use — never trust WebView/IPC-sourced strings (`AGENTS.md` §4, Phase 4 "treat WebView content and IPC requests as untrusted").
4. Every capability-reachable-from-the-frontend function also takes the existing `AuroraFusionConfig *cfg` (or a successor struct) so the allowlist/deny-by-default check happens in one place, not per adapter.
5. An adapter is compiled only when its target is selected; unused interface areas are not linked in (brief: "Keep optional functionality out of application builds that do not use it").

## 2. The ten interface areas

### 2.1 Window lifecycle
```c
typedef struct {
    int32_t (*create)(const AuroraWindowOpts *opts, AuroraWindowHandle *out);
    int32_t (*close)(AuroraWindowHandle);
    int32_t (*set_size)(AuroraWindowHandle, int32_t w, int32_t h);
    int32_t (*set_position)(AuroraWindowHandle, int32_t x, int32_t y);
    int32_t (*set_fullscreen)(AuroraWindowHandle, uint8_t on);
    int32_t (*set_decorations)(AuroraWindowHandle, uint8_t decorated);
} AuroraWindowVTable;
```
Linux: `IMPLEMENTED` for `create`/`close`/initial size/fullscreen/decoration-at-launch (`AuroraFusionDesktopOpts`). Runtime resize/move/decoration-toggle after creation: `MISSING` — not present in current `native/aurora_fusion.c`.

### 2.2 WebView lifecycle
```c
typedef struct {
    int32_t (*attach)(AuroraWindowHandle, const AuroraFusionConfig *cfg, AuroraWebViewHandle *out);
    int32_t (*navigate)(AuroraWebViewHandle, const char *url);   /* must call aurora_fusion_check_navigation first */
    int32_t (*reload)(AuroraWebViewHandle);
    int32_t (*destroy)(AuroraWebViewHandle);
} AuroraWebViewVTable;
```
Linux: `IMPLEMENTED` (WebKitGTK). Windows (WebView2, COM-based), macOS/iOS (WKWebView, Objective-C), Android (System WebView, JNI): `MISSING` — needs the native interop layers `AGENTS.md`/the brief call for, and needs `arthac` to produce an object file for that target first.

### 2.3 Custom asset protocol
```c
typedef struct {
    int32_t (*register_scheme)(AuroraWebViewHandle, const char *scheme, const char *assets_root);
    const char *(*mime_for_path)(const char *rel_path);
} AuroraAssetProtocolVTable;
```
Linux: `IMPLEMENTED` (`aurora://app`, `aurora_fusion_mime_for_path`). Confinement to `assets_root` with `O_NOFOLLOW` must be preserved in every future adapter — this is a security invariant, not a convenience.

### 2.4 Typed IPC
```c
typedef struct {
    int32_t (*register_handler)(AuroraWebViewHandle, const char *channel_name);
    int32_t (*dispatch)(const AuroraFusionConfig *cfg, const char *capability_id,
                         const uint8_t *payload, size_t payload_len);
    int32_t (*post_to_frontend)(AuroraWebViewHandle, const char *event_name,
                                 const uint8_t *payload, size_t payload_len);
} AuroraIpcVTable;
```
Linux: `IMPLEMENTED` for the native→check and dispatch-time allowlist/size-cap enforcement (`aurora_fusion_check_capability`). `post_to_frontend` (native→frontend events, Tauri's `emit`): `MISSING` — see §1's "Events" gap in `FEATURE_PARITY.md`.

### 2.5 Application lifecycle
```c
typedef struct {
    int32_t (*on_ready)(void (*cb)(void));
    int32_t (*on_exit_requested)(uint8_t (*cb)(void));  /* return 0 to veto */
    int32_t (*run)(void);   /* blocks on the native event loop */
} AuroraAppLifecycleVTable;
```
Linux: `IMPLEMENTED` implicitly inside `aurora_fusion_launcher.c`'s GTK main loop, including `auto_close_ms` for automated test teardown. Explicit `on_ready`/`on_exit_requested` hooks exposed to Artha app code: `MISSING`.

### 2.6 Filesystem access
Deliberately **not** a direct POSIX-style open/read/write surface reachable from the frontend. Routed instead through Aurora Shield (`ADR-015`): `aurora_shield_check_path(const char *path, AuroraAccessMode mode)` gates every access, fails closed, and is already native (`native/aurora_shield.c`). Phase 3's "scoped filesystem operations" item is `DEFERRED` until a typed IPC surface (§2.4) calls into Shield's existing check rather than duplicating it.

### 2.7 Native dialogs
```c
typedef struct {
    int32_t (*open_file)(AuroraWindowHandle, const AuroraDialogFilter *filters, size_t n, char *out_path, size_t cap);
    int32_t (*save_file)(AuroraWindowHandle, const AuroraDialogFilter *filters, size_t n, char *out_path, size_t cap);
    int32_t (*message)(AuroraWindowHandle, const char *title, const char *body, AuroraDialogKind kind);
} AuroraDialogVTable;
```
Linux: `PARTIAL` — `dialog.open`/`dialog.alert` capability IDs are already reserved/checked by `aurora_fusion_check_capability`; the GTK dialog widget calls themselves are not present in the code read during this audit and need verification before being marked `IMPLEMENTED`.

### 2.8 Event handling
Covered by §2.4's `post_to_frontend` plus a native-side listener table; currently `MISSING` end-to-end.

### 2.9 Platform capabilities (feature-detection)
```c
int32_t aurora_platform_supports(AuroraCapabilityId cap);  /* returns 1/0, never guesses */
```
New in this design. Required so a `--desktop` app can ask "does this OS/compositor support transparency / tray / global shortcuts" and degrade **explicitly** (per the brief) instead of assuming parity across Linux/Windows/macOS.

### 2.10 Packaging
Out of native-interface scope; tracked as build-tool work in [CROSS_PLATFORM.md](CROSS_PLATFORM.md) Phase 5 (`MISSING` for every format except the existing Linux binary output).

## 3. Adapter conformance table

| Area | Linux (`webkit2gtk-4.1`) | Windows (WebView2) | macOS (WKWebView) | Android (System WebView) | iOS (WKWebView) |
|---|---|---|---|---|---|
| Window lifecycle | `PARTIAL` | `MISSING` | `MISSING` | `MISSING` | `MISSING` |
| WebView lifecycle | `IMPLEMENTED` | `MISSING` | `MISSING` | `MISSING` | `MISSING` |
| Asset protocol | `IMPLEMENTED` | `MISSING` | `MISSING` | `MISSING` | `MISSING` |
| Typed IPC | `PARTIAL` | `MISSING` | `MISSING` | `MISSING` | `MISSING` |
| App lifecycle | `PARTIAL` | `MISSING` | `MISSING` | `MISSING` | `MISSING` |
| Filesystem (via Shield) | `PARTIAL` | `MISSING` | `MISSING` | `MISSING` | `MISSING` |
| Native dialogs | `PARTIAL` (capability check only) | `MISSING` | `MISSING` | `MISSING` | `MISSING` |
| Event handling | `MISSING` | `MISSING` | `MISSING` | `MISSING` | `MISSING` |
| Capability query | `MISSING` (new) | `MISSING` | `MISSING` | `MISSING` | `MISSING` |
| Packaging | `PARTIAL` (plain ELF binary) | `MISSING` | `MISSING` | `MISSING` | `MISSING` |

No row for Windows/macOS/Android/iOS is marked above `MISSING`: this is a direct consequence of [CROSS_PLATFORM.md](CROSS_PLATFORM.md) §2.2 (arthac compiles only `x86_64-unknown-linux-gnu`), not an assessment of design difficulty. Marking any of these `PARTIAL`/`PROPOSED-implemented` without a compiled, executed artifact would violate `AGENTS.md` §6.

## 4. Narrow native interop layers (brief requirement)

Each future adapter's native shim is scoped exactly as narrow as the platform API it backs, matching `AGENTS.md` §4 ("wrap all `extern \"C\"` handles and raw pointers in minimal, audited `unsafe:` boundaries with deterministic `Drop`"):

- **Windows:** a thin C++/COM shim around `ICoreWebView2*`, exposing only the C ABI above; no COM object reference held longer than its `Drop` scope.
- **macOS/iOS:** a thin Objective-C (or Swift-with-`@objc` bridging) shim around `WKWebView`, same C-ABI boundary.
- **Android:** a JNI shim around `android.webkit.WebView`, same C-ABI boundary, with the JVM reference lifetime made explicit (no leaked global refs).

None of these are written in this pass (§2.2 blocker; no SDKs in this sandbox). This section records the intended shape so the first real implementation has a target to conform to.
