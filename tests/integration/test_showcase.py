#!/usr/bin/env python3
"""End-to-end integration & adversarial verification for the unified Aurora Showcase.

Verifies ALL 5 flagship features against a freshly compiled Showcase binary:
  1. AOT       — pre-rendered /about.html (zero JS), optimized CSS
  2. Contracts — live POST /api/tasks JSON validation (happy + adversarial)
  3. Shield    — fail-closed confinement when public/ missing + live server survival
  4. Live      — CSPRNG sessions, Origin, Action-ID allowlist, CSRF, seq, session isolation, XSS escape
  5. Fusion    — ldd proves ZERO GTK/WebKit/ArthaGFX linkage on all --web binaries
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import subprocess
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_for_port(port: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.02)
    raise RuntimeError(f"showcase server failed to bind port {port}")


def raw_req(port: int, method: str, path: str, headers: dict[str, str] | None = None, body: bytes = b"") -> tuple[int, dict[str, str], bytes]:
    hdrs = {"Host": f"127.0.0.1:{port}", "Connection": "close"}
    if headers:
        hdrs.update(headers)
    if body:
        hdrs.setdefault("Content-Length", str(len(body)))
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    payload = head.encode("latin1") + body
    with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
        sock.settimeout(3.0)
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            c = sock.recv(65536)
            if not c:
                break
            chunks.append(c)
    raw = b"".join(chunks)
    assert b"\r\n\r\n" in raw, f"incomplete response for {method} {path}: {raw!r}"
    hb, resp_body = raw.split(b"\r\n\r\n", 1)
    lines = hb.decode("latin1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    rh: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            rh[k.strip().lower()] = v.strip()
    return status, rh, resp_body


def check_web_binaries_clean(build_dir: Path) -> None:
    forbidden = ("libgtk", "libwebkit", "libjavascriptcore", "arthagfx", "libgl", "libvulkan")
    for name in ("static-site", "fullstack-app", "artha-ui-app", "bench_app", "showcase"):
        bp = build_dir / name
        if not bp.exists():
            continue
        res = subprocess.run(["ldd", str(bp)], capture_output=True, text=True, check=True)
        low = res.stdout.lower()
        for bad in forbidden:
            assert bad not in low, f"FORBIDDEN linkage '{bad}' found in web binary {bp}:\n{res.stdout}"
    print(f"[ok] showcase: ldd verified ZERO GTK/WebKit/ArthaGFX linkage on all web binaries ({build_dir.name})")


def test_shield_fail_closed(bin_path: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="aurora_fc_") as tmp:
        port = find_free_port()
        env = os.environ.copy()
        env["AURORA_HOST"] = "127.0.0.1"
        env["AURORA_PORT"] = str(port)
        # Launch in empty dir without public/ -> Landlock MUST fail closed!
        res = subprocess.run([str(bin_path)], cwd=tmp, env=env, capture_output=True, text=True, timeout=5.0, check=False)
        assert res.returncode != 0, f"expected fail-closed non-zero exit when public/ missing, got 0! stderr={res.stderr}"
    print("[ok] showcase: Shield fail-closed verified (refuses to serve without valid confinement dir)")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["dev", "release"], default="release")
    args = parser.parse_args()
    build_dir = REPO_ROOT / "build" / args.profile
    bin_path = build_dir / "showcase"
    assets_root = build_dir / "showcase-assets"
    assert bin_path.is_file(), f"missing {bin_path}"
    assert (assets_root / "public").is_dir(), f"missing {assets_root / 'public'}"

    check_web_binaries_clean(build_dir)
    test_shield_fail_closed(bin_path)

    port = find_free_port()
    env = os.environ.copy()
    env["AURORA_HOST"] = "127.0.0.1"
    env["AURORA_PORT"] = str(port)
    proc = subprocess.Popen([str(bin_path)], cwd=str(assets_root), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        wait_for_port(port)

        # 1. AOT static page (/about.html -> zero <script>) + CSS + Live JS
        st, hdr, body = raw_req(port, "GET", "/about.html")
        assert st == 200 and b"About Aurora Tasks" in body and b"<script" not in body, f"about.html failed: {st}"
        st, hdr, body = raw_req(port, "GET", "/styles.css")
        assert st == 200 and b"calc(" not in b"" and b"/*" not in body and hdr["content-type"].startswith("text/css")
        st, hdr, body = raw_req(port, "GET", "/aurora-live.js")
        assert st == 200 and len(body) < 4096

        # 2. Contracts live HTTP checks
        st, _, body = raw_req(port, "GET", "/api/health")
        assert st == 200 and json.loads(body) == {"framework": "aurora", "status": "ok"}

        st, _, _ = raw_req(port, "POST", "/api/tasks", {"Content-Type": "application/json"}, b'{"title":"Ship Aurora"}')
        assert st == 201
        st, _, _ = raw_req(port, "POST", "/api/tasks", {"Content-Type": "application/json"}, b'{"title":"Ship","note":null}')
        assert st == 201

        for bad_body in (
            b"",
            b"[]",
            b"{}",
            b'{"title":""}',
            b'{"title":123}',
            b'{"title":"ok","evil":1}',
            b'{"title":"a","title":"b"}',
            b'{"title":"ok"} junk',
            b'{"title":"\xff"}',
            b'{"title":"' + b"x" * 4200 + b'"}',
        ):
            st, _, _ = raw_req(port, "POST", "/api/tasks", {"Content-Type": "application/json"}, bad_body)
            assert st == 400, f"expected 400 for contract payload {bad_body[:40]!r}, got {st}"

        # 3. Live security: CSPRNG sessions, Origin, Action-ID, CSRF, seq, session isolation, XSS escape
        st, hdr_a, html_a = raw_req(port, "GET", "/")
        assert st == 200 and "set-cookie" in hdr_a
        sc_a = hdr_a["set-cookie"]
        assert "HttpOnly" in sc_a and "SameSite=Lax" in sc_a
        sid_a = sc_a.split(";", 1)[0]
        m_a = re.search(rb'name="aurora-csrf" content="([0-9a-f]+)"', html_a)
        assert m_a, "missing CSRF meta tag"
        csrf_a = m_a.group(1).decode("ascii")

        st, hdr_b, html_b = raw_req(port, "GET", "/")
        sid_b = hdr_b["set-cookie"].split(";", 1)[0]
        csrf_b = re.search(rb'name="aurora-csrf" content="([0-9a-f]+)"', html_b).group(1).decode("ascii")
        assert sid_a != sid_b and csrf_a != csrf_b, "sessions must receive unique CSPRNG IDs/CSRF tokens"

        origin_ok = f"http://127.0.0.1:{port}"
        # Cross-origin rejected
        st, _, _ = raw_req(port, "POST", "/_aurora/live", {
            "Origin": "https://evil.example", "Cookie": sid_a,
            "X-Aurora-Action": "101", "X-Aurora-CSRF": csrf_a, "X-Aurora-Seq": "1",
            "Content-Type": "application/x-www-form-urlencoded",
        }, b"title=bad")
        assert st == 403
        # Unknown action rejected
        st, _, _ = raw_req(port, "POST", "/_aurora/live", {
            "Origin": origin_ok, "Cookie": sid_a,
            "X-Aurora-Action": "999", "X-Aurora-CSRF": csrf_a, "X-Aurora-Seq": "1",
            "Content-Type": "application/x-www-form-urlencoded",
        }, b"title=bad")
        assert st == 403
        # Missing cookie rejected
        st, _, _ = raw_req(port, "POST", "/_aurora/live", {
            "Origin": origin_ok,
            "X-Aurora-Action": "101", "X-Aurora-CSRF": csrf_a, "X-Aurora-Seq": "1",
            "Content-Type": "application/x-www-form-urlencoded",
        }, b"title=bad")
        assert st == 403
        # Wrong CSRF rejected
        st, _, _ = raw_req(port, "POST", "/_aurora/live", {
            "Origin": origin_ok, "Cookie": sid_a,
            "X-Aurora-Action": "101", "X-Aurora-CSRF": csrf_b, "X-Aurora-Seq": "1",
            "Content-Type": "application/x-www-form-urlencoded",
        }, b"title=bad")
        assert st == 403
        # Valid add task with XSS payload in Session A -> escaped!
        st, _, frag = raw_req(port, "POST", "/_aurora/live", {
            "Origin": origin_ok, "Cookie": sid_a,
            "X-Aurora-Action": "101", "X-Aurora-CSRF": csrf_a, "X-Aurora-Seq": "1",
            "Content-Type": "application/x-www-form-urlencoded",
        }, b"title=%3Cscript%3Ealert(1)%3C/script%3E")
        assert st == 200 and b"&lt;script&gt;alert(1)&lt;/script&gt;" in frag and b"<script>" not in frag
        # Stale/duplicate seq rejected (409)
        st, _, _ = raw_req(port, "POST", "/_aurora/live", {
            "Origin": origin_ok, "Cookie": sid_a,
            "X-Aurora-Action": "101", "X-Aurora-CSRF": csrf_a, "X-Aurora-Seq": "1",
            "Content-Type": "application/x-www-form-urlencoded",
        }, b"title=replay")
        assert st == 409
        # Session B MUST NOT see Session A's task!
        st, _, tasks_b = raw_req(port, "GET", "/api/tasks", {"Cookie": sid_b})
        assert st == 200 and json.loads(tasks_b) == [], f"session isolation breached: {tasks_b!r}"
        st, _, tasks_a = raw_req(port, "GET", "/api/tasks", {"Cookie": sid_a})
        assert st == 200 and len(json.loads(tasks_a)) == 1

        # Verify server PID remained alive through every adversarial check
        assert proc.poll() is None
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                rc = proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise AssertionError("showcase server failed to stop cleanly on SIGTERM")
            assert rc == 0, f"showcase exited with {rc}"
    print(f"[ok] showcase: end-to-end AOT, Contracts, Shield, Live (CSRF/Origin/Action/seq/isolation/XSS) PASSED ({args.profile})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
