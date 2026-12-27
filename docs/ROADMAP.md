# Project Aurora Roadmap (`ROADMAP.md`)

**Status:** `PROPOSED` (all milestones are dependency-ordered; **no implementation begins until the owner approves the architecture and ADRs in [DECISIONS.md](DECISIONS.md)**).

```mermaid
flowchart LR
    M0["M0: Architecture & ADRs (current)"] --> M1["M1: Core HTTP Foundation"]
    M1 --> M2["M2: Dev Experience & Security Essentials"]
    M2 --> M3["M3: Data, Auth & Full-Stack B"]
    M3 --> M4["M4: Pure Artha UI (Model C) & Realtime"]
    M4 --> M5["M5: Scale, Ecosystem & Future WASM"]
```

## Milestone 0 — Architecture, Phase 0 Audit & ADR Approval *(Current Phase)*

- **Deliverables:** `README.md`, `AGENTS.md`, `docs/ARCHITECTURE.md` through `docs/ROADMAP.md`, read-only Phase 0 audit of `arthac 0.2.0`.
- **Gate to exit M0:** Project owner explicitly approves (or revises) `ADR-001` through `ADR-012` in [DECISIONS.md](DECISIONS.md).
- **Status:** Docs drafted; **awaiting owner approval**.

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
