# Public API Specification (`API.md`)

## Native CLI on Linux

Run `make bootstrap` and use `build/aurora --help`. The working examples under [examples](../examples) demonstrate the current server API. The 0.2.0 sketches below are historical. Current code uses selective imports and checked `try` propagation with 0.3.0.

| Operation | Command |
|---|---|
| Scaffold and watch | `aurora new my-app --template=fullstack` then `aurora dev my-app --port=8080` |
| Build and run | `aurora build my-app --web --profile=release` or `aurora run my-app --port=8080` |
| Package | `aurora package my-app --out delivery` with optional `--desktop` |
| Generate | `aurora contracts generate examples/showcase --out generated` and `aurora live generate examples/showcase --out live_gen.artha` |
| Optimize | `aurora aot my-app --out analysis` or `aurora build my-app --embed-assets --aot-report report.json` |
| Diagnose | `aurora audit my-app --json`, `aurora doctor --toolchain`, `aurora doctor --app my-app --json` |
| Inspect and reconstruct | `aurora inspect [bug.aurbug] [--text|--json]`, `aurora replay plan <bundle>`, `aurora replay prepare <bundle>`, `aurora replay run <bundle> --environment=recorded` |
| Associations & completions | `aurora associations install|uninstall|status`, `aurora completions bash|fish|zsh` |
| Record and reproduce | See [Replay](REPLAY.md) for command lines, trust boundaries and verdicts. |

A successful command exits 0. Build or validation failures usually exit 1 and usage errors exit 2. Replay uses 1 for divergence, 2 for inconclusive results and 3 for rejected inputs or unavailable isolation. `doctor --launch 2` explicitly runs a trusted executable for an observation window. Process survival alone cannot establish readiness.

**Status:** `PARTIAL` (M1 `aurora.web`, `aurora.assets`, `aurora.ui`, `aurora.security`, `aurora.data` JSON `IMPLEMENTED`; flagship CLI commands `aurora contracts`, `aurora audit`, `aurora build --web|--desktop|--embed-assets|--aot-report` documented in [AOT.md](AOT.md), [CONTRACTS.md](CONTRACTS.md), [SHIELD.md](SHIELD.md), [LIVE.md](LIVE.md), and [FUSION.md](FUSION.md)).
**Syntax honesty note:** Sketches marked **`arthac 0.2.0`-compatible shape** follow verified Artha v0.2 syntax (`:` indentation, type-first declarations, explicit `match`, no `FnPtr`/`Map`/`interface`/`try`, no stored `Slice[T]` inside structs). Sketches marked **`Future API pseudocode`** show the ergonomics Aurora aims for once `arthac` ships C-02/C-04/C-06/C-07 from [COMPILER.md](COMPILER.md).

## 1. Model A — Static Website (Zero Artha Code)

```sh
# Proposed CLI workflow (not implemented yet)
aurora dev public/          # serves index.html, CSS, JS, images, fonts with safe defaults
aurora build public/        # outputs deployable artifact (external public/ or --embed-assets)
```

No `src/main.artha` or `aurora.toml` required for default static serving (`127.0.0.1:8080` in dev mode).

## 2. Model B — Full-Stack App (`arthac 0.2.0`-compatible M1 shape)

Under `arthac 0.2.0` (no `FnPtr`, no stored `Slice[T]`, no `Map[K, V]`, no `try`), Aurora uses:
- **Integer Route IDs** registered on `WebRouter` and handled via explicit `match(route_id)` (`ADR-003`).
- **`Span { u32 off, u32 len }` handles** inside `WebRequest` pointing into a reusable connection byte buffer (`ADR-007`).
- **Explicit `Result[T, WebError]` matching** (never panicking on untrusted input).

```artha
// PROPOSED M1 API SHAPE (conceptual — not compiled or implemented yet)
import aurora.web
import aurora.ui
import aurora.assets
import aurora.data

const int ROUTE_HOME = 1
const int ROUTE_HEALTH = 2
const int ROUTE_HELLO = 3

fn handle_request(WebRequest req, inout WebResponse res, int route_id):
    match(route_id):
        case ROUTE_HOME:
            // Render compiled template or static index.html
            res.set_status(200)
            res.set_content_type("text/html; charset=utf-8")
            // res.body() exposes reusable u8[] buffer
            res.write_bytes("<h1>Hello from Aurora</h1>".as_slice())
        case ROUTE_HEALTH:
            res.set_status(200)
            res.set_content_type("application/json; charset=utf-8")
            res.write_bytes("{\"status\":\"ok\"}".as_slice())
        case ROUTE_HELLO:
            // Access path parameter via safe temporary Slice[u8] projection
            // Slice[u8] name = req.param_slice(0)
            res.set_status(200)
            res.set_content_type("application/json; charset=utf-8")
            // JSON writer escapes strings safely into res buffer
            res.write_bytes("{\"ok\":true}".as_slice())
        default:
            res.set_status(404)
            res.set_content_type("text/plain; charset=utf-8")
            res.write_bytes("Not Found".as_slice())
```

> **Note:** Exact method receivers (`inout self` vs free functions), `WebConfig` defaults, and `String`/`Slice[u8]` ergonomics will be finalized once `ADR-001`–`ADR-007` are ratified. In `arthac 0.2.0`, `res.write_bytes` expects a `Slice[u8]` derived from a `str` or `u8[]`/`u8[N]`; the inline `"..."` literal `.as_slice()` call above is illustrative only and must be bound to a `str` local/helper if needed by the type checker.

## 3. Core Module Surface (`PROPOSED`)

### `aurora.web`
| Symbol | Purpose | Status |
|---|---|---|
| `WebConfig` | Host, port, `max_connections`, `max_header_bytes`, `max_body_bytes`, `max_headers`, read/write/idle timeouts, `workers`, `shutdown_grace_ms`, `trust_proxy_headers` | `PROPOSED` (M1) |
| `WebRouter` | Route registration (`add_route(method, pattern, route_id)`), static file fallback mount, `404` / `405` + `Allow` generation | `PROPOSED` (M1) |
| `WebRequest` | Method enum, path span, query span, header spans, body span, extracted path-param spans, peer addr, request ID (no stored `Slice[T]`) | `PROPOSED` (M1) |
| `WebResponse` | Status code, bounded header list, reusable body buffer (`u8[]`), `set_status`, `set_header`, `set_content_type`, `write_bytes`, `set_file_response` (for `sendfile`) | `PROPOSED` (M1) |
| `HttpMethod` | `Get`, `Head`, `Post`, `Put`, `Patch`, `Delete`, `Options` (reject/handle unknown methods cleanly) | `PROPOSED` (M1) |
| `WebError` | Typed parse/limit/IO/timeout/routing error enum mapped to HTTP `400`/`404`/`405`/`408`/`413`/`414`/`431`/`500`/`503` | `PROPOSED` (M1) |
| `serve(config, router)` | Runs `epoll` event loop until `SIGINT`/`SIGTERM`, performs graceful drain | `PROPOSED` (M1) |
| Middleware pipeline | Logging, request ID, security headers, CORS, body limit, compression, CSRF, auth | `PROPOSED` (fixed order in M1; pluggable with `FnPtr`/`interface` later) |

### `aurora.assets`
| Symbol | Purpose | Status |
|---|---|---|
| `AssetConfig` | Root dir, index file (`index.html`), `allow_dotfiles` (`false`), cache header policy, embed mode | `PROPOSED` (M1) |
| `AssetEntry` | Resolved fd/offset, byte size, MIME type, `ETag`, `Last-Modified` | `PROPOSED` (M1) |
| `mime_for_ext(ext)` | Static MIME lookup (`html`, `css`, `js`, `mjs`, `json`, `svg`, `png`, `jpg`, `webp`, `woff2`, `ico`, `txt`, `wasm`) with `application/octet-stream` fallback | `PROPOSED` (M1) |
| `resolve_static(root, req_path)` | Canonical path containment check rejecting `..`, NUL, symlinks escaping root, dotfiles | `PROPOSED` (M1) |

### `aurora.ui`
| Symbol | Purpose | Status |
|---|---|---|
| `HtmlWriter` | Buffered `u8[]` writer with auto-escaping text, attribute, and URL helpers | `PROPOSED` (M1) |
| `write_escaped_text(inout w, bytes)` | Escapes `&`, `<`, `>`, `"`, `'` | `PROPOSED` (M1) |
| `write_escaped_attr(inout w, bytes)` | Strict quoted-attribute escaping | `PROPOSED` (M1) |
| `write_safe_url(inout w, bytes)` | Blocks `javascript:`, `vbscript:`, unsafe `data:` schemes | `PROPOSED` (M1) |
| `write_raw_trusted(inout w, bytes)` | Explicit unsafe opt-in for trusted HTML (auditable grep target) | `PROPOSED` (M1) |
| Compiled templates (`.aurora.html`) | Layout/partial/slot/loop/branch transpiled to typed Artha fns | `PROPOSED` (M1 minimal subset) |
| Model C UI components | Streaming `HtmlWriter` component functions + optional `data-aurora-*` interactivity attrs | `DEFERRED` (post-M1) |

### `aurora.data`
| Symbol | Purpose | Status |
|---|---|---|
| `JsonWriter` | Streaming RFC 8259 JSON encoder into `u8[]` (escapes control chars, quotes, backslashes, validates UTF-8) | `PROPOSED` (M1) |
| `JsonReader` | Bounded streaming/offset JSON parser (`max_depth`, `max_bytes`) | `PROPOSED` (M1/M2) |
| `SqliteDb` / `PgDb` | Parameterized query execution, explicit transactions, typed row accessors | `DEFERRED` (post-M1) |
| Migrations | Versioned forward SQL migration runner with advisory lock & checksum tracking | `DEFERRED` (post-M1) |

### `aurora.security`
| Symbol | Purpose | Status |
|---|---|---|
| `SecurityHeaders` | Safe defaults (`X-Content-Type-Options: nosniff`, `Referrer-Policy`, `X-Frame-Options` / CSP `frame-ancestors`, HSTS when TLS confirmed) | `PROPOSED` (M1) |
| `CookieOptions` | `HttpOnly`, `Secure` (prod default), `SameSite=Lax`, `Path=/`, `Max-Age` | `PROPOSED` (M2) |
| `CsrfGuard` | Synchronizer token + `Origin`/`Fetch-Metadata` verification | `DEFERRED` (post-M1) |
| `SessionStore` | Server-side opaque CSPRNG session IDs (hashed at rest) | `DEFERRED` (post-M1) |
| Password hashing / CSPRNG | Thin FFI wrappers over `getrandom`/Argon2id (`libsodium`/`libargon2`) | `DEFERRED` (post-M1) |

### `aurora.realtime`
| Symbol | Purpose | Status |
|---|---|---|
| `SseStream` | Server-Sent Events framing, heartbeat, bounded queue | `DEFERRED` (post-M1) |
| `WebSocketConn` | RFC 6455 upgrade/framing, message size caps, ping/pong, close handshake | `DEFERRED` (post-M1) |

### `aurora.cli`
| Command | Purpose | Status |
|---|---|---|
| `aurora new <name> [--template=static\|fullstack\|ui]` | Scaffolds minimal project | `PROPOSED` (M2) |
| `aurora dev [path]` | Dev server (Model A zero-config; Models B/C watch + rebuild + restart) | `PROPOSED` (M1 basic / M2 watch) |
| `aurora build [--release] [--embed-assets]` | Runs template codegen, `arthac --emit-obj`, C shim compile, `clang`/`mold` link | `PROPOSED` (M1) |
| `aurora check` | Typechecks templates/routes/config without linking | `PROPOSED` (M2) |
| `aurora bench` | Runs [BENCHMARKS.md](BENCHMARKS.md) harness | `PROPOSED` (M1) |

## 4. Future Ergonomic API Direction (`Future API pseudocode` — NOT valid `arthac 0.2.0`)

Once `arthac` adds `FnPtr` (C-02), `Map` (C-04), `interface` (C-06), `try` (C-07), and `comptime` (C-09), Aurora can layer ergonomic registration directly over the exact same `WebRouter` and `HtmlWriter` core:

```text
// PSEUDOCODE ONLY — requires arthac C-02/C-06/C-07/C-09 (NOT implemented syntax)
app = Aurora.new()
app.static("/", "public")
app.get("/users/:id", get_user)
app.post("/users", create_user)
app.serve("127.0.0.1:8080")
```

Notice how minimal this surface is — matching Python/Flask approachability while compiling to native Artha code.
