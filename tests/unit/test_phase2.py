#!/usr/bin/env python3
"""Aurora Replay Phase 2 verification (ADR-019, ADR-020): doctor, environment snapshots,
supervised timelines, reports, reproduction classification, regression verdicts,
constrained runs, packages, adversarial parsing and privacy.

Scenarios follow docs/REPLAY.md §13. Fixtures are small C programs or scripts compiled or
written into temporary directories at test time. Fusion/native-IPC scenarios are DEFERRED
and reported as skipped, not as passed.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_DIR = REPO_ROOT / "src" / "cli"
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

import aurora  # noqa: E402
import doctor as dr  # noqa: E402
import envsnap as es  # noqa: E402
import replay as rp  # noqa: E402
import reproduce as rc  # noqa: E402
import report as rpt  # noqa: E402
import supervisor as sv  # noqa: E402
import hostplat as hp  # noqa: E402


def needs_linux(fn):
    """Marks tests that compile fixtures or read /proc; they are skipped with a notice elsewhere."""
    fn.needs_linux = True
    return fn


class _Host:
    """Temporarily pretends to be another host. Only the capability table is consulted."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __enter__(self) -> None:
        self.saved = hp.HOST
        hp.HOST = self.name

    def __exit__(self, *exc) -> None:
        hp.HOST = self.saved


def _tmp(prefix: str) -> Path:
    return Path(tempfile.mkdtemp(prefix=f"phase2-{prefix}-"))


def _cc(src: str, out: Path, extra: list[str] | None = None) -> Path:
    c = out.with_suffix(".c")
    c.write_text(src, encoding="utf-8")
    r = subprocess.run(["clang", "-O1", "-o", str(out), str(c), *(extra or [])], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return out


def _must_raise(fn, needle: str) -> None:
    try:
        fn()
    except (rp.ReplayError, ValueError) as exc:
        assert needle in str(exc), f"expected '{needle}' in: {exc}"
        return
    raise AssertionError(f"expected an error containing '{needle}'")


def _project(files: dict[str, str]) -> Path:
    d = _tmp("proj")
    for rel, text in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return d


# --- Scenario 1: missing required shared library -------------------------------------

@needs_linux
def test_s01_missing_shared_library_is_reported_required_missing() -> None:
    d = _tmp("s01")
    try:
        libdir = d / "lib"
        libdir.mkdir()
        _cc("int fake_fn(void){return 1;}\n", libdir / "libaurorafake.so.1",
            ["-shared", "-fPIC", "-Wl,-soname,libaurorafake.so.1"])
        app = _cc("int fake_fn(void);\nint main(void){return fake_fn();}\n", d / "app",
                  [str(libdir / "libaurorafake.so.1")])
        (libdir / "libaurorafake.so.1").unlink()  # the loader would now fail on start
        rep = dr.run_doctor(app_bin=app, project=None)
        item = next(i for i in rep["items"] if i["name"] == "libaurorafake.so.1")
        assert item["status"] == dr.REQUIRED_MISSING, item
        assert rep["summary"] == "blocking problems found"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --- Scenario 2: dependency version mismatch ------------------------------------------

def _with_pkgconfig(pc_files: dict[str, str]):
    d = _tmp("pc")
    for name, text in pc_files.items():
        (d / f"{name}.pc").write_text(text, encoding="utf-8")
    old = os.environ.get("PKG_CONFIG_PATH")
    os.environ["PKG_CONFIG_PATH"] = str(d)
    return d, old


def _restore_pkgconfig(d: Path, old: str | None) -> None:
    if old is None:
        os.environ.pop("PKG_CONFIG_PATH", None)
    else:
        os.environ["PKG_CONFIG_PATH"] = old
    shutil.rmtree(d, ignore_errors=True)


def test_s02_version_mismatch_is_reported() -> None:
    d, old = _with_pkgconfig({"fakepkg": "Name: fakepkg\nDescription: t\nVersion: 1.0\nLibs: -lc\n"})
    try:
        proj = _project({"aurora.toml": '[requires]\npkgconfig = [{ name = "fakepkg", min = "2.0" }]\n'})
        rep = dr.run_doctor(app_bin=None, project=proj)
        item = next(i for i in rep["items"] if i["name"] == "fakepkg")
        assert item["status"] == dr.VERSION_MISMATCH, item
        assert item["expected"] == ">= 2.0" and item["actual"] == "1.0"
        shutil.rmtree(proj, ignore_errors=True)
    finally:
        _restore_pkgconfig(d, old)


def test_s02b_package_metadata_alone_is_not_proof_of_usability() -> None:
    d, old = _with_pkgconfig({"ghostpkg": "Name: ghostpkg\nDescription: t\nVersion: 3.0\nLibs: -lnosuchlib_zz\n"})
    try:
        proj = _project({"aurora.toml": '[requires]\npkgconfig = [{ name = "ghostpkg" }]\n'})
        rep = dr.run_doctor(app_bin=None, project=proj)
        item = next(i for i in rep["items"] if i["name"] == "ghostpkg")
        assert item["status"] == dr.REQUIRED_MISSING, item
        assert "metadata alone is not proof" in item["detail"]
        shutil.rmtree(proj, ignore_errors=True)
    finally:
        _restore_pkgconfig(d, old)


# --- Scenario 3: missing WebView dependency --------------------------------------------

def test_s03_missing_webview_dependency_is_reported() -> None:
    proj = _project({"aurora.toml": '[requires]\nwebview = "no-such-webview-4.1"\n'})
    try:
        rep = dr.run_doctor(app_bin=None, project=proj)
        item = next(i for i in rep["items"] if i["name"] == "no-such-webview-4.1")
        assert item["status"] == dr.REQUIRED_MISSING, item
    finally:
        shutil.rmtree(proj, ignore_errors=True)


def test_s03b_present_webview_is_available_only_if_libraries_resolve() -> None:
    if es._run(["pkg-config", "--exists", "webkit2gtk-4.1"]) is None:
        print("SKIP s03b: webkit2gtk-4.1 not installed")
        return
    proj = _project({"aurora.toml": '[requires]\nwebview = "webkit2gtk-4.1"\n'})
    try:
        rep = dr.run_doctor(app_bin=None, project=proj)
        item = next(i for i in rep["items"] if i["name"] == "webkit2gtk-4.1")
        assert item["status"] == dr.REQUIRED_AVAILABLE, item
    finally:
        shutil.rmtree(proj, ignore_errors=True)


# --- Scenario 4: invalid configuration ---------------------------------------------------

def test_s04_invalid_configuration_is_a_finding_not_a_crash() -> None:
    proj = _project({"aurora.toml": "this is = not toml [\n"})
    try:
        rep = dr.run_doctor(app_bin=None, project=proj)
        assert any(f["category"] == "configuration" and f["severity"] == "ERROR" for f in rep["findings"]), rep["findings"]
        assert rep["summary"] == "blocking problems found"
    finally:
        shutil.rmtree(proj, ignore_errors=True)


def test_adversarial_non_elf_application_is_reported_not_executed() -> None:
    d = _tmp("nonelf")
    try:
        fake = d / "app"
        fake.write_bytes(b"#!/bin/sh\necho should-not-run > " + str(d / "ran").encode() + b"\n")
        rep = dr.run_doctor(app_bin=fake, project=None)
        assert not (d / "ran").exists(), "doctor must never execute the application"
        assert any("ELF" in f["message"] for f in rep["findings"]), rep["findings"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --- Scenario 5: startup termination ------------------------------------------------------

@needs_linux
def test_s05_startup_exit_is_recorded_as_confirmed_failure() -> None:
    d = _tmp("s05")
    try:
        app = _cc("int main(void){return 3;}\n", d / "app")
        res = sv.supervise([str(app)], timeout_s=5, interval_s=0.02)
        assert res["exit_code"] == 3
        ev = next(e for e in res["events"] if e["kind"] == "application_process")
        assert ev["status"] == sv.FAILED and ev["confirmed"] is True and ev["detail"] == "exit status 3", ev
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --- Scenario 6: allocation failure under a constrained memory budget ---------------------

@needs_linux
def test_s06_allocation_failure_under_memory_budget() -> None:
    d = _tmp("s06")
    try:
        # keep the buffer reachable through a volatile global so the compiler cannot drop the allocation
        src = ('#include <stdlib.h>\n#include <string.h>\n#include <stdio.h>\n'
               'static char * volatile keep;\n'
               'int main(void){ size_t n = 1UL<<30; char *p = malloc(n); if(!p) { fprintf(stderr, "alloc failed\\n"); return 2; }'
               ' keep = p; memset(p, 1, n); return 0; }\n')
        app = _cc(src, d / "app")
        import resource

        def limit() -> None:
            resource.setrlimit(resource.RLIMIT_AS, (256 << 20, 256 << 20))

        res = sv.supervise([str(app)], timeout_s=10, interval_s=0.02, preexec_fn=limit)
        assert res["exit_code"] == 2, res
        ev = next(e for e in res["events"] if e["kind"] == "application_process")
        assert ev["status"] == sv.FAILED and ev["detail"] == "exit status 2" and ev["confirmed"] is True
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --- Scenario 7: gradual synthetic memory growth ----------------------------------------

@needs_linux
def test_s07_gradual_growth_is_reported_as_suspected_not_confirmed() -> None:
    d = _tmp("s07")
    try:
        src = ('#include <stdlib.h>\n#include <string.h>\n#include <unistd.h>\n'
               'static char * volatile keep[64];\n'
               'int main(void){ for(int i=0;i<40;i++){ char *p = malloc(4u<<20); if(!p) return 2;'
               ' memset(p, 1, 4u<<20); keep[i] = p; usleep(50000);} return 0; }\n')
        app = _cc(src, d / "app")
        res = sv.supervise([str(app)], timeout_s=20, interval_s=0.05)
        trend = res["timeline"]["trend"]
        assert trend["status"].startswith("INCREASING"), trend
        assert "not a confirmed leak" in trend["status"]
        assert all("confirmed leak" not in e["detail"] for e in res["events"])
    finally:
        shutil.rmtree(d, ignore_errors=True)


@needs_linux
def test_s07b_flat_process_shows_no_sustained_growth() -> None:
    d = _tmp("s07b")
    try:
        app = _cc('#include <unistd.h>\nint main(void){ usleep(1500000); return 0; }\n', d / "app")
        res = sv.supervise([str(app)], timeout_s=10, interval_s=0.05)
        assert res["timeline"]["trend"]["status"] == "NO SUSTAINED GROWTH OBSERVED", res["timeline"]["trend"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --- Scenario 8: interrupted long-running calculation ------------------------------------

@needs_linux
def test_s08_timeout_keeps_last_observed_state() -> None:
    d = _tmp("s08")
    try:
        app = _cc('int main(void){ volatile unsigned long x = 0; for(;;) x++; }\n', d / "app")
        res = sv.supervise([str(app)], timeout_s=1.0, interval_s=0.05)
        ev = next(e for e in res["events"] if e["kind"] == "application_process")
        assert ev["status"] == sv.TIMED_OUT and ev["confirmed"] is True, ev
        assert res["timeline"]["samples"], "last observable samples must be preserved"
        assert len(res["timeline"]["samples"]) >= 1
    finally:
        shutil.rmtree(d, ignore_errors=True)


@needs_linux
def test_s08b_supervisor_stop_marks_interrupted() -> None:
    d = _tmp("s08b")
    try:
        app = _cc('int main(void){ volatile unsigned long x = 0; for(;;) x++; }\n', d / "app")
        stop = threading.Event()
        threading.Timer(0.6, stop.set).start()
        res = sv.supervise([str(app)], timeout_s=30, interval_s=0.05, stop_event=stop)
        ev = next(e for e in res["events"] if e["kind"] == "application_process")
        assert ev["status"] == sv.INTERRUPTED, ev
        assert res["timeline"]["samples"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --- Scenario 9: native IPC failure (Fusion) --------------------------------------------

def test_s09_native_ipc_failure_is_deferred() -> None:
    print("SKIP s09: native Fusion IPC events are DEFERRED (ADR-019 scope; not implemented)")


# --- Scenario 10: HTTP failure reproduced ---------------------------------------------------

_FAILING_APP = """#!/usr/bin/env python3
import http.server
import os


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(500)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"no")

    def log_message(self, fmt, *args):
        return


http.server.ThreadingHTTPServer(("127.0.0.1", int(os.environ["AURORA_PORT"])), H).serve_forever()
"""


@needs_linux
def test_s10_recorded_http_failure_is_reproduced() -> None:
    if not rp.isolation_available():
        print("SKIP s10: network namespace isolation unavailable")
        return
    proj = _project({"src/main.artha": "fn int main():\n    return 0\n", "aurora.toml": 'name = "failing-app"\n'})
    d = _tmp("s10")
    try:
        script = d / "app.py"
        script.write_text(_FAILING_APP, encoding="utf-8")
        script.chmod(0o755)
        rec = rp.redact_exchange(seq=0, t_ms=0.0, method="GET", target="/boom", request_headers=[("Accept", "*/*")],
                                 request_body=b"", status=500, response_headers=[("Content-Type", "text/plain")],
                                 response_body=b"no", policy=rp.Policy(sensitive_names=frozenset()), rep=rp.RedactionReport())
        payload = rp.make_payload(name="failing-app", fingerprint=rp.build_fingerprint(proj), aurora_version="0.2.0",
                                  ring=rp.Ring(200, 1 << 20), policy=rp.Policy(sensitive_names=frozenset()),
                                  rep=rp.RedactionReport(), profile="dev", records=[rec.to_json()],
                                  record_origin="recorder_start")
        bundle = d / "fail.aurora"
        rp.write_bundle_atomic(bundle, rp.encode_bundle(payload))
        rep = rp.run_replay(bundle_path=bundle, project_dir=proj, profile="dev",
                            build=lambda p, prof: (script, p / "public"), expectation="reproduce")
        assert rep["result"] == rp.RESULT_MATCHED, json.dumps(rep, indent=2)
        assert rep["verdict"]["verdict"] == rc.FAILURE_REPRODUCED, rep["verdict"]
    finally:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(proj, ignore_errors=True)


# --- Scenario 11: reproduction with intentionally different hardware -----------------------

def _env(cpu_model: str, lib_sha: str = "a" * 64, git: str = "b" * 40) -> dict:
    return {
        "schema": 1,
        "application": {"git_revision": git, "build_fingerprint": "c" * 64, "aurora_version": "0.2.0",
                        "arthac": "arthac 0.2.0", "profile": "dev", "optimization_flag": "--opt=dev",
                        "target": {"architecture": "x86_64"}, "name": "app", "version": "UNKNOWN"},
        "dependencies": {"libraries": [{"soname": "libx.so.1", "sha256": lib_sha, "resolved": True,
                                        "provenance": {"manager": "UNKNOWN"}, "location": "UNKNOWN", "elf": "UNKNOWN"}]},
        "hardware": {"os": {"id": "arch", "kernel": "7.0"}, "cpu": {"model": cpu_model, "features": {"avx2": True}, "logical_cpus": 4},
                     "memory": {"total_bytes": 8 << 30}, "gpu": {"devices": []}},
    }


def test_s11_hardware_difference_is_reported_not_claimed_exact() -> None:
    recorded = _env("Intel(R) Pentium(R) CPU")
    current = _env("Intel(R) Core(TM) i7-10850H")
    comp = {c["condition"]: c for c in rc.compare_environments(recorded, current, memory_limit_bytes=512 << 20, cpu_limit=1)}
    assert comp["CPU performance"]["classification"] == rc.NOT_REPRODUCIBLE
    assert comp["application revision (git)"]["classification"] == rc.EXACT
    assert comp["library libx.so.1"]["classification"] == rc.EXACT
    assert comp["memory limit"]["classification"] == rc.RECONSTRUCTED
    assert comp["CPU availability"]["classification"] == rc.RECONSTRUCTED


def test_s11b_changed_dependency_is_mismatch_never_silent_substitute() -> None:
    comp = {c["condition"]: c for c in rc.compare_environments(_env("X"), _env("X", lib_sha="d" * 64))}
    assert comp["library libx.so.1"]["classification"] == rc.MISMATCH
    assert comp["library libx.so.1"]["classification"] != rc.SUBSTITUTE


def test_s11c_missing_snapshot_is_unavailable_not_invented() -> None:
    comp = rc.compare_environments(None, _env("X"))
    assert comp[0]["classification"] == rc.UNAVAILABLE


# --- Scenario 12: fixed regression with explicit assertions --------------------------------

def _rec(seq: int, expected: int, observed: int, result: str) -> dict:
    return {"seq": seq, "result": result, "expected": {"status": expected},
            "observed": {"status": observed}, "notes": []}


def test_s12_fixed_regression_requires_explicit_assertions() -> None:
    recs = [_rec(0, 500, 200, rp.RESULT_DIVERGED), _rec(1, 200, 200, rp.RESULT_MATCHED)]
    v = rc.verdict(recs, "fixed", {0: 200})
    assert v["verdict"] == rc.EXPECTED_VERIFIED, v
    _must_raise(lambda: rc.verdict(recs, "fixed", None), "requires explicit assertions")


def test_s12b_divergence_without_assertion_is_not_called_fixed() -> None:
    recs = [_rec(0, 500, 200, rp.RESULT_DIVERGED), _rec(1, 200, 503, rp.RESULT_DIVERGED)]
    v = rc.verdict(recs, "fixed", {0: 200})
    assert v["verdict"] == rc.DIVERGED and "another recorded response changed" in v["reason"], v


def test_s12c_failed_assertion_is_diverged() -> None:
    recs = [_rec(0, 500, 500, rp.RESULT_DIVERGED)]
    assert rc.verdict(recs, "fixed", {0: 200})["verdict"] == rc.DIVERGED


def test_s12d_reproduce_classification_vocabulary() -> None:
    assert rc.verdict([_rec(0, 500, 500, rp.RESULT_MATCHED)], "reproduce")["verdict"] == rc.FAILURE_REPRODUCED
    assert rc.verdict([_rec(0, 200, 200, rp.RESULT_MATCHED)], "reproduce")["verdict"] == rc.INCONCLUSIVE
    assert rc.verdict([_rec(0, 500, 200, rp.RESULT_DIVERGED)], "reproduce")["verdict"] == rc.DIVERGED
    _must_raise(lambda: rc.verdict([_rec(0, 200, 200, rp.RESULT_MATCHED)], "fixed", {9: 200}), "unknown record seq")


# --- Constrained environments (validation) ---------------------------------------------------

def test_constraint_parsing_and_bounds() -> None:
    assert rp.parse_size("512MiB") == 512 << 20
    assert rp.parse_size("1GiB") == 1 << 30
    _must_raise(lambda: rp.parse_size("32MiB"), "between 64 MiB and 64 GiB")
    _must_raise(lambda: rp.parse_size("lots"), "invalid size")


def test_constrained_run_refuses_fractional_or_excessive_cpu() -> None:
    d = _tmp("cpu")
    try:
        proj = _project({"src/main.artha": "fn int main():\n    return 0\n"})
        bundle = d / "b.aurora"
        rp.write_bundle_atomic(bundle, rp.encode_bundle(rp.make_payload(
            name="x", fingerprint=rp.build_fingerprint(proj), aurora_version="0.2.0", ring=rp.Ring(10, 10**6),
            policy=rp.Policy(sensitive_names=frozenset()), rep=rp.RedactionReport(), profile="dev",
            records=[], record_origin="recorder_start")))
        orig = rp.isolation_available
        rp.isolation_available = lambda: True
        try:
            _must_raise(lambda: rp.run_replay(bundle_path=bundle, project_dir=proj, profile="dev",
                                              build=lambda *_: (Path("/bin/true"), Path("/")), cpu_limit=0),
                        "whole number of CPUs")
            _must_raise(lambda: rp.run_replay(bundle_path=bundle, project_dir=proj, profile="dev",
                                              build=lambda *_: (Path("/bin/true"), Path("/")), cpu_limit=10_000),
                        "whole number of CPUs")
        finally:
            rp.isolation_available = orig
    finally:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(proj, ignore_errors=True)


# --- Resource bounds ---------------------------------------------------------------------------

def test_timeline_is_bounded_and_counts_drops() -> None:
    tl = sv.Timeline(max_events=100, max_samples=50)
    for i in range(500):
        tl.event("k", sv.COMPLETED, str(i))
        tl.sample({"t_mono": float(i), "rss_bytes": i})
    assert len(tl.events) == 100 and tl.dropped_events == 400
    assert len(tl.samples) == 50 and tl.dropped_samples == 450


def test_sampling_interval_below_floor_is_refused() -> None:
    _must_raise(lambda: sv.supervise(["/bin/true"], interval_s=0.001), "below 10 ms")


# --- Privacy ---------------------------------------------------------------------------------------

def test_environment_snapshot_has_no_forbidden_fields_or_private_paths() -> None:
    snap = es.snapshot(project=REPO_ROOT / "examples" / "static-site", app_bin=None, profile="dev",
                       aurora_version="0.2.0", fingerprint="f" * 64, name="static-site", version=None)
    assert es.privacy_violations(snap) == []
    text = json.dumps(snap)
    for forbidden in (os.environ.get("USER", "\x00nouser"), os.uname().nodename):
        if forbidden and len(forbidden) > 2:
            assert forbidden not in text, "usernames and hostnames must not be collected"


def test_bundle_with_forbidden_environment_fields_is_refused() -> None:
    base = rp.make_payload(name="x", fingerprint="f" * 64, aurora_version="0.2.0", ring=rp.Ring(10, 10**6),
                           policy=rp.Policy(sensitive_names=frozenset()), rep=rp.RedactionReport(), profile="dev",
                           records=[], record_origin="recorder_start")
    for env, needle in (
        ({"schema": 1, "application": {}, "dependencies": {}, "hardware": {"hostname": "box"}}, "forbidden field"),
        ({"schema": 1, "application": {"home": "/home/alice/app"}, "dependencies": {}, "hardware": {}}, "forbidden field"),
        ({"schema": 1, "application": {"note": "/home/alice/app"}, "dependencies": {}, "hardware": {}}, "private path"),
        ({"schema": 1, "application": {}, "dependencies": {}, "hardware": {}, "extra": 1}, "unexpected structure"),
    ):
        p = dict(base)
        p["environment"] = env
        _must_raise(lambda p=p: rp.validate_payload(p), needle)


# --- Portability (Windows/macOS adapters plug into hostplat; see docs/REPLAY.md §12.2) -----

def test_portability_core_modules_import_without_posix_modules() -> None:
    """Import-time dependencies must not include POSIX-only modules (resource, fcntl)."""
    code = ("import sys\n"
            "sys.modules['resource'] = None\n"          # any import of resource now fails
            "sys.modules['fcntl'] = None\n"
            f"sys.path.insert(0, {str(CLI_DIR)!r})\n"
            "import hostplat, envsnap, doctor, supervisor, reproduce, report, replay\n"
            "print('imported')\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0 and "imported" in r.stdout, r.stderr


def test_portability_cli_entry_point_imports_without_posix_modules() -> None:
    """aurora.py runs on Windows too (the Windows desktop branch precedes Replay dispatch).
    Its import surface must not need POSIX-only modules."""
    code = ("import sys\n"
            "for m in ('resource', 'fcntl', 'termios', 'pwd', 'grp', 'pty'):\n"
            "    sys.modules[m] = None\n"
            f"sys.path.insert(0, {str(CLI_DIR)!r})\n"
            "import aurora\n"
            "print('cli-imported')\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0 and "cli-imported" in r.stdout, r.stderr


def test_portability_detect_format_recognises_each_family_without_running() -> None:
    d = _tmp("fmt")
    try:
        cases = {
            "elf": b"\x7fELF\x02\x01\x01", "macho": b"\xcf\xfa\xed\xfe\x07\x00", "pe": b"MZ\x90\x00",
            "script": b"#!/bin/sh\necho hi\n", "unknown": b"\x00\x01\x02\x03",
        }
        for fmt, data in cases.items():
            p = d / fmt
            p.write_bytes(data)
            assert hp.detect_format(p) == fmt, fmt
        assert hp.detect_format(d / "missing") == "unreadable"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_portability_macho_app_is_unverified_on_a_non_elf_host_not_an_error() -> None:
    d = _tmp("macho")
    try:
        app = d / "app"
        app.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 64)
        with _Host("darwin"):
            rep = dr.run_doctor(app_bin=app, project=None)
        assert not [f for f in rep["findings"] if f["severity"] == "ERROR"], rep["findings"]
        item = next(i for i in rep["items"] if i["name"] == "app")
        assert item["status"] == dr.UNVERIFIED and "format macho" in item["detail"], item
        assert rep["summary"] != "blocking problems found" or all(
            i["status"] != dr.REQUIRED_MISSING for i in rep["items"])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_portability_macho_app_on_linux_is_an_error_because_linux_cannot_check_it() -> None:
    d = _tmp("macho-linux")
    try:
        app = d / "app"
        app.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 64)
        with _Host("linux"):
            rep = dr.run_doctor(app_bin=app, project=None)
        assert any(f["severity"] == "ERROR" and "format: macho" in f["message"] for f in rep["findings"]), rep["findings"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_portability_unsupported_host_never_reports_required_missing_for_unverifiable_checks() -> None:
    d = _tmp("winlib")
    try:
        proj = d / "proj"
        proj.mkdir()
        (proj / "aurora.toml").write_text('[requires]\nlibraries = ["libnotthere.so.9"]\n', encoding="utf-8")
        with _Host("win32"):
            rep = dr.run_doctor(app_bin=None, project=proj)
        blocking = [i for i in rep["items"] if i["required"] and i["status"] in (dr.REQUIRED_MISSING, dr.VERSION_MISMATCH)]
        assert not blocking, blocking
        lib = next(i for i in rep["items"] if i["name"] == "libnotthere.so.9")
        assert lib["status"] == dr.UNVERIFIED and "not implemented for this host" in lib["detail"], lib
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_portability_snapshot_degrades_to_unknown_without_procfs() -> None:
    with _Host("win32"):
        snap = es.snapshot(project=REPO_ROOT / "examples" / "static-site", app_bin=None, profile="dev",
                           aurora_version="0.2.0", fingerprint="f" * 64, name="static-site", version=None)
        assert es.privacy_violations(snap) == []
        assert snap["hardware"]["cpu"]["model"] == es.UNKNOWN
        assert snap["hardware"]["memory"]["total_bytes"] == es.UNKNOWN
        assert snap["hardware"]["cpu"]["affinity_cpus"] == es.UNKNOWN


def test_portability_supervisor_without_procfs_reports_unknown_not_invented_samples() -> None:
    d = _tmp("noproc")
    try:
        if hp.HOST != "linux":
            print("SKIP: supervisor launch needs a runnable binary; covered on Linux only")
            return
        app = _cc("int main(void){ return 0; }\n", d / "app")
        with _Host("win32"):
            res = sv.supervise([str(app)], timeout_s=5, interval_s=0.02)
        assert res["timeline"]["samples"] == []
        ev = next(e for e in res["events"] if e["kind"] == "resource_sampling")
        assert ev["status"] == sv.UNKNOWN and not ev["confirmed"]
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_portability_resource_hooks_refused_before_launch_on_non_posix() -> None:
    d = _tmp("hook")
    try:
        app = d / "app"
        app.write_text("x", encoding="utf-8")
        with _Host("win32"):
            _must_raise(lambda: sv.supervise([str(app)], timeout_s=1, preexec_fn=lambda: None), "need a POSIX host")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_portability_replay_fails_closed_without_isolation_or_limits() -> None:
    proj = _project({"src/main.artha": "fn int main():\n    return 0\n"})
    d = _tmp("noiso")
    try:
        bundle = d / "b.aurora"
        rp.write_bundle_atomic(bundle, rp.encode_bundle(rp.make_payload(
            name="x", fingerprint=rp.build_fingerprint(proj), aurora_version="0.2.0", ring=rp.Ring(10, 10**6),
            policy=rp.Policy(sensitive_names=frozenset()), rep=rp.RedactionReport(), profile="dev",
            records=[], record_origin="recorder_start")))
        with _Host("win32"):
            assert rp.isolation_available() is False
            _must_raise(lambda: rp.run_replay(bundle_path=bundle, project_dir=proj, profile="dev",
                                              build=lambda *_: (Path("/bin/true"), Path("/"))),
                        "isolation unavailable")
        with _Host("darwin"):
            _must_raise(lambda: rp.run_replay(bundle_path=bundle, project_dir=proj, profile="dev",
                                              build=lambda *_: (Path("/bin/true"), Path("/")), memory_limit=512 << 20),
                        "isolation unavailable")
    finally:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(proj, ignore_errors=True)


def test_portability_limit_refused_when_host_cannot_enforce_it() -> None:
    """Even with isolation available, an unenforceable constraint must be refused, not dropped."""
    proj = _project({"src/main.artha": "fn int main():\n    return 0\n"})
    d = _tmp("nolim")
    try:
        bundle = d / "b.aurora"
        rp.write_bundle_atomic(bundle, rp.encode_bundle(rp.make_payload(
            name="x", fingerprint=rp.build_fingerprint(proj), aurora_version="0.2.0", ring=rp.Ring(10, 10**6),
            policy=rp.Policy(sensitive_names=frozenset()), rep=rp.RedactionReport(), profile="dev",
            records=[], record_origin="recorder_start")))
        orig = rp.isolation_available
        rp.isolation_available = lambda: True
        try:
            with _Host("darwin"):
                _must_raise(lambda: rp.run_replay(bundle_path=bundle, project_dir=proj, profile="dev",
                                                  build=lambda *_: (Path("/bin/true"), Path("/")), memory_limit=512 << 20),
                            "not implemented for this host")
        finally:
            rp.isolation_available = orig
    finally:
        shutil.rmtree(d, ignore_errors=True)
        shutil.rmtree(proj, ignore_errors=True)


def test_v1_bundle_remains_readable() -> None:
    p = rp.make_payload(name="x", fingerprint="f" * 64, aurora_version="0.2.0", ring=rp.Ring(10, 10**6),
                        policy=rp.Policy(sensitive_names=frozenset()), rep=rp.RedactionReport(), profile="dev",
                        records=[], record_origin="recorder_start")
    p["version"] = 1
    rp.validate_payload(p)


# --- Report safety ---------------------------------------------------------------------------------

def test_report_escapes_recorded_content_and_has_no_scripts() -> None:
    payload = rp.make_payload(name="<script>alert(1)</script>", fingerprint="f" * 64, aurora_version="0.2.0",
                              ring=rp.Ring(10, 10**6), policy=rp.Policy(sensitive_names=frozenset()),
                              rep=rp.RedactionReport(), profile="dev", records=[], record_origin="recorder_start")
    data = rpt.build_data(payload, None)
    html_text = rpt.render_html(data)
    assert "<script>alert(1)</script>" not in html_text
    assert "&lt;script&gt;" in html_text
    assert "<script" not in html_text.lower().replace("<script>alert", "")
    assert "Content-Security-Policy" in html_text and "default-src &#x27;none&#x27;" in html_text  # html-escaped quotes
    assert "http://" not in html_text and "https://" not in html_text


# --- Reproduction packages ------------------------------------------------------------------------

def test_package_is_data_only_and_detects_tampering() -> None:
    d = _tmp("pkg")
    try:
        payload = rp.make_payload(name="x", fingerprint="f" * 64, aurora_version="0.2.0", ring=rp.Ring(10, 10**6),
                                  policy=rp.Policy(sensitive_names=frozenset()), rep=rp.RedactionReport(), profile="dev",
                                  records=[], record_origin="recorder_start")
        data = rp.encode_bundle(payload)
        pkg = rc.build_package(out_dir=d / "bug-0001", bundle_path=d / "x.aurora", bundle_bytes=data, payload=payload,
                               current_env=_env("X"), report_html="<html></html>", timeline=None)
        assert rc.verify_package(pkg)["ok"]
        names = {p.name for p in pkg.iterdir()}
        assert names == {"manifest.json", "bundle.aurora", "dependencies.lock", "environment.json", "events.json",
                         "comparison.json", "report.html", "reproduce.plan.json"}, names
        assert not any(n.endswith((".py", ".sh", ".so", ".artha")) for n in names)
        (pkg / "report.html").write_text("tampered", encoding="utf-8")
        assert rc.verify_package(pkg)["mismatched"] == ["report.html"]
        (pkg / "extra.py").write_text("print(1)", encoding="utf-8")
        assert "extra.py" in rc.verify_package(pkg)["unexpected"]
        _must_raise(lambda: rc.build_package(out_dir=pkg, bundle_path=d / "x", bundle_bytes=data, payload=payload,
                                             current_env=_env("X"), report_html="", timeline=None), "not empty")
    finally:
        shutil.rmtree(d, ignore_errors=True)


PORTABILITY_TESTS: list = []


def portability(fn):
    PORTABILITY_TESTS.append(fn)
    return fn


def main() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        if getattr(fn, "needs_linux", False) and hp.HOST != "linux":
            print(f"[skip] phase2: {name}: needs a Linux host (current host: {hp.HOST})")
            continue
        try:
            fn()
            print(f"[ok] phase2: {name}")
        except Exception as exc:  # noqa: BLE001 - every failure is reported, then exit non-zero
            failed += 1
            print(f"[FAIL] phase2: {name}: {exc}")
    if failed:
        print(f"{failed} phase2 test(s) FAILED")
        return 1
    print(f"ALL {len(tests)} PHASE 2 TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
