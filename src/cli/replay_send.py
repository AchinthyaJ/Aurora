"""Sends one exported Aurora Replay report to the developer's endpoint (ADR-020, owner decision 2026-12-29).

Only used when the developer turns on [replay] auto_send. The user is told when a report is sent. The bundle is
checked (AURBUG1 magic and checksum) before it leaves the machine, then wrapped in a .zip holding report.aurbug.
Redirects are refused, TLS is verified with the system trust store, there are no credentials, and the request
has a timeout and a size cap. The request carries only a fixed User-Agent and the report."""
from __future__ import annotations

import io
import os
import stat
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bugreport  # noqa: E402
import recording  # noqa: E402

MAX_BUNDLE_BYTES = 8 * 1024 * 1024
TIMEOUT_SECONDS = 20
USER_AGENT = "Aurora-Replay/1"
BUNDLE_NAME = "report.aurbug"
OK, REFUSED, FAILED = 0, 2, 3


class SendRefused(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise SendRefused(f"redirect refused (HTTP {code})")


def read_bundle(path: Path) -> bytes:
    if path.name != BUNDLE_NAME:
        raise SendRefused("only a report.aurbug export can be sent")
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise SendRefused("bundle is not a regular, unshared file")
    if st.st_size > MAX_BUNDLE_BYTES:
        raise SendRefused("bundle exceeds the size limit")
    data = path.read_bytes()
    try:
        bugreport.decode(data)   # magic, header and checksum; corruption is detected, authenticity is not claimed
    except bugreport.BugReportError as exc:
        raise SendRefused(f"bundle failed its integrity check: {exc}") from exc
    return data


def package(bundle: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(BUNDLE_NAME, bundle)
    return buf.getvalue()


def send(path: Path, url: str) -> int:
    """Returns the HTTP status (2xx on success). Raises SendRefused for refusals and OSError/URLError for failures."""
    url = recording.validate_report_url(url)
    body = package(read_bundle(path))
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/zip",
        "Content-Length": str(len(body)),
        "User-Agent": USER_AGENT,
    })
    import ssl
    opener = urllib.request.build_opener(
        _NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(req, timeout=TIMEOUT_SECONDS) as resp:
            resp.read(1024)
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def main(argv: list[str]) -> int:
    if len(argv) != 5 or argv[0] != "send" or argv[1] != "--bundle" or argv[3] != "--url":
        print("usage: replay_send.py send --bundle <report.aurbug> --url <https://...>", file=sys.stderr)
        return REFUSED
    try:
        status = send(Path(argv[2]), argv[4])
    except SendRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return REFUSED
    except recording.RecordingError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return REFUSED
    except (OSError, ValueError) as exc:
        print(f"failed: {exc.__class__.__name__}", file=sys.stderr)
        return FAILED
    print(status)
    return OK if 200 <= status < 300 else FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
