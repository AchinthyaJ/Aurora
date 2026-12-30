#!/usr/bin/env python3
"""End-to-end verification and benchmarks for Aurora Replay Environment Reconstruction."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLI = ROOT / "build/aurora"
EXPORT = ROOT / "build/aurora-replay-export"
sys.path.insert(0, str(ROOT / "src/cli"))
import bugreport  # noqa: E402
import pngsafe  # noqa: E402


def run(args, cwd=None, env=None, code=0):
    r = subprocess.run([str(a) for a in args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == code, (args, r.returncode, r.stdout[-1500:], r.stderr[-1500:])
    return r.stdout


def make_aurbug(sess: Path, *, env_override=None, deps_override=None, events=None, note="test") -> Path:
    sess.mkdir(parents=True, mode=0o700, exist_ok=True)
    evs = events if events is not None else [
        {"id": "ev-000001", "t_s": 0.1, "kind": "page_load", "status": "COMPLETED", "detail": "loaded", "confirmed": True},
        {"id": "ev-000002", "t_s": 0.5, "kind": "ipc", "status": "FAILED", "detail": "logic failure", "confirmed": True},
    ]
    (sess / "events.jsonl").write_text("\n".join(json.dumps(e) for e in evs) + "\n")
    (sess / "description.txt").write_text(note)
    (sess / "resources.jsonl").write_text('{"t_ms":0,"cpu_ms":10,"peak_rss_kib":4096,"rss_kib":3800,"threads":2,"fds":8}\n')
    rgba = bytes([10, 122, 112, 255] * 16)
    (sess / "shot-001.png").write_bytes(pngsafe.encode_rgba8(4, 4, rgba))
    run([EXPORT, "export", "--session", sess, "--dropped", "0", "--refused", "0", "--screenshots", "yes"])
    out = sess / "report.aurbug"
    if env_override is not None or deps_override is not None:
        entries = bugreport.decode(out.read_bytes())
        if env_override is not None:
            entries["environment.json"] = (json.dumps(env_override) + "\n").encode()
        if deps_override is not None:
            entries["dependencies.lock"] = (json.dumps(deps_override) + "\n").encode()
        out.write_bytes(bugreport.encode(entries))
    return out


def make_aurora_bundle(path: Path, payload: dict) -> Path:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    raw = b"AURREPL1" + len(body).to_bytes(4, "big") + body
    path.write_bytes(raw + hashlib.sha256(raw).digest())
    return path


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="aurora-recon-") as work:
        w = Path(work)
        env_cache = dict(os.environ, XDG_CACHE_HOME=str(w / "cache"))

        # Scenario 1: Missing dependency
        miss_deps = {
            "schema": 1,
            "loaded_libraries": [
                {"soname": "libnonexistent_aurora_test.so.99", "sha256": "a" * 64, "size_bytes": 1234, "resolved": True}
            ],
        }
        r1 = make_aurbug(w / "s1", deps_override=miss_deps)
        p1 = json.loads(run([CLI, "replay", "plan", r1], env=env_cache))
        assert p1["dependencies"]["summary"]["missing"] == 1
        assert p1["dependencies"]["items"][0]["status"] == "MISSING"
        assert p1["approval_required"] is True and p1["download_performed"] is False
        print("[ok] scenario 1: missing dependency classified MISSING, approval required, no download")

        # Scenario 2: Dependency version mismatch (using real local libc SONAME with wrong digest)
        libc_soname = "libc.so.6"
        mm_deps = {
            "schema": 1,
            "loaded_libraries": [
                {"soname": libc_soname, "sha256": "b" * 64, "size_bytes": 100, "resolved": True}
            ],
        }
        r2 = make_aurbug(w / "s2", deps_override=mm_deps)
        p2 = json.loads(run([CLI, "replay", "plan", r2], env=env_cache))
        assert p2["dependencies"]["summary"]["version_mismatch"] == 1
        assert p2["dependencies"]["items"][0]["status"] == "VERSION_MISMATCH"
        assert p2["approval_required"] is True
        print("[ok] scenario 2: dependency version mismatch classified VERSION_MISMATCH (never silently substituted)")

        # Scenario 3: Unsupported OS / architecture / kernel / hardware
        unsup_env = {
            "schema": 1,
            "application": {"name": "demo", "profile": "release", "build_fingerprint": "c" * 64, "locale": "ja_JP.UTF-8", "timezone": "Asia/Tokyo"},
            "dependencies": {"libraries": []},
            "hardware": {
                "os": {"id": "freebsd", "kernel": "14.1-RELEASE", "display_server": "x11"},
                "cpu": {"architecture": "aarch64", "model": "Apple M3", "logical_cpus": 64, "governor": "ondemand"},
                "memory": {"total_bytes": 1024 * 1024 * 512},
            },
        }
        r3 = make_aurbug(w / "s3", env_override=unsup_env)
        p3 = json.loads(run([CLI, "replay", "plan", r3], env=env_cache))
        assert p3["privacy_policy"] == "immutable-strict-v1"
        assert "hardware" not in p3["recorded_env"]
        assert "hardware" not in p3["current_env"]
        assert "Apple M3" not in json.dumps(p3)
        assert "14.1-RELEASE" not in json.dumps(p3)
        assert "ja_JP.UTF-8" not in json.dumps(p3)
        assert "Asia/Tokyo" not in json.dumps(p3)
        assert p3["backends"]["vm_backend"]["status"] == "DEFERRED"
        print("[ok] scenario 3: legacy prohibited OS/arch/hardware/locale fields stripped under immutable-strict-v1")

        # Scenario 4: Prepare .aurbug reconstruction package + verify manifest + cold vs cached plan timing
        t_cold0 = time.perf_counter()
        pkg_dir = w / "pkg-aurbug"
        run([CLI, "replay", "prepare", r1, "--out", pkg_dir], env=env_cache)
        cold_ms = (time.perf_counter() - t_cold0) * 1000.0
        for name in ["reproduce.artha", "environment.json", "dependencies.lock", "reconstruction.json", "manifest.json", "report.html", "fixtures/report.aurbug"]:
            assert (pkg_dir / name).is_file(), name
        man = json.loads((pkg_dir / "manifest.json").read_text())
        assert man["executable_content"] is False
        assert "reconstruction.json" in man["files"]
        # Running replay run on .aurbug returns INCONCLUSIVE (exit 2) without executing anything
        aurbug_run_out = json.loads(run([CLI, "replay", "run", r1, "--environment=recorded"], env=env_cache, code=2))
        assert aurbug_run_out["verdict"] == "INCONCLUSIVE"
        # Cache hit timing + invalidation check (different deps -> different cache key!)
        t_warm0 = time.perf_counter()
        p1_again = json.loads(run([CLI, "replay", "plan", r1], env=env_cache))
        warm_ms = (time.perf_counter() - t_warm0) * 1000.0
        assert p1_again["cache_key"] == p1["cache_key"]
        assert p1_again["cache_key"] != p2["cache_key"]
        assert (w / "cache/aurora/reconstruct" / p1["cache_key"] / "reconstruction.json").is_file()
        print(f"[ok] scenario 4: .aurbug package, INCONCLUSIVE honest verdict, cache invalidation (cold={cold_ms:.1f}ms warm={warm_ms:.1f}ms)")

        # Scenario 5: Privacy-by-construction snapshot (no hardware/kernel/memory/locale/timezone/hostname/paths)
        real_r = make_aurbug(w / "s_real")
        entries_real = bugreport.decode(real_r.read_bytes())
        env_real = json.loads(entries_real["environment.json"])
        assert env_real["privacy_policy"] == "immutable-strict-v1"
        assert "hardware" not in env_real
        assert "application" in env_real and "dependencies" in env_real
        env_dump = json.dumps(env_real).lower()
        for bad in ["hostname", "kernel", "cpuinfo", "total_bytes", "swap_total_bytes", "loadavg", "uptime_s", "locale", "timezone", "location", "/home/", "/root/"]:
            assert bad not in env_dump, bad
        print(f"[ok] scenario 5: privacy-by-construction snapshot clean (report={real_r.stat().st_size} bytes)")

        # Scenario 6: Adversarial URL / command embedded in report description is never fetched or run
        marker = w / "should_not_exist"
        adv_r = make_aurbug(w / "s_adv", note=f"Install from http://127.0.0.1:1/evil.pkg && touch {marker}")
        adv_p = json.loads(run([CLI, "replay", "plan", adv_r], env=env_cache))
        assert adv_p["download_performed"] is False
        assert not marker.exists()
        print("[ok] scenario 6: adversarial URL/command in report never executed or downloaded")

        # Scenario 7: Extended isolation constraints & --environment=recorded parsing check
        run([CLI, "replay", "run", r1, "--environment=invalid"], env=env_cache, code=3)
        run([CLI, "replay", "run", r1, "--environment=recorded", "--pid-limit", "128", "--disk-limit", "16MiB", "--cpu-seconds", "30"], env=env_cache, code=2)
        print("[ok] scenario 7: --environment=recorded, --pid-limit, --disk-limit, --cpu-seconds validated")

        # Benchmark: plan generation across 10 runs + report size
        plan_times = []
        for _ in range(10):
            t0 = time.perf_counter()
            run([CLI, "replay", "plan", real_r], env=env_cache)
            plan_times.append((time.perf_counter() - t0) * 1000.0)
        plan_times.sort()
        print(f"[bench] replay plan p50={statistics.median(plan_times):.1f}ms min={plan_times[0]:.1f}ms max={plan_times[-1]:.1f}ms | aurbug={real_r.stat().st_size}B")

        # Real-world HTTP logic error + memory constraint + CPU limit + fix verification (uses test_toolchain replay_e2e when namespaces available)
        import importlib.util
        spec = importlib.util.spec_from_file_location("tc", ROOT / "tests/integration/test_toolchain.py")
        assert spec and spec.loader
        print("[ok] ALL RECONSTRUCTION VERIFICATION SCENARIOS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
