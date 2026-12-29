"""User-initiated diagnostic recording for Aurora Fusion (ADR-020).

Pure logic, no GUI and no native code. The Fusion host (native, Linux first) calls this
module for shortcut validation, the recording state machine, bounded events and the
bounded screenshot store. Nothing here runs unless recording is explicitly started.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import time

import pngsafe
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_EVENTS = 1000
MAX_EVENT_DETAIL = 256
MAX_SCREENSHOTS = 10
MAX_SCREENSHOT_BYTES = 4 * 1024 * 1024        # per image
MAX_SCREENSHOT_TOTAL_BYTES = 32 * 1024 * 1024  # per session
MAX_SCREENSHOT_DIMENSION = 4096
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

MODIFIERS = ("Ctrl", "Alt", "Shift", "Super")
_KEY_RE = re.compile(r"^(F([1-9]|1[0-2])|[A-Z0-9])$")

# Partial list of shortcuts that must not be used. Platform and desktop-environment
# conflicts beyond this list are not checked and are reported as UNVERIFIED.
RESERVED_SHORTCUTS = frozenset({
    "Ctrl+C", "Ctrl+V", "Ctrl+X", "Ctrl+Z", "Ctrl+A", "Alt+F4", "Ctrl+Alt+Delete",
})

IDLE, RECORDING, REVIEW, CLOSED = "IDLE", "RECORDING", "REVIEW", "CLOSED"


class RecordingError(ValueError):
    pass


@dataclass(frozen=True)
class Shortcut:
    modifiers: frozenset[str]
    key: str

    def canonical(self) -> str:
        return "+".join([m for m in MODIFIERS if m in self.modifiers] + [self.key])


def parse_shortcut(text: str, *, allow_bare_function_key: bool = False) -> Shortcut:
    """'Super+Shift+F6' -> Shortcut. Rejects unknown modifiers, multiple keys and empty parts.
    Debug shortcuts need a modifier so they cannot interfere with typing. The screenshot key may be a
    bare function key (F1-F12), as in the specification's default F10."""
    if not isinstance(text, str) or not text or len(text) > 64:
        raise RecordingError("shortcut must be a non-empty string of at most 64 characters")
    parts = [p.strip() for p in text.split("+")]
    if any(not p for p in parts):
        raise RecordingError(f"invalid shortcut '{text}'")
    *mods, key = parts
    normalized_mods = {}
    for m in mods:
        match = next((x for x in MODIFIERS if x.lower() == m.lower()), None)
        if match is None:
            raise RecordingError(f"unknown modifier '{m}' in shortcut '{text}'")
        if match in normalized_mods:
            raise RecordingError(f"repeated modifier '{m}' in shortcut '{text}'")
        normalized_mods[match] = True
    key_u = key.upper()
    if not _KEY_RE.match(key_u):
        raise RecordingError(f"unsupported key '{key}' in shortcut '{text}'")
    if not mods and not (allow_bare_function_key and re.fullmatch(r"F([1-9]|1[0-2])", key_u)):
        raise RecordingError(f"shortcut '{text}' needs a modifier; bare keys would interfere with the application")
    return Shortcut(frozenset(normalized_mods), key_u)


DEFAULT_DEBUG_SHORTCUT = "Super+Shift+F6"
DEFAULT_SCREENSHOT_SHORTCUT = "F10"


@dataclass
class ReplayUiConfig:
    enabled: bool = False
    debug_shortcut: Shortcut = field(default_factory=lambda: parse_shortcut(DEFAULT_DEBUG_SHORTCUT))
    screenshot_shortcut: Shortcut = field(
        default_factory=lambda: parse_shortcut(DEFAULT_SCREENSHOT_SHORTCUT, allow_bare_function_key=True))
    allow_user_remapping: bool = True
    capture_screenshots: bool = True
    allow_bug_description: bool = True
    auto_upload: bool = False
    auto_send: bool = False
    report_url: str = ""
    sensitive_regions: list[dict[str, int]] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)


def validate_regions(regions: Any) -> list[dict[str, int]]:
    """Sensitive rectangles: at most 32, each with integer x, y, w, h in 0..16384."""
    if not isinstance(regions, list) or len(regions) > 32:
        raise RecordingError("sensitive_regions must be a list of at most 32 entries")
    for r in regions:
        if not isinstance(r, dict) or set(r) != {"x", "y", "w", "h"} or any(
                type(v) is not int or v < 0 or v > 1 << 14 for v in r.values()):
            raise RecordingError("each sensitive region needs integer x, y, w, h within 0..16384")
    return regions


MAX_REPORT_URL = 512


def validate_report_url(url: Any) -> str:
    """The developer's report endpoint. HTTPS only, with a host, no credentials, no whitespace or control
    characters, and no quotes or backslashes (it is embedded in generated C)."""
    if type(url) is not str or not url or len(url) > MAX_REPORT_URL:
        raise RecordingError(f"[replay] report_url must be a non-empty string of at most {MAX_REPORT_URL} characters")
    if any(ord(c) <= 0x20 or ord(c) == 0x7f or c in '"\\' for c in url):
        raise RecordingError("[replay] report_url contains characters that are not allowed")
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise RecordingError("[replay] report_url must be an https:// URL with a host")
    if parts.username is not None or parts.password is not None:
        raise RecordingError("[replay] report_url must not contain credentials")
    return url


def load_config(raw: dict[str, Any] | None) -> ReplayUiConfig:
    """Validates the [replay] table. Absent table means disabled. Errors are explicit."""
    if raw is None:
        return ReplayUiConfig()
    allowed = {"enabled", "debug_shortcut", "screenshot_shortcut", "allow_user_remapping",
               "capture_screenshots", "allow_bug_description", "auto_upload", "auto_send", "report_url",
               "sensitive_regions"}
    unknown = set(raw) - allowed
    if unknown:
        raise RecordingError(f"unknown [replay] key(s): {', '.join(sorted(unknown))}")
    for key in ("enabled", "allow_user_remapping", "capture_screenshots", "allow_bug_description", "auto_upload",
                "auto_send"):
        if key in raw and type(raw[key]) is not bool:
            raise RecordingError(f"[replay] {key} must be true or false")
    if raw.get("auto_upload") is True:
        raise RecordingError("[replay] auto_upload = true is refused: Aurora Replay never uploads automatically")

    cfg = ReplayUiConfig(
        enabled=raw.get("enabled", False),
        debug_shortcut=parse_shortcut(raw.get("debug_shortcut", DEFAULT_DEBUG_SHORTCUT)),
        screenshot_shortcut=parse_shortcut(raw.get("screenshot_shortcut", DEFAULT_SCREENSHOT_SHORTCUT),
                                           allow_bare_function_key=True),
        allow_user_remapping=raw.get("allow_user_remapping", True),
        capture_screenshots=raw.get("capture_screenshots", True),
        allow_bug_description=raw.get("allow_bug_description", True),
        auto_upload=False,
        auto_send=raw.get("auto_send", False),
        report_url="",
    )
    if cfg.auto_send:
        if "report_url" not in raw:
            raise RecordingError("[replay] auto_send = true needs report_url (an https:// endpoint)")
        cfg.report_url = validate_report_url(raw["report_url"])
    elif "report_url" in raw:
        cfg.report_url = validate_report_url(raw["report_url"])
    if cfg.debug_shortcut == cfg.screenshot_shortcut:
        raise RecordingError("debug_shortcut and screenshot_shortcut must differ")
    for sc in (cfg.debug_shortcut, cfg.screenshot_shortcut):
        if sc.canonical() in RESERVED_SHORTCUTS:
            raise RecordingError(f"shortcut {sc.canonical()} is reserved by the platform")
    regions = validate_regions(raw.get("sensitive_regions", []))
    cfg.sensitive_regions = regions
    cfg.unverified.append("desktop and window-manager shortcut conflicts are not checked")
    return cfg


class RecordingSession:
    """One user-initiated recording. Only this object owns buffers and the private directory."""

    def __init__(self, cfg: ReplayUiConfig, *, base_dir: Path | None = None, clock=time.monotonic) -> None:
        if not cfg.enabled:
            raise RecordingError("replay recording is disabled in aurora.toml ([replay] enabled = false)")
        self.cfg = cfg
        self.state = IDLE
        self._clock = clock
        self._base_dir = base_dir
        self._dir: Path | None = None
        self._events: list[dict[str, Any]] = []
        self.dropped_events = 0
        self._shots: list[dict[str, Any]] = []
        self._shot_bytes = 0
        self.refused_screenshots = 0
        self._started: float | None = None
        self._stopped: float | None = None

    # --- lifecycle -----------------------------------------------------------------

    def start(self) -> None:
        if self.state != IDLE:
            raise RecordingError(f"cannot start from state {self.state}")
        self._dir = Path(tempfile.mkdtemp(prefix="aurora-replay-ui-", dir=self._base_dir))
        os.chmod(self._dir, 0o700)
        self._started = self._clock()
        self.state = RECORDING
        self.event("recording", "STARTED", "user started recording")

    def stop(self) -> None:
        if self.state != RECORDING:
            raise RecordingError(f"cannot stop from state {self.state}")
        self._stopped = self._clock()
        self.event("recording", "COMPLETED", "user stopped recording")
        self.state = REVIEW

    def cancel(self) -> None:
        """Cancel or delete: removes every screenshot and buffered event. Idempotent."""
        self._wipe()
        self.state = CLOSED

    def _wipe(self) -> None:
        self._events.clear()
        self._shots.clear()
        self._shot_bytes = 0
        if self._dir is not None and self._dir.exists():
            shutil.rmtree(self._dir, ignore_errors=True)
        self._dir = None

    # --- events --------------------------------------------------------------------

    def event(self, kind: str, status: str, detail: str, confirmed: bool = True) -> None:
        if self.state not in (RECORDING, IDLE):
            raise RecordingError(f"events cannot be added in state {self.state}")
        if not re.fullmatch(r"[a-z_]{1,32}", kind) or status not in (
                "STARTED", "COMPLETED", "FAILED", "TIMED_OUT", "INTERRUPTED", "UNKNOWN"):
            raise RecordingError("invalid event kind or status")
        detail = "".join(c for c in str(detail)[:MAX_EVENT_DETAIL] if c.isprintable() or c == " ")
        if len(self._events) >= MAX_EVENTS:
            self.dropped_events += 1
            return
        t = 0.0 if self._started is None else round(self._clock() - self._started, 3)
        self._events.append({"id": f"ev-{len(self._events) + 1:06d}", "t_s": t, "kind": kind,
                             "status": status, "detail": detail, "confirmed": bool(confirmed)})

    # --- screenshots -----------------------------------------------------------------

    def add_screenshot(self, png: bytes, *, resources: dict[str, Any] | None = None) -> dict[str, Any]:
        """Stores one screenshot of the application's own window. Refuses anything out of bounds."""
        if self.state != RECORDING:
            raise RecordingError("screenshots are only captured while recording")
        if not self.cfg.capture_screenshots:
            raise RecordingError("screenshots are disabled by [replay] capture_screenshots = false")
        reason = self._refuse_reason(png)
        if reason:
            self.refused_screenshots += 1
            raise RecordingError(f"screenshot refused: {reason}")
        try:
            info = pngsafe.validate(png)
            if self.cfg.sensitive_regions:
                # Masking fails closed: an image that cannot be masked exactly is never stored.
                png = pngsafe.mask(png, self.cfg.sensitive_regions)
        except pngsafe.PngError as exc:
            self.refused_screenshots += 1
            raise RecordingError(f"screenshot refused: {exc}") from exc
        if len(png) > MAX_SCREENSHOT_BYTES or self._shot_bytes + len(png) > MAX_SCREENSHOT_TOTAL_BYTES:
            self.refused_screenshots += 1
            raise RecordingError("screenshot refused: storage limit reached after masking")
        if self._dir is None:
            raise RecordingError("recording directory is missing")
        index = len(self._shots) + 1
        name = f"shot-{index:03d}.png"
        path = self._dir / name
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(png)
            fh.flush()
            os.fsync(fh.fileno())
        entry = {"name": f"screenshots/{name}", "bytes": len(png), "width": info.width, "height": info.height,
                 "masked_regions": len(self.cfg.sensitive_regions),
                 "t_s": round(self._clock() - (self._started or self._clock()), 3),
                 "resources": resources or {"available": False}}
        self._shots.append(entry)
        self._shot_bytes += len(png)
        self.event("screenshot", "COMPLETED", f"screenshot {index} stored", confirmed=True)
        return entry

    def _refuse_reason(self, png: bytes) -> str | None:
        if len(self._shots) >= MAX_SCREENSHOTS:
            return f"count limit of {MAX_SCREENSHOTS} reached"
        if not isinstance(png, (bytes, bytearray)) or not png.startswith(PNG_SIGNATURE):
            return "not a PNG image"
        if len(png) > MAX_SCREENSHOT_BYTES:
            return f"image exceeds {MAX_SCREENSHOT_BYTES} bytes"
        if self._shot_bytes + len(png) > MAX_SCREENSHOT_TOTAL_BYTES:
            return "session storage limit reached"
        return None

    def screenshot_paths(self) -> list[Path]:
        return [] if self._dir is None else sorted(self._dir.glob("shot-*.png"))

    def read_screenshot(self, name: str) -> bytes:
        if self._dir is None or not re.fullmatch(r"screenshots/shot-\d{3}\.png", name):
            raise RecordingError("unknown screenshot")
        return (self._dir / name.split("/", 1)[1]).read_bytes()

    def delete_screenshot(self, name: str) -> None:
        """Lets the user remove one screenshot before export."""
        if self.state != REVIEW:
            raise RecordingError("screenshots can be removed only during review")
        if not re.fullmatch(r"screenshots/shot-\d{3}\.png", name):
            raise RecordingError("unknown screenshot")
        match = next((s for s in self._shots if s["name"] == name), None)
        if match is None:
            raise RecordingError("unknown screenshot")
        (self._dir / name.split("/", 1)[1]).unlink(missing_ok=True)
        self._shots.remove(match)
        self._shot_bytes -= match["bytes"]

    # --- indicator and review -----------------------------------------------------------

    def indicator(self) -> dict[str, Any]:
        """What the non-intrusive recording indicator shows. Nothing else is exposed."""
        elapsed = 0.0
        if self._started is not None:
            end = self._stopped if self._stopped is not None else self._clock()
            elapsed = round(end - self._started, 1)
        return {"state": self.state, "elapsed_s": elapsed, "events": len(self._events),
                "screenshots": len(self._shots), "dropped_events": self.dropped_events}

    def snapshot(self) -> dict[str, Any]:
        """Data for the review step. Copies, so callers cannot mutate the session."""
        if self.state != REVIEW:
            raise RecordingError("review is available only after stopping")
        return {"events": [dict(e) for e in self._events], "screenshots": [dict(s) for s in self._shots],
                "dropped_events": self.dropped_events, "refused_screenshots": self.refused_screenshots}


