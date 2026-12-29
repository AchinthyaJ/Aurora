# Aurora Fusion — Fugo Desktop Showcase

A native Linux desktop application built with **Artha** (`arthac 0.2.0`), **Aurora Fusion** (`webkit2gtk-4.1` + `gtk+-3.0`, desktop launcher only), **Aurora Contracts**, **Aurora AOT**, and **Aurora Shield**.

Architecture (ADR-017, zero-port): the web target (`build/*/fugo-desktop`) is Artha code with no GTK or WebKit linkage, and serves `public/` over HTTP. The desktop target (`build/*/fugo-desktop-desktop`) runs the same AOT-built `public/` assets in-process through the confined `aurora://app` scheme, with no TCP listener. The desktop target reads its window settings from `[fusion]` in `aurora.toml`.

- **Zero Electron, zero Node.js, zero React, zero Tailwind.**
- **Zero open TCP ports:** All local HTML, CSS, JS, SVG, and image assets load through a confined `aurora://app` custom URI scheme backed by `openat` + `O_NOFOLLOW` + `fstat` regular-file checks. The desktop build has no TCP listener (checked by `tests/unit/test_zero_port.py`).
- **Original scenery:** Custom generated warm golden-hour alpine sunset illustration (`public/assets/bg-sunset.jpg`) — zero proprietary game artwork or textures.
- **Strict IPC allowlist:** Only typed window-control, settings, and app-info capabilities are permitted; `shell`, `exec`, `system`, `eval`, `process.*`, and `fs.*` are blocked unconditionally. Capabilities are read from `[fusion]` and refused at build time if unknown.
- **Window:** borderless, rounded corners, minimum size and fullscreen start come from `[fusion]`.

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
