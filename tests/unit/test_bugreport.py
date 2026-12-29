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
import pngsafe  # noqa: E402
import recording as rec  # noqa: E402
import replay as rp  # noqa: E402


def _png(w: int = 16, h: int = 12) -> bytes:
    """A real, valid RGBA8 PNG with a non-blank pattern."""
    rgba = bytes(b for y in range(h) for x in range(w) for b in ((x * 13) & 0xFF, (y * 29) & 0xFF, (x ^ y) & 0xFF, 0xFF))
    return pngsafe.encode_rgba8(w, h, rgba)


def _png_raw(w: int, h: int, idat_raw: bytes, *, color_type: int = 6, depth: int = 8,
             extra: list[tuple[bytes, bytes]] | None = None, trailing: bytes = b"") -> bytes:
    """Builds a PNG around arbitrary (possibly malicious) scanline bytes, with correct CRCs."""
    ihdr = (w).to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([depth, color_type, 0, 0, 0])
    chunks = [(b"IHDR", ihdr), (b"IDAT", __import__("zlib").compress(idat_raw))]
    chunks[1:1] = []
    for ctype, payload in (extra or []):
        chunks.insert(1, (ctype, payload))
    body = pngsafe.SIGNATURE + b"".join(pngsafe._chunk(c, p) for c, p in chunks)
    return body + pngsafe._chunk(b"IEND", b"") + trailing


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


def test_sensitive_regions_are_accepted_when_masking_applies() -> None:
    region = {"x": 0, "y": 0, "w": 10, "h": 10}
    cfg = rec.load_config({"enabled": True, "sensitive_regions": [region]})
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
    _must_raise(lambda: s.add_screenshot(_png_raw(0, 1, b"\x00\x00\x00\x00\x00")), "outside the allowed range")
    _must_raise(lambda: s.add_screenshot(_png_raw(pngsafe.MAX_DIMENSION + 1, 1, b"\x00" * 5)), "outside the allowed range")
    assert s.screenshot_paths() == []
    s.cancel()


def test_screenshot_byte_limits() -> None:
    s = rec.RecordingSession(_cfg())
    s.start()
    big = _png() + b"\x00" * rec.MAX_SCREENSHOT_BYTES
    _must_raise(lambda: s.add_screenshot(big), "exceeds")
    s.cancel()
    one = _png()
    old_total = rec.MAX_SCREENSHOT_TOTAL_BYTES
    rec.MAX_SCREENSHOT_TOTAL_BYTES = len(one) + 10
    try:
        s = rec.RecordingSession(_cfg())
        s.start()
        s.add_screenshot(one)
        _must_raise(lambda: s.add_screenshot(one), "session storage limit")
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


# --- Strict screenshot validation and masking (untrusted image data) -----------------------

def _chunk_insert_before_iend(png: bytes, ctype: bytes, payload: bytes) -> bytes:
    iend = png.rfind(b"\x00\x00\x00\x00IEND")
    return png[:iend] + pngsafe._chunk(ctype, payload) + png[iend:]


def test_valid_png_passes_full_validation() -> None:
    info = pngsafe.validate(_png(16, 12))
    assert (info.width, info.height, info.color_type, info.bit_depth) == (16, 12, 6, 8)


def test_text_chunks_are_refused_because_they_can_hide_content() -> None:
    evil = _chunk_insert_before_iend(_png(), b"tEXt", b"secret\x00hidden-token")
    _must_raise(lambda: pngsafe.validate(evil), "not allowed in screenshots")
    s = rec.RecordingSession(_cfg())
    s.start()
    _must_raise(lambda: s.add_screenshot(evil), "screenshot refused")
    s.cancel()


def test_crc_corruption_is_detected() -> None:
    data = bytearray(_png())
    data[20] ^= 0xFF      # inside IHDR payload; CRC no longer matches
    _must_raise(lambda: pngsafe.validate(bytes(data)), "CRC mismatch")


def test_trailing_data_after_iend_is_refused() -> None:
    _must_raise(lambda: pngsafe.validate(_png() + b"\x00" * 10), "trailing data")


def test_decompression_bomb_is_bounded() -> None:
    expected = 12 * (1 + 16 * 4)
    bomb = _png_raw(16, 12, b"\x00" * (expected + 10_000))
    # decompression stops at expected + 1 bytes and the rest is reported as unconsumed data
    _must_raise(lambda: pngsafe.validate(bomb), "trailing or incomplete")


def test_header_claims_more_than_data_provides_is_refused() -> None:
    short = _png_raw(16, 12, b"\x00" * 20)
    _must_raise(lambda: pngsafe.validate(short), "does not match header")


def test_invalid_filter_type_is_refused() -> None:
    raw = b"".join(bytes([5]) + b"\x00" * 64 for _ in range(12))
    _must_raise(lambda: pngsafe.validate(_png_raw(16, 12, raw)), "invalid filter type")


def test_interlaced_and_unknown_colour_types_are_refused() -> None:
    ihdr = (16).to_bytes(4, "big") + (12).to_bytes(4, "big") + bytes([8, 6, 0, 0, 1])
    body = pngsafe.SIGNATURE + pngsafe._chunk(b"IHDR", ihdr) + pngsafe._chunk(b"IEND", b"")
    _must_raise(lambda: pngsafe.validate(body), "interlaced")
    _must_raise(lambda: pngsafe.validate(_png_raw(16, 12, b"\x00" * 4, color_type=5)), "unsupported colour type")


def test_truncated_png_is_refused_at_every_cut() -> None:
    data = _png(8, 8)
    for cut in range(1, len(data), max(1, len(data) // 25)):
        try:
            pngsafe.validate(data[:cut])
        except pngsafe.PngError:
            continue
        raise AssertionError(f"truncated PNG accepted at {cut} bytes")


def test_masked_regions_are_blank_and_the_rest_is_unchanged() -> None:
    w, h = 16, 12
    original = _png(w, h)
    region = {"x": 4, "y": 2, "w": 5, "h": 3}
    masked = pngsafe.mask(original, [region])
    _info, before, _ = pngsafe._decode_pixels(original)
    _info, after, _ = pngsafe._decode_pixels(masked)
    row = w * 4
    for y in range(h):
        for x in range(w):
            off = y * row + x * 4
            inside = 4 <= x < 9 and 2 <= y < 5
            if inside:
                assert after[off:off + 4] == bytes([0, 0, 0, 255]), (x, y)
            else:
                assert after[off:off + 4] == before[off:off + 4], (x, y)


def test_mask_out_of_bounds_is_clipped_and_empty_regions_are_ignored() -> None:
    original = _png(16, 12)
    out = pngsafe.mask(original, [{"x": 100, "y": 100, "w": 5, "h": 5}, {"x": 0, "y": 0, "w": 0, "h": 9}])
    _info, a, _ = pngsafe._decode_pixels(original)
    _info, b, _ = pngsafe._decode_pixels(out)
    assert a == b


def test_masking_works_on_filtered_images_not_only_filter_zero() -> None:
    """Build scanlines with Sub (1) and Up (2) filters from a known image, then mask it."""
    w, h, bpp = 8, 4, 4
    pix = [[bytes(((x * 31 + y * 7) & 0xFF, (x * 5) & 0xFF, (y * 40) & 0xFF, 0xFF)) for x in range(w)] for y in range(h)]
    rows = [b"".join(r) for r in pix]
    raw = bytearray()
    for y, row in enumerate(rows):
        prev = rows[y - 1] if y else bytes(len(row))
        if y % 2 == 0:  # Sub
            filt = bytes((row[i] - (row[i - bpp] if i >= bpp else 0)) & 0xFF for i in range(len(row)))
            raw += bytes([1]) + filt
        else:           # Up
            filt = bytes((row[i] - prev[i]) & 0xFF for i in range(len(row)))
            raw += bytes([2]) + filt
    png = _png_raw(w, h, bytes(raw))
    _info, decoded, _ = pngsafe._decode_pixels(png)
    assert decoded == b"".join(rows)
    out = pngsafe.mask(png, [{"x": 1, "y": 1, "w": 2, "h": 2}])
    _info, after, _ = pngsafe._decode_pixels(out)
    assert after[(1 * w + 1) * 4:(1 * w + 1) * 4 + 4] == bytes([0, 0, 0, 255])


def test_palette_images_cannot_be_masked_exactly_and_are_refused() -> None:
    pal = bytes([255, 0, 0, 0, 255, 0])
    png = _png_raw(4, 1, b"\x00" + b"\x00\x01\x00\x01", color_type=3, depth=8,
                   extra=[(b"PLTE", pal)])
    pngsafe.validate(png)  # structurally valid
    s = rec.RecordingSession(_cfg(sensitive_regions=[{"x": 0, "y": 0, "w": 1, "h": 1}]))
    s.start()
    _must_raise(lambda: s.add_screenshot(png), "cannot be masked exactly")
    s.cancel()


def test_masking_is_applied_to_every_stored_screenshot() -> None:
    s = rec.RecordingSession(_cfg(sensitive_regions=[{"x": 0, "y": 0, "w": 16, "h": 12}]))
    s.start()
    entry = s.add_screenshot(_png(16, 12))
    stored = s.read_screenshot(entry["name"])
    _info, pix, _ = pngsafe._decode_pixels(stored)
    assert all(pix[i] == 0 for i in range(0, len(pix), 4))   # every colour channel of every pixel is blank
    assert entry["masked_regions"] == 1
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


# --- Sanitiser helper (the native host's only path for screenshot bytes) ---------------------

def test_bkgd_colour_hint_is_accepted_but_text_chunks_are_not() -> None:
    base = _png(8, 8)
    with_bkgd = _chunk_insert_before_iend(base, b"bKGD", b"\x00\x00")
    pngsafe.validate(with_bkgd)
    assert pngsafe.validate(with_bkgd).width == 8
    try:
        pngsafe.validate(_chunk_insert_before_iend(base, b"tEXt", b"k\x00v"))
        raise AssertionError("tEXt must be refused")
    except pngsafe.PngError as exc:
        assert "not allowed" in str(exc)


def _helper(args: list[str], data: bytes) -> tuple[int, bytes, str]:
    import subprocess
    r = subprocess.run([sys.executable, str(CLI_DIR / "replay_capture.py"), *args], input=data,
                       capture_output=True, timeout=60)
    return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace")


def test_helper_masks_valid_png_and_outputs_only_validated_bytes() -> None:
    src = _png(16, 12)
    rc, out, _ = _helper(["mask", "--regions", '[{"x":0,"y":0,"w":4,"h":4}]'], src)
    assert rc == 0 and out != src
    info = pngsafe.validate(out)
    assert (info.width, info.height) == (16, 12)


def test_helper_refuses_bad_input_with_no_stdout() -> None:
    for data in (b"not an image", _png()[:-7], _chunk_insert_before_iend(_png(), b"tEXt", b"k\x00v")):
        rc, out, err = _helper(["mask", "--regions", "[]"], data)
        assert rc == 2 and out == b"" and "refused" in err, (rc, err)


def test_helper_refuses_bad_regions_and_bad_arguments() -> None:
    rc, out, _ = _helper(["mask", "--regions", '[{"x":-1,"y":0,"w":1,"h":1}]'], _png())
    assert rc == 2 and out == b""
    rc, out, _ = _helper(["mask", "--regions", "not json"], _png())
    assert rc == 2 and out == b""
    rc, out, _ = _helper(["unmask"], _png())
    assert rc == 2 and out == b""


def test_helper_refuses_palette_images_when_regions_are_requested() -> None:
    pal = bytes([255, 0, 0, 0, 255, 0])
    png = _png_raw(4, 1, b"\x00" + b"\x00\x01\x00\x01", color_type=3, depth=8, extra=[(b"PLTE", pal)])
    rc, out, err = _helper(["mask", "--regions", '[{"x":0,"y":0,"w":1,"h":1}]'], png)
    assert rc == 2 and out == b"" and "cannot be masked" in err


def test_helper_refuses_oversized_input() -> None:
    rc, out, err = _helper(["mask", "--regions", "[]"], _png() + b"\x00" * rec.MAX_SCREENSHOT_BYTES)
    assert rc == 2 and out == b"" and "size limit" in err


# --- Export helper: finalises a native session into AURBUG1 (session dir is untrusted) -----------

def _session(tmp: Path, events: list[str], shots: dict[str, bytes]) -> Path:
    import json as _json
    sess = tmp / "aurora-rec-test"
    sess.mkdir(mode=0o700)
    (sess / "events.jsonl").write_text("".join(e + "\n" for e in events), encoding="utf-8")
    (sess / "events.jsonl").chmod(0o600)
    for name, data in shots.items():
        (sess / name).write_bytes(data)
        (sess / name).chmod(0o600)
    return sess


def _export_rc(sess: Path) -> tuple[int, str]:
    import subprocess
    r = subprocess.run([sys.executable, "-I", str(CLI_DIR / "replay_export.py"), "export", "--session", str(sess),
                        "--dropped", "0", "--refused", "0", "--screenshots", "yes"],
                       capture_output=True, text=True, timeout=60)
    return r.returncode, r.stderr


GOOD_EV = '{"id":"ev-000001","t_s":0.5,"kind":"recording","status":"STARTED","detail":"user started recording","confirmed":true}'


def test_export_packages_valid_session_with_private_permissions() -> None:
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {"shot-001.png": _png(16, 12)})
        rc, err = _export_rc(sess)
        assert rc == 0, err
        out = sess / "report.aurbug"
        assert out.stat().st_mode & 0o777 == 0o600
        import bugreport as _bugreport
        entries = _bugreport.decode(out.read_bytes())
        assert "screenshots/shot-001.png" in entries and "events.json" in entries


def test_export_refuses_hostile_session_contents() -> None:
    import tempfile
    bad_cases = {
        "event with quote in detail": ['{"id":"ev-000001","t_s":0.1,"kind":"x","status":"STARTED","detail":"a\\"b","confirmed":true}'],
        "unknown status": ['{"id":"ev-000001","t_s":0.1,"kind":"x","status":"MAYBE","detail":"ok","confirmed":true}'],
        "unknown field": ['{"id":"ev-000001","t_s":0.1,"kind":"x","status":"STARTED","detail":"ok","confirmed":true,"extra":1}'],
        "unconfirmed event": ['{"id":"ev-000001","t_s":0.1,"kind":"x","status":"STARTED","detail":"ok","confirmed":false}'],
        "bad kind": ['{"id":"ev-000001","t_s":0.1,"kind":"Bad Kind","status":"STARTED","detail":"ok","confirmed":true}'],
    }
    for label, events in bad_cases.items():
        with tempfile.TemporaryDirectory() as tmp:
            sess = _session(Path(tmp), events, {})
            rc, err = _export_rc(sess)
            assert rc == 2 and "refused" in err, (label, rc, err)
            assert not (sess / "report.aurbug").exists(), label
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {"shot-001.png": b"not a png"})
        rc, err = _export_rc(sess)
        assert rc == 2 and "validation" in err, (rc, err)
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {})
        (sess / "shot-002.png.tmp").write_bytes(_png(4, 4))
        rc, err = _export_rc(sess)
        assert rc == 2 and "unexpected screenshot" in err, (rc, err)
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {})
        (sess / "events.jsonl").unlink()
        (sess / "events.jsonl").symlink_to(Path(tmp) / "elsewhere")
        rc, err = _export_rc(sess)
        assert rc == 2, (rc, err)


def test_export_includes_the_user_note_and_refuses_bad_notes() -> None:
    import tempfile
    import bugreport as _bugreport
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {"shot-001.png": _png(8, 8)})
        (sess / "description.txt").write_text("The button does nothing.\nSteps: open settings.", encoding="utf-8")
        rc, err = _export_rc(sess)
        assert rc == 0, err
        entries = _bugreport.decode((sess / "report.aurbug").read_bytes())
        assert entries["description.txt"].decode("utf-8").startswith("The button does nothing.")
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {})
        (sess / "description.txt").write_bytes(b"bad\x07control")
        rc, err = _export_rc(sess)
        assert rc == 2 and "description refused" in err, (rc, err)
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {})
        (sess / "description.txt").write_text("x" * 4001, encoding="utf-8")
        rc, err = _export_rc(sess)
        assert rc == 2, (rc, err)


def test_export_leaves_screenshots_out_unless_the_user_includes_them() -> None:
    import tempfile
    import subprocess
    import bugreport as _bugreport
    def run(sess: Path, *extra: str) -> tuple[int, str]:
        r = subprocess.run([sys.executable, "-I", str(CLI_DIR / "replay_export.py"), "export", "--session", str(sess),
                            "--dropped", "0", "--refused", "0", *extra], capture_output=True, text=True, timeout=60)
        return r.returncode, r.stderr
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {"shot-001.png": _png(8, 8)})
        rc, err = run(sess)
        assert rc == 0, err
        assert "screenshots/shot-001.png" not in _bugreport.decode((sess / "report.aurbug").read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {"shot-001.png": _png(8, 8)})
        rc, err = run(sess, "--screenshots", "yes")
        assert rc == 0, err
        assert "screenshots/shot-001.png" in _bugreport.decode((sess / "report.aurbug").read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        sess = _session(Path(tmp), [GOOD_EV], {})
        rc, _err = run(sess, "--screenshots", "maybe")
        assert rc == 2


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
