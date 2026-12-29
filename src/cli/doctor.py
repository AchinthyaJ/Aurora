"""Aurora Doctor (ADR-019): external startup diagnostics.

Runs without executing the application. Requirements come from `[requires]` in
aurora.toml and from the application's own DT_NEEDED list (read with readelf).
A package being present is never treated as proof that its library is usable: a
library is AVAILABLE only if it resolves and its ELF class and machine match the
application's target.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
from pathlib import Path
from typing import Any

import envsnap as es
import hostplat as hp

REQUIRED_AVAILABLE = "REQUIRED AND AVAILABLE"
REQUIRED_MISSING = "REQUIRED BUT MISSING"
VERSION_MISMATCH = "VERSION MISMATCH"
OPTIONAL_AVAILABLE = "OPTIONAL AND AVAILABLE"
OPTIONAL_MISSING = "OPTIONAL BUT MISSING"
UNVERIFIED = "UNKNOWN OR UNVERIFIED"

_KNOWN_REQUIRES = {"executables", "libraries", "pkgconfig", "architectures", "cpu_features",
                   "assets", "webview", "os_min_kernel", "os_ids"}


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", text)[:4]) or (0,)


def _item(category: str, name: str, required: bool, status: str, detail: str,
          expected: str | None = None, actual: str | None = None) -> dict[str, Any]:
    return {"category": category, "name": name, "required": required, "status": status,
            "detail": detail, "expected": expected or es.UNKNOWN, "actual": actual or es.UNKNOWN}


def _unsupported(category: str, name: str, required: bool) -> dict[str, Any]:
    # On a host without the capability, the check is UNVERIFIED: it never claims MISSING.
    return _item(category, name, required, UNVERIFIED, hp.unsupported_reason("library_resolution"))


def check_library(soname: str, machine: str | None, cache: dict[str, str], required: bool) -> dict[str, Any]:
    if not hp.supports("library_resolution"):
        return _unsupported("library", soname, required)
    resolved = es.resolve_library(soname, cache)
    if resolved is None:
        return _item("library", soname, required,
                     REQUIRED_MISSING if required else OPTIONAL_MISSING, "not found by the dynamic loader cache or system library directories")
    header = es.elf_header(resolved)
    if header is None:
        return _item("library", soname, required, UNVERIFIED, "found, but ELF header could not be read")
    arch_ok = machine is None or header["machine"] == machine
    if not arch_ok or header["class"] != "ELF64":
        return _item("library", soname, required, VERSION_MISMATCH,
                     f"ABI incompatible: library {header['class']} / {header['machine']}, application expects {machine}",
                     expected=machine, actual=header["machine"])
    return _item("library", soname, required,
                 REQUIRED_AVAILABLE if required else OPTIONAL_AVAILABLE, "resolved, ELF64 and machine type match",
                 actual=header["machine"])


def check_pkgconfig(name: str, minimum: str | None, required: bool, cache: dict[str, str], machine: str | None) -> dict[str, Any]:
    if shutil.which("pkg-config") is None:
        return _item("pkgconfig", name, required, UNVERIFIED, "pkg-config is not installed; cannot verify")
    version = es._run(["pkg-config", "--modversion", name])
    if version is None:
        return _item("pkgconfig", name, required,
                     REQUIRED_MISSING if required else OPTIONAL_MISSING, "package not found by pkg-config")
    version = version.strip()
    if not hp.supports("library_resolution"):
        return _item("pkgconfig", name, required, UNVERIFIED,
                     f"version {version} reported; library usability {hp.unsupported_reason('library_resolution')}",
                     expected=(f">= {minimum}" if minimum else None), actual=version)
    if minimum and _version_tuple(version) < _version_tuple(minimum):
        return _item("pkgconfig", name, required, VERSION_MISMATCH,
                     f"installed {version} is older than required {minimum}", expected=f">= {minimum}", actual=version)
    libs = (es._run(["pkg-config", "--libs-only-l", name]) or "").split()
    sonames = []
    for flag in libs:
        if flag.startswith("-l"):
            base = flag[2:]
            hit = next((k for k in cache if k == f"lib{base}.so" or k.startswith(f"lib{base}.so.")), None)
            if hit is None:
                return _item("pkgconfig", name, required, REQUIRED_MISSING if required else OPTIONAL_MISSING,
                             f"pkg-config reports {version} but its library lib{base} is not resolvable; "
                             "package metadata alone is not proof of a usable library",
                             expected=minimum, actual=version)
            sonames.append(hit)
    for soname in sonames:
        lib = check_library(soname, machine, cache, required)
        if lib["status"] not in (REQUIRED_AVAILABLE, OPTIONAL_AVAILABLE):
            return _item("pkgconfig", name, required, lib["status"], f"{soname}: {lib['detail']}",
                         expected=minimum, actual=version)
    return _item("pkgconfig", name, required, REQUIRED_AVAILABLE if required else OPTIONAL_AVAILABLE,
                 f"version {version}; libraries resolved and ABI-compatible",
                 expected=(f">= {minimum}" if minimum else None), actual=version)


def load_requires(project: Path | None) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Reads [requires] and [requires.optional] from aurora.toml. Invalid config becomes a finding."""
    findings: list[dict[str, str]] = []
    if project is None:
        return {}, findings
    path = project / "aurora.toml"
    if not path.is_file():
        return {}, findings
    import tomllib
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        findings.append({"severity": "ERROR", "category": "configuration", "message": f"invalid aurora.toml: {exc}"})
        return {}, findings
    req = raw.get("requires", {})
    if not isinstance(req, dict):
        findings.append({"severity": "ERROR", "category": "configuration", "message": "[requires] must be a table"})
        return {}, findings
    unknown = set(req) - _KNOWN_REQUIRES - {"optional"}
    for k in sorted(unknown):
        findings.append({"severity": "WARNING", "category": "configuration", "message": f"unknown [requires] key '{k}' ignored"})
    return req, findings


def run_doctor(*, app_bin: Path | None, project: Path | None, launch_seconds: float = 0.0,
               supervise_fn=None) -> dict[str, Any]:
    req, findings = load_requires(project)
    machine = es.elf_header(app_bin).get("machine") if app_bin and app_bin.is_file() and es.elf_header(app_bin) else None
    cache = es.ld_cache()
    items: list[dict[str, Any]] = []

    # Host capabilities for the diagnostic itself.
    for tool in ("readelf", "ldconfig", "pkg-config"):
        ok = shutil.which(tool) is not None
        if tool != "pkg-config" and not hp.supports("elf_static_check"):
            # readelf/ldconfig are not used on this host, so their absence blocks nothing.
            items.append(_item("tool", tool, False, REQUIRED_AVAILABLE if ok else UNVERIFIED,
                               "available" if ok else hp.unsupported_reason("elf_static_check"),
                               actual="present" if ok else "absent"))
            continue
        items.append(_item("tool", tool, True, REQUIRED_AVAILABLE if ok else REQUIRED_MISSING,
                           "available" if ok else "needed to verify dependencies", actual="present" if ok else "absent"))

    if app_bin is not None:
        if not app_bin.is_file():
            findings.append({"severity": "ERROR", "category": "application",
                             "message": f"application binary not found: {app_bin} (build it first)"})
        else:
            fmt = hp.detect_format(app_bin)
            if fmt != "elf":
                # Mach-O and PE are recognised but not statically checked yet; nothing is executed.
                if hp.supports("elf_static_check"):
                    findings.append({"severity": "ERROR", "category": "application",
                                     "message": f"not an ELF executable (format: {fmt}); static dependency check applies to ELF only"})
                else:
                    items.append(_item("application", app_bin.name, False, UNVERIFIED,
                                       f"format {fmt}: static dependency check not implemented for this host "
                                       f"({hp.HOST}); {hp.unsupported_reason('elf_static_check')}"))
            elif not hp.supports("elf_static_check"):
                items.append(_item("application", app_bin.name, False, UNVERIFIED,
                                   f"ELF binary, but {hp.unsupported_reason('elf_static_check')}"))
            else:
                needed = es.needed_libraries(app_bin)
                if needed is None:
                    findings.append({"severity": "ERROR", "category": "application", "message": "readelf could not read the binary's ELF dependency table"})
                else:
                    for soname in needed:
                        items.append(check_library(soname, machine, cache, True))

    for name in req.get("executables", []):
        ok = shutil.which(name) is not None
        items.append(_item("executable", name, True, REQUIRED_AVAILABLE if ok else REQUIRED_MISSING,
                           "on PATH" if ok else "not on PATH"))
    for soname in req.get("libraries", []):
        items.append(check_library(soname, machine, cache, True))
    for entry in req.get("pkgconfig", []):
        items.append(check_pkgconfig(entry["name"], entry.get("min"), True, cache, machine) if isinstance(entry, dict)
                     else _item("pkgconfig", str(entry), True, UNVERIFIED, "entry must be a table with name/min"))
    if isinstance(req.get("webview"), str):
        items.append(check_pkgconfig(req["webview"], None, True, cache, machine))

    archs = req.get("architectures")
    if archs:
        ok = platform.machine() in archs
        items.append(_item("architecture", platform.machine(), True,
                           REQUIRED_AVAILABLE if ok else REQUIRED_MISSING,
                           "supported" if ok else f"unsupported; application supports {', '.join(archs)}",
                           expected=", ".join(archs), actual=platform.machine()))
    kmin = req.get("os_min_kernel")
    if isinstance(kmin, str):
        cur = es.os_info()["kernel_version_tuple"]
        ok = cur is not None and tuple(cur) >= _version_tuple(kmin)
        items.append(_item("operating_system", "kernel", True,
                           REQUIRED_AVAILABLE if ok else VERSION_MISMATCH,
                           "kernel is new enough" if ok else "kernel is older than required",
                           expected=f">= {kmin}", actual=platform.release()))
    cpu = es.cpu_info()
    for feat in req.get("cpu_features", []):
        flags = cpu["features"]
        if flags == es.UNKNOWN:
            items.append(_item("cpu_feature", feat, True, UNVERIFIED, "CPU flags not observable"))
        else:
            ok = bool(flags.get(feat))
            items.append(_item("cpu_feature", feat, True, REQUIRED_AVAILABLE if ok else REQUIRED_MISSING,
                               "present" if ok else "missing from CPU flags"))
    if project is not None:
        for rel in req.get("assets", []):
            target = (project / rel).resolve()
            inside = str(target).startswith(str(project.resolve()) + os.sep)
            if not inside:
                items.append(_item("asset", rel, True, REQUIRED_MISSING, "path escapes the project directory (refused)"))
            else:
                ok = target.is_file()
                items.append(_item("asset", rel, True, REQUIRED_AVAILABLE if ok else REQUIRED_MISSING,
                                   "present" if ok else "missing"))
    opt = req.get("optional", {}) if isinstance(req.get("optional", {}), dict) else {}
    for name in opt.get("executables", []):
        ok = shutil.which(name) is not None
        items.append(_item("executable", name, False, OPTIONAL_AVAILABLE if ok else OPTIONAL_MISSING,
                           "on PATH" if ok else "not on PATH"))
    for soname in opt.get("libraries", []):
        items.append(check_library(soname, machine, cache, False))
    for entry in opt.get("pkgconfig", []):
        if isinstance(entry, dict):
            items.append(check_pkgconfig(entry["name"], entry.get("min"), False, cache, machine))

    launched = None
    if launch_seconds > 0 and app_bin is not None and app_bin.is_file() and supervise_fn is not None:
        launched = supervise_fn(app_bin, launch_seconds)
        for ev in launched["events"]:
            if ev["status"] in ("FAILED", "TIMED_OUT", "INTERRUPTED"):
                findings.append({"severity": "ERROR", "category": "startup",
                                 "message": f"application {ev['status'].lower().replace('_', ' ')}: {ev['detail']}"
                                            f" ({'confirmed' if ev['confirmed'] else 'suspected'})"})

    blocking = [i for i in items if i["required"] and i["status"] in (REQUIRED_MISSING, VERSION_MISMATCH)]
    return {
        "schema": 1,
        "summary": "blocking problems found" if blocking or any(f["severity"] == "ERROR" for f in findings) else "no blocking problems found",
        "items": items,
        "findings": findings,
        "launch": launched,
        "statuses_used": [REQUIRED_AVAILABLE, REQUIRED_MISSING, VERSION_MISMATCH, OPTIONAL_AVAILABLE,
                          OPTIONAL_MISSING, UNVERIFIED],
    }


def format_text(report: dict[str, Any]) -> str:
    lines = [f"aurora doctor: {report['summary']}", ""]
    width = max([len(i["name"]) for i in report["items"]] + [10])
    for i in report["items"]:
        lines.append(f"  [{i['status']:<24}] {i['category']:<16} {i['name']:<{width}}  {i['detail']}")
    if report["findings"]:
        lines.append("")
        lines.append("findings:")
        for f in report["findings"]:
            lines.append(f"  {f['severity']}: [{f['category']}] {f['message']}")
    return "\n".join(lines)
