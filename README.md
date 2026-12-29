# Project Aurora

**Windows x64 desktop** (`PARTIAL`) — Run the WebView2 showcase with `python src/cli/aurora.py dev examples/fugo-desktop --desktop`. See [Windows setup and limitations](docs/WINDOWS.md).

**Status:** Milestone 1A–1F foundation **implemented and verified** (`ADR-001`–`ADR-012` ratified 2026-12-27; **`ADR-013`–`ADR-017` ratified 2026-12-28**). All five flagship features (**AOT**, **Contracts**, **Shield**, **Live**, **Fusion**) are compiled, integrated end-to-end in [examples/showcase](examples/showcase/), and verified under `arthac 0.2.0` (`e3297665ec7951b42582a6f85c7161fbb7311246`), ASan/UBSan, and live web + Linux Wayland WebKit2GTK execution.

Aurora is an independent, open-source web and desktop application framework for the [Artha](../torsu) programming language. Its mission is to make building complete, production-quality applications as approachable as writing a small Python program, while keeping native performance, static typing, memory safety, predictable resource ownership, and full control over standard web technologies.

## Non-Negotiable Principles

1. **Artha-first:** Aurora is written primarily in Artha and compiled with `arthac`.
2. **Web-standards first-class:** Standard HTML, CSS, JavaScript, TypeScript, fonts, and media are first-class citizens, not compatibility shims.
3. **Pure Artha UI option:** Developers can also build complete interfaces in Artha alone, emitting standard HTML/CSS and minimal browser JavaScript only when interactivity requires it.
4. **Simple to start, scalable to grow:** Small apps require minimal boilerplate; large apps stay modular with clear domain boundaries.
5. **Balanced engineering:** Performance, correctness, security, and developer experience carry equal weight.
6. **Lean by default:** Avoid unnecessary abstractions, dependencies, and runtime overhead.
7. **Reuse mature foundations:** Do not reinvent cryptography, TLS, HTTP parsing, or database engines where vetted implementations exist.
8. **Independent of ArthaGFX:** Aurora targets web browsers for rendering and has zero dependency on ArthaGFX (see `ADR-017` for the opt-in desktop WebView governance note).
9. **Verify before claiming:** No feature or performance claim is marked implemented or superior without passing verification or reproducible measurements.

## Three Unified Development Models

All three models share the same HTTP server, routing, asset pipeline, security defaults, and deployment runtime:

| Model | Audience & Workflow | Artha Code Required | Status |
|---|---|---|---|
| **Model A — Static websites** | Serve existing HTML, CSS, JS, fonts, and images (`aurora dev`) | None | `IMPLEMENTED` (M1) |
| **Model B — Full-stack applications** | Artha backend (API, SSR templates, JSON, static assets) + standard HTML/CSS/JS/TS | Backend only (JS optional) | `PARTIAL` (M1 HTTP/SSR/JSON done; DB/auth `DEFERRED`) |
| **Model C — Pure Artha applications** | Declarative Artha UI components emitting HTML/CSS + minimal Aurora Live JS | Full app in Artha | `PARTIAL` (streaming `HtmlState` + `aurora-live.js`; WASM `DEFERRED`) |

## Five Flagship Capabilities

| Capability | Purpose | Spec | Status |
|---|---|---|---|
| **Aurora AOT** | Build-time route/conflict analysis, template compilation, `STATIC`/`DYNAMIC`/`INTERACTIVE` classification, cache, asset optimization, optional `.rodata` embedding | [docs/AOT.md](docs/AOT.md) | `PARTIAL` (`ADR-013` `PROPOSED`) |
| **Aurora Contracts** | Authoritative public DTOs, template/route validation with suggestions, JSON Schema, OpenAPI 3.1, TypeScript client, Artha validator codegen | [docs/CONTRACTS.md](docs/CONTRACTS.md) | `PARTIAL` (`ADR-014` `PROPOSED`) |
| **Aurora Shield** | `[permissions]`/`[limits]` manifest, runtime HTTP limits, Linux Landlock/seccomp/`rlimit`/env scrub adapter, honest `aurora audit` | [docs/SHIELD.md](docs/SHIELD.md) | `PARTIAL` (`ADR-015` `PROPOSED`) |
| **Aurora Live** | Action-ID `match(...)` stateful interactions, explicit state ownership, CSRF/seq-guarded minimal JS runtime (< 4 KiB) | [docs/LIVE.md](docs/LIVE.md) | `PARTIAL` (`ADR-016` `PROPOSED`) |
| **Aurora Fusion** | Web and desktop deployment with Linux WebKitGTK and Windows WebView2 | [docs/FUSION.md](docs/FUSION.md) | `PARTIAL` |

## Documentation Index

| Document | Purpose |
|---|---|
| [AGENTS.md](AGENTS.md) | Mandatory engineering rules for AI agents |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Unified architecture, module boundaries, dependency graph |
| [docs/DECISIONS.md](docs/DECISIONS.md) | ADR-001..012 (`RATIFIED`), ADR-013..016 (`PROPOSED`), ADR-017 (`UNRESOLVED`) |
| [docs/AOT.md](docs/AOT.md) | Aurora AOT specification & semantic equivalence rules |
| [docs/CONTRACTS.md](docs/CONTRACTS.md) | Aurora Contracts full-stack validation & codegen spec |
| [docs/SHIELD.md](docs/SHIELD.md) | Aurora Shield security manifest, OS isolation & audit spec |
| [docs/LIVE.md](docs/LIVE.md) | Aurora Live component, state ownership & minimal runtime spec |
| [docs/FUSION.md](docs/FUSION.md) | Aurora Fusion shared web/desktop architecture & security spec |
| [docs/API.md](docs/API.md) | Public API surface across Models A, B, and C |
| [docs/SERVER.md](docs/SERVER.md) | HTTP runtime, connection lifecycle, concurrency, shutdown |
| [docs/FRONTEND.md](docs/FRONTEND.md) | Standard HTML, CSS, JS/TS integration and dev workflow |
| [docs/UI.md](docs/UI.md) | Pure Artha UI component model, interactivity, future WASM notes |
| [docs/COMPILER.md](docs/COMPILER.md) | Verified `arthac 0.2.0` capability audit & general compiler proposals (`C-01`–`C-19`) |
| [docs/DATA.md](docs/DATA.md) | Database abstraction, migrations, and serialization |
| [docs/SECURITY.md](docs/SECURITY.md) | Threat model, XSS/CSRF/traversal defenses, TLS, limits |
| [docs/PERFORMANCE.md](docs/PERFORMANCE.md) | Latency, allocation, concurrency, and compilation principles |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Reproducible benchmark methodology & recorded baseline measurements |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Packaging, reverse-proxy/TLS topology, optional embedding |
| [docs/TESTING.md](docs/TESTING.md) | Unit, integration, security, fuzz, sanitizer, and load testing |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Dependency-ordered milestones from M0 through Stage 0–7 flagship integration |

## Status Tags Used Throughout Documentation

- `IMPLEMENTED` — Verified in code and automated tests in this repository.
- `PARTIAL` — Working foundation exists with documented gaps or pending host `arthac` verification.
- `MISSING` — Not present in `arthac 0.2.0`.
- `PROPOSED` — Designed and/or prototyped; awaiting explicit owner ADR ratification.
- `UNRESOLVED` — Decision requires explicit owner sign-off (see [docs/DECISIONS.md](docs/DECISIONS.md)).
- `DEFERRED` — Explicitly postponed beyond the current milestone.
