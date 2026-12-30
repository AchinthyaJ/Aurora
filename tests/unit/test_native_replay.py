#!/usr/bin/env python3
"""Builds and runs the native Replay recording-core tests (native/aurora_replay_ui.c).

Uses both the reference and Artha sanitiser helpers, so the native path is tested against the same validation as the
Python tests. Runs again under AddressSanitizer and UndefinedBehaviorSanitizer. Skips with a notice
if clang is not installed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src" / "cli"))

import pngsafe  # noqa: E402

FLAGS = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-Wpedantic", "-Wconversion", "-Wshadow", "-D_GNU_SOURCE"]


def main() -> int:
    clang = shutil.which("clang")
    if clang is None:
        print("SKIP native replay tests: clang not installed")
        return 0
    work = Path(tempfile.mkdtemp(prefix="native-replay-"))
    try:
        rgba = bytes(b for y in range(12) for x in range(16) for b in ((x * 13) & 255, (y * 29) & 255, (x ^ y) & 255, 255))
        (work / "valid.png").write_bytes(pngsafe.encode_rgba8(16, 12, rgba))
        (work / "junk.bin").write_bytes(b"this is not a png")
        variants = {
            "plain": ["-O1", "-g"],
            "asan-ubsan": ["-O1", "-g", "-fsanitize=address,undefined", "-fno-sanitize-recover=undefined"],
        }
        for label, extra in variants.items():
            exe = work / f"test_replay_ui_{label}"
            build = subprocess.run(
                [clang, *FLAGS, *extra, str(REPO / "native" / "aurora_replay_ui.c"),
                 str(REPO / "tests" / "native" / "test_replay_ui.c"), "-o", str(exe)],
                capture_output=True, text=True)
            if build.returncode != 0:
                print(f"[FAIL] native build ({label}):\n{build.stderr}")
                return 1
            env = dict(os.environ, ASAN_OPTIONS="detect_leaks=1")
            for mode, interpreter, capture, export in [
                ("reference", sys.executable, REPO / "src/cli/replay_capture.py", REPO / "src/cli/replay_export.py"),
                ("native", "", REPO / "build/aurora-replay-capture", REPO / "build/aurora-replay-export"),
            ]:
                run = subprocess.run(
                    [exe, interpreter, capture, work / "valid.png", work / "junk.bin", export],
                    capture_output=True, text=True, env=env, timeout=120)
                if run.returncode != 0:
                    print(f"[FAIL] native tests ({label}, {mode}):\n{run.stdout}{run.stderr}")
                    return 1
                print(f"[ok] native replay UI tests ({label}, {mode})")
        print("ALL NATIVE REPLAY TESTS PASSED")
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
