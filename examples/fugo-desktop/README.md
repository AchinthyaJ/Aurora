# Aurora Fusion — Fugo Desktop Showcase

A native Linux desktop application built with **Artha** (`arthac 0.2.0`), **Aurora Fusion** (`webkit2gtk-4.1` + `gtk+-3.0`, desktop launcher only), **Aurora Contracts**, **Aurora AOT**, and **Aurora Shield**.

Architecture (ADR-017): the web backend (`build/*/fugo-desktop`) is Artha code with no GTK or WebKit linkage. It serves `public/` on 127.0.0.1. The desktop launcher (`build/*/fugo-desktop-desktop`) opens the window, restricted to that loopback origin, and takes the title, size and capabilities from `[fusion]` in `aurora.toml`.

- **Zero Electron, zero Node.js, zero React, zero Tailwind.**
- **Loopback-only serving:** The page is served from `127.0.0.1` on an ephemeral port, and the window accepts only that origin. This replaces the earlier `aurora://app` zero-port design, which the borderless build used. See the status note in `docs/FUSION.md`.
- **Original scenery:** Custom generated warm golden-hour alpine sunset illustration (`public/assets/bg-sunset.jpg`) — zero proprietary game artwork or textures.
- **Strict IPC allowlist:** Only typed window-control, settings, and app-info capabilities are permitted; `shell`, `exec`, `system`, `eval`, `process.*`, and `fs.*` are blocked unconditionally. Capabilities are read from `[fusion]` and refused at build time if unknown.
- **Not carried over in this path:** borderless window, rounded corners, minimum size and fullscreen start from the old in-process design are not applied by the launcher yet. Window decorations are the desktop's own.

## Build & Run

```bash
# Run Contracts check, AOT optimization, and compile native Artha + WebKit2GTK binary
python3 src/cli/aurora.py contracts check examples/fugo-desktop
python3 src/cli/aurora.py aot examples/fugo-desktop --out build/release/aot/fugo-desktop
ARTHAC=/home/achinthyaj/.local/bin/arthac python3 src/cli/aurora.py build-file examples/fugo-desktop/src/main.artha --opt=o3 --verify-ir -o build/release/fugo-desktop-core.o
# (Or run the full reproducible build command recorded in the final report.)

# Launch
AURORA_FUSION_ASSETS_DIR="$PWD/examples/fugo-desktop/public" build/release/fugo-desktop
```

## Startup Performance Telemetry

Set `AURORA_FUSION_PERF=1` to emit monotonic stage timestamps (`gtk_init_ms`, `webview_init_ms`, `load_started_ms`, `load_committed_ms`, `load_finished_ms`, `app_ready_ms`) as JSON on `stderr`.
