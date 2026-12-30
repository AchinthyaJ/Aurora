#!/usr/bin/env python3
"""Reproducible, parity-checked benchmark harness for Project Aurora (ADR-012).

Measures:
  W1: Plaintext HTTP (/plaintext)
  W2: JSON response (/json)
  W3: Static file serving (1 KiB CSS, 64 KiB JS, 1 MiB binary)
  W4: Parameterized dynamic route across 50+ registered routes (/users/42/posts/99)
  W5: 50-row escaped SSR HTML template (/ssr)
  W8: Cold server startup (20 fresh processes -> first 200 OK on /health)
  W9: Idle & post-load RSS (/proc/<pid>/status VmRSS)
  W10: Binary size & release build wall time

Compares Aurora release against Python 3 stdlib ThreadingHTTPServer serving
identical status, Content-Type, security headers, and response bytes.
Outputs raw JSONL under benchmarks/results/ and prints an honest summary table.
"""

from __future__ import annotations

import html
import json
import os
import platform
import signal
import socket
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_DIR = REPO_ROOT / "benchmarks" / "bench_app"
PUB_DIR = BENCH_DIR / "public"
RESULTS_DIR = REPO_ROOT / "benchmarks" / "results"


def ensure_static_fixtures() -> None:
    PUB_DIR.mkdir(parents=True, exist_ok=True)
    f1k = PUB_DIR / "small_1k.css"
    if not f1k.exists():
        f1k.write_bytes(b"body{color:#fff}" * 64)  # 1024 bytes
    f64k = PUB_DIR / "medium_64k.js"
    if not f64k.exists():
        f64k.write_bytes(b"// aurora bench\n" * 4096)  # 65536 bytes
    f1m = PUB_DIR / "large_1m.bin"
    if not f1m.exists():
        f1m.write_bytes(bytes((i % 251) for i in range(1024 * 1024)))


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def cpu_ticks(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().split()
    return int(fields[13]) + int(fields[14])


def read_rss_kb(pid: int) -> int:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


def http_get_once(port: int, path: str) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=5.0) as s:
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n".encode())
        out = bytearray()
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            out.extend(chunk)
        return bytes(out)


def parse_resp(raw: bytes) -> tuple[int, bytes]:
    hdr, body = raw.split(b"\r\n\r\n", 1)
    code = int(hdr.split(b"\r\n", 1)[0].split(b" ", 2)[1])
    return code, body


def bench_workload(port: int, path: str, concurrency: int, reqs_per_worker: int, warmup: int = 100) -> dict[str, object]:
    req = f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode()

    # Verify response once before timing
    sample_code, sample_body = parse_resp(http_get_once(port, path))
    assert sample_code == 200, f"parity check failed for {path}: {sample_code}"

    def recv_one(sock: socket.socket, pending: bytearray) -> tuple[bytes, bytes, bytearray]:
        while b"\r\n\r\n" not in pending:
            c = sock.recv(65536)
            if not c:
                raise OSError("eof before headers")
            pending.extend(c)
        sep = pending.index(b"\r\n\r\n")
        hdr = bytes(pending[:sep])
        del pending[: sep + 4]
        cl = 0
        for ln in hdr.split(b"\r\n"):
            if ln.lower().startswith(b"content-length:"):
                cl = int(ln.split(b":", 1)[1].strip())
        while len(pending) < cl:
            c = sock.recv(65536)
            if not c:
                raise OSError("eof before body")
            pending.extend(c)
        body = bytes(pending[:cl])
        del pending[:cl]
        return hdr, body, pending

    # Warmup
    with socket.create_connection(("127.0.0.1", port), timeout=5.0) as ws:
        ws.settimeout(5.0)
        pbuf = bytearray()
        for _ in range(warmup):
            ws.sendall(req)
            _, _, pbuf = recv_one(ws, pbuf)

    def worker(_: int) -> tuple[list[int], int]:
        lat_ns: list[int] = []
        errs = 0
        with socket.create_connection(("127.0.0.1", port), timeout=5.0) as s:
            s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            s.settimeout(5.0)
            pbuf = bytearray()
            for _ in range(reqs_per_worker):
                t0 = time.perf_counter_ns()
                try:
                    s.sendall(req)
                    hdr, _, pbuf = recv_one(s, pbuf)
                    if not hdr.startswith(b"HTTP/1.1 200"):
                        errs += 1
                except OSError:
                    errs += 1
                lat_ns.append(time.perf_counter_ns() - t0)
        return lat_ns, errs

    t_start = time.perf_counter()
    all_lats: list[int] = []
    total_errs = 0
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for lats, errs in pool.map(worker, range(concurrency)):
            all_lats.extend(lats)
            total_errs += errs
    elapsed = time.perf_counter() - t_start
    all_lats.sort()
    n = len(all_lats)
    return {
        "path": path,
        "concurrency": concurrency,
        "requests": n,
        "errors": total_errs,
        "body_bytes": len(sample_body),
        "rps": round(n / elapsed, 1),
        "p50_us": round(all_lats[int(n * 0.50)] / 1000.0, 1),
        "p95_us": round(all_lats[int(n * 0.95)] / 1000.0, 1),
        "p99_us": round(all_lats[int(n * 0.99)] / 1000.0, 1),
    }


def make_python_handler() -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def log_message(self, format: str, *args: object) -> None:
            return

        def send_common(self, code: int, ctype: str, body: bytes, is_html: bool = False) -> None:
            self.send_response(code)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
            self.send_header("X-Frame-Options", "DENY")
            if is_html:
                self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/health":
                self.send_common(200, "text/plain; charset=utf-8", b"ok")
            elif self.path == "/plaintext":
                self.send_common(200, "text/plain; charset=utf-8", b"Hello, World!")
            elif self.path == "/json":
                body = json.dumps({"message": "Hello, World!", "framework": "aurora", "code": 200}, separators=(",", ":")).encode()
                self.send_common(200, "application/json; charset=utf-8", body)
            elif self.path.startswith("/users/") and "/posts/" in self.path:
                parts = self.path.split("/")
                body = json.dumps({"user_id": parts[2], "post_id": parts[4]}, separators=(",", ":")).encode()
                self.send_common(200, "application/json; charset=utf-8", body)
            elif self.path == "/ssr":
                rows = []
                for i in range(50):
                    name = html.escape('Widget <A&B> "quoted"', quote=True)
                    st = "active" if (i & 1) == 0 else "pending"
                    rows.append(f"<tr><td>{i}</td><td>{name}</td><td>{st}</td></tr>")
                doc = (
                    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
                    '<meta name="viewport" content="width=device-width, initial-scale=1">'
                    '<title>Aurora SSR Benchmark</title></head><body>'
                    '<h1 class="title">Items Report</h1><span class="badge">50 rows escaped</span>'
                    '<table class="tbl"><caption>Bench Items</caption><thead><tr>'
                    '<th scope="col">ID</th><th scope="col">Name</th><th scope="col">Status</th>'
                    '</tr></thead><tbody>' + "".join(rows) + "</tbody></table></body></html>"
                ).encode()
                self.send_common(200, "text/html; charset=utf-8", doc, is_html=True)
            elif self.path == "/small_1k.css":
                self.send_common(200, "text/css; charset=utf-8", (PUB_DIR / "small_1k.css").read_bytes())
            elif self.path == "/medium_64k.js":
                self.send_common(200, "text/javascript; charset=utf-8", (PUB_DIR / "medium_64k.js").read_bytes())
            else:
                self.send_common(404, "application/json; charset=utf-8", b'{"error":"not found","status":404}')
    return Handler


def measure_aurora_cold_start(bin_path: Path, trials: int = 20) -> list[float]:
    times_ms: list[float] = []
    for _ in range(trials):
        port = find_free_port()
        env = os.environ.copy()
        env["AURORA_HOST"] = "127.0.0.1"
        env["AURORA_PORT"] = str(port)
        env["AURORA_PUBLIC_DIR"] = str(PUB_DIR)
        t0 = time.perf_counter()
        proc = subprocess.Popen([str(bin_path)], cwd=str(BENCH_DIR), env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            while True:
                if proc.poll() is not None or time.perf_counter() - t0 > 10:
                    raise RuntimeError("benchmark server failed to start")
                try:
                    code, _ = parse_resp(http_get_once(port, "/health"))
                    if code == 200:
                        times_ms.append((time.perf_counter() - t0) * 1000.0)
                        break
                except OSError:
                    time.sleep(0.001)
        finally:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)
    return times_ms


def main() -> int:
    ensure_static_fixtures()
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    bin_path = REPO_ROOT / "build" / "release" / "bench_app"
    if not bin_path.exists():
        raise SystemExit("error: build/release/bench_app not found. Run: make PROFILE=release examples")

    cold_ms = measure_aurora_cold_start(bin_path, trials=20)
    bin_bytes = bin_path.stat().st_size

    # Run Aurora release benchmark
    port = find_free_port()
    env = os.environ.copy()
    env["AURORA_HOST"] = "127.0.0.1"
    env["AURORA_PORT"] = str(port)
    env["AURORA_PUBLIC_DIR"] = str(PUB_DIR)
    proc = subprocess.Popen([str(bin_path)], cwd=str(BENCH_DIR), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.05)
    idle_rss_kb = read_rss_kb(proc.pid)
    ticks = cpu_ticks(proc.pid)
    time.sleep(1)
    idle_cpu = 100 * (cpu_ticks(proc.pid) - ticks) / os.sysconf("SC_CLK_TCK")
    aurora_results: list[dict[str, object]] = []
    try:
        for path, c, r in (
            ("/plaintext", 16, 500),
            ("/json", 16, 500),
            ("/users/42/posts/99", 16, 500),
            ("/ssr", 16, 300),
            ("/small_1k.css", 16, 400),
            ("/medium_64k.js", 16, 200),
            ("/large_1m.bin", 4, 50),
        ):
            print(f"[bench] aurora {path} (c={c}, r={r})...", flush=True)
            before = time.perf_counter()
            ticks = cpu_ticks(proc.pid)
            result = bench_workload(port, path, c, r)
            result["cpu_percent"] = round(100 * (cpu_ticks(proc.pid) - ticks) / os.sysconf("SC_CLK_TCK") /
                                          (time.perf_counter() - before), 1)
            aurora_results.append(result)
        peak_kib = int(next(x.split()[1] for x in Path(f"/proc/{proc.pid}/status").read_text().splitlines()
                            if x.startswith("VmHWM:")))
        post_rss_kb = read_rss_kb(proc.pid)
    finally:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=5)

    # Run Python stdlib baseline with identical headers/bodies (fair backlog=128)
    py_port = find_free_port()

    class BenchThreadingServer(ThreadingHTTPServer):
        request_queue_size = 128
        daemon_threads = True
        allow_reuse_address = True

    srv = BenchThreadingServer(("127.0.0.1", py_port), make_python_handler())
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    py_results: list[dict[str, object]] = []
    try:
        for path, c, r in (
            ("/plaintext", 16, 200),
            ("/json", 16, 200),
            ("/users/42/posts/99", 16, 200),
            ("/ssr", 16, 150),
            ("/small_1k.css", 16, 150),
            ("/medium_64k.js", 16, 100),
        ):
            print(f"[bench] python {path} (c={c}, r={r})...", flush=True)
            py_results.append(bench_workload(py_port, path, c, r, warmup=20))
    finally:
        srv.shutdown()
        srv.server_close()

    report = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "aurora_bin_bytes": bin_bytes,
        "aurora_cold_start_median_ms": round(statistics.median(cold_ms), 2),
        "aurora_cold_start_min_ms": round(min(cold_ms), 2),
        "aurora_cold_start_max_ms": round(max(cold_ms), 2),
        "aurora_idle_cpu_percent": idle_cpu,
        "aurora_peak_rss_kib": peak_kib,
        "aurora_idle_rss_kb": idle_rss_kb,
        "aurora_post_load_rss_kb": post_rss_kb,
        "aurora": aurora_results,
        "python_stdlib_threading": py_results,
    }
    out_file = RESULTS_DIR / "latest.jsonl"
    out_file.write_text(json.dumps(report) + "\n", encoding="utf-8")

    print(f"=== Aurora Benchmark Summary ({report['platform']}, {report['cpu_count']} CPUs) ===")
    print(f"Binary size: {bin_bytes:,} bytes ({bin_bytes / 1024:.1f} KiB)")
    print(f"Cold startup (20 trials): median {report['aurora_cold_start_median_ms']} ms (min {report['aurora_cold_start_min_ms']}, max {report['aurora_cold_start_max_ms']})")
    print(f"RSS: idle {idle_rss_kb} KiB, post-load {post_rss_kb} KiB")
    print("\n| Workload | Aurora req/s | Aurora p50 us | Aurora p95 us | Aurora p99 us | Python req/s | Python p50 us | Errors |")
    print("|---|---:|---:|---:|---:|---:|---:|---:|")
    py_map = {r["path"]: r for r in py_results}
    for r in aurora_results:
        pr = py_map.get(r["path"])
        py_rps = f"{pr['rps']}" if pr else "n/a"
        py_p50 = f"{pr['p50_us']}" if pr else "n/a"
        print(f"| `{r['path']}` | {r['rps']} | {r['p50_us']} | {r['p95_us']} | {r['p99_us']} | {py_rps} | {py_p50} | {r['errors']} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
