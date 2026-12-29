#!/usr/bin/env python3
"""Aurora Replay Phase 3 verification (ADR-020): shortcut and config validation, the recording
state machine, bounded screenshots and events, the AURBUG1 container (strict reader,
adversarial inputs), report escaping, and compatibility with existing Replay bundles.

Fusion GUI, native capture and crash recovery are NOT covered here: they are deferred (REPLAY.md §13).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_DIR = REPO_ROOT / "src" / "cli"
if str(CLI_DIR) not in sys.path:
    sys.path.insert(0, str(CLI_DIR))

import bugreport as br  # noqa: E402
import recording as rec  # noqa: E402
import replay as rp  # noqa: E402


def _png(w: int = 16, h: int = 12) -> bytes:
    """A PNG header with IHDR dimensions. Only the header is checked; pixel data is never decoded."""
    return rec.PNG_SIGNATURE + b"\x00\x00\x00\x0dIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big") + b"\x08\x06\x00\x00\x00" + b"\x00" * 16


def _cfg(**over) -> rec.ReplayUiConfig:
    raw = {"enabled": True}
    raw.update(over)
    return rec.load_config(raw)


def _fake_clock():
    t = [0.0]

    def tick() -> float:
        return t[0]

    def advance(dt: float) -> None:
        t[0] += dt

    return tick, advance


def _must_raise(fn, needle: str) -> None:
    try:
        fn()
    except (rec.RecordingError, br.BugReportError, ValueError) as exc:
        assert needle in str(exc), f"expected '{needle}' in: {exc}"
        return
    raise AssertionError(f"expected an error containing '{needle}'")


def _craft(header: object, blobs: list[bytes], *, trailer_ok: bool = True) -> bytes:
    """Builds a container from an arbitrary header, with a valid trailer unless told otherwise."""
    head = json.dumps(header).encode("ascii")
    body = br.MAGIC + len(head).to_bytes(4, "big") + head + b"".join(blobs)
    trailer = hashlib.sha256(body).digest() if trailer_ok else b"\x00" * 32
    return body + trailer


def _entries(**extra) -> dict[str, bytes]:
    base = {
        "report.json": b"{}\n", "report.html": b"<html></html>", "description.txt": b"",
        "environment.json": b"{}", "dependencies.lock": b"{}", "events.json": b"[]",
        "resources.json": b"{}", "redactions.json": b"{}",
    }
    base.update(extra)
    return base


# --- Shortcuts and configuration -------------------------------------------------------

def test_defaults_are_disabled_with_spec_shortcuts() -> None:
    cfg = rec.load_config(None)
    assert cfg.enabled is False
    assert cfg.debug_shortcut.canonical() == "Shift+Super+F6"
    assert cfg.screenshot_shortcut.canonical() == "F10"
    assert cfg.auto_upload is False


def test_spec_configuration_is_accepted() -> None:
    cfg = rec.load_config({"enabled": True, "debug_shortcut": "Super+Shift+F6", "screenshot_shortcut": "F10",
                           "allow_user_remapping": True, "capture_screenshots": True,
                           "allow_bug_description": True, "auto_upload": False})
    assert cfg.enabled and cfg.capture_screenshots


def test_auto_upload_is_refused() -> None:
    _must_raise(lambda: rec.load_config({"enabled": True, "auto_upload": True}), "never uploads")


def test_unknown_and_non_boolean_keys_are_refused() -> None:
    _must_raise(lambda: rec.load_config({"enabled": True, "telemetry": True}), "unknown [replay] key")
    _must_raise(lambda: rec.load_config({"enabled": "yes"}), "must be true or false")


def test_shortcut_conflicts_are_refused() -> None:
    _must_raise(lambda: rec.load_config({"enabled": True, "debug_shortcut": "F10"}), "needs a modifier")
    _must_raise(lambda: rec.load_config({"enabled": True, "debug_shortcut": "Super+F10", "screenshot_shortcut": "Super+F10"}),
                "must differ")
    _must_raise(lambda: rec.load_config({"enabled": True, "debug_shortcut": "Ctrl+C"}), "reserved")
    _must_raise(lambda: rec.load_config({"enabled": True, "debug_shortcut": "Hyper+F6"}), "unknown modifier")
    _must_raise(lambda: rec.load_config({"enabled": True, "debug_shortcut": "Super+Shift+"}), "invalid shortcut")


def test_sensitive_regions_fail_closed_while_screenshots_enabled() -> None:
    region = {"x": 0, "y": 0, "w": 10, "h": 10}
    _must_raise(lambda: rec.load_config({"enabled": True, "sensitive_regions": [region]}), "fail closed")
    cfg = rec.load_config({"enabled": True, "capture_screenshots": False, "sensitive_regions": [region]})
    assert cfg.sensitive_regions == [region]


def test_malformed_sensitive_regions_are_refused() -> None:
    _must_raise(lambda: rec.load_config({"enabled": True, "capture_screenshots": False,
                                         "sensitive_regions": [{"x": -1, "y": 0, "w": 1, "h": 1}]}), "integer")
    _must_raise(lambda: rec.load_config({"enabled": True, "capture_screenshots": False,
                                         "sensitive_regions": [{"x": 0, "y": 0, "w": 1}]}), "integer")


# --- Recording state machine -----------------------------------------------------------------

def test_recording_cannot_start_when_disabled() -> None:
    _must_raise(lambda: rec.RecordingSession(rec.load_config(None)), "disabled")


def test_recording_session_directory_is_private_and_removed_on_cancel() -> None:
    base = Path(tempfile.mkdtemp(prefix="bugtest-"))
    try:
        s = rec.RecordingSession(_cfg(), base_dir=base)
        s.start()
        d = s._dir
        assert d is not None and (os.stat(d).st_mode & 0o777) == 0o700
        s.cancel()
        assert not d.exists() and s.state == rec.CLOSED
        s.cancel()  # idempotent
        assert s.state == rec.CLOSED
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_repeated_sessions_leave_no_directories_behind() -> None:
    base = Path(tempfile.mkdtemp(prefix="bugtest-"))
    try:
        for _ in range(5):
            s = rec.RecordingSession(_cfg(), base_dir=base)
            s.start()
            s.add_screenshot(_png())
            s.stop()
            s.cancel()
        assert list(base.iterdir()) == [], list(base.iterdir())
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_screenshots_only_while_recording() -> None:
    s = rec.RecordingSession(_cfg())
    _must_raise(lambda: s.add_screenshot(_png()), "only captured while recording")
    s.start()
    s.stop()
    _must_raise(lambda: s.add_screenshot(_png()), "only captured while recording")
    s.cancel()


def test_stop_and_start_transitions_are_enforced() -> None:
    s = rec.RecordingSession(_cfg())
    _must_raise(lambda: s.stop(), "cannot stop")
    s.start()
    _must_raise(lambda: s.start(), "cannot start")
    s.cancel()


def test_indicator_shows_only_state_time_and_counts() -> None:
    tick, advance = _fake_clock()
    s = rec.RecordingSession(_cfg(), clock=tick)
    s.start()
    advance(12.34)
    s.event("lifecycle", "COMPLETED", "page ready")
    s.add_screenshot(_png())
    ind = s.indicator()
    assert set(ind) == {"state", "elapsed_s", "events", "screenshots", "dropped_events"}
    # events: the session's own start event, the page event, and the screenshot event
    assert ind["state"] == rec.RECORDING and ind["events"] == 3 and ind["screenshots"] == 1
    assert ind["elapsed_s"] == 12.3
    s.cancel()


def test_events_are_bounded_and_drops_are_counted() -> None:
    s = rec.RecordingSession(_cfg())
    s.start()
    for i in range(rec.MAX_EVENTS + 50):
        s.event("lifecycle", "COMPLETED", f"e{i}")
    assert len(s._events) == rec.MAX_EVENTS and s.dropped_events == 51  # 1 start event + 50 extra
    s.cancel()


def test_event_detail_is_bounded_and_control_characters_are_removed() -> None:
    s = rec.RecordingSession(_cfg())
    s.start()
    s.event("ipc", "FAILED", "bad\x00\x1b[31mtext" + "x" * 1000)
    last = s._events[-1]
    assert "\x00" not in last["detail"] and "\x1b" not in last["detail"]
    assert len(last["detail"]) <= rec.MAX_EVENT_DETAIL
    _must_raise(lambda: s.event("Bad Kind!", "COMPLETED", "x"), "invalid event kind")
    s.cancel()


# --- Screenshots -------------------------------------------------------------------------------

def test_screenshot_count_limit() -> None:
    s = rec.RecordingSession(_cfg())
    s.start()
    for _ in range(rec.MAX_SCREENSHOTS):
        s.add_screenshot(_png())
    _must_raise(lambda: s.add_screenshot(_png()), "count limit")
    assert s.refused_screenshots == 1
    s.cancel()


def test_screenshot_must_be_png_with_sane_dimensions() -> None:
    s = rec.RecordingSession(_cfg())
    s.start()
    _must_raise(lambda: s.add_screenshot(b"GIF89a" + b"\x00" * 40), "not a PNG")
    _must_raise(lambda: s.add_screenshot(_png(0, 10)), "outside the allowed range")
    _must_raise(lambda: s.add_screenshot(_png(rec.MAX_SCREENSHOT_DIMENSION + 1, 10)), "outside the allowed range")
    assert s.screenshot_paths() == []
    s.cancel()


def test_screenshot_byte_limits(monkeypatch=None) -> None:
    s = rec.RecordingSession(_cfg())
    s.start()
    big = _png() + b"\x00" * rec.MAX_SCREENSHOT_BYTES
    _must_raise(lambda: s.add_screenshot(big), "exceeds")
    s.cancel()
    old_total = rec.MAX_SCREENSHOT_TOTAL_BYTES
    rec.MAX_SCREENSHOT_TOTAL_BYTES = 200
    try:
        s = rec.RecordingSession(_cfg())
        s.start()
        s.add_screenshot(_png() + b"\x00" * 100)
        _must_raise(lambda: s.add_screenshot(_png() + b"\x00" * 150), "session storage limit")
        s.cancel()
    finally:
        rec.MAX_SCREENSHOT_TOTAL_BYTES = old_total


def test_screenshots_are_stored_private_and_can_be_previewed_and_deleted() -> None:
    s = rec.RecordingSession(_cfg())
    s.start()
    entry = s.add_screenshot(_png(), resources={"available": False})
    path = s.screenshot_paths()[0]
    assert (os.stat(path).st_mode & 0o777) == 0o600
    assert s.read_screenshot(entry["name"]) == _png()
    s.stop()
    assert len(s.snapshot()["screenshots"]) == 1
    s.delete_screenshot(entry["name"])
    assert not path.exists() and s.snapshot()["screenshots"] == []
    s.cancel()


def test_screenshot_names_cannot_escape_the_session_directory() -> None:
    s = rec.RecordingSession(_cfg())
    s.start()
    s.add_screenshot(_png())
    s.stop()
    for bad in ("../../etc/passwd", "screenshots/../shot-001.png", "shot-001.png"):
        _must_raise(lambda bad=bad: s.delete_screenshot(bad), "unknown screenshot")
        _must_raise(lambda bad=bad: s.read_screenshot(bad), "unknown screenshot")
    s.cancel()


def test_review_is_only_available_after_stopping() -> None:
    s = rec.RecordingSession(_cfg())
    s.start()
    _must_raise(lambda: s.snapshot(), "only after stopping")
    s.cancel()


def test_screenshot_disabled_by_configuration() -> None:
    s = rec.RecordingSession(_cfg(capture_screenshots=False))
    s.start()
    _must_raise(lambda: s.add_screenshot(_png()), "capture_screenshots = false")
    s.cancel()


# --- AURBUG1 container -----------------------------------------------------------------------------

def test_container_round_trip() -> None:
    shot = _png()
    data = br.encode(_entries(**{"screenshots/shot-001.png": shot}))
    got = br.decode(data)
    assert got["screenshots/shot-001.png"] == shot and got["report.json"] == b"{}\n"


def test_container_detects_any_single_bit_change() -> None:
    data = bytearray(br.encode(_entries()))
    # Position 0-7 is the magic, checked first (see test_container_rejects_wrong_magic).
    for pos in (9, 14, len(data) // 2, len(data) - 1):
        bad = bytearray(data)
        bad[pos] ^= 0x01
        _must_raise(lambda bad=bytes(bad): br.decode(bad), "checksum mismatch")


def test_container_rejects_truncation_and_trailing_bytes() -> None:
    data = br.encode(_entries())
    _must_raise(lambda: br.decode(data[:-5]), "checksum mismatch")
    _must_raise(lambda: br.decode(data[:20]), "size out of range")


def test_container_rejects_path_traversal_and_unknown_names() -> None:
    for name in ("../../evil", "/etc/passwd", "run.sh", "screenshots/../x.png", "report.exe"):
        blob = b"x"
        header = {"schema": 1, "entries": [{"name": name, "size": 1, "sha256": hashlib.sha256(blob).hexdigest()}]}
        _must_raise(lambda h=header, b=blob: br.decode(_craft(h, [b])), "not allowed")
        _must_raise(lambda n=name: br.encode({n: b"x"}), "not allowed")


def test_container_rejects_duplicate_names_and_keys() -> None:
    blob = b"x"
    sha = hashlib.sha256(blob).hexdigest()
    dup = {"schema": 1, "entries": [{"name": "report.json", "size": 1, "sha256": sha},
                                   {"name": "report.json", "size": 1, "sha256": sha}]}
    _must_raise(lambda: br.decode(_craft(dup, [blob, blob])), "duplicate entry")
    raw_dup_key = (b'{"schema":1,"schema":1,"entries":[{"name":"report.json","size":1,"sha256":"' +
                   sha.encode() + b'"}]}')
    body = br.MAGIC + len(raw_dup_key).to_bytes(4, "big") + raw_dup_key + blob
    _must_raise(lambda: br.decode(body + hashlib.sha256(body).digest()), "duplicate key")


def test_container_rejects_wrong_size_and_bad_checksum() -> None:
    blob = b"hello"
    header = {"schema": 1, "entries": [{"name": "report.json", "size": 5, "sha256": "0" * 64}]}
    _must_raise(lambda: br.decode(_craft(header, [blob])), "checksum mismatch for entry")
    header2 = {"schema": 1, "entries": [{"name": "report.json", "size": 99,
                                        "sha256": hashlib.sha256(blob).hexdigest()}]}
    _must_raise(lambda: br.decode(_craft(header2, [blob])), "truncated")


def test_container_rejects_unexpected_trailing_data() -> None:
    blob = b"ok"
    header = {"schema": 1, "entries": [{"name": "report.json", "size": 2, "sha256": hashlib.sha256(blob).hexdigest()}]}
    _must_raise(lambda: br.decode(_craft(header, [blob, b"extra"])), "trailing")


def test_container_rejects_non_finite_numbers_and_wrong_schema() -> None:
    raw = b'{"schema":1,"entries":[],"x":NaN}'
    body = br.MAGIC + len(raw).to_bytes(4, "big") + raw
    _must_raise(lambda: br.decode(body + hashlib.sha256(body).digest()), "not valid strict JSON")
    _must_raise(lambda: br.decode(_craft({"schema": 9, "entries": []}, [])), "unsupported header")


def test_container_rejects_oversized_entries_and_headers() -> None:
    _must_raise(lambda: br.encode(_entries(**{"screenshots/shot-001.png": b"x" * (br.MAX_ENTRY_BYTES + 1)})),
                "must be bytes")
    body = br.MAGIC + (1 << 20).to_bytes(4, "big") + b"x" * 64
    _must_raise(lambda: br.decode(body + hashlib.sha256(body).digest()), "header length out of range")


def test_container_rejects_wrong_magic() -> None:
    data = br.encode(_entries())
    _must_raise(lambda: br.decode(b"AURREPL1" + data[8:]), "not an AURBUG1")
    _must_raise(lambda: br.decode(b"NOTABUG!" + b"\x00" * 60), "not an AURBUG1")


# --- Description and report safety --------------------------------------------------------------

def test_description_is_optional_and_bounded() -> None:
    assert br.validate_description(None) == "" and br.validate_description("") == ""
    _must_raise(lambda: br.validate_description("x" * (br.MAX_DESCRIPTION_CHARS + 1)), "exceeds")
    _must_raise(lambda: br.validate_description("bad\x07bell"), "control characters")
    assert br.validate_description("line one\nline two\tok") == "line one\nline two\tok"


def test_report_escapes_malicious_description_and_names() -> None:
    evil = "<script>alert(1)</script><img src=x onerror=alert(2)>"
    data = br.build_export(
        session_snapshot={"events": [{"id": "ev-000001", "t_s": 0.0, "kind": "x", "status": "COMPLETED",
                                      "detail": "<b>bold</b>", "confirmed": True}]},
        description=evil, screenshot_bytes={"screenshots/shot-001.png": _png()},
        environment=None, redactions={"removed_headers": []})
    report = br.decode(data)["report.html"].decode("utf-8")
    assert "<script" not in report.lower() and "<img" not in report.lower() and "<b>" not in report
    assert "&lt;script&gt;" in report and "default-src &#x27;none&#x27;" in report
    assert "http://" not in report and "https://" not in report


def test_export_without_description_is_valid() -> None:
    data = br.build_export(session_snapshot={"events": []}, description="", screenshot_bytes={},
                           environment=None, redactions={})
    got = br.decode(data)
    assert got["description.txt"] == b"" and "No description was given" in got["report.html"].decode()


def test_export_refuses_unallowlisted_screenshot_names() -> None:
    _must_raise(lambda: br.build_export(session_snapshot={"events": []}, description="",
                                        screenshot_bytes={"../../x.png": _png()}, environment=None, redactions={}),
                "not allowed")


def test_export_contains_only_allowlisted_entries() -> None:
    data = br.build_export(session_snapshot={"events": []}, description="ok",
                           screenshot_bytes={"screenshots/shot-001.png": _png()},
                           environment={"application": {"name": "x"}}, redactions={})
    assert set(br.decode(data)) <= br.FIXED_ENTRIES | {"screenshots/shot-001.png"}


def test_write_private_sets_owner_only_permissions() -> None:
    base = Path(tempfile.mkdtemp(prefix="bugtest-"))
    try:
        p = base / "report.aurora"
        br.write_private(p, br.encode(_entries()))
        assert (os.stat(p).st_mode & 0o777) == 0o600
        assert not (base / "report.aurora.tmp").exists()
    finally:
        shutil.rmtree(base, ignore_errors=True)


# --- Compatibility ------------------------------------------------------------------------------------

def test_existing_replay_bundles_still_validate() -> None:
    """AURREPL1 (Phase 1 and 2) is unchanged by the Phase 3 container."""
    payload = rp.make_payload(name="x", fingerprint="f" * 64, aurora_version="0.2.0", ring=rp.Ring(10, 10**6),
                              policy=rp.Policy(sensitive_names=frozenset()), rep=rp.RedactionReport(),
                              profile="dev", records=[], record_origin="recorder_start")
    data = rp.encode_bundle(payload)
    assert data.startswith(b"AURREPL1")
    decoded = rp.decode_bundle(data)
    assert decoded["build"]["name"] == "x"
    _must_raise(lambda: br.decode(data), "not an AURBUG1")  # the two formats are distinct


def main() -> int:
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"[ok] bugreport: {name}")
        except Exception as exc:  # noqa: BLE001 - every failure is reported, then exit non-zero
            failed += 1
            print(f"[FAIL] bugreport: {name}: {exc}")
    if failed:
        print(f"{failed} bugreport test(s) FAILED")
        return 1
    print(f"ALL {len(tests)} BUG REPORT TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
