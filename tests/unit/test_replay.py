#!/usr/bin/env python3
"""Aurora Replay tests (ADR-018): round-trip, adversarial parsing, privacy, isolation,
resource bounds, result classification, end-to-end replay and regression generation.

Run: python3 tests/unit/test_replay.py   (end-to-end cases are skipped with a notice when
network namespaces are unavailable; replay itself then refuses to run.)
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_DIR = REPO_ROOT / "src" / "cli"
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

import aurora  # noqa: E402
import replay as rp  # noqa: E402

POLICY = rp.Policy(sensitive_names=frozenset({"password", "api_key"}))
SECRET_COOKIE = "sid=SESSIONSECRET0123456789abcdefABCDEF"
SECRET_TOKEN = "QUERYSECRETabcdefghijklmnopqrstuvwxyz0123"


def _exchange(seq: int = 0, *, target: str = "/", req_headers=None, req_body: bytes = b"",
              status: int = 200, resp_headers=None, resp_body: bytes = b"", method: str = "GET",
              policy: rp.Policy = POLICY, rep: rp.RedactionReport | None = None) -> rp.Record:
    return rp.redact_exchange(
        seq=seq, t_ms=1.5, method=method, target=target,
        request_headers=req_headers or [("Accept", "text/html")],
        request_body=req_body, status=status,
        response_headers=resp_headers or [("Content-Type", "text/html; charset=utf-8")],
        response_body=resp_body, policy=policy, rep=rep or rp.RedactionReport(),
    )


def _payload(records: list[rp.Record], *, rep: rp.RedactionReport | None = None, fp: str = "a" * 64) -> dict:
    ring = rp.Ring(200, 8 * 1024 * 1024)
    for r in records:
        ring.add(r)
    return rp.make_payload(name="demo", fingerprint=fp, aurora_version="0.2.0", ring=ring, policy=POLICY,
                           rep=rep or rp.RedactionReport(), profile="dev",
                           records=ring.snapshot(), record_origin="recorder_start")


def _raw_bundle(payload_bytes: bytes) -> bytes:
    head = rp.MAGIC + len(payload_bytes).to_bytes(4, "big")
    return head + payload_bytes + hashlib.sha256(head + payload_bytes).digest()


def _must_fail(fn, needle: str) -> None:
    try:
        fn()
    except rp.ReplayError as exc:
        assert needle in str(exc), f"expected '{needle}' in error, got: {exc}"
        return
    raise AssertionError(f"expected ReplayError containing '{needle}'")


# --- round-trip ------------------------------------------------------------------

def test_round_trip_preserves_records_and_checksum() -> None:
    rec = _exchange(0, target="/items?page=2", resp_body=b"<html>x</html>")
    payload = _payload([rec])
    data = rp.encode_bundle(payload)
    back = rp.decode_bundle(data)
    assert back == json.loads(json.dumps(payload))
    assert data == rp.encode_bundle(back), "canonical encoding must be stable"


def test_file_round_trip_is_atomic_and_private() -> None:
    d = Path(tempfile.mkdtemp(prefix="replay-test-"))
    try:
        out = d / "bug.aurora"
        rp.write_bundle_atomic(out, rp.encode_bundle(_payload([_exchange()])))
        payload, data = rp.load_bundle(out)
        assert payload["records"][0]["path"] == "/"
        assert oct(out.stat().st_mode & 0o777) == "0o600"
        assert not [p for p in d.iterdir() if p.name.startswith(".aurora-replay-")], "temp file left behind"
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --- adversarial parsing -----------------------------------------------------------

def test_rejects_bad_magic_truncation_and_length_mismatch() -> None:
    good = rp.encode_bundle(_payload([_exchange()]))
    _must_fail(lambda: rp.decode_bundle(b"NOTAURORA" + good[8:]), "bad magic")
    _must_fail(lambda: rp.decode_bundle(good[:-5]), "length field")
    _must_fail(lambda: rp.decode_bundle(good[:10]), "size out of bounds")
    _must_fail(lambda: rp.decode_bundle(good + b"x"), "length field")


def test_rejects_checksum_corruption() -> None:
    good = bytearray(rp.encode_bundle(_payload([_exchange()])))
    good[len(rp.MAGIC) + 6] ^= 0x01
    _must_fail(lambda: rp.decode_bundle(bytes(good)), "checksum mismatch")


def test_rejects_duplicate_keys_and_non_finite_numbers_even_with_valid_checksum() -> None:
    p = rp.canonical_json(_payload([_exchange()]))
    dup = p.replace(b'"format":', b'"format":"x","format":', 1)
    _must_fail(lambda: rp.decode_bundle(_raw_bundle(dup)), "duplicate key")
    nan = p.replace(b'"t_ms":1.5', b'"t_ms":NaN', 1)
    _must_fail(lambda: rp.decode_bundle(_raw_bundle(nan)), "strict JSON")


def test_rejects_schema_violations() -> None:
    base = _payload([_exchange()])

    def mutate(fn, needle: str) -> None:
        p = copy.deepcopy(base)
        fn(p)
        _must_fail(lambda: rp.decode_bundle(rp.encode_bundle(p)), needle)

    mutate(lambda p: p.__setitem__("extra", 1), "unexpected")
    mutate(lambda p: p["records"][0].__setitem__("method", "CONNECT"), "method not allowed")
    mutate(lambda p: p["records"][0]["response"].__setitem__("status", 42), "out of range")
    mutate(lambda p: p.__setitem__("random", "seed=1234"), "random values must never be captured")
    mutate(lambda p: p["records"][0].__setitem__("path", "no-slash"), "must start with /")
    mutate(lambda p: p["records"][0]["request_body"].__setitem__("state", "raw"), "unknown body state")
    mutate(lambda p: p["records"][0]["request_body"].update({"state": "recorded", "data": "{not json"}), "not JSON")
    mutate(lambda p: p["records"][0].__setitem__("path", "/" + "a" * 3000), "invalid string")
    mutate(lambda p: p["records"][0]["headers"].append(["x", "y\x00z"]), "invalid string")


def test_rejects_too_many_records_and_oversize_files() -> None:
    rec = copy.deepcopy(rp.decode_bundle(rp.encode_bundle(_payload([_exchange()]))))
    many = copy.deepcopy(rec)
    many["records"] = [dict(rec["records"][0], seq=i) for i in range(rp.MAX_RECORDS_READ + 1)]
    _must_fail(lambda: rp.decode_bundle(_raw_bundle(rp.canonical_json(many))), "too many records")
    _must_fail(lambda: rp.decode_bundle(b"A" * (rp.MAX_BUNDLE_BYTES + 1)), "size out of bounds")


def test_rejects_unsupported_format_version() -> None:
    p = _payload([_exchange()])
    p["version"] = 2
    _must_fail(lambda: rp.decode_bundle(rp.encode_bundle(p)), "unsupported bundle format")


# --- privacy -----------------------------------------------------------------------

def test_sensitive_headers_query_and_bodies_never_reach_the_bundle() -> None:
    rep = rp.RedactionReport()
    rec = rp.redact_exchange(
        seq=0, t_ms=0.0, method="POST", target=f"/login?token={SECRET_TOKEN}&q=ok",
        request_headers=[("Cookie", SECRET_COOKIE), ("Authorization", "Bearer " + SECRET_TOKEN),
                         ("Content-Type", "application/json"), ("Accept", "application/json")],
        request_body=b'{"password":"hunter2hunter2","name":"ana"}', status=200,
        response_headers=[("Content-Type", "application/json"), ("Set-Cookie", SECRET_COOKIE)],
        response_body=b'{"api_key":"KEYVALUE000000000000000000000000"}',
        policy=POLICY, rep=rep,
    )
    data = rp.encode_bundle(_payload([rec], rep=rep))
    for secret in (SECRET_COOKIE, SECRET_TOKEN, "hunter2hunter2", "KEYVALUE", "Bearer"):
        assert secret.encode() not in data, f"secret leaked: {secret}"
    assert rec.complete is False, "session-bearing request must be marked incomplete"
    assert "cookie" in rep.removed_headers and "authorization" in rep.removed_headers
    assert "token" in rep.redacted_query


def test_bodies_excluded_by_default_and_json_keys_redacted_when_opted_in() -> None:
    rep = rp.RedactionReport()
    body = b'{"password":"hunter2hunter2","name":"ana"}'
    rec = _exchange(req_headers=[("Content-Type", "application/json")], req_body=body, method="POST", rep=rep)
    assert rec.request_body == {"state": "excluded", "length": len(body)}
    assert rec.complete is False

    opt = rp.Policy(sensitive_names=POLICY.sensitive_names, record_bodies=True)
    rep2 = rp.RedactionReport()
    rec2 = _exchange(req_headers=[("Content-Type", "application/json")], req_body=body, method="POST", policy=opt, rep=rep2)
    assert rec2.request_body["state"] == "recorded"
    assert "hunter2" not in rec2.request_body["data"]
    assert '"password":"[REDACTED]"' in rec2.request_body["data"]
    assert rec2.complete is True


def test_query_values_are_allowlisted_and_token_like_values_removed() -> None:
    allow = rp.Policy(sensitive_names=POLICY.sensitive_names, query_allow=frozenset({"page"}))
    rep = rp.RedactionReport()
    rec = _exchange(target=f"/list?page=3&filter=abc&x={SECRET_TOKEN}", policy=allow, rep=rep)
    values = dict((n, v) for n, v in rec.query)
    assert values["page"] == "3"
    assert values["filter"] == rp.REDACTED and values["x"] == rp.REDACTED
    assert SECRET_TOKEN not in json.dumps(rec.to_json())


def test_long_token_path_segments_are_redacted() -> None:
    rep = rp.RedactionReport()
    rec = _exchange(target=f"/reset/{SECRET_TOKEN}", rep=rep)
    assert rec.path == f"/reset/{rp.REDACTED}"
    assert rep.redacted_path_segments == 1


def test_sensitive_names_come_from_contracts_and_shield_metadata() -> None:
    d = Path(tempfile.mkdtemp(prefix="replay-proj-"))
    try:
        (d / "contracts").mkdir()
        (d / "contracts" / "user.contracts.toml").write_text(
            'schema = 1\n[types.User]\ndescription = "test"\n'
            'fields.id = { type = "i64", required = true }\n'
            'fields.email_hint = { type = "str", required = true, secret = true }\n'
            'fields.pin = { type = "str", required = true, private = true }\n', encoding="utf-8")
        (d / "aurora.toml").write_text('[shield]\nsensitive_fields = ["ssn_last4"]\n', encoding="utf-8")
        names = rp.sensitive_names_for_project(d)
        assert "email_hint" in names and "pin" in names and "ssn_last4" in names, names
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_bad_shield_metadata_is_rejected() -> None:
    d = Path(tempfile.mkdtemp(prefix="replay-proj-"))
    try:
        (d / "aurora.toml").write_text('[shield]\nsensitive_fields = "oops"\n', encoding="utf-8")
        _must_fail(lambda: rp.sensitive_names_for_project(d), "must be a list")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_inspect_shows_redaction_report_before_sharing() -> None:
    rep = rp.RedactionReport()
    rec = _exchange(req_headers=[("Cookie", SECRET_COOKIE)], rep=rep)
    payload = _payload([rec], rep=rep)
    text = rp.inspect_text(payload, 123)
    assert "headers removed" in text and "cookie" in text
    assert SECRET_COOKIE not in text


# --- isolation ---------------------------------------------------------------------

def test_replay_blocked_without_network_isolation() -> None:
    d = Path(tempfile.mkdtemp(prefix="replay-iso-"))
    original = rp.isolation_available
    try:
        bundle = d / "b.aurora"
        rp.write_bundle_atomic(bundle, rp.encode_bundle(_payload([_exchange()], fp=rp.build_fingerprint(REPO_ROOT / "examples" / "static-site"))))
        rp.isolation_available = lambda: False
        _must_fail(lambda: rp.run_replay(bundle_path=bundle, project_dir=REPO_ROOT / "examples" / "static-site",
                                         profile="dev", build=lambda *_: (Path("/bin/true"), Path("/"))),
                   "blocked: network namespace isolation unavailable")
    finally:
        rp.isolation_available = original
        shutil.rmtree(d, ignore_errors=True)


def test_replay_blocked_on_build_drift_unless_allowed() -> None:
    d = Path(tempfile.mkdtemp(prefix="replay-iso-"))
    original = rp.isolation_available
    try:
        bundle = d / "b.aurora"
        rp.write_bundle_atomic(bundle, rp.encode_bundle(_payload([_exchange()], fp="0" * 64)))
        rp.isolation_available = lambda: True
        _must_fail(lambda: rp.run_replay(bundle_path=bundle, project_dir=REPO_ROOT / "examples" / "static-site",
                                         profile="dev", build=lambda *_: (Path("/bin/true"), Path("/"))),
                   "does not match the bundle's build fingerprint")
    finally:
        rp.isolation_available = original
        shutil.rmtree(d, ignore_errors=True)


# --- resource bounds ---------------------------------------------------------------

def test_ring_is_bounded_by_count_and_bytes() -> None:
    ring = rp.Ring(max_records=3, max_bytes=10_000_000)
    for i in range(10):
        ring.add(_exchange(i))
    assert len(ring.snapshot()) == 3 and ring.evicted == 7
    assert [r["seq"] for r in ring.snapshot()] == [7, 8, 9]

    small = rp.Ring(max_records=100, max_bytes=600)
    for i in range(20):
        small.add(_exchange(i))
    assert sum(len(rp.canonical_json(r)) for r in small.snapshot()) <= 600
    assert small.evicted > 0


def test_oversize_single_record_is_dropped_and_counted() -> None:
    ring = rp.Ring(max_records=10, max_bytes=50)
    ring.add(_exchange(0, resp_body=b"x" * 10))
    assert ring.snapshot() == [] and ring.dropped_oversize == 1


def test_proxy_listens_only_on_loopback() -> None:
    _must_fail(lambda: rp._parse_hostport("0.0.0.0:9090", "--listen"), "127.0.0.1")
    _must_fail(lambda: rp._parse_hostport("10.0.0.5:9090", "--listen"), "127.0.0.1")
    _must_fail(lambda: rp._parse_hostport("127.0.0.1:70000", "--listen"), "out of range")
    assert rp._parse_hostport("127.0.0.1:9090", "--listen") == ("127.0.0.1", 9090)


def test_bundle_body_limit_is_enforced_by_encoder() -> None:
    big = _exchange(resp_body=b"x" * 100)
    payload = _payload([big])
    payload["records"] = [big.to_json()] * 1
    payload["records"][0]["response"]["body"] = {"state": "recorded", "length": 1, "data": "x" * (rp.MAX_PAYLOAD_BYTES + 10)}
    _must_fail(lambda: rp.encode_bundle(payload), "exceeds size limit")


# --- result classification ---------------------------------------------------------

def test_aggregate_precedence_and_partial_bundles() -> None:
    m = {"result": rp.RESULT_MATCHED}
    d = {"result": rp.RESULT_DIVERGED}
    i = {"result": rp.RESULT_INCONCLUSIVE}
    assert rp.aggregate([m, m], partial=False) == rp.RESULT_MATCHED
    assert rp.aggregate([m, i], partial=False) == rp.RESULT_INCONCLUSIVE
    assert rp.aggregate([m, d, i], partial=False) == rp.RESULT_DIVERGED
    assert rp.aggregate([m, m], partial=True) == rp.RESULT_INCONCLUSIVE
    assert rp.aggregate([], partial=False) == rp.RESULT_INCONCLUSIVE
    assert [rp.exit_code_for(x) for x in (rp.RESULT_MATCHED, rp.RESULT_DIVERGED, rp.RESULT_INCONCLUSIVE)] == [0, 1, 2]


# --- end-to-end (requires namespaces and a real build) ------------------------------

def _record_static_site(bundle_out: Path, paths: list[str]) -> None:
    """Records a clean session against examples/static-site through the real proxy."""
    import threading
    import time

    project = REPO_ROOT / "examples" / "static-site"
    bin_path, _pub = aurora.build_project(project, "dev")
    app_env = dict(os.environ, AURORA_HOST="127.0.0.1", AURORA_PORT="18080",
                   AURORA_PUBLIC_DIR=str(project / "public"), AURORA_DEV_MODE="1")
    app = subprocess.Popen([str(bin_path)], cwd=str(project), env=app_env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import http.client

        for _ in range(100):
            try:
                c = http.client.HTTPConnection("127.0.0.1", 18080, timeout=0.5)
                c.request("GET", "/")
                c.getresponse().read()
                c.close()
                break
            except OSError:
                time.sleep(0.05)
        ring = rp.Ring(200, 8 * 1024 * 1024)
        policy = rp.Policy(sensitive_names=rp.sensitive_names_for_project(project))
        stop = threading.Event()
        ready: dict[str, int] = {}

        def ready_cb(port: int) -> None:
            ready["port"] = port

        t = threading.Thread(target=rp.record_session, kwargs=dict(
            listen="127.0.0.1:0", upstream="127.0.0.1:18080", out=bundle_out, project_dir=project,
            policy=policy, name="static-site", profile="dev", ring=ring, recording=True,
            aurora_version="0.2.0", stop_event=stop, ready=ready_cb), daemon=True)
        t.start()
        for _ in range(100):
            if "port" in ready:
                break
            time.sleep(0.02)
        for p in paths:
            c = http.client.HTTPConnection("127.0.0.1", ready["port"], timeout=5)
            c.request("GET", p)
            c.getresponse().read()
            c.close()
        stop.set()
        t.join(timeout=10)
    finally:
        app.terminate()
        app.wait(timeout=5)


def test_end_to_end_matched_then_regression_test_generation() -> None:
    if not rp.isolation_available():
        print("SKIP end-to-end replay: network namespace isolation unavailable")
        return
    d = Path(tempfile.mkdtemp(prefix="replay-e2e-"))
    try:
        bundle = d / "clean.aurora"
        _record_static_site(bundle, ["/", "/styles.css", "/missing"])
        project = REPO_ROOT / "examples" / "static-site"
        report = rp.run_replay(bundle_path=bundle, project_dir=project, profile="dev",
                               build=lambda p, prof: aurora.build_project(p, prof))
        assert report["result"] == rp.RESULT_MATCHED, json.dumps(report, indent=2)
        assert report["isolation"]["external_connect"] == "refused"

        out = d / "tests_regression"
        test_path = rp.generate_regression_test(bundle_path=bundle, project_dir=project, out_dir=out,
                                                expect="reproduce", aurora_script=CLI_DIR / "aurora.py")
        again = d / "tests_regression_2"
        test_path2 = rp.generate_regression_test(bundle_path=bundle, project_dir=project, out_dir=again,
                                                 expect="reproduce", aurora_script=CLI_DIR / "aurora.py")
        assert test_path.read_bytes() == test_path2.read_bytes(), "generated test must be reproducible"
        run = subprocess.run([sys.executable, str(test_path)], capture_output=True, text=True, timeout=600)
        assert run.returncode == 0, run.stderr + run.stdout

        # A changed fixture must make the generated test refuse to run (exit 2).
        fixture = next((out / "fixtures").iterdir())
        original = fixture.read_bytes()
        fixture.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        tampered = subprocess.run([sys.executable, str(test_path)], capture_output=True, text=True, timeout=60)
        assert tampered.returncode == 2, tampered.returncode
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_end_to_end_divergence_is_detected() -> None:
    if not rp.isolation_available():
        print("SKIP end-to-end divergence: network namespace isolation unavailable")
        return
    d = Path(tempfile.mkdtemp(prefix="replay-div-"))
    try:
        clean = d / "clean.aurora"
        _record_static_site(clean, ["/", "/styles.css"])
        payload, _ = rp.load_bundle(clean)
        payload["records"][0]["response"]["status"] = 500  # recorded behaviour the app does not produce
        tampered = d / "tampered.aurora"
        rp.write_bundle_atomic(tampered, rp.encode_bundle(payload))
        project = REPO_ROOT / "examples" / "static-site"
        report = rp.run_replay(bundle_path=tampered, project_dir=project, profile="dev",
                               build=lambda p, prof: aurora.build_project(p, prof))
        assert report["result"] == rp.RESULT_DIVERGED, json.dumps(report, indent=2)
        assert report["records"][0]["result"] == rp.RESULT_DIVERGED
        assert report["records"][1]["result"] == rp.RESULT_MATCHED
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"[ok] replay: {name}")
        except Exception as exc:  # noqa: BLE001 - report every failure, then exit non-zero
            failed += 1
            print(f"[FAIL] replay: {name}: {exc}")
    if failed:
        print(f"{failed} replay test(s) FAILED")
        return 1
    print(f"ALL {len(tests)} REPLAY TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
