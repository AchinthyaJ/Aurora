"""Environment and dependency snapshots for Aurora Replay Phase 2 (ADR-019).

Principles:
  * Read-only. Never executes the application binary; dependency data comes from
    `readelf` (static ELF reading) and `ldconfig -p` (cache listing).
  * Allowlisted fields only. No usernames, hostnames, serial numbers, MAC addresses,
    machine IDs, private directory paths or environment variables are collected.
  * Anything that cannot be observed is recorded as UNKNOWN, never invented.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import hostplat as hp

UNKNOWN = "UNKNOWN"
TRIPLE = "x86_64-unknown-linux-gnu"
OPT_FLAGS = {"dev": "--opt=dev", "release": "--opt=o3"}
RELEVANT_CPU_FLAGS = ("sse2", "sse4_1", "sse4_2", "avx", "avx2", "avx512f", "fma", "popcnt", "aes", "bmi2")
SYSTEM_LIB_PREFIXES = ("/usr/", "/lib", "/opt/")
MAX_HASH_BYTES = 512 * 1024 * 1024

_ELF_MACHINE = {"Advanced Micro Devices X86-64": "x86_64", "AArch64": "aarch64", "Intel 80386": "i386"}


def _read(path: str | Path, limit: int = 1 << 20) -> str | None:
    # /proc and /sys exist only where the host supports procfs sampling; elsewhere the value is UNKNOWN.
    if str(path).startswith(("/proc", "/sys")) and not hp.supports("procfs_sampling"):
        return None
    try:
        with open(path, "rb") as fh:
            return fh.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return None


def _run(argv: list[str], timeout: float = 5.0) -> str | None:
    exe = shutil.which(argv[0])
    if exe is None:
        return None
    try:
        r = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def _own_cgroup_dir() -> Path | None:
    raw = _read("/proc/self/cgroup")
    if not raw:
        return None
    for line in raw.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0":
            rel = parts[2].lstrip("/")
            return Path("/sys/fs/cgroup") / rel
    return None


def _value_or_unknown(v: Any) -> Any:
    return UNKNOWN if v is None else v


# --- operating system, kernel, CPU, memory -------------------------------------

def os_info() -> dict[str, Any]:
    raw = _read("/etc/os-release") or ""
    fields: dict[str, str] = {}
    for line in raw.splitlines():
        if "=" in line and not line.startswith("#"):
            k, _, v = line.partition("=")
            fields[k.strip()] = v.strip().strip('"')
    return {
        "id": _value_or_unknown(fields.get("ID")),
        "version_id": _value_or_unknown(fields.get("VERSION_ID")),
        "kernel": platform.release(),
        "kernel_version_tuple": _kernel_tuple(platform.release()),
    }


def _kernel_tuple(release: str) -> list[int] | None:
    m = re.match(r"(\d+)\.(\d+)(?:\.(\d+))?", release)
    return [int(g or 0) for g in m.groups()] if m else None


def cpu_info() -> dict[str, Any]:
    text = _read("/proc/cpuinfo") or ""  # UNKNOWN model/flags on hosts without procfs
    model = None
    flags: set[str] = set()
    for line in text.splitlines():
        if model is None and line.startswith("model name"):
            model = line.partition(":")[2].strip()
        if not flags and line.startswith("flags"):
            flags = set(line.partition(":")[2].split())
    cpu0 = Path("/sys/devices/system/cpu/cpu0/cpufreq")
    freq = _read(cpu0 / "scaling_cur_freq")
    gov = _read(cpu0 / "scaling_governor")
    cg = _own_cgroup_dir()
    quota = _read(cg / "cpu.max") if cg else None
    return {
        "model": _value_or_unknown(model),
        "architecture": platform.machine(),
        "logical_cpus": os.cpu_count() or UNKNOWN,
        "affinity_cpus": (len(hp.cpu_affinity()) if isinstance(hp.cpu_affinity(), list) else UNKNOWN),
        "features": {f: (f in flags) for f in RELEVANT_CPU_FLAGS} if flags else UNKNOWN,
        "frequency_mhz": round(int(freq.strip()) / 1000) if freq and freq.strip().isdigit() else UNKNOWN,
        "governor": _value_or_unknown(gov.strip() if gov else None),
        "cgroup_cpu_max": quota.strip() if quota else UNKNOWN,
    }


def memory_info() -> dict[str, Any]:
    text = _read("/proc/meminfo") or ""
    vals: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0].rstrip(":") in ("MemTotal", "MemAvailable") and parts[1].isdigit():
            vals[parts[0].rstrip(":")] = int(parts[1]) * 1024
    soft = hp.address_space_limit()
    cg = _own_cgroup_dir()
    mem_max = _read(cg / "memory.max") if cg else None
    pressure = _read("/proc/pressure/memory")
    some = None
    if pressure:
        m = re.search(r"some avg10=([0-9.]+)", pressure)
        some = float(m.group(1)) if m else None
    return {
        "total_bytes": _value_or_unknown(vals.get("MemTotal")),
        "available_bytes": _value_or_unknown(vals.get("MemAvailable")),
        "process_address_space_limit": "unlimited" if soft is None else soft,
        "cgroup_memory_max": mem_max.strip() if mem_max else UNKNOWN,
        "pressure_some_avg10": _value_or_unknown(some),
        "load_average_1m": hp.load_average_1m(),
    }


def gpu_info() -> dict[str, Any]:
    out = _run(["lspci", "-m"])
    gpus = []
    if out is not None:
        for line in out.splitlines():
            # `lspci -m` format: <slot> "<class>" "<vendor>" "<device>" ...
            # The leading bus address is unquoted and is never read or recorded.
            fields = re.findall(r'"([^"]*)"', line)
            if len(fields) >= 3 and any(c in fields[0] for c in ("VGA", "3D", "Display")):
                gpus.append({"vendor": fields[1], "model": fields[2]})
    driver = None
    for card in sorted(Path("/sys/class/drm").glob("card[0-9]")):
        link = card / "device" / "driver"
        if link.is_symlink():
            driver = link.resolve().name
            break
    return {
        "devices": gpus if out is not None else UNKNOWN,
        "driver": _value_or_unknown(driver),
        "driver_version": UNKNOWN,  # not observable without vendor tooling
    }


def power_thermal_info() -> dict[str, Any]:
    temps = []
    for z in sorted(Path("/sys/class/thermal").glob("thermal_zone[0-9]*")):
        t = _read(z / "temp")
        if t and t.strip().lstrip("-").isdigit():
            temps.append(int(t.strip()) / 1000.0)
    ac: str | None = None
    battery: str | None = None
    for supply in sorted(Path("/sys/class/power_supply").glob("*")):
        kind = (_read(supply / "type") or "").strip()
        if kind == "Mains":
            on = (_read(supply / "online") or "").strip()
            ac = "online" if on == "1" else "offline" if on == "0" else None
        elif kind == "Battery":
            battery = (_read(supply / "status") or "").strip() or None
    return {
        "max_temperature_c": round(max(temps), 1) if temps else UNKNOWN,
        "power_source": _value_or_unknown(ac),
        "battery_status": _value_or_unknown(battery),
    }


def hardware_snapshot() -> dict[str, Any]:
    return {
        "os": os_info(),
        "cpu": cpu_info(),
        "memory": memory_info(),
        "gpu": gpu_info(),
        "power_thermal": power_thermal_info(),
    }


# --- application and dependencies ----------------------------------------------

def sha256_file(path: Path) -> str | None:
    try:
        if path.stat().st_size > MAX_HASH_BYTES:
            return None
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def elf_header(path: Path) -> dict[str, str] | None:
    if not hp.supports("elf_static_check"):
        return None
    out = _run(["readelf", "-h", "-W", str(path)])
    if out is None:
        return None
    info = {}
    for line in out.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            info[k.strip()] = v.strip()
    return {"class": info.get("Class", UNKNOWN), "machine": info.get("Machine", UNKNOWN),
            "type": info.get("Type", UNKNOWN)}


def needed_libraries(path: Path) -> list[str] | None:
    """DT_NEEDED sonames, read statically with readelf. The binary is never executed."""
    if not hp.supports("elf_static_check"):
        return None
    out = _run(["readelf", "-d", "-W", str(path)])
    if out is None:
        return None
    return sorted(set(re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", out)))


def ld_cache() -> dict[str, str]:
    """soname -> path, from the ldconfig cache (a listing; nothing is executed in the target)."""
    out = (_run(["ldconfig", "-p"]) or "") if hp.supports("library_resolution") else ""
    table: dict[str, str] = {}
    for line in out.splitlines():
        m = re.match(r"\s*(\S+) \(([^)]*)\) => (\S+)", line)
        if m and m.group(1) not in table:
            table[m.group(1)] = m.group(3)
    return table


def resolve_library(soname: str, cache: dict[str, str]) -> Path | None:
    path = cache.get(soname)
    if path and Path(path).exists():
        return Path(path)
    for d in ("/lib", "/usr/lib", "/lib/x86_64-linux-gnu", "/usr/lib/x86_64-linux-gnu"):
        cand = Path(d) / soname
        if cand.exists():
            return cand
    return None


def provenance(path: Path) -> dict[str, str]:
    """Owning package and version when the system package manager can report it cheaply."""
    if shutil.which("pacman"):
        out = _run(["pacman", "-Qo", str(path)])
        if out:
            m = re.search(r"is owned by (\S+) (\S+)", out)
            if m:
                return {"manager": "pacman", "package": m.group(1), "version": m.group(2)}
    if shutil.which("dpkg"):
        out = _run(["dpkg", "-S", str(path)])
        if out and ":" in out:
            pkg = out.split(":", 1)[0]
            return {"manager": "dpkg", "package": pkg, "version": UNKNOWN}
    return {"manager": UNKNOWN, "package": UNKNOWN, "version": UNKNOWN}


def library_record(soname: str, cache: dict[str, str]) -> dict[str, Any]:
    resolved = resolve_library(soname, cache)
    if resolved is None:
        return {"soname": soname, "resolved": False, "sha256": UNKNOWN, "provenance": UNKNOWN,
                "location": UNKNOWN, "elf": UNKNOWN}
    location = str(resolved) if str(resolved).startswith(SYSTEM_LIB_PREFIXES) else "non-system directory (not recorded)"
    return {
        "soname": soname,
        "resolved": True,
        "sha256": _value_or_unknown(sha256_file(resolved)),
        "provenance": provenance(resolved),
        "location": location,
        "elf": elf_header(resolved) or UNKNOWN,
    }


def dependency_snapshot(app_bin: Path | None) -> dict[str, Any]:
    if app_bin is None or not app_bin.is_file():
        return {"binary": UNKNOWN, "needed": UNKNOWN, "libraries": UNKNOWN}
    needed = needed_libraries(app_bin)
    if needed is None:
        return {"binary": {"sha256": _value_or_unknown(sha256_file(app_bin)), "elf": UNKNOWN},
                "needed": UNKNOWN, "libraries": UNKNOWN}
    cache = ld_cache()
    return {
        "binary": {"sha256": _value_or_unknown(sha256_file(app_bin)), "elf": elf_header(app_bin) or UNKNOWN},
        "needed": needed,
        "libraries": [library_record(s, cache) for s in needed],
    }


def _git_revision(project: Path) -> str:
    out = _run(["git", "-C", str(project), "rev-parse", "--verify", "HEAD"])
    return out.strip() if out and re.fullmatch(r"[0-9a-f]{40}", out.strip()) else UNKNOWN


def _arthac_version() -> str:
    exe = os.environ.get("ARTHAC") or shutil.which("arthac")
    if not exe:
        return UNKNOWN
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return UNKNOWN
    line = (r.stdout or r.stderr).strip().splitlines()
    return line[0][:120] if line else UNKNOWN


def app_identity(project: Path | None, profile: str, aurora_version: str, fingerprint: str | None,
                 name: str | None, version: str | None) -> dict[str, Any]:
    return {
        "name": _value_or_unknown(name),
        "version": _value_or_unknown(version),
        "build_fingerprint": _value_or_unknown(fingerprint),
        "git_revision": _git_revision(project) if project else UNKNOWN,
        "aurora_version": aurora_version,
        "arthac": _arthac_version(),
        "profile": profile,
        "optimization_flag": OPT_FLAGS.get(profile, UNKNOWN),
        "target": {"triple": TRIPLE, "architecture": platform.machine(), "abi": "SysV AMD64"},
    }


def snapshot(*, project: Path | None, app_bin: Path | None, profile: str, aurora_version: str,
             fingerprint: str | None, name: str | None, version: str | None) -> dict[str, Any]:
    return {
        "schema": 1,
        "application": app_identity(project, profile, aurora_version, fingerprint, name, version),
        "dependencies": dependency_snapshot(app_bin),
        "hardware": hardware_snapshot(),
    }


_FORBIDDEN_KEYS = frozenset({"hostname", "user", "username", "serial", "serial_number", "uuid", "machine_id",
                             "mac", "mac_address", "env", "environment_variables", "home", "cwd"})


def privacy_violations(obj: Any, path: str = "$") -> list[str]:
    """Walks a snapshot and reports forbidden keys or private-looking path values."""
    bad: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in _FORBIDDEN_KEYS:
                bad.append(f"{path}.{k}")
            bad.extend(privacy_violations(v, f"{path}.{k}"))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            bad.extend(privacy_violations(v, f"{path}[{i}]"))
    elif isinstance(obj, str) and re.search(r"(^|[\s=:])/(home|root|Users)/", obj):
        bad.append(path)
    return bad


def lock_manifest(snap: dict[str, Any], requirements: list[dict[str, Any]]) -> dict[str, Any]:
    """dependencies.lock: declared requirements with expected and actual versions and checksums."""
    libs = (snap.get("dependencies") or {}).get("libraries")
    app = snap.get("application") or {}
    return {
        "schema": 1,
        "application": {k: app.get(k, UNKNOWN) for k in ("name", "version", "build_fingerprint", "git_revision", "target")},
        "requirements": requirements,
        "loaded_libraries": [
            {"soname": x["soname"], "sha256": x["sha256"], "provenance": x["provenance"], "location": x["location"]}
            for x in libs
        ] if isinstance(libs, list) else UNKNOWN,
    }
