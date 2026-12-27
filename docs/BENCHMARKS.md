# Reproducible Benchmark Methodology (`BENCHMARKS.md`)

**Status:** `PROPOSED` (pending approval of `ADR-012`). **No benchmark measurements exist yet.**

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
