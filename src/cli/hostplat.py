"""Host capability seam for Replay Phase 2 (ADR-019 §12, portability).

Every operating-system-specific call used by envsnap, doctor, supervisor and replay goes
through this module. It answers two questions per capability:

  * is it supported on this host?           supports(name)
  * if not, why, in one sentence?           unsupported_reason(name)

Callers must degrade honestly: unobservable values become UNKNOWN, unverifiable checks
become UNVERIFIED (never REQUIRED_MISSING), and enforcement that cannot be verified is
refused (fail closed). No caller may assume a POSIX module (`resource`, `fcntl`) or a
Linux file system (`/proc`, `/sys`) exists at import time.

Status today: Linux is implemented. Windows and macOS are NOT implemented here. A future
platform adapter adds its host to CAPABILITIES (and its own helpers below) with verified
behaviour; until then those hosts report every capability as unsupported.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

HOST = "linux" if sys.platform.startswith("linux") else (
    "darwin" if sys.platform == "darwin" else ("windows" if sys.platform == "win32" else sys.platform))

_LINUX_ONLY = {"linux"}
_POSIX = {"linux", "darwin"}

# capability -> hosts where it is implemented and verified
CAPABILITIES: dict[str, set[str]] = {
    "procfs_sampling": _LINUX_ONLY,          # /proc process samples
    "address_space_limit": _LINUX_ONLY,      # RLIMIT_AS applied before exec
    "cpu_affinity": _LINUX_ONLY,             # sched_setaffinity / sched_getaffinity
    "process_group_kill": _POSIX,            # killpg of the application's group
    "pre_exec_hook": _POSIX,                 # preexec_fn (only meaningful on POSIX)
    "network_isolation": _LINUX_ONLY,        # unshare -rn + loopback
    "elf_static_check": _LINUX_ONLY,         # readelf + ld cache resolution
    "library_resolution": _LINUX_ONLY,       # ldconfig cache / system dirs
}

_REASONS = {
    "procfs_sampling": "resource sampling needs /proc, which this host does not provide",
    "address_space_limit": "address-space limits are not implemented for this host",
    "cpu_affinity": "CPU affinity control is not implemented for this host",
    "process_group_kill": "process-group termination is not implemented for this host; only the root process is killed",
    "pre_exec_hook": "pre-exec resource hooks need a POSIX host",
    "network_isolation": "network namespace isolation is not implemented for this host",
    "elf_static_check": "static ELF dependency checks are not implemented for this host",
    "library_resolution": "shared-library resolution is not implemented for this host",
}


def supports(capability: str) -> bool:
    if capability not in CAPABILITIES:
        raise KeyError(f"unknown capability: {capability}")
    return HOST in CAPABILITIES[capability]


def unsupported_reason(capability: str) -> str:
    return _REASONS[capability]


def require(capability: str) -> None:
    """Fail closed: raise if the capability is not available on this host."""
    if not supports(capability):
        raise PortabilityError(f"refused on this host ({HOST}): {unsupported_reason(capability)}")


class PortabilityError(RuntimeError):
    pass


# --- file formats ---------------------------------------------------------------------

def detect_format(path: Path) -> str:
    """Identifies an executable by its magic bytes only. The file is never executed."""
    try:
        with path.open("rb") as fh:
            head = fh.read(4)
    except OSError:
        return "unreadable"
    if head == b"\x7fELF":
        return "elf"
    if head in (b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf", b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe",
                b"\xca\xfe\xba\xbe"):
        return "macho"
    if head[:2] == b"MZ":
        return "pe"
    if head[:2] == b"#!":
        return "script"
    return "unknown"


# --- POSIX-only process and resource helpers -----------------------------------------

def new_session_kwargs() -> dict[str, Any]:
    """Start the application in its own process group where the host supports it."""
    return {"start_new_session": True} if supports("process_group_kill") else {}


def pre_exec_kwargs(preexec_fn) -> dict[str, Any]:
    if preexec_fn is None:
        return {}
    require("pre_exec_hook")
    return {"preexec_fn": preexec_fn}


def kill_tree(proc: subprocess.Popen) -> str:
    """Kills the application. Returns a note on what was actually terminated."""
    if supports("process_group_kill"):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return "process group terminated"
        except (ProcessLookupError, PermissionError):
            pass
    proc.kill()
    return "root process terminated" + ("" if supports("process_group_kill") else
                                        "; child processes may survive (" + unsupported_reason("process_group_kill") + ")")


SIGKILL = getattr(signal, "SIGKILL", None)


def address_space_limit() -> int | None | str:
    """Soft RLIMIT_AS in bytes, None for unlimited, or UNKNOWN when not observable."""
    if not supports("address_space_limit"):
        return "UNKNOWN"
    import resource

    soft, _hard = resource.getrlimit(resource.RLIMIT_AS)
    return None if soft == resource.RLIM_INFINITY else soft


def apply_address_space_limit(nbytes: int) -> None:
    require("address_space_limit")
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (nbytes, nbytes))


def cpu_affinity() -> list[int] | str:
    if not supports("cpu_affinity"):
        return "UNKNOWN"
    return sorted(os.sched_getaffinity(0))


def apply_cpu_affinity(count: int) -> None:
    require("cpu_affinity")
    avail = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, set(avail[:count]))


def load_average_1m() -> float | str:
    if not hasattr(os, "getloadavg"):
        return "UNKNOWN"
    try:
        return round(os.getloadavg()[0], 2)
    except OSError:
        return "UNKNOWN"


def procfs_present() -> bool:
    return supports("procfs_sampling") and Path("/proc/self").is_dir()


__all__ = [
    "HOST", "CAPABILITIES", "PortabilityError", "supports", "unsupported_reason", "require",
    "detect_format", "new_session_kwargs", "pre_exec_kwargs", "kill_tree", "SIGKILL",
    "address_space_limit", "apply_address_space_limit", "cpu_affinity", "apply_cpu_affinity",
    "load_average_1m", "procfs_present",
]
