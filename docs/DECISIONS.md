# Architectural Decision Records (`DECISIONS.md`)

**Status:** All 12 decisions below were **ratified by the project owner on 2026-12-27** to unblock Milestone 1A–1F implementation. See [COMPILER.md](COMPILER.md) for the re-audit against `arthac` `foundation/v0.3` (`e329766`) and [DEPS.md](../DEPS.md) for pinned native dependencies.

---

- **Status:** `RATIFIED` (`libllhttp 9.3.1` selected — 2026-12-27)
- **Context:** HTTP/1.1 parsing is notoriously subtle (request smuggling, Transfer-Encoding/Content-Length conflicts, obs-fold headers, pipelining, malformed chunk sizes, slowloris). Principle 7 forbids reinventing HTTP parsing where mature implementations exist. Meanwhile `arthac 0.2.0` has no `-l`/`-L` CLI linker flags (workaround: `--emit-obj` + external `clang`/`mold`).
- **Options:**
  1. **Wrap a mature C HTTP/1.1 parser (`llhttp` or `picohttpparser`) via `extern "C"`:** Battle-tested against RFC 9112 smuggling edge cases, zero-copy offset parsing (fits MVS Option B!), minimal footprint (`picohttpparser` is ~2 files; `llhttp` is a compiled FSM from Node.js).
  2. **Pure Artha HTTP/1.1 parser:** 100% Artha, zero C dep, no extra link step — **but** violates Principle 7 and carries high security/smuggling risk and maintenance cost.
  3. **Wrap a full Rust/C HTTP server library (e.g., `hyper`, `libmicrohttpd`, `h2o`):** Mature HTTP/1.1+2+TLS out of the box — **but** pulls a heavy foreign runtime/event loop, complicates MVS ownership, obscures Aurora's Artha-first identity, and adds binary/build overhead.
- **Recommendation:** **Option 1 — `llhttp` (or `picohttpparser` if strictly simpler for M1, evaluating `llhttp` for full RFC 9112 state-machine coverage)** behind a thin `unsafe:` adapter in `aurora.web`, keeping HTTP framing, routing, responses, and lifecycle in Artha. Keep HTTP/2 & HTTP/3 behind a reverse proxy in production initially (see [DEPLOYMENT.md](DEPLOYMENT.md)).
- **Trade-offs:**
  - Option 1 requires linking a small C object/staticlib (Aurora CLI invokes `arthac --emit-obj` + `clang` until `arthac` adds `-l`/`-L` flags).
  - `llhttp` uses callbacks — and `arthac 0.2.0` lacks `FnPtr`! With `llhttp` we either provide `#[no_mangle] extern "C"` callback trampolines (which *do* work in `arthac 0.2.0`!) or prefer `picohttpparser`'s pure non-callback pull API (`phr_parse_request` returning header `(name_ptr, name_len, value_ptr, value_len)` spans!). That makes **`picohttpparser`** notably cleaner under `arthac 0.2.0`, provided Aurora enforces strict RFC 9112 semantic validation (`Content-Length` vs `Transfer-Encoding` rejection, duplicate `Host`, token/VCHAR rules) on top of it and fuzzes it!
- **Consequences:** All HTTP parsing edge cases are isolated in one small, fuzz-tested boundary. No custom parser exploits.
- **Evidence needed before approval:** Side-by-side audit of `llhttp` vs `picohttpparser` RFC 9112 smuggling suite + license check (both MIT).

---

- **Status:** `RATIFIED` (2026-12-27) — single-threaded `epoll` event loop first; multi-worker after ownership/isolation/shutdown verified
- **Context:** `arthac 0.2.0` has **no** threads, **no** `std.sync`/atomics, **no** `Send`/`Sync`, **no** `async`/`await`, and `str` uses **non-atomic** reference counting ("Strings are single-threaded"). `artha.net` is currently blocking-only.
- **Options:**
  1. **Single-threaded non-blocking event loop (`epoll` on Linux) + optional multi-process prefork (`SO_REUSEPORT`):** Zero data races with `arthac`'s single-threaded `str`, bounded connection slots, deterministic per-connection state machines, trivial graceful shutdown, scales across CPU cores via worker processes (classic Nginx/Unicorn/Gunicorn model).
  2. **Thread-per-connection (blocking sockets + `pthread`):** Simplest handler logic — **but** completely unsafe in `arthac 0.2.0` due to non-atomic `str` RC and lack of `Send`/`Sync`, plus poor memory/C10K scaling.
  3. **M:N work-stealing async runtime (Go/Tokio style):** Maximum concurrency ergonomics for blocking handlers — **but** massively complex, requires language-level `async`/`await`, `FnPtr`/closures, atomics, `Send`/`Sync`, and violates Principle 6 right now.
  4. **Hybrid: single-threaded `epoll` event loop per worker process for M1, designed to allow future thread-pool / `io_uring` backend once `arthac` ships `Send`/`Sync` + atomic `str`:** Same public handler contract (`Request -> Response`).
- **Recommendation:** **Option 1 (framed as Option 4 migration path)** — non-blocking `epoll` event loop per process with `SO_REUSEPORT` prefork workers when multi-core scaling is needed. Explicitly reject blocking inside event-loop handlers.
- **Trade-offs:** Long-running/blocking DB or CPU work inside a single-threaded event loop stalls other connections on that worker until async/non-blocking DB or worker threads exist (mitigated by prefork workers and documented clearly in [SERVER.md](SERVER.md)).
- **Consequences:** Immediate M1 safety with zero compiler changes; clean multi-core scaling via OS processes; clean future upgrade path to `io_uring` or multi-threaded workers.

---

- **Status:** `RATIFIED` (2026-12-27) — Route-ID dispatch pre-`FnPtr`, hidden behind clean public API
- **Context:** `arthac 0.2.0` has **no** function pointers (`FnPtr`), **no** closures/lambdas, **no** `interface` dispatch, and **no** `Map[K, V]` yet. Developers still expect ergonomic routing (`GET /users/:id` → handler).
- **Options:**
  1. **Compile-time / explicit `match` dispatch (M1) evolving into radix-tree route table with `FnPtr` (post-compiler support):** Zero indirect-call overhead in M1, works on `arthac 0.2.0` *today*, clean static exhaustiveness. Aurora CLI can optionally generate the dispatch function from route declarations (or developer writes a tiny `dispatch(req)` function).
  2. **Integer Route-ID registry (`RouteTable` maps method+path → `u32` route ID, handler dispatched via `match(route_id)`):** Lets routing (static prefix/radix tree, param extraction, `404`/`405` + `Allow` header) live cleanly inside `aurora.web` with **zero `FnPtr` requirement**! Works cleanly in `arthac 0.2.0` today!
  3. **External C trampoline table (`#[no_mangle] extern "C"` handlers stored as raw `*const u8` in C):** Bypasses `arthac`'s type system using `unsafe` — fragile, violates type safety and ergonomics.
  4. **Wait for `arthac` `FnPtr` + `comptime`:** Blocks M1 indefinitely.
- **Recommendation:** **Option 2 (Route-ID radix/segment router + `match(route_id)` dispatch)** for M1, with a clean path to register `FnPtr` handlers directly (Option 1/ergonomic `app.get(...)`) once `arthac` adds function pointers and/or compile-time code generation (see [COMPILER.md](COMPILER.md)).
- **Trade-offs:** Slightly more boilerplate in M1 (register route -> handle `route_id` in `match`) than Flask/Express decorators, but 100% statically typed, zero `unsafe`, fast, and gives real `404`/`405` + path-parameter extraction immediately.
- **Consequences:** Routing semantics (precedence, trailing slash, HEAD fallback, percent-decoding, param extraction) are finalized once and reused unchanged when `FnPtr` arrives.

---

- **Status:** `RATIFIED` (2026-12-27) — build-time compiled templates with context-aware escaping
- **Context:** Model B needs server-side HTML templates that stay readable for HTML authors, escape by default (XSS prevention), and compile fast. `arthac 0.2.0` lacks `comptime`, standalone string interpolation, and `Map[K, V]`.
- **Options:**
  1. **Compiled-to-Artha template files (`.aurora.html` → generated Artha source in build dir, compiled by `arthac`):** Native speed, zero runtime template parser overhead, static type checking of template expressions, auto-escaping injected at codegen time, works with `arthac 0.2.0` today via `aurora build`/`aurora dev`.
  2. **Runtime-interpreted template engine (Jinja2/Mustache-style AST/bytecode in Artha):** Instant reload without recompiling — **but** slower runtime, requires dynamic `Value` boxing (weak typing, extra allocations), misses compile-time variable/type errors.
  3. **Pure HTML files with lightweight placeholder substitution (M1 fallback) before full compiled templates:** Minimal initial tooling, easy to inspect.
  4. **Wait for `arthac` `comptime` macros:** Delays M1; `comptime` alone still benefits from a clean template grammar designed now.
- **Recommendation:** **Option 1 (compile-time transpiled `.html` templates → typed Artha functions writing to `HtmlWriter`)** as the target design, with a tiny minimal subset in M1 (layouts/partials, `{{ expr }}` auto-escaped text, `{{{ raw }}}` explicit opt-in unsafe HTML, basic `if`/`for` blocks).
- **Trade-offs:** Adds a small template-to-Artha build step (cacheable per file mtime/hash; decoupled from `arthac` internals). Eventually could move into general-purpose `arthac` compile-time codegen if/when `arthac` adds it.
- **Consequences:** Zero runtime template parsing, zero dynamic `Value` boxing, strong XSS defaults, static type safety for Model B.

---

- **Status:** `RATIFIED` (2026-12-27) — streaming `HtmlWriter` components, no mandatory VDOM
- **Context:** Developers must be able to build complete web interfaces in Artha alone, generating standard HTML/CSS (and minimal browser JS when needed) without sacrificing composability or locking out Model A/B.
- **Options:**
  1. **Immediate-mode streaming `HtmlWriter` functions (zero virtual DOM):** Each component is a plain Artha function taking typed props and writing escaped HTML directly into a buffered `HtmlWriter` (`u8[]`). Minimal allocations, trivial MVS compatibility (no stored views, no owning-element trees!), fast SSR.
  2. **Retained Virtual DOM tree (`VNode[]` heap tree diffed per render):** Familiar React-like mental model — **but** requires owning-element recursive trees (`Drop`-element `Vec`/`enum` recursion), heavy heap churn on server SSR, poor fit with `arthac 0.2.0` (no recursive `Drop` arrays/vecs).
  3. **HTML-string concatenation components:** Easy to read — **but** massive allocation overhead and easy to introduce XSS bugs when raw strings mix with user data.
- **Recommendation:** **Option 1 — Streaming `HtmlWriter` components** (typed props + children callback/slot pattern, scoped CSS class helper optional later).
- **Trade-offs:** No server-side VDOM diffing (server renders fresh HTML streams fast; partial updates target HTML fragments over HTTP/SSE instead of JSON VDOM diffs).
- **Consequences:** Works smoothly with Artha MVS (`inout HtmlWriter w`), single contiguous output buffer, zero GC/VDOM overhead, shared escape engine with Model B templates.

---

- **Status:** `RATIFIED` (2026-12-27) — zero mandatory JS, optional progressive interactivity
- **Context:** Model B and Model C apps need optional interactivity (form validation, partial DOM updates, dialogs, tabs, live counters) without forcing a giant JS SPA toolchain or requiring Artha-to-WASM right away.
- **Options:**
  1. **Zero JS by default + optional tiny Aurora progressive-enhancement runtime (~few KB standard JS) using declarative `data-aurora-*` attributes (HTMX/Turbo-style HTML-over-the-wire partial swaps + lightweight client actions):** Works identically in Models A, B, and C; server stays source of truth; degrades gracefully; users can still bring arbitrary vanilla JS/TS/React/Svelte for rich client islands.
  2. **Mandatory full SPA runtime / client-side JS state framework:** Poor fit for simple Python-like apps; adds heavy JS build pipeline and hydration complexity.
  3. **Immediate Artha-to-WASM client compilation:** Blocked — `arthac 0.2.0` targets `x86_64-unknown-linux-gnu` only (no `wasm32` target/ABI/DOM bindings).
- **Recommendation:** **Option 1** — zero JS sent when a page doesn't need it; opt-in tiny Aurora JS script for progressive HTML fragments/events; keep `wasm32` compilation strictly `DEFERRED` as a future Model C extension.
- **Trade-offs:** Ultra-interactive apps (e.g., canvas editors, offline-first collaborative docs) still use standard JS/TS islands (first-class under Principle 2!).
- **Consequences:** Small payloads, instant first paint, clean CSP compliance (no `eval`/inline script requirements).

---

- **Status:** `RATIFIED` (2026-12-27) — bounded pooled buffers + validated `(off, len)` spans
- **Context:** Under Artha MVS (`ADR-006` Option B), non-escaping views (`Slice[T]`, `MutSlice[T]`, `Str`) **cannot be stored in structs, enums, or heap containers** (`E0410`). Also `str` is single-threaded refcounted and `Vec[T]`/`T[]` only drop `Copy` elements safely.
- **Options:**
  1. **Per-connection / per-request contiguous byte buffers (`u8[]`) + `Span { u32 off, u32 len }` offset handles in `Request`:** Zero per-header heap allocations, zero `E0410` conflicts, bounded max buffer size (prevents DoS memory growth!), buffers cleared & reused across keep-alive requests, safe temporary `Slice[u8]` projections created strictly inside handler scope.
  2. **Heap-allocate an owned `str` for every header, method, path, query key/value, and cookie:** Ergonomic — **but** dozens of `malloc`/`free` calls per request, high latency & allocator contention, and `str` lacks `Drop`-element arrays (`Header[]` fails!).
  3. **Custom slab/arena allocator inside `unsafe:`:** Potentially fastest — **but** adds complexity and unsafe surface prematurely before profiling justifies it (violates Principle 6).
- **Recommendation:** **Option 1 — Pooled/reusable `u8[]` connection buffers + integer `(off, len)` spans** with explicit hard caps (`max_header_bytes`, `max_body_bytes`, `max_headers`). Expose safe helper methods taking `Request` and returning temporary `Slice[u8]` views within the handler call.
- **Trade-offs:** Slightly less convenient than `req.headers["Host"]` until `str` + `Map` + `Slice` ergonomics mature, **but** dramatically faster, bounded memory, and 100% safe under `arthac 0.2.0`!
- **Consequences:** Predictable RSS under load, zero per-request GC/fragmentation, easy DoS memory bounding.

---

- **Status:** `RATIFIED / DEFERRED` (2026-12-27) — SQL-first native libraries, deferred until HTTP foundation is verified
- **Context:** Principle 7 forbids reinventing database engines. Apps will need SQLite (zero-config local/embedded apps) and PostgreSQL (production multi-node apps). `arthac 0.2.0` has no `interface`, no `Map[K, V]`, no `try`, and no `-l` CLI link flags.
- **Options:**
  1. **Thin, explicit parameterized-query driver layer (`aurora.data.sqlite` over `libsqlite3`, `aurora.data.pg` over `libpq`) + explicit SQL migrations, zero ORM in M1/M2:** Predictable performance, zero hidden N+1 queries, guaranteed parameterized bindings (SQLi defense), direct use of mature C client libraries.
  2. **Full ActiveRecord/ORM right away:** Heavy reflection/codegen surface, obscures SQL, blocked by missing `interface`/`Map`/`comptime`/`Drop`-element collections.
  3. **Custom pure-Artha SQLite/Postgres wire protocol:** Violates Principle 7 and multiplies security/bug surface.
- **Recommendation:** **Option 1** — SQL-first parameterized API wrapping `libsqlite3` and `libpq` via thin `unsafe:` FFI modules, with optional typed row-mapping codegen later. Keep all DB work `DEFERRED` until after M1.
- **Trade-offs:** Developers write SQL explicitly in early milestones (many performance-focused teams prefer this!). Higher-level query builder can sit cleanly *on top* later.
- **Consequences:** Strong SQL-injection immunity by API design; mature ACID engines reused.

---

- **Status:** `RATIFIED` (2026-12-27) — convention-based projects, optional config, lightweight CLI
- **Context:** Aurora needs zero-config static serving (`aurora dev`), single-command full-stack builds, external C library linking (workaround for missing `arthac -l/-L`), template transpilation, and reproducible builds. `arthac` has no package manager or `artha.toml` yet.
- **Options:**
  1. **Minimal declarative `aurora.toml` (only needed when overriding defaults; Model A needs zero config) + thin `aurora` CLI orchestrating `arthac --emit-obj`, C shim compilation, template codegen, asset hashing, and `clang`/`mold` linking:** Self-contained, transparent, zero magic, avoids touching `arthac`.
  2. **Artha-script build files (`build.artha`):** Flexible — **but** circular bootstrap problem (requires compiling build script before building app) and weaker static tooling.
  3. **Wait for an official Artha package manager:** Indefinitely blocks Model A/B/C usability.
- **Recommendation:** **Option 1** — convention-over-configuration (`public/`, `templates/`, `src/main.artha`) with optional `aurora.toml` for overrides (port, host, limits, TLS/proxy hints, C deps, embed flag). Keep `aurora.toml` strictly small and versioned (`schema = 1`).
- **Trade-offs:** Aurora CLI must be written in either Artha (preferred long-term, Principle 1) or a tiny bootstrap host tool until `arthac` gains filesystem directory traversal, subprocess exec, and file-watch APIs (`inotify`).
- **Consequences:** Clear, reproducible builds across dev and CI without waiting on an Artha package manager.

---

- **Status:** `RATIFIED` (2026-12-27) — external assets default, optional executable embedding
- **Context:** Web apps deploy either as a single binary + external static folder, a single self-contained binary with embedded assets, or a container behind a TLS-terminating reverse proxy. `arthac 0.2.0` has no resource embedding (`include_bytes!`).
- **Options:**
  1. **Default: Native binary + external `public/` directory (zero-copy `sendfile`/mmap-friendly, easy CDN offload); Optional: Link-time embedded assets (object file generated via `objcopy`/`ld -r -b binary` or generated C `const uint8_t[]` table linked by `clang`/`mold`):** Supports both deployment styles with zero `arthac` changes!
  2. **Embedded assets mandatory in every binary:** Bloats binaries for media-heavy sites and breaks fast static asset updates/CDN sync.
  3. **External-only assets:** Prevents single-binary appliance deployments.
- **Recommendation:** **Option 1** — external `public/` directory by default, opt-in `--embed-assets` flag in `aurora build` via standard ELF `.rodata` asset object linking. Recommend TLS/HTTP2 termination at a battle-tested reverse proxy (`Caddy`/`Nginx`/`Envoy`) for initial production deployments (see [DEPLOYMENT.md](DEPLOYMENT.md)).
- **Trade-offs:** Embedded assets increase compile/link time and RSS/binary size for large media; `--embed-assets` should warn on large thresholds.
- **Consequences:** Single-binary distribution works cleanly without compiler hacks; CDN/proxy serving stays first-class.

---

- **Status:** `RATIFIED` (2026-12-27) — strict general-purpose compiler boundary
- **Context:** Principle 1 keeps Aurora Artha-first; Principle 9 and compiler rules forbid Aurora-specific hacks inside `arthac`.
- **Options:**
  1. **Strict external boundary:** `arthac` remains a general-purpose compiler. Aurora calls `arthac` only via documented CLI/ABI interfaces (`--emit-obj`, `--opt=...`, `--verify-ir`, `--timings-json`). Missing compiler features are proposed generically in [COMPILER.md](COMPILER.md) with ecosystem justification.
  2. **Add Aurora-specific pragmas/built-ins directly into `arthac`:** Shortcuts routes/templates — **but** pollutes the compiler, couples release cycles, and hurts freestanding/non-web Artha users.
- **Recommendation:** **Option 1** — zero Aurora-specific code in `arthac`.
- **Trade-offs:** Early milestones live with minor workarounds (Route-ID `match`, external template codegen, `--emit-obj` linking).
- **Consequences:** Healthy separation of concerns; every compiler improvement (e.g., `FnPtr`, `-l`/`-L`, `Map`, `interface`, build caching, `comptime`) benefits games, CLIs, and systems Artha too.

---

- **Status:** `RATIFIED` (2026-12-27) — reproducible and equivalent benchmark contract
- **Context:** Principle 9 forbids unverified performance claims. Comparisons across web frameworks are famously easy to skew (HTTP keep-alive vs close, debug vs release, logging on vs off, different JSON escaping, missing timeouts, single-core vs multi-core, unchecked UB parsers).
- **Options:**
  1. **Strict apples-to-apples benchmark contract ([BENCHMARKS.md](BENCHMARKS.md)):** Identical HTTP semantics, identical security checks (header limits, path traversal check, HTML escaping, valid JSON), fixed core count & CPU governor pinning, warmup runs, repeated trials, mandatory reporting of throughput, p50/p95/p99 latency, CPU%, peak RSS, error count, cold startup, compile time, and exact toolchain/OS/kernel versions.
  2. **Ad-hoc single-run `wrk` headline numbers:** Easy to run — **but** statistically noisy, irreproducible, and misleading.
- **Recommendation:** **Option 1** — automated reproducible harness with checked output parity (SHA-256 / exact status & header checks) and mandatory dual disclosure of configuration and caveats (matching `arthac`'s own ADR-015 honesty standard).
- **Trade-offs:** More setup effort upfront before publishing numbers.
- **Consequences:** Credible, falsifiable performance engineering; regressions caught early.

---

## Summary Approval Table

| ADR | Topic | Decision | Status |
|---|---|---|---|
| ADR-001 | HTTP parser dep | `libllhttp 9.3.1` (MIT, strict RFC 9112, pull-style `native/aurora_http.c` adapter + fuzzing) | `RATIFIED` |
| ADR-002 | Concurrency | Single-threaded `epoll` event loop initially; multi-worker after verification | `RATIFIED` |
| ADR-003 | Routing | Route-ID dispatch (`match(route_id)`) pre-`FnPtr`, API-independent | `RATIFIED` |
| ADR-004 | Templates | Build-time compiled `.aurora.html` → typed Artha `HtmlWriter` fns with context-aware escaping | `RATIFIED` |
| ADR-005 | Pure Artha UI | Streaming `HtmlWriter` components (no mandatory VDOM) | `RATIFIED` |
| ADR-006 | Interactivity | Zero mandatory JS, optional progressive interactivity | `RATIFIED` |
| ADR-007 | Request memory | Bounded pooled `u8[]` buffers + validated `(off, len)` spans | `RATIFIED` |
| ADR-008 | Database | SQL-first native libraries (`libsqlite3`/`libpq`), deferred post-M1 | `RATIFIED / DEFERRED` |
| ADR-009 | Config & build | Convention-based projects, optional `aurora.toml`, lightweight CLI | `RATIFIED` |
| ADR-010 | Deployment | External `public/` default + optional `--embed-assets` | `RATIFIED` |
| ADR-011 | Compiler boundary | Strict general-purpose `arthac` boundary, zero web hacks | `RATIFIED` |
| ADR-012 | Benchmarks | Reproducible and equivalent benchmark configurations | `RATIFIED` |
| ADR-013 | Aurora AOT | Build-time static/dynamic/interactive classification, route-table & template codegen, deterministic cache, optional `.rodata` embedding ([AOT.md](AOT.md)) | `RATIFIED` (2026-12-28) |
| ADR-014 | Aurora Contracts | Explicit public contract DTOs (`contracts/*.contracts.toml`) + functional runtime validation codegen until upstream `arthac --emit-schema` (`C-18`) ([CONTRACTS.md](CONTRACTS.md)) | `RATIFIED` (2026-12-28) |
| ADR-015 | Aurora Shield | Three-layer enforcement (build-time, runtime limits, Linux Landlock/seccomp/`rlimit`/env scrub adapter, fail-closed) + honest `aurora audit` ([SHIELD.md](SHIELD.md)) | `RATIFIED` (2026-12-28) |
| ADR-016 | Aurora Live | Action-ID `match(...)` dispatch + explicit state ownership contracts + CSRF/session/seq-guarded minimal CSP-clean runtime ([LIVE.md](LIVE.md)) | `RATIFIED` (2026-12-28) |
| ADR-017 | Aurora Fusion | Opt-in Linux `webkit2gtk-4.1`/`gtk+-3.0` desktop shell with typed IPC bridge — Aurora Web MUST contain zero GTK/WebKit/ArthaGFX linkage ([FUSION.md](FUSION.md)) | `RATIFIED` (2026-12-28) |
| ADR-018 | Aurora Replay | Opt-in HTTP-boundary record of redacted request/response metadata into a checksummed, non-executable bundle; trusted local sequential replay in an isolated network namespace with MATCHED/DIVERGED/INCONCLUSIVE results; `aurora replay inspect` and `aurora test --from-replay` ([REPLAY.md](REPLAY.md)) | `RATIFIED` (2026-12-29) |
| ADR-019 | Aurora Replay Phase 2 | Portable reproduction: `aurora doctor` static diagnostics, environment snapshots, supervised resource/event timelines, standalone report, offline reproduction packages, constrained replay, regression verdicts with explicit assertions ([REPLAY.md](REPLAY.md) §12) | `PROPOSED` (not yet ratified by owner) |
| ADR-020 | Aurora Replay Phase 3 — End-user bug reports | Opt-in, user-initiated recording in Aurora Fusion with bounded diagnostics, application-window screenshots, reviewable export as a single checksummed `AURBUG1` container, no uploads ([REPLAY.md](REPLAY.md) §13) | `RATIFIED` (2026-12-29, owner decisions recorded below) |

---

## Flagship Feature ADRs (`RATIFIED` — 2026-12-28)

### ADR-013 — Aurora AOT Build-Time Optimization
- **Status:** `RATIFIED` (2026-12-28, subject to semantic-equivalence verification and disabling unsafe minification transforms).
- **Decision:** Keep ahead-of-time optimization (route-table generation, duplicate/shadow detection, template compilation, `STATIC`/`DYNAMIC`/`INTERACTIVE` classification, conservative semantic-preserving asset optimization, SHA-256 build caching, optional C `.rodata` embedding, optimization reporting) inside external Aurora build tooling (`src/cli/aot.py`) without modifying `arthac`. Never pre-render auth/session/request-dependent content. Default conservatively to `DYNAMIC`.

### ADR-014 — Aurora Contracts Full-Stack Validation
- **Status:** `RATIFIED` (2026-12-28, subject to functional generated runtime validators compiled & tested in Artha).
- **Decision:** Avoid hand-rolling a fragile duplicate Artha parser in Python. Define explicit public DTO contracts (`contracts/*.contracts.toml`) as the build-time schema source until upstream `arthac` ships general-purpose `--emit-schema` (`C-18`). Validate templates, props, route params, and response DTOs (forbidding automatic secret-field leakage), and deterministically emit JSON Schema 2020-12, OpenAPI 3.1.0, TypeScript definitions/clients, and functional `arthac 0.2.0` `JsonWriter`/request-body validators.

### ADR-015 — Aurora Shield Multi-Layer Security Enforcement
- **Status:** `RATIFIED` (2026-12-28, subject to full process-creation syscall coverage, explicit port-vs-hostname distinction, in-worker negative tests, and fail-closed enforcement).
- **Decision:** Enforce declared `[permissions]` and `[limits]` across three explicitly distinguished layers: build-time checks (`aurora audit`), framework runtime limits (`libllhttp` + `openat`/`O_NOFOLLOW` + timeouts + `503`), and Linux OS isolation (`native/aurora_shield.c`: Landlock LSM, seccomp-bpf blocking `execve`/`execveat`/`fork`/`vfork`/`clone`/`clone3` when `process = false`, `rlimit`, env allowlist scrub). Fail closed whenever required enforcement cannot be applied. Refuse to advertise DNS hostname filtering as kernel-enforced when only TCP port rules are available.

### ADR-016 — Aurora Live Progressive Interactivity
- **Status:** `RATIFIED` (2026-12-28, subject to explicit state ownership contracts with zero variable-name heuristics and verified server-side CSRF/session/auth/stale-seq enforcement).
- **Decision:** Model interactive components with ordinary Artha functions and static integer Action-ID `match(...)` dispatch (no closures, decorators, or `FnPtr` required). Require explicit structured state-ownership contracts (`scope`, `visibility`, `mutability`, `requires_auth`), CSPRNG sessions, constant-time CSRF tokens, `Origin` checks, monotonic sequence guards, and zero JS on static pages. Ship a minimal CSP-clean runtime (`src/live/aurora-live.js`, < 4 KiB raw) with no VDOM.

### ADR-017 — Aurora Fusion Desktop WebView Dependency
- **Status:** `RATIFIED` (2026-12-28, explicitly approved by project owner).
- **Owner decision (2026-12-29): loopback amendment REJECTED.** Aurora Fusion desktop apps must keep the zero-port architecture: no TCP listener, assets served only through the confined `aurora://` scheme, and capability-restricted typed IPC. The earlier "option A" was a separation of application logic from the platform host, not a localhost HTTP server. Web-only binaries (`--web`) remain HTTP/HTTPS and must contain zero GTK/WebKit linkage. Application logic is shared between transports; each transport is a separate adapter.
- **Decision:** GTK (`gtk+-3.0`) and WebKitGTK (`webkit2gtk-4.1`) dependencies are permitted **exclusively** for the optional Linux desktop target (`--desktop`). Aurora Web (`--web`) MUST contain zero GTK, WebKit, or ArthaGFX linkage (verified via `ldd`). Enforce strict exact-origin navigation allowlists (rejecting `userinfo@`, mismatched ports, popups, `file:`/`javascript:`/`data:`), disabled release devtools, hardened WebKit settings, Shield policy inheritance, and a payload-bounded typed IPC capability bridge (no shell execution, no unauthenticated local HTTP port).

### ADR-018 — Aurora Replay Record and Reproduce
- **Status:** `RATIFIED` (2026-12-29, by project owner, with amendments recorded below).
- **Decision:** Aurora Replay records HTTP requests and responses at the HTTP boundary, opt-in only, into a single replay bundle. Recording uses allowlist-based capture with schema-aware redaction, driven by explicit sensitive-field metadata from Aurora Contracts and Shield. Bodies (request and response) are excluded by default. Replay is performed by a trusted local runner, sequentially, in an isolated network namespace with isolated test storage and no production credentials. Replay blocks when that isolation cannot be established. Results are `MATCHED`, `DIVERGED` or `INCONCLUSIVE`; missing or redacted inputs are always reported explicitly.
- **Amendments (owner, 2026-12-29):**
  1. Initial scope is HTTP only. Replay runner is trusted and local. Bodies excluded by default. Controlled nondeterminism capture (clock observations only). Bounded 200-request ring with a separate total-byte limit. Automatic crash exports disabled by default.
  2. Allowlist capture and schema-aware redaction of headers, URLs, query parameters, bodies and configuration, using Contracts and Shield sensitive-field metadata.
  3. Never persist unredacted sensitive data, including in temporary files. Cryptographic secrets and security-sensitive random values are never captured.
  4. Bundles are untrusted input. They contain no executable code. SHA-256 detects corruption only and does not establish authenticity.
  5. Replay requires isolated storage, no production credentials, mocked or unreachable external services and enforced network restriction. Replay is blocked when these cannot be established.
  6. Sequential replay only. No claim of deterministic reproduction of concurrency, external dependencies or arbitrary application logic.
  7. MATCHED, DIVERGED and INCONCLUSIVE are distinct. Missing or redacted inputs are reported explicitly.
  8. `aurora replay inspect <bundle>` shows bundle contents and the redaction report before any sharing.
  9. `aurora test --from-replay <bundle>` generates a reproducible regression test.
  10. Overhead (recording, replay startup, bundle size, disabled-recorder cost) is measured and reported; no zero-overhead claim without evidence.
  11. Required test classes: round-trip, adversarial parsing, privacy, isolation, resource bounds and regression.

### ADR-019 — Aurora Replay Phase 2: Portable Reproduction and Environment Diagnostics

**Status:** `PROPOSED` — not ratified. Implemented in part; see [REPLAY.md](REPLAY.md) §12 for what is and is not implemented.

**Decision (proposed):**
- `aurora doctor` performs static checks only (ELF headers, `DT_NEEDED`, `ld.so` cache, `pkg-config` with usable-library verification). It never executes the application or any reporter-supplied file.
- Environment snapshots record only application identity, dependency checksums and provenance, and coarse hardware facts. Serials, unique hardware IDs, usernames, private paths and unrelated environment variables are refused by a validator at write and read time. Unobservable values are `UNKNOWN`, never guessed.
- Supervised timelines use `/proc` sampling. A memory trend is labelled `suspected growth; not a confirmed leak` unless proven otherwise.
- Reproduction packages are data only (`manifest.json` with SHA-256 corruption checks, no executable content). `aurora replay prepare` never runs anything.
- Constrained replay applies an address-space limit and CPU affinity inside the isolated namespace, verifies each limit was enforced, and fails closed otherwise. Fractional CPU quotas and host-wide settings are not changed.
- Verdicts: `FAILURE REPRODUCED` (5xx recorded and reproduced), `EXPECTED BEHAVIOUR VERIFIED` (only with explicit `--assert SEQ=STATUS`), `DIVERGED`, `INCONCLUSIVE`.

- Host-specific behaviour is isolated behind `src/cli/hostplat.py`. On hosts without a verified capability, every check degrades to `UNKNOWN` or `UNVERIFIED` and enforcement is refused (fail closed). Windows and macOS adapters are not implemented by this ADR.

**Deferred (recorded, not implemented):** `reproduce.artha` generation (Artha stdlib HTTP client not verified), Aurora Fusion native IPC events (needs a native design; ADR-017 scope), and desktop targets other than Linux.

**Owner decision required:** ratify, amend or reject this ADR. Until then, behaviour above is implementation status, not an accepted architecture.

### ADR-020 — Aurora Replay Phase 3: End-User Bug Reports

**Status:** `RATIFIED` (2026-12-29) with owner decisions below. Partially implemented; see [REPLAY.md](REPLAY.md) §13 for status.

**Owner decision (2026-12-29, amends the "no uploads" decision above):** the default is to save the report and show its location to the user, who sends it themselves. A developer may turn on automatic sending (`[replay] auto_send = true`) to a developer-chosen HTTPS URL. Requirements: HTTPS only; no credentials, tokens or cookies in the request; redirects refused; size-limited; the user is told when a report is sent; screenshots are included only when the user ticks "Include screenshots" in the note popup. GitHub issues cannot take the file directly without a token that must not ship in the app, so a GitHub issue needs a developer-run relay URL.

**Decisions (proposed):**
- **Opt-in and inactive by default.** `[replay] enabled` defaults to `false`. Recording starts only on an explicit user action (shortcut or menu) and never at launch.
- **Shortcuts are application-window only.** Keys are handled by the focused Aurora window. No global keyboard hooks. Conflicts within configuration are errors; conflicts with platform or desktop shortcuts are reported as `UNVERIFIED` unless checked.
- **Screenshots are the application's own window content.** Desktop capture is never used as a fallback. Screenshots are bounded by count, dimensions and total bytes, stored in a private directory (`0700`, files `0600`), and deleted on cancel or after export.
- **Sensitive-region exclusion fails closed.** Masking requires image processing that is not implemented. A configuration that declares sensitive regions while screenshots are enabled is refused until masking is implemented.
- **Physical format is a new container, `AURBUG1`.** The existing `AURREPL1` Replay bundle is unchanged and remains readable. The logical `bug-report.aurora` layout from the specification is kept, but the container's header serves as the manifest (per-entry SHA-256 and sizes) and the whole file has a SHA-256 trailer. Entries are restricted to an allowlist and reject path traversal, duplicates, and oversized content.
- **Descriptions are optional, bounded, and escaped.** Control characters are rejected, and report HTML is escaped and offline-only with a restrictive Content-Security-Policy.
- **No automatic upload.** `auto_upload = true` is refused.

**Owner decisions (ratified 2026-12-29):**
1. Replay supports both development and release builds. Recording is inactive by default and must be explicitly activated by the user. Developers may disable Replay entirely at build time.
2. Screenshots require explicit inclusion during report review. Capturing a screenshot does not authorize sharing it.
3. `AURBUG1` and `AURREPL1` will eventually be unified into one versioned Replay container. Backward compatibility is preserved, and format migration is not prioritized over end-user functionality.

**Deferred (recorded, not implemented in this ADR's first slice):** native Fusion shortcut registration and window capture, the GTK report dialog, crash recovery, `reproduce.artha` generation, the benchmark suite, and Windows and macOS adapters.

