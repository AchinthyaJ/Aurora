# Dependencies & Pinned Toolchain (`DEPS.md`)

**Policy:** Never download or execute arbitrary dependency installation scripts automatically. The table records the Linux test environment. Doctor checks compiler and llhttp versions. Verify distribution patches and security advisories before deployment.

## Pinned Compiler Toolchain

### Optional Windows desktop SDK

Windows Fusion uses [Microsoft.Web.WebView2 1.0.4443.33](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.4443.33) headers and the x64 static loader. The CLI verifies the NuGet archive SHA-256 `a570cb0767db31c525040c4f889aa32cedbd71ff92d5fc2e0e98b85f9530d44b` before extraction and ships its BSD-style Microsoft license alongside the executable. The NuGet vulnerability base and update feeds checked on 2026-12-29 contained no entry for this SDK package. The browser engine is supplied separately by the installed Evergreen Runtime. Keep that runtime updated independently. See [Windows build instructions](docs/WINDOWS.md).

### Artha

| Component | Pinned Version / Revision | Verification | License | Notes |
|---|---|---|---|---|
| `arthac` | `0.3.0` (`foundation/v0.3`, commit `a149cf55ce89f437c4c2a532fdd4cec048901a17`) | Version checked by `make check-deps`, source revision by optional `scripts/check_deps.py --strict-pin` | Apache-2.0 (`../torsu/LICENSE`) | Built from `../torsu`; LLVM `23.1.5` C API backend; matching stdlib native shims required |
| `clang` | `23.1.5` (`x86_64-pc-linux-gnu`) | Discovered by `aurora doctor --toolchain` | Apache-2.0 with LLVM Exception | Compiles `native/*.c` adapters, links `--emit-obj` output, provides ASan/UBSan runtimes |
| `mold` | System installed (`/usr/bin/mold`; `lld` fallback supported) | Discovered by `aurora doctor --toolchain` | MIT | Fast ELF linker invoked via `clang -fuse-ld=mold` |
| `pkg-config` | System installed | Discovered by `aurora doctor --toolchain` | GPL-2.0+ | Build-time discovery of native C libraries |
| `python3` | `3.14.x` (stdlib only, zero pip packages) | Optional on Linux | PSF | Reference and test harnesses, benchmarks and Windows tooling |

## Native Runtime Dependencies

| Library | Pinned Version | Discovery | License | Purpose | Security & Audit Status |
|---|---|---|---|---|---|
| `libllhttp` | `9.3.1` (`>= 9.3.0, < 10.0.0`) | `pkg-config libllhttp` (`-lllhttp`, `/usr/include/llhttp.h`) | MIT (Node.js project) | Strict RFC 9112 HTTP/1.1 parser wrapped in [native/aurora_http.c](native/aurora_http.c) | Active upstream; all lenient flags disabled (default `0`); tested with smuggling, fragmentation, and ASan/UBSan harness |
| Linux `glibc` / POSIX syscalls | System host (`x86_64-unknown-linux-gnu`) | Standard C library | LGPL-2.1+ | `socket`, `bind`, `listen`, `accept4`, `epoll`, `signalfd`, `openat`, `fstat`, `sendfile`, `clock_gettime` | Wrapped in minimal audited [native/aurora_sys.c](native/aurora_sys.c) |

The Artha standard library uses system OpenSSL (tested 4.1.0, Apache-2.0) and zlib (tested zlib-ng compatibility API 1.3.1, zlib license). The CLI uses the stdlib digest and compression APIs. The release web linker drops unused libraries with `--as-needed`. GTK 3.24.52 and WebKitGTK 2.54.2 were detected on the test desktop. These are host observations. No new vendored library or vulnerability feed is included.

## Deferred Dependencies (Not Linked in M1)

| Library | Planned Use | Status |
|---|---|---|
| `libsqlite3` | `aurora.data.sqlite` (ADR-008) | `DEFERRED` (post-M1) |
| `libpq` | `aurora.data.pg` (ADR-008) | `DEFERRED` (post-M1) |
| `libsodium` / `libargon2` | CSPRNG & Argon2id password hashing | `DEFERRED` (post-M1) |
| TLS terminator (`Caddy` / `Nginx` / `Envoy`) or audited TLS lib | HTTPS / HTTP/2 / HTTP/3 | Proxy-first recommended; native TLS `DEFERRED` |
