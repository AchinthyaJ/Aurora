"""Virtual absolute pointer for live window tests (Linux, /dev/uinput, Wayland compositor).

The kernel delivers these events to the compositor like a real pointer. Nothing is simulated inside
the application. Requires the `evdev` Python package and write access to /dev/uinput.
"""

from __future__ import annotations

import json
import subprocess
import time

from evdev import AbsInfo, UInput, ecodes


def monitor_size() -> tuple[int, int]:
    mons = json.loads(subprocess.run(["hyprctl", "monitors", "-j"], capture_output=True, text=True, check=True).stdout)
    m = mons[0]
    return int(m["width"]), int(m["height"])


class Pointer:
    RANGE = 65535

    def __init__(self) -> None:
        self.w, self.h = monitor_size()
        caps = {
            ecodes.EV_KEY: [ecodes.BTN_LEFT],
            ecodes.EV_ABS: [
                (ecodes.ABS_X, AbsInfo(0, 0, self.RANGE, 0, 0, 0)),
                (ecodes.ABS_Y, AbsInfo(0, 0, self.RANGE, 0, 0, 0)),
            ],
        }
        self.dev = UInput(caps, name="aurora-live-check-pointer")
        time.sleep(1.0)  # let the compositor register the device

    def _abs(self, x: int, y: int) -> tuple[int, int]:
        return (x * self.RANGE // max(1, self.w - 1), y * self.RANGE // max(1, self.h - 1))

    def move(self, x: int, y: int) -> None:
        ax, ay = self._abs(x, y)
        self.dev.write(ecodes.EV_ABS, ecodes.ABS_X, ax)
        self.dev.write(ecodes.EV_ABS, ecodes.ABS_Y, ay)
        self.dev.syn()

    def press(self) -> None:
        self.dev.write(ecodes.EV_KEY, ecodes.BTN_LEFT, 1)
        self.dev.syn()

    def release(self) -> None:
        self.dev.write(ecodes.EV_KEY, ecodes.BTN_LEFT, 0)
        self.dev.syn()

    def click(self, x: int, y: int) -> None:
        self.move(x, y)
        time.sleep(0.3)
        self.press()
        time.sleep(0.08)
        self.release()

    def drag(self, x0: int, y0: int, x1: int, y1: int, steps: int = 30) -> None:
        self.move(x0, y0)
        time.sleep(0.3)
        self.press()
        time.sleep(0.1)
        for i in range(1, steps + 1):
            self.move(x0 + (x1 - x0) * i // steps, y0 + (y1 - y0) * i // steps)
            time.sleep(0.02)
        time.sleep(0.1)
        self.release()

    def close(self) -> None:
        self.dev.close()
