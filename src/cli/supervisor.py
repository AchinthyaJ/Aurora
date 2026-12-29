"""External supervisor and bounded timeline (ADR-019 / Replay Phase 2 §4).

The application runs as a child of this process, in its own session, so a crash in the
application cannot take the diagnostics with it. Samples come from /proc at a configurable
interval into a bounded deque. Checkpoints are written atomically, not from signal
handlers: a handler only sets a flag.

Operation states: STARTED, COMPLETED, FAILED, TIMED_OUT, INTERRUPTED.
Every termination event states whether its cause is CONFIRMED (observed exit status or
signal, or the supervisor's own timeout) or SUSPECTED (inferred, e.g. an OOM kill).
Memory growth is reported as a trend, never as a confirmed leak.
"""

from __future__ import annotations

import collections
import json
import os
import signal
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import hostplat as hp

UNKNOWN = "UNKNOWN"
STARTED = "STARTED"
COMPLETED = "COMPLETED"
FAILED = "FAILED"
TIMED_OUT = "TIMED_OUT"
INTERRUPTED = "INTERRUPTED"
MAX_EVENTS = 1000
MAX_SAMPLES = 3600
CLK_TCK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100  # /proc tick rate (Linux)


class Timeline:
    def __init__(self, max_events: int = MAX_EVENTS, max_samples: int = MAX_SAMPLES) -> None:
        self.t0 = time.monotonic()
        self.events: collections.deque[dict[str, Any]] = collections.deque(maxlen=max_events)
        self.samples: collections.deque[dict[str, Any]] = collections.deque(maxlen=max_samples)
        self._next_id = 1
        self.dropped_events = 0
        self.dropped_samples = 0

    def now(self) -> float:
        return round(time.monotonic() - self.t0, 3)

    def event(self, kind: str, status: str, detail: str, confirmed: bool = True) -> dict[str, Any]:
        if len(self.events) == self.events.maxlen:
            self.dropped_events += 1
        ev = {"id": f"ev-{self._next_id:06d}", "t_s": self.now(), "kind": kind, "status": status,
              "detail": detail, "confirmed": confirmed}
        self._next_id += 1
        self.events.append(ev)
        return ev

    def sample(self, s: dict[str, Any]) -> None:
        if len(self.samples) == self.samples.maxlen:
            self.dropped_samples += 1
        self.samples.append(s)

    def to_json(self) -> dict[str, Any]:
        return {"schema": 1, "events": list(self.events), "samples": list(self.samples),
                "dropped_events": self.dropped_events, "dropped_samples": self.dropped_samples,
                "trend": memory_trend(list(self.samples))}


def read_proc(pid: int) -> dict[str, Any] | None:
    if not hp.procfs_present():
        return None
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # Field 2 (comm) may contain spaces; parse after the last ')'.
    rest = stat[stat.rfind(")") + 2:].split()
    utime, stime = int(rest[11]), int(rest[12])
    rss = None
    threads = None
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss = int(line.split()[1]) * 1024
            elif line.startswith("Threads:"):
                threads = int(line.split()[1])
    except (OSError, ValueError):
        pass
    try:
        fds = len(os.listdir(f"/proc/{pid}/fd"))
    except OSError:
        fds = None
    pss = None
    try:
        for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines():
            if line.startswith("Pss:"):
                pss = int(line.split()[1]) * 1024
    except (OSError, ValueError):
        pass
    return {"pid": pid, "cpu_ticks": utime + stime, "rss_bytes": rss, "threads": threads,
            "fds": fds, "pss_bytes": pss}


def process_tree(pid: int) -> list[int]:
    if not hp.procfs_present():
        return [pid]
    seen, todo = [], [pid]
    while todo and len(seen) < 512:
        p = todo.pop()
        seen.append(p)
        try:
            for tid in os.listdir(f"/proc/{p}/task"):
                kids = Path(f"/proc/{p}/task/{tid}/children").read_text().split()
                todo.extend(int(k) for k in kids if k.isdigit())
        except OSError:
            continue
    return seen


def sample_tree(pid: int) -> dict[str, Any] | None:
    if not hp.procfs_present():
        return None  # UNKNOWN on this host: no samples are invented
    pids = process_tree(pid)
    rows = [r for r in (read_proc(p) for p in pids) if r]
    if not rows:
        return None
    root = rows[0]
    return {
        "t_mono": time.monotonic(),
        "root_pid": pid,
        "processes": len(rows),
        "tree_cpu_ticks": sum(r["cpu_ticks"] for r in rows),
        "rss_bytes": root["rss_bytes"],
        "tree_rss_bytes": sum(r["rss_bytes"] or 0 for r in rows),
        "pss_bytes": root["pss_bytes"],
        "threads": root["threads"],
        "fds": root["fds"],
        "load_1m": hp.load_average_1m(),
    }


def memory_trend(samples: list[dict[str, Any]]) -> dict[str, Any]:
    """Least-squares slope of RSS over time. Reported as a trend only, never as a leak."""
    pts = [(s["t_mono"], s["rss_bytes"]) for s in samples if s.get("rss_bytes") is not None]
    if len(pts) < 10:
        return {"status": "INSUFFICIENT SAMPLES", "samples": len(pts)}
    t0 = pts[0][0]
    xs = [p[0] - t0 for p in pts]
    ys = [p[1] for p in pts]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs) or 1.0
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den
    rises = sum(1 for a, b in zip(ys, ys[1:]) if b > a) / max(1, n - 1)
    growing = slope > 64 * 1024 and rises >= 0.8
    return {
        "status": "INCREASING (suspected growth; not a confirmed leak)" if growing else "NO SUSTAINED GROWTH OBSERVED",
        "slope_bytes_per_second": round(slope, 1),
        "rising_sample_fraction": round(rises, 3),
        "samples": n,
        "first_rss_bytes": ys[0],
        "last_rss_bytes": ys[-1],
    }


def _describe_exit(code: int) -> tuple[str, str]:
    if code == 0:
        return COMPLETED, "exit status 0"
    if code > 0:
        return FAILED, f"exit status {code}"
    try:
        name = signal.Signals(-code).name
    except ValueError:
        name = f"signal {-code}"
    return FAILED, f"terminated by {name}"


def checkpoint(path: Path | None, tl: Timeline) -> None:
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".aurora-doctor-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(tl.to_json(), fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def supervise(argv: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None,
              timeout_s: float = 10.0, interval_s: float = 0.1, ready_port: int | None = None,
              checkpoint_path: Path | None = None, stop_event: threading.Event | None = None,
              checkpoint_every: int = 20, preexec_fn=None) -> dict[str, Any]:
    if interval_s < 0.01:
        raise ValueError("sampling interval below 10 ms is refused (overhead)")
    tl = Timeline()
    stop = stop_event or threading.Event()
    # Fail closed before launch: resource hooks need a POSIX host, and the caller must know it.
    try:
        extra = hp.pre_exec_kwargs(preexec_fn)
    except hp.PortabilityError as exc:
        raise ValueError(str(exc)) from exc
    proc = subprocess.Popen(argv, cwd=str(cwd) if cwd else None, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            **hp.new_session_kwargs(), **extra)
    tl.event("application_launch", STARTED, Path(argv[0]).name)
    if not hp.procfs_present():
        tl.event("resource_sampling", UNKNOWN, hp.unsupported_reason("procfs_sampling"), confirmed=False)
    ready = False
    deadline = time.monotonic() + timeout_s
    outcome: tuple[str, str, bool] | None = None
    n = 0
    prev_ticks = None
    prev_t = None
    while True:
        rc = proc.poll()
        if rc is not None:
            status, detail = _describe_exit(rc)
            outcome = (status, detail, True)
            break
        if stop.is_set():
            outcome = (INTERRUPTED, "supervisor stop requested; last observed state kept", True)
            break
        if time.monotonic() >= deadline:
            outcome = (TIMED_OUT, f"no exit within {timeout_s:g}s; process group terminated by supervisor", True)
            break
        s = sample_tree(proc.pid)
        if s is not None:
            if prev_ticks is not None and prev_t is not None and s["t_mono"] > prev_t:
                dt = s["t_mono"] - prev_t
                s["cpu_percent_tree"] = round(100.0 * (s["tree_cpu_ticks"] - prev_ticks) / CLK_TCK / dt, 1)
            prev_ticks, prev_t = s["tree_cpu_ticks"], s["t_mono"]
            s["t_s"] = tl.now()
            tl.sample(s)
            n += 1
        if ready_port is not None and not ready:
            try:
                with socket.create_connection(("127.0.0.1", ready_port), timeout=0.2):
                    ready = True
                    tl.event("runtime_ready", COMPLETED, f"accepting connections on 127.0.0.1:{ready_port}")
            except OSError:
                pass
        if checkpoint_every and n % checkpoint_every == 0:
            checkpoint(checkpoint_path, tl)
        time.sleep(interval_s)

    status, detail, confirmed = outcome
    kill_note = None
    if proc.poll() is None:
        kill_note = hp.kill_tree(proc)
        proc.wait()
    rc = proc.returncode
    if kill_note and "may survive" in kill_note:
        tl.event("application_process", UNKNOWN, kill_note, confirmed=False)
    if status in (TIMED_OUT, INTERRUPTED):
        tl.event("application_process", status, detail, confirmed=True)
    else:
        if rc is not None and rc < 0 and hp.SIGKILL is not None and rc == -hp.SIGKILL and tl.samples:
            last = tl.samples[-1]
            detail_k = (f"{detail}; SIGKILL observed with last RSS {last.get('rss_bytes')} bytes")
            tl.event("application_process", FAILED,
                     detail_k + " (cause suspected: possible out-of-memory kill; not confirmed)", confirmed=False)
        else:
            tl.event("application_process", status, detail, confirmed=True)
    tl.event("application_shutdown", COMPLETED if status == COMPLETED else status,
             "supervisor finished", confirmed=True)
    checkpoint(checkpoint_path, tl)
    return {"exit_code": rc, "events": list(tl.events), "timeline": tl.to_json(), "ready": ready}
