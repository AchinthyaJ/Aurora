"""Run with --smoke on a Windows desktop with the Evergreen Runtime."""
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src/cli"))
import aurora
from manifest import AuroraManifest
from windows_fusion import build, config_header, copy_assets

SMOKE = "--smoke" in sys.argv


class PackagingTests(unittest.TestCase):
    def test_target_selection(self):
        project = Path("example")
        for platform, target, expected in [
            ("win32", "--desktop", "windows"),
            ("linux", "--desktop", "linux"),
            ("linux", "--web", "web"),
            ("win32", "--web", "web"),
        ]:
            argv = ["aurora", "build", str(project), "--no-aot", "--profile", "release", target]
            with self.subTest(platform=platform, target=target), patch.object(sys, "argv", argv), \
                    patch.object(sys, "platform", platform), patch("windows_fusion.build") as windows, \
                    patch.object(aurora, "build_project", return_value=(project, None)) as server, \
                    patch.object(aurora, "build_desktop_launcher") as linux:
                self.assertEqual(aurora.main(), 0)
                self.assertEqual(server.called, expected != "windows")
                self.assertEqual(linux.called, expected == "linux")
                self.assertEqual(windows.called, expected == "windows")
                if expected == "windows":
                    windows.assert_called_once_with(project, "release")

    def test_manifest(self):
        m = AuroraManifest()
        m.fusion.title = 'My "app"'
        self.assertIn(r'"My \"app\""', config_header(m))
        for name in ["CON", "a/b", "..", "x" * 49, "C:foo"]:
            m.name = name
            with self.assertRaises(ValueError):
                config_header(m)
        m.name = "sample"
        for cap in ["fs.write", "EXEC", "shell", "*", 'a"b']:
            m.fusion.capabilities = [cap]
            with self.assertRaises(ValueError):
                config_header(m)
        m.fusion.capabilities = []
        m.raw = {"fusion": {"allowed_origins": []}}
        m.fusion.allowed_origins = []
        with self.assertRaises(ValueError):
            config_header(m)
        m.fusion.allowed_origins = ["http://127.0.0.1"]
        self.assertIn("FUSION_LOCAL 0", config_header(m))
        self.assertIn("FUSION_BACKEND 1", config_header(m))
        m.raw["fusion"]["windows"] = {"min_width": 500}
        with self.assertRaises(ValueError):
            config_header(m)

    def test_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            public = root / "public"
            public.mkdir()
            for directory in ["public", ".", "../", str(public)]:
                with self.assertRaises(ValueError):
                    copy_assets(root, directory, root / "out")
            (public / "index.html").write_text("test")
            copy_assets(root, "public", root / "out")
            self.assertEqual((root / "out/index.html").read_text(), "test")
            with (public / "large").open("wb") as stream:
                stream.truncate(16 * 1024 * 1024 + 1)
            with self.assertRaises(ValueError):
                copy_assets(root, "public", root / "oversized")

    @unittest.skipUnless(sys.platform == "win32", "MSVC required")
    def test_native(self):
        exe = build(ROOT / "examples/fugo-desktop", "dev", test=True)
        for args in [["--invalid"], ["--auto-close-ms", "-1"]]:
            result = subprocess.run([exe, *args], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 1)
        if SMOKE:
            result = subprocess.run([exe, "--auto-close-ms", "6000"], timeout=20,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            events = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
            self.assertTrue(any(e.get("app_ready_ms", -1) >= 0 for e in events), result.stderr)
            self.assertEqual(events[0]["borderless_active"], 1)
            self.check_settings_ipc(exe)

    def check_settings_ipc(self, exe):
        # Use a separate bundle and settings root so Fugo preferences stay intact.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            probe = root / "probe-desktop.exe"
            shutil.copyfile(exe, probe)
            public = root / "probe-assets/public"
            public.mkdir(parents=True)
            (public / "index.html").write_text("""<!doctype html><script>
const send = (capability, data) => chrome.webview.postMessage({capability, data});
addEventListener("aurora:app-info", e => {
    if (e.detail.platform === "windows" && e.detail.webview2 &&
        e.detail.transport === location.origin) send("settings.save", {value:"roundtrip"});
});
addEventListener("aurora:settings-saved", e => {
    if (e.detail.ok) send("settings.load");
});
addEventListener("aurora:settings", e => {
    if (e.detail.data.value === "roundtrip") {
        send("app.ready");
        send("window.close");
    }
});
send("unlisted.action");
send("app.get_info");
</script>""", encoding="utf8")
            result = subprocess.run([probe, "--auto-close-ms", "6000"], timeout=20,
                                    env={**os.environ, "LOCALAPPDATA": tmp},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("denied IPC capability 'unlisted.action'", result.stderr)
            self.assertRegex(result.stderr, r'"app_ready_ms":[0-9]', result.stderr)
            saved = root / "aurora/fugo-desktop/settings.json"
            self.assertEqual(json.loads(saved.read_bytes()), {"value": "roundtrip"})


if __name__ == "__main__":
    if SMOKE:
        sys.argv.remove("--smoke")
    unittest.main()
