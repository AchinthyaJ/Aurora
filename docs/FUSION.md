# Aurora Fusion — Shared Web & Desktop Architecture (`FUSION.md`)

**Status:** `PARTIAL` (**`ADR-017` ratified 2026-12-28** — GTK/WebKitGTK permitted exclusively for `--desktop`; Aurora Web verified zero GTK/WebKit/ArthaGFX linkage via `ldd`). Linux `webkit2gtk-4.1` shell (`native/aurora_fusion.{h,c}`, `native/aurora_fusion_launcher.c`) compiles `-Wall -Wextra -Werror`, passes ASan/UBSan policy tests, and was executed and visually inspected on Wayland (`29,400 B` launcher + `311,688 B` paired backend).
**ADR:** `ADR-017` (`RATIFIED`, see [DECISIONS.md](DECISIONS.md)).

> **Status note (2026-12-29, option A):** the desktop path is now a launcher over a loopback backend, not the in-process `aurora://` window. `examples/fugo-desktop` was changed accordingly: its `main` serves `public/` and calls no Fusion code, so the web binary links without WebKit. The page's asset URLs are now relative paths. Borderless and rounded-corner window options, and the minimum-size and fullscreen options, are not applied by the launcher. The conflict with ADR-017's "no unauthenticated local HTTP port" sentence is recorded in [DECISIONS.md](DECISIONS.md) and needs an owner decision. The zero-port `aurora://` code path still exists in `aurora_fusion.c` and is still covered by `make test-native`.

## 1. Unified Architecture

One shared project produces both targets without rewriting UI or business logic:

```bash
aurora build <project> --web      # Default: native HTTP server + standard browser
aurora build <project> --desktop  # Linux x86-64: system WebKit2GTK 4.1 shell (opt-in)
aurora dev <project> --web
aurora dev <project> --desktop
```

### Shared vs Platform-Specific

| Shared Across Web & Desktop | Platform-Specific (Explicit APIs) |
|---|---|
| Artha application logic & routing | Native window lifecycle, title, size, maximize/close |
| HTML, CSS, minimal Aurora Live JS | Native file open/save dialogs & message dialogs |
| Data contracts & validators ([CONTRACTS.md](CONTRACTS.md)) | Application menu bar & tray/icon |
| AOT templates & static assets ([AOT.md](AOT.md)) | Permission-gated clipboard & optional notifications |
| Security manifest & Shield limits ([SHIELD.md](SHIELD.md)) | Packaging (`.desktop` entry / app bundle metadata) |

Incompatible platform capabilities produce explicit build-time/audit diagnostics rather than silently degrading.

## 2. Explicit Governance Note (`AGENTS.md` §1 Conflict)

`AGENTS.md` §1 states:

> *"Keep Aurora strictly independent of ArthaGFX. Browsers render web UI; Aurora must not import, wrap, or depend on graphics libraries."*

A system WebView (`webkit2gtk-4.1` / `gtk+-3.0`) is **not** ArthaGFX and still renders UI using a standard web browser engine — **but** it is Aurora's first native windowing/GUI library dependency. Therefore:

- `webkit2gtk-4.1` and `gtk+-3.0` are **never** linked into `--web` builds.
- `ADR-017` remains **`PROPOSED / UNRESOLVED`** until the project owner explicitly ratifies whether an opt-in system WebView dependency for `--desktop` is permitted under `AGENTS.md` §1.
- Until ratified, Fusion is kept isolated in `native/aurora_fusion.{h,c}` and opt-in `--desktop` mode only.

## 3. Desktop Security Model (Zero Unauthenticated Local Ports)

Desktop applications are **not** assumed safe merely because they run locally:

1. **Untrusted WebView content:** Remote navigation is blocked by default; only explicitly allowlisted origins/schemes (`aurora://` / `http://127.0.0.1` loopback or configured `allowed_origins`) are permitted.
2. **Typed capability IPC bridge (no shell execution, no unauthenticated HTTP bridge):**
   - Uses `webkit_user_content_manager_register_script_message_handler("aurora")`.
   - Enforces message byte cap, strict allowlist of registered capability IDs (e.g., `dialog.open`, `dialog.alert`, `clipboard.read`, `clipboard.write`, `notify`), and `[fusion.capabilities]` / `[permissions]` checks from `aurora.toml`.
   - **Never** provides an arbitrary shell/exec capability or `eval` bridge.
3. **Hardened WebKit2GTK settings:**
   - Release builds disable developer tools (`enable-developer-extras = FALSE`).
   - Disable popups/new-window creation by default.
   - Disable JavaScript clipboard access unless explicitly granted in `aurora.toml`.
   - Same-origin / strict CSP enforced identically to web mode.
4. **Aurora Shield applies in desktop mode:** Filesystem/env/process restrictions apply equally to desktop binaries.

## 4. Platform Scope

| Platform | Status | Backend |
|---|---|---|
| Linux `x86_64` | `IMPLEMENTED` (`fugo-desktop` showcase compiled with `arthac 0.2.0 --opt=o3 --verify-ir`, verified on both Wayland and X11/XWayland, 100/100 startup/shutdown cycles) | System WebKit2GTK 4.1 (`aurora://app` custom URI scheme, zero open TCP ports, no Electron, no Node.js!) |
| Windows `x86_64` | `DEFERRED` (interface designed portably; not advertised/tested) | Future WebView2 |
| macOS `arm64`/`x86_64` | `DEFERRED` (interface designed portably; not advertised/tested) | Future WKWebView |
