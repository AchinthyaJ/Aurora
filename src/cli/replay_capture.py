#!/usr/bin/env python3
"""Screenshot sanitiser for the Fusion host (ADR-020).

The native host sends one PNG on stdin and receives one validated, masked PNG on stdout.
It never writes the input to disk. Any refusal exits with status 2 and writes nothing to stdout,
so the host stores no image it could not sanitise.

usage: replay_capture.py mask --regions '<json list>'
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import pngsafe  # noqa: E402
import recording  # noqa: E402

REFUSED = 2
MAX_INPUT = recording.MAX_SCREENSHOT_BYTES + 1


def run(argv: list[str], stdin, stdout) -> int:  # binary streams
    if len(argv) != 3 or argv[0] != "mask" or argv[1] != "--regions":
        print("usage: replay_capture.py mask --regions '<json>'", file=sys.stderr)
        return REFUSED
    try:
        regions = recording.validate_regions(json.loads(argv[2]))
    except (json.JSONDecodeError, recording.RecordingError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return REFUSED
    data = stdin.read(MAX_INPUT)
    if len(data) > recording.MAX_SCREENSHOT_BYTES:
        print("refused: image exceeds the size limit", file=sys.stderr)
        return REFUSED
    try:
        info = pngsafe.validate(data)
        if info.width > recording.MAX_SCREENSHOT_DIMENSION or info.height > recording.MAX_SCREENSHOT_DIMENSION:
            raise pngsafe.PngError("dimensions outside the allowed range")
        out = pngsafe.mask(data, regions) if regions else data
        pngsafe.validate(out)  # never emit something the reader would reject
    except pngsafe.PngError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return REFUSED
    if len(out) > recording.MAX_SCREENSHOT_BYTES:
        print("refused: masked image exceeds the size limit", file=sys.stderr)
        return REFUSED
    stdout.write(out)
    stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:], sys.stdin.buffer, sys.stdout.buffer))
