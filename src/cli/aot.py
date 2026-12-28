"""Aurora AOT — ahead-of-time optimizer, classifier, build cache, and report generator.

Status: PARTIAL (build-time analysis, template pre-rendering, asset minification,
optional C .rodata embedding, route-table & conflict/shadow checks, SHA-256 cache,
and reporting implemented in Python stdlib; full compiler comptime awaits arthac C-09/C-10/C-11).
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_ROUTE_CALL_RE = re.compile(
    r'(?:\.add_route\(\s*|must_route\(\s*[A-Za-z_][A-Za-z0-9_]*\s*,\s*)(METHOD_[A-Z]+|[A-Za-z_][A-Za-z0-9_]*)\s*,\s*"((?:[^"\\]|\\.)*)"(?:\s*,\s*([A-Za-z0-9_]+))?'
)
_PRIVATE_DYNAMIC_RE = re.compile(
    r"\b(session|auth|user|cookie|csrf|current_user|request|query|header|body|token|password|secret|env|rand|now|timestamp)\b",
    re.IGNORECASE,
)
_LIVE_ATTR_RE = re.compile(r"data-aurora-(?:action|form|target|swap|state)\s*=")
_TPL_DIRECTIVE_RE = re.compile(r"@(if|for)\(")
_TPL_INTERP_RE = re.compile(r"\{\{\{?\s*([^}]+?)\s*\}?\}\}")


class AotError(Exception):
    pass


@dataclass
class RouteEntryInfo:
    method: str
    pattern: str
    route_id: str
    shape: str
    file: str
    line: int
    classification: str  # STATIC | DYNAMIC | INTERACTIVE
    reason: str


@dataclass
class TemplateDecision:
    name: str
    classification: str  # STATIC | DYNAMIC | INTERACTIVE
    action: str          # prerendered | compiled | pruned
    reason: str
    output_bytes: int = 0
    cache_hit: bool = False


@dataclass
class AotReport:
    build_duration_ms: int = 0
    routes_compiled: int = 0
    route_conflicts: int = 0
    route_shadows: int = 0
    static_pages_generated: int = 0
    dynamic_routes_retained: int = 0
    interactive_routes: int = 0
    templates_compiled: int = 0
    templates_pruned: int = 0
    assets_optimized: int = 0
    assets_bytes_before: int = 0
    assets_bytes_after: int = 0
    embedded_assets_bytes: int = 0
    generated_code_bytes: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    warnings: list[str] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def format_text(self) -> str:
        saved = self.assets_bytes_before - self.assets_bytes_after
        pct = (saved * 100.0 / self.assets_bytes_before) if self.assets_bytes_before > 0 else 0.0
        lines = [
            f"[aurora:aot] build: {self.build_duration_ms} ms | generated code: {self.generated_code_bytes} bytes",
            f"[aurora:aot] routes: {self.routes_compiled} compiled, {self.route_conflicts} conflict(s), {self.route_shadows} shadow(s)",
            f"[aurora:aot] classification: {self.static_pages_generated} static page(s), {self.dynamic_routes_retained} dynamic, {self.interactive_routes} interactive",
            f"[aurora:aot] templates: {self.templates_compiled} compiled, {self.templates_pruned} unreachable pruned",
            f"[aurora:aot] assets: {self.assets_optimized} optimized ({self.assets_bytes_before} -> {self.assets_bytes_after} bytes, -{pct:.1f}%)",
            f"[aurora:aot] cache: {self.cache_hits} hit(s), {self.cache_misses} miss(es)",
        ]
        if self.embedded_assets_bytes:
            lines.append(f"[aurora:aot] embedded assets: {self.embedded_assets_bytes} bytes (.rodata C table)")
        for w in self.warnings:
            lines.append(f"[aurora:aot] warning: {w}")
        return "\n".join(lines)


def route_shape(pattern: str) -> str:
    """Normalizes /users/:id and /users/:name to the same conflict shape /users/:*."""
    parts = pattern.split("/")
    norm = [":*" if p.startswith(":") else p for p in parts]
    return "/".join(norm)


def analyze_routes(entry_dir: Path) -> tuple[list[RouteEntryInfo], list[str], list[str]]:
    """Extracts static literal routes, detects duplicate/equivalent-shape conflicts and shadows."""
    routes: list[RouteEntryInfo] = []
    conflicts: list[str] = []
    shadows: list[str] = []
    seen_shapes: dict[tuple[str, str], RouteEntryInfo] = {}

    if not entry_dir.is_dir():
        return routes, conflicts, shadows

    for af in sorted(entry_dir.glob("*.artha")):
        text = af.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            for m in _ROUTE_CALL_RE.finditer(line):
                method, pattern, rid = m.group(1), m.group(2), m.group(3) or "unknown"
                shape = route_shape(pattern)
                if ":" in pattern:
                    cls, reason = "DYNAMIC", "parameterized route segment requires runtime dispatch"
                elif "/api/" in pattern or method in ("METHOD_POST", "METHOD_PUT", "METHOD_PATCH", "METHOD_DELETE"):
                    cls, reason = "DYNAMIC", "API or state-changing method retained at runtime"
                else:
                    cls, reason = "DYNAMIC", "conservative default until explicitly verified @static"
                info = RouteEntryInfo(method, pattern, rid, shape, str(af), lineno, cls, reason)
                key = (method, shape)
                if key in seen_shapes:
                    prev = seen_shapes[key]
                    conflicts.append(
                        f"duplicate/conflicting route {method} \"{pattern}\" at {af}:{lineno} "
                        f"conflicts with \"{prev.pattern}\" at {prev.file}:{prev.line}"
                    )
                else:
                    seen_shapes[key] = info
                routes.append(info)

    # Shadow advisory: static route sharing segment count and prefix with param route
    by_method: dict[str, list[RouteEntryInfo]] = {}
    for r in routes:
        by_method.setdefault(r.method, []).append(r)
    for method, items in by_method.items():
        statics = [r for r in items if ":*" not in r.shape]
        params = [r for r in items if ":*" in r.shape]
        for sr in statics:
            sp = sr.shape.split("/")
            for pr in params:
                pp = pr.shape.split("/")
                if len(sp) == len(pp) and all(a == b or b == ":*" for a, b in zip(sp, pp)):
                    shadows.append(
                        f"static route {method} \"{sr.pattern}\" takes precedence over parameterized \"{pr.pattern}\" (expected Aurora precedence)"
                    )
    return routes, conflicts, shadows


def classify_template(path: Path, explicit_static: set[str] | None = None) -> tuple[str, str]:
    """Conservatively classifies an .aurora.html template as STATIC, INTERACTIVE, or DYNAMIC."""
    text = path.read_text(encoding="utf-8")
    name = path.name
    marked_static = "@static" in text or (explicit_static is not None and name in explicit_static)
    has_live = bool(_LIVE_ATTR_RE.search(text))
    has_params = "@param(" in text
    has_control = bool(_TPL_DIRECTIVE_RE.search(text))
    has_interp = any(m.group(1).strip() != "content" for m in _TPL_INTERP_RE.finditer(text))
    private_hits = sorted(set(m.group(1).lower() for m in _PRIVATE_DYNAMIC_RE.finditer(text)))

    if marked_static:
        if has_live:
            raise AotError(f"{path}: cannot mark template @static because it contains Aurora Live interactive attributes")
        if has_params or has_control or has_interp:
            raise AotError(f"{path}: cannot mark template @static because it contains dynamic parameters/expressions")
        if private_hits:
            raise AotError(
                f"{path}: refusing to pre-render @static template referencing private/request-dependent identifier(s): {', '.join(private_hits)}"
            )
        return "STATIC", "explicitly marked @static with zero params, Live attrs, or private/request references"

    if has_live:
        return "INTERACTIVE", "contains declarative data-aurora-* interactive attributes"
    if has_params or has_control or has_interp:
        return "DYNAMIC", "contains template parameters, control flow, or runtime interpolation"
    if private_hits:
        return "DYNAMIC", f"conservative fallback due to sensitive/request-like token(s): {', '.join(private_hits)}"
    return "STATIC", "pure markup with zero parameters, Live attrs, or request-dependent tokens"


def render_static_template(templates_dir: Path, path: Path) -> str:
    """Isolated deterministic build-time renderer for verified STATIC templates.

    Does not evaluate arbitrary code, read env vars, access network, or touch files
    outside templates_dir (only resolves static @layout(...) inside templates_dir).
    """
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    layout_name: str | None = None
    body_start = 0
    for idx, ln in enumerate(lines):
        st = ln.strip()
        if not st or st == "@static":
            body_start = idx + 1
            continue
        if st.startswith("@layout(") and st.endswith(")"):
            layout_name = st[8:-1].strip().strip('"').strip("'")
            if Path(layout_name).name != layout_name:
                raise AotError(f"{path}:{idx + 1}: invalid layout name '{layout_name}'")
            body_start = idx + 1
            continue
        break
    body = "".join(lines[body_start:])
    if layout_name:
        lp = templates_dir / layout_name
        if not lp.is_file():
            raise AotError(f"{path}: layout '{layout_name}' not found")
        layout_text = lp.read_text(encoding="utf-8")
        if "{{{ content }}}" not in layout_text:
            raise AotError(f"{lp}: layout missing '{{{{{{ content }}}}}}'")
        before, after = layout_text.split("{{{ content }}}", 1)
        return before + body + after
    return body


def minify_css(css: str) -> str:
    """Conservative CSS optimizer: strips /* comments */ and collapses blank lines/trailing spaces.

    Intentionally does NOT strip spaces around combinators/operators/colons to guarantee
    100% semantic equivalence for calc(), media queries, grid-template-areas, and values.
    """
    out: list[str] = []
    i = 0
    n = len(css)
    in_str: str | None = None
    while i < n:
        ch = css[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                out.append(css[i])
            elif ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and css[i + 1] == "*":
            end = css.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        out.append(ch)
        i += 1
    lines = [ln.strip() for ln in "".join(out).splitlines()]
    return "\n".join(ln for ln in lines if ln)


def minify_html(html_text: str) -> str:
    """Conservative HTML optimizer: strips non-conditional HTML comments only.

    Intentionally disables inter-tag whitespace collapsing (which alters inline spacing
    such as `<span>a</span> <span>b</span>`) and preserves `<pre>`, `<code>`, `<textarea>`,
    `<script>`, and `<style>` verbatim.
    """
    preserve_re = re.compile(
        r"(<(pre|code|textarea|script|style)\b[^>]*>.*?</\2>|<!--.*?-->)",
        re.IGNORECASE | re.DOTALL,
    )
    parts = preserve_re.split(html_text)
    out: list[str] = []
    i = 0
    while i < len(parts):
        if i % 3 == 0:
            # Strip leading/trailing indentation on lines without collapsing inline spaces.
            cleaned = "\n".join(ln.strip() for ln in parts[i].splitlines() if ln.strip())
            if parts[i].startswith((" ", "\t")) and cleaned:
                cleaned = " " + cleaned
            if parts[i].endswith((" ", "\t")) and cleaned:
                cleaned = cleaned + " "
            out.append(cleaned)
        elif i % 3 == 1:
            token = parts[i]
            if token.startswith("<!--") and not token.startswith("<!--["):
                pass
            else:
                out.append(token)
        i += 1
    return "".join(out).strip()


def find_referenced_templates(src_dir: Path, templates_dir: Path) -> set[str]:
    """Finds templates referenced by src/*.artha via render_tpl_<name> or layout links."""
    if not templates_dir.is_dir():
        return set()
    all_tpls = [f for f in sorted(templates_dir.glob("*.aurora.html")) if not f.name.startswith("layout")]
    if not src_dir.is_dir():
        return {f.name for f in all_tpls}
    src_blob = "\n".join(af.read_text(encoding="utf-8") for af in sorted(src_dir.glob("*.artha")))
    referenced: set[str] = set()
    for f in all_tpls:
        stem = re.sub(r"[^a-zA-Z0-9_]", "_", f.name.replace(".aurora.html", ""))
        if f"render_tpl_{stem}" in src_blob or f.name in src_blob:
            referenced.add(f.name)
    return referenced


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class BuildCache:
    """Deterministic SHA-256 content-addressed build cache."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = cache_dir
        self.hits = 0
        self.misses = 0

    def get(self, namespace: str, key: str) -> bytes | None:
        p = self.cache_dir / namespace / key
        if p.is_file():
            self.hits += 1
            return p.read_bytes()
        self.misses += 1
        return None

    def put(self, namespace: str, key: str, data: bytes) -> None:
        p = self.cache_dir / namespace / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def generate_embedded_assets_c(assets: list[tuple[str, str, bytes, str]], out_c: Path) -> int:
    """Emits deterministic C11 .rodata asset table for --embed-assets (zero timestamps)."""
    lines = [
        "/* GENERATED BY Aurora AOT (--embed-assets) — DO NOT EDIT. */",
        "#include <stddef.h>",
        "#include <stdint.h>",
        "",
        "typedef struct {",
        "    const char *path;",
        "    const char *content_type;",
        "    const char *etag;",
        "    const uint8_t *data;",
        "    size_t len;",
        "} AuroraEmbeddedAsset;",
        "",
    ]
    total = 0
    entries: list[str] = []
    for idx, (rel_path, mime, data, etag) in enumerate(sorted(assets, key=lambda x: x[0])):
        sym = f"aurora_asset_{idx}"
        hex_bytes = ", ".join(f"0x{b:02x}u" for b in data) if data else "0x00u"
        lines.append(f"static const uint8_t {sym}[] = {{ {hex_bytes} }};")
        esc_path = rel_path.replace("\\", "\\\\").replace('"', '\\"')
        esc_mime = mime.replace("\\", "\\\\").replace('"', '\\"')
        entries.append(
            f'    {{ "/{esc_path}", "{esc_mime}", "\\"{etag[:16]}\\"", {sym}, {len(data)}u }},'
        )
        total += len(data)
    lines.append("")
    lines.append("const AuroraEmbeddedAsset aurora_embedded_assets[] = {")
    lines.extend(entries)
    lines.append("};")
    lines.append(f"const size_t aurora_embedded_asset_count = {len(entries)}u;")
    lines.append("")
    out_c.parent.mkdir(parents=True, exist_ok=True)
    out_c.write_text("\n".join(lines), encoding="utf-8")
    return total


def optimize_assets(
    public_dir: Path,
    out_dir: Path,
    cache: BuildCache,
    minify: bool = True,
    embed_c_path: Path | None = None,
    embed_warn_bytes: int = 2 * 1024 * 1024,
) -> tuple[dict[str, Any], AotReport]:
    report = AotReport()
    manifest_assets: dict[str, dict[str, Any]] = {}
    embed_items: list[tuple[str, str, bytes, str]] = []
    out_dir.mkdir(parents=True, exist_ok=True)

    if not public_dir.is_dir():
        return {"assets": manifest_assets}, report

    for f in sorted(public_dir.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(public_dir).as_posix()
        raw = f.read_bytes()
        report.assets_bytes_before += len(raw)
        mode = "min" if minify else "raw"
        ckey = sha256_bytes(f"{mode}:{rel}:".encode() + raw)
        cached = cache.get("assets", ckey)
        if cached is not None:
            opt_bytes = cached
        else:
            if minify and f.suffix.lower() == ".css":
                opt_bytes = minify_css(raw.decode("utf-8")).encode("utf-8")
            elif minify and f.suffix.lower() in (".html", ".htm"):
                opt_bytes = minify_html(raw.decode("utf-8")).encode("utf-8")
            else:
                opt_bytes = raw
            cache.put("assets", ckey, opt_bytes)
        report.assets_bytes_after += len(opt_bytes)
        report.assets_optimized += 1
        dst = out_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(opt_bytes)
        digest = sha256_bytes(opt_bytes)
        mime, _ = mimetypes.guess_type(rel)
        mime = mime or "application/octet-stream"
        manifest_assets[f"/{rel}"] = {
            "bytes": len(opt_bytes),
            "sha256": digest,
            "etag": f'"{digest[:16]}"',
            "content_type": mime,
        }
        if embed_c_path is not None:
            embed_items.append((rel, mime, opt_bytes, digest))

    if embed_c_path is not None:
        report.embedded_assets_bytes = generate_embedded_assets_c(embed_items, embed_c_path)
        if report.embedded_assets_bytes > embed_warn_bytes:
            report.warnings.append(
                f"embedded assets total {report.embedded_assets_bytes} bytes (exceeds warning threshold {embed_warn_bytes})"
            )

    manifest = {"schema": 1, "assets": manifest_assets}
    (out_dir / "asset-manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    report.cache_hits = cache.hits
    report.cache_misses = cache.misses
    return manifest, report


def run_aot_analysis(
    project_dir: Path,
    out_dir: Path,
    cache_dir: Path,
    minify: bool = True,
    embed_assets: bool = False,
    embed_warn_bytes: int = 2 * 1024 * 1024,
    explicit_static: set[str] | None = None,
    templates_dir_name: str = "templates",
    public_dir_name: str = "public",
) -> AotReport:
    """Runs complete AOT classification, route analysis, template pruning, static pre-render, and asset optimization."""
    cache = BuildCache(cache_dir)
    src_dir = project_dir / "src"
    templates_dir = project_dir / templates_dir_name
    public_dir = project_dir / public_dir_name

    embed_c = (out_dir / "assets_embedded.c") if embed_assets else None
    _, report = optimize_assets(
        public_dir=public_dir,
        out_dir=out_dir / "public",
        cache=cache,
        minify=minify,
        embed_c_path=embed_c,
        embed_warn_bytes=embed_warn_bytes,
    )

    routes, conflicts, shadows = analyze_routes(src_dir)
    report.routes_compiled = len(routes)
    report.route_conflicts = len(conflicts)
    report.route_shadows = len(shadows)
    report.dynamic_routes_retained = sum(1 for r in routes if r.classification == "DYNAMIC")
    report.interactive_routes = sum(1 for r in routes if r.classification == "INTERACTIVE")
    for r in routes:
        report.decisions.append({
            "kind": "route",
            "name": f"{r.method} {r.pattern}",
            "classification": r.classification,
            "action": "compiled",
            "reason": r.reason,
        })
    if conflicts:
        raise AotError("; ".join(conflicts))

    # Classify templates, prune unreachable ones, and pre-render verified STATIC pages.
    if templates_dir.is_dir():
        referenced = find_referenced_templates(src_dir, templates_dir)
        static_out_dir = out_dir / "static_pages"
        for tf in sorted(templates_dir.glob("*.aurora.html")):
            if tf.name.startswith("layout"):
                continue
            cls, reason = classify_template(tf, explicit_static)
            if cls == "STATIC":
                rendered = render_static_template(templates_dir, tf)
                if minify:
                    rendered = minify_html(rendered)
                data = rendered.encode("utf-8")
                ckey = sha256_bytes(f"static:{tf.name}:".encode() + data)
                cached = cache.get("static_pages", ckey)
                if cached is None:
                    cache.put("static_pages", ckey, data)
                else:
                    data = cached
                static_out_dir.mkdir(parents=True, exist_ok=True)
                out_name = tf.name.replace(".aurora.html", ".html")
                (static_out_dir / out_name).write_bytes(data)
                report.static_pages_generated += 1
                report.decisions.append({
                    "kind": "template",
                    "name": tf.name,
                    "classification": "STATIC",
                    "action": "prerendered",
                    "reason": reason,
                    "output_bytes": len(data),
                })
            elif tf.name not in referenced:
                report.templates_pruned += 1
                report.decisions.append({
                    "kind": "template",
                    "name": tf.name,
                    "classification": cls,
                    "action": "pruned",
                    "reason": "unreferenced by src/*.artha; omitted from generated build output",
                })
            else:
                report.templates_compiled += 1
                if cls == "INTERACTIVE":
                    report.interactive_routes += 1
                report.decisions.append({
                    "kind": "template",
                    "name": tf.name,
                    "classification": cls,
                    "action": "compiled",
                    "reason": reason,
                })

    report.cache_hits = cache.hits
    report.cache_misses = cache.misses
    out_dir.mkdir(parents=True, exist_ok=True)
    report_path = out_dir / "aot-report.json"
    report_path.write_text(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report
