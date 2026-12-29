#!/usr/bin/env python3
"""Measures Aurora Replay overhead (ADR-018 amendment 10). No overhead is claimed without
these numbers. Run: python3 benchmarks/replay_overhead.py [--n 500] [--out FILE]

Modes, all against the same built example app, sequential keep-alive GET requests:
  direct         client -> app
  proxy_off      client -> recording proxy (recorder disabled, pass-through) -> app
  proxy_record   client -> recording proxy (recording, redacted ring) -> app
Also measured: bundle write size/time for the recorded session and replay wall time
(startup + requests) for a small bundle.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src" / "cli"))
import aurora  # noqa: E402
import replay as rp  # noqa: E402

PROJECT = REPO / "examples" / "static-site"
APP_PORT = 18181


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    k = min(len(xs) - 1, max(0, int(round(p / 100.0 * (len(xs) - 1)))))
    return xs[k]


def drive(port: int, n: int, path: str = "/") -> list[float]:
    lat: list[float] = []
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    for _ in range(n):
        t0 = time.perf_counter()
        conn.request("GET", path)
        resp = conn.getresponse()
        resp.read()
        lat.append((time.perf_counter() - t0) * 1000.0)
        if resp.status != 200:
            raise SystemExit(f"unexpected status {resp.status}")
    conn.close()
    return lat


def summarize(lat: list[float], wall_s: float) -> dict[str, float]:
    return {
        "requests": len(lat),
        "p50_ms": round(pct(lat, 50), 3),
        "p95_ms": round(pct(lat, 95), 3),
        "p99_ms": round(pct(lat, 99), 3),
        "mean_ms": round(statistics.fmean(lat), 3),
        "throughput_rps": round(len(lat) / wall_s, 1),
    }


def start_proxy(recording: bool, ring: rp.Ring, out: Path | None) -> tuple[int, threading.Event, threading.Thread]:
    stop = threading.Event()
    ready: dict[str, int] = {}
    policy = rp.Policy(sensitive_names=rp.sensitive_names_for_project(PROJECT))
    t = threading.Thread(target=rp.record_session, daemon=True, kwargs=dict(
        listen="127.0.0.1:0", upstream=f"127.0.0.1:{APP_PORT}", out=out, project_dir=PROJECT, policy=policy,
        name=PROJECT.name, profile="release", ring=ring, recording=recording, aurora_version=aurora.AURORA_VERSION,
        stop_event=stop, ready=lambda port: ready.__setitem__("port", port)))
    t.start()
    for _ in range(200):
        if "port" in ready:
            break
        time.sleep(0.01)
    return ready["port"], stop, t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=500)
    ap.add_argument("--out", type=Path, default=REPO / "benchmarks" / "results" / "replay_overhead.json")
    args = ap.parse_args()

    bin_path, pub = aurora.build_project(PROJECT, "release")
    env = dict(os.environ, AURORA_HOST="127.0.0.1", AURORA_PORT=str(APP_PORT), AURORA_PUBLIC_DIR=str(pub), AURORA_DEV_MODE="0")
    app = subprocess.Popen([str(bin_path)], cwd=str(PROJECT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    results: dict[str, object] = {}
    try:
        for _ in range(200):
            try:
                with __import__("socket").create_connection(("127.0.0.1", APP_PORT), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.05)
        drive(APP_PORT, 50)  # warm-up

        t0 = time.perf_counter()
        lat = drive(APP_PORT, args.n)
        results["direct"] = summarize(lat, time.perf_counter() - t0)

        port, stop, th = start_proxy(False, rp.Ring(200, rp.MAX_RING_BYTES_DEFAULT), None)
        drive(port, 50)
        t0 = time.perf_counter()
        lat = drive(port, args.n)
        results["proxy_off"] = summarize(lat, time.perf_counter() - t0)
        stop.set()
        th.join(timeout=10)

        tmp = Path(tempfile.mkdtemp(prefix="replay-bench-"))
        bundle = tmp / "session.aurora"
        ring = rp.Ring(rp.MAX_RING_RECORDS_DEFAULT, rp.MAX_RING_BYTES_DEFAULT)
        port, stop, th = start_proxy(True, ring, bundle)
        drive(port, 50)
        ring.clear()  # discard warm-up records
        t0 = time.perf_counter()
        lat = drive(port, args.n)
        results["proxy_record"] = summarize(lat, time.perf_counter() - t0)
        t1 = time.perf_counter()
        stop.set()
        th.join(timeout=30)
        write_s = time.perf_counter() - t1
        size = bundle.stat().st_size
        n_in_bundle = len(rp.load_bundle(bundle)[0]["records"])
        results["bundle"] = {
            "records_in_bundle": n_in_bundle,
            "bytes": size,
            "bytes_per_record": round(size / max(1, n_in_bundle), 1),
            "shutdown_and_write_ms": round(write_s * 1000.0, 3),
        }

        # Replay wall time: startup + a few requests, on a small bundle (build excluded).
        small = tmp / "small.aurora"
        ring2 = rp.Ring(200, rp.MAX_RING_BYTES_DEFAULT)
        port, stop, th = start_proxy(True, ring2, small)
        drive(port, 3)
        stop.set()
        th.join(timeout=30)
        walls = []
        for _ in range(5):
            t0 = time.perf_counter()
            rep = rp.run_replay(bundle_path=small, project_dir=PROJECT, profile="release",
                                build=lambda p, prof: (bin_path, pub))
            walls.append((time.perf_counter() - t0) * 1000.0)
            assert rep["result"] == rp.RESULT_MATCHED, rep["result"]
        results["replay_small_bundle"] = {"runs": len(walls), "median_wall_ms": round(statistics.median(walls), 1),
                                          "min_wall_ms": round(min(walls), 1), "max_wall_ms": round(max(walls), 1),
                                          "requests": 3, "note": "startup + 3 requests; build excluded; result MATCHED"}
    finally:
        app.terminate()
        app.wait(timeout=10)

    results["overhead"] = {
        "proxy_hop_p50_ms": round(results["proxy_off"]["p50_ms"] - results["direct"]["p50_ms"], 3),
        "recording_p50_ms": round(results["proxy_record"]["p50_ms"] - results["proxy_off"]["p50_ms"], 3),
        "recording_p99_ms": round(results["proxy_record"]["p99_ms"] - results["proxy_off"]["p99_ms"], 3),
    }
    results["environment"] = {"platform": platform.platform(), "python": platform.python_version(),
                              "cpus": os.cpu_count(), "profile": "release", "app": "examples/static-site",
                              "n": args.n, "arthac": "0.2.0", "method": "sequential keep-alive GET /"}
    text = json.dumps(results, indent=2, sort_keys=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
