"""AURBUG1 bug-report container and export (ADR-020).

Layout (all integers big-endian):

    MAGIC        8 bytes  b"AURBUG1\\n"
    header_len   u32      length of header JSON, <= 64 KiB
    header       JSON     {"schema": 1, "entries": [{"name", "size", "sha256"}, ...]}
    entries      bytes    concatenated in header order, exact sizes
    trailer      32 bytes SHA-256 over every preceding byte

The header is the manifest. Entry names are allowlisted; there are no directories other
than screenshots/, no links, no executable content. SHA-256 detects corruption only; it
does not establish who produced the report. Nothing is uploaded.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import unicodedata
from pathlib import Path
from typing import Any

MAGIC = b"AURBUG1\n"
SCHEMA = 1
MAX_HEADER_BYTES = 64 * 1024
MAX_BUNDLE_BYTES = 48 * 1024 * 1024
MAX_ENTRIES = 32
MAX_ENTRY_BYTES = 4 * 1024 * 1024
MAX_DESCRIPTION_CHARS = 4000
FIXED_ENTRIES = frozenset({"report.html", "report.json", "description.txt", "environment.json",
                           "dependencies.lock", "events.json", "resources.json", "redactions.json"})
SCREENSHOT_RE = re.compile(r"screenshots/shot-\d{3}\.png")


class BugReportError(ValueError):
    pass


def validate_description(text: str | None) -> str:
    """Optional. Empty is valid. Control characters other than newline and tab are refused."""
    if text is None:
        return ""
    if not isinstance(text, str):
        raise BugReportError("description must be text")
    if len(text) > MAX_DESCRIPTION_CHARS:
        raise BugReportError(f"description exceeds {MAX_DESCRIPTION_CHARS} characters")
    for ch in text:
        if unicodedata.category(ch) == "Cc" and ch not in "\n\t":
            raise BugReportError("description contains control characters")
    return text


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def _strict_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise BugReportError(f"duplicate key '{k}'")
        out[k] = v
    return out


def _reject_constant(name: str) -> None:
    raise BugReportError(f"non-finite constant '{name}' is not allowed")


def encode(entries: dict[str, bytes]) -> bytes:
    """Builds a container. Names must be allowlisted; sizes are bounded before encoding."""
    if not entries or len(entries) > MAX_ENTRIES:
        raise BugReportError("entry count out of range")
    for name, data in entries.items():
        if not (name in FIXED_ENTRIES or SCREENSHOT_RE.fullmatch(name)):
            raise BugReportError(f"entry name not allowed: {name!r}")
        if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_ENTRY_BYTES:
            raise BugReportError(f"entry {name!r} must be bytes of at most {MAX_ENTRY_BYTES} bytes")
    order = sorted(entries)
    header = {"schema": SCHEMA, "entries": [
        {"name": n, "size": len(entries[n]), "sha256": hashlib.sha256(entries[n]).hexdigest()} for n in order]}
    head = _canonical(header)
    if len(head) > MAX_HEADER_BYTES:
        raise BugReportError("header too large")
    body = MAGIC + len(head).to_bytes(4, "big") + head + b"".join(entries[n] for n in order)
    if len(body) + 32 > MAX_BUNDLE_BYTES:
        raise BugReportError("bundle exceeds size limit")
    return body + hashlib.sha256(body).digest()


def decode(data: bytes) -> dict[str, bytes]:
    """Strict reader. Every failure is an explicit BugReportError; nothing is partially returned."""
    if len(data) > MAX_BUNDLE_BYTES or len(data) < len(MAGIC) + 4 + 32:
        raise BugReportError("bundle size out of range")
    if not data.startswith(MAGIC):
        raise BugReportError("not an AURBUG1 bundle")
    body, trailer = data[:-32], data[-32:]
    if hashlib.sha256(body).digest() != trailer:
        raise BugReportError("checksum mismatch: bundle is corrupted or was modified")
    hlen = int.from_bytes(body[8:12], "big")
    if hlen == 0 or hlen > MAX_HEADER_BYTES or 12 + hlen > len(body):
        raise BugReportError("header length out of range")
    try:
        header = json.loads(body[12:12 + hlen].decode("ascii"), object_pairs_hook=_strict_pairs,
                            parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise BugReportError(f"header is not valid strict JSON: {exc}") from exc
    if not isinstance(header, dict) or set(header) != {"schema", "entries"} or header["schema"] != SCHEMA:
        raise BugReportError("unsupported header")
    specs = header["entries"]
    if not isinstance(specs, list) or not (1 <= len(specs) <= MAX_ENTRIES):
        raise BugReportError("entry count out of range")
    names: set[str] = set()
    out: dict[str, bytes] = {}
    pos = 12 + hlen
    for spec in specs:
        if not isinstance(spec, dict) or set(spec) != {"name", "size", "sha256"}:
            raise BugReportError("malformed entry record")
        name, size, digest = spec["name"], spec["size"], spec["sha256"]
        if not isinstance(name, str) or name in names:
            raise BugReportError("duplicate entry name or non-text name")
        if not (name in FIXED_ENTRIES or SCREENSHOT_RE.fullmatch(name)):
            raise BugReportError(f"entry name not allowed: {name!r}")
        if type(size) is not int or size < 0 or size > MAX_ENTRY_BYTES:
            raise BugReportError(f"entry size out of range: {name!r}")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise BugReportError(f"malformed checksum for {name!r}")
        if pos + size > len(body):
            raise BugReportError(f"entry {name!r} is truncated")
        chunk = body[pos:pos + size]
        if hashlib.sha256(chunk).hexdigest() != digest:
            raise BugReportError(f"checksum mismatch for entry {name!r}")
        out[name] = chunk
        names.add(name)
        pos += size
    if pos != len(body):
        raise BugReportError("unexpected trailing bytes")
    return out


def _screenshot_gallery(shots: list[str]) -> str:
    if not shots:
        return "<p class='muted'>No screenshots.</p>"
    # Screenshots are referenced by name only; the report stays offline and does not embed images.
    return "<ul>" + "".join(f"<li>{html.escape(s)}</li>" for s in shots) + "</ul>"


def render_report_html(report: dict[str, Any], description: str, shots: list[str]) -> str:
    """Offline HTML. Every value is escaped; there are no scripts and no external resources."""
    def esc(v: Any) -> str:
        return html.escape(json.dumps(v, sort_keys=True, indent=2) if isinstance(v, (dict, list)) else str(v))

    events_rows = "".join(
        f"<tr><td>{esc(e.get('id'))}</td><td>{esc(e.get('t_s'))}</td><td>{esc(e.get('kind'))}</td>"
        f"<td>{esc(e.get('status'))}</td><td>{esc(e.get('detail'))}</td></tr>"
        for e in report.get("events", []))
    csp = "default-src 'none'; style-src 'unsafe-inline'"
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            f"<meta http-equiv='Content-Security-Policy' content=\"{html.escape(csp)}\">"
            "<title>Problem report</title><style>body{font-family:system-ui,sans-serif;margin:2rem;max-width:960px}"
            "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:.3rem;text-align:left;"
            "vertical-align:top}pre{white-space:pre-wrap}.muted{color:#666}</style></head><body>"
            "<h1>Problem report</h1><p class='muted'>Generated offline. Nothing was uploaded.</p>"
            "<h2>Description</h2>" + (f"<pre>{esc(description)}</pre>" if description else "<p class='muted'>No description was given.</p>") +
            "<h2>Events</h2><table><tr><th>id</th><th>t (s)</th><th>kind</th><th>status</th><th>detail</th></tr>"
            + events_rows + "</table><h2>Screenshots</h2>" + _screenshot_gallery(shots) +
            "<h2>Redactions and limits</h2><pre>" + esc(report.get("redactions", {})) + "</pre>"
            "</body></html>\n")


def build_export(*, session_snapshot: dict[str, Any], description: str, screenshot_bytes: dict[str, bytes],
                 environment: dict[str, Any] | None, redactions: dict[str, Any]) -> bytes:
    """Assembles a bug report from validated parts. Only allowlisted content is packaged."""
    desc = validate_description(description)
    shots = sorted(screenshot_bytes)
    for name in shots:
        if not SCREENSHOT_RE.fullmatch(name):
            raise BugReportError(f"screenshot name not allowed: {name!r}")
    events = session_snapshot.get("events", [])
    resources = {"samples": [], "note": "resource samples are collected by the Fusion host when available"}
    report = {"schema": SCHEMA, "events": events, "screenshots": [
        {"name": s, "bytes": len(screenshot_bytes[s])} for s in shots],
        "redactions": redactions, "dropped_events": session_snapshot.get("dropped_events", 0),
        "refused_screenshots": session_snapshot.get("refused_screenshots", 0)}
    entries: dict[str, bytes] = {
        "report.json": _canonical(report) + b"\n",
        "report.html": render_report_html(report, desc, shots).encode("utf-8"),
        "description.txt": desc.encode("utf-8"),
        "environment.json": _canonical(environment or {"available": False}) + b"\n",
        "dependencies.lock": _canonical({"schema": 1, "requirements": [], "note": "filled by the Fusion host"}) + b"\n",
        "events.json": _canonical(events) + b"\n",
        "resources.json": _canonical(resources) + b"\n",
        "redactions.json": _canonical(redactions) + b"\n",
    }
    for name in shots:
        entries[name] = screenshot_bytes[name]
    return encode(entries)


def write_private(path: Path, data: bytes) -> None:
    """Atomic write with owner-only permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
