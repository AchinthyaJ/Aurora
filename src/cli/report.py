"""Standalone Replay report (ADR-019 §5): report.html and report.json.

Every recorded or user-controlled string is escaped. The HTML has no scripts, no
external resources and a Content-Security-Policy that forbids both by default.
"""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

import reproduce as rc

UNKNOWN = "UNKNOWN"
LIMITATIONS = [
    "Replay is sequential and HTTP-only; concurrency and external services are not reproduced.",
    "Bodies are excluded by default; responses are compared on status and content type.",
    "The runner's clock is not controlled; time-dependent behaviour can diverge.",
    "CPU affinity restricts cores; it does not simulate a different processor, and fractional CPU quotas are refused.",
    "Memory limits are enforced as an address-space limit; this is not identical to physical RAM pressure.",
    "A sampled memory trend is not a confirmed leak; only the supervisor's own samples are used.",
    "Native IPC and desktop (Fusion) events are not recorded in this version (ADR-019 scope).",
    "Checksums detect corruption only; they do not establish who produced a bundle.",
]


def _short(v: Any) -> Any:
    if isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v):
        return v[:16] + "..."
    return v


def build_data(payload: dict[str, Any], replay: dict[str, Any] | None) -> dict[str, Any]:
    env = payload.get("environment")
    app = (env or {}).get("application", {})
    deps_block = (env or {}).get("dependencies", {})
    hw = (env or {}).get("hardware", {})
    libs = deps_block.get("libraries") if isinstance(deps_block.get("libraries"), list) else []
    unknown: list[str] = []

    def walk_unknown(node: Any, path: str) -> None:
        if node == UNKNOWN:
            unknown.append(path)
        elif isinstance(node, dict):
            for k, v in node.items():
                walk_unknown(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk_unknown(v, f"{path}[{i}]")

    if env:
        walk_unknown(env, "environment")

    failing = [r for r in payload["records"] if r["response"]["status"] >= 500]
    timeline = (replay or {}).get("timeline") or {"events": [], "samples": [], "trend": {}}
    events = timeline.get("events", [])
    problems = [e for e in events if e["status"] in ("FAILED", "TIMED_OUT", "INTERRUPTED")]
    completed = [e for e in events if e["status"] == "COMPLETED"][-5:]
    comparison = (replay or {}).get("environment_comparison") or []

    if replay is None:
        summary = "No replay was run. This report describes the recorded bundle only."
    elif replay.get("verdict"):
        summary = f"{replay['verdict']['verdict']}: {replay['verdict']['reason']}."
    else:
        summary = f"Replay result: {replay['result']}."
    if problems:
        summary += " The application process ended with: " + "; ".join(
            f"{e['status'].lower().replace('_', ' ')} ({e['detail']}, {'confirmed' if e['confirmed'] else 'suspected'})"
            for e in problems[:3]) + "."

    return {
        "schema": 1,
        "1_identity": {
            "name": payload["build"]["name"],
            "build_fingerprint": payload["build"]["fingerprint"],
            "git_revision": app.get("git_revision", UNKNOWN),
            "aurora_version": payload["build"]["aurora_version"],
            "arthac": app.get("arthac", UNKNOWN),
            "profile": payload["config"]["profile"],
            "optimization_flag": app.get("optimization_flag", UNKNOWN),
            "target": app.get("target", UNKNOWN),
        },
        "2_failure_summary": {
            "summary": summary,
            "failing_records": [{"seq": r["seq"], "method": r["method"], "path": r["path"],
                                 "status": r["response"]["status"]} for r in failing],
            "result": (replay or {}).get("result", "NOT RUN"),
            "verdict": (replay or {}).get("verdict"),
        },
        "3_dependencies": {
            "libraries": [{"soname": x["soname"], "resolved": x["resolved"], "sha256": _short(x["sha256"]),
                           "provenance": x["provenance"], "location": x["location"]} for x in libs],
            "comparison": [c for c in comparison if c["condition"].startswith("library")],
        },
        "4_hardware_and_os": {
            "os": hw.get("os", UNKNOWN),
            "cpu": hw.get("cpu", UNKNOWN),
            "memory": hw.get("memory", UNKNOWN),
            "gpu": hw.get("gpu", UNKNOWN),
            "power_thermal": hw.get("power_thermal", UNKNOWN),
        },
        "5_resource_timeline": {
            "samples": len(timeline.get("samples", [])),
            "dropped_samples": timeline.get("dropped_samples", 0),
            "trend": timeline.get("trend", {}),
            "last_samples": timeline.get("samples", [])[-5:],
        },
        "6_last_completed_operations": completed,
        "7_interrupted_or_failed_operations": problems,
        "8_reproduction_instructions": [
            "aurora replay inspect <bundle>            # review contents and redaction before sharing",
            "aurora replay prepare <bundle> --project <app> --out <package>   # data only",
            "aurora replay run <bundle> --project <app> [--memory-limit 512MiB] [--cpu-limit 1] [--expect reproduce|fixed]",
        ],
        "9_environment_differences": comparison,
        "10_redaction_report": payload["redaction"],
        "11_limitations_and_unknowns": {"limitations": LIMITATIONS, "unknown_fields": unknown},
    }


_CSS = """body{font-family:system-ui,sans-serif;margin:2rem;max-width:1000px;color:#1b1b1b}
h1{font-size:1.5rem}h2{font-size:1.1rem;border-bottom:1px solid #ccc;padding-bottom:.2rem;margin-top:1.6rem}
table{border-collapse:collapse;width:100%;font-size:.9rem}td,th{border:1px solid #ddd;padding:.3rem .5rem;vertical-align:top;text-align:left}
code,pre{font-family:ui-monospace,monospace;font-size:.85rem;white-space:pre-wrap;word-break:break-word}
.muted{color:#666}"""


def _e(v: Any) -> str:
    return html.escape(json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else str(v), quote=True)


def _table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "<p class='muted'>none</p>"
    cols = list(rows[0].keys())
    head = "".join(f"<th>{_e(c)}</th>" for c in cols)
    body = "".join("<tr>" + "".join(f"<td>{_e(r.get(c))}</td>" for c in cols) + "</tr>" for r in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


def render_html(d: dict[str, Any]) -> str:
    def sec(key: str, title: str, inner: str) -> str:
        return f"<h2>{_e(title)}</h2>{inner}"

    ident = d["1_identity"]
    fail = d["2_failure_summary"]
    parts = [
        sec("", "1. Application identity", _table([{"field": k, "value": v} for k, v in ident.items()])),
        sec("", "2. Failure summary", f"<p>{_e(fail['summary'])}</p>" + _table(fail["failing_records"])),
        sec("", "3. Dependencies", _table(d["3_dependencies"]["libraries"]) + "<h3>Expected vs reproduction</h3>"
            + _table(d["3_dependencies"]["comparison"])),
        sec("", "4. Hardware and operating environment", _table([{"field": k, "value": v} for k, v in d["4_hardware_and_os"].items()])),
        sec("", "5. Resource timeline", f"<p>samples: {_e(d['5_resource_timeline']['samples'])}, dropped: "
            f"{_e(d['5_resource_timeline']['dropped_samples'])}</p><p>memory trend: {_e(d['5_resource_timeline']['trend'].get('status', 'n/a'))}</p>"
            + _table(d["5_resource_timeline"]["last_samples"])),
        sec("", "6. Last completed operations", _table(d["6_last_completed_operations"])),
        sec("", "7. Interrupted or failed operations", _table(d["7_interrupted_or_failed_operations"])),
        sec("", "8. Reproduction instructions", "<pre>" + _e("\n".join(d["8_reproduction_instructions"])) + "</pre>"),
        sec("", "9. Differences between recorded and reproduction environments", _table(d["9_environment_differences"])),
        sec("", "10. Redaction report", "<pre>" + _e(json.dumps(d["10_redaction_report"], indent=2, sort_keys=True)) + "</pre>"),
        sec("", "11. Limitations and unavailable measurements",
            "<ul>" + "".join(f"<li>{_e(x)}</li>" for x in d["11_limitations_and_unknowns"]["limitations"]) + "</ul>"
            + "<p>Unavailable (UNKNOWN) fields:</p><pre>" + _e("\n".join(d["11_limitations_and_unknowns"]["unknown_fields"]) or "none") + "</pre>"),
    ]
    csp = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
            f"<meta http-equiv='Content-Security-Policy' content=\"{html.escape(csp)}\">"
            f"<title>Replay report: {_e(ident['name'])}</title><style>{_CSS}</style></head><body>"
            f"<h1>Replay report: {_e(ident['name'])}</h1><p class='muted'>Generated offline. No scripts or external resources.</p>"
            + "".join(parts) + "</body></html>\n")


def write_report(out_dir: Path, d: dict[str, Any]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(d, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out_dir / "report.html").write_text(render_html(d), encoding="utf-8")
