# Performance Philosophy & Optimization Principles (`PERFORMANCE.md`)

**Status:** `PARTIAL` (M1 baseline recorded in [BENCHMARKS.md](BENCHMARKS.md); AOT build-time optimization pipeline specified in [AOT.md](AOT.md); Live payload budget tracked in [LIVE.md](LIVE.md)).

## 1. Core Philosophy

Aurora aims to be a **low-overhead native web framework** whose speed comes from mechanical sympathy and clean architecture — **never** from sacrificing correctness, security limits, or readability.

- **Measure first, optimize second.** No speculative lock-free queues, custom allocators, or SIMD hacks before profiling proves a bottleneck.
- **No claims without data.** Principle 9 forbids declaring Aurora "faster than X" without reproducible measurements.
- **Zero hidden costs.** Unused modules (DB, templates, realtime, sessions) compile out completely via `arthac`'s dead code elimination and modular imports.

## 2. Structural Performance Principles

| Area | Design Principle | Mechanism |
|---|---|---|
| **Connection handling** | Avoid thread-per-connection memory bloat & context switching | Non-blocking `epoll` event loop per worker + optional `SO_REUSEPORT` prefork (`ADR-002`) |
| **Concurrency & backpressure** | Graceful degradation under saturation | Bounded `max_connections` pool, listen backlog, per-phase deadlines, early `503` shedding |
| **Allocations & copying** | Minimize per-request `malloc`/`free` and buffer copies | Reusable per-connection `u8[]` buffers + integer `(off, len)` spans (`ADR-007`); `HtmlWriter`/`JsonWriter` write straight into response buffer |
| **Static files** | Keep bytes out of user-space buffers | `sendfile(2)` zero-copy path for regular files; pre-compressed `.br`/`.gz` siblings generated at build time; `ETag`/`304` |
| **HTTP parsing** | Single-pass zero-copy parsing | Pull-based C parser (`picohttpparser` or `llhttp`, `ADR-001`) returning offsets into read buffer |
| **Routing** | Avoid linear scans & string allocations | Radix/segment trie lookup returning `u32` route ID -> direct `match` jump table (`ADR-003`) |
| **Serialization & templates** | No dynamic `Value` boxing or runtime template AST | Streaming `JsonWriter`; build-time compiled `.aurora.html` templates emitting direct bytes (`ADR-004`, `ADR-005`) |
| **Syscall batching** | Reduce kernel transitions on hot responses | Format status line + headers + small body in one buffer or `writev`; keep-alive reuse |
| **Memory ownership** | Predictable RSS, zero GC pauses | Artha MVS Option B deterministic `Drop`; shrink oversized scratch buffers back to baseline after large requests |
| **Graceful shutdown** | Zero dropped in-flight responses | `signalfd`/self-pipe drain loop, close idle sockets immediately, finish active responses |
| **Sustained stability** | No leaks, fd exhaustion, or fragmentation drift | Track RSS & open fd count over long soak runs; recycle connections via `max_requests_per_conn` |

## 3. Initial Verification Targets (Hypotheses, NOT Claims)

These are **engineering sanity checks** to evaluate after M1 benchmarking — **not** claimed achievements:

- **Correctness parity first:** 0% error rate under sustained valid load; 100% safe rejection of malformed/oversized requests.
- **No memory growth:** Flat RSS and open-fd count across sustained keep-alive soak runs (e.g., 10–30 minutes).
- **Competitive native profile:** Track Aurora's gap vs representative C/Rust/Go/Python baselines under identical semantics (`BENCHMARKS.md`), specifically attributing overhead to:
  1. HTTP parsing / syscall loop.
  2. Buffer copies / allocator calls (e.g., `u8[]` growth or `str` RC churn).
  3. Routing & response header serialization.
  4. `arthac` LLVM codegen (`--opt=o3`, `--cgu=...`).
- **Lean Model A footprint:** Static-only binary should stay compact with fast cold startup (<tens of ms).

## 4. Optimization Workflow

1. Record baseline using [BENCHMARKS.md](BENCHMARKS.md) (with exact toolchain, CPU governor, flags, RSS, p50/p95/p99).
2. Capture CPU flamegraph (`perf record` / `perf report`) and allocation trace (`heaptrack` / `dhat` or wrapper counters).
3. Identify the single top bottleneck by wall-time share.
4. Change one thing (keeping all security checks enabled!).
5. Re-run correctness tests, security tests, and full benchmark suite; keep the change only if the win exceeds measurement noise and complexity is justified.
6. If a bottleneck lives in `arthac` codegen rather than Aurora, report it with `--timings-json` evidence as a general-purpose improvement in [COMPILER.md](COMPILER.md).

## 5. Known Early Performance Caveats (`arthac 0.2.0`)

- `stdlib/artha/fs.artha`'s `read_into` copies byte-by-byte from a 1 KiB buffer — Aurora's static asset path must use `sendfile` / bulk `read` instead.
- `str` uses heap allocation + refcounting for dynamic strings — keep hot request/response paths on reusable `u8[]` / `Slice[u8]` buffers.
- `arthac` lacks incremental build caching — `aurora dev` compile time for large apps depends on parallel multi-CGU builds until `C-11` lands.
