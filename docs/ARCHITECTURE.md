# Aurora Architecture (`ARCHITECTURE.md`)

## Native build and execution path

On Linux, Make bootstraps [main.artha](../src/toolchain/main.artha) and two Replay helpers. [builder.artha](../src/toolchain/builder.artha) resolves the checkout from the CLI executable, validates TOML, stages generated Artha, invokes the cached compiler and links the required C adapters. The compiler, generator and CLI stay on the build host. The web binary serves external files or a linked immutable asset table. The standalone Fusion launcher uses local assets, capability checks and `aurora://app`. GTK and WebKit belong exclusively to the desktop build.

The standalone [Inspector](../src/toolchain/inspector_main.artha) runs its pre-built Fusion shell (`build/aurora-inspector`) with zero `arthac`, project discovery, or network access, isolating untrusted `.aurbug` decoding in a `--decode` subprocess. [reconstruct.artha](../src/toolchain/reconstruct.artha) compares recorded vs host environments, classifies dependencies, probes isolation backends (`bwrap`, `linux_ns`, `docker`, `systemd-run`, `cgroup_v2`, deferred `vm_backend`), and prepares `reconstruction.json` packages without downloading or executing report content. The HTTP runner replays validated data against developer-selected local source using `replay_isolate_v2`. See [native migration](NATIVE_MIGRATION.md) for the remaining reference components and platform limits.

**Status:** `PARTIAL` (M1 HTTP/routing/assets/UI/security/JSON core `IMPLEMENTED`; flagship layers specified in [AOT.md](AOT.md), [CONTRACTS.md](CONTRACTS.md), [SHIELD.md](SHIELD.md), [LIVE.md](LIVE.md), and [FUSION.md](FUSION.md)).
**Scope:** Unified architecture covering Models A (Static), B (Full-Stack), C (Pure Artha), and optional Fusion desktop under the ratified `ADR-017`.

## 1. High-Level Overview

Aurora is a layered, Artha-native web framework built around a single HTTP core. Developers start with zero Artha code (static site) and opt into backend handlers, templates, pure-Artha UI components, data access, security utilities, and realtime channels without switching servers or rewriting configuration.

```mermaid
flowchart TD
    Browser["Web Browser (HTML / CSS / JS / optional future WASM)"]
    Proxy["Optional Reverse Proxy / TLS Terminator (Caddy / Nginx / Envoy)"]
    CLI["aurora.cli (dev, build, new, deploy, bench)"]

    subgraph Aurora["Aurora Framework (Artha modules)"]
        WEB["aurora.web (HTTP server, Request/Response, routing, middleware)"]
        ASSETS["aurora.assets (static files, MIME, caching, optional embedding)"]
        UI["aurora.ui (escaping, HTML builder, templates, components)"]
        SEC["aurora.security (validation, CSRF, sessions, auth adapters, headers)"]
        DATA["aurora.data (DB driver boundary, parameterized queries, migrations, JSON/serde)"]
        RT["aurora.realtime (SSE, WebSocket — DEFERRED past M1)"]
    end

    subgraph Runtime["Low-Level Foundations (mature libs + arthac stdlib)"]
        HTTP["HTTP Parser (ADR-001: C library via extern C vs pure Artha)"]
        TLS["TLS Library / Proxy (never custom crypto)"]
        DB["DB Engine C Clients (libsqlite3 / libpq — DEFERRED past M1)"]
        ARTHA["arthac 0.3.0 + artha.core / artha.net / artha.fs / artha.bytes"]
    end

    Browser <--> Proxy
    Proxy <--> WEB
    Browser <--> WEB
    CLI --> WEB
    CLI --> ASSETS
    CLI --> UI

    WEB --> ASSETS
    WEB --> SEC
    WEB --> UI
    WEB --> RT
    UI --> SEC
    DATA --> SEC
    RT --> WEB

    WEB --> HTTP
    WEB --> TLS
    DATA --> DB
    ASSETS --> ARTHA
    HTTP --> ARTHA
    DB --> ARTHA
    SEC --> ARTHA
```

## 2. Module Boundaries & Confirmed Naming

Artha's module resolver (`crates/artha-driver/src/lib.rs`, `resolve_import_path`) maps dot-separated lowercase imports to `<root>/a/b.artha` or `<root>/a/b/mod.artha`, matching `artha.core`, `artha.fs`, `artha.net`, and `artha.bytes`. All seven proposed module names are valid under Artha's module system:

| Module | File Layout | Owns | Must NOT Own | Initial Milestone |
|---|---|---|---|---|
| `aurora.web` | `aurora/web/mod.artha` | HTTP server lifecycle, listener/accept loop, request/response buffers, routing, middleware chain, timeouts, graceful shutdown, error mapping | HTML escaping logic, SQL, crypto primitives, CLI flags | **M1** (core) |
| `aurora.assets` | `aurora/assets/mod.artha` | Static file resolution, canonical path containment, MIME table, `ETag`/`Cache-Control`/range support, optional hashing & binary embedding | HTTP parsing, session logic, JS bundling | **M1** (basic static serving) |
| `aurora.ui` | `aurora/ui/mod.artha` | Context-aware HTML/attribute/URL escaping, `HtmlWriter` buffer, server-side templates, reusable Pure Artha UI components (Model C) | HTTP sockets, DB queries, browser rendering | **M1** (escaping + basic SSR); Model C later |
| `aurora.security` | `aurora/security/mod.artha` | Secure header defaults, input validators, cookie flags, CSRF tokens, session store interface, password-hash/crypto FFI adapters | Custom crypto algorithms, raw SQL, HTTP loop | **M1** (limits/escaping/headers/traversal rules); auth/CSRF later |
| `aurora.data` | `aurora/data/mod.artha` | Parameterized query interface, connection pooling hooks, migration runner, JSON encoder/decoder & schema validation | Custom DB engines, ORM magic in M1, HTTP routing | **M1** (JSON encoding only); DB **DEFERRED** past M1 |
| `aurora.realtime` | `aurora/realtime/mod.artha` | Server-Sent Events (SSE), WebSocket upgrade/framing, backpressure & heartbeat limits | Raw TCP listener, auth policy | **DEFERRED** past M1 |
| `aurora.cli` | `aurora/cli/` (Artha or thin host tool; see ADR-009) | `aurora new`, `aurora dev`, `aurora build`, `aurora serve`, `aurora check`, `aurora bench` | Request-time runtime logic | **M1** (minimal runner/build wrapper) |

### Module Namespace Collision Caveat (`arthac 0.2.0`)

Because `arthac 0.2.0` merges imported modules via `Ast::merge_from` into shared flat symbol tables (with `FileId` visibility checks and optional `import ... as alias`, not full per-module symbol mangling), Aurora modules should adopt clean exported symbol naming (e.g., `WebRequest`, `WebResponse`, or module-aliased access) until `arthac` adds true module namespacing (see [COMPILER.md](COMPILER.md) §3).

## 3. Dependency Rules (Enforced by Convention & Review)

- **No circular module imports.** Strictly layered:
  1. Layer 0: `arthac` stdlib + audited C FFI shims (`unsafe:` isolated here).
  2. Layer 1: `aurora.security` (pure validators/policies/headers), `aurora.assets` (safe path/MIME/file helpers), `aurora.data` (JSON/types).
  3. Layer 2: `aurora.ui` (depends on `aurora.security` escaping and byte buffers).
  4. Layer 3: `aurora.web` (orchestrates request lifecycle, calls `assets`, `ui`, `security`).
  5. Layer 4: `aurora.realtime` (depends on `aurora.web` connection hooks), `aurora.cli` (build/dev orchestration).
- **Zero dependency on ArthaGFX** anywhere in the dependency graph.
- **No hidden global mutable state:** server config, routes, asset roots, and pools live inside explicit `App`/`Server` ownership passed cleanly under Artha MVS rules (ADR-007).

## 4. How All Three Models Share One Core

```mermaid
flowchart LR
    Req["Incoming HTTP Request"] --> Parse["HTTP Parser + Security Limits"]
    Parse --> Router["Unified Router (aurora.web)"]
    Router -->|"Static path match"| A["Model A: aurora.assets (disk or embedded)"]
    Router -->|"API / JSON route"| B1["Model B: Artha Handler -> JSON / Data"]
    Router -->|"SSR template route"| B2["Model B: Artha Handler -> aurora.ui Template"]
    Router -->|"Pure Artha UI route"| C["Model C: Artha Component -> HTML/CSS (+ minimal JS)"]
    A --> Resp["Response Writer + Security Headers"]
    B1 --> Resp
    B2 --> Resp
    C --> Resp
```

- **Model A (Static):** An empty/default Aurora app mounts `aurora.assets` at `/` with `public/` as its root. Developers never touch Artha code.
- **Model B (Full-Stack):** Explicit routes call Artha handlers returning JSON, HTML templates, redirects, or static assets. Standard HTML/CSS/JS/TS lives unchanged in `public/` or `assets/`.
- **Model C (Pure Artha):** Components are ordinary Artha functions that write escaped HTML/CSS into the same `HtmlWriter` buffer used by Model B templates. Progressive interactivity uses small Aurora-supplied browser JS attributes rather than requiring developers to author JS.

## 5. `unsafe:` Isolation Boundary

Consistent with `arthac`'s safety contract:
- Application code (Models A, B, C) uses **zero `unsafe:`**.
- Framework logic (`aurora.web` routing, `aurora.ui` escaping, `aurora.security` checks) uses **zero `unsafe:`**.
- All `extern "C"` calls (sockets, `epoll`, HTTP parser, TLS, DB clients, CSPRNG, `stat`/`openat`) live inside thin, audited adapter modules with explicit bounds checks, error translation to `Result[T, E]`, and `Drop`-based cleanup where supported.

## 6. Relationship to `arthac`

Aurora depends on `arthac` as an external toolchain, **never** modifying compiler internals for framework-specific features. Missing general-purpose compiler capabilities and clean workarounds for early milestones are cataloged in [COMPILER.md](COMPILER.md).
