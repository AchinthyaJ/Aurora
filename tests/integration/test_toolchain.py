"""Exercise the installed native path, with the Python code only as a reference."""
from pathlib import Path
import copy
import contextlib
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src/cli"))
import bugreport
import pngsafe
import replay

CLI = ROOT / "build/aurora"
REF = [sys.executable, ROOT / "src/cli/aurora.py"]


def run(*args, code=0, **kw):
    r = subprocess.run(args, cwd=ROOT, capture_output=True, timeout=90, **kw)
    assert r.returncode == code, (args, r.returncode, r.stdout[-1500:], r.stderr[-1500:])
    return r.stdout


def native(*args, **kw):
    return run(CLI, *args, **kw)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def request(port):
    for _ in range(200):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/", headers={"Connection": "close"})
            resp = conn.getresponse()
            return resp.status, resp.read()
        except ConnectionRefusedError:
            time.sleep(.025)
        finally:
            conn.close()
    raise AssertionError("listener did not start")


def capture_privacy(tmp):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    class Echo(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    project = tmp / "privacy"
    (project / "contracts").mkdir(parents=True)
    (project / "contracts/data.contracts.toml").write_text(
        'schema=1\n[types.User]\nfields.pin={type="str", private=true}\n')
    (project / "aurora.toml").write_text('[shield]\nsensitive_fields=["hint"]\n')
    with HTTPServer(("127.0.0.1", 0), Echo) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for opt_in in (False, True):
                dest = tmp / f"privacy-{opt_in}.aurora"
                port = free_port()
                flags = ["--record-bodies", "--query-allow", "page,pin"] if opt_in else []
                proxy = subprocess.Popen([CLI, "replay", "record", "--project", project, "--out", dest,
                                          "--listen", f"127.0.0.1:{port}", "--upstream",
                                          f"127.0.0.1:{server.server_port}", *flags])
                try:
                    body = b'{"list":[{"p\\u0069n":"private01","hint":"private02","password":"private03","visible":42}]}'
                    for _ in range(200):
                        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=4)) as conn:
                            try:
                                conn.request("POST", "/echo?page=2&pin=private04&other=private05", body,
                                             {"Content-Type":"application/json","Cookie":"id=private06"})
                                assert conn.getresponse().read() == body
                                break
                            except ConnectionRefusedError:
                                time.sleep(.025)
                    else:
                        raise AssertionError("recorder did not start")
                finally:
                    proxy.terminate()
                    assert proxy.wait(timeout=15) == 0
                raw = dest.read_bytes()
                assert all(f"private0{i}".encode() not in raw for i in range(1,7))
                data = replay.decode_bundle(raw)
                row = data["records"][0]
                assert not row["complete"]
                assert dict(row["query"])["page"] == ("2" if opt_in else "[REDACTED]")
                for content in [row["request_body"], row["response"]["body"]]:
                    if opt_in:
                        assert json.loads(content["data"])["list"][0]["visible"] == 42
                    else:
                        assert content["state"] == "excluded"
        finally:
            server.shutdown()
            thread.join()
    print("[ok] default exclusion and opt-in nested JSON, Shield, Contracts and query redaction")


def embedded(tmp):
    project = tmp / "embedded-site"
    native("new", project, "--template=static")
    native("build", project, "--embed-assets")
    isolated = tmp / "standalone"
    isolated.mkdir()
    exe = isolated / "app"
    shutil.copy2(ROOT / "build/dev" / project.name, exe)
    port = free_port()
    server = subprocess.Popen([exe], cwd=isolated, env={"AURORA_PORT": str(port)})
    try:
        status, body = request(port)
        assert status == 200 and b"Hello from Aurora" in body, (status, body)
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
            conn.request("HEAD", "/")
            res = conn.getresponse()
            assert res.status == 200 and not res.read()
            conn.request("GET", "/", headers={"If-None-Match": res.getheader("ETag")})
            res = conn.getresponse()
            assert res.status == 304 and not res.read()
            conn.request("GET", "/%2e%2e/aurora.toml")
            assert conn.getresponse().status in (400, 403)
    finally:
        server.terminate()
        server.wait(timeout=5)
    print("[ok] embedded assets in a standalone web executable, HEAD, ETag and traversal")


def replay_e2e(tmp):
    project = tmp / "recorded-failure"
    native("new", project, "--template=fullstack")
    source = project / "src/main.artha"
    source.write_text(source.read_text().replace("resp_html(res, hdrs, 200)", "resp_html(res, hdrs, 500)"))
    native("build", project)
    server_port, proxy_port = free_port(), free_port()
    app = ROOT / "build/dev" / project.name
    server = subprocess.Popen([app], cwd=project, env={"AURORA_PORT": str(server_port)})
    bundle = tmp / "incident.aurora"
    try:
        assert request(server_port)[0] == 500
        proxy = subprocess.Popen([CLI, "replay", "record", "--project", project, "--out", bundle,
                                  "--listen", f"127.0.0.1:{proxy_port}", "--upstream", f"127.0.0.1:{server_port}",
                                  "--app", app, "--max-records", "2"])
        try:
            assert request(proxy_port)[0] == 500
        finally:
            proxy.terminate()
            assert proxy.wait(timeout=15) == 0
    finally:
        server.terminate()
        server.wait(timeout=5)
    raw = bundle.read_bytes()
    data = replay.decode_bundle(raw)
    assert data["records"][0]["response"]["status"] == 500, data
    assert data["records"][0]["complete"], data
    native("replay", "inspect", bundle)
    legacy = tmp / "v1.aurora"
    payload = dict(data, version=1)
    payload.pop("environment")
    legacy.write_bytes(replay.encode_bundle(payload))
    native("replay", "inspect", legacy)
    pkg = tmp / "prepared"
    native("replay", "prepare", bundle, "--project", project, "--out", pkg)
    native("replay", "verify", pkg)
    exe = tmp / "reproduce"
    run(os.environ.get("ARTHAC", "arthac"), pkg / "reproduce.artha", "--verify-ir", "-o", exe)
    result = run(exe, CLI, project, bundle)
    assert b"FAILURE REPRODUCED" in result, result
    report = tmp / "verdict"
    native("replay", "run", bundle, "--project", project, "--expect=fixed", "--assert", "0=200",
           "--report-dir", report, code=1)
    assert json.loads((report / "report.json").read_bytes())["verdict"] == "DIVERGED"
    assert b"DIVERGED" in (report / "report.html").read_bytes()
    native("replay", "run", bundle, "--project", project, "--memory-limit", "8MiB", code=3)
    (pkg / "events.json").write_text("[]")
    native("replay", "verify", pkg, code=1)
    (pkg / "manifest.json").write_text('{"files":{"../test":"foo"}}')
    native("replay", "verify", pkg, code=3)
    for modify in [lambda d: d.update(extra=True),
                   lambda d: d["records"].append(d["records"][0]),
                   lambda d: d["records"][0].update(path="/\r\nX: x"),
                   lambda d: d["records"][0].update(complete="true"),
                   lambda d: d["environment"].update(hostname="bad")]:
        bad = copy.deepcopy(data)
        modify(bad)
        payload = json.dumps(bad).encode()
        frame = b"AURREPL1" + len(payload).to_bytes(4, "big") + payload
        bundle.write_bytes(frame + hashlib.sha256(frame).digest())
        native("replay", "inspect", bundle, code=3)
    bundle.write_bytes(raw)
    source.write_text(source.read_text().replace("resp_html(res, hdrs, 500)", "resp_html(res, hdrs, 200)"))
    native("replay", "run", bundle, "--project", project, code=3)
    fixed = native("replay", "run", bundle, "--project", project, "--allow-build-drift",
                   "--expect", "fixed", "--assert", "0=200")
    assert b"EXPECTED BEHAVIOUR VERIFIED" in fixed and b'"build_drift":true' in fixed
    print("[ok] recording → trusted harness → constrained 500 reproduction, assertions, schema and drift")


def reports(tmp):
    session = tmp / "session"
    session.mkdir(mode=0o700)
    event = dict(id="ev-000001", kind="ipc", t_s=1.5, status="FAILED", detail="offline", confirmed=True)
    (session / "events.jsonl").write_text(json.dumps(event) + "\n")
    (session / "description.txt").write_text("Example <script>unsafe()</script>")
    (session / "resources.jsonl").write_text(
        '{"t_ms":300,"cpu_ms":11,"peak_rss_kib":128,"rss_kib":120,"threads":3,"fds":9}\n'
        '{"t_ms":1300,"cpu_ms":21,"peak_rss_kib":160,"rss_kib":150,"threads":4,"fds":10}\n'
    )
    meta = {"schema": 1, "framework": "Aurora Fusion", "gtk_version": "3.24", "webkit_version": "2.46",
            "display_backend": "wayland", "dev_mode": False, "started_utc": "2026-12-30T00:00:00Z",
            "replay": {"masked_regions_count": 1}}
    (session / "session_meta.json").write_text(json.dumps(meta))
    rgba = bytes([255, 8, 6, 255] * 16)
    image = pngsafe.encode_rgba8(4, 4, rgba)
    mask = '[{"x":1,"y":1,"w":2,"h":2}]'
    for bad in ["{}", '[{"x":-1}]']:
        run(CLI.with_name("aurora-replay-capture"), "mask", "--regions", bad, input=image, code=2)
    clean = run(CLI.with_name("aurora-replay-capture"), "mask", "--regions", mask, input=image)
    assert clean != image
    (session / "shot-001.png").write_bytes(clean)
    report = session / "report.aurbug"
    for choice in ["no", "yes"]:
        run(CLI.with_name("aurora-replay-export"), "export", "--session", session, "--dropped", "0",
            "--refused", "0", "--screenshots", choice)
        entries = bugreport.decode(report.read_bytes())
        assert ("screenshots/shot-001.png" in entries) == (choice == "yes")
        rep = json.loads(entries["report.json"])
        assert rep["events"] == [event]
        assert rep["event_summary"]["failures"] == 1
        assert rep["fusion"]["framework"] == "Aurora Fusion"
        if choice == "yes":
            assert rep["screenshots"][0]["width"] == 4 and rep["screenshots"][0]["height"] == 4
            assert len(rep["screenshots"][0]["sha256"]) == 64
        res = json.loads(entries["resources.json"])
        assert res["samples"][0]["cpu_ms"] == 11
        assert res["summary"]["cpu_ms_delta"] == 10 and res["summary"]["max_threads"] == 4 and res["summary"]["max_fds"] == 10
        assert "excluded_categories" in json.loads(entries["redactions.json"])
        assert "resolved_count" in json.loads(entries["dependencies.lock"])
        assert b"<script>" not in entries["report.html"]
        assert report.stat().st_mode & 0o777 == 0o600
    (session / "session_meta.json").write_text(json.dumps(dict(meta, hostname="private-host")))
    run(CLI.with_name("aurora-replay-export"), "export", "--session", session, "--dropped", "0",
        "--refused", "0", "--screenshots", "no", code=2)
    (session / "session_meta.json").write_text(json.dumps(meta))
    run(CLI.with_name("aurora-replay-export"), "export", "--session", session, "--dropped", "0",
        "--refused", "0", "--screenshots", "yes")
    summary = native("replay", "inspect-bug", report)
    assert b"bundle sha256" in summary and b"failures      : 1" in summary and b"GTK 3.24" in summary
    legacy = tmp / "legacy.aurbug"
    legacy.write_bytes(bugreport.encode(entries))
    native("replay", "inspect-bug", legacy)
    archive = tmp / "report.zip"
    native("replay", "zip", report, "--out", archive)
    assert zipfile.ZipFile(archive).read("report.aurbug") == report.read_bytes()
    restored = tmp / "restored.aurbug"
    native("replay", "unzip", archive, "--out", restored)
    assert restored.read_bytes() == report.read_bytes()
    archive.write_bytes(archive.read_bytes().replace(b"report.aurbug", b"../bad.aurbug"))
    native("replay", "unzip", archive, "--out", tmp / "bad", code=3)
    print("[ok] screenshot masking and consent, export, cross-reader checks, archive round trip and traversal refusal")


def differential(tmp):
    for project in ["examples/showcase", "examples/fugo-desktop"]:
        for tool, out in [(REF, "py"), ([CLI], "native"), ([CLI], "repeat")]:
            run(*tool, "contracts", "generate", project, "--out", tmp / out)
        for name in ["schema.json", "openapi.json", "client.ts", "client.d.ts", "contracts_gen.artha"]:
            n = (tmp / "native" / name).read_text()
            assert n == (tmp / "repeat" / name).read_text()
            ref = (tmp / "py" / name).read_text()
            if name.endswith(".json"):
                assert json.loads(n) == json.loads(ref), (project, name)
            elif name.endswith("ts"):
                assert ref.strip() == n.strip(), (project, name)
    root = tmp / "adversarial"
    (root / "contracts").mkdir(parents=True)
    for definition in ['[types.User]\nfields.password_hash = {type="str"}\n[endpoints.get]\nmethod="GET"\npath="/u"\nresponse="User"',
                       '[endpoints.get]\nmethod="GET"\npath="/u/:id"']:
        (root / "contracts/test.contracts.toml").write_text("schema=1\n" + definition + "\n")
        for tool in [REF, [CLI]]:
            run(*tool, "contracts", "check", root, code=1)
    for config in ['[replay]\nauto_send=true', '[replay]\nenabled="false"', '[replay]\nsensitive_regions=[{x=-1}]',
                   '[limits]\nconnections=0', 'name="../unsafe"', '[permissions]\nprocess="true"']:
        (root / "aurora.toml").write_text(config)
        native("aot", root, code=1)
    (root / "aurora.toml").write_text("""[requires]
architectures=["invalid"]
os_min_kernel="999.0"
cpu_features=["unknown_feature"]
pkgconfig=[{name="libllhttp",min="999.0"}]
[requires.optional]
executables=["absent_example"]
""")
    items = json.loads(native("doctor", "--app", root, "--json", code=1))["items"]
    assert {i["category"] for i in items if i["status"] in ("VERSION MISMATCH", "REQUIRED BUT MISSING")} >= {
        "cpu_feature", "architecture", "operating_system", "pkgconfig"}, items
    assert any(i["status"] == "OPTIONAL BUT MISSING" for i in items)
    native("doctor", "--app", "/usr/bin/false", "--launch", "0.2", code=1)
    print("[ok] deterministic native and reference Contracts, invalid policies and DTOs")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="aurora-native-") as work:
        tmp = Path(work)
        capture_privacy(tmp)
        embedded(tmp)
        reports(tmp)
        differential(tmp)
        replay_e2e(tmp)
