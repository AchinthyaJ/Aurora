# Aurora Fusion — Shared Web & Desktop Architecture (`FUSION.md`)

**Status** `PARTIAL` under ADR-017, ratified on 2026-12-28. Linux launches [aurora_fusion_desktop.c](../native/aurora_fusion_desktop.c) with WebKitGTK and GTK 3. Standalone applications use confined local files and capability-checked IPC. They start no HTTP server. The generated launcher and its package have separate asset directories from web deployments. A Replay-enabled package includes Artha capture and export helpers and saves reviewed reports locally. See [Replay](REPLAY.md).

## 1. Unified Architecture

The [Windows x64 WebView2 target](WINDOWS.md) is `PARTIAL`. It packages local assets and shares the Fusion policy and C ABI. The WebKitGTK details below describe Linux.

A project can build both targets. The desktop launcher displays its packaged files and handles the supported native IPC operations. HTTP routes and database access do not automatically become desktop IPC operations.

```bash
aurora build examples/fugo-desktop --web
aurora build examples/fugo-desktop --desktop
aurora package examples/fugo-desktop --desktop --out fugo-package
```

The build and package commands leave the desktop closed. Running the launcher or using `aurora dev examples/fugo-desktop --desktop` opens a window.

## 2. Desktop dependency boundary

Only the optional Linux desktop target may link GTK and WebKitGTK. Web-only builds have automated linkage checks. ArthaGFX remains outside both targets.

## 3. Desktop Security Model (Zero Unauthenticated Local Ports)

Desktop applications are **not** assumed safe merely because they run locally:

1. **Untrusted WebView content:** Remote navigation is blocked by default; the standalone host accepts only the internal app origin.
2. **Typed capability IPC bridge (no shell execution, no unauthenticated HTTP bridge):**
   - Uses `webkit_user_content_manager_register_script_message_handler("aurora")`.
   - Enforces message byte cap, strict allowlist of registered capability IDs (e.g., `dialog.open`, `dialog.alert`, `clipboard.read`, `clipboard.write`, `notify`), and `[fusion.capabilities]` / `[permissions]` checks from `aurora.toml`.
   - **Never** provides an arbitrary shell/exec capability or `eval` bridge.
3. **Hardened WebKit2GTK settings:**
   - Release builds disable developer tools (`enable-developer-extras = FALSE`).
   - Disable popups/new-window creation by default.
   - Disable JavaScript clipboard access unless explicitly granted in `aurora.toml`.
   - Same-origin / strict CSP enforced identically to web mode.
4. Verify OS confinement separately for the host and its WebView subprocesses.

## 4. Platform Scope

| Platform | Status | Backend |
|---|---|---|
| Linux `x86_64` | `IMPLEMENTED` (`fugo-desktop` showcase compiled with `arthac 0.2.0 --opt=o3 --verify-ir`, verified on both Wayland and X11/XWayland, 100/100 startup/shutdown cycles) | System WebKit2GTK 4.1 (`aurora://app` custom URI scheme, zero open TCP ports, no Electron, no Node.js!) |
| Windows `x86_64` | `PARTIAL` via the separate Windows toolchain | WebView2 |
| macOS `arm64`/`x86_64` | `DEFERRED` (interface designed portably; not advertised/tested) | Future WKWebView |
