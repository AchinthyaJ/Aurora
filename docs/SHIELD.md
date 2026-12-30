# Aurora Shield — Security Contracts & Runtime Enforcement (`SHIELD.md`)

**Status:** `PARTIAL` (HTTP parser limits, `openat`/`O_NOFOLLOW` confinement, context-aware escaping, and default headers are `IMPLEMENTED`; Linux OS-level isolation adapter — Landlock FS/network probe, seccomp `execve` block, `rlimit`, env scrub — implemented and ASan/UBSan tested in [native/aurora_shield.c](../native/aurora_shield.c); upgraded manifest-aware `aurora audit` implemented in [src/toolchain/shield.artha](../src/toolchain/shield.artha); Showcase activates Shield explicitly and other applications must do so as needed).
**ADR:** `ADR-015` (`RATIFIED` 2026-12-28, see [DECISIONS.md](DECISIONS.md)).

## 1. Three-Layer Enforcement Model

Aurora Shield distinguishes honestly between three distinct layers and never advertises one layer as another:

| Layer | Mechanism | What It Contains | What It Cannot Contain |
|---|---|---|---|
| **1. Compile-Time / Build-Time** | Template context escaping, Contracts DTO secret check, AOT staticness guard, `aurora audit` | XSS sinks, secret fields in public DTOs, private pages pre-rendered, risky literal config | Arbitrary runtime bugs, external C libraries, dynamic config values |
| **2. Framework Runtime** | `libllhttp` strict parser, connection/header/body/URL limits, per-phase timeouts, `503` shedding, `openat`/`O_NOFOLLOW`, CSRF/origin checks, header CRLF checks | Request smuggling, slowloris, DoS exhaustion, path traversal, open redirects | Compromised native C code / unrestricted FFI |
| **3. OS Process Isolation (Linux)** | Landlock LSM (FS + TCP net ABI v4+), seccomp-bpf (`process = false`), `PR_SET_NO_NEW_PRIVS`, `rlimit`, env allowlist scrub | Even native code / compromised handler attempting unauthorized FS, exec, or env access | Kernel bugs, already-open inherited FDs, unconfigured targets |

> **Honesty rule:** If a requested policy cannot be enforced on the current host kernel or target platform (e.g., Landlock ABI < 4 for network rules, non-Linux target), `aurora_shield_probe()` reports it explicitly and Shield **refuses to advertise** that capability as enforced.

## 2. Security Manifest (`aurora.toml`)

```toml
[permissions]
filesystem_read = ["./public"]
filesystem_write = ["./uploads"]
network = ["api.example.com"]
process = false
environment = ["DATABASE_URL"]

[limits]
request_size = "2MB"
request_timeout = "5s"
connections = 1000
memory_mb = 256
max_open_files = 4096
```

### Exact Field Semantics

| Key | Type | Default | Exact Semantics |
|---|---|---|---|
| `permissions.filesystem_read` | `string[]` | `["./public"]` | Relative/absolute directories permitted read-only via Landlock (`O_RDONLY` / traverse). Empty list denies extra reads when Landlock active. |
| `permissions.filesystem_write` | `string[]` | `[]` | Directories permitted read-write via Landlock. Must not overlap `public` in production (flagged by `aurora audit`). |
| `permissions.network` | `string[]` | `[]` | Outbound allowlist. **Honest limit:** Linux Landlock ABI v4 enforces port-level TCP connect/bind, **not** DNS hostname filtering! Hostname-specific outbound enforcement requires an egress proxy or explicit IP/port resolver and is reported as `PARTIAL` by `aurora audit`. |
| `permissions.process` | `bool` | `false` | When `false`, installs seccomp-bpf blocking `execve`, `execveat`, `fork`, `vfork` after startup. |
| `permissions.environment` | `string[]` | `[]` | Scrubs all process environment variables except explicitly allowlisted keys (plus minimal safe runtime vars if requested). |
| `limits.request_size` | size string (`B`/`KB`/`MB`) | `"1MB"` | Hard cap on HTTP request body (`max_body_bytes`). Parsed strictly into bytes; overflow rejected. |
| `limits.request_timeout` | duration string (`ms`/`s`/`m`) | `"15s"` | Deadline for request header/body processing (`408 Request Timeout` on expiry). |
| `limits.connections` | positive `int` | `1024` | Bounded connection pool (`503 Service Unavailable` shedding when saturated). |
| `limits.memory_mb` | positive `int` | `256` | Process address-space limit (`RLIMIT_AS`) when supported. |
| `limits.max_open_files` | positive `int` | `4096` | File descriptor ceiling (`RLIMIT_NOFILE`), bounded above `connections`. |

## 3. Native OS Adapter (`native/aurora_shield.h`, `native/aurora_shield.c`)

Implemented in strict C11 (`-Wall -Wextra -Werror -Wpedantic -Wconversion -Wshadow`) with zero new external dependencies (uses raw Linux syscalls):

- `aurora_shield_probe(AuroraShieldCaps *out)` — detects Landlock ABI version, `openat2`, seccomp availability, and `PR_SET_NO_NEW_PRIVS` support.
- `aurora_shield_validate_policy(const AuroraShieldLimits *limits)` — rejects invalid/overflowing limits before applying.
- `aurora_shield_scrub_env(const char *const *allowlist, size_t count)` — removes every env var not in `allowlist`.
- `aurora_shield_apply_rlimits(const AuroraShieldLimits *limits)` — applies `RLIMIT_CORE = 0`, `RLIMIT_NOFILE`, and optional `RLIMIT_AS`.
- `aurora_shield_apply_fs_landlock(...)` — restricts process FS access to declared read-only and read-write paths (returns explicit `AURORA_SHIELD_ERR_UNSUPPORTED` when unavailable).
- `aurora_shield_deny_network_landlock(...)` — applies Landlock ABI v4+ TCP bind/connect deny rules when available.
- `aurora_shield_deny_exec_seccomp(void)` — installs minimal classic BPF seccomp filter blocking `execve`, `execveat`, `fork`, `vfork` when `process = false`.

## 4. Failure Isolation

- Single-threaded `epoll` workers already prevent cross-thread data races in `arthac 0.2.0` (`str` is non-atomic RC).
- Production multi-worker deployment uses supervised prefork OS processes (`SO_REUSEPORT` + supervisor restart with backoff — `DEFERRED` to M2/post-build).
- Non-idempotent requests (`POST`, `PUT`, `PATCH`, `DELETE`) are **never** automatically retried.
- Connection slots close sockets, file descriptors, and HTTP parsers deterministically in `close_slot` and `WebServer.drop`.

## 5. `aurora audit`

`aurora audit <project> [--profile=dev|release] [--json]` inspects:
1. `WebConfig` literal assignments in `src/*.artha` (`dev_mode`, `allow_dotfiles`, `trust_proxy_headers`, `log_requests`).
2. `aurora.toml` `[permissions]` and `[limits]` (flags wildcards, writable `public/`, unbounded sizes/connections, `process = true`, hostname network rules not enforceable by kernel Landlock alone).
3. Aurora Contracts DTOs (flags secret/credential-named fields exposed in public response types).
4. Aurora AOT staticness (flags `STATIC` routes/templates touching auth/request/session state).
5. Aurora Live actions (flags state-mutating actions missing CSRF enforcement).
6. Aurora Fusion desktop policy (flags wildcard navigation origins, unrestricted capabilities, missing CSP).
7. Pinned native dependencies in `DEPS.md` (checks declared versions & flags unverified CVE database coverage).

Every audit report ends with an explicit **Coverage & Limitations** section and **never** certifies an application as "secure".
