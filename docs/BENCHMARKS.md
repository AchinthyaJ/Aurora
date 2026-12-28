# Reproducible Benchmark Methodology (`BENCHMARKS.md`)

**Status:** `IMPLEMENTED` (`ADR-012` ratified 2026-12-27; baseline M1 run recorded in [benchmarks/results/latest.jsonl](../benchmarks/results/latest.jsonl)). Hardware-pinned multi-trial Rust/Go/Nginx baselines remain `DEFERRED`.

## 0. Recorded Baseline (Fresh Rebuild, 2026-12-28, Linux 7.3.4-1-cachyos x86_64, 12 CPUs)

> **Toolchain:** `arthac 0.2.0 (llvm-23.1.5-c-api)` commit `e3297665ec7951b42582a6f85c7161fbb7311246`, `clang 23.1.5`, `mold`, `libllhttp 9.3.1`, `python3 3.14.10`.
> **Caveats:** Single-trial dev-machine run (not yet `taskset`-pinned or multi-trial rotated). Note that both Aurora and the Python 3 stdlib `ThreadingHTTPServer` baseline ran ~3× faster than the earlier 2026-12-27 snapshot due to host CPU load/clock state; both sides were measured back-to-back in the same run with identical status, security headers, and body bytes. Raw artifact: [benchmarks/results/latest.jsonl](../benchmarks/results/latest.jsonl).

- **Fresh release binary sizes:** `static-site` `106,040 B`, `fullstack-app` `130,032 B`, `artha-ui-app` `144,392 B`, `bench_app` `131,312 B`, `showcase` (`--web`, zero GTK/WebKit) `311,688 B`, `showcase-desktop` (`--desktop` WebKit2GTK 4.1 shell) `29,400 B`
- **Cold startup (20 trials, `bench_app /health`):** median **`1.63 ms`** (min `1.44 ms`, max `2.30 ms`)
- **RSS (`bench_app`):** idle **`2,396 KiB`**, post-load **`2,560 KiB`**
- **Aurora Live JS payload (`src/live/aurora-live.js`):** **`3,310 B` raw / `1,272 B` gzip** (`0 B` on static pages)

| Workload | Aurora req/s | Aurora p50 (µs) | Aurora p95 (µs) | Aurora p99 (µs) | Python stdlib req/s | Python p50 (µs) | Errors |
|---|---:|---:|---:|---:|---:|---:|---:|
| `/plaintext` (`c=16`, 8,000 req) | 52,038.8 | 246.7 | 666.6 | 925.7 | 7,825.8 | 1,820.1 | 0 |
| `/json` (`c=16`, 8,000 req) | 44,909.1 | 286.3 | 767.8 | 1,129.6 | 7,146.8 | 2,020.9 | 0 |
| `/users/42/posts/99` (50+ routes) | 46,029.8 | 283.6 | 746.5 | 1,011.8 | 6,940.0 | 2,097.8 | 0 |
| `/ssr` (50 escaped rows) | 34,954.3 | 445.7 | 512.6 | 593.3 | 5,382.2 | 2,659.2 | 0 |
| `/small_1k.css` | 39,435.1 | 351.1 | 773.4 | 1,020.3 | 5,459.5 | 2,659.7 | 0 |
| `/medium_64k.js` | 20,619.7 | 644.4 | 1,503.1 | 2,224.6 | 3,824.8 | 3,807.1 | 0 |
| `/large_1m.bin` (`c=4`, 200 req) | 784.3 | 4,556.6 | 7,649.9 | 9,817.5 | n/a | n/a | 0 |

## 0b. Aurora Fusion — Fugo Desktop Showcase (`examples/fugo-desktop`, 2026-12-28)

- **Native binary:** `63 KiB` (`build/release/fugo-desktop`, compiled by `arthac 0.2.0 --opt=o3 --verify-ir` + `aurora_fusion.c` + `aurora_sys.c` + `mold`)
- **Frontend assets (AOT-optimized):** `592,578 B` total (`bg-sunset.jpg` `540 KiB`, `index.html` `13 KiB`, `app.css` `16 KiB`, `app.js` `15 KiB`, `fugo-icon.svg` `588 B`)
- **Open TCP ports:** **`0`** (local assets served via confined `aurora://app` custom URI scheme)
- **100-cycle startup/shutdown reliability (Wayland):** **`100/100` succeeded, `0` failures, `0` orphaned processes**, total `52.8 s`
  - `gtk_init`: min `31.36 ms`, median **`37.49 ms`**, p95 `48.02 ms`, max `51.38 ms`
  - `webview_init`: min `96.65 ms`, median **`111.28 ms`**, p95 `136.61 ms`, max `140.94 ms`
  - `load_committed`: min `218.05 ms`, median **`251.44 ms`**, p95 `299.66 ms`, max `332.68 ms`
  - **`app_ready` (first interactive frame):** min `282.30 ms`, median **`322.53 ms`**, p95 `387.89 ms`, max `414.08 ms` (target `< 500 ms`)
- **X11 / XWayland single run:** `app_ready` **`362.51 ms`**, `borderless_active=1`, `0` open TCP ports
- **Whole process-tree RSS (3 processes, incl. WebKit):** **`490,860–534,856 KiB`** (`479.4–522.3 MiB`): host `~194–203 MiB` (incl. mapped GTK/WebKit shared libs), `WebKitNetworkProcess` `~70 MiB`, `WebKitWebProcess` `~227–260 MiB`
- **Steady idle CPU (3 s, whole tree):** **`8.33%` of 1 core** (honest note: above ideal `< 1%` target; suspect WebKitGTK compositor/blur overhead — profile before optimizing)

## 1. Benchmark Contract (Apples-to-Apples Rules)

Every published benchmark run MUST:

1. **Enforce identical semantics & security checks across all frameworks:**
   - Identical HTTP status, headers, `Content-Length`, and response bytes (verified via automated parity check before timing!).
   - Keep-alive enabled identically (plus an optional separate non-keep-alive run).
   - Identical request size limits, timeouts, path-traversal checks (static workload), HTML auto-escaping (template workload), valid RFC 8259 JSON encoding (JSON workload), and parameterized queries (DB workload).
   - Identical access-logging setting (run **logging off** as primary throughput baseline; optionally report **logging on** separately).
2. **Pin hardware & environment:**
   - Dedicated/idle machine; record CPU model, core count, RAM, Linux kernel, filesystem, CPU frequency governor (`performance` if permitted), and container/VM status.
   - Bind server and load generator to **separate CPU cores** (e.g., `taskset`) so the client never steals server cycles.
   - Report both **1-core (1 worker)** and **multi-core (`N` workers)** separately.
3. **Control build profiles & disclose differences:**
   - Record exact versions & flags: `arthac` version + `--opt=o3` + `--cgu=...` + `libLLVM` version + `mold` version, and every baseline framework's runtime/compiler version & release flags.
   - Never compare Aurora release builds against another framework's debug/dev server.
4. **Statistical rigor:**
   - Perform warmup phase (discarded) before every measured run.
   - Run **at least 3–5 independent trials** in rotated order to cancel thermal/cache drift.
   - Report median + min/max (or p95/CI) across trials.

## 2. Required Benchmark Workloads

| ID | Workload | Description | Milestone |
|---|---|---|---|
| **W1** | Plaintext HTTP | `GET /plaintext` → `200 OK`, `text/plain; charset=utf-8`, `"Hello, World!"` | **M1** |
| **W2** | JSON response | `GET /json` → `200 OK`, `application/json; charset=utf-8`, structured object with properly escaped string & integer fields | **M1** |
| **W3** | Static file serving | Small (1 KiB CSS), medium (64 KiB JS/HTML), and large (1 MiB binary) files with `ETag` + path-traversal validation | **M1** |
| **W4** | Dynamic routing | Parameterized routes (e.g., `GET /users/:id/posts/:post_id`) across 50+ registered routes returning JSON/text + `404`/`405` check | **M1** |
| **W5** | Server-side template rendering | Realistic HTML page with layout, loop over 50 rows, conditional badge, and user strings requiring HTML escaping | **M1** |
| **W6** | Database queries | Parameterized single-row & multi-row `SELECT` (SQLite WAL & PostgreSQL) with connection pool | **Deferred (DB milestone)** |
| **W7** | Concurrent connections | Sweep `c = 16, 64, 256, 1024, 4096` concurrent keep-alive connections (coordinated-omission-aware load generator!) | **M1** |
| **W8** | Cold startup | Time from `execve` to first successful `200 OK` on `/health` (20 trials, fresh process) | **M1** |
| **W9** | Memory consumption | Peak RSS & steady-state RSS at idle, post-load, and after 10-min sustained soak test | **M1** |
| **W10** | Application compilation time | Clean build & incremental edit-rebuild wall time, CPU time, peak compiler RSS, and output binary size | **M1** |

## 3. Comparison Baselines

Compare against representative frameworks spanning different ecosystems under equivalent conditions:

- **Rust:** `axum` (or `actix-web`) — native compiled reference (`tokio` + `hyper`, `--release`).
- **Go:** `net/http` (stdlib) — compiled GC reference.
- **Python:** `uvicorn` + `FastAPI` or `Starlette` (or `gunicorn` + `Flask`) — approachability reference (also report single-worker & multi-worker).
- **Optional C/JS:** `nginx` (for W3 static files) and/or Node.js/Fastify (when relevant).

## 4. Required Metrics per Run

Every recorded benchmark artifact (JSONL + Markdown summary table) MUST include:

- **Throughput:** Requests/second (req/s) and MB/s (for static files).
- **Latency percentiles:** `p50`, `p95`, `p99` (and `max`), preferably using a coordinated-omission-resistant open-loop generator (e.g., `wrk2`, `oha`, or `vegeta`).
- **CPU utilization:** User + kernel CPU% (per core / total) and syscalls/req (`strace -c` spot-check outside timed run).
- **Memory usage:** Idle RSS, steady-state RSS under load, peak RSS, and post-soak RSS delta.
- **Error rate:** Non-2xx unexpected responses, connection resets, timeouts, failed checksums (target: `0.00%` within capacity; overload curve tested explicitly beyond capacity).
- **Startup & build metrics (W8, W10):** Cold start ms, clean compile ms, binary size (bytes, stripped & unstripped).

## 5. Reporting Format & Honesty Rules

- Publish **raw JSONL data** alongside summary tables and the exact reproduction script (`benchmarks/run.py` or similar, created during M1).
- Report unfavorable results transparently — they guide optimization and `arthac` proposals.
- Re-run baselines whenever compiler versions (`arthac` / `rustc` / `go`), Linux kernel, or benchmark workloads change.
