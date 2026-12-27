# Project Aurora

**Status:** Architecture and Specification Phase (no implementation yet; all ADRs `UNRESOLVED / PROPOSED`).

Aurora is an independent, open-source web application framework for the [Artha](../torsu) programming language. Its mission is to make building complete, production-quality web applications as approachable as writing a small Python program, while keeping native performance, static typing, memory safety, predictable resource ownership, and full control over standard web technologies.

## Non-Negotiable Principles

1. **Artha-first:** Aurora is written primarily in Artha and compiled with `arthac`.
2. **Web-standards first-class:** Standard HTML, CSS, JavaScript, TypeScript, fonts, and media are first-class citizens, not compatibility shims.
3. **Pure Artha UI option:** Developers can also build complete interfaces in Artha alone, emitting standard HTML/CSS and minimal browser JavaScript only when interactivity requires it.
4. **Simple to start, scalable to grow:** Small apps require minimal boilerplate; large apps stay modular with clear domain boundaries.
5. **Balanced engineering:** Performance, correctness, security, and developer experience carry equal weight.
6. **Lean by default:** Avoid unnecessary abstractions, dependencies, and runtime overhead.
7. **Reuse mature foundations:** Do not reinvent cryptography, TLS, HTTP parsing, or database engines where vetted implementations exist.
8. **Independent of ArthaGFX:** Aurora targets web browsers for rendering and has zero dependency on ArthaGFX.
9. **Verify before claiming:** No feature or performance claim is marked implemented or superior without passing verification or reproducible measurements.

## Three Unified Development Models

All three models share the same HTTP server, routing, asset pipeline, security defaults, and deployment runtime:

| Model | Audience & Workflow | Artha Code Required | Status |
|---|---|---|---|
| **Model A — Static websites** | Serve existing HTML, CSS, JS, fonts, and images (`aurora dev`) | None | `PROPOSED` |
| **Model B — Full-stack applications** | Artha backend (API, SSR templates, DB, auth, sessions) + standard HTML/CSS/JS/TS | Backend only (JS optional for basic SSR) | `PROPOSED` |
| **Model C — Pure Artha applications** | Declarative Artha UI components emitting HTML/CSS + Aurora-supplied minimal JS (future optional WASM) | Full app in Artha | `PROPOSED` (WASM `DEFERRED`) |

## Project Status Summary

- **Phase 0 (`arthac` audit):** Completed read-only against `arthac 0.2.0` (`torsu`, audited 2026-12-27; compiler snapshot dated 2026-12-24). See [docs/COMPILER.md](docs/COMPILER.md).
- **Implementation:** Not started. No Aurora source code or `arthac` changes exist.
- **Architectural decisions:** `ADR-001` through `ADR-012` are drafted in [docs/DECISIONS.md](docs/DECISIONS.md) and **await explicit owner approval**.
- **Initial milestone:** See [docs/ROADMAP.md](docs/ROADMAP.md) (static HTML/CSS site, native Artha HTTP endpoint, JSON response, static files, basic SSR template, graceful shutdown, tests, benchmarks).

## Documentation Index

| Document | Purpose |
|---|---|
| [AGENTS.md](AGENTS.md) | Mandatory engineering rules for AI agents |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Unified architecture, module boundaries, dependency graph |
| [docs/DECISIONS.md](docs/DECISIONS.md) | ADR-001 through ADR-012 (alternatives, trade-offs, open approvals) |
| [docs/API.md](docs/API.md) | Proposed public API surface across Models A, B, and C |
| [docs/SERVER.md](docs/SERVER.md) | HTTP runtime, connection lifecycle, concurrency, shutdown |
| [docs/FRONTEND.md](docs/FRONTEND.md) | Standard HTML, CSS, JS/TS integration and dev workflow |
| [docs/UI.md](docs/UI.md) | Pure Artha UI component model, interactivity, future WASM notes |
| [docs/COMPILER.md](docs/COMPILER.md) | Verified `arthac 0.2.0` capability audit & general compiler proposals |
| [docs/DATA.md](docs/DATA.md) | Database abstraction, migrations, and serialization |
| [docs/SECURITY.md](docs/SECURITY.md) | Threat model, XSS/CSRF/traversal defenses, TLS, limits |
| [docs/PERFORMANCE.md](docs/PERFORMANCE.md) | Latency, allocation, concurrency, and compilation principles |
| [docs/BENCHMARKS.md](docs/BENCHMARKS.md) | Reproducible benchmark methodology and comparison contracts |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Packaging, reverse-proxy/TLS topology, optional embedding |
| [docs/TESTING.md](docs/TESTING.md) | Unit, integration, security, fuzz, and load testing strategy |
| [docs/ROADMAP.md](docs/ROADMAP.md) | Dependency-ordered milestones from M0 through post-v1 |

## Status Tags Used Throughout Documentation

- `IMPLEMENTED` — Verified in code and tests in this repository (none yet for Aurora).
- `PARTIAL` — Exists in `arthac 0.2.0` with documented gaps affecting Aurora.
- `MISSING` — Not present in `arthac 0.2.0`.
- `PROPOSED` — Designed in specification; awaiting approval and/or implementation.
- `UNRESOLVED` — Decision requires explicit owner sign-off (see [docs/DECISIONS.md](docs/DECISIONS.md)).
- `DEFERRED` — Explicitly postponed beyond the initial milestone.

> **Layout note:** `README.md` and `AGENTS.md` sit at the project root per the deliverable list, and all 14 specification documents are isolated in `docs/`. No source directories exist during this specification phase.
