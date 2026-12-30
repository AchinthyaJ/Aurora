# Aurora Replay Privacy Specification (`PRIVACY.md`)

**Policy ID:** `immutable-strict-v1`  
**Core principle:** Information that is not necessary for debugging the application must never be collected.

This policy is enforced in code ([src/toolchain/privacy_policy.artha](../src/toolchain/privacy_policy.artha), [src/toolchain/envsnap.artha](../src/toolchain/envsnap.artha), [src/toolchain/replay_export.artha](../src/toolchain/replay_export.artha), [native/aurora_fusion.c](../native/aurora_fusion.c), and [native/aurora_replay_ui.c](../native/aurora_replay_ui.c)). It **cannot** be weakened through `aurora.toml`, environment variables, CLI flags, IPC requests, JavaScript telemetry, custom event payloads, imported reports, or debug/release build modes.

## 1. Permitted Diagnostic Fields (Allowlist)

| Category | Permitted Fields |
|---|---|
| **Application identity** | `application.name`, `application.version`, `application.aurora_version`, `application.profile` (`dev` / `release`), `application.build_fingerprint`, `application.display_server` (`wayland` / `x11` / `tty` / `unknown`) |
| **Application dependencies** | `dependencies.binary` (`sha256`, `size_bytes`, optional ELF `build_id`), `dependencies.needed` (SONAME list), `dependencies.libraries[]` (`soname`, `resolved`, `sha256`, `size_bytes` — **no host filesystem paths**) |
| **Process-only resource samples** | `t_ms` (relative monotonic), `cpu_ms`, `user_cpu_ms`, `sys_cpu_ms`, `peak_rss_kib`, `rss_kib`, `vsize_kib`, `threads`, `fds`, `minor_faults`, `major_faults`, `vol_ctx_switches`, `invol_ctx_switches` (scoped exclusively to the application host process via `getrusage(RUSAGE_SELF)` and `/proc/self/status`) |
| **Window & engine metadata** | `framework`, `gtk_version`, `webkit_version`, `display_backend`, `dev_mode`, `duration_s` (relative), `stop_reason`, `window` (`width`, `height`, `scale_factor`, `maximized`, `fullscreen`, `focused`, `borderless`, `decoration_fallback`, `composited`, `resizable`), `startup_ms` (relative), `capabilities_count`, `replay` (`screenshots_disabled`, `note_disabled`, `masked_regions_count`) |
| **Typed events** | `id` (`ev-NNNNNN`), `t_s` (relative monotonic seconds), `kind` (enumerated allowlist: `recording`, `window_state`, `window_resize`, `page_load`, `asset`, `navigation`, `ipc`, `settings`, `screenshot`, `js_error`, `promise_rejection`, `ui_click`, `ui_change`, `application_crash`, `application_shutdown`, `web_process`, `allocation_failure`, `error`, `lifecycle`), `status` (`STARTED`, `COMPLETED`, `FAILED`, `TIMED_OUT`, `INTERRUPTED`, `UNKNOWN`), `detail` (bounded sanitized ASCII, personal paths rejected), `confirmed` |

## 2. Prohibited Information (Never Collected)

The corresponding collectors are removed from Replay rather than collected-and-filtered:

- Exact CPU model and hardware feature flags (`/proc/cpuinfo`)
- CPU temperature, scaling governor, and max frequency (`/sys/devices/system/cpu/...`)
- Kernel version, kernel config, and system uptime (`/proc/sys/kernel/osrelease`, `/proc/uptime`)
- Total system memory, available memory, swap, system loadavg, and memory PSI (`/proc/meminfo`, `/proc/loadavg`, `/proc/pressure/memory`)
- GPU hardware vendor/driver identifiers (`/sys/class/drm/...`)
- Motherboard, BIOS, or firmware identifiers
- Machine IDs, serial numbers, UUIDs, hostnames, usernames, UIDs, GIDs
- IP addresses, MAC addresses, and network configuration
- Unrelated installed software and unrelated processes
- Personal filesystem contents and absolute personal paths (`/home/`, `/root/`, `/Users/`, `/var/home/`, host library `location`)
- Environment variable dumps (`LANG`, `LC_ALL`, `TZ`, `/etc/localtime`, arbitrary vars)
- Authentication credentials, cookies, session tokens, encryption keys, API keys
- Clipboard contents and global keyboard/mouse activity
- DOM element IDs, input values, form contents, HTTP bodies, raw logs, stack memory
- Absolute wall-clock recording start/end timestamps (`started_utc`, `stopped_utc`) and timestamped default filenames

## 3. Configuration & CLI Bypass Refusal

- `aurora replay ...` and all `aurora` commands unconditionally reject policy-weakening flags (`--insecure`, `--no-privacy`, `--disable-privacy`, `--unrestricted`, `--allow-private`, `--override-policy`, `--disable-redaction`, `--raw-logs`, `--capture-env`, `--allow-hardware`, `--include-secrets`, `--bypass-policy`, `--auto-send`, `--auto-upload`) with exit code `2`.
- `aurora.toml` rejects `auto_upload = true`, `auto_send = true`, and prohibited privacy-override keys (`disable_privacy`, `unrestricted`, `raw_logs`, `capture_hardware`, etc.).
- `aurora_replay_send_run()` in `native/aurora_replay_ui.c` unconditionally returns `AURORA_REPLAY_ERR_REFUSED` — automatic report transmission is disabled.

## 4. Screenshots & User-Authored Attachments

- Screenshots are opt-in in the review dialog (unchecked by default) and capture the application window only — never the full desktop or other applications.
- `aurora-replay-capture` **always** re-encodes PNGs through `mask_png()` even when `sensitive_regions` is empty, stripping **all** ancillary PNG metadata chunks (`pHYs`, `gAMA`, `sRGB`, `tRNS`, `bKGD`, etc.) and refusing text/EXIF chunks (`tEXt`, `iTXt`, `zTXt`, `tIME`, `eXIf`).
- Re-decode verification proves every masked pixel is blank before storing; failures refuse the image completely.
- Automated masking **cannot guarantee** the absence of sensitive information outside configured regions; developers must configure `sensitive_regions` for sensitive UI areas, and users review thumbnails before inclusion.
- Optional bug descriptions (`description.txt`) are **user-authored attachments**, clearly labeled separately from automatically collected diagnostics. Arbitrary user-authored free text cannot be proven free of sensitive information.

## 5. Legacy Bundle Compatibility

When opening or planning reproduction from older `.aurbug` or `.aurora` bundles containing previously permitted fields (`hardware`, `kernel`, `cpu.model`, `cpu.features`, `locale`, `timezone`, `git_revision`, `started_utc`, `stopped_utc`, `screen`, `auto_send`, library `location`), `sanitize_legacy_env_json()` and `sanitize_fusion_meta_json()` strip those fields immediately. Prohibited legacy fields are **never** displayed in the Inspector and **never** re-exported in `environment.json`, `dependencies.lock`, or `reconstruction.json`.

## 6. Storage & Deletion Guarantees

- Session directories are created with `mkdtemp()` (`0700`, owner-only) and files with `0600` + `O_NOFOLLOW | O_CLOEXEC`.
- Default save filename is static (`aurora-report.aurbug`) with no wall-clock timestamp.
- Cancelling export in the review dialog immediately deletes the session directory and all temporary recordings/screenshots. Unexported sessions are also deleted when `aurora_fusion_run_recording()` returns.
- Inspector temporary decode directories (`/tmp/aurora-insp-XXXXXX`, `0700`) are deleted on exit and clean `SIGTERM`/`SIGINT` shutdown.
- **Limitation:** Standard `unlink()`/`rmdir()` removes directory entries; physical zeroing of freed blocks on journaling filesystems or SSDs with wear leveling is not guaranteed by the OS.

## 7. Remaining Trust Boundaries & Release Gate

- A compromised application process or malicious native dependency can bypass in-process telemetry safeguards.
- Standalone `aurora-inspector` isolates report decoding in a child process and serves UI assets with strict CSP (`default-src 'none'; ... frame-ancestors 'none'`).
- **Release gate:** Automated tests and sanitizers do not replace an independent human security review. Do **not** claim production-grade security or absolute immunity from vulnerabilities without one.
