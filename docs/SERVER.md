# HTTP Runtime and Server Architecture (`SERVER.md`)

**Status:** `PROPOSED` (pending approval of `ADR-001`, `ADR-002`, `ADR-007`).

## 1. Runtime Architecture

Aurora uses a **non-blocking `epoll` event loop per worker process** (Linux `x86_64` primary target) with optional `SO_REUSEPORT` multi-process prefork scaling (`ADR-002`).

```mermaid
flowchart TD
    L["Listening Socket (O_NONBLOCK, SO_REUSEADDR, optional SO_REUSEPORT)"] --> EP["epoll_wait loop"]
    EP -->|"accept ready"| A["Accept (check active_conns < max_connections; else 503 / close)"]
    A --> SLOT["Pre-allocated Conn Slot (fixed pool, bounded memory)"]
    SLOT -->|"EPOLLIN"| R["Read into Conn recv buffer (enforcing header/body limits & read deadline)"]
    R --> P["HTTP Parser (ADR-001: picohttpparser or llhttp + strict RFC 9112 checks)"]
    P -->|"Incomplete"| EP
    P -->|"Error"| E400["Send 400/413/414/431 + close"]
    P -->|"Complete"| RT["WebRouter match -> Handler -> Response"]
    RT -->|"Small/in-memory body"| W["Non-blocking write / writev (response headers + body)"]
    RT -->|"Static file"| SF["Zero-copy sendfile (fallback read/write loop)"]
    W -->|"Done + Keep-Alive + !draining"| RESET["Clear spans, shrink oversized buffers, keep idle deadline"]
    SF -->|"Done + Keep-Alive + !draining"| RESET
    RESET --> EP
    W -->|"Done + Close or draining"| CLOSE["Shutdown/close fd & return slot to pool"]
    SF -->|"Done + Close or draining"| CLOSE
```

## 2. Why `epoll` + Prefork Fits `arthac 0.2.0`

- **Single-threaded safety:** Eliminates data races with `arthac`'s non-atomic `str` reference counting (`COMPILER.md` §1).
- **Predictable memory:** Connection pool is bounded (`max_connections`, default e.g. `4096`). Each idle slot holds only minimal state; active read/write buffers obey hard caps (`max_header_bytes`, `max_body_bytes`).
- **True multi-core scaling:** Production deployments can fork `N` independent worker processes sharing the listening port via `SO_REUSEPORT`, each running its own isolated `epoll` loop with zero lock contention.
- **No silent blocking:** Handlers in M1 must avoid long blocking I/O inside the event loop. Future blocking DB/CPU tasks will move to dedicated worker pools/processes or non-blocking drivers once `arthac` adds safe concurrency primitives (`C-08`).

## 3. Connection State Machine

Each connection slot transitions deterministically through:

1. `ReadingHeaders` — enforces `header_timeout` (protects against slowloris) and `max_header_bytes` (default `16 KiB` or `32 KiB`, configurable).
2. `ReadingBody` — enforces `body_timeout` and `max_body_bytes` (default `1 MiB` for API/forms; route-overridable for uploads). Rejects requests with both `Transfer-Encoding` and `Content-Length` (`400`, smuggling defense). Supports `Expect: 100-continue` cleanly or rejects cleanly.
3. `Dispatching` — routes method + normalized path via `WebRouter`, invokes handler with reusable `WebResponse` buffer, applies security headers.
4. `Writing` — writes serialized status line + headers + body (or `sendfile` for static files), enforcing `write_timeout` and backpressure (`EAGAIN` waits for `EPOLLOUT`).
5. `KeepAliveIdle` — resets request spans, drops/resets oversized scratch buffers back to a baseline cap, sets `keepalive_timeout` (default e.g. `5–15s`), capped by `max_requests_per_conn` (e.g. `1000`).
6. `Closing` — closes fd (handling `EINTR`), clears state, returns slot index to free-list.

## 4. Backpressure, Limits & Overload Behavior

| Control | Default Proposal (`PROPOSED`) | Purpose |
|---|---|---|
| `max_connections` | `4096` per worker | Bounds fds & RSS |
| `listen_backlog` | `1024` (clamped by OS `somaxconn`) | Smooth burst accepts |
| `max_header_bytes` | `16 KiB` | Stops header memory bombs |
| `max_headers` | `64` | Stops quadratic header scanning |
| `max_url_bytes` | `4 KiB` | Stops oversized URI attacks |
| `max_body_bytes` | `1 MiB` | Stops unbounded upload OOM |
| `header_timeout` | `5s` | Defeats slowloris |
| `body_timeout` | `15s` | Defeats slow-POST attacks |
| `write_timeout` | `15s` | Defeats slow-read client pinning |
| `keepalive_timeout` | `10s` | Reclaims idle sockets |
| `max_requests_per_conn` | `1000` | Periodic connection cycling |
| Overload response | Stop accepting / emit `503 Service Unavailable` + `Connection: close` | Graceful shedding instead of OOM |

Exact defaults will be validated against load tests ([TESTING.md](TESTING.md)) and documented per release.

## 5. Keep-Alive, Chunked Encoding & Streaming

- **HTTP/1.1 Keep-Alive:** Enabled by default unless client sends `Connection: close`, server is shutting down, or `max_requests_per_conn` is reached.
- **HTTP/1.0:** Supported with `Connection: close` default (keep-alive only if explicitly negotiated).
- **Request `Transfer-Encoding: chunked`:** Handled strictly in the parser adapter with total decoded size bounded by `max_body_bytes`. Reject duplicate/conflicting `Transfer-Encoding` + `Content-Length` immediately (`400 Bad Request`).
- **Response framing:** Prefer `Content-Length` for buffered responses (fastest, fewest syscalls). Support `Transfer-Encoding: chunked` for streaming SSR/SSE (`aurora.realtime`, deferred past M1).
- **HTTP pipelining:** Either process strictly sequentially within bounded buffer or disable cleanly; never interleave responses.
- **HTTP/2 & HTTP/3:** `DEFERRED` — terminate behind a mature reverse proxy (`Caddy`/`Nginx`/`Envoy`) in production ([DEPLOYMENT.md](DEPLOYMENT.md)).

## 6. Routing Semantics (`aurora.web`)

Even before `FnPtr` lands in `arthac`, `WebRouter` provides deterministic routing returning a `u32` `route_id`:

- **Matching precedence:** Static literal segments > parameterized segments (`:id`) > wildcard catch-all (`*path`) > static asset mount.
- **Method handling:** Exact match; `HEAD` automatically falls back to `GET` handler (suppressing response body while preserving `Content-Length`/headers).
- **`404` vs `405`:** If path matches another method, return `405 Method Not Allowed` with accurate `Allow:` header.
- **Trailing slashes:** Configurable strict vs redirect normalization (default: explicit exact match; optional clean canonical redirect).
- **Path decoding:** Percent-decode **once** into a scratch slice **after** rejecting raw/encoded traversal sequences (`..`, `%2e%2e`, `%2f`, `%5c`, NUL `%00`) before static-asset resolution.

## 7. Graceful Shutdown

Triggered by `SIGTERM` or `SIGINT` (caught safely via Linux `signalfd` or self-pipe registered on `epoll` — **no** heavy logic inside signal handlers!):

1. Stop accepting new connections (remove/close listener fd from `epoll`).
2. Mark worker state as `Draining`.
3. Immediately close idle `KeepAliveIdle` connections.
4. For active in-flight connections, emit `Connection: close` on response completion and finish writing.
5. Wait up to `shutdown_grace_ms` (default e.g. `10_000 ms`).
6. Force-close any remaining stalled connections, flush logs, close DB/pool resources cleanly, and exit `0`.

## 8. Observability Hooks (`PROPOSED`)

- Structured access logs (method, path template, status, latency µs, bytes sent, request ID) — buffered & toggleable so benchmarks can measure both logging-off and logging-on modes explicitly.
- Basic counters (active conns, accepted, rejected/503, timeouts, 4xx/5xx, bytes in/out).
- No heavy telemetry/OTel dependency in core (`aurora.web`); pluggable later.

## 9. Error Isolation Caveat (`panic=abort`)

Because `arthac 0.2.0` compiles with `panic=abort` (`ADR-014` in `torsu`), any panic aborts the entire worker process. Therefore:
- **Never** call aborting conversions (`int(s)`/`uint(s)`) or unchecked array indexing on untrusted request data.
- Return `Result[T, WebError]` across all HTTP parsing, decoding, path resolution, and routing functions.
- Under prefork supervision, the parent process can detect unexpected worker exit, log a crash report, and respawn a replacement worker (while alerting operators).
