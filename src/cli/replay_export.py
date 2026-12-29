#!/usr/bin/env python3
"""Finalises a native Replay recording session into an AURBUG1 export (ADR-020).

The native host calls this after recording stops:
    replay_export.py export --session <dir> --dropped <n> --refused <n>

The session directory is untrusted input. Every event line and every screenshot is re-validated here, even
though the host already sanitised them. The export is written as <session>/report.aurbug with owner-only
permissions. Nothing is uploaded, and no network is used. Exit status 2 means the export was refused.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bugreport  # noqa: E402
import pngsafe  # noqa: E402

REFUSED = 2
EVENTS_FILE = "events.jsonl"
DESCRIPTION_FILE = "description.txt"
EXPORT_FILE = "report.aurbug"
MAX_EVENTS_BYTES = 1024 * 1024
MAX_EVENT_LINE = 512
MAX_SCREENSHOTS = 10
SHOT_RE = re.compile(r"shot-(\d{3})\.png")
KIND_RE = re.compile(r"[a-z_]{1,32}")
STATUSES = frozenset({"STARTED", "COMPLETED", "FAILED", "TIMED_OUT", "INTERRUPTED", "UNKNOWN"})
ID_RE = re.compile(r"ev-\d{6}")


class ExportRefused(Exception):
    pass


def read_events(session: Path) -> list[dict]:
    path = session / EVENTS_FILE
    if not path.is_file() or path.is_symlink():
        raise ExportRefused("events log missing or not a regular file")
    data = path.read_bytes()
    if len(data) > MAX_EVENTS_BYTES:
        raise ExportRefused("events log exceeds the size limit")
    events: list[dict] = []
    for raw in data.splitlines():
        if not raw or len(raw) > MAX_EVENT_LINE:
            raise ExportRefused("event line is empty or too long")
        try:
            ev = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ExportRefused(f"event line is not valid JSON: {exc}") from exc
        if not isinstance(ev, dict) or set(ev) != {"id", "t_s", "kind", "status", "detail", "confirmed"}:
            raise ExportRefused("event has unexpected fields")
        if not (isinstance(ev["id"], str) and ID_RE.fullmatch(ev["id"])):
            raise ExportRefused("event id is malformed")
        if type(ev["t_s"]) not in (int, float) or not (0 <= ev["t_s"] <= 86400):
            raise ExportRefused("event time is out of range")
        if not (isinstance(ev["kind"], str) and KIND_RE.fullmatch(ev["kind"])):
            raise ExportRefused("event kind is not in the allowed vocabulary")
        if ev["status"] not in STATUSES:
            raise ExportRefused("event status is not in the allowed vocabulary")
        if not (isinstance(ev["detail"], str) and len(ev["detail"]) <= 200
                and all(0x20 <= ord(c) < 0x7F and c not in '"\\' for c in ev["detail"])):
            raise ExportRefused("event detail is not plain printable text")
        if ev["confirmed"] is not True:
            raise ExportRefused("event is not marked as confirmed")
        events.append(ev)
    if len(events) > 1000:
        raise ExportRefused("too many events")
    return events


def read_screenshots(session: Path) -> dict[str, bytes]:
    shots: dict[str, bytes] = {}
    for path in sorted(session.iterdir()):
        if not path.name.startswith("shot-"):
            continue
        m = SHOT_RE.fullmatch(path.name)
        if not m or path.is_symlink() or not path.is_file():
            raise ExportRefused(f"unexpected screenshot entry: {path.name}")
        if len(shots) >= MAX_SCREENSHOTS:
            raise ExportRefused("too many screenshots")
        data = path.read_bytes()
        try:
            pngsafe.validate(data)
        except pngsafe.PngError as exc:
            raise ExportRefused(f"screenshot {path.name} failed validation: {exc}") from exc
        shots[f"screenshots/{path.name}"] = data
    return shots


def read_description(session: Path) -> str:
    """The user's note from the stop dialog. Optional; the same rules as bugreport.validate_description apply."""
    path = session / DESCRIPTION_FILE
    if not path.exists():
        return ""
    if not path.is_file() or path.is_symlink():
        raise ExportRefused("description is not a regular file")
    data = path.read_bytes()
    if len(data) > 4 * bugreport.MAX_DESCRIPTION_CHARS * 4:
        raise ExportRefused("description exceeds the size limit")
    try:
        return bugreport.validate_description(data.decode("utf-8"))
    except (UnicodeDecodeError, bugreport.BugReportError) as exc:
        raise ExportRefused(f"description refused: {exc}") from exc


def export(session: Path, dropped: int, refused: int, include_screenshots: bool = False) -> Path:
    """Packages the session. Screenshots are left out unless the user ticked "Include screenshots" (ADR-020)."""
    if not session.is_dir() or session.is_symlink():
        raise ExportRefused("session is not a directory")
    events = read_events(session)
    shots = read_screenshots(session) if include_screenshots else {}
    description = read_description(session)
    try:
        blob = bugreport.build_export(
            session_snapshot={"events": events, "dropped_events": dropped, "refused_screenshots": refused},
            description=description,
            screenshot_bytes=shots,
            environment=None,
            redactions={"policy": "screenshots are the application window only; sensitive regions were masked at capture"},
        )
    except bugreport.BugReportError as exc:
        raise ExportRefused(str(exc)) from exc
    out = session / EXPORT_FILE
    bugreport.write_private(out, blob)
    return out


def main(argv: list[str]) -> int:
    usage = ("usage: replay_export.py export --session <dir> --dropped <n> --refused <n> "
             "[--screenshots yes|no]")
    include = False
    if len(argv) == 9 and argv[7] == "--screenshots" and argv[8] in ("yes", "no"):
        include = argv[8] == "yes"
        argv = argv[:7]
    if len(argv) != 7 or argv[0] != "export" or argv[1] != "--session" or argv[3] != "--dropped" or argv[5] != "--refused":
        print(usage, file=sys.stderr)
        return REFUSED
    try:
        dropped, refused = int(argv[4]), int(argv[6])
        if not (0 <= dropped <= 10**6 and 0 <= refused <= 10**6):
            raise ValueError
    except ValueError:
        print("refused: counts must be non-negative integers", file=sys.stderr)
        return REFUSED
    try:
        out = export(Path(argv[2]).resolve(), dropped, refused, include)
    except ExportRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return REFUSED
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
