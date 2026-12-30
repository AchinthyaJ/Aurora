# Testing & Verification Strategy (`TESTING.md`)

## Linux verification commands

```bash
make bootstrap check-deps
make test
make PROFILE=release test-integration
make fuzz-http
bash tests/integration/no_python.sh
```

`make test` includes Python reference tests, native differential and adversarial cases, dev/o3/ASan builds, the real loopback recorder, a generated 500 reproduction, and release Showcase. HTTP tests require loopback. Replay needs unprivileged user and network namespaces and refuses to run without them. The clean-root script uses Bubblewrap, Bash, GNU tools and the host library layout documented in [NATIVE_MIGRATION.md](NATIVE_MIGRATION.md). It builds a new checkout view without the Python CLI or interpreter.

Tests run without opening GUI windows. `python3 benchmarks/toolchain.py` also defaults to headless. Its optional `--desktop` flag explicitly opens six temporary windows. The separate live pointer scripts are manual checks.

**Status:** `PARTIAL` (M1 native ASan/UBSan, unit `dev`/`o3`/`san`, and end-to-end integration suites `IMPLEMENTED` and passing; Shield/Fusion native tests & flagship tooling tests added; 30-min soak & independent human security review remain required before production-ready status).

## 1. Testing Pyramid

| Layer | Scope | Runs When | Target |
|---|---|---|---|
| **1. Unit tests** | Pure Artha logic: router matching, percent-decoding, MIME lookup, HTML/attr/URL escaping, `JsonWriter`/`JsonReader`, header parsing, limit math, path normalization | Every commit | Fast, deterministic, zero network |
| **2. C FFI sanitizer tests** | HTTP parser adapter, POSIX socket/epoll/`openat` wrappers, future DB/crypto adapters compiled under **ASan + UBSan** | Every commit touching `unsafe:` / C | Zero leaks, zero UB, zero buffer overflows |
| **3. Integration tests** | Real compiled Aurora binary started on ephemeral loopback port (`127.0.0.1:0`), exercised with real HTTP client (keep-alive, `HEAD`, `404`/`405`, JSON, static files, SSR templates, `SIGTERM` graceful drain) | Every PR / milestone | End-to-end correctness |
| **4. Security regression suite** | Adversarial vectors: path traversal (`../`, `%2e%2e`, `%252e`, symlinks, `.env`, NUL), smuggling (`CL`+`TE`, duplicate `CL`, obs-fold), slowloris, oversized headers/URL/body, XSS payloads (text/attr/URL/`</script>`), deep JSON bombs, CRLF header injection | Every PR | 100% rejected safely, **0 server crashes (`SIGABRT`/`SIGSEGV`)** |
| **5. Differential / RFC tests** | HTTP framing & routing edge cases checked against RFC 9112/9110 test vectors; JSON checked against JSONTestSuite (mine-field corpus) | Every parser/router change | Strict spec compliance |
| **6. Fuzzing** | Coverage-guided fuzzing (libFuzzer / AFL++ on C shim + parser/path/JSON/template entrypoints) | Continuous / pre-release | 1M+ mutated inputs, zero crashes/hangs/leaks |
| **7. Load & soak tests** | Sustained concurrency sweep (`c = 16..4096`), overload beyond `max_connections` (confirm `503` recovery!), slow-client mix, 10–30 min soak test checking flat RSS & open fds | Milestone gates | Zero unexpected errors, no leaks |
| **8. Compiler verification** | Compile Aurora & test apps with `arthac --verify-ir` across `--opt=dev`, `lean`, `o2`, and `o3` | Every milestone / `arthac` upgrade | Identical outputs across opt modes |

## 2. Mandatory Crash-Freedom Rule (`panic=abort`)

Because `arthac 0.2.0` uses `panic=abort`, every malformed input test MUST verify that:
- The server returns an appropriate `4xx` (or closes the socket safely on protocol error).
- The worker process **PID remains alive** and serves a subsequent valid `/health` request with `200 OK`!

## 3. Initial Milestone (M1) Acceptance Test Matrix

Before Milestone 1 can be marked complete, automated tests must pass for:

- [ ] **Static website (Model A):** `index.html`, CSS, JS, image/font MIME types, `ETag`/`304`, `HEAD` request, `404` on missing file.
- [ ] **Path traversal defense:** `../`, `..%2f`, `%2e%2e/`, `%252e%252e/`, symlink outside `public/`, `.env` dotfile, NUL byte — all denied (`400`/`403`/`404`).
- [ ] **Native Artha HTTP API & JSON:** `GET` & `POST`, dynamic route param (`:id`), `405` + `Allow` header, valid escaped JSON response, malformed JSON rejected (`400`).
- [ ] **Basic SSR templating:** layout + variable interpolation + auto-escaping of `<script>alert(1)</script>`, `"`, `'`, `&`, and explicit raw opt-in.
- [ ] **Limits & smuggling:** oversized header (`431`), oversized URL (`414`), oversized body (`413`), slow-header timeout, `Content-Length` + `Transfer-Encoding` conflict (`400`), CRLF response-header injection blocked.
- [ ] **Keep-alive & concurrency:** multiple sequential requests on one socket, `Connection: close`, concurrent clients, overload shedding (`503`) past `max_connections`.
- [ ] **Graceful shutdown:** in-flight slow response completes after `SIGTERM`, idle keep-alive closes promptly, new connections refused, exit code `0`.
- [ ] **All optimization modes:** test suite passes under `--opt=dev --verify-ir` and `--opt=o3 --verify-ir`.
- [ ] **Reproducible M1 benchmarks:** W1–W5, W7–W10 recorded with raw JSONL per [BENCHMARKS.md](BENCHMARKS.md).

## 4. Test Harness Practicality

- Integration, security, and load tests may run via a lightweight Python/Rust test runner talking real TCP/HTTP (testing Aurora from the outside as real browsers and proxies do, including raw malformed byte sequences that high-level HTTP clients refuse to send!).
- Keep test fixtures isolated in temporary directories with ephemeral ports (`0`) so tests run in parallel without flakiness.

## Replay test suites

- `make test-replay`: Phase 1 record, redaction, bundle, isolation and regression tests (24).
- `make test-phase2`: diagnostics, environment snapshots, timelines, reports, verdicts, portability (42).
- `make test-bugreport`: Phase 3 shortcuts, recording state machine, screenshot limits, `AURBUG1` container, adversarial inputs, and the sanitiser helper through real pipes (63 tests).
- `make test-replay-send`: report sender (HTTPS-only endpoints, no credentials, checksum before sending, zip wrapper, redirect refusal, auto_send config). A live upload to a real endpoint is not covered.
- `make test-native-replay`: the native recording core (`native/aurora_replay_ui.c`) against the real sanitiser, plain and under ASan/UBSan. Requires clang; skips with a notice otherwise.
- `python3 tests/integration/test_reconstruction.py`: environment reconstruction planner, dependency classification (`MISSING`, `VERSION_MISMATCH`), unsupported OS/arch honesty, `.aurbug` package generation & `INCONCLUSIVE` verdict, cache invalidation, adversarial URL/command refusal, extended snapshot privacy, and `--environment=recorded` / rlimit flags.
- Live window checks (keys, indicator, WebKit capture) were run by hand under Hyprland with `wtype`, `grim` and `hyprctl`. They are not automated yet; the evidence is in the Phase 3 status table in `docs/REPLAY.md`.

