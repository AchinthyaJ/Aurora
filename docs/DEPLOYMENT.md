# Packaging & Deployment Architecture (`DEPLOYMENT.md`)

## Tested Linux package procedure

```bash
aurora package examples/fullstack-app --out delivery
cd delivery
AURORA_HOST=127.0.0.1 AURORA_PORT=8080 ./fullstack-app
```

Use a new destination. Keep the binary and public directory together and set the working directory to the package root. Send SIGTERM to drain. The release test used loopback. Public HTTPS termination, supervision, backups and a sustained production soak remain operator responsibilities. A desktop package contains the launcher and its named asset directory, plus native helpers when Replay is enabled. System runtime libraries are external.

**Status:** `PARTIAL` (external `public/` default `IMPLEMENTED`; deterministic C `.rodata` `--embed-assets` generator added via [AOT.md](AOT.md); Linux `--desktop` WebKit2GTK 4.1 target `PARTIAL` under `ADR-017` in [FUSION.md](FUSION.md)).

## 1. Deployment Artifacts

Aurora supports two packaging modes using the same compiled native binary (`ADR-010`):

| Mode | Output | Best For | Default? |
|---|---|---|---|
| **External assets** | `aurora-app` binary + `public/` (and optional pre-compressed `.br`/`.gz` files) | Production servers, CDNs, reverse-proxy static offloading, large media | **Yes (default)** |
| **Embedded assets (`--embed-assets`)** | Single self-contained `aurora-app` binary (assets linked into ELF `.rodata` via `objcopy` or generated C `const uint8_t[]` object) | Small utilities, appliances, air-gapped drops, zero-file deployments | Opt-in |

Note: Embedding uses standard ELF object linking in `aurora build` — **no** `arthac` changes required (`C-10` is a future general compiler improvement).

## 2. Recommended Production Topology

```mermaid
flowchart LR
    Internet["Internet Clients (HTTPS / HTTP/2 / HTTP/3)"]
    Edge["Reverse Proxy / TLS Terminator (Caddy / Nginx / Envoy)"]
    Static["Optional CDN / Proxy Static Cache"]
    App["Aurora Binary (127.0.0.1:8080, N SO_REUSEPORT workers)"]
    DB["SQLite (local WAL) or PostgreSQL (TLS)"]

    Internet <--> Edge
    Edge -.->|"hashed static assets"| Static
    Edge <-->|"HTTP/1.1 Keep-Alive (loopback/private net)"| App
    App <--> DB
```

### Why Reverse Proxy First?
- Battle-tested TLS 1.2/1.3, ACME auto-renewal, HTTP/2 & HTTP/3, DDoS rate limiting, and dynamic compression out of the box.
- Aurora binds to `127.0.0.1` or a Unix domain socket by default in proxy mode.
- Forwarded client IP/scheme headers (`X-Forwarded-For`, `X-Forwarded-Proto`) are **ignored** unless `trust_proxy_headers` explicitly allow-lists trusted proxy addresses (prevents spoofing, [SECURITY.md](SECURITY.md)).
- Direct public exposure without a proxy will require native TLS integration (deferred until a dedicated TLS ADR is approved).

## 3. Configuration (`aurora.toml` & Environment)

- Model A static sites require **no** `aurora.toml`.
- Models B and C follow **12-factor overrides**:
  1. Built-in safe defaults.
  2. `aurora.toml` (non-secret structural config, checked into git).
  3. Environment variables (e.g., `AURORA_HOST`, `AURORA_PORT`, `AURORA_WORKERS`, `DATABASE_URL`, secrets — **never** committed in `aurora.toml`!).
  4. CLI flags (highest precedence).
- Validate configuration eagerly on startup and fail fast with clear error messages (never start silently with malformed ports, missing asset roots, or unsafe wildcards).

## 4. Process Supervision & Containerization

- **systemd unit (Linux):**
  - Run as dedicated unprivileged user (`aurora:aurora`, `NoNewPrivileges=true`, `ProtectSystem=strict`, `PrivateTmp=true`).
  - Pass `TimeoutStopSec` slightly above `shutdown_grace_ms` so graceful drain finishes cleanly.
  - Set `LimitNOFILE` appropriately above `max_connections`.
- **Container image (`DEFERRED` until M1 builds exist):**
  - Multi-stage build: build stage with `arthac` + `clang`/`mold`, minimal runtime stage (e.g., slim Debian/Alpine-compatible glibc image since `arthac` links glibc dynamically on Linux).
  - Run as non-root UID, read-only root filesystem (writable mount only for SQLite/uploads if used).
  - Note: check `libLLVM` is **NOT** needed at runtime (only `arthac` links `libLLVM-23.so`; compiled Aurora binaries link only `libc` + explicitly linked C libs!).

## 5. Health Checks & Zero-Downtime Rollouts

- Provide built-in/conventional endpoints:
  - `/healthz` (liveness: event loop responsive, returns `200`).
  - `/readyz` (readiness: not draining, DB reachable if configured; returns `503` immediately on `SIGTERM` drain!).
- Zero-downtime deploy sequence: start new version -> wait for `/readyz` -> shift proxy/LB traffic -> send `SIGTERM` to old process -> wait for graceful drain (`SERVER.md` §7).

## 6. Target Platform Scope

- **Initial:** `x86_64-unknown-linux-gnu` (matches `arthac 0.2.0`'s sole current target).
- **Future:** `aarch64-linux`, macOS, Windows — strictly blocked on `arthac` adding those target backends and OS event-loop adapters (`kqueue` / IOCP).
