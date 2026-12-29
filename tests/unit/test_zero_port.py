#!/usr/bin/env python3
"""Zero-port regression tests (ADR-017, owner decision 2026-12-29: loopback amendment rejected).

Aurora Fusion desktop apps must not open a TCP listener. Assets are served only via the confined aurora://
scheme. Web-only binaries (--web) must contain no GTK or WebKit linkage. Checks are static (source and
build-time config) plus, when a desktop binary exists, its dynamic imports.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src" / "cli"))

FUSION_SOURCES = ["aurora_fusion_desktop.c", "aurora_fusion.c", "aurora_sys.c", "aurora_replay_ui.c"]
SOCKET_CALLS = re.compile(r"\b(socket|bind|listen|accept4?|connect|getaddrinfo|inet_pton)\s*\(")
SOCKET_SYMBOLS = {"bind", "listen", "accept", "accept4", "getaddrinfo"}
failures = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global failures
    print(f"[{'ok' if ok else 'FAIL'}] {name}{(': ' + detail) if detail else ''}")
    if not ok:
        failures += 1


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def main() -> int:
    # 1. Source: the desktop host and its native dependencies never call socket APIs.
    for name in FUSION_SOURCES:
        src = strip_comments((REPO / "native" / name).read_text(encoding="utf-8"))
        hits = sorted(set(SOCKET_CALLS.findall(src)))
        check(f"no socket calls in native/{name}", not hits, f"found {hits}" if hits else "")

    # 2. Source: the desktop host does not spawn or contact a web backend.
    host = strip_comments((REPO / "native" / "aurora_fusion_desktop.c").read_text(encoding="utf-8"))
    spawn = re.findall(r"\b(fork|posix_spawn|execv[pe]?|system|popen)\s*\(", host)
    check("desktop host spawns no process", not spawn, f"found {spawn}" if spawn else "")

    # 3. Build config: the only origin accepted for desktop is aurora://app; any TCP origin is refused.
    import aurora
    import tomllib
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        proj = Path(tmp)
        for origins, expect_ok in ((["aurora://app"], True), (["http://127.0.0.1"], False), (["https://example.com"], False)):
            raw = {"name": "t", "fusion": {"allowed_origins": origins}}
            try:
                aurora.fusion_settings(raw, proj)
                ok = True
            except SystemExit:
                ok = False
            check(f"origin {origins[0]} accepted={expect_ok}", ok == expect_ok)

    # 4. Build config: capability and window validation still fail closed.
    for raw, label in (
        ({"fusion": {"capabilities": ["shell.exec"]}}, "unknown capability refused"),
        ({"fusion": {"borderless": "yes"}}, "non-boolean borderless refused"),
        ({"fusion": {"min_width": 99999}}, "out-of-range min_width refused"),
        ({"fusion": {"desktop_id": "../x"}}, "unsafe desktop_id refused"),
        ({"fusion": {"icon": "../secret.svg"}}, "icon outside public/ refused"),
    ):
        try:
            aurora.fusion_settings(raw, Path("/tmp/x"))
            ok = False
        except SystemExit:
            ok = True
        check(label, ok)

    # 5. Built binaries, when present. A desktop binary is one that links GTK; every other binary is web-only.
    build = REPO / "build" / "dev"
    nm = shutil.which("nm")
    ldd = shutil.which("ldd")
    desktops, webs = [], []
    if build.is_dir() and ldd:
        for binary in sorted(p for p in build.iterdir() if p.is_file() and os.access(p, os.X_OK)):
            if binary.suffix or "-assets" in binary.name:
                continue
            out = subprocess.run([ldd, str(binary)], capture_output=True, text=True).stdout.lower()
            (desktops if ("gtk" in out or "webkit" in out) else webs).append(binary)
    for binary in desktops:
        if nm:
            out = subprocess.run([nm, "-D", "--undefined-only", str(binary)], capture_output=True, text=True).stdout
            imported = {line.split()[-1].split("@")[0] for line in out.splitlines() if line.strip()}
            bad = sorted(imported & SOCKET_SYMBOLS)
            check(f"{binary.name} imports no listener APIs", not bad, f"imports {bad}" if bad else "")
    fugo_web = build / "fugo-desktop"
    if fugo_web.is_file():
        check("fugo web binary is web-only (no GTK/WebKit)", fugo_web in webs)
    if not desktops:
        print("[skip] no desktop binary under build/dev; run aurora build --desktop to include build checks")

    print(f"\n{'ALL ZERO-PORT CHECKS PASSED' if not failures else f'{failures} ZERO-PORT CHECK(S) FAILED'}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
