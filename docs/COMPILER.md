# Compiler Integration & `arthac` Audit (`COMPILER.md`)

## Native CLI audit of 2026-12-30

The Linux build uses `arthac 0.3.0 (llvm-23.1.5-c-api)`, torsu `a149cf55ce89f437c4c2a532fdd4cec048901a17`. The earlier 0.2.0 audit below describes a previous checkout. Aurora leaves the compiler untouched.

The CLI and Replay helpers exercise `artha.fs`, `path`, `string`, `alloc.vec`, `json`, `toml`, `process`, `net`, `time`, `crypto` and `compress` through compiled integration tests. The driver caches codegen units by default. `ARTHA_CACHE_DIR` selects the compiler cache. Aurora's AOT asset cache has a separate project-local directory. `--emit-obj` requires external linking. The Makefile builds the matching stdlib C shims into an archive and uses Clang to link with libllhttp. No compiler-specific Aurora extension is needed.

### Reproduced compiler limitation

The following isolated input produced exit 139 from `arthac /tmp/large.artha --verify-ir --opt=dev --emit-obj -o /tmp/large.o` on this host. This is a failing compiler reproducer.

```artha
fn int main():
    u8[65536] body = [0u8; 65536]
    return body[0usize] as int
```

Aurora uses checked `Vec[u8].try_reserve` storage for opt-in capture. A general compiler improvement would lower large repeated initializers with bounded stack usage or diagnose the size without crashing. The precise compiler failure site remains unverified.

## Earlier compiler audit

**Status:** Re-audited `2026-12-27` against `../torsu` branch `foundation/v0.3`, commit **`e3297665ec7951b42582a6f85c7161fbb7311246`** (`arthac 0.2.0`, LLVM `23.1.5` C API, `x86_64-unknown-linux-gnu`). Working tree clean. All **67** workspace tests pass (`0` failed, `0` ignored), including Phase A, Phase D, and Phase G suites. **No changes were made to `arthac`.**

## 1. Compiler Revisions Observed

- Earlier doc snapshot: `v0.2.0` (`32f42b3`).
- **Pinned Aurora revision:** `foundation/v0.3` (`e3297665ec7951b42582a6f85c7161fbb7311246`), adding:
  - `e59a00e` (**Phase A**): Memory safety, `Drop`-element `Vec[T]`/`Box[T]`/`__Grow[T]`, checked allocations (`try_with_capacity`, `try_reserve`, `try_push`, `try_new`), enum payload drop glue, reverse-order struct field drop, ZST safety, `--sanitize=address|undefined|thread` directly on Artha code, `LD_PRELOAD` OOM recovery, `MSG_NOSIGNAL`/RAII `TcpListener`/`TcpStream`.
  - `cb8ee7f` (**Phase G**): `FileId`-scoped module symbol tables (`ModuleEnv`), deterministic mangling (`__artha_m<file_id>_<name>`), selective imports (`import mod (foo, bar as baz)`), ambiguity rejection (`E0659`), diamond/alias `FileId` caching fix, per-argument `mono.rs` spans.
  - `e329766` (**Phase D**): Prefix `try expr` propagation (`Result[T, E]`/`Option[T]`) with reverse-order `Drop`, value-producing `match` in HIR/AIR, checked locale-independent `stdlib/artha/parse.artha`, `io_error_message`/`net_error_message`.

## 2. Verified Prerequisite Matrix (`arthac` `e329766`)

Classifications follow the Aurora foundation audit scale: `VERIFIED`, `PARTIAL`, `MISSING`, `BLOCKED`, `UNSAFE`.

| Prerequisite | Classification | Verified Evidence (`../torsu`) | Aurora Impact & Approach |
|---|---|---|---|
| **LLVM codegen & `--emit-obj`** | `VERIFIED` | `--smoke-llvm` emits 528B ELF64 via `libLLVM-23.so`; `--emit-obj` links cleanly with `clang -fuse-ld=mold` in both `--opt=dev` and `--opt=o3` with `--verify-ir` | Used in Milestone 1A build pipeline |
| **Direct Artha ASan & UBSan** | `VERIFIED` | `--sanitize=address,undefined` compiles and executes Artha + C combined binaries (`prereq_bin` + `phase_a_safety.rs`); zero leaks/UB | Run in Milestone 1A–1F sanitizer suites |
| **Drop collections & OOM checks** | `VERIFIED` | `Vec[T]`/`Box[T]`/`__Grow[T]` safely drop non-`Copy` elements in reverse order (`drop:2`, `drop:1` verified under ASan+LSan); `try_with_capacity`/`try_reserve`/`try_push`/`try_new` check `isize::MAX` overflow & `NULL` | Safe for Aurora buffers, routers, and resource wrappers |
| **Module isolation & selective imports** | `VERIFIED` | `phase_g_modules.rs` + prereq test: identical private names (`helper`, `VAL`) coexist cleanly across `mod_a`/`mod_b`; `import mod (compute as compute_a)` works; ambiguity rejected (`E0659`) | Clean `src/web`, `src/assets`, `src/ui`, `src/security`, `src/data` modules |
| **Prefix `try expr` & checked parsing** | `VERIFIED` | `phase_d_errors.rs` + prereq test: `try parse_i64(a)` propagates `ParseError` without aborting; `parse_i64`/`parse_i32`/`parse_u64`/`parse_u32`/`parse_bool`/`parse_f64` reject invalid/NaN/Inf/overflow | Safe untrusted-input parsing (never call aborting `int(s)`) |
| **SysV AMD64 `extern "C"` ABI** | `VERIFIED` | `#[repr(C)]` `Span { u32 off, u32 len }` + raw pointers pass cleanly across Artha ↔ C under `dev`+ASan+UBSan and `o3` | Backs `native/aurora_http.c` & `native/aurora_sys.c` |
| **Non-blocking sockets, `epoll`, `openat`, `sendfile`, `signalfd`** | `MISSING` | `stdlib/artha/net.artha` is blocking IPv4 loopback-only (`backlog=16`, no timeouts, no `epoll`, no `O_NONBLOCK`); `fs.artha` lacks `openat`/`O_NOFOLLOW`/`fstat`/`sendfile`/`readdir` | Thin audited POSIX adapter [native/aurora_sys.c](../native/aurora_sys.c) |
| **CLI linker flags (`-l`/`-L`/extra `.o`)** | `MISSING` | `crates/artha-cli/src/main.rs` has no `-l`, `-L`, or extra object inputs; `--emit-obj` forces `cgu=1` | `src/cli/aurora.py` / `Makefile` runs `arthac --emit-obj` + `clang -fuse-ld=mold` |
| **Function pointers (`FnPtr`) & closures** | `MISSING` | No `FnPtr`, indirect calls, or closures in `artha-syntax`/`artha-sema`/`artha-ir` | Route-ID table + `match(route_id)` dispatch (`ADR-003`); pull-style `llhttp` C adapter (`ADR-001`) |
| **`Map[K, V]`, `Set[T]`, `interface`** | `MISSING` | `MapLit` rejected `E0412`; `interface` rejected `E0099` in `artha-sema` | Bounded open/linear tables over `(off, len)` spans; concrete structs/enums |
| **Value-producing `match` in parser** | `PARTIAL` | HIR/AIR lowered `HirExprKind::Match` fixed in Phase D, **but** syntax parser rejects `int x = match(...):` (`expected expression, found KwMatch`) | Use statement `match(...)` with local assignment |
| **Strings & UTF-8 helpers** | `PARTIAL` | Immutable UTF-8 `str` with `as_slice()`, checked literals, `output("...{x}...")`. **Missing:** concat, slice/trim/find/split, `str == str`, standalone interpolation | Operate on `u8[]`/`Slice[u8]` buffers (`HtmlWriter`, `JsonWriter`, byte comparison helpers) |
| **Multi-threading, atomics, `Send`/`Sync`** | `UNSAFE` (for cross-thread sharing) / `MISSING` | `str` RC in `prelude/str.artha` is explicitly non-atomic (*"Strings are single-threaded"*). No `std.thread`, `std.sync`, or `Send`/`Sync` | Strictly single-threaded `epoll` worker (`ADR-002`); **do not** share `str` across threads |
| **Non-escaping views (`Slice[T]`, `MutSlice[T]`, `Str`)** | `PARTIAL` | Cannot be stored in structs/enums/heap containers (`E0410`) by design | Store `(off, len)` `Span` structs pointing into owned `u8[]` buffers (`ADR-007`) |
| **Resource embedding & `comptime`** | `MISSING` | Only primitive `const` folding exists; no `comptime` codegen or `include_bytes` | Build-time template compiler in `src/cli/aurora.py`; optional asset embedding via ELF `.rodata` |
| **Incremental compilation / build cache** | `MISSING` | Full graph recompile per invocation | Fast parallel multi-CGU builds (when not `--emit-obj`) + cached C object compilation |
| **Target platforms** | `PARTIAL` | `x86_64-unknown-linux-gnu` only; no `wasm32`, `aarch64`, macOS, or Windows | Target Linux `x86_64`; `wasm32` remains `DEFERRED` |

## 3. CLI Flags Verified (`arthac 0.2.0` @ `e329766`)

`--opt=dev|lean|o2|o3`, `--target-cpu=<cpu>`, `--sanitize=address|undefined|thread`, `--cgu=<n>`, `--verify-ir`, `--emit-air`, `--emit-llvm`, `--emit-obj`, `--timings`, `--timings-json`, `--run`, `--verbose-errors`, `--smoke-llvm`, `--version`.

## 4. General-Purpose Upstream `arthac` Proposals (Still Needed)

No Aurora-specific hacks are proposed for `arthac`. Previously tracked proposals that **landed** in `e329766` are marked `LANDED`:

| Proposal | General-Purpose Feature | Status |
|---|---|---|
| **C-01** | Linker flags (`-l<lib>`, `-L<dir>`, extra `.o`/`.a`) & multi-CGU `--emit-obj` | `PROPOSED` |
| **C-02** | First-class `FnPtr` + non-capturing callbacks | `PROPOSED` |
| **C-03** | Per-module symbol tables + selective imports + `FileId` caching | `LANDED` (`cb8ee7f`) |
| **C-04** | `Drop`-element `Vec[T]`/`T[]`/`__Grow[T]` + checked alloc/OOM | `LANDED` (`e59a00e`) — `Map[K, V]`/`Set[T]` still `PROPOSED` |
| **C-05** | `str` ops (`==`, slice, concat, `StringBuilder`), standalone interpolation, thread-safe `str` | `PROPOSED` |
| **C-06** | `interface` / `implements` static dispatch | `PROPOSED` |
| **C-07** | Prefix `try expr` + checked `artha.parse` (`parse_i64`, `parse_f64`, etc.) | `LANDED` (`e329766`) |
| **C-08** | `std.thread`, `std.sync`, atomics, `Send`/`Sync` | `PROPOSED` |
| **C-09** | `comptime` evaluation & typed codegen | `PROPOSED` |
| **C-10** | Static resource embedding primitive | `PROPOSED` |
| **C-11** | Incremental compilation cache | `PROPOSED` |
| **C-12** | Parallel frontend + AIR escape/alloc optimizations | `PROPOSED` |
| **C-13** | Optional `wasm32-unknown-unknown` / WASI target | `DEFERRED` |
| **C-14** | `--diagnostics-json` CLI flag | `PROPOSED` |
| **C-15** | Parse `match(...)` as an RHS expression (HIR/AIR already supports value-producing `match`) | `PROPOSED` |
| **C-16** | Non-blocking socket/epoll & `openat`/`O_NOFOLLOW`/`fstat`/`sendfile` stdlib primitives | `PROPOSED` |
| **C-17** | Bulk `fread` copy in `stdlib/artha/fs.artha` (replace byte-by-byte loop) | `PROPOSED` |
| **C-18** | General-purpose type/struct/enum metadata export (`arthac --emit-schema --format=json`) for tooling, docs, serialization, and contract verification | `PROPOSED` |
| **C-19** | Pure, bounded `comptime` evaluation + `include_bytes` static resource embedding for build-time codegen without external wrappers | `PROPOSED` |

## 5. Sandbox Audit Note (`2026-12-28`)

During the flagship architecture & implementation pass, `/home/achinthyaj/.local/bin/arthac` resolved to a symlink targeting `../torsu/target/release/arthac`, which was **not mounted inside the execution sandbox**. Consequently:
- Prebuilt Artha binaries (`build/unit/test_aurora_core_{dev,o3}`, `build/san/test_aurora_core_san`, `build/dev/*`, `build/release/*`) executed and passed all unit, sanitizer, and end-to-end integration tests.
- Native C11 adapters (`native/aurora_http.c`, `native/aurora_sys.c`, `native/aurora_shield.c`, `native/aurora_fusion.c`) compiled with `clang -Wall -Wextra -Werror` and passed ASan/UBSan test suites directly.
- Newly added `.artha` files or edits require re-running `make test` with `arthac` accessible on the host before marking Artha-side compilation `IMPLEMENTED`.
