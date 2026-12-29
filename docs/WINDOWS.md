# Aurora Fusion on Windows x64

**Status** `PARTIAL` for [issue 1](https://github.com/AchinthyaJ/Aurora/issues/1). The Windows desktop build runs bundled HTML, JavaScript and CSS in Microsoft Edge WebView2. The Linux HTTP server, Artha entry point, AOT pipeline and Linux sandbox are outside this build. Projects that need server routes must supply a compatible Windows backend separately.

## Run Fugo

Install Python 3.11 or newer, Visual Studio 2022 Build Tools with Desktop development with C++ and a Windows SDK, and the [Evergreen WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/). From the repository root in PowerShell, run

```powershell
python src/cli/aurora.py dev examples/fugo-desktop --desktop
```

This builds and opens one window. Rerun after editing files. For a distributable build, run

```powershell
python src/cli/aurora.py build examples/fugo-desktop --desktop --profile release
.\build\release\windows\fugo-desktop\fugo-desktop-desktop.exe
```

Copy the entire output directory, including the sibling assets folder and WebView2 license. The first build downloads a checksum-pinned SDK package from NuGet. Offline builds can prepopulate `build/webview2/1.0.4443.33.nupkg` with the same package. See [dependency notes](../DEPS.md).

## Project contract

The optional `[fusion.windows]` table accepts boolean `borderless` and `rounded_corners` flags and paired integer `min_width` and `min_height` values. Fugo uses its own title bar and a 960 by 580 minimum. Other projects retain native window decorations by default.

When you specify `fusion.allowed_origins`, each mode requires its own entry. Use `http://127.0.0.1` to enable the optional backend mode. The running host restricts navigation to the actual port reported by the child. Local mode requires one of the two local origins below.

- Provide an `index.html` in `server.public_dir` (default `public`). Use relative asset URLs so Linux and Windows can load the same files. Packaging rejects linked files and directories, parent traversal and files larger than 16 MiB. Treat the installed asset directory as trusted application code.
- The launcher reads build-time values for the Fusion title, dimensions, resizability, desktop ID and capabilities. Names and IDs accept 1–48 ASCII letters, digits, underscores or hyphens, excluding reserved Windows device names. Give each application a distinct ID.
- WebView2 maps the packaged directory to `https://app.aurora.invalid/index.html` without opening a TCP port. An explicit `fusion.allowed_origins` must include `aurora://app` or `https://app.aurora.invalid`. The launcher allows only the mapped origin in local mode. Supply a Content Security Policy in HTML as Fugo does. The Linux response-header override and SVG window icon are unavailable on Windows.
- Send objects through `window.chrome.webview.postMessage({capability: "settings.load"})`. Fugo demonstrates the shared event names, window controls, app readiness and settings. The host checks message source, the 64 KiB limit and the capability allowlist. Settings objects are limited to 8 KiB and stored under `%LOCALAPPDATA%\aurora\<desktop_id>\settings.json`.
- Optional `--backend` at launch starts a trusted sibling `<name>.exe` with `AURORA_HOST=127.0.0.1` and `AURORA_PORT=0`. It must report its loopback URL on stderr within 15 seconds. The launcher permits that origin and owns the child through a Windows Job Object. The CLI does not generate that executable.

## Verification

```powershell
python tests/test_windows_fusion.py
python tests/test_windows_fusion.py --smoke
```

The first command builds the launcher and runs packaging, policy, settings and invalid-argument tests. The second opens short-lived windows on an interactive desktop and checks Fugo readiness, denied IPC and a settings round trip. The symlink case can skip without Developer Mode or the appropriate privilege. Windows CI runs the first command.

The platform-specific sources implement the existing Fusion C ABI. Linux keeps WebKitGTK and POSIX storage. Windows compiles the same portable policy functions, with separate Win32 launcher, storage and WebView2 host sources. No Windows desktop dependency is linked into Aurora Web.
