# Security Architecture & Threat Model (`SECURITY.md`)

## Native tooling trust boundaries

Build only trusted local projects and use a trusted compiler, dependency search path and Aurora checkout. The installed symlink and optional `AURORA_HOME` select executable build logic. Web `run` and `dev` clear the environment, forward permitted names and set server controls on initial launch and reload. A manifest audit cannot prove runtime sandbox enforcement. Explicitly activate the Linux Shield adapter where required.

Treat imported reports, including HTML, screenshots and manifests, as untrusted. The standalone Fusion Inspector (`aurora-inspector`) renders escaped text and validated PNGs using installed files, with process-isolated decoding and zero TCP ports. Environment reconstruction never downloads dependencies from report URLs, never executes report commands, and never modifies the host installation. The local reproduction harness contains a digest and allowlisted options. Never compile a harness received from someone else. Checksums alone cannot authenticate source. Namespace isolation blocks external networking and verifies `RLIMIT_AS`, `RLIMIT_NPROC`, `RLIMIT_FSIZE`, `RLIMIT_CPU`, and `sched_setaffinity` before running the replayed web app. Its local filesystem remains accessible according to the user's permissions, so use disposable application data. See [Replay](REPLAY.md) for capture policy and limitations.

**Status:** `PARTIAL` (M1 HTTP parser limits, `openat`/`O_NOFOLLOW` confinement, context-aware escaping, and default headers `IMPLEMENTED`; Linux OS isolation adapter in [native/aurora_shield.c](../native/aurora_shield.c) and manifest-aware `aurora audit` in [SHIELD.md](SHIELD.md); immutable Replay privacy policy `immutable-strict-v1` in [PRIVACY.md](PRIVACY.md) `IMPLEMENTED`; auth/sessions/CSRF middleware `DEFERRED` post-M1).

> **Independent review required:** Aurora does not claim absolute security or immunity from all vulnerabilities. Independent human security review is required before claiming production-grade security for Replay or Inspector.

## Replay Threat Model & Security Regression Policy

| Threat | Defense | Verification |
|---|---|---|
| Prohibited hardware/OS/clock/path leakage | Collectors removed from `envsnap.artha` & `aurora_fusion.c`; centralized allowlist in `privacy_policy.artha` | Adversarial export & legacy-strip suite |
| Config / CLI / IPC privacy bypass | `main.artha` refuses bypass flags (exit `2`); `manifest.artha` refuses bypass keys & `auto_send`/`auto_upload`; `aurora_replay_send_run()` unconditionally refuses | Flag & manifest refusal checks |
| PNG ancillary metadata / masking failure | `replay_capture.artha` always re-encodes via `mask_png()` and re-decodes to prove blank masked pixels | `tEXt` refusal + `pHYs` strip test |
| Malformed / tampered / symlinked `.aurbug` | Constant-time SHA-256 trailer, `JsonOptions.strict()` (duplicate-key rejection), allowed entry names, `O_NOFOLLOW`, bounded sizes | `test_replay.py`, `test_replay_ui.c` (ASan/UBSan), adversarial script |
| HTML/XSS injection in offline report/Inspector | Strict CSP (`default-src 'none'; ... frame-ancestors 'none'`), HTML escaping, `textContent`-only DOM rendering, zero external resources | Export HTML escape test + `aurora-inspector --decode` |
| Unauthorized report transmission | No outbound sockets in Inspector; `aurora_replay_send_run()` hardcoded `AURORA_REPLAY_ERR_REFUSED` | Native ASan/UBSan send-refusal test |
| Temporary storage persistence | `0700`/`0600` private dirs/files, cancel-export deletion, exit cleanup, `SIGTERM`/`SIGINT` cleanup in Inspector | `test_replay_ui.c` + code audit |

### Vulnerability Reporting

Report suspected security or privacy regressions privately to the repository maintainers with reproduction steps and affected component/version rather than posting unredacted reports publicly. Include only synthetic test data.

## 1. Threat Model

Aurora defends web applications exposed to untrusted browsers, bots, and hostile network clients against:

| Threat | Primary Attack Vector | Architectural Defense |
|---|---|---|
| **HTTP request smuggling / desync** | Conflicting `Content-Length` & `Transfer-Encoding`, obs-fold, malformed chunking | Mature C parser (`ADR-001`) + strict RFC 9112 rejection (`400`) + fuzzing |
| **DoS / resource exhaustion** | Slowloris, slow POST, huge headers/bodies, deep JSON, connection floods | Bounded connection pool, hard header/URL/body/JSON caps, per-phase timeouts, `503` shedding |
| **Path traversal & info disclosure** | `../../etc/passwd`, `%2e%2e`, symlinks escaping root, `.env`/`.git` | Canonicalize & verify root prefix, `openat` + `O_NOFOLLOW` / `fstat` regular-file check, reject NUL & dotfiles |
| **Cross-Site Scripting (XSS)** | Unescaped user input in HTML text, attributes, URLs, or `<script>` JSON | Context-aware auto-escaping in `aurora.ui` (`UI.md` §1); explicit `raw_trusted` opt-in |
| **Cross-Site Request Forgery (CSRF)** | Forged state-changing requests using ambient cookies | `SameSite=Lax` default cookies + synchronizer CSRF token + `Origin`/`Sec-Fetch-Site` check (`M2+`) |
| **SQL injection** | Concatenated user input in SQL strings | Parameterized-only query API (`DATA.md` §3); no string-concat execution helper |
| **Session hijacking / fixation** | Predictable IDs, XSS cookie theft, HTTP downgrade, stale pre-auth IDs | OS CSPRNG IDs (≥128-bit entropy, hashed at rest), `HttpOnly`, `Secure`, rotate ID on login |
| **Clickjacking / MIME sniffing / downgrade** | Missing HTTP security headers | Safe default response headers (`nosniff`, `Referrer-Policy`, `frame-ancestors`, HSTS when TLS) |
| **Memory corruption / UB** | Unsafe C FFI, buffer overflows, non-atomic cross-thread RC | Minimal audited `unsafe:` adapters, bounds-checked `Slice[u8]`, single-threaded `epoll` workers, ASan/UBSan tests |
| **Crash-loop DoS (`panic=abort`)** | Malformed integer/UTF-8/index causing `abort()` | `Result[T, E]` everywhere on untrusted input; forbid aborting `int(str)`/`uint(str)` in request paths |
| **Host header / open redirect** | Untrusted `Host` / `X-Forwarded-*` spoofing | Ignore `X-Forwarded-*` unless `trust_proxy_headers` explicitly lists trusted proxy IPs/CIDRs; validate redirect targets |
| **Supply-chain / CVEs** | Unpatched C/TLS/DB libraries or bloated dependencies | Minimal dependency list, pinned versions, checksum verification, regular CVE scans |

## 2. Secure Defaults

### HTTP Security Headers (applied by default on HTML responses)
- `X-Content-Type-Options: nosniff`
- `Referrer-Policy: strict-origin-when-cross-origin`
- `X-Frame-Options: DENY` (or configurable `SAMEORIGIN` / CSP `frame-ancestors`)
- Conservative baseline `Content-Security-Policy` template (e.g., `default-src 'self'; object-src 'none'; base-uri 'self'`) — customizable per app without disabling escaping.
- `Strict-Transport-Security: max-age=31536000; includeSubDomains` **only** when served over verified HTTPS (never emit unconditionally on plain HTTP localhost dev).

### Session & Cookie Defaults (`M2+`, `DEFERRED` from M1)
- Cookie attributes: `HttpOnly; Secure; SameSite=Lax; Path=/` (dev HTTP localhost explicitly relaxes `Secure` only in dev mode).
- Session IDs generated via OS CSPRNG (`getrandom(2)` on Linux, checked error return — **never** custom PRNG or `rand()`).
- Minimum 128–256 bits of entropy, base64url-encoded opaque token.
- Store SHA-256 hash of session token server-side so DB read leaks do not immediately yield live sessions.
- Regenerate session ID on privilege change (login/password change) and enforce both idle expiration and absolute lifetime.
- Constant-time comparison (`crypto_verify` / `CRYPTO_memcmp` from vetted library) for CSRF tokens, HMACs, and session tokens.

### CSRF Protection (`M2+`)
- Applies to all cookie-authenticated state-changing methods (`POST`, `PUT`, `PATCH`, `DELETE`).
- Defense-in-depth:
  1. `SameSite=Lax` cookie attribute.
  2. `Origin` / `Referer` / `Sec-Fetch-Site` check against configured canonical host.
  3. Per-session CSPRNG CSRF token verified in constant time (hidden form field or `X-CSRF-Token` header).
- Bearer-token-only stateless APIs do not rely on ambient cookies (exempt from CSRF when no cookie auth is used).

### Path Traversal Prevention (`M1`, mandatory)
Before opening any static file in `aurora.assets`:
1. Reject paths containing NUL bytes (`\0`), backslashes (`\`), or dot-segments (`.`, `..`) — both raw and after **single** percent-decoding.
2. Reject double-encoded ambiguities (`%252e`, `%252f`).
3. Reject dotfiles/dot-directories (leading `.`) unless explicitly allow-listed (`allow_dotfiles = false` default).
4. Resolve relative to an open root directory fd using Linux `openat` + `O_NOFOLLOW` per component (or `openat2` with `RESOLVE_BENEATH` where available on modern Linux kernels) — eliminates TOCTOU symlink escape races!
5. Call `fstat` and confirm `S_ISREG` (regular file only — never serve directories, FIFOs, sockets, or device nodes!).

### Request Size & Duration Limits (`M1`, mandatory)
Hard defaults defined in [SERVER.md](SERVER.md) §4 (`max_connections`, `max_header_bytes`, `max_headers`, `max_url_bytes`, `max_body_bytes`, `max_json_depth`, header/body/write/idle timeouts, `max_requests_per_conn`). Every limit is checked **before** allocating or processing.

## 3. Cryptography & TLS Policy (Principle 7)

- **Never implement custom:** AES, ChaCha20, SHA, HMAC, Argon2, bcrypt, TLS, JWT signing, or CSPRNG.
- **TLS termination strategy:**
  - **Recommended initial production topology:** Terminate TLS 1.2/1.3 (and HTTP/2/3) at a mature reverse proxy (`Caddy`, `Nginx`, `Envoy`) in front of Aurora bound to loopback/private socket ([DEPLOYMENT.md](DEPLOYMENT.md)).
  - **Future native TLS option:** Link an audited TLS library (e.g., `OpenSSL` / `rustls-ffi` / `mbedTLS` — decision deferred to a future TLS ADR) with modern cipher suites only, TLS 1.2+ floor (TLS 1.3 preferred), automated cert reload, and strict hostname verification on outbound client connections.
- **Password hashing (`M2+`):** Argon2id via vetted library (`libsodium` or `libargon2`) with tunable memory/time/parallelism parameters.

## 4. Input Validation Rules

- Validate length, UTF-8 validity, character class, and numeric range at system boundaries.
- Return structured `400`/`422` responses with safe error messages — never reflect raw stack traces, SQL errors, file paths, or secret env vars in production responses.
- Sanitize log fields against CRLF / log-injection attacks.

## 5. Dependency & Vulnerability Management

- Maintain a minimal inventory (`DEPS.md` once dependencies are added) recording exact version/commit, SHA-256 checksum, license, purpose, and upstream security contact.
- Prefer well-maintained MIT/Apache-2.0/BSD libraries with active security response.
- Pin exact versions; rebuild and verify after security patches.
- Run CI builds of C FFI adapters with AddressSanitizer (`ASan`) and UndefinedBehaviorSanitizer (`UBSan`) plus continuous parser fuzzing ([TESTING.md](TESTING.md)).
