#!/usr/bin/env python3
"""End-to-end TCP/HTTP integration, security, reliability, and graceful-shutdown tests.

Exercises real compiled Aurora binaries over loopback sockets using raw TCP so
malformed, fragmented, smuggled, and slowloris requests are verified directly.
"""

from __future__ import annotations

import argparse
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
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
    raise RuntimeError(f"server failed to bind port {port} within {timeout}s")


def raw_exchange(port: int, payload: bytes, timeout: float = 3.0) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        chunks: list[bytes] = []
        while True:
            try:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\r\n\r\n" in b"".join(chunks):
                    buf = b"".join(chunks)
                    hdr, body = buf.split(b"\r\n\r\n", 1)
                    cl = None
                    for line in hdr.split(b"\r\n"):
                        if line.lower().startswith(b"content-length:"):
                            cl = int(line.split(b":", 1)[1].strip())
                    if cl is not None and len(body) >= cl:
                        break
            except socket.timeout:
                break
        return b"".join(chunks)


def split_response(raw: bytes) -> tuple[int, dict[str, str], bytes]:
    assert b"\r\n\r\n" in raw, f"incomplete HTTP response: {raw!r}"
    hdr_bytes, body = raw.split(b"\r\n\r\n", 1)
    lines = hdr_bytes.decode("latin1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status, headers, body


def start_server(bin_path: Path, port: int, cwd: Path, extra_env: dict[str, str] | None = None) -> subprocess.Popen[bytes]:
    env = os.environ.copy()
    env["AURORA_HOST"] = "127.0.0.1"
    env["AURORA_PORT"] = str(port)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen([str(bin_path)], cwd=str(cwd), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    wait_for_port(port)
    return proc


def stop_server(proc: subprocess.Popen[bytes], expect_zero: bool = True) -> None:
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try:
            rc = proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise AssertionError("server did not shut down cleanly on SIGTERM")
        if expect_zero and rc != 0:
            stderr = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
            raise AssertionError(f"server exited with {rc}, stderr={stderr}")


def test_static_site(build_dir: Path) -> None:
    bin_path = build_dir / "static-site"
    app_dir = REPO_ROOT / "examples" / "static-site"
    with tempfile.TemporaryDirectory(prefix="aurora_static_") as tmp:
        pub = Path(tmp) / "public"
        outside = Path(tmp) / "outside"
        shutil.copytree(app_dir / "public", pub)
        outside.mkdir()
        (outside / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")
        (pub / ".env").write_text("DB_PASS=secret", encoding="utf-8")
        (pub / "escape.txt").symlink_to(outside / "secret.txt")
        (pub / "escape_dir").symlink_to(outside)
        big = bytes((i % 251) for i in range(256 * 1024))
        (pub / "big.bin").write_bytes(big)

        port = find_free_port()
        proc = start_server(bin_path, port, app_dir, {"AURORA_PUBLIC_DIR": str(pub)})
        try:
            # 1. index.html + security headers
            st, hdr, body = split_response(raw_exchange(port, b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
            assert st == 200 and b"Served natively by Aurora" in body
            assert hdr["content-type"].startswith("text/html")
            assert hdr["x-content-type-options"] == "nosniff"
            assert hdr["x-frame-options"] == "DENY"
            assert "content-security-policy" in hdr
            etag = hdr["etag"]

            # 2. Conditional 304
            st, _, body = split_response(raw_exchange(
                port, f"GET / HTTP/1.1\r\nHost: localhost\r\nIf-None-Match: {etag}\r\nConnection: close\r\n\r\n".encode()
            ))
            assert st == 304 and body == b""

            # 3. HEAD suppresses body
            st, hdr, body = split_response(raw_exchange(port, b"HEAD /styles.css HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
            assert st == 200 and hdr["content-type"].startswith("text/css") and int(hdr["content-length"]) > 0 and body == b""

            # 4. Large file via sendfile matches exact bytes
            st, hdr, body = split_response(raw_exchange(port, b"GET /big.bin HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
            assert st == 200 and body == big

            # 5. Path traversal & confinement suite (MUST NOT crash server!)
            for attack in (
                "/../outside/secret.txt",
                "/%2e%2e/outside/secret.txt",
                "/%252e%252e/outside/secret.txt",
                "/a%2fb",
                "/.env",
                "/escape.txt",
                "/escape_dir/secret.txt",
                "/a%00b",
            ):
                st, _, body = split_response(raw_exchange(port, f"GET {attack} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode()))
                assert st in (400, 403, 404), f"attack {attack} returned {st}"
                assert b"TOP_SECRET" not in body and b"DB_PASS" not in body

            # 6. Server PID still alive & serving healthy requests
            assert proc.poll() is None
            st, _, _ = split_response(raw_exchange(port, b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
            assert st == 200
        finally:
            stop_server(proc)
    print("[ok] integration: static-site (HTML/CSS/ETag/304/HEAD/sendfile/traversal/symlinks/dotfiles)")


def test_fullstack_app(build_dir: Path) -> None:
    bin_path = build_dir / "fullstack-app"
    app_dir = REPO_ROOT / "examples" / "fullstack-app"
    port = find_free_port()
    proc = start_server(bin_path, port, app_dir, {
        "AURORA_HEADER_TIMEOUT_MS": "400",
        "AURORA_MAX_CONNS": "16",
    })
    try:
        # 1. Template SSR + context-aware escaping of <Admin>
        st, hdr, body = split_response(raw_exchange(port, b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
        assert st == 200 and hdr["content-type"].startswith("text/html")
        assert b"Developer &lt;Admin&gt;" in body and b"<Admin>" not in body

        # 2. JSON health + param + query + POST echo
        st, hdr, body = split_response(raw_exchange(port, b"GET /api/health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
        assert st == 200 and body == b'{"status":"ok","framework":"aurora"}'

        st, _, body = split_response(raw_exchange(port, b"GET /api/users/42?role=principal HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
        assert st == 200 and body == b'{"id":"42","role":"principal"}'

        st, _, body = split_response(raw_exchange(port, b"POST /api/echo HTTP/1.1\r\nHost: localhost\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello"))
        assert st == 200 and body == b'{"bytes":5,"echo":"hello"}'

        # 3. 405 Method Not Allowed + Allow header, 404 Not Found
        st, hdr, _ = split_response(raw_exchange(port, b"DELETE /api/health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
        assert st == 405 and "GET" in hdr.get("allow", "")
        st, _, _ = split_response(raw_exchange(port, b"GET /missing HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
        assert st == 404

        # 4. Keep-alive multiple sequential requests on a single socket + pipelining
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
            sock.settimeout(3.0)
            for _ in range(5):
                sock.sendall(b"GET /api/health HTTP/1.1\r\nHost: localhost\r\n\r\n")
                data = sock.recv(4096)
                st, _, body = split_response(data)
                assert st == 200 and body == b'{"status":"ok","framework":"aurora"}'

        # 5. Fragmented request (byte-by-byte)
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
            sock.settimeout(3.0)
            req = b"GET /api/health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"
            for i in range(len(req)):
                sock.sendall(req[i:i + 1])
            resp = b""
            while True:
                c = sock.recv(4096)
                if not c:
                    break
                resp += c
            st, _, body = split_response(resp)
            assert st == 200 and body == b'{"status":"ok","framework":"aurora"}'

        # 6. Chunked POST body
        chunked = (
            b"POST /api/echo HTTP/1.1\r\nHost: localhost\r\n"
            b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
            b"5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n"
        )
        st, _, body = split_response(raw_exchange(port, chunked))
        assert st == 200 and body == b'{"bytes":11,"echo":"hello world"}'

        # 7. Smuggling & protocol limit defenses (PID must stay alive!)
        smuggling_cases = [
            (b"GET / HTTP/1.1\r\nHost: a\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n", 400),
            (b"GET / HTTP/1.1\r\nHost: a\r\nHost: b\r\n\r\n", 400),
            (b"GET / HTTP/1.1\r\nUser-Agent: x\r\n\r\n", 400),
            (b"GET /" + b"a" * 5000 + b" HTTP/1.1\r\nHost: a\r\n\r\n", 414),
            (b"POST /api/echo HTTP/1.1\r\nHost: a\r\nContent-Length: 2000000\r\n\r\n", 413),
            (b"GET / HTTP/1.1\r\nHost: a\r\n" + b"X-Big: " + b"b" * 20000 + b"\r\n\r\n", 431),
            (b"POST /api/echo HTTP/1.1\r\nHost: a\r\nContent-Length: 1\r\nConnection: close\r\n\r\n\xff", 400),
        ]
        for payload, expected in smuggling_cases:
            st, _, _ = split_response(raw_exchange(port, payload))
            assert st == expected, f"expected {expected}, got {st}"

        # 8. Slowloris header timeout (408)
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
            sock.settimeout(3.0)
            sock.sendall(b"GET /api/health HTTP/1.1\r\nHost: local")
            time.sleep(0.65)
            data = sock.recv(4096)
            st, _, _ = split_response(data)
            assert st == 408

        # 9. Connection churn (100 short-lived connections)
        for _ in range(100):
            st, _, _ = split_response(raw_exchange(port, b"GET /api/health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
            assert st == 200

        # 10. Overload shedding (503 when max_connections=16 saturated)
        held: list[socket.socket] = []
        try:
            for _ in range(16):
                s = socket.create_connection(("127.0.0.1", port), timeout=2.0)
                held.append(s)
            time.sleep(0.05)
            st, _, _ = split_response(raw_exchange(port, b"GET /api/health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
            assert st == 503, f"expected 503 overload shedding, got {st}"
        finally:
            for s in held:
                s.close()
        time.sleep(0.05)
        st, _, _ = split_response(raw_exchange(port, b"GET /api/health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
        assert st == 200, "server did not recover after overload"

        # 11. Graceful SIGTERM shutdown with open idle keep-alive socket
        idle = socket.create_connection(("127.0.0.1", port), timeout=2.0)
        idle.sendall(b"GET /api/health HTTP/1.1\r\nHost: localhost\r\n\r\n")
        assert split_response(idle.recv(4096))[0] == 200
        stop_server(proc)
        idle.close()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    print("[ok] integration: fullstack-app (SSR escaping, JSON, params, query, chunked, smuggling, limits, 408, 503, churn, SIGTERM)")


def test_artha_ui_app(build_dir: Path) -> None:
    bin_path = build_dir / "artha-ui-app"
    app_dir = REPO_ROOT / "examples" / "artha-ui-app"
    port = find_free_port()
    proc = start_server(bin_path, port, app_dir)
    try:
        st, hdr, body = split_response(raw_exchange(port, b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
        assert st == 200 and hdr["content-type"].startswith("text/html")
        assert b"<main" in body and b"<nav" in body and b"<form" in body and b"<table" in body
        assert b"<script" not in body  # Zero mandatory JS!
        st, _, body = split_response(raw_exchange(port, b"POST /submit HTTP/1.1\r\nHost: localhost\r\nContent-Length: 10\r\nConnection: close\r\n\r\nname=Ada+L"))
        assert st == 200 and b"Form Received" in body
        st, hdr, _ = split_response(raw_exchange(port, b"GET /styles.css HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
        assert st == 200 and hdr["content-type"].startswith("text/css")
    finally:
        stop_server(proc)
    print("[ok] integration: artha-ui-app (Pure Artha UI, zero JS, form POST, CSS)")


def test_repeated_start_stop(build_dir: Path) -> None:
    bin_path = build_dir / "static-site"
    app_dir = REPO_ROOT / "examples" / "static-site"
    for _ in range(5):
        port = find_free_port()
        proc = start_server(bin_path, port, app_dir)
        st, _, _ = split_response(raw_exchange(port, b"GET / HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"))
        assert st == 200
        stop_server(proc)
    print("[ok] integration: repeated start/stop (5 clean cycles)")


def test_template_compiler_rejections() -> None:
    sys_path_added = str(REPO_ROOT / "src" / "cli")
    import sys
    if sys_path_added not in sys.path:
        sys.path.insert(0, sys_path_added)
    import aurora as aurora_cli

    with tempfile.TemporaryDirectory(prefix="aurora_tpl_") as tmp:
        td = Path(tmp)
        for name, content in (
            ("bad_script.aurora.html", "@param(str x)\n<script>var a = \"{{ x }}\";</script>\n"),
            ("bad_style.aurora.html", "@param(str x)\n<style>body { color: {{ x }}; }</style>\n"),
            ("bad_unquoted.aurora.html", "@param(str x)\n<div class={{ x }}></div>\n"),
            ("bad_on.aurora.html", "@param(str x)\n<button onclick=\"{{ x }}\">Hi</button>\n"),
            ("bad_unclosed.aurora.html", "@param(bool ok)\n@if(ok):\n<p>hi</p>\n"),
        ):
            (td / name).write_text(content, encoding="utf-8")
            try:
                aurora_cli.compile_templates_dir(td, td / "out.artha")
                raise AssertionError(f"template {name} should have been rejected")
            except aurora_cli.TemplateError:
                pass
            native = subprocess.run([REPO_ROOT / "build/aurora", "compile-templates", td, td / "out.artha"],
                                    capture_output=True, timeout=5)
            assert native.returncode == 1, (name, native)
            (td / name).unlink()
    print("[ok] integration: template compiler rejects unsafe contexts (<script>, <style>, unquoted attr, onclick, unclosed block)")


def test_sustained_load(build_dir: Path) -> None:
    bin_path = build_dir / "bench_app"
    app_dir = REPO_ROOT / "benchmarks" / "bench_app"
    port = find_free_port()
    proc = start_server(bin_path, port, app_dir)
    errors: list[Exception] = []

    def worker() -> None:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=5.0) as sock:
                sock.settimeout(5.0)
                for _ in range(250):
                    sock.sendall(b"GET /json HTTP/1.1\r\nHost: localhost\r\n\r\n")
                    data = sock.recv(4096)
                    if not data.startswith(b"HTTP/1.1 200 OK"):
                        raise AssertionError(f"bad response: {data[:60]!r}")
        except Exception as e:
            errors.append(e)

    try:
        threads = [threading.Thread(target=worker) for _ in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, f"sustained load errors: {errors}"
        assert proc.poll() is None
    finally:
        stop_server(proc)
    print("[ok] integration: sustained concurrent load (16 clients x 250 keep-alive = 4,000 reqs, 0 errors)")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["dev", "release"], default="dev")
    args = parser.parse_args()
    build_dir = REPO_ROOT / "build" / args.profile
    test_template_compiler_rejections()
    test_static_site(build_dir)
    test_fullstack_app(build_dir)
    test_artha_ui_app(build_dir)
    test_repeated_start_stop(build_dir)
    test_sustained_load(build_dir)
    print(f"\nALL INTEGRATION TESTS PASSED ({args.profile})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
