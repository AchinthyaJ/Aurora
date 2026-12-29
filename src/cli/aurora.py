#!/usr/bin/env python3
"""Project Aurora CLI & build-time .aurora.html template compiler (stdlib Python 3 only).

Commands:
    aurora.py build <project_dir> [--profile=dev|release] [--sanitize] [--embed-assets]
    aurora.py build-file <file.artha> [-o <out>] [--opt=dev|lean|o2|o3] [--verify-ir] [--sanitize]
    aurora.py run <project_dir> [--profile=dev|release] [--port=<p>]
    aurora.py dev <project_dir> [--port=<p>]
    aurora.py new <target_dir> [--template=static|fullstack|ui]
    aurora.py compile-templates <templates_dir> <out_file.artha>
    aurora.py test
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

AURORA_VERSION = "0.2.0"

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
NATIVE_DIR = REPO_ROOT / "native"

URL_ATTRS = frozenset({"href", "src", "action", "formaction"})
DANGEROUS_RAW_TAGS = frozenset({"script", "style"})


class TemplateError(Exception):
    def __init__(self, path: Path, line: int, col: int, message: str) -> None:
        super().__init__(f"{path}:{line}:{col}: template error: {message}")
        self.path = path
        self.line = line
        self.col = col
        self.message = message


def find_arthac() -> str:
    env_bin = os.environ.get("ARTHAC")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    found = shutil.which("arthac")
    if found:
        return found
    for cand in (
        Path.home() / ".local" / "bin" / "arthac",
        REPO_ROOT.parent / "torsu" / "target" / "release" / "arthac",
    ):
        if cand.is_file():
            return str(cand.resolve())
    raise SystemExit("error: arthac not found. Run scripts/check_deps.py or set ARTHAC=/path/to/arthac.")


def find_linker_flag() -> list[str]:
    if shutil.which("mold"):
        return ["-fuse-ld=mold"]
    if shutil.which("lld"):
        return ["-fuse-ld=lld"]
    return []


def llhttp_flags() -> tuple[list[str], list[str]]:
    cf = subprocess.run(["pkg-config", "--cflags", "libllhttp"], capture_output=True, text=True, check=False)
    lf = subprocess.run(["pkg-config", "--libs", "libllhttp"], capture_output=True, text=True, check=False)
    if lf.returncode != 0:
        raise SystemExit("error: libllhttp not found via pkg-config. Run scripts/check_deps.py.")
    return cf.stdout.split(), lf.stdout.split()


def artha_str_literal(s: str) -> str:
    out = ['"']
    for ch in s:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "{":
            out.append("\\x7b")
        elif ch == "}":
            out.append("\\x7d")
        elif ord(ch) < 0x20:
            out.append(f"\\x{ord(ch):02x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def detect_html_context(html_so_far: str) -> str:
    """Determines escaping context at an interpolation site.

    Returns one of: 'text', 'attr', 'url_attr', 'script', 'style', 'unquoted_attr'.
    """
    low = html_so_far.lower()
    # Inside <script> or <style> raw text element?
    last_script_open = low.rfind("<script")
    last_script_close = low.rfind("</script")
    if last_script_open > last_script_close:
        gt = low.find(">", last_script_open)
        if gt != -1:
            return "script"
    last_style_open = low.rfind("<style")
    last_style_close = low.rfind("</style")
    if last_style_open > last_style_close:
        gt = low.find(">", last_style_open)
        if gt != -1:
            return "style"

    # Inside an opening HTML tag?
    last_lt = html_so_far.rfind("<")
    last_gt = html_so_far.rfind(">")
    if last_lt > last_gt:
        tag_fragment = html_so_far[last_lt:]
        # Check for double-quoted attribute value: attr="...
        m_dq = re.search(r'([a-zA-Z0-9_-]+)\s*=\s*"([^"]*)$', tag_fragment)
        if m_dq:
            attr_name = m_dq.group(1).lower()
            if attr_name.startswith("on"):
                return "script"
            if attr_name == "style":
                return "style"
            if attr_name in URL_ATTRS:
                return "url_attr"
            return "attr"
        m_sq = re.search(r"([a-zA-Z0-9_-]+)\s*=\s*'([^']*)$", tag_fragment)
        if m_sq:
            attr_name = m_sq.group(1).lower()
            if attr_name.startswith("on"):
                return "script"
            if attr_name == "style":
                return "style"
            if attr_name in URL_ATTRS:
                return "url_attr"
            return "attr"
        if re.search(r"=\s*$", tag_fragment):
            return "unquoted_attr"
        return "tag_raw"
    return "text"


@dataclass
class TemplateParam:
    artha_type: str
    name: str


def sanitize_ident(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]", "_", name)
    if not s or s[0].isdigit():
        s = "t_" + s
    return s


def compile_template_body(
    path: Path,
    body_text: str,
    start_line: int,
    indent: int,
    param_types: dict[str, str],
    out_lines: list[str],
    html_acc: list[str],
) -> None:
    """Compiles HTML with {{ expr }}, {{{ expr }}}, @if(...):, @else:, @for ..., @end."""
    lines = body_text.splitlines(keepends=True)
    cur_indent = indent
    block_stack: list[str] = []

    def emit_raw(chunk: str) -> None:
        if not chunk:
            return
        html_acc.append(chunk)
        pad = " " * (cur_indent * 4)
        out_lines.append(f"{pad}html_raw_trusted_str(out, {artha_str_literal(chunk)})")

    for offset, raw_line in enumerate(lines):
        lineno = start_line + offset
        stripped = raw_line.strip()
        if stripped.startswith("@if(") and stripped.endswith("):"):
            cond = stripped[4:-2].strip()
            if not cond:
                raise TemplateError(path, lineno, 1, "empty @if condition")
            pad = " " * (cur_indent * 4)
            out_lines.append(f"{pad}if({cond}):")
            cur_indent += 1
            block_stack.append("if")
            continue
        if stripped == "@else:":
            if not block_stack or block_stack[-1] != "if":
                raise TemplateError(path, lineno, 1, "@else without matching @if")
            cur_indent -= 1
            pad = " " * (cur_indent * 4)
            out_lines.append(f"{pad}else:")
            cur_indent += 1
            continue
        if stripped.startswith("@for(") and stripped.endswith("):"):
            hdr = stripped[5:-2].strip()
            if not hdr:
                raise TemplateError(path, lineno, 1, "empty @for header")
            pad = " " * (cur_indent * 4)
            out_lines.append(f"{pad}for({hdr}):")
            cur_indent += 1
            block_stack.append("for")
            continue
        if stripped == "@end":
            if not block_stack:
                raise TemplateError(path, lineno, 1, "unexpected @end")
            block_stack.pop()
            cur_indent -= 1
            continue

        # Parse inline {{ expr }} and {{{ expr }}} tokens
        pos = 0
        while pos < len(raw_line):
            idx_raw = raw_line.find("{{{", pos)
            idx_esc = raw_line.find("{{", pos)
            if idx_raw == -1 and idx_esc == -1:
                emit_raw(raw_line[pos:])
                break
            is_raw = idx_raw != -1 and (idx_esc == -1 or idx_raw <= idx_esc)
            idx = idx_raw if is_raw else idx_esc
            emit_raw(raw_line[pos:idx])
            closer = "}}}" if is_raw else "}}"
            end = raw_line.find(closer, idx + len(closer))
            if end == -1:
                raise TemplateError(path, lineno, idx + 1, f"unclosed '{'{{{' if is_raw else '{{'}' expression")
            expr = raw_line[idx + len(closer) : end].strip()
            if not expr:
                raise TemplateError(path, lineno, idx + 1, "empty template expression")
            ctx = detect_html_context("".join(html_acc))
            pad = " " * (cur_indent * 4)
            if ctx == "script":
                raise TemplateError(
                    path, lineno, idx + 1,
                    "unsafe interpolation inside <script> or inline event handler; use HtmlWriter.script_json()"
                )
            if ctx == "style":
                raise TemplateError(
                    path, lineno, idx + 1,
                    "unsafe interpolation inside <style> or style attribute; use CSS classes instead"
                )
            if ctx == "unquoted_attr":
                raise TemplateError(
                    path, lineno, idx + 1,
                    "unquoted dynamic HTML attribute is forbidden; wrap value in double quotes"
                )
            if ctx == "tag_raw":
                raise TemplateError(
                    path, lineno, idx + 1,
                    "dynamic tag or attribute names are forbidden in templates"
                )

            if is_raw:
                if ctx != "text":
                    raise TemplateError(path, lineno, idx + 1, "raw {{{ ... }}} is only allowed in HTML text context")
                out_lines.append(f"{pad}// EXPLICIT RAW TRUST BOUNDARY from {path.name}:{lineno}")
                out_lines.append(f"{pad}html_raw_trusted_str(out, {expr})")
            else:
                ptype = param_types.get(expr, "str")
                if ctx == "url_attr":
                    out_lines.append(f"{pad}if(not is_safe_url({expr})):")
                    out_lines.append(f"{pad}    html_raw_trusted_str(out, \"#\")")
                    out_lines.append(f"{pad}else:")
                    out_lines.append(f"{pad}    write_escaped_attr(out, {expr})")
                elif ctx == "attr":
                    if ptype in ("int", "i64", "u64", "i32", "u32"):
                        out_lines.append(f"{pad}html_text_i64(out, {expr} as i64)")
                    else:
                        out_lines.append(f"{pad}write_escaped_attr(out, {expr})")
                else:
                    if ptype in ("int", "i64", "u64", "i32", "u32"):
                        out_lines.append(f"{pad}html_text_i64(out, {expr} as i64)")
                    elif ptype == "ByteBuf":
                        out_lines.append(f"{pad}html_text_buf(out, {expr})")
                    else:
                        out_lines.append(f"{pad}html_text_str(out, {expr})")
            pos = end + len(closer)

    if block_stack:
        raise TemplateError(path, start_line + len(lines), 1, f"unclosed block(s): {', '.join(block_stack)}")


def compile_templates_dir(templates_dir: Path, out_file: Path) -> int:
    if not templates_dir.is_dir():
        return 0
    files = sorted(templates_dir.glob("*.aurora.html"))
    if not files:
        return 0

    raw_templates: dict[str, str] = {}
    for f in files:
        raw_templates[f.name] = f.read_text(encoding="utf-8")

    # Reject unsupported/unclosed directives before emitting code.
    out: list[str] = [
        "// GENERATED BY aurora.py compile-templates — DO NOT EDIT.",
        "// Context-aware escaping enforced at build time (ADR-004).",
        "",
        "import aurora.security (ByteBuf, is_safe_url)",
        "import aurora.ui (html_raw_trusted_str, html_text_str, html_text_buf, html_text_i64, write_escaped_attr)",
        "",
    ]

    for f in files:
        if f.name.startswith("layout"):
            continue
        text = raw_templates[f.name]
        lines = text.splitlines(keepends=True)
        params: list[TemplateParam] = []
        layout_name: str | None = None
        body_start_idx = 0

        for idx, line in enumerate(lines):
            st = line.strip()
            if not st:
                body_start_idx = idx + 1
                continue
            if st.startswith("@param(") and st.endswith(")"):
                inner = st[7:-1].strip()
                parts = inner.split()
                if len(parts) != 2:
                    raise TemplateError(f, idx + 1, 1, f"invalid @param syntax '{inner}'; expected '@param(type name)'")
                params.append(TemplateParam(artha_type=parts[0], name=parts[1]))
                body_start_idx = idx + 1
                continue
            if st.startswith("@layout(") and st.endswith(")"):
                layout_name = st[8:-1].strip().strip('"').strip("'")
                if layout_name not in raw_templates:
                    raise TemplateError(f, idx + 1, 1, f"layout '{layout_name}' not found in {templates_dir}")
                body_start_idx = idx + 1
                continue
            break

        body_text = "".join(lines[body_start_idx:])
        fn_name = "tpl_" + sanitize_ident(f.name.replace(".aurora.html", ""))
        param_sig = ", ".join(f"{p.artha_type} {p.name}" for p in params)
        sig = f"pub fn render_{fn_name}(inout ByteBuf out" + (f", {param_sig}" if param_sig else "") + "):"
        out.append(sig)
        param_map = {p.name: p.artha_type for p in params}
        html_acc: list[str] = []

        if layout_name:
            layout_text = raw_templates[layout_name]
            slot_marker = "{{{ content }}}"
            if slot_marker not in layout_text:
                raise TemplateError(templates_dir / layout_name, 1, 1, f"layout must contain '{slot_marker}'")
            before, after = layout_text.split(slot_marker, 1)
            compile_template_body(templates_dir / layout_name, before, 1, 1, param_map, out, html_acc)
            compile_template_body(f, body_text, body_start_idx + 1, 1, param_map, out, html_acc)
            compile_template_body(templates_dir / layout_name, after, 1, 1, param_map, out, html_acc)
        else:
            compile_template_body(f, body_text, body_start_idx + 1, 1, param_map, out, html_acc)
        out.append("")

    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text("\n".join(out), encoding="utf-8")
    return len([f for f in files if not f.name.startswith("layout")])


def compile_native_objs(build_dir: Path, profile: str, sanitize: bool) -> list[Path]:
    ll_cf, _ = llhttp_flags()
    build_dir.mkdir(parents=True, exist_ok=True)
    if sanitize:
        cflags = ["-O1", "-g", "-Wall", "-Wextra", "-Werror", "-Wpedantic", "-Wconversion", "-Wshadow",
                  "-std=c11", "-D_GNU_SOURCE", "-fsanitize=address,undefined", "-fno-omit-frame-pointer"] + ll_cf
    elif profile == "release":
        cflags = ["-O2", "-Wall", "-Wextra", "-Werror", "-Wpedantic", "-Wconversion", "-Wshadow",
                  "-std=c11", "-D_GNU_SOURCE", "-fstack-protector-strong", "-fPIE"] + ll_cf
    else:
        cflags = ["-O1", "-g", "-Wall", "-Wextra", "-Werror", "-Wpedantic", "-Wconversion", "-Wshadow",
                  "-std=c11", "-D_GNU_SOURCE", "-fstack-protector-strong"] + ll_cf

    objs: list[Path] = []
    for name in ("aurora_sys", "aurora_net", "aurora_http", "aurora_shield"):  # aurora_net: web listener only
        src = NATIVE_DIR / f"{name}.c"
        hdr = NATIVE_DIR / f"{name}.h"
        obj = build_dir / f"{name}.o"
        need = not obj.exists() or obj.stat().st_mtime < max(src.stat().st_mtime, hdr.stat().st_mtime)
        if need:
            cmd = ["clang"] + cflags + ["-c", str(src), "-o", str(obj)]
            res = subprocess.run(cmd, check=False)
            if res.returncode != 0:
                raise SystemExit(f"error: failed to compile {src}")
        objs.append(obj)
    return objs


def stage_aurora_link(stage_dir: Path) -> None:
    stage_dir.mkdir(parents=True, exist_ok=True)
    # Place `aurora -> <repo>/src` under `<cwd>/stdlib/` so every module and
    # submodule resolves `import aurora.*` identically to `import artha.*`.
    stdlib_dir = stage_dir / "stdlib"
    stdlib_dir.mkdir(parents=True, exist_ok=True)
    link = stdlib_dir / "aurora"
    if link.is_symlink() or link.exists():
        if link.is_symlink() and link.resolve() == SRC_DIR.resolve():
            return
        if link.is_symlink():
            link.unlink()
        else:
            raise SystemExit(f"error: unexpected non-symlink at {link}")
    link.symlink_to(SRC_DIR)


def build_artha_binary(
    entry: Path,
    out_bin: Path,
    profile: str = "dev",
    opt_override: str | None = None,
    verify_ir: bool = True,
    sanitize: bool = False,
    templates_dir: Path | None = None,
    stage_name: str | None = None,
) -> Path:
    arthac = find_arthac()
    _, ll_libs = llhttp_flags()
    linker = find_linker_flag()
    opt = opt_override if opt_override else ("o3" if profile == "release" else "dev")

    name = stage_name or entry.stem
    tag = "san" if sanitize else profile
    native_build = REPO_ROOT / "build" / tag
    native_objs = compile_native_objs(native_build, profile, sanitize)

    stage_dir = REPO_ROOT / "build" / tag / "stage" / name
    stage_aurora_link(stage_dir)

    # Copy entry and sibling .artha files into stage dir (arthac canonicalizes symlinked entry paths).
    entry_dir = entry.resolve().parent
    for af in entry_dir.glob("*.artha"):
        dst = stage_dir / af.name
        if af.resolve() == dst.resolve():
            continue
        if dst.is_symlink() or dst.exists():
            dst.unlink()
        shutil.copyfile(af, dst)

    if templates_dir and templates_dir.is_dir():
        tpl_out = stage_dir / "templates_gen.artha"
        count = compile_templates_dir(templates_dir, tpl_out)
        if count:
            print(f"[aurora] compiled {count} template(s) -> {tpl_out}")

    # Stage generated Contracts & Live Artha modules when present alongside project.
    project_root = entry.resolve().parents[1] if entry.resolve().parent.name == "src" else entry.resolve().parent
    cdir = project_root / "contracts"
    if cdir.is_dir() and list(cdir.glob("*.contracts.toml")):
        from contracts import load_contracts, generate_artha_contracts
        cset, cdiags = load_contracts(cdir)
        if cdiags:
            for d in cdiags:
                print(d.format(), file=sys.stderr)
            raise SystemExit(f"error: {len(cdiags)} contract error(s); build aborted")
        (stage_dir / "contracts_gen.artha").write_text(generate_artha_contracts(cset), encoding="utf-8")
    manifest_path = project_root / "aurora.toml"
    if manifest_path.is_file():
        from manifest import load_manifest
        from live import load_live_spec, generate_artha_live_dispatch
        mf = load_manifest(project_root)
        if "live" in mf.raw:
            lspec, lerrs = load_live_spec(mf.raw)
            if lerrs:
                for e in lerrs:
                    print(f"[aurora:live] error: {e}", file=sys.stderr)
                raise SystemExit(f"error: {len(lerrs)} live contract error(s); build aborted")
            (stage_dir / "live_gen.artha").write_text(generate_artha_live_dispatch(lspec), encoding="utf-8")

    staged_entry = stage_dir / entry.name
    obj_out = stage_dir / f"{entry.stem}.o"

    acmd = [arthac, str(staged_entry), "--emit-obj", f"--opt={opt}", "-o", str(obj_out)]
    if verify_ir:
        acmd.append("--verify-ir")
    if sanitize:
        acmd.append("--sanitize=address,undefined")

    ares = subprocess.run(acmd, cwd=str(stage_dir), check=False)
    if ares.returncode != 0:
        raise SystemExit(f"error: arthac failed on {entry}")

    out_bin.resolve().parent.mkdir(parents=True, exist_ok=True)
    lcmd = ["clang"] + linker
    if sanitize:
        lcmd += ["-fsanitize=address,undefined"]
    elif profile == "release":
        lcmd += ["-pie", "-Wl,-z,relro,-z,now"]
    lcmd += [str(obj_out)] + [str(o) for o in native_objs] + ll_libs + ["-o", str(out_bin.resolve())]
    lres = subprocess.run(lcmd, check=False)
    if lres.returncode != 0:
        raise SystemExit(f"error: link failed for {out_bin}")
    return out_bin.resolve()


_ROUTE_CALL_RE = re.compile(r'\.add_route\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*,\s*"((?:[^"\\]|\\.)*)"')


def find_static_route_literals(entry_dir: Path) -> list[tuple[str, str, Path, int]]:
    """Statically find `router.add_route(METHOD_X, "pattern", ...)` calls in a
    project's .artha sources, by literal method+pattern text. This is Aurora
    AOT's build-time route-conflict check (see docs/ROADMAP.md Milestone 6):
    it only sees calls where the method and pattern are written as literals in
    the source, not ones built from variables or loops."""
    found: list[tuple[str, str, Path, int]] = []
    for af in sorted(entry_dir.glob("*.artha")):
        text = af.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for m in _ROUTE_CALL_RE.finditer(line):
                found.append((m.group(1), m.group(2), af, lineno))
    return found


def check_route_conflicts(entry_dir: Path) -> list[tuple[str, str, Path, int]]:
    routes = find_static_route_literals(entry_dir)
    seen: dict[tuple[str, str], tuple[Path, int]] = {}
    conflicts: list[tuple[str, str, Path, int]] = []
    for method, pattern, path, lineno in routes:
        key = (method, pattern)
        if key in seen:
            conflicts.append((method, pattern, path, lineno))
        else:
            seen[key] = (path, lineno)
    return conflicts


def print_aot_report(entry_dir: Path, templates_compiled: int, public_dir: Path, bin_path: Path, build_ms: int) -> None:
    """Aurora AOT build report (Milestone 6, PROPOSED): what was checked and
    optimized at build time, not just that the build succeeded."""
    routes = find_static_route_literals(entry_dir)
    conflicts = check_route_conflicts(entry_dir)
    asset_count, asset_bytes = 0, 0
    if public_dir.is_dir():
        for f in public_dir.rglob("*"):
            if f.is_file():
                asset_count += 1
                asset_bytes += f.stat().st_size
    bin_size = bin_path.stat().st_size if bin_path.is_file() else 0
    print(f"[aurora:aot] build: {build_ms} ms, binary: {bin_size} bytes")
    print(f"[aurora:aot] routes: {len(routes)} static literal(s) found, {len(conflicts)} conflict(s)")
    print(f"[aurora:aot] templates: {templates_compiled} compiled")
    print(f"[aurora:aot] assets: {asset_count} file(s), {asset_bytes} bytes")


_GDK_MODS = {"Ctrl": "GDK_CONTROL_MASK", "Alt": "GDK_MOD1_MASK", "Shift": "GDK_SHIFT_MASK", "Super": "GDK_SUPER_MASK"}

# Capabilities the Fusion host implements (native/aurora_fusion.c). Anything else in [fusion] is refused.
KNOWN_FUSION_CAPABILITIES = frozenset({
    "window.minimize", "window.toggle_maximize", "window.toggle_fullscreen", "window.close",
    "window.begin_drag", "window.get_state", "app.ready", "app.get_info",
    "settings.load", "settings.save", "dialog.alert",
    "replay.toggle",   # developer button that starts or stops a Replay recording (needs [replay] enabled)
})

# The desktop host serves exactly one origin, through the in-process zero-port aurora:// scheme (ADR-017).
# No TCP listener is created, and no other origin is accepted.
FUSION_ORIGIN = "aurora://app"
FUSION_START_URL = "aurora://app/index.html"


def _gdk_key(key: str) -> str:
    import re as _re
    if _re.fullmatch(r"F([1-9]|1[0-2])", key):
        return f"GDK_KEY_{key}"
    if _re.fullmatch(r"[A-Z0-9]", key):
        return f"GDK_KEY_{key.lower()}"
    raise SystemExit(f"error: unsupported Replay shortcut key '{key}'")


def _gdk_mods(shortcut) -> str:
    names = [_GDK_MODS[m] for m in ("Ctrl", "Alt", "Shift", "Super") if m in shortcut.modifiers]
    return "(" + " | ".join(names) + ")" if names else "0"


def _c_string(value: str, label: str, limit: int) -> str:
    if not value or len(value) > limit or not all(0x20 <= ord(c) < 0x7F for c in value) or any(c in '"\\' for c in value):
        raise SystemExit(f"error: [fusion] {label} must be printable ASCII, at most {limit} characters, without quotes or backslashes")
    return '"' + value + '"'


def _bool_setting(fusion: dict, key: str, default: bool) -> int:
    value = fusion.get(key, default)
    if type(value) is not bool:
        raise SystemExit(f"error: [fusion] {key} must be true or false")
    return 1 if value else 0


def _int_setting(fusion: dict, key: str, default: int, low: int, high: int) -> int:
    value = fusion.get(key, default)
    if type(value) is not int or not (low <= value <= high):
        raise SystemExit(f"error: [fusion] {key} must be an integer from {low} to {high}")
    return value


def fusion_settings(raw: dict, project: Path) -> dict:
    """Validated desktop window settings from [fusion] in aurora.toml. Fail-closed (ADR-017)."""
    import re as _re
    fusion = raw.get("fusion", {}) or {}
    if not isinstance(fusion, dict):
        raise SystemExit("error: [fusion] must be a table")
    caps = fusion.get("capabilities", ["dialog.alert"])
    if not isinstance(caps, list) or any(not isinstance(c, str) for c in caps):
        raise SystemExit("error: [fusion] capabilities must be a list of strings")
    unknown = sorted(set(caps) - KNOWN_FUSION_CAPABILITIES)
    if unknown:
        raise SystemExit(f"error: [fusion] unknown capabilities: {', '.join(unknown)}")
    origins = fusion.get("allowed_origins", [FUSION_ORIGIN])
    if origins != [FUSION_ORIGIN]:
        raise SystemExit(f'error: [fusion] allowed_origins must be ["{FUSION_ORIGIN}"]: the desktop host serves only the zero-port origin')
    app_id = str(fusion.get("desktop_id", project.name))
    if not _re.fullmatch(r"[A-Za-z0-9_-]{1,48}", app_id):
        raise SystemExit("error: [fusion] desktop_id must match [A-Za-z0-9_-]{1,48}")
    icon = str(fusion.get("icon", ""))
    icon_rel = ""
    if icon:
        if not icon.startswith("public/") or ".." in icon.split("/") or icon.startswith("/"):
            raise SystemExit("error: [fusion] icon must be a file under public/ with no '..' segments")
        icon_rel = icon[len("public/"):]
    return {
        "title": str(fusion.get("title", raw.get("name", project.name))),
        "width": _int_setting(fusion, "width", 1024, 320, 8192),
        "height": _int_setting(fusion, "height", 720, 240, 8192),
        "min_width": _int_setting(fusion, "min_width", 0, 0, 8192),
        "min_height": _int_setting(fusion, "min_height", 0, 0, 8192),
        "resizable": _bool_setting(fusion, "resizable", True),
        "borderless": _bool_setting(fusion, "borderless", False),
        "rounded_corners": _bool_setting(fusion, "rounded_corners", False),
        "start_fullscreen": _bool_setting(fusion, "start_fullscreen", False),
        "caps": sorted(set(caps)),
        "app_id": app_id,
        "icon_rel": icon_rel,
    }


def write_generated_header(project: Path, out_dir: Path, assets_rel: str) -> Path:
    """Writes aurora_generated.h: window settings from [fusion] and the Replay config from [replay].
    Replay stays inactive unless enabled (ADR-020). Regions are escaped, never dropped."""
    import recording
    from manifest import load_manifest
    raw = load_manifest(project).raw
    cfg = recording.load_config(raw.get("replay"))
    fs = fusion_settings(raw, project)
    helper_script = REPO_ROOT / "src" / "cli" / "replay_capture.py"
    python = shutil.which("python3") or sys.executable
    for label, value in (("helper script", str(helper_script)), ("helper python", python), ("assets path", assets_rel)):
        if any(c in value for c in '"\\') or not value.startswith("/") and label != "assets path" or any(ord(c) < 0x20 for c in value):
            raise SystemExit(f"error: {label} cannot be embedded safely: {value!r}")
    regions = json.dumps(cfg.sensitive_regions, sort_keys=True, separators=(",", ":"))
    regions_c = regions.replace("\\", "\\\\").replace('"', '\\"')
    icon_define = _c_string(fs["icon_rel"], "icon", 200) if fs["icon_rel"] else "NULL"
    cap_items = ", ".join(_c_string(c, "capability", 64) for c in fs["caps"]) or "NULL"
    out_dir.mkdir(parents=True, exist_ok=True)
    header = out_dir / "aurora_generated.h"
    header.write_text(
        "/* Generated by aurora build from aurora.toml ([fusion], [replay]). Do not edit. */\n"
        "#ifndef AURORA_GENERATED_H\n#define AURORA_GENERATED_H\n"
        "#include <gdk/gdk.h>\n#include <gdk/gdkkeysyms.h>\n#include \"aurora_replay_ui.h\"\n"
        f"#define AURORA_GEN_TITLE {_c_string(fs['title'], 'title', 80)}\n"
        f"#define AURORA_GEN_WIDTH {fs['width']}\n"
        f"#define AURORA_GEN_HEIGHT {fs['height']}\n"
        f"#define AURORA_GEN_MIN_WIDTH {fs['min_width']}\n"
        f"#define AURORA_GEN_MIN_HEIGHT {fs['min_height']}\n"
        f"#define AURORA_GEN_RESIZABLE {fs['resizable']}\n"
        f"#define AURORA_GEN_BORDERLESS {fs['borderless']}\n"
        f"#define AURORA_GEN_ROUNDED_CORNERS {fs['rounded_corners']}\n"
        f"#define AURORA_GEN_START_FULLSCREEN {fs['start_fullscreen']}\n"
        f"#define AURORA_GEN_APP_ID {_c_string(fs['app_id'], 'desktop_id', 48)}\n"
        f"#define AURORA_GEN_ORIGIN {_c_string(FUSION_ORIGIN, 'origin', 64)}\n"
        f"#define AURORA_GEN_START_URL {_c_string(FUSION_START_URL, 'start_url', 128)}\n"
        f"#define AURORA_GEN_ASSETS_REL {_c_string(assets_rel, 'assets path', 200)}\n"
        f"#define AURORA_GEN_ICON_REL {icon_define}\n"
        f"static const char *const aurora_gen_caps[] = {{{cap_items}}};\n"
        f"#define AURORA_GEN_CAP_COUNT {len(fs['caps'])}u\n"
        f"#define AURORA_REPLAY_GEN_ENABLED {1 if cfg.enabled else 0}\n"
        "static const AuroraReplayConfig aurora_replay_gen = {\n"
        f"    .enabled = {1 if cfg.enabled else 0},\n"
        f"    .debug_keyval = {_gdk_key(cfg.debug_shortcut.key)},\n"
        f"    .debug_mods = {_gdk_mods(cfg.debug_shortcut)},\n"
        f"    .shot_keyval = {_gdk_key(cfg.screenshot_shortcut.key)},\n"
        f"    .shot_mods = {_gdk_mods(cfg.screenshot_shortcut)},\n"
        "    .relevant_mods = GDK_CONTROL_MASK | GDK_MOD1_MASK | GDK_SHIFT_MASK | GDK_SUPER_MASK,\n"
        "    .session_root = NULL,\n"
        f"    .helper_python = \"{python}\",\n"
        f"    .helper_script = \"{helper_script}\",\n"
        f"    .export_script = \"{REPO_ROOT / 'src' / 'cli' / 'replay_export.py'}\",\n"
        f"    .regions_json = \"{regions_c}\",\n"
        f"    .send_script = \"{REPO_ROOT / 'src' / 'cli' / 'replay_send.py'}\",\n"
        f"    .auto_send = {1 if cfg.auto_send else 0},\n"
        f"    .report_url = {('\"' + cfg.report_url + '\"') if cfg.report_url else 'NULL'},\n"
        "};\n#endif\n",
        encoding="utf-8")
    return header


def build_desktop_launcher(web_bin: Path, profile: str, project: Path) -> Path:
    """Builds the Aurora Fusion desktop app (ADR-017, zero-port): one native binary that opens the window
    in-process and serves the app's AOT-built assets through aurora://. It has no TCP listener and no
    web-backend dependency. The web binary is not spawned, and it is not required to run."""
    name = web_bin.name
    assets_dir = web_bin.parent / f"{name}-assets" / "public"
    if not assets_dir.is_dir():
        raise SystemExit(f"error: AOT assets missing at {assets_dir}; the desktop build uses the same assets as the web build")
    out_bin = web_bin.parent / f"{name}-desktop"
    gen_dir = web_bin.parent / "desktop-generated" / name
    write_generated_header(project, gen_dir, f"{name}-assets/public")
    cf = subprocess.run(["pkg-config", "--cflags", "webkit2gtk-4.1", "gtk+-3.0"], capture_output=True, text=True, check=False)
    lf = subprocess.run(["pkg-config", "--libs", "webkit2gtk-4.1", "gtk+-3.0"], capture_output=True, text=True, check=False)
    if lf.returncode != 0:
        raise SystemExit("error: webkit2gtk-4.1 / gtk+-3.0 not found via pkg-config")
    opt = "-O2" if profile == "release" else "-O1 -g"
    cmd = (
        ["clang"] + opt.split()
        + ["-Wall", "-Wextra", "-Werror", "-std=c11", "-D_GNU_SOURCE",
           "-DAURORA_FUSION_ENABLE_WEBKIT", f"-I{NATIVE_DIR}", f"-I{gen_dir}"]
        + cf.stdout.split()
        + [str(NATIVE_DIR / "aurora_fusion.c"), str(NATIVE_DIR / "aurora_fusion_desktop.c"),
           str(NATIVE_DIR / "aurora_sys.c"), str(NATIVE_DIR / "aurora_replay_ui.c")]
        + find_linker_flag()
        + lf.stdout.split()
        + ["-o", str(out_bin)]
    )
    res = subprocess.run(cmd, check=False)
    if res.returncode != 0:
        raise SystemExit(f"error: desktop build failed for {out_bin}")
    print(f"[aurora:fusion] built desktop app {out_bin}")
    return out_bin



def build_project(project_dir: Path, profile: str, sanitize: bool = False) -> tuple[Path, Path]:
    project_dir = project_dir.resolve()
    if not project_dir.is_dir():
        raise SystemExit(f"error: project directory '{project_dir}' not found")

    entry = project_dir / "src" / "main.artha"
    templates_dir = project_dir / "templates"
    public_dir = project_dir / "public"
    tag = "san" if sanitize else profile
    out_bin = REPO_ROOT / "build" / tag / project_dir.name

    # Model A (Static website): zero Artha code required!
    if not entry.is_file():
        if not public_dir.is_dir():
            public_dir = project_dir
        gen_dir = REPO_ROOT / "build" / tag / "stage" / project_dir.name
        gen_dir.mkdir(parents=True, exist_ok=True)
        entry = gen_dir / "main.artha"
        entry.write_text(
            "import aurora.web (WebConfig, web_config_default, apply_env_overrides, aurora_serve_static)\n\n"
            "fn int main():\n"
            f"    WebConfig cfg = web_config_default({artha_str_literal(str(public_dir))})\n"
            "    cfg.dev_mode = " + ("false" if profile == "release" else "true") + "\n"
            "    apply_env_overrides(cfg)\n"
            "    return aurora_serve_static(move cfg)\n",
            encoding="utf-8",
        )
        templates_dir = None

    conflicts = check_route_conflicts(entry.parent)
    if conflicts:
        for method, pattern, path, lineno in conflicts:
            print(f"[aurora:aot] error: duplicate route {method} \"{pattern}\" at {path}:{lineno}")
        raise SystemExit(f"error: {len(conflicts)} conflicting route(s); build aborted")

    t0 = time.monotonic()
    bin_path = build_artha_binary(
        entry=entry,
        out_bin=out_bin,
        profile=profile,
        verify_ir=True,
        sanitize=sanitize,
        templates_dir=templates_dir if (templates_dir and templates_dir.is_dir()) else None,
        stage_name=project_dir.name,
    )
    ms = int((time.monotonic() - t0) * 1000)
    print(f"[aurora] built {bin_path} ({profile}{'+san' if sanitize else ''}) in {ms} ms")
    templates_compiled = len(sorted(templates_dir.glob("*.aurora.html"))) if (templates_dir and templates_dir.is_dir()) else 0
    print_aot_report(entry.parent, templates_compiled, public_dir, bin_path, ms)

    # Model B/C apps reference their static dir with a relative literal
    # (e.g. "public"), which only resolves against the process's cwd. Mirror
    # that directory next to the binary as "<bin>-assets/public" so the
    # native exe-relative fallback (aurora_open_dir) can still find it when
    # the binary is launched from elsewhere.
    if public_dir.is_dir() and public_dir != project_dir:
        assets_public = bin_path.parent / f"{bin_path.name}-assets" / "public"
        if assets_public.exists():
            shutil.rmtree(assets_public)
        aot_dir = REPO_ROOT / "build" / tag / "aot" / project_dir.name
        m_file = project_dir / "aurora.toml"
        has_live = False
        if m_file.is_file():
            from manifest import load_manifest
            mf = load_manifest(project_dir)
            aot_dir = REPO_ROOT / "build" / tag / "aot" / mf.name
            has_live = "live" in mf.raw
        aot_public = aot_dir / "public"
        src_public = aot_public if aot_public.is_dir() else public_dir
        shutil.copytree(src_public, assets_public)
        if has_live:
            live_js = REPO_ROOT / "src" / "live" / "aurora-live.js"
            if live_js.is_file():
                shutil.copyfile(live_js, assets_public / "aurora-live.js")
        static_pages = aot_dir / "static_pages"
        if static_pages.is_dir():
            for sp in sorted(static_pages.glob("*.html")):
                shutil.copyfile(sp, assets_public / sp.name)

    return bin_path, public_dir


def cmd_new(target: Path, template: str) -> int:
    if target.exists():
        raise SystemExit(f"error: target '{target}' already exists")
    (target / "public").mkdir(parents=True)
    if template == "static":
        (target / "public" / "index.html").write_text(
            "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<title>Aurora Static Site</title><link rel=\"stylesheet\" href=\"/styles.css\"></head>"
            "<body><main><h1>Hello from Aurora</h1><p>Zero Artha code required.</p></main></body></html>\n",
            encoding="utf-8",
        )
        (target / "public" / "styles.css").write_text(
            "body { font-family: system-ui, sans-serif; max-width: 46rem; margin: 4rem auto; padding: 0 1rem; }\n",
            encoding="utf-8",
        )
    elif template == "fullstack":
        (target / "src").mkdir()
        (target / "templates").mkdir()
        (target / "public" / "styles.css").write_text(
            "body { font-family: system-ui, sans-serif; max-width: 46rem; margin: 4rem auto; padding: 0 1rem; }\n",
            encoding="utf-8",
        )
        (target / "templates" / "home.aurora.html").write_text(
            "@param(str title)\n<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<title>{{ title }}</title><link rel=\"stylesheet\" href=\"/styles.css\"></head>"
            "<body><main><h1>{{ title }}</h1></main></body></html>\n",
            encoding="utf-8",
        )
        (target / "src" / "main.artha").write_text(
            "import aurora.web (METHOD_GET, WebConfig, WebRouter, WebServer, WebResponse, web_config_default, apply_env_overrides)\n"
            "import aurora.ui (HtmlWriter)\n"
            "import templates_gen (render_tpl_home)\n\n"
            "const int ROUTE_HOME = 1\n\n"
            "fn int main():\n"
            "    WebConfig cfg = web_config_default(\"public\")\n"
            "    apply_env_overrides(cfg)\n"
            "    WebRouter router = WebRouter.new()\n"
            "    match(router.add_route(METHOD_GET, \"/\", ROUTE_HOME)):\n"
            "        case Result.Ok(_):\n"
            "            int _ok = 0\n"
            "        case Result.Err(_):\n"
            "            return 1\n"
            "    match(WebServer.create(move cfg)):\n"
            "        case Result.Err(_):\n"
            "            return 1\n"
            "        case Result.Ok(srv):\n"
            "            WebResponse res = WebResponse.new()\n"
            "            HtmlWriter w = HtmlWriter.new()\n"
            "            loop:\n"
            "                int slot = srv.next_request(router)\n"
            "                if(slot < 0):\n"
            "                    return 0\n"
            "                w.clear()\n"
            "                render_tpl_home(w, \"Hello from Aurora\")\n"
            "                res.html(200, w.buf.as_slice())\n"
            "                srv.send_response(slot, res)\n"
            "    return 0\n",
            encoding="utf-8",
        )
    else:
        (target / "src").mkdir()
        (target / "public" / "styles.css").write_text(
            "body { font-family: system-ui, sans-serif; max-width: 46rem; margin: 4rem auto; padding: 0 1rem; }\n",
            encoding="utf-8",
        )
        (target / "src" / "main.artha").write_text(
            "import aurora.web (METHOD_GET, WebConfig, WebRouter, WebServer, WebResponse, web_config_default, apply_env_overrides)\n"
            "import aurora.ui (HtmlWriter, ui_doc_begin, ui_doc_end, ui_main_open, ui_main_close, ui_heading, ui_paragraph)\n\n"
            "const int ROUTE_HOME = 1\n\n"
            "fn int main():\n"
            "    WebConfig cfg = web_config_default(\"public\")\n"
            "    apply_env_overrides(cfg)\n"
            "    WebRouter router = WebRouter.new()\n"
            "    match(router.add_route(METHOD_GET, \"/\", ROUTE_HOME)):\n"
            "        case Result.Ok(_):\n"
            "            int _ok = 0\n"
            "        case Result.Err(_):\n"
            "            return 1\n"
            "    match(WebServer.create(move cfg)):\n"
            "        case Result.Err(_):\n"
            "            return 1\n"
            "        case Result.Ok(srv):\n"
            "            WebResponse res = WebResponse.new()\n"
            "            HtmlWriter w = HtmlWriter.new()\n"
            "            loop:\n"
            "                int slot = srv.next_request(router)\n"
            "                if(slot < 0):\n"
            "                    return 0\n"
            "                w.clear()\n"
            "                ui_doc_begin(w, \"en\", \"Aurora UI\", \"/styles.css\")\n"
            "                ui_main_open(w, \"\")\n"
            "                ui_heading(w, 1, \"\", \"Pure Artha UI\")\n"
            "                ui_paragraph(w, \"\", \"Rendered natively with zero JS.\")\n"
            "                ui_main_close(w)\n"
            "                ui_doc_end(w)\n"
            "                res.html(200, w.buf.as_slice())\n"
            "                srv.send_response(slot, res)\n"
            "    return 0\n",
            encoding="utf-8",
        )
    print(f"[aurora] created {template} project at {target}")
    return 0


def snapshot_mtimes(project_dir: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(project_dir.rglob("*")):
        if p.is_file() and p.suffix in (".artha", ".html", ".toml"):
            st = p.stat()
            h.update(f"{p}:{st.st_mtime_ns}:{st.st_size}\n".encode())
    return h.hexdigest()


def cmd_dev(project_dir: Path, port: int) -> int:
    project_dir = project_dir.resolve()
    bin_path, pub_dir = build_project(project_dir, "dev")
    env = os.environ.copy()
    env.setdefault("AURORA_HOST", "127.0.0.1")
    env["AURORA_PORT"] = str(port)
    env["AURORA_PUBLIC_DIR"] = str(pub_dir)
    env["AURORA_DEV_MODE"] = "1"
    proc = subprocess.Popen([str(bin_path)], cwd=str(project_dir), env=env)
    last_sig = snapshot_mtimes(project_dir)
    try:
        while True:
            time.sleep(0.5)
            if proc.poll() is not None:
                return proc.returncode
            sig = snapshot_mtimes(project_dir)
            if sig != last_sig:
                last_sig = sig
                print("[aurora] change detected, rebuilding...")
                try:
                    new_bin, pub_dir = build_project(project_dir, "dev")
                except SystemExit:
                    print("[aurora] rebuild failed; keeping previous server running", file=sys.stderr)
                    continue
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                env["AURORA_PUBLIC_DIR"] = str(pub_dir)
                proc = subprocess.Popen([str(new_bin)], cwd=str(project_dir), env=env)
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        return 0


# Aurora Shield (docs/ROADMAP.md Milestone 6, PROPOSED): `aurora audit`.
#
# COVERAGE: this only greps a project's own .artha sources for a fixed list
# of risky literal assignments, and flags WebConfig defaults that are unsafe
# for a release build. It does NOT do OS-level sandboxing, dependency CVE
# scanning, static taint analysis, or verify anything about code it cannot
# see (e.g. a value built from a variable instead of written as a literal).
# A clean report means "no match for these specific checks," not "secure."
_AUDIT_CHECKS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\.allow_dotfiles\s*=\s*true\b"), "allow_dotfiles = true: dotfiles under public_dir are served; verify this is intended"),
    (re.compile(r"\.trust_proxy_headers\s*=\s*true\b"), "trust_proxy_headers = true: X-Forwarded-* headers are trusted; only safe directly behind a trusted reverse proxy"),
    (re.compile(r"\.log_requests\s*=\s*true\b"), "log_requests = true: confirm access logs do not capture sensitive query/path data for this app"),
]


def audit_project(project_dir: Path, profile: str, as_json: bool = False) -> int:
    import json as _json
    from manifest import ManifestError, load_manifest
    from contracts import load_contracts, validate_templates_against_contracts
    from aot import AotError, classify_template
    from live import load_live_spec

    project_dir = project_dir.resolve()
    findings: list[dict[str, str]] = []
    warnings: list[str] = []

    def add(severity: str, category: str, message: str) -> None:
        findings.append({"severity": severity, "category": category, "message": message})

    manifest = None
    try:
        manifest = load_manifest(project_dir)
    except ManifestError as exc:
        add("high", "manifest", str(exc))

    entry_dir = project_dir / "src"
    if entry_dir.is_dir():
        sets_dev_mode_false = False
        for af in sorted(entry_dir.glob("*.artha")):
            text = af.read_text(encoding="utf-8")
            for lineno, line in enumerate(text.splitlines(), start=1):
                if re.search(r"\.dev_mode\s*=\s*false\b", line):
                    sets_dev_mode_false = True
                for pattern, message in _AUDIT_CHECKS:
                    if pattern.search(line):
                        add("medium", "web_config", f"{af.relative_to(project_dir)}:{lineno}: {message}")
        if profile == "release" and not sets_dev_mode_false:
            add(
                "high",
                "web_config",
                "no `cfg.dev_mode = false` found for a --profile=release build: "
                "WebConfig's default dev_mode is true, which weakens static-asset Cache-Control headers in production",
            )
    else:
        warnings.append(f"{project_dir} has no src/ (Model A static site): skipping Artha source checks")

    if manifest and manifest.source_path:
        # Shield [permissions] and [limits] checks
        if manifest.permissions.process:
            add("medium", "shield.permissions", "permissions.process = true enables subprocess spawning (execve/fork seccomp block disabled)")
        for rw in manifest.permissions.filesystem_write:
            norm_rw = rw.rstrip("/")
            for ro in manifest.permissions.filesystem_read:
                if norm_rw == ro.rstrip("/"):
                    add("high", "shield.permissions", f"directory '{rw}' appears in both filesystem_read and filesystem_write; avoid writable static asset roots")
            if norm_rw in (".", "/", "./public", "public"):
                add("high", "shield.permissions", f"overly broad or public filesystem_write path '{rw}'")
        for net_entry in manifest.permissions.network:
            if "*" in net_entry:
                add("high", "shield.permissions", f"wildcard network permission '{net_entry}' is overly broad")
            else:
                warnings.append(
                    f"network rule '{net_entry}': Linux Landlock ABI v4 enforces TCP ports only, NOT DNS hostnames (egress proxy required for hostname enforcement)"
                )
        if manifest.limits.request_size_bytes > 50 * 1024 * 1024:
            add("medium", "shield.limits", f"large limits.request_size ({manifest.limits.request_size_bytes} bytes) increases DoS memory risk")
        if manifest.limits.connections > 16384:
            add("medium", "shield.limits", f"very high limits.connections ({manifest.limits.connections}); verify OS ulimit -n and memory budget")

        # Contracts check (includes secret/private DTO exposure check)
        cdir = project_dir / manifest.contracts_dir
        if cdir.is_dir():
            cset, cdiags = load_contracts(cdir)
            cdiags.extend(validate_templates_against_contracts(project_dir / manifest.templates_dir, cset))
            for d in cdiags:
                add("high", "contracts", d.format().replace("\n", " "))

        # AOT staticness safety check
        tdir = project_dir / manifest.templates_dir
        if tdir.is_dir():
            explicit_static = set(manifest.aot.static_pages)
            for tf in sorted(tdir.glob("*.aurora.html")):
                if tf.name.startswith("layout"):
                    continue
                try:
                    classify_template(tf, explicit_static)
                except AotError as exc:
                    add("high", "aot", str(exc))

        # Live action CSRF & state ownership checks
        if "live" in manifest.raw:
            _, live_errs = load_live_spec(manifest.raw)
            for err in live_errs:
                add("high", "live", err)

    # Fusion desktop security checks
    if manifest and "fusion" in manifest.raw:
        for orig in manifest.fusion.allowed_origins:
            if "*" in orig or orig.startswith(("javascript:", "data:", "file:")):
                add("high", "fusion", f"unsafe fusion.allowed_origins entry '{orig}'")
        for cap in manifest.fusion.capabilities:
            low = cap.lower()
            if "*" in cap or low.startswith(("shell", "exec", "system", "eval", "process.")):
                add("high", "fusion", f"forbidden fusion capability '{cap}'")

    coverage = [
        "literal WebConfig assignments in src/*.artha",
        "aurora.toml [permissions], [limits], [aot], [live], [fusion] policy rules",
        "Aurora Contracts DTO secret-field leakage & template field validation",
        "AOT @static safety against private/request-dependent templates",
    ]
    not_covered = [
        "live host kernel Landlock/seccomp enforcement status (run native shield probe at runtime)",
        "native dependency CVE vulnerability database lookup (no offline CVE feed bundled)",
        "non-literal/dynamic Artha config, arbitrary C FFI code, and business-logic authz flaws",
        "independent human security review (required before production-ready status)",
    ]

    if as_json:
        print(_json.dumps({
            "project": str(project_dir),
            "profile": profile,
            "findings": findings,
            "warnings": warnings,
            "coverage": coverage,
            "not_covered": not_covered,
            "certified_secure": False,
        }, indent=2, sort_keys=True))
        return 1 if findings else 0

    print(f"[aurora:audit] {project_dir} ({profile})")
    if not findings:
        print("[aurora:audit] no issues found by this audit's checks (NOT a security certification)")
    else:
        for f in findings:
            print(f"[aurora:audit] [{f['severity'].upper()}] [{f['category']}] {f['message']}")
    for w in warnings:
        print(f"[aurora:audit] [NOTE] {w}")
    print(f"[aurora:audit] {len(findings)} finding(s), {len(warnings)} note(s).")
    print("[aurora:audit] Covered: " + "; ".join(coverage) + ".")
    print("[aurora:audit] NOT covered: " + "; ".join(not_covered) + ".")
    return 1 if findings else 0


def cmd_contracts(args: argparse.Namespace) -> int:
    from manifest import load_manifest
    from contracts import load_contracts, validate_templates_against_contracts, write_generated_contracts

    project_dir = args.project.resolve()
    manifest = load_manifest(project_dir)
    cset, diags = load_contracts(project_dir / manifest.contracts_dir)
    diags.extend(validate_templates_against_contracts(project_dir / manifest.templates_dir, cset))
    if diags:
        for d in diags:
            print(d.format(), file=sys.stderr)
            print("---", file=sys.stderr)
        print(f"[aurora:contracts] {len(diags)} error(s)", file=sys.stderr)
        return 1
    print(f"[aurora:contracts] OK: {len(cset.types)} type(s), {len(cset.endpoints)} endpoint(s), sha256={cset.digest()[:16]}")
    if args.action == "generate":
        out_dir = args.out.resolve() if args.out else (REPO_ROOT / "build" / "contracts" / manifest.name)
        written = write_generated_contracts(cset, out_dir, title=manifest.name)
        for p in written:
            print(f"[aurora:contracts] generated {p}")
    return 0


def cmd_aot(args: argparse.Namespace) -> int:
    from manifest import load_manifest
    from aot import AotError, run_aot_analysis

    project_dir = args.project.resolve()
    manifest = load_manifest(project_dir)
    out_dir = args.out.resolve() if args.out else (REPO_ROOT / "build" / "aot" / manifest.name)
    cache_dir = project_dir / manifest.aot.cache_dir
    t0 = time.monotonic()
    try:
        report = run_aot_analysis(
            project_dir=project_dir,
            out_dir=out_dir,
            cache_dir=cache_dir,
            minify=not args.no_minify and manifest.aot.minify_assets,
            embed_assets=args.embed_assets or manifest.aot.embed_assets,
            embed_warn_bytes=manifest.aot.embed_warn_bytes,
            explicit_static=set(manifest.aot.static_pages),
            templates_dir_name=manifest.templates_dir,
            public_dir_name=manifest.public_dir,
        )
    except AotError as exc:
        print(f"[aurora:aot] error: {exc}", file=sys.stderr)
        return 1
    report.build_duration_ms = int((time.monotonic() - t0) * 1000)
    print(report.format_text())
    return 0


def cmd_live(args: argparse.Namespace) -> int:
    from manifest import load_manifest
    from live import generate_artha_live_dispatch, load_live_spec

    project_dir = args.project.resolve()
    manifest = load_manifest(project_dir)
    spec, errs = load_live_spec(manifest.raw)
    if errs:
        for e in errs:
            print(f"[aurora:live] error: {e}", file=sys.stderr)
        return 1
    js_path = REPO_ROOT / "src" / "live" / "aurora-live.js"
    js_size = js_path.stat().st_size if js_path.is_file() else 0
    print(f"[aurora:live] OK: {len(spec.actions)} action(s), {len(spec.state_fields)} state field(s), runtime={js_size} bytes raw")
    if args.action == "generate":
        out_file = args.out.resolve() if args.out else (REPO_ROOT / "build" / "live" / manifest.name / "live_gen.artha")
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(generate_artha_live_dispatch(spec), encoding="utf-8")
        print(f"[aurora:live] generated {out_file}")
    return 0


def cmd_replay(args) -> int:
    import replay as rp
    try:
        if args.replay_cmd == "inspect":
            payload, data = rp.load_bundle(args.bundle)
            print(rp.inspect_text(payload, len(data)))
            return 0
        if args.replay_cmd == "record":
            policy = rp.Policy(
                sensitive_names=rp.sensitive_names_for_project(args.project.resolve()),
                query_allow=frozenset(x.strip().lower() for x in args.query_allow.split(",") if x.strip()),
                record_bodies=args.record_bodies,
            )
            ring = rp.Ring(args.max_records, args.max_bytes)
            manifest_name = args.project.resolve().name
            print(f"[aurora:replay] recording {args.listen} -> {args.upstream} "
                  f"({'recording' if not args.record_off else 'pass-through, recorder disabled'}); Ctrl-C writes {args.out}")
            n = rp.record_session(
                listen=args.listen, upstream=args.upstream, out=None if args.record_off else args.out,
                project_dir=args.project.resolve(), policy=policy, name=manifest_name, profile=args.profile,
                ring=ring, recording=not args.record_off, aurora_version=AURORA_VERSION,
                app_bin=args.app.resolve() if args.app else None,
            )
            print(f"[aurora:replay] wrote {args.out} with {n} record(s)" if not args.record_off else "[aurora:replay] recorder disabled; nothing written")
            return 0
        if args.replay_cmd == "run":
            import report as rpt
            import reproduce as rc
            assertions = {}
            for item in args.asserts:
                seq, _, status = item.partition("=")
                if not (seq.isdigit() and status.isdigit()):
                    raise rp.ReplayError(f"--assert expects SEQ=STATUS, got '{item}'")
                assertions[int(seq)] = int(status)
            report = rp.run_replay(
                bundle_path=args.bundle, project_dir=args.project.resolve(), profile=args.profile,
                build=lambda d, prof: build_project(d, prof), allow_build_drift=args.allow_build_drift,
                memory_limit=rp.parse_size(args.memory_limit) if args.memory_limit else None,
                cpu_limit=args.cpu_limit, max_duration_s=args.max_duration,
                expectation=args.expect, assertions=assertions or None,
            )
            payload, _ = rp.load_bundle(args.bundle)
            data = rpt.build_data(payload, report)
            if args.report_dir:
                rpt.write_report(args.report_dir, data)
            text = json.dumps(report, indent=2, sort_keys=True)
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(text + "\n", encoding="utf-8")
            print(text)
            return rp.exit_code_for(report["result"])
        if args.replay_cmd == "prepare":
            import report as rpt
            import reproduce as rc
            import envsnap
            payload, data = rp.load_bundle(args.bundle)
            cur = envsnap.snapshot(project=args.project.resolve(), app_bin=None, profile=payload["config"]["profile"],
                                   aurora_version=payload["build"]["aurora_version"], fingerprint=rp.build_fingerprint(args.project.resolve()),
                                   name=payload["build"]["name"], version=None)
            report_data = rpt.build_data(payload, None)
            html = rpt.render_html(report_data)
            rc.build_package(out_dir=args.out, bundle_path=args.bundle, bundle_bytes=data, payload=payload,
                             current_env=cur, report_html=html, timeline=None)
            print(f"[aurora:replay] reproduction package written to {args.out} (data only; nothing executed)")
            return 0
        if args.replay_cmd == "verify":
            import reproduce as rc
            res = rc.verify_package(args.package)
            print(json.dumps(res, indent=2, sort_keys=True))
            return 0 if res["ok"] else 1
    except rp.ReplayError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    return 3


def cmd_doctor(args) -> int:
    import doctor as dr
    import envsnap as es
    import supervisor as sv
    target = args.app.resolve() if args.app else None
    project, app_bin = None, None
    if target is not None and target.is_dir():
        project = target
        try:
            from manifest import load_manifest
            name = load_manifest(project).name
        except Exception as exc:  # noqa: BLE001 - reported as a finding below
            name = None
            print(f"[aurora:doctor] manifest error: {exc}", file=sys.stderr)
        if name:
            cand = REPO_ROOT / "build" / args.profile / name
            app_bin = cand if cand.is_file() else None
    elif target is not None:
        app_bin = target
    supervise_fn = None
    if args.launch:
        supervise_fn = lambda b, secs: sv.supervise([str(b)], timeout_s=secs, interval_s=0.1)  # noqa: E731
    report = dr.run_doctor(app_bin=app_bin, project=project, launch_seconds=args.launch, supervise_fn=supervise_fn)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(dr.format_text(report))
    blocking = any(i["required"] and i["status"] in (dr.REQUIRED_MISSING, dr.VERSION_MISMATCH) for i in report["items"])
    return 1 if blocking or any(f["severity"] == "ERROR" for f in report["findings"]) else 0


def main() -> int:
    cli_dir = str(Path(__file__).resolve().parent)
    if cli_dir not in sys.path:
        sys.path.insert(0, cli_dir)
    parser = argparse.ArgumentParser(prog="aurora")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build")
    p_build.add_argument("project", type=Path)
    p_build.add_argument("--profile", choices=["dev", "release"], default="dev")
    p_build.add_argument("--sanitize", action="store_true")
    p_build.add_argument("--web", action="store_true", help="Build web HTTP server target (default)")
    p_build.add_argument("--desktop", action="store_true", help="Build Linux WebKitGTK or Windows WebView2 desktop target")
    p_build.add_argument("--embed-assets", action="store_true", help="Generate deterministic C .rodata asset table")
    p_build.add_argument("--aot-report", type=Path, default=None, help="Write JSON AOT report path")
    p_build.add_argument("--no-aot", action="store_true", help="Skip AOT optimization pass")

    p_bf = sub.add_parser("build-file")
    p_bf.add_argument("file", type=Path)
    p_bf.add_argument("-o", "--output", type=Path, required=True)
    p_bf.add_argument("--opt", choices=["dev", "lean", "o2", "o3"], default="dev")
    p_bf.add_argument("--verify-ir", action="store_true")
    p_bf.add_argument("--sanitize", action="store_true")

    p_run = sub.add_parser("run")
    p_run.add_argument("project", type=Path)
    p_run.add_argument("--profile", choices=["dev", "release"], default="dev")
    p_run.add_argument("--port", type=int, default=8080)

    p_dev = sub.add_parser("dev")
    p_dev.add_argument("project", type=Path)
    p_dev.add_argument("--port", type=int, default=8080)
    p_dev.add_argument("--web", action="store_true")
    p_dev.add_argument("--desktop", action="store_true")

    p_new = sub.add_parser("new")
    p_new.add_argument("target", type=Path)
    p_new.add_argument("--template", choices=["static", "fullstack", "ui"], default="fullstack")

    p_tpl = sub.add_parser("compile-templates")
    p_tpl.add_argument("templates_dir", type=Path)
    p_tpl.add_argument("out_file", type=Path)

    p_audit = sub.add_parser("audit")
    p_audit.add_argument("project", type=Path)
    p_audit.add_argument("--profile", choices=["dev", "release"], default="release")
    p_audit.add_argument("--json", action="store_true")

    p_contracts = sub.add_parser("contracts")
    p_contracts.add_argument("action", choices=["check", "generate"])
    p_contracts.add_argument("project", type=Path)
    p_contracts.add_argument("--out", type=Path, default=None)

    p_aot = sub.add_parser("aot")
    p_aot.add_argument("project", type=Path)
    p_aot.add_argument("--out", type=Path, default=None)
    p_aot.add_argument("--embed-assets", action="store_true")
    p_aot.add_argument("--no-minify", action="store_true")

    p_live = sub.add_parser("live")
    p_live.add_argument("action", choices=["check", "generate"])
    p_live.add_argument("project", type=Path)
    p_live.add_argument("--out", type=Path, default=None)

    p_doc = sub.add_parser("doctor", help="external startup diagnostics (does not execute the app unless --launch)")
    p_doc.add_argument("--app", type=Path, default=None, help="project directory or application binary")
    p_doc.add_argument("--profile", choices=["dev", "release"], default="dev")
    p_doc.add_argument("--json", action="store_true")
    p_doc.add_argument("--launch", type=float, default=0.0, help="run the app under supervision for N seconds")

    p_replay = sub.add_parser("replay")
    rsub = p_replay.add_subparsers(dest="replay_cmd", required=True)
    p_rrec = rsub.add_parser("record")
    p_rrec.add_argument("--project", type=Path, required=True)
    p_rrec.add_argument("--listen", default="127.0.0.1:9090")
    p_rrec.add_argument("--upstream", default="127.0.0.1:8080")
    p_rrec.add_argument("--out", type=Path, default=Path("aurora-replay.aurora"))
    p_rrec.add_argument("--profile", choices=["dev", "release"], default="dev")
    p_rrec.add_argument("--max-records", type=int, default=200)
    p_rrec.add_argument("--max-bytes", type=int, default=8 * 1024 * 1024)
    p_rrec.add_argument("--query-allow", default="", help="comma-separated query names whose values may be recorded")
    p_rrec.add_argument("--record-bodies", action="store_true", help="opt in to recording JSON bodies (keys redacted)")
    p_rrec.add_argument("--record-off", action="store_true", help="pass-through proxy with the recorder disabled")
    p_rrec.add_argument("--app", type=Path, default=None, help="application binary, for the environment snapshot")
    p_rinsp = rsub.add_parser("inspect")
    p_rinsp.add_argument("bundle", type=Path)
    p_rrun = rsub.add_parser("run")
    p_rrun.add_argument("bundle", type=Path)
    p_rrun.add_argument("--project", type=Path, required=True)
    p_rrun.add_argument("--profile", choices=["dev", "release"], default="dev")
    p_rrun.add_argument("--allow-build-drift", action="store_true")
    p_rrun.add_argument("--report", type=Path, default=None)
    p_rrun.add_argument("--memory-limit", default=None, help="address-space limit, e.g. 512MiB (64MiB..64GiB)")
    p_rrun.add_argument("--cpu-limit", type=int, default=None, help="whole number of CPUs (affinity)")
    p_rrun.add_argument("--max-duration", type=float, default=600.0, help="seconds (0..3600)")
    p_rrun.add_argument("--expect", choices=["reproduce", "fixed"], default=None)
    p_rrun.add_argument("--assert", dest="asserts", action="append", default=[], metavar="SEQ=STATUS")
    p_rrun.add_argument("--report-dir", type=Path, default=None, help="write report.json and report.html here")
    p_rprep = rsub.add_parser("prepare", help="validate a bundle and write a reproduction package (no execution)")
    p_rprep.add_argument("bundle", type=Path)
    p_rprep.add_argument("--project", type=Path, required=True)
    p_rprep.add_argument("--out", type=Path, required=True)
    p_rverify = rsub.add_parser("verify", help="verify a reproduction package's file checksums")
    p_rverify.add_argument("package", type=Path)

    p_test = sub.add_parser("test")
    p_test.add_argument("--from-replay", type=Path, default=None, help="generate a regression test from a replay bundle")
    p_test.add_argument("--project", type=Path, default=None)
    p_test.add_argument("--out", type=Path, default=Path("tests/regression"))
    p_test.add_argument("--expect", choices=["reproduce", "fixed"], default="reproduce")

    args = parser.parse_args()
    if sys.platform == "win32" and args.cmd in ("build", "dev") and args.desktop:
        from windows_fusion import build
        from manifest import ManifestError
        if args.web or (args.cmd == "build" and (args.sanitize or args.embed_assets or args.aot_report)):
            parser.error("Windows desktop packages public assets only. Web, sanitizers and AOT outputs are unavailable.")
        try:
            launcher = build(args.project, getattr(args, "profile", "dev"))
            if args.cmd == "dev":
                return subprocess.run([launcher]).returncode
            return 0
        except (OSError, ValueError, ManifestError, subprocess.CalledProcessError) as exc:
            raise SystemExit(f"error: Windows desktop build failed: {exc}") from exc
    if args.cmd == "build":
        if args.desktop:
            print("[aurora:fusion] building optional Linux WebKit2GTK 4.1 desktop target (ADR-017)")
        if not args.no_aot:
            from manifest import load_manifest
            from aot import run_aot_analysis
            m = load_manifest(args.project.resolve())
            aot_out = REPO_ROOT / "build" / ("san" if args.sanitize else args.profile) / "aot" / m.name
            report = run_aot_analysis(
                project_dir=args.project.resolve(),
                out_dir=aot_out,
                cache_dir=args.project.resolve() / m.aot.cache_dir,
                minify=m.aot.minify_assets,
                embed_assets=args.embed_assets or m.aot.embed_assets,
                embed_warn_bytes=m.aot.embed_warn_bytes,
                explicit_static=set(m.aot.static_pages),
                templates_dir_name=m.templates_dir,
                public_dir_name=m.public_dir,
            )
            if args.aot_report:
                import json as _json
                args.aot_report.parent.mkdir(parents=True, exist_ok=True)
                args.aot_report.write_text(_json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(report.format_text())
        web_bin, _ = build_project(args.project, args.profile, args.sanitize)
        if args.desktop:
            build_desktop_launcher(web_bin, args.profile, args.project.resolve())
        return 0
    if args.cmd == "build-file":
        profile = "release" if args.opt in ("o2", "o3") else "dev"
        build_artha_binary(args.file, args.output, profile=profile, opt_override=args.opt,
                           verify_ir=args.verify_ir, sanitize=args.sanitize)
        return 0
    if args.cmd == "audit":
        return audit_project(args.project, args.profile, as_json=args.json)
    if args.cmd == "contracts":
        return cmd_contracts(args)
    if args.cmd == "aot":
        return cmd_aot(args)
    if args.cmd == "live":
        return cmd_live(args)
    if args.cmd == "run":
        bin_path, pub_dir = build_project(args.project, args.profile)
        env = os.environ.copy()
        env.setdefault("AURORA_HOST", "127.0.0.1")
        env["AURORA_PORT"] = str(args.port)
        env["AURORA_PUBLIC_DIR"] = str(pub_dir)
        if args.profile == "dev":
            env["AURORA_DEV_MODE"] = "1"
        return subprocess.run([str(bin_path)], cwd=str(args.project.resolve()), env=env, check=False).returncode
    if args.cmd == "dev":
        return cmd_dev(args.project, args.port)
    if args.cmd == "new":
        return cmd_new(args.target, args.template)
    if args.cmd == "compile-templates":
        n = compile_templates_dir(args.templates_dir, args.out_file)
        print(f"[aurora] compiled {n} template(s) -> {args.out_file}")
        return 0
    if args.cmd == "replay":
        return cmd_replay(args)
    if args.cmd == "doctor":
        return cmd_doctor(args)
    if args.cmd == "test":
        if args.from_replay is not None:
            import replay as rp
            if args.project is None:
                raise SystemExit("error: --from-replay requires --project")
            try:
                path = rp.generate_regression_test(bundle_path=args.from_replay, project_dir=args.project.resolve(),
                                                   out_dir=args.out, expect=args.expect,
                                                   aurora_script=Path(__file__).resolve())
            except rp.ReplayError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 3
            print(f"[aurora:replay] wrote regression test {path}")
            return 0
        return subprocess.run(["make", "test"], cwd=str(REPO_ROOT), check=False).returncode
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
