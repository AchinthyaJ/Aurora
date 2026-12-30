# Aurora Replay — Record, Ship and Reproduce Bugs (`REPLAY.md`)

> **Mandatory Privacy Policy (`immutable-strict-v1`):** See [PRIVACY.md](PRIVACY.md) and [src/toolchain/privacy_policy.artha](../src/toolchain/privacy_policy.artha). Replay removes collectors for CPU model/features, kernel version, total RAM/swap, GPU IDs, uptime, loadavg, locale, timezone, host filesystem paths, DOM IDs, and absolute wall-clock timestamps. Automatic report transmission (`auto_send` / `auto_upload`) and privacy-bypass flags/config keys are unconditionally refused. Legacy bundles containing prohibited fields are stripped on open and never re-exported.

## Current Linux workflow

HTTP sessions and desktop reports have different purposes. An `.aurora` file contains structured HTTP exchanges. A `.aurbug` file contains Fusion diagnostics and optional images. Screenshots and IPC events cannot recover the HTTP traffic needed for automatic reproduction.

### HTTP failure reproduction

Start a trusted local application with `aurora run my-app --port=8080`. In a second terminal, start recording and exercise the failing route through port 9090. Stop the recorder with Ctrl+C before preparing the case.

```bash
aurora replay record --project my-app --app build/dev/my-app \
  --listen 127.0.0.1:9090 --upstream 127.0.0.1:8080 --out incident.aurora
aurora replay inspect incident.aurora
aurora replay prepare incident.aurora --project my-app --out local-case
aurora replay verify local-case
arthac local-case/reproduce.artha --verify-ir -o local-reproduction
./local-reproduction "$PWD/build/aurora" my-app local-case/bundle.aurora
```

Run these examples from the checkout. Preparation needs a new output directory. It verifies the project fingerprint, compares library digests when available and writes the local source, fixture, environment, reports and manifest. Compile only the harness you generated locally. A valid checksum cannot establish who created a file. The program takes an absolute trusted CLI path, trusted project directory and pinned fixture. It requests one CPU, a 512 MiB address-space limit and 60 seconds. Linux isolation and limits are checked before application launch. The trusted project builds outside the namespace. Filesystem access is still possible, so use a disposable copy with test data.

```bash
aurora replay run incident.aurora --project my-app --expect reproduce \
  --cpu-limit 1 --memory-limit 512MiB --max-duration 60 --report-dir outcome
aurora test --from-replay incident.aurora --project my-app --out tests/regression
# After editing the application, check the intended status for request zero.
aurora replay run incident.aurora --project my-app --allow-build-drift \
  --expect fixed --assert 0=200
```

`--expect reproduce` needs a matching recorded 5xx and complete exchanges. A successful compilation or a matching 200 alone is inconclusive. `--expect fixed` needs at least one explicit sequence/status assertion. Unasserted requests must still match. A changed source fingerprint or profile is refused by default. An explicit drift override records the difference and can verify a fix. It cannot prove the original build reproduced. Results exit 0 for an established match, 1 for divergence, 2 for inconclusive and 3 for refusal. Generated regression files use `.artha` and a companion pinned fixture. `--report FILE` writes JSON and `--report-dir NEW` writes both JSON and HTML.

### Recording limits and redaction

The native proxy handles one HTTP exchange per downstream connection. It uses Aurora's llhttp parser for requests and llhttp for responses. It keeps up to 200 records and 8 MiB by default. The reader accepts validated AURREPL1 versions 1 and 2. By default it omits body data and redacts query values. Use `--query-allow page,sort` for simple public values or `--record-bodies` for opted-in JSON up to 64 KiB. Sensitive Contracts fields, Shield fields and recognized secret names are redacted recursively. Long or encoded path segments and ambiguous query encodings are conservatively redacted or omitted. The native header policy retains JSON request media type and the response media type, with other potentially meaningful headers making the exchange incomplete. Cookie and authorization values are never retained. Free text and ordinary URL segments can still identify people. Review all content before sharing.

### Fusion review and Inspector

Enable `[replay] enabled = true` in the project manifest and rebuild with `--desktop`. Recording starts through the application shortcut or an authorized `replay.toggle` control. F10 captures the visible application WebView only. The capture helper validates the PNG and masks configured rectangles before storage. Stop to review the event count and sanitized previews. Add a note if desired. Screenshot inclusion starts unchecked. Canceling or closing the app leaves local session data without automatically exporting it. The native build refuses automatic sending.

```bash
aurora inspect report.aurbug          # standalone GUI (file picker if omitted)
aurora inspect --text report.aurbug   # headless text summary
aurora inspect --json report.aurbug   # headless JSON summary
aurora replay inspect-bug report.aurbug
aurora replay zip report.aurbug --out report.zip
aurora replay unzip report.zip --out restored.aurbug
aurora associations install           # optional Linux .aurbug double-click association
```

The ZIP must contain exactly `report.aurbug`. Use fresh output paths. `aurora inspect` launches the pre-built standalone `aurora-inspector` desktop window directly (zero `arthac`, zero project discovery, zero network access, zero source project required). It supports launching with no argument (file picker), drag-and-drop of `.aurbug` files, opening additional reports from within the window, and isolated subprocess decoding. The Inspector uses installed Fusion assets, displays text and revalidated images, marks missing metadata unavailable, and ignores imported HTML. Resource graphs show host-process counters (`cpu_ms`, user/sys CPU, peak/current RSS, VmSize, threads, open FDs, page faults, and context switches), excluding separate WebKit processes. Library comparisons resolve local sonames and compare file digests.

For HTTP reproduction, `aurora replay prepare <bundle>` and `aurora replay run <bundle>` automatically discover the nearest `aurora.toml` when `--project` is omitted.

### Status and earlier reference

The Linux migration is `PARTIAL`. See [the verification report](NATIVE_MIGRATION.md) for remaining differences. ADR-018 and ADR-020 were ratified. ADR-019 remains `PROPOSED`. The current user requirement disables automatic uploads on the native path. No governance decision was changed.

### Environment reconstruction (`reconstruct.artha`)

```bash
aurora replay plan bug.aurbug                 # compare recorded vs host env, deps & backends (JSON)
aurora replay prepare bug.aurbug              # build reconstruction package + reconstruction.json
aurora replay run incident.aurora --environment=recorded \
  --memory-limit 512MiB --cpu-limit 1 --pid-limit 128 --disk-limit 64MiB --cpu-seconds 30
```

- **Extended environment snapshot** ([envsnap.artha](../src/toolchain/envsnap.artha)): adds CPU `governor` and `max_mhz`, memory PSI `pressure_some_avg10`, normalized GPU `vendor`/`driver`, sanitized `locale` and `timezone`, and read-only `rlimits` — still excluding hostnames, usernames, credentials, machine IDs, and unrestricted env vars.
- **Dependency classification**: `EXACT_MATCH`, `COMPATIBLE_SUBSTITUTE`, `VERSION_MISMATCH`, `MISSING`, `UNVERIFIED`. Never silently substitutes a different library version, never downloads from URLs inside a report, and never modifies the host installation.
- **Isolation backends**: probes `linux_ns` (`unshare`), `bwrap`, `docker`, `systemd-run`, and `cgroup_v2`. Distinguishes userspace container/namespace isolation from full OS/kernel reconstruction (`vm_backend` interface is `DEFERRED`).
- **Enforced limits** ([aurora_replay_transport.c](../native/aurora_replay_transport.c)): `replay_isolate_v2` verifies user/network namespaces, `sched_setaffinity`, `RLIMIT_AS`, `RLIMIT_NPROC`, `RLIMIT_FSIZE`, and `RLIMIT_CPU` before launch and fails closed on failure.
- **Cache**: verified `reconstruction.json` plans are cached under `$XDG_CACHE_HOME/aurora/reconstruct/<sha256>/`, keyed by host arch, build fingerprint, dependency inventory, constraints, and backend.
- **Inspector integration**: the standalone Inspector includes a **Reconstruct** tab displaying backend capabilities, recorded-vs-host comparisons (`Matched`, `Approximated`, `Mismatched`, `Unavailable`, `Unverified`), dependency checks, limitations, and manual next-step commands. Opening a report never runs the app or downloads dependencies.

---

## Historical design and Python reference

The numbered sections below preserve format details, owner decisions and previous reference results. The native workflow above supersedes the older command, supervision, export and status descriptions.

## 1. Problem

A user hits a bug the developer cannot reproduce, because the developer's machine has a dependency, environment, or data the user lacks, or the reverse. Today the developer must guess or ask the user for details that are slow to collect, incomplete, or private.

## 2. Goal and scope

Aurora Replay records the HTTP requests and responses that led to a bug, with secrets redacted, into one checksummed **replay bundle**. A developer inspects the bundle, then replays it on their own machine against the same build. The replay reports whether the recorded behaviour was reproduced.

Scope (ADR-018 amendment 1 and 6):
- HTTP only. Live actions and Fusion IPC are out of scope for this version.
- Sequential replay only. No claim of reproducing concurrency, external services, or arbitrary application logic.
- Replay runner is trusted and local. The bundle is untrusted data.

## 3. Bundle format (v1)

```
"AURREPL1" (8 bytes) | payload length, u32 big-endian | canonical JSON payload | SHA-256 of all preceding bytes (32 bytes)
```

- The payload is canonical JSON (sorted keys, compact, ASCII, no NaN or Infinity). It contains no code.
- Reader limits: file ≤ 16 MiB, ≤ 1000 records, strings bounded per field, duplicate keys rejected, unknown keys rejected, unknown format versions rejected.
- SHA-256 detects corruption only. It does not establish authenticity.

Payload sections: `build` (name, project fingerprint, Aurora version), `recorder` (ring limits, evictions, oversize drops, body opt-in, query allowlist), `clock` (`monotonic_ms` offsets, origin), `random` (always `not_captured`), `config`, `redaction` (policy, sensitive names, removed header names, redacted query names, body exclusion count, redacted body keys, path segments redacted), and `records`.

Each record: `seq`, `t_ms`, `method`, `path`, `query` (name/value pairs, values redacted unless allowlisted), `headers` (allowlisted only), `request_body` and `response.body` (state `none`, `excluded` or `recorded`, with length), `response.status`, `response.headers` (allowlisted), and `complete` (false when a session input was removed, so replay cannot faithfully reproduce it).

## 4. Capture

- `aurora replay record --project DIR --listen 127.0.0.1:9090 --upstream 127.0.0.1:8080 --out bug.aurora`
- The recorder is an out-of-process loopback proxy written with the Python standard library (`http.server` and `http.client`). It does not modify the served app and has no code in the server's request path unless it is started. We use no hand-written HTTP parser (`AGENTS.md` §4).
- `--record-off` runs the same proxy as a pass-through with recording disabled. It is used to measure the cost of the proxy hop.
- Redaction happens before a record enters the ring. The recorder accepts only records built by `redact_exchange`, so unredacted data has no path to disk, including temporary files.
- Bounded ring: default 200 records and 8 MiB. Oldest records are evicted first. A single record larger than the byte limit is dropped and counted. Evictions make the bundle partial, and replay reports that.
- Stop with SIGINT or SIGTERM. The bundle is written atomically (0600 temp file, fsync, rename).
- Request bodies over 1 MiB and upstream responses over 16 MiB are refused by the proxy.
- Crash exports: none. Automatic crash export is disabled, as the owner decided.

## 5. Redaction (allowlist, schema-aware)

| Area | Rule |
|---|---|
| Request headers | Only `accept`, `accept-language`, `cache-control`, `content-length`, `content-type`, `if-modified-since`, `if-none-match`, `user-agent` are kept. Values that look like tokens are removed. `cookie`, `authorization`, `origin`, `referer`, `x-api-key`, `x-csrf-token` and similar mark the record incomplete. |
| Response headers | Only `allow`, `cache-control`, `content-type`, `etag`, `location` are kept. |
| Query | Only names listed in `--query-allow` keep their values. Others are recorded as `[REDACTED]`, and the record is incomplete. Token-like values are always removed. |
| Path | Segments of 32 or more token characters are replaced with `[REDACTED]`. |
| Bodies | Excluded by default: the record stores only the length. With `--record-bodies`, only JSON bodies up to 64 KiB are recorded, with any key matching a sensitive name replaced at every depth. Other content types stay excluded. |
| Sensitive names | Contracts: fields marked `secret` or `private`, plus the built-in sensitive name patterns (password, secret, api_key, token hashes and similar). Shield: `[shield] sensitive_fields = [...]` in `aurora.toml`. This is the declaration point on the Shield side. Shield's manifest had no such field before this change, so it is new. |
| Cryptographic secrets and random values | Never captured. The bundle records `random: not_captured`. The reader rejects any other value. |
| Config | Name and profile only. |

## 6. Inspection

`aurora replay inspect bug.aurora` verifies the checksum and prints the build fingerprint, the recorder limits and evictions, the redaction report (names only, never values), and each record with its completeness. Nothing is executed. Share a bundle only after reading this output.

## 7. Replay and results

`aurora replay run bug.aurora --project DIR [--profile dev|release] [--allow-build-drift] [--report FILE]`

1. The bundle is verified (§3).
2. The project fingerprint must match the bundle's. A mismatch is refused unless `--allow-build-drift` is given, and the drift is then reported.
3. Isolation must be available: a fresh user and network namespace (`unshare -rn`) with loopback up. If it is not available, replay is refused and nothing runs.
4. The project is built. The app runs inside the namespace with a scrubbed environment (`PATH`, `LANG`, and `HOME`/`TMPDIR`/`XDG_*` pointing to a private temporary directory), and `AURORA_HOST=127.0.0.1` on port 8080. The runner first checks that a connection to an external address fails. If it succeeds, replay is refused.
5. Requests are sent sequentially to loopback. Recorded query values that were redacted are not sent, and their records are incomplete.
6. Each record is compared on status and content type only, because bodies are not recorded by default.

Per-record and overall results:
- **MATCHED**: every record reproduced its recorded status and content type, and every record was complete.
- **DIVERGED**: at least one complete record produced a different status, or the request failed.
- **INCONCLUSIVE**: at least one record had incomplete inputs, or the bundle is partial (evictions). A divergence on an incomplete record is reported as INCONCLUSIVE with a note. Missing or redacted inputs are always named in the report.

Exit codes: MATCHED 0, DIVERGED 1, INCONCLUSIVE 2, refused or error 3.

The temporary storage directory is removed after the run.

## 8. Regression tests

`aurora test --from-replay bug.aurora --project DIR [--out tests/regression] [--expect reproduce|fixed]`

Generates `test_replay_<sha>.py` and `fixtures/<sha>.aurora`. The generated test checks the fixture's SHA-256 and runs `aurora replay run` on it. `--expect reproduce` requires MATCHED, which means the bug still reproduces. `--expect fixed` requires DIVERGED, which means the behaviour changed from the recorded (buggy) behaviour. The generated file contains no timestamps, so regenerating from the same bundle gives identical bytes.

## 9. Implementation status

| Component | Status | Where |
|---|---|---|
| Bundle format, strict reader, checksum | `IMPLEMENTED` | `src/cli/replay.py` |
| Allowlist redaction, sensitive names from Contracts and Shield | `IMPLEMENTED` | `src/cli/replay.py` |
| Out-of-process recording proxy, bounded ring, atomic write | `IMPLEMENTED` | `src/cli/replay.py`, `aurora replay record` |
| Inspect | `IMPLEMENTED` | `aurora replay inspect` |
| Isolated sequential replay with MATCHED/DIVERGED/INCONCLUSIVE | `IMPLEMENTED` | `aurora replay run` |
| Regression test generation | `IMPLEMENTED` | `aurora test --from-replay` |
| Clock capture | `PARTIAL`: records the proxy's monotonic offsets only. The app's runtime clock is not controlled, so time-dependent responses can diverge. | |
| Mocked external services | `MISSING`: external connections are refused by the namespace, but the app is not given mocks. Responses that need external services will diverge or fail. | |
| Native (C/Artha) recording hook | `MISSING`: not needed for the proxy; a hook in the HTTP parser would remove the proxy hop. | |
| Bodies for non-JSON content types | `MISSING`, excluded by design. | |

Required tests (`tests/unit/test_replay.py`, run by `make test-replay`, which `make test` includes): 24 cases covering round-trip; adversarial parsing (bad magic, truncation, length and checksum mismatch, duplicate keys, NaN, schema violations, record and size limits, unknown versions); privacy (cookie, authorization, token query and path values, JSON body keys, Contracts and Shield names, inspect output); isolation (refusal without namespaces, refusal on build drift); resource bounds (ring count and byte limits, oversize drop, loopback-only listen, body limits); result classification; end-to-end MATCHED, DIVERGED, and regression generation with a tampered-fixture refusal.

## 10. Measurements

Measured by `benchmarks/replay_overhead.py` (results in `benchmarks/results/replay_overhead.json`). Environment: Linux 7.3.4 x86_64, 12 CPUs, Python 3.14.10, `examples/static-site` built `--profile=release`, arthac 0.2.0. Method: sequential keep-alive `GET /`, n = 500 after 50 warm-up requests. These are numbers for the Python dev proxy, not for the Aurora server itself.

| Path | p50 (ms) | p95 (ms) | p99 (ms) | Throughput (req/s) |
|---|---|---|---|---|
| direct (no proxy) | 0.111 | 0.213 | 0.260 | 7718 |
| proxy, recorder off | 0.597 | 0.840 | 0.930 | 1604 |
| proxy, recording on | 0.675 | 0.892 | 0.992 | 1446 |

- **Disabled-recorder cost.** A deployment without the proxy has zero added code in its request path, which is the same as the direct row. Running through the pass-through proxy costs about 0.49 ms at p50. Recording on top adds about 0.08 ms at p50 and about 0.06 ms at p99 over the pass-through proxy.
- **Bundle size.** 200 records (ring limit) took 66,578 bytes, about 333 bytes per record, with bodies excluded. Stopping the recorder and writing the bundle took about 59 ms.
- **Replay startup.** Median 98.7 ms wall time (min 95.5, max 122.2) over 5 runs for a 3-request bundle, with the build excluded. This includes starting the app and the namespace.

An earlier run had a ~42 ms per-request stall from Nagle's algorithm interacting with delayed ACKs. It was fixed by setting `TCP_NODELAY` on both sides of the proxy. The numbers above are from the fixed proxy.

No zero-overhead claim is made. Measurements are from one machine and one example app.

## 11. Limits to state when sharing a bundle

- Only the sequence of HTTP requests and their status and content types is reproduced. Timing, concurrency, and external services are not.
- Bodies are excluded by default. A bug that depends on a body will show as INCONCLUSIVE unless the reporter opted in.
- Cookies and authorization are never recorded. Any request that carried them is INCONCLUSIVE on replay.
- The redaction report lists names of removed fields, never their values. Review it before sending a bundle.

## 12. Phase 2 — status (ADR-019, PROPOSED)

Verified by `tests/unit/test_phase2.py` (41 tests, `make test-phase2`); Phase 1 tests (`make test-replay`, 24) still pass.

| Area | Status | Notes |
|---|---|---|
| `aurora doctor` (static) | `IMPLEMENTED` | Missing library, version mismatch, missing WebView, `pkg-config` metadata without usable libraries, invalid `aurora.toml`, non-ELF application. Application never executed. |
| Environment snapshot | `IMPLEMENTED` | Stored in bundle format v2 (`environment`); v1 bundles remain readable. Privacy validator on write and read. |
| `dependencies.lock` | `PARTIAL` | Generated by `aurora replay prepare` from snapshot data; not yet verified against a second machine. |
| Supervised timeline | `IMPLEMENTED` | Startup failure, timeout, interruption, allocation failure under limit, suspected growth vs flat. |
| `report.html` / `report.json` | `IMPLEMENTED` | 11 sections; escaped; CSP `default-src 'none'`; no scripts or external resources. |
| Reproduction packages | `PARTIAL` | `prepare`/`verify` implemented, data only. `reproduce.artha` generation `DEFERRED`. |
| Constrained replay | `IMPLEMENTED` (Linux) | `--memory-limit` (address space), `--cpu-limit` (affinity, whole CPUs), `--max-duration`. Requested vs enforced limits are reported; refused if not enforced. |
| Regression verdicts | `IMPLEMENTED` | `--expect reproduce|fixed`, `--assert SEQ=STATUS` required for `fixed`. |
| Aurora Fusion native events | `DEFERRED` | Requires native design; not started. |
| Desktop / Windows / macOS | `DEFERRED` | Linux only. |

### 12.1 Limits

- A CPU affinity limit restricts cores; it does not simulate a different processor. Fractional quotas are refused.
- An address-space limit is not the same as physical RAM pressure.
- `UNKNOWN` fields are shown as unknown, never as measured values.
- A memory trend is a sampled observation, not a leak finding.
- Checksums detect corruption only.

### 12.2 Portability seam (Windows and macOS adapters)

All host-specific calls used by Phase 2 go through `src/cli/hostplat.py`. Today only Linux is implemented; Windows and macOS report every capability as unsupported and degrade honestly:

| Behaviour on an unsupported host | Result |
|---|---|
| Module import | Succeeds without POSIX-only modules (`resource`, `fcntl`); tested with `resource` blocked. |
| `aurora doctor` library, pkg-config usability, ELF and cache checks | `UNVERIFIED` with the reason; never `REQUIRED BUT MISSING`, so it does not block. |
| Mach-O / PE application | Format recognised by magic bytes; `UNVERIFIED` on non-ELF hosts; an `ERROR` on Linux, where it cannot run. The file is never executed. |
| Environment snapshot | Unobservable fields are `UNKNOWN`; no value is guessed. |
| Timeline sampling | No samples are invented; a `resource_sampling` event with status `UNKNOWN` records why. |
| Process termination | Root process only where process groups are unsupported; the event says children may survive. |
| Replay isolation | `isolation_available()` is `False`; replay refuses with a clear message (fail closed). |
| `--memory-limit` / `--cpu-limit` | Refused before launch when the host cannot enforce them (fail closed). |
| Resource hooks (`preexec_fn`) | Refused before launch on non-POSIX hosts. |

**Requirements for a future adapter (not implemented here):** a Windows or macOS adapter must add its host to `CAPABILITIES` only after it verifies each capability on that host. For example, a macOS adapter would need `otool` or a Mach-O reader for `elf_static_check`, a Mach-O dependency resolver for `library_resolution`, and a verified memory-limit mechanism before `address_space_limit` can be claimed. Windows would need a Job Object or equivalent for process-tree termination and limits. Each capability needs tests that run on that host, including the adversarial and fail-closed cases above.

Platform work is owned by another contributor. `hostplat.py` is a seam only: it does not change native code, platform adapters, or their documents.

## 13. Phase 3 — End-user bug reports (ADR-020, ratified 2026-12-29)

Verified by `tests/unit/test_bugreport.py` (53 tests, `make test-bugreport`). Phase 1 (24) and Phase 2 (42) tests still pass.

### 13.1 Configuration

```toml
[replay]
enabled = false                       # default: recording is off
debug_shortcut = "Super+Shift+F6"     # must include a modifier
screenshot_shortcut = "F10"           # may be a bare function key F1-F12
allow_user_remapping = true
capture_screenshots = true
allow_bug_description = true
auto_upload = false                   # true is refused
# sensitive_regions = [{ x = 0, y = 0, w = 100, h = 40 }]   # refused while capture_screenshots = true (see below)
```

Refused configurations: unknown keys, non-boolean flags, `auto_upload = true`, identical debug and screenshot shortcuts, reserved shortcuts (`Ctrl+C`, `Ctrl+V`, `Ctrl+X`, `Ctrl+Z`, `Ctrl+A`, `Alt+F4`, `Ctrl+Alt+Delete`), and sensitive regions while screenshots are enabled.

### 13.2 Container: `AURBUG1`

The report is a single file. The header is the manifest: each entry has a name, size and SHA-256. The whole file ends with a SHA-256 trailer. The strict reader checks the magic, then the trailer, then the header. It rejects duplicate keys, non-finite numbers, unknown names, path traversal, duplicate entries, truncation and trailing bytes. The existing `AURREPL1` Replay bundle is unchanged.

Entries: `report.html`, `report.json`, `description.txt`, `environment.json`, `dependencies.lock`, `events.json`, `resources.json`, `redactions.json`, and `screenshots/shot-NNN.png`. The specification's `manifest.json` is the container header, so it is not a separate file.

### 13.3 Status

| Item | Status | Notes |
|---|---|---|
| Shortcut parsing and config validation | `IMPLEMENTED` | Pure Python; the Fusion host must call it. |
| Recording state machine (`IDLE`, `RECORDING`, `REVIEW`, `CLOSED`) | `IMPLEMENTED` | Recording needs `start()`; cancel and delete remove everything. |
| Bounded events (1000) and indicator data | `IMPLEMENTED` | Drops are counted. |
| Bounded screenshot store (count, bytes, dimensions, per-session total) | `IMPLEMENTED` | Private directory, `0700`/`0600` on POSIX. |
| Strict PNG validation (`pngsafe.py`) | `IMPLEMENTED` | Chunk CRCs, chunk allowlist (text and metadata chunks refused; `bKGD`, a background colour hint that WebKit writes, is allowed), IHDR combinations, exact decompressed size (bounded zlib), filter bytes, trailing data, truncation at every cut. Pure Python. |
| Review: preview, delete one screenshot | `IMPLEMENTED` | Review only after stopping. |
| `AURBUG1` container and strict reader | `IMPLEMENTED` | Adversarial tests in `test_bugreport.py`. |
| Offline, escaped `report.html` (CSP `default-src 'none'`) | `IMPLEMENTED` | Descriptions and names are escaped. |
| Sensitive-region masking | `IMPLEMENTED` (limited) | Rectangles are blanked on decoded pixels, then re-encoded and re-decoded to prove every masked pixel is blank. Supported: non-interlaced colour types 0, 2, 4, 6 at 8 or 16 bits. Palette, interlaced and sub-byte images are refused (fail closed). Region coordinates are in pixels of the captured page image, not the screen. Verified live: a 40×20 region at the top-left of a real capture was blanked. |
| Native recording core (`native/aurora_replay_ui.c`, GTK-free) | `IMPLEMENTED` | Shortcut matching (Caps Lock ignored, disabled config inert), owner-only session directories, fixed-vocabulary event lines, screenshots only through the sanitiser. Tested plain and under ASan/UBSan: `make test-native-replay`. |
| Screenshot sanitiser helper (`src/cli/replay_capture.py`) | `IMPLEMENTED` | Reads a PNG on stdin, writes a validated, masked PNG on stdout, or refuses with status 2 and no output. Tested through real subprocess pipes. |
| Native shortcuts in Fusion (window key handler, not global) | `PARTIAL` | Default `Shift+Super+F6` toggles recording and `F10` captures while the Fusion window has focus. Verified live under Hyprland (Wayland). Not done: runtime remapping (the config key is validated but the shortcut is fixed at build time from `aurora.toml`), non-US keyboard layouts. |
| Native window screenshot (WebKit snapshot) | `PARTIAL` | `webkit_web_view_get_snapshot` of the visible page, sanitised and stored `0600`. Verified live: a real capture was masked and stored. Refused images leave no file. Not done: benchmarks of capture cost. |
| Recording indicator (in-window label) | `PARTIAL` | Overlay label showing elapsed time, events, screenshots. Verified by screenshot. Excluded from captures (the page snapshot does not include the overlay). The report review and export dialog is `DEFERRED`. |
| Live recording to review hand-off | `PARTIAL` | Stopping recording (toggle or window close) packages the session as `<session>/report.aurbug` through `src/cli/replay_export.py`. The helper re-validates every event line and screenshot, so the session directory is treated as untrusted. The export is 0600 and nothing is uploaded. Tested in `test_bugreport.py` (hostile-input cases) and `test_native_replay.py`. Sanitising a capture and the export both run on worker threads, so the window does not wait on the Python helpers. Measured on a 1898×1021 capture: validation 15.4 s → 0.04 s after skipping the per-pixel check during validation; export 6.1 s → 0.16 s. Not yet run live from the window after this change. |
| Visible recording indicator | `IMPLEMENTED` | Solid red pill with a dot, elapsed time, event and screenshot counts, and the F10 hint. It stays on screen for the whole recording. |
| Note popup on stop | `IMPLEMENTED` | Asked when the user stops recording. Skipping is always allowed. Up to 4000 bytes, control characters removed, saved 0600 as `description.txt` and validated again at export. Includes an "Include screenshots" box, off by default; without it no screenshot leaves the session. Not asked when the window is closed. |
| Developer button (`replay.toggle`) | `IMPLEMENTED` | Starts or stops recording from the app's own UI. Only works when `[replay] enabled = true` and `replay.toggle` is listed in `[fusion] capabilities`. The build rejects unknown capabilities. |
| Sharing the report | `IMPLEMENTED` | Default: the report is saved on the user's computer, and a dialog shows its path. The user sends it. Auto-send is developer opt-in (`[replay] auto_send`) to a developer-chosen HTTPS URL; the user is told the result. Live upload to a real endpoint is `UNVERIFIED`. |
| Report review dialog (GUI) | `DEFERRED` | The export exists; a dialog to preview, describe and choose screenshots is not built. Screenshots are included only on explicit review (ADR-020). |
| Crash and startup recovery | `PARTIAL` | When `[replay] enabled = true`, WebKit renderer crashes/OOM automatically open the Review & Save dialog (no silent upload, screenshots off by default). Native fatal signals (`SIGSEGV`/`SIGABRT`/`SIGBUS`/`SIGILL`/`SIGFPE`) write an async-signal-safe signal-only `crash-marker.json` inside the private `0700` session root and offer the Review & Save dialog on next launch. |
| Resource and event capture from the running Fusion host | `DEFERRED` | `resources.json` is a placeholder and says so. |
| `reproduce.artha` harness generation | `DEFERRED` | |
| Benchmarks (startup, idle, active, capture cost) | `DEFERRED` | No measurements have been taken, so none are claimed. |
| Windows and macOS adapters | `DEFERRED` | Owned by the other contributor; `hostplat.py` is unchanged. |

### 13.4 Owner decisions

Owner decisions are recorded in ADR-020 (ratified 2026-12-29): release and dev builds both supported; screenshots need explicit inclusion at review; `AURBUG1` and `AURREPL1` to be unified later.

### 13.5 Developer integration

```toml
# aurora.toml
[replay]
enabled = true                  # off by default; recording starts only on a user action
debug_shortcut = "Shift+Super+F6"
screenshot_shortcut = "F10"

[fusion]
capabilities = ["window.minimize", "window.close", "replay.toggle"]   # add replay.toggle for the button
```

The legacy reference included an HTTPS sender. The native Linux path permits local saving and manual sharing only.

```js
// in the app's settings page, a button that starts or stops recording
fusionCall("replay.toggle");
```

The host ignores `replay.toggle` when Replay is disabled, and it refuses the capability when it is not listed. The button starts or stops the same recording as the keyboard shortcut and goes through the same note popup and export.
