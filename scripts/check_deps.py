#!/usr/bin/env python3
"""Deterministic toolchain and native dependency checker for Project Aurora.

Never downloads or executes external installers. Fails loudly with clear
remediation instructions when a required dependency is missing or incompatible.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

PINNED_ARTHAC_VERSION = "0.3.0"
PINNED_ARTHAC_COMMIT = "a149cf55ce89f437c4c2a532fdd4cec048901a17"
MIN_LLHTTP = (9, 3, 0)
MAX_LLHTTP_MAJOR = 10


def parse_semver(text: str) -> tuple[int, int, int] | None:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def find_arthac() -> str | None:
    env_bin = os.environ.get("ARTHAC")
    if env_bin:
        return env_bin if Path(env_bin).is_file() else None
    found = shutil.which("arthac")
    if found:
        return found
    for candidate in (
        Path.home() / ".local" / "bin" / "arthac",
        Path(__file__).resolve().parents[1] / ".." / "torsu" / "target" / "release" / "arthac",
    ):
        if candidate.is_file():
            return str(candidate.resolve())
    return None


def main() -> int:
    errors: list[str] = []
    warnings: list[str] = []
    strict_pin = "--strict-pin" in sys.argv[1:]

    # 1. arthac
    arthac = find_arthac()
    if not arthac:
        errors.append(
            "MISSING: arthac compiler not found. Set ARTHAC=/path/to/arthac or install arthac 0.3.0 "
            f"(pinned commit {PINNED_ARTHAC_COMMIT[:7]})."
        )
    else:
        ver_proc = run([arthac, "--version"])
        if ver_proc.returncode != 0:
            errors.append(f"BROKEN: {arthac} --version failed: {ver_proc.stderr.strip()}")
        else:
            ver_line = ver_proc.stdout.strip()
            ver = parse_semver(ver_line)
            if not ver or f"{ver[0]}.{ver[1]}.{ver[2]}" != PINNED_ARTHAC_VERSION:
                errors.append(
                    f"INCOMPATIBLE: arthac version '{ver_line}' does not match pinned {PINNED_ARTHAC_VERSION}."
                )
            else:
                print(f"[ok] arthac: {arthac} ({ver_line})")

        smoke = run([arthac, "--smoke-llvm"])
        if smoke.returncode != 0:
            errors.append(f"BROKEN: {arthac} --smoke-llvm failed: {smoke.stderr.strip()}")
        else:
            print(f"[ok] llvm backend: {smoke.stdout.strip()}")

        # Verify git revision if running alongside ../torsu
        torsu_dir = Path(__file__).resolve().parents[1] / ".." / "torsu"
        if (torsu_dir / ".git").exists():
            rev_proc = run(["git", "-C", str(torsu_dir), "rev-parse", "HEAD"])
            if rev_proc.returncode == 0:
                rev = rev_proc.stdout.strip()
                if rev != PINNED_ARTHAC_COMMIT:
                    msg = (
                        f"torsu HEAD is {rev[:7]}, pinned Aurora revision is {PINNED_ARTHAC_COMMIT[:7]}."
                    )
                    if strict_pin:
                        errors.append(f"PIN MISMATCH: {msg}")
                    else:
                        warnings.append(f"WARN: {msg}")
                else:
                    print(f"[ok] torsu commit pinned: {rev}")

    # 2. clang
    clang = shutil.which("clang")
    if not clang:
        errors.append("MISSING: clang not found. Install clang (used for native/*.c and linking).")
    else:
        cver = run([clang, "--version"]).stdout.splitlines()[0]
        print(f"[ok] clang: {clang} ({cver})")

    # 3. Linker (mold preferred, lld fallback)
    mold = shutil.which("mold")
    lld = shutil.which("lld")
    if mold:
        print(f"[ok] linker: {mold} (mold)")
    elif lld:
        print(f"[ok] linker: {lld} (lld fallback)")
    else:
        warnings.append("WARN: neither mold nor lld found; clang will use the system default linker.")

    # 4. pkg-config & libllhttp
    pkg_config = shutil.which("pkg-config")
    if not pkg_config:
        errors.append("MISSING: pkg-config not found. Install pkg-config to detect libllhttp.")
    else:
        ll_ver_proc = run([pkg_config, "--modversion", "libllhttp"])
        if ll_ver_proc.returncode != 0:
            errors.append(
                "MISSING: libllhttp not found via pkg-config. Install libllhttp >= 9.3.0, < 10.0.0 "
                "(MIT licensed HTTP/1.1 parser)."
            )
        else:
            ll_ver_str = ll_ver_proc.stdout.strip()
            ll_ver = parse_semver(ll_ver_str)
            if not ll_ver or ll_ver < MIN_LLHTTP or ll_ver[0] >= MAX_LLHTTP_MAJOR:
                errors.append(
                    f"INCOMPATIBLE: libllhttp {ll_ver_str} outside supported range "
                    f">={MIN_LLHTTP[0]}.{MIN_LLHTTP[1]}.{MIN_LLHTTP[2]}, <{MAX_LLHTTP_MAJOR}.0.0."
                )
            else:
                libs = run([pkg_config, "--libs", "libllhttp"]).stdout.strip()
                print(f"[ok] libllhttp: {ll_ver_str} ({libs})")

    # 5. Python 3
    if sys.version_info < (3, 10):
        errors.append(f"INCOMPATIBLE: python3 >= 3.10 required, got {sys.version.split()[0]}.")
    else:
        print(f"[ok] python3: {sys.version.split()[0]}")

    for w in warnings:
        print(w, file=sys.stderr)
    if errors:
        print("\nDependency check FAILED:", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
