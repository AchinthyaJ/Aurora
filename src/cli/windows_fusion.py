"""Build the optional x64 WebView2 shell without the Linux server toolchain."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import urllib.request
import zipfile

from manifest import load_manifest

ROOT = Path(__file__).resolve().parents[2]
NATIVE = ROOT / "native"
VERSION = "1.0.4443.33"
SHA256 = "a570cb0767db31c525040c4f889aa32cedbd71ff92d5fc2e0e98b85f9530d44b"


def sdk(cache):
    cache.mkdir(parents=True, exist_ok=True)
    package = cache / f"{VERSION}.nupkg"
    if not package.exists():
        url = f"https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{VERSION}/microsoft.web.webview2.{VERSION}.nupkg"
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != SHA256:
            raise ValueError("WebView2 SDK download checksum mismatch")
        package.write_bytes(data)
    with package.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != SHA256:
            raise ValueError(f"WebView2 SDK checksum mismatch, remove {package} and retry")
        with zipfile.ZipFile(stream) as archive:
            archive.extractall(cache / VERSION)
    return cache / VERSION


def compiler_env():
    if os.environ.get("VSCMD_ARG_TGT_ARCH") == "x64" and shutil.which("cl"):
        return os.environ.copy()
    finder = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    if not finder.is_file():
        raise ValueError("install Visual Studio Build Tools with Desktop development with C++")
    vs = subprocess.check_output([finder, "-latest", "-products", "*", "-requires",
                                  "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                                  "-property", "installationPath", "-utf8"], encoding="utf8").strip()
    if not vs:
        raise ValueError("MSVC x64 tools missing")
    # Only the VS installation path enters cmd. Project paths go directly to cl.
    output = subprocess.check_output(
        ['cmd.exe', '/d', '/u', '/c', r'call .\vcvars64.bat >nul && set'],
        cwd=Path(vs) / "VC/Auxiliary/Build",
        env={**os.environ, "PATH": str(finder.parent) + os.pathsep + os.environ["PATH"]},
        encoding="utf-16le")
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line and not line.startswith("="))


def config_header(manifest):
    f = manifest.fusion
    fusion = manifest.raw.get("fusion", {})
    options = fusion.get("windows", {})
    if not isinstance(options, dict):
        raise ValueError("fusion.windows must be a table")
    width, height = options.get("min_width", 0), options.get("min_height", 0)
    borderless = options.get("borderless", False)
    rounded = options.get("rounded_corners", False)
    if type(borderless) is not bool or type(rounded) is not bool:
        raise ValueError("Windows decoration flags must be booleans")
    if (type(width) is not int or type(height) is not int or
            not (0 <= width <= f.width and 0 <= height <= f.height) or bool(width) != bool(height)):
        raise ValueError("set both Windows minimum dimensions within the initial window size")
    implicit = "allowed_origins" not in fusion
    local = implicit or any(origin in ("aurora://app", "https://app.aurora.invalid")
                            for origin in f.allowed_origins)
    backend = implicit or "http://127.0.0.1" in f.allowed_origins
    if not (local or backend):
        raise ValueError("fusion.allowed_origins must allow local assets or loopback")
    app_id = f.desktop_id or manifest.name
    for name in (manifest.name, app_id):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,48}", name) or re.fullmatch(
                r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", name, re.I):
            raise ValueError(f"invalid Windows application name or desktop_id: {name!r}")
    if not 200 <= f.width <= 8192 or not 150 <= f.height <= 8192:
        raise ValueError("invalid Fusion dimensions")
    if not f.title or any(ord(c) < 32 for c in f.title):
        raise ValueError("invalid Fusion title")
    if len(f.capabilities) > 64 or any(
            not isinstance(c, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]+", c)
            or c.lower().startswith(("shell", "exec", "system", "eval", "process.", "fs."))
            for c in f.capabilities):
        raise ValueError("invalid Fusion capabilities")
    caps = "".join(f'"{c}", ' for c in f.capabilities)
    return f"""#define FUSION_TITLE {json.dumps(f.title, ensure_ascii=False)}
#define FUSION_APP_ID "{app_id}"
#define FUSION_WIDTH {f.width}
#define FUSION_HEIGHT {f.height}
#define FUSION_RESIZABLE {int(f.resizable)}
#define FUSION_MIN_WIDTH {width}
#define FUSION_MIN_HEIGHT {height}
#define FUSION_BORDERLESS {int(borderless)}
#define FUSION_ROUNDED {int(rounded)}
#define FUSION_LOCAL {int(local)}
#define FUSION_BACKEND {int(backend)}
static const char *const fusion_caps[] = {{{caps}nullptr}};
"""


def copy_assets(project, public_dir, dest):
    public = project / public_dir
    if not public_dir or Path(public_dir).anchor or ".." in Path(public_dir).parts or public == project:
        raise ValueError("public_dir must be a project subdirectory")
    for part in public.relative_to(project).parts:
        project = project / part
        check_asset(project)
    if not (public / "index.html").is_file():
        raise ValueError(f"Windows desktop requires {public / 'index.html'}")
    if dest.resolve().is_relative_to(public.resolve()):
        raise ValueError("public_dir contains build output")

    def validate(directory, names):
        for name in names:
            check_asset(Path(directory) / name)
        return []

    shutil.copytree(public, dest, ignore=validate)


def check_asset(path):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT or stat.S_ISLNK(info.st_mode):
        raise ValueError(f"linked asset denied: {path}")
    if stat.S_ISREG(info.st_mode) and info.st_size > 16 * 1024 * 1024:
        raise ValueError(f"asset exceeds 16 MiB: {path}")


def build(project, profile, *, test=False):
    project = project.resolve()
    manifest = load_manifest(project)
    header = config_header(manifest)
    out = ROOT / "build" / profile / "windows" / manifest.name
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        work = Path(tmp)
        assets = work / "public"
        copy_assets(project, manifest.public_dir, assets)
        (work / "fusion_config.h").write_text(header, encoding="utf8")
        package = sdk(ROOT / "build/webview2")
        native = package / "build/native"
        env = compiler_env()
        compiler = Path(env["VCToolsInstallDir"]) / "bin/Hostx64/x64/cl.exe"
        flags = [compiler, "/nologo", "/utf-8", "/W4", "/MT", "/DUNICODE", "/D_UNICODE",
                 "/O2" if profile == "release" else "/Od", f"/I{NATIVE}", f"/I{work}",
                 f"/I{native / 'include'}"]

        def compile_sources(*args):
            subprocess.run(flags + list(args), cwd=work, env=env, check=True)

        compile_sources("/std:c17", "/c", NATIVE / "aurora_fusion.c")
        compile_sources("/std:c++17", "/EHsc", "/c", NATIVE / "aurora_fusion_settings_win.cpp")
        common = ["aurora_fusion.obj", "aurora_fusion_settings_win.obj", "ole32.lib",
                  "shell32.lib", "advapi32.lib", "uuid.lib", "windowsapp.lib", "user32.lib"]
        if test:
            compile_sources("/std:c++17", "/EHsc", ROOT / "tests/fusion_windows.cpp", *common)
            subprocess.run([work / "fusion_windows.exe"], check=True, cwd=work)
        exe = out / f"{manifest.name}-desktop.exe"
        compile_sources("/std:c++17", "/EHsc", NATIVE / "aurora_fusion_win.cpp",
                        NATIVE / "aurora_fusion_launcher_win.cpp", *common,
                        native / "x64/WebView2LoaderStatic.lib", "shlwapi.lib", "version.lib",
                        "gdi32.lib", "oleaut32.lib", f"/Fe{exe}")
        target = out / f"{manifest.name}-assets" / "public"
        target.parent.mkdir(exist_ok=True)
        check_asset(target.parent)
        if target.exists():
            check_asset(target)
            target.rename(work / "previous")
        assets.rename(target)
        shutil.copyfile(package / "LICENSE.txt", out / "WebView2-LICENSE.txt")
    print(f"[aurora:fusion] built {exe}")
    return exe
