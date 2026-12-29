"""Tests for the developer-enabled report sender (ADR-020 amendment, 2026-12-29).

Covers: HTTPS-only endpoints, no credentials, refusal of bundles that fail their checksum or are not report.aurbug,
redirect refusal, the .zip wrapper, and the config rules for auto_send/report_url. A live HTTPS upload to a real
endpoint is NOT tested here; it needs a developer-run endpoint and is recorded as unverified in docs/REPLAY.md."""
from __future__ import annotations

import io
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CLI_DIR = REPO / "src" / "cli"
sys.path.insert(0, str(CLI_DIR))

import bugreport  # noqa: E402
import recording  # noqa: E402
import replay_send  # noqa: E402


def _bundle(tmp: Path) -> Path:
    blob = bugreport.build_export(
        session_snapshot={"events": [], "dropped_events": 0, "refused_screenshots": 0},
        description="", screenshot_bytes={}, environment=None, redactions={"policy": "test"})
    path = tmp / "report.aurbug"
    path.write_bytes(blob)
    path.chmod(0o600)
    return path


def _cli(*args: str) -> tuple[int, str]:
    r = subprocess.run([sys.executable, "-I", str(CLI_DIR / "replay_send.py"), *args],
                       capture_output=True, text=True, timeout=60)
    return r.returncode, r.stderr


def test_only_https_endpoints_are_accepted() -> None:
    for bad in ["http://example.com/up", "ftp://example.com/up", "https://user:pw@example.com/up",
                "https:///nohost", "https://example.com/a\"b", "https://example.com/a b"]:
        try:
            recording.validate_report_url(bad)
        except recording.RecordingError:
            continue
        raise AssertionError(f"accepted {bad!r}")
    assert recording.validate_report_url("https://example.com/upload") == "https://example.com/upload"


def test_bundle_must_be_report_aurbug_and_pass_its_checksum() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        good = _bundle(Path(tmp))
        other = Path(tmp) / "notes.aurbug"
        other.write_bytes(good.read_bytes())
        try:
            replay_send.read_bundle(other)
        except replay_send.SendRefused:
            pass
        else:
            raise AssertionError("accepted a bundle with the wrong file name")
        data = bytearray(good.read_bytes())
        data[-1] ^= 0x01
        good.write_bytes(bytes(data))
        try:
            replay_send.read_bundle(good)
        except replay_send.SendRefused as exc:
            assert "integrity" in str(exc)
        else:
            raise AssertionError("accepted a corrupt bundle")


def test_package_is_a_zip_holding_the_report() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        raw = _bundle(Path(tmp)).read_bytes()
    with zipfile.ZipFile(io.BytesIO(replay_send.package(raw))) as zf:
        assert zf.namelist() == ["report.aurbug"]
        assert zf.read("report.aurbug") == raw


def test_redirects_are_refused() -> None:
    handler = replay_send._NoRedirect()
    try:
        handler.redirect_request(None, None, 302, "Found", {}, "https://elsewhere.example/")
    except replay_send.SendRefused as exc:
        assert "redirect refused" in str(exc)
    else:
        raise AssertionError("redirect was followed")


def test_cli_refuses_without_sending() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        good = _bundle(Path(tmp))
        rc, err = _cli("send", "--bundle", str(good), "--url", "http://example.com/up")
        assert rc == 2 and "https" in err, (rc, err)
        rc, err = _cli("send", "--bundle", str(good), "--url", "https://u:p@example.com/up")
        assert rc == 2 and "credentials" in err, (rc, err)
        rc, _err = _cli("send", "--bundle", str(good))
        assert rc == 2


def test_config_requires_an_https_url_when_auto_send_is_on() -> None:
    cfg = recording.load_config({"enabled": True, "auto_send": True,
                                 "report_url": "https://reports.example.com/upload"})
    assert cfg.auto_send is True and cfg.report_url == "https://reports.example.com/upload"
    for raw in ({"enabled": True, "auto_send": True},
                {"enabled": True, "auto_send": True, "report_url": "http://reports.example.com/upload"}):
        try:
            recording.load_config(raw)
        except recording.RecordingError:
            continue
        raise AssertionError(f"accepted {raw}")
    default = recording.load_config({"enabled": True})
    assert default.auto_send is False and default.report_url == ""


def main() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"[ok] replay-send: {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[FAIL] replay-send: {name}: {exc}")
    if failed:
        print(f"{failed} replay-send test(s) FAILED")
        return 1
    print(f"ALL {len(tests)} REPLAY SEND TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
