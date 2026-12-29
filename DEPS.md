# Dependencies & Pinned Toolchain (`DEPS.md`)

**Policy:** Never download or execute arbitrary dependency installation scripts automatically. All native dependencies and compiler revisions are pinned, version-checked at build time, and audited for license and security posture.

## Pinned Compiler Toolchain

### Optional Windows desktop SDK

Windows Fusion uses [Microsoft.Web.WebView2 1.0.4443.33](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.4443.33) headers and the x64 static loader. The CLI verifies the NuGet archive SHA-256 `a570cb0767db31c525040c4f889aa32cedbd71ff92d5fc2e0e98b85f9530d44b` before extraction and ships its BSD-style Microsoft license alongside the executable. The NuGet vulnerability base and update feeds checked on 2026-12-29 contained no entry for this SDK package. The browser engine is supplied separately by the installed Evergreen Runtime. Keep that runtime updated independently. See [Windows build instructions](docs/WINDOWS.md).

### Artha

| Component | Pinned Version / Revision | Verification | License | Notes |
|---|---|---|---|---|
| `arthac` | `0.2.0` (`foundation/v0.3`, commit `e3297665ec7951b42582a6f85c7161fbb7311246`) | Checked by `scripts/check_deps.py` & `Makefile` | Apache-2.0 (`../torsu/LICENSE`) | Built from `../torsu`; LLVM `23.1.5` C API backend; 67/67 workspace tests verified passing 2026-12-27 |
| `clang` | `23.1.5` (`x86_64-pc-linux-gnu`) | Checked by `scripts/check_deps.py` | Apache-2.0 with LLVM Exception | Compiles `native/*.c` adapters, links `--emit-obj` output, provides ASan/UBSan runtimes |
| `mold` | System installed (`/usr/bin/mold`; `lld` fallback supported) | Checked by `scripts/check_deps.py` | MIT | Fast ELF linker invoked via `clang -fuse-ld=mold` |
| `pkg-config` | System installed | Checked by `scripts/check_deps.py` | GPL-2.0+ | Build-time discovery of native C libraries |
| `python3` | `3.14.x` (stdlib only, zero pip packages) | Checked by `scripts/check_deps.py` | PSF | Runs `src/cli/aurora.py`, build-time template compiler, test & benchmark harnesses |

## Native Runtime Dependencies

| Library | Pinned Version | Discovery | License | Purpose | Security & Audit Status |
|---|---|---|---|---|---|
| `libllhttp` | `9.3.1` (`>= 9.3.0, < 10.0.0`) | `pkg-config libllhttp` (`-lllhttp`, `/usr/include/llhttp.h`) | MIT (Node.js project) | Strict RFC 9112 HTTP/1.1 parser wrapped in [native/aurora_http.c](native/aurora_http.c) | Active upstream; all lenient flags disabled (default `0`); tested with smuggling, fragmentation, and ASan/UBSan harness |
| Linux `glibc` / POSIX syscalls | System host (`x86_64-unknown-linux-gnu`) | Standard C library | LGPL-2.1+ | `socket`, `bind`, `listen`, `accept4`, `epoll`, `signalfd`, `openat`, `fstat`, `sendfile`, `clock_gettime` | Wrapped in minimal audited [native/aurora_sys.c](native/aurora_sys.c) |

## Deferred Dependencies (Not Linked in M1)

| Library | Planned Use | Status |
|---|---|---|
| `libsqlite3` | `aurora.data.sqlite` (ADR-008) | `DEFERRED` (post-M1) |
| `libpq` | `aurora.data.pg` (ADR-008) | `DEFERRED` (post-M1) |
| `libsodium` / `libargon2` | CSPRNG & Argon2id password hashing | `DEFERRED` (post-M1) |
| TLS terminator (`Caddy` / `Nginx` / `Envoy`) or audited TLS lib | HTTPS / HTTP/2 / HTTP/3 | Proxy-first recommended; native TLS `DEFERRED` |
