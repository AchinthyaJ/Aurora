# Project Aurora Roadmap (`ROADMAP.md`)

**Status:** `ADR-001`–`ADR-012` **ratified 2026-12-27** (see [DECISIONS.md](DECISIONS.md)); Milestone 1A–1F foundation implementation is **in progress** (HTTP server, static assets, routing, SSR templates, JSON, Pure Artha UI example, and the M1 test/ASan/UBSan/integration matrix are implemented and passing — see `tests/`, `benchmarks/results/latest.jsonl`). Milestone 6 (five flagship features) below is `PROPOSED` only: **no implementation begins on it until the owner ratifies new ADRs for it**, per `AGENTS.md` §1.

```mermaid
flowchart LR
    M0["M0: Architecture & ADRs (done)"] --> M1["M1: Core HTTP Foundation (in progress)"]
    M1 --> M2["M2: Dev Experience & Security Essentials"]
    M2 --> M3["M3: Data, Auth & Full-Stack B"]
    M3 --> M4["M4: Pure Artha UI (Model C) & Realtime"]
    M4 --> M5["M5: Scale, Ecosystem & Future WASM"]
    M5 --> M6["M6: Flagship Features (PROPOSED, unratified)"]
```

## Milestone 0 — Architecture, Phase 0 Audit & ADR Approval *(Complete)*

- **Deliverables:** `README.md`, `AGENTS.md`, `docs/ARCHITECTURE.md` through `docs/ROADMAP.md`, read-only Phase 0 audit of `arthac 0.2.0`.
- **Gate to exit M0:** Project owner explicitly approves (or revises) `ADR-001` through `ADR-012` in [DECISIONS.md](DECISIONS.md).
- **Status:** `ADR-001`–`ADR-012` ratified 2026-12-27.

## Milestone 1 — Minimal Verified Foundation *(Initial Implementation Target)*

**Goal:** Prove Aurora's unified core end-to-end with correctness tests and reproducible benchmarks — **nothing premature**.

- **Dependencies:** M0 approved (`ADR-001`, `ADR-002`, `ADR-003`, `ADR-004`, `ADR-007`, `ADR-009`, `ADR-010`, `ADR-011`, `ADR-012`).
- **Scope:**
  - Thin `aurora` build wrapper invoking `arthac --emit-obj`, compiling the chosen C HTTP parser (`ADR-001`), and linking with `clang`/`mold`.
  - Non-blocking single-threaded `epoll` server (`aurora.web`) with bounded pool, timeouts, keep-alive, request limits, and `signalfd`/self-pipe graceful shutdown.
  - Route-ID router (`aurora.web`) supporting literal paths, `:param` segments, `HEAD` fallback, `404`/`405` + `Allow`.
  - Reusable connection byte buffers + `(off, len)` spans (`ADR-007`).
  - Static file serving (`aurora.assets`) with safe `openat`/`O_NOFOLLOW`/`fstat` traversal defense, MIME types, `ETag`/`304`, `sendfile`.
  - Serving an ordinary HTML/CSS website (Model A).
  - Native Artha HTTP API endpoint + streaming RFC 8259 JSON encoder (`aurora.data.json`).
  - Basic SSR templating (`aurora.ui`) with context-aware HTML auto-escaping.
  - Security baseline (`aurora.security` headers, no-panic parsing, limits).
  - Full M1 test matrix ([TESTING.md](TESTING.md) §3) including ASan/UBSan on C adapter, `arthac --verify-ir` (`dev` & `o3`), and adversarial security vectors.
  - Reproducible benchmark harness & first baseline report (W1–W5, W7–W10, [BENCHMARKS.md](BENCHMARKS.md)).
- **Explicitly deferred out of M1:** ORM, SQLite/PostgreSQL drivers, auth/sessions/CSRF framework, WebSockets/SSE, Model C component library, JS interactivity runtime, WebAssembly, native TLS, distributed queues, multi-threaded handlers.

## Milestone 2 — Developer Experience & Production Hardening

- **Dependencies:** M1 verified & benchmarked; `ADR-009` / `ADR-010` finalized.
- **Scope:**
  - `aurora new`, `aurora dev` (file watch + rebuild/restart + optional dev-only live reload), `aurora check`, `aurora build --embed-assets`.
  - Compiled `.aurora.html` template tooling (layouts, partials, `@if`, `@for`, incremental template cache).
  - Multi-process prefork (`SO_REUSEPORT`) + worker supervision + `/healthz` & `/readyz`.
  - Structured access logging & basic metrics counters.
  - Pre-compressed `.br`/`.gz` asset negotiation + HTTP `Range` requests.
  - Bounded `JsonReader` + form-urlencoded (`POST`) parsing.
  - Continuous fuzzing harness (HTTP parser, path resolver, JSON, template escaping) + 30-min soak test.
  - First round of **measured** bottleneck optimizations ([PERFORMANCE.md](PERFORMANCE.md)).

## Milestone 3 — Full-Stack Essentials (Model B Complete)

- **Dependencies:** M2 green; `ADR-008` approved. Separate `arthac` improvements (`C-01`, `C-04`, `C-05`, `C-07`) helpful if available.
- **Scope:**
  - `aurora.data.sqlite` (`libsqlite3`, WAL, parameterized bindings) and `aurora.data.pg` (`libpq`, non-blocking `epoll` integration, TLS).
  - Connection pooling + ordered SQL migrations with checksums & locking.
  - `aurora.security`: CSPRNG session store, Argon2id password hashing adapter, secure cookies, CSRF protection, `Origin`/`Fetch-Metadata` checks, optional rate-limiting hook, `multipart/form-data` uploads with hard caps.
  - Reference full-stack example app (auth + DB + templates + standard CSS/JS).

## Milestone 4 — Pure Artha UI (Model C) & Realtime

- **Dependencies:** M3 green; `ADR-005` / `ADR-006` approved. (`arthac` `C-02` `FnPtr` & `C-06` `interface` improve ergonomics significantly.)
- **Scope:**
  - Streaming `HtmlWriter` reusable component library (forms, tables, cards, layouts, navigation, validation error display).
  - Optional tiny progressive-enhancement JS runtime (`data-aurora-*` partial swaps, inline validation, dialogs/tabs — zero JS still default!).
  - `aurora.realtime`: Server-Sent Events (`SSE`) and RFC 6455 WebSockets with size limits, heartbeats, and backpressure.
  - Full Model C example app built in Artha with minimal/zero hand-written JS.

## Milestone 5 — Scale, Ecosystem & Future Extensions (`DEFERRED`)

- **Dependencies:** Real production usage + separate `arthac` milestones.
- **Candidates (prioritized strictly by evidence/demand):**
  - Native ergonomic routing/middleware API once `arthac` ships `FnPtr` (`C-02`), `interface` (`C-06`), `try` (`C-07`), and `comptime` (`C-09`).
  - Native TLS option (separate TLS ADR) alongside reverse-proxy mode.
  - `io_uring` backend or multi-threaded workers (once `arthac` ships `Send`/`Sync` + atomic `str`, `C-08`).
  - Cross-platform OS support (`kqueue` on macOS, IOCP on Windows — requires `arthac` targets).
  - Optional typed SQL query helpers / codegen.
  - Experimental Artha-to-WebAssembly Model C widgets (requires `arthac` `C-13`).
  - Package/plugin ecosystem conventions once Artha's official package manager exists.

## Milestone 6 — Flagship Features: AOT, Contracts, Shield, Live, Fusion (`PROPOSED`, unratified)

- **Status:** Stage-0 audit only, done against repo state and `arthac 0.2.0` (`foundation/v0.3`, `e329766`) on 2026-12-27. **No ADRs for this milestone exist yet; nothing below is approved.** Per `AGENTS.md` §1/§6, implementation does not begin until the owner ratifies dedicated ADRs for each sub-feature, the same way `ADR-001`–`ADR-012` were ratified for M1.
- **Dependencies:** M1–M5 complete and benchmarked (the five features are additive capabilities on top of a finished foundation, not a replacement for it).
- **Audit findings (Stage 0):**
  - M1A–1F foundation is real and green: `make test-unit`, `make PROFILE=dev test-integration`, and `make test-native` (ASan/UBSan) all pass as of this audit; baseline perf is recorded in `benchmarks/results/latest.jsonl` (e.g. `/plaintext` ~14.6k rps / p99 ~3.3ms vs Python stdlib threading baseline ~2.6k rps / p99 ~16ms, single core, dev machine — not yet a hardware-pinned multi-trial run per `BENCHMARKS.md` §1).
  - `arthac 0.2.0` is still missing, per `COMPILER.md` §2: `FnPtr`/closures, `interface`, `Map[K,V]`/`Set[T]`, `comptime`/reflection, resource embedding, incremental compilation, and any non-Linux target. These are hard blockers, not Aurora-side gaps.
  - **Aurora AOT:** route-table generation, duplicate-route detection, and template precompilation are achievable today in `src/cli/aurora.py` build tooling (same approach as the existing `.aurora.html` template compiler) — no compiler change required for most of the required-capabilities list. Asset embedding into the executable and true dead-code elimination of generated components would need `comptime`/`include_bytes`-equivalent support upstream; until then, embedding stays `DEFERRED` and dead-code elimination is best-effort at the Python build-tool level.
  - **Aurora Contracts:** the "generate typed clients/TS/JSON-Schema from Artha types" core requires either (a) a Python-side static parser of Artha struct/route declarations (fragile, duplicates the compiler's own parser — same class of risk flagged in `ADR-004` for templates) or (b) upstream `arthac` reflection/metadata-export support. Recommend proposing a general-purpose `arthac --emit-schema`-style capability upstream (per `AGENTS.md` §3: general-purpose, not Aurora-specific) rather than hand-rolling a second Artha parser in Python.
  - **Aurora Shield:** request/connection/memory limits and context-aware escaping already exist in `aurora.web`/`aurora.security` (M1). Filesystem/network/process sandboxing needs real OS enforcement (e.g. Linux `landlock`/`seccomp`), which is implementable as a narrow, audited `native/` adapter — same pattern as `aurora_sys.c` — but is new native surface area and needs its own ADR + audit before any `aurora audit` command can honestly claim enforcement rather than config-only checkbox.
  - **Aurora Live:** typed event handlers without `FnPtr`/closures can reuse the Route-ID `match(...)` dispatch pattern already ratified for routing (`ADR-003`) — technically feasible now, no new compiler capability required for a first version.
  - **Aurora Fusion:** the desktop WebView bridge is the one item that conflicts with an existing, explicit rule: `AGENTS.md` §1 says Aurora "must not import, wrap, or depend on graphics libraries" to stay independent of ArthaGFX. A system WebView (e.g. `webkit2gtk`) is not ArthaGFX, but it is Aurora's first native GUI/windowing dependency, and the flagship brief explicitly asks for native windows, menus, dialogs, icons, and clipboard integration. **This needs an explicit owner decision**, not an assumption either way, before any Fusion ADR is drafted: is a narrow, audited system-WebView dependency for desktop builds consistent with "independent of ArthaGFX," or does it require amending that rule first?
- **Recommended dependency order if/when ratified** (matches the flagship brief's Stage 1–7, remapped onto this roadmap's milestones): Shield's resource/limit primitives first (already partly done in M1–M2), then Contracts (needed by AOT and Live for validated metadata), then AOT (consumes Contracts metadata), then Live (consumes Contracts-validated interfaces), then Fusion last (reuses Live's rendering and Shield's policies, and carries the one open architectural question above).
- **Explicitly not done by this audit:** no new ADRs drafted, no code for any of the five features written, no docs (`AOT.md`, `CONTRACTS.md`, `SHIELD.md`, `LIVE.md`, `FUSION.md`) created. Those are implementation-phase deliverables, not audit deliverables.
