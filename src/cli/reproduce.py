"""Reproduction classification, regression verdicts and reproduction packages (ADR-019/020).

Classifications (per condition):
  EXACT MATCH, COMPATIBLE SUBSTITUTE, MISMATCH, UNAVAILABLE, NOT REPRODUCIBLE, RECONSTRUCTED

Verdicts (per replay):
  FAILURE REPRODUCED, EXPECTED BEHAVIOUR VERIFIED, DIVERGED, INCONCLUSIVE

A package is data plus an inspectable plan. Nothing in a package is executed by `prepare`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

EXACT = "EXACT MATCH"
SUBSTITUTE = "COMPATIBLE SUBSTITUTE"
MISMATCH = "MISMATCH"
UNAVAILABLE = "UNAVAILABLE"
NOT_REPRODUCIBLE = "NOT REPRODUCIBLE"
RECONSTRUCTED = "RECONSTRUCTED"

FAILURE_REPRODUCED = "FAILURE REPRODUCED"
EXPECTED_VERIFIED = "EXPECTED BEHAVIOUR VERIFIED"
DIVERGED = "DIVERGED"
INCONCLUSIVE = "INCONCLUSIVE"


def _cond(name: str, recorded: Any, current: Any, classification: str, note: str = "") -> dict[str, Any]:
    return {"condition": name, "recorded": recorded, "reproduction": current,
            "classification": classification, "note": note}


def _eq(name: str, recorded: Any, current: Any) -> dict[str, Any]:
    if recorded in (None, "UNKNOWN"):
        return _cond(name, recorded, current, UNAVAILABLE, "not recorded")
    if current in (None, "UNKNOWN"):
        return _cond(name, recorded, current, UNAVAILABLE, "not observable here")
    return _cond(name, recorded, current, EXACT if recorded == current else MISMATCH)


def compare_environments(recorded: dict[str, Any] | None, current: dict[str, Any],
                         memory_limit_bytes: int | None = None, cpu_limit: int | None = None) -> list[dict[str, Any]]:
    """Compares a recorded environment snapshot with the reproduction environment."""
    if recorded is None:
        return [_cond("environment", None, "present", UNAVAILABLE, "bundle has no environment snapshot")]
    out: list[dict[str, Any]] = []
    ra, ca = recorded.get("application", {}), current.get("application", {})
    out.append(_eq("application revision (git)", ra.get("git_revision"), ca.get("git_revision")))
    out.append(_eq("build fingerprint", ra.get("build_fingerprint"), ca.get("build_fingerprint")))
    out.append(_eq("Aurora version", ra.get("aurora_version"), ca.get("aurora_version")))
    out.append(_eq("arthac version", ra.get("arthac"), ca.get("arthac")))
    out.append(_eq("compilation profile", ra.get("profile"), ca.get("profile")))
    out.append(_eq("optimization flag", ra.get("optimization_flag"), ca.get("optimization_flag")))
    out.append(_eq("target architecture", (ra.get("target") or {}).get("architecture"),
                   (ca.get("target") or {}).get("architecture")))

    rdeps = recorded.get("dependencies", {}).get("libraries")
    cdeps = current.get("dependencies", {}).get("libraries")
    if isinstance(rdeps, list):
        cur = {x["soname"]: x for x in cdeps} if isinstance(cdeps, list) else {}
        for lib in rdeps:
            name = f"library {lib['soname']}"
            now = cur.get(lib["soname"])
            if now is None or not now.get("resolved"):
                out.append(_cond(name, lib.get("sha256"), None, UNAVAILABLE if lib.get("resolved") is False else MISMATCH,
                                 "not resolvable in the reproduction environment"))
            elif lib.get("sha256") in (None, "UNKNOWN") or now.get("sha256") in (None, "UNKNOWN"):
                out.append(_cond(name, lib.get("sha256"), now.get("sha256"), UNAVAILABLE, "checksum not observable"))
            else:
                out.append(_cond(name, lib["sha256"][:16], now["sha256"][:16],
                                 EXACT if lib["sha256"] == now["sha256"] else MISMATCH,
                                 "" if lib["sha256"] == now["sha256"] else "same soname, different file"))
    else:
        out.append(_cond("library dependencies", None, None, UNAVAILABLE, "not recorded"))

    rh, ch = recorded.get("hardware", {}), current.get("hardware", {})
    rcpu, ccpu = rh.get("cpu", {}), ch.get("cpu", {})
    if rcpu.get("model") in (None, "UNKNOWN") or ccpu.get("model") in (None, "UNKNOWN"):
        out.append(_cond("CPU model", rcpu.get("model"), ccpu.get("model"), UNAVAILABLE, "not observable"))
    elif rcpu["model"] == ccpu["model"]:
        out.append(_cond("CPU model", rcpu["model"], ccpu["model"], EXACT))
    else:
        out.append(_cond("CPU performance", rcpu["model"], ccpu["model"], NOT_REPRODUCIBLE,
                         "different CPU model; a CPU quota or affinity limit cannot simulate another processor"))
    out.append(_eq("CPU instruction set", rcpu.get("features"), ccpu.get("features")))
    out.append(_eq("kernel", rh.get("os", {}).get("kernel"), ch.get("os", {}).get("kernel")))
    out.append(_eq("operating system", rh.get("os", {}).get("id"), ch.get("os", {}).get("id")))

    rmem = rh.get("memory", {}).get("total_bytes")
    cmem = ch.get("memory", {}).get("total_bytes")
    if memory_limit_bytes is not None:
        out.append(_cond("memory limit", rmem, memory_limit_bytes, RECONSTRUCTED,
                         "address-space limit applied and verified by the runner"))
    elif rmem in (None, "UNKNOWN") or cmem in (None, "UNKNOWN"):
        out.append(_cond("memory", rmem, cmem, UNAVAILABLE, "not observable"))
    elif rmem == cmem:
        out.append(_cond("memory", rmem, cmem, EXACT))
    else:
        out.append(_cond("memory", rmem, cmem, NOT_REPRODUCIBLE,
                         "total memory differs; use --memory-limit to reconstruct a budget"))
    if cpu_limit is not None:
        out.append(_cond("CPU availability", rcpu.get("logical_cpus"), cpu_limit, RECONSTRUCTED,
                         "CPU affinity restricted and verified; this does not simulate a different processor"))
    rg = rh.get("gpu", {}).get("devices")
    cg = ch.get("gpu", {}).get("devices")
    if rg in (None, "UNKNOWN") or cg in (None, "UNKNOWN"):
        out.append(_cond("GPU", rg, cg, UNAVAILABLE, "not observable"))
    else:
        out.append(_cond("GPU", rg, cg, EXACT if rg == cg else NOT_REPRODUCIBLE,
                         "" if rg == cg else "different GPU devices"))
    return out


def verdict(records: list[dict[str, Any]], expectation: str, assertions: dict[int, int] | None = None) -> dict[str, Any]:
    """Maps replay records to a regression verdict. `fixed` requires explicit assertions."""
    if expectation not in ("reproduce", "fixed"):
        raise ValueError("expectation must be 'reproduce' or 'fixed'")
    by_seq = {r["seq"]: r for r in records}
    if expectation == "reproduce":
        failing = [r for r in records if r["expected"]["status"] >= 500]
        if any(r["result"] == DIVERGED for r in records):
            return {"verdict": DIVERGED, "reason": "replay differs from the recorded failure"}
        if any(r["result"] == INCONCLUSIVE for r in records):
            return {"verdict": INCONCLUSIVE, "reason": "replay inputs were incomplete"}
        if not failing:
            return {"verdict": INCONCLUSIVE, "reason": "recording contains no server failure (5xx) to reproduce"}
        return {"verdict": FAILURE_REPRODUCED, "reason": f"{len(failing)} recorded 5xx response(s) reproduced"}

    if not assertions:
        raise ValueError("expectation 'fixed' requires explicit assertions (--assert SEQ=STATUS)")
    missing = [s for s in assertions if s not in by_seq]
    if missing:
        raise ValueError(f"assertion refers to unknown record seq {missing}")
    failed = [s for s, want in assertions.items() if by_seq[s]["observed"].get("status") != want]
    if failed:
        return {"verdict": DIVERGED, "reason": f"explicit assertion(s) failed for seq {failed}"}
    others = [r for r in records if r["seq"] not in assertions]
    if any(r["result"] == DIVERGED for r in others):
        return {"verdict": DIVERGED, "reason": "asserted behaviour holds, but another recorded response changed (possible regression)"}
    if any(r["result"] == INCONCLUSIVE for r in others):
        return {"verdict": INCONCLUSIVE, "reason": "asserted behaviour holds; other records were incomplete"}
    return {"verdict": EXPECTED_VERIFIED, "reason": f"{len(assertions)} explicit assertion(s) passed; all other records matched"}


def build_package(*, out_dir: Path, bundle_path: Path, bundle_bytes: bytes, payload: dict[str, Any],
                  current_env: dict[str, Any], report_html: str, timeline: dict[str, Any] | None) -> Path:
    """Writes a reproduction package. Only data files; nothing is executed or installed."""
    import envsnap

    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError(f"package directory is not empty: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    recorded = payload.get("environment")
    requirements = []
    if recorded and isinstance(recorded.get("dependencies", {}).get("libraries"), list):
        for lib in recorded["dependencies"]["libraries"]:
            requirements.append({"kind": "library", "name": lib["soname"], "required": True,
                                 "expected_sha256": lib["sha256"], "provenance": lib["provenance"]})
    lock = envsnap.lock_manifest(recorded or {"application": {}, "dependencies": {}}, requirements)
    comparison = compare_environments(recorded, current_env)
    files: dict[str, bytes] = {
        "bundle.aurora": bundle_bytes,
        "dependencies.lock": (json.dumps(lock, indent=2, sort_keys=True) + "\n").encode(),
        "environment.json": (json.dumps(recorded or {}, indent=2, sort_keys=True) + "\n").encode(),
        "events.json": (json.dumps((timeline or {}).get("events", []), indent=2, sort_keys=True) + "\n").encode(),
        "comparison.json": (json.dumps(comparison, indent=2, sort_keys=True) + "\n").encode(),
        "report.html": report_html.encode("utf-8"),
        "reproduce.plan.json": (json.dumps({
            "schema": 1,
            "bundle_sha256": hashlib.sha256(bundle_bytes).hexdigest(),
            "records": [{"seq": r["seq"], "method": r["method"], "path": r["path"],
                         "expected_status": r["response"]["status"], "complete": r["complete"]}
                        for r in payload["records"]],
            "note": "Replay is sequential and HTTP-only. reproduce.artha generation is deferred (ADR-020).",
        }, indent=2, sort_keys=True) + "\n").encode(),
    }
    for name, data in files.items():
        (out_dir / name).write_bytes(data)
    manifest = {
        "schema": 1,
        "files": {n: hashlib.sha256(d).hexdigest() for n, d in sorted(files.items())},
        "integrity": "SHA-256 detects corruption only; it does not establish authenticity",
        "executable_content": False,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return out_dir


def verify_package(pkg: Path) -> dict[str, Any]:
    manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
    bad = []
    for name, digest in manifest["files"].items():
        p = pkg / name
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != digest:
            bad.append(name)
    extra = sorted(x.name for x in pkg.iterdir() if x.name != "manifest.json" and x.name not in manifest["files"])
    return {"ok": not bad and not extra, "mismatched": bad, "unexpected": extra}

