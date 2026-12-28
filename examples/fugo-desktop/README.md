# Aurora Fusion — Fugo Desktop Showcase

A borderless, translucent native Linux desktop application built with **Artha** (`arthac 0.2.0`), **Aurora Fusion** (`webkit2gtk-4.1` + `gtk+-3.0`), **Aurora Contracts**, **Aurora AOT**, and **Aurora Shield**.

- **Zero Electron, zero Node.js, zero React, zero Tailwind.**
- **Zero open TCP ports:** All local HTML, CSS, JS, SVG, and image assets load through a confined `aurora://app` custom URI scheme backed by `openat` + `O_NOFOLLOW` + `fstat` regular-file checks.
- **Original scenery:** Custom generated warm golden-hour alpine sunset illustration (`public/assets/bg-sunset.jpg`) — zero proprietary game artwork or textures.
- **Strict IPC allowlist:** Only typed window-control, settings, and app-info capabilities are permitted; `shell`, `exec`, `system`, `eval`, `process.*`, and `fs.*` are blocked unconditionally.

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
