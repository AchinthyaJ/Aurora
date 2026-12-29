"""Aurora Replay (ADR-018): HTTP-boundary record, redacted bundle, inspect, isolated replay.

Security posture (ADR-018 amendments 3-6):
  * Redaction happens before a record enters the recorder. The recorder accepts only
    `Record` objects produced by `redact_request`/`redact_response`, so unredacted data
    has no path to disk, including temporary files.
  * A bundle is untrusted input. It is JSON only (no code), parsed strictly with bounded
    sizes, unknown keys rejected, and a SHA-256 trailer that detects corruption only.
  * Replay runs a trusted local runner inside a fresh network namespace with an empty,
    private storage directory and a scrubbed environment. If the namespace cannot be
    created, or an external connection succeeds inside it, replay is refused.
"""

from __future__ import annotations

import sys as _sys

if __name__ == "__main__":  # `python -I` (the inner runner) drops the script directory from sys.path
    _sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

import collections
import hashlib
import http.client
import http.server
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import hostplat as hp

FORMAT = "aurora.replay"
FORMAT_VERSION = 2
SUPPORTED_VERSIONS = (1, 2)   # v1 bundles (Phase 1) remain readable
MAX_ENV_BYTES = 256 * 1024
MAGIC = b"AURREPL1"
SHA_LEN = 32
MAX_BUNDLE_BYTES = 16 * 1024 * 1024          # hard reader cap
MAX_PAYLOAD_BYTES = MAX_BUNDLE_BYTES - 64
MAX_RECORDS_READ = 1000                      # hard reader cap (recorder default is 200)
MAX_RING_RECORDS_DEFAULT = 200
MAX_RING_BYTES_DEFAULT = 8 * 1024 * 1024
MAX_REQUEST_BODY = 1024 * 1024               # proxy refuses larger request bodies
MAX_RESPONSE_BODY = 16 * 1024 * 1024         # proxy refuses larger upstream responses
MAX_BODY_JSON_BYTES = 64 * 1024              # opt-in body capture limit

REDACTED = "[REDACTED]"
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
REQUEST_HEADER_ALLOW = frozenset({
    "accept", "accept-language", "cache-control", "content-length", "content-type",
    "if-modified-since", "if-none-match", "user-agent",
})
RESPONSE_HEADER_ALLOW = frozenset({
    "allow", "cache-control", "content-type", "etag", "location",
})
# Headers that carry credentials or session state. Dropping them makes a record incomplete.
SESSION_HEADERS = frozenset({
    "authorization", "cookie", "proxy-authorization", "x-api-key", "x-csrf-token", "origin", "referer",
})
HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "proxy-connection",
    "te", "trailer", "transfer-encoding", "upgrade",
})
TOKEN_LIKE = re.compile(r"[A-Za-z0-9._~+/=-]{32,}")

RESULT_MATCHED = "MATCHED"
RESULT_DIVERGED = "DIVERGED"
RESULT_INCONCLUSIVE = "INCONCLUSIVE"


class ReplayError(Exception):
    """Invalid input, refused operation, or unavailable isolation."""


# ---------------------------------------------------------------------------
# Sensitive-field policy (Contracts + Shield metadata)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Policy:
    sensitive_names: frozenset[str]
    query_allow: frozenset[str] = frozenset()
    record_bodies: bool = False

    def is_sensitive(self, name: str) -> bool:
        from contracts import is_sensitive_name  # lazy: the replay runner runs without the CLI path

        low = name.lower()
        return low in self.sensitive_names or is_sensitive_name(low)


def sensitive_names_for_project(project_dir: Path) -> frozenset[str]:
    """Names from Contracts (secret/private fields, sensitive name patterns) and from
    `[shield] sensitive_fields` in aurora.toml (the Shield-side declaration point)."""
    from contracts import is_sensitive_name, load_contracts

    names: set[str] = set()
    cdir = project_dir / "contracts"
    if cdir.is_dir():
        cset, _diags = load_contracts(cdir)
        for tspec in cset.types.values():
            for fs in tspec.fields.values():
                if fs.secret or fs.private or is_sensitive_name(fs.name):
                    names.add(fs.name.lower())
    manifest_path = project_dir / "aurora.toml"
    if manifest_path.is_file():
        import tomllib

        raw = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        extra = raw.get("shield", {}).get("sensitive_fields", [])
        if not isinstance(extra, list) or not all(isinstance(x, str) for x in extra):
            raise ReplayError("[shield] sensitive_fields must be a list of strings")
        names.update(x.lower() for x in extra)
    return frozenset(names)


# ---------------------------------------------------------------------------
# Redacted records
# ---------------------------------------------------------------------------

@dataclass
class RedactionReport:
    removed_headers: set[str] = field(default_factory=set)
    redacted_query: set[str] = field(default_factory=set)
    redacted_path_segments: int = 0
    excluded_bodies: int = 0
    redacted_body_keys: set[str] = field(default_factory=set)

    def merge(self, other: "RedactionReport") -> None:
        self.removed_headers |= other.removed_headers
        self.redacted_query |= other.redacted_query
        self.redacted_path_segments += other.redacted_path_segments
        self.excluded_bodies += other.excluded_bodies
        self.redacted_body_keys |= other.redacted_body_keys


def _redact_path(path: str, rep: RedactionReport) -> str:
    out = []
    for seg in path.split("/"):
        if len(seg) >= 32 and TOKEN_LIKE.fullmatch(seg):
            out.append(REDACTED)
            rep.redacted_path_segments += 1
        else:
            out.append(seg)
    return "/".join(out)


def _redact_query(raw_query: str, policy: Policy, rep: RedactionReport) -> tuple[list[list[str]], bool]:
    """Allowlist-based: only names in policy.query_allow keep their value."""
    pairs: list[list[str]] = []
    complete = True
    for name, value in urllib.parse.parse_qsl(raw_query, keep_blank_values=True)[:64]:
        low = name.lower()
        keep = low in policy.query_allow and not policy.is_sensitive(low) and not TOKEN_LIKE.fullmatch(value)
        if keep:
            pairs.append([name[:64], value[:256]])
        else:
            pairs.append([name[:64], REDACTED])
            rep.redacted_query.add(name[:64])
            complete = False
    return pairs, complete


def _redact_headers(headers: list[tuple[str, str]], allow: frozenset[str], rep: RedactionReport) -> tuple[list[list[str]], bool]:
    kept: list[list[str]] = []
    complete = True
    for name, value in headers:
        low = name.lower()
        if low in allow and not TOKEN_LIKE.search(value):
            kept.append([low[:64], value[:512]])
        else:
            rep.removed_headers.add(low[:64])
            if low in SESSION_HEADERS or TOKEN_LIKE.search(value):
                complete = False
    return kept[:32], complete


def _redact_json_body(data: bytes, policy: Policy, rep: RedactionReport) -> str | None:
    """Opt-in body capture: JSON only, bounded, sensitive keys replaced at any depth."""
    if len(data) > MAX_BODY_JSON_BYTES:
        return None
    try:
        obj = json.loads(data.decode("utf-8"), parse_constant=_reject_const)
    except (ValueError, UnicodeDecodeError):
        return None

    def walk(node: Any, depth: int) -> Any:
        if depth > 32:
            raise ReplayError("body nesting too deep")
        if isinstance(node, dict):
            out = {}
            for k, v in node.items():
                if isinstance(k, str) and policy.is_sensitive(k):
                    out[k] = REDACTED
                    rep.redacted_body_keys.add(k[:64])
                else:
                    out[k] = walk(v, depth + 1)
            return out
        if isinstance(node, list):
            return [walk(v, depth + 1) for v in node]
        return node

    return canonical_json(walk(obj, 0)).decode("utf-8")


def _reject_const(name: str) -> Any:
    raise ValueError(f"non-finite JSON constant {name}")


def _body_entry(data: bytes, content_type: str, policy: Policy, rep: RedactionReport) -> tuple[dict[str, Any], bool]:
    """Returns (body entry, complete). Bodies are excluded unless opted in."""
    length = len(data)
    if length == 0:
        return {"state": "none", "length": 0}, True
    if policy.record_bodies and content_type.split(";")[0].strip().lower() == "application/json":
        text = _redact_json_body(data, policy, rep)
        if text is not None:
            return {"state": "recorded", "length": length, "data": text}, True
    rep.excluded_bodies += 1
    return {"state": "excluded", "length": length}, False


@dataclass
class Record:
    seq: int
    t_ms: float
    method: str
    path: str
    query: list[list[str]]
    headers: list[list[str]]
    request_body: dict[str, Any]
    status: int
    response_headers: list[list[str]]
    response_body: dict[str, Any]
    complete: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "t_ms": self.t_ms,
            "method": self.method,
            "path": self.path,
            "query": self.query,
            "headers": self.headers,
            "request_body": self.request_body,
            "response": {
                "status": self.status,
                "headers": self.response_headers,
                "body": self.response_body,
            },
            "complete": self.complete,
        }


def redact_exchange(
    *,
    seq: int,
    t_ms: float,
    method: str,
    target: str,
    request_headers: list[tuple[str, str]],
    request_body: bytes,
    status: int,
    response_headers: list[tuple[str, str]],
    response_body: bytes,
    policy: Policy,
    rep: RedactionReport,
) -> Record:
    """The only constructor for a recorded exchange. Everything leaving here is redacted."""
    if method not in METHODS:
        raise ReplayError(f"method not recordable: {method}")
    parsed = urllib.parse.urlsplit(target)
    path = _redact_path(parsed.path or "/", rep)
    if not path.startswith("/") or len(path) > 2048 or any(ord(c) < 32 for c in path):
        raise ReplayError("invalid request path")
    query, q_complete = _redact_query(parsed.query, policy, rep)
    headers, h_complete = _redact_headers(request_headers, REQUEST_HEADER_ALLOW, rep)
    ct_req = next((v for n, v in request_headers if n.lower() == "content-type"), "")
    req_body, rb_complete = _body_entry(request_body, ct_req, policy, rep)
    resp_hdrs, _ = _redact_headers(response_headers, RESPONSE_HEADER_ALLOW, rep)
    ct_resp = next((v for n, v in response_headers if n.lower() == "content-type"), "")
    resp_body, _ = _body_entry(response_body, ct_resp, policy, rep)
    if not 100 <= status <= 599:
        raise ReplayError("invalid status")
    # A response body is never replayed or compared, so its exclusion does not affect `complete`.
    return Record(
        seq=seq, t_ms=round(t_ms, 3), method=method, path=path, query=query,
        headers=headers, request_body=req_body, status=status,
        response_headers=resp_hdrs, response_body=resp_body,
        complete=q_complete and h_complete and rb_complete,
    )


# ---------------------------------------------------------------------------
# Bundle encoding (canonical JSON + SHA-256 trailer)
# ---------------------------------------------------------------------------

def canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def encode_bundle(payload: dict[str, Any]) -> bytes:
    body = canonical_json(payload)
    if len(body) > MAX_PAYLOAD_BYTES:
        raise ReplayError("bundle payload exceeds size limit")
    head = MAGIC + len(body).to_bytes(4, "big")
    digest = hashlib.sha256(head + body).digest()
    return head + body + digest


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ReplayError(f"duplicate key '{k}' in bundle")
        out[k] = v
    return out


def decode_bundle(data: bytes) -> dict[str, Any]:
    """Strict reader. Corruption is detected by the checksum; authenticity is not claimed."""
    if len(data) > MAX_BUNDLE_BYTES or len(data) < len(MAGIC) + 4 + SHA_LEN:
        raise ReplayError("bundle size out of bounds")
    if data[: len(MAGIC)] != MAGIC:
        raise ReplayError("not an Aurora replay bundle (bad magic)")
    n = int.from_bytes(data[len(MAGIC): len(MAGIC) + 4], "big")
    if n > MAX_PAYLOAD_BYTES or len(data) != len(MAGIC) + 4 + n + SHA_LEN:
        raise ReplayError("bundle length field does not match file size")
    body = data[len(MAGIC) + 4: len(MAGIC) + 4 + n]
    digest = data[-SHA_LEN:]
    if hashlib.sha256(data[:-SHA_LEN]).digest() != digest:
        raise ReplayError("bundle checksum mismatch (corrupted file)")
    try:
        payload = json.loads(body.decode("ascii"), object_pairs_hook=_no_duplicate_keys, parse_constant=_reject_const)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ReplayError(f"bundle payload is not valid strict JSON: {exc}") from exc
    validate_payload(payload)
    return payload


def _expect_keys(obj: Any, where: str, required: set[str], optional: set[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ReplayError(f"{where}: expected object")
    keys = set(obj)
    if not required <= keys or not keys <= required | optional:
        raise ReplayError(f"{where}: unexpected or missing keys {sorted(keys ^ (required | optional)) or sorted(required - keys)}")
    return obj


def _str(v: Any, where: str, max_len: int) -> str:
    if not isinstance(v, str) or len(v) > max_len or any(ord(c) < 32 and c not in "\t" for c in v):
        raise ReplayError(f"{where}: invalid string")
    return v


def _int(v: Any, where: str, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ReplayError(f"{where}: integer out of range")
    return v


def _pairs(v: Any, where: str, max_items: int, max_name: int, max_value: int) -> None:
    if not isinstance(v, list) or len(v) > max_items:
        raise ReplayError(f"{where}: invalid list")
    for item in v:
        if not isinstance(item, list) or len(item) != 2:
            raise ReplayError(f"{where}: entries must be [name, value]")
        _str(item[0], where, max_name)
        _str(item[1], where, max_value)


def _body_schema(v: Any, where: str) -> None:
    _expect_keys(v, where, {"state", "length"}, {"data"})
    state = v["state"]
    if state not in ("none", "excluded", "recorded"):
        raise ReplayError(f"{where}: unknown body state")
    _int(v["length"], where, 0, MAX_BUNDLE_BYTES)
    if state == "recorded":
        _str(v.get("data", None), where, MAX_BODY_JSON_BYTES * 2)
        try:
            json.loads(v["data"], parse_constant=_reject_const)
        except ValueError as exc:
            raise ReplayError(f"{where}: recorded body is not JSON") from exc
    elif "data" in v:
        raise ReplayError(f"{where}: data present without recorded state")


def validate_payload(p: Any) -> None:
    _expect_keys(p, "payload", {"format", "version", "build", "recorder", "clock", "random", "config", "redaction", "records"},
                 {"environment"})
    if "environment" in p:
        validate_environment(p["environment"])
    if p["format"] != FORMAT or p["version"] not in SUPPORTED_VERSIONS:
        raise ReplayError("unsupported bundle format or version")
    build = _expect_keys(p["build"], "build", {"name", "fingerprint", "aurora_version"})
    _str(build["name"], "build.name", 64)
    _str(build["fingerprint"], "build.fingerprint", 64)
    _str(build["aurora_version"], "build.aurora_version", 32)
    rec = _expect_keys(p["recorder"], "recorder", {"max_records", "max_bytes", "evicted", "dropped_oversize", "record_bodies", "query_allow"})
    _int(rec["max_records"], "recorder.max_records", 1, MAX_RECORDS_READ)
    _int(rec["max_bytes"], "recorder.max_bytes", 1, MAX_PAYLOAD_BYTES)
    _int(rec["evicted"], "recorder.evicted", 0, 10**9)
    _int(rec["dropped_oversize"], "recorder.dropped_oversize", 0, 10**9)
    if not isinstance(rec["record_bodies"], bool):
        raise ReplayError("recorder.record_bodies must be boolean")
    _pairs_list = rec["query_allow"]
    if not isinstance(_pairs_list, list) or len(_pairs_list) > 64:
        raise ReplayError("recorder.query_allow invalid")
    for n in _pairs_list:
        _str(n, "recorder.query_allow", 64)
    clock = _expect_keys(p["clock"], "clock", {"source", "origin"})
    if clock["source"] != "monotonic_ms":
        raise ReplayError("unsupported clock source")
    _str(clock["origin"], "clock.origin", 32)
    if p["random"] != "not_captured":
        raise ReplayError("random values must never be captured")
    _expect_keys(p["config"], "config", {"name", "profile"}, set())
    red = _expect_keys(p["redaction"], "redaction", {"policy", "sensitive_names", "removed_headers", "redacted_query", "excluded_bodies", "redacted_body_keys", "redacted_path_segments"})
    if red["policy"] != "allowlist-v1":
        raise ReplayError("unsupported redaction policy")
    for key in ("sensitive_names", "removed_headers", "redacted_query", "redacted_body_keys"):
        if not isinstance(red[key], list) or len(red[key]) > 4096:
            raise ReplayError(f"redaction.{key} invalid")
        for item in red[key]:
            _str(item, f"redaction.{key}", 64)
    _int(red["excluded_bodies"], "redaction.excluded_bodies", 0, 10**9)
    _int(red["redacted_path_segments"], "redaction.redacted_path_segments", 0, 10**9)
    records = p["records"]
    if not isinstance(records, list) or len(records) > MAX_RECORDS_READ:
        raise ReplayError("records: invalid list or too many records")
    seen = set()
    for r in records:
        _expect_keys(r, "record", {"seq", "t_ms", "method", "path", "query", "headers", "request_body", "response", "complete"})
        seq = _int(r["seq"], "record.seq", 0, 10**9)
        if seq in seen:
            raise ReplayError("duplicate record seq")
        seen.add(seq)
        if not isinstance(r["t_ms"], (int, float)) or isinstance(r["t_ms"], bool) or not math.isfinite(r["t_ms"]) or r["t_ms"] < 0:
            raise ReplayError("record.t_ms invalid")
        if r["method"] not in METHODS:
            raise ReplayError("record.method not allowed")
        path = _str(r["path"], "record.path", 2048)
        if not path.startswith("/"):
            raise ReplayError("record.path must start with /")
        _pairs(r["query"], "record.query", 64, 64, 256)
        _pairs(r["headers"], "record.headers", 32, 64, 512)
        _body_schema(r["request_body"], "record.request_body")
        resp = _expect_keys(r["response"], "record.response", {"status", "headers", "body"})
        _int(resp["status"], "record.response.status", 100, 599)
        _pairs(resp["headers"], "record.response.headers", 32, 64, 512)
        _body_schema(resp["body"], "record.response.body")
        if not isinstance(r["complete"], bool):
            raise ReplayError("record.complete must be boolean")


def validate_environment(env: Any) -> None:
    """Environment snapshots are data: bounded, and free of forbidden keys or private paths."""
    import envsnap

    if not isinstance(env, dict) or set(env) - {"schema", "application", "dependencies", "hardware"}:
        raise ReplayError("environment: unexpected structure")
    if len(canonical_json(env)) > MAX_ENV_BYTES:
        raise ReplayError("environment: snapshot exceeds size limit")
    bad = envsnap.privacy_violations(env)
    if bad:
        raise ReplayError(f"environment: forbidden field or private path at {bad[0]}")


def build_fingerprint(project_dir: Path) -> str:
    """Deterministic digest of the project inputs that affect the build (no build outputs)."""
    h = hashlib.sha256()
    roots = ["src", "templates", "public", "contracts", "aurora.toml"]
    files: list[Path] = []
    for name in roots:
        p = project_dir / name
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files.extend(sorted(x for x in p.rglob("*") if x.is_file() and "__pycache__" not in x.parts))
    if len(files) > 20000:
        raise ReplayError("project too large to fingerprint")
    for f in sorted(files):
        rel = f.relative_to(project_dir).as_posix()
        h.update(rel.encode("utf-8") + b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Recorder: bounded ring (record count AND total bytes)
# ---------------------------------------------------------------------------

class Ring:
    def __init__(self, max_records: int, max_bytes: int) -> None:
        self.max_records = max_records
        self.max_bytes = max_bytes
        self._items: collections.deque[tuple[dict[str, Any], int]] = collections.deque()
        self._bytes = 0
        self.evicted = 0
        self.dropped_oversize = 0
        self._lock = threading.Lock()

    def add(self, record: Record) -> None:
        item = record.to_json()
        size = len(canonical_json(item))
        with self._lock:
            if size > self.max_bytes:
                self.dropped_oversize += 1
                return
            self._items.append((item, size))
            self._bytes += size
            while len(self._items) > self.max_records or self._bytes > self.max_bytes:
                _old, old_size = self._items.popleft()
                self._bytes -= old_size
                self.evicted += 1

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0
            self.evicted = 0
            self.dropped_oversize = 0

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [item for item, _ in self._items]


def make_payload(*, name: str, fingerprint: str, aurora_version: str, ring: Ring, policy: Policy,
                 rep: RedactionReport, profile: str, records: list[dict[str, Any]], record_origin: str,
                 environment: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = {
        "format": FORMAT,
        "version": FORMAT_VERSION,
        "build": {"name": name, "fingerprint": fingerprint, "aurora_version": aurora_version},
        "recorder": {
            "max_records": ring.max_records,
            "max_bytes": ring.max_bytes,
            "evicted": ring.evicted,
            "dropped_oversize": ring.dropped_oversize,
            "record_bodies": policy.record_bodies,
            "query_allow": sorted(policy.query_allow),
        },
        "clock": {"source": "monotonic_ms", "origin": record_origin},
        "random": "not_captured",
        "config": {"name": name, "profile": profile},
        "redaction": {
            "policy": "allowlist-v1",
            "sensitive_names": sorted(policy.sensitive_names),
            "removed_headers": sorted(rep.removed_headers),
            "redacted_query": sorted(rep.redacted_query),
            "excluded_bodies": rep.excluded_bodies,
            "redacted_body_keys": sorted(rep.redacted_body_keys),
            "redacted_path_segments": rep.redacted_path_segments,
        },
        "records": records,
    }
    if environment is not None:
        validate_environment(environment)  # refuse to write a snapshot that the reader would reject
        payload["environment"] = environment
    return payload


def write_bundle_atomic(path: Path, data: bytes) -> None:
    """0600 temp file in the destination directory, fsync, then rename. Never a partial bundle."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".aurora-replay-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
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


# ---------------------------------------------------------------------------
# Recording proxy (out-of-process; no change to the served app)
# ---------------------------------------------------------------------------

def _parse_hostport(raw: str, what: str, allow_ephemeral: bool = False) -> tuple[str, int]:
    host, _, port = raw.rpartition(":")
    if host not in ("127.0.0.1", "localhost") or not port.isdigit():
        raise ReplayError(f"{what} must be 127.0.0.1:<port>")
    p = int(port)
    lo = 0 if allow_ephemeral else 1
    if not lo <= p <= 65535:
        raise ReplayError(f"{what}: port out of range")
    return "127.0.0.1", p


class _ProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AuroraReplayProxy"
    sys_version = ""
    # Headers and body are written separately; without TCP_NODELAY the Nagle/delayed-ACK
    # interaction adds ~40 ms per exchange (measured in benchmarks/replay_overhead.py).
    disable_nagle_algorithm = True

    def log_message(self, fmt: str, *args: Any) -> None:  # keep stderr quiet
        return

    def _forward(self) -> None:
        srv: RecordingProxy = self.server  # type: ignore[assignment]
        length_raw = self.headers.get("Content-Length", "0")
        if not length_raw.isdigit() or int(length_raw) > MAX_REQUEST_BODY:
            self.send_error(413, "request body too large or invalid length")
            return
        body = self.rfile.read(int(length_raw)) if int(length_raw) else b""
        fwd_headers = [(k, v) for k, v in self.headers.items() if k.lower() not in HOP_BY_HOP and k.lower() != "host"]
        t0 = time.monotonic()
        conn = http.client.HTTPConnection(srv.upstream_host, srv.upstream_port, timeout=srv.upstream_timeout)
        try:
            conn.connect()
            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.request(self.command, self.path, body=body or None, headers=dict(fwd_headers))
            resp = conn.getresponse()
            data = resp.read(MAX_RESPONSE_BODY + 1)
            if len(data) > MAX_RESPONSE_BODY:
                self.send_error(502, "upstream response too large")
                return
            resp_headers = resp.getheaders()
            status = resp.status
        except (OSError, http.client.HTTPException):
            self.send_error(502, "upstream unavailable")
            return
        finally:
            conn.close()
        self.send_response(status)
        for k, v in resp_headers:
            if k.lower() not in HOP_BY_HOP and k.lower() != "content-length":
                self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        if srv.recording:
            with srv.lock:
                try:
                    rec = redact_exchange(
                        seq=srv.next_seq(), t_ms=(t0 - srv.origin) * 1000.0, method=self.command,
                        target=self.path, request_headers=[(k, v) for k, v in self.headers.items()],
                        request_body=body, status=status, response_headers=resp_headers,
                        response_body=data, policy=srv.policy, rep=srv.report,
                    )
                except ReplayError:
                    return  # an unrecordable exchange is dropped, never stored raw
                srv.ring.add(rec)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _forward


class RecordingProxy(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, listen: tuple[str, int], upstream: tuple[str, int], *, ring: Ring, policy: Policy,
                 recording: bool = True, upstream_timeout: float = 10.0) -> None:
        super().__init__(listen, _ProxyHandler)
        self.upstream_host, self.upstream_port = upstream
        self.ring = ring
        self.policy = policy
        self.recording = recording
        self.upstream_timeout = upstream_timeout
        self.report = RedactionReport()
        self.lock = threading.Lock()
        self.origin = time.monotonic()
        self._seq = 0
        self._seq_lock = threading.Lock()

    def next_seq(self) -> int:
        with self._seq_lock:
            s = self._seq
            self._seq += 1
            return s


def record_session(*, listen: str, upstream: str, out: Path | None, project_dir: Path, policy: Policy,
                   name: str, profile: str, ring: Ring, recording: bool, aurora_version: str,
                   stop_event: threading.Event | None = None, ready: Callable[[int], None] | None = None,
                   app_bin: Path | None = None) -> int:
    import envsnap

    proxy = RecordingProxy(_parse_hostport(listen, "--listen", allow_ephemeral=True), _parse_hostport(upstream, "--upstream"),
                           ring=ring, policy=policy, recording=recording)
    fingerprint = build_fingerprint(project_dir)
    environment = envsnap.snapshot(project=project_dir, app_bin=app_bin, profile=profile, aurora_version=aurora_version,
                                   fingerprint=fingerprint, name=name, version=None) if recording else None
    if ready:
        ready(proxy.server_address[1])
    t = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    t.start()
    if stop_event is None:
        stop_event = threading.Event()
    # SIGINT/SIGTERM stop the recorder cleanly and write the bundle. Installed explicitly
    # because background jobs may start with SIGINT ignored.
    if threading.current_thread() is threading.main_thread():
        handler = lambda _signum, _frame: stop_event.set()  # noqa: E731
        signal.signal(signal.SIGINT, handler)
        signal.signal(signal.SIGTERM, handler)
    try:
        stop_event.wait()
    finally:
        proxy.shutdown()
        proxy.server_close()
    if recording and out is not None:
        payload = make_payload(
            name=name, fingerprint=fingerprint, aurora_version=aurora_version, ring=ring,
            policy=policy, rep=proxy.report, profile=profile, records=ring.snapshot(),
            record_origin="recorder_start", environment=environment,
        )
        write_bundle_atomic(out, encode_bundle(payload))
    return len(ring.snapshot())


# ---------------------------------------------------------------------------
# Inspect (no execution; shows what will be shared)
# ---------------------------------------------------------------------------

def inspect_text(payload: dict[str, Any], data_len: int) -> str:
    rec = payload["recorder"]
    red = payload["redaction"]
    lines = [
        f"bundle format   : {payload['format']} v{payload['version']} ({data_len} bytes, checksum OK)",
        f"build           : {payload['build']['name']} aurora {payload['build']['aurora_version']}",
        f"build fingerprint: {payload['build']['fingerprint']}",
        f"profile         : {payload['config']['profile']}",
        f"records         : {len(payload['records'])} (ring {rec['max_records']} records / {rec['max_bytes']} bytes; evicted {rec['evicted']}, oversize dropped {rec['dropped_oversize']})",
        f"bodies recorded : {'opt-in (JSON, keys redacted)' if rec['record_bodies'] else 'excluded (default)'}",
        f"clock           : {payload['clock']['source']} from {payload['clock']['origin']}; random values: {payload['random']}",
        "redaction report:",
        f"  policy              : {red['policy']}",
        f"  sensitive names     : {', '.join(red['sensitive_names']) or '(none)'}",
        f"  headers removed     : {', '.join(red['removed_headers']) or '(none)'}",
        f"  query params redacted: {', '.join(red['redacted_query']) or '(none)'}",
        f"  path segments redacted: {red['redacted_path_segments']}",
        f"  bodies excluded     : {red['excluded_bodies']}",
        f"  body keys redacted  : {', '.join(red['redacted_body_keys']) or '(none)'}",
        "records:",
    ]
    for r in payload["records"]:
        flag = "complete" if r["complete"] else "INCOMPLETE"
        q = "?" + "&".join(f"{n}={v}" for n, v in r["query"]) if r["query"] else ""
        lines.append(f"  #{r['seq']:<4} t={r['t_ms']:>10.3f}ms {r['method']:<7} {r['path']}{q}  -> {r['response']['status']}  [{flag}]")
    if rec["evicted"] or rec["dropped_oversize"]:
        lines.append("WARNING: bundle is partial (ring evictions); replay of it cannot be MATCHED.")
    return "\n".join(lines)


def load_bundle(path: Path) -> tuple[dict[str, Any], bytes]:
    if not path.is_file():
        raise ReplayError(f"bundle not found: {path}")
    if path.stat().st_size > MAX_BUNDLE_BYTES:
        raise ReplayError("bundle exceeds size limit")
    data = path.read_bytes()
    return decode_bundle(data), data


# ---------------------------------------------------------------------------
# Isolated replay
# ---------------------------------------------------------------------------

APP_HOST = "127.0.0.1"
APP_PORT = 8080
REPLAY_TIMEOUT = 5.0
READY_TIMEOUT = 20.0


def isolation_available() -> bool:
    """A fresh user+network namespace with loopback up must be creatable. False on any other host."""
    if not hp.supports("network_isolation"):
        return False
    if shutil.which("unshare") is None or shutil.which("ip") is None:
        return False
    try:
        r = subprocess.run(["unshare", "-rn", "sh", "-c", "ip link set lo up"], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def _scrubbed_env(storage: Path, app_env: dict[str, str]) -> dict[str, str]:
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8"}
    env.update({
        "HOME": str(storage), "TMPDIR": str(storage), "XDG_CONFIG_HOME": str(storage / "config"),
        "XDG_DATA_HOME": str(storage / "data"), "XDG_CACHE_HOME": str(storage / "cache"),
    })
    env.update(app_env)
    return env


def _inner_replay(bundle_path: Path, app_bin: Path, app_cwd: Path, storage: Path, pub_dir: Path, profile: str,
                  limits: dict[str, Any]) -> dict[str, Any]:
    """Runs inside the network namespace. Returns records, a timeline and the limits it observed."""
    import supervisor as sv

    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.settimeout(2.0)
    try:
        probe.connect(("192.0.2.1", 80))
        raise ReplayError("network isolation failed: external connection succeeded")
    except OSError:
        pass
    finally:
        probe.close()

    observed = _observed_limits()
    enforced = _limits_enforced(limits, observed)
    if not enforced:
        raise ReplayError(f"requested limits not enforced: requested {limits}, observed {observed}")

    payload, _ = load_bundle(bundle_path)
    tl = sv.Timeline()
    env = _scrubbed_env(storage, {
        "AURORA_HOST": APP_HOST, "AURORA_PORT": str(APP_PORT),
        "AURORA_PUBLIC_DIR": str(pub_dir),
        "AURORA_DEV_MODE": "1" if profile == "dev" else "0",
    })
    app = subprocess.Popen([str(app_bin)], cwd=str(app_cwd), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tl.event("application_launch", sv.STARTED, "replay runner started the application")
    notes: list[str] = []
    results: list[dict[str, Any]] = []
    try:
        deadline = time.monotonic() + READY_TIMEOUT
        while True:
            if app.poll() is not None:
                code = app.returncode
                st, detail = sv._describe_exit(code)
                tl.event("application_process", st, f"exited before ready: {detail}")
                raise ReplayError("application exited before becoming ready (" + detail + ")")
            try:
                with socket.create_connection((APP_HOST, APP_PORT), timeout=0.5):
                    break
            except OSError:
                if time.monotonic() > deadline:
                    tl.event("runtime_ready", sv.TIMED_OUT, "application did not become ready")
                    raise ReplayError("application did not become ready")
                time.sleep(0.05)
        tl.event("runtime_ready", sv.COMPLETED, f"accepting connections on {APP_HOST}:{APP_PORT}")
        for r in payload["records"]:
            tl.event("request_replay", sv.STARTED, f"seq {r['seq']} {r['method']} {r['path']}")
            res = _replay_one(r)
            results.append(res)
            st = sv.FAILED if "error" in res["observed"] else sv.COMPLETED
            tl.event("request_replay", st, f"seq {r['seq']} -> {res['result']}", confirmed=True)
            s = sv.sample_tree(app.pid)
            if s is not None:
                s["t_s"] = tl.now()
                tl.sample(s)
        if app.poll() is None:
            tl.event("application_shutdown", sv.COMPLETED, "replay finished; runner stopped the application", confirmed=True)
        else:
            st, detail = sv._describe_exit(app.returncode)
            tl.event("application_process", st, f"exited during replay: {detail}", confirmed=True)
    finally:
        app.terminate()
        try:
            app.wait(timeout=5)
        except subprocess.TimeoutExpired:
            app.kill()
            app.wait()

    evicted = payload["recorder"]["evicted"] + payload["recorder"]["dropped_oversize"]
    if evicted:
        notes.append(f"bundle is partial: {evicted} earlier exchange(s) were not recorded")
    return {"records": results, "notes": notes, "timeline": tl.to_json(), "limits": {"requested": limits, "observed": observed, "enforced": True}}


def _observed_limits() -> dict[str, Any]:
    aff = hp.cpu_affinity()
    return {"address_space_bytes": hp.address_space_limit(),
            "affinity_cpus": len(aff) if isinstance(aff, list) else "UNKNOWN"}


def _limits_enforced(requested: dict[str, Any], observed: dict[str, Any]) -> bool:
    if requested.get("address_space_bytes") is not None and not isinstance(observed.get("address_space_bytes"), int):
        return False  # not observable means not enforced
    if requested.get("address_space_bytes") is not None and observed["address_space_bytes"] != requested["address_space_bytes"]:
        return False
    if requested.get("affinity_cpus") is not None and observed["affinity_cpus"] != requested["affinity_cpus"]:
        return False
    return True


def parse_size(text: str) -> int:
    """'512MiB', '1GiB', '256MB', '1048576' -> bytes. Bounded to [64 MiB, 64 GiB]."""
    m = re.fullmatch(r"(\d+)\s*(B|KiB|MiB|GiB|KB|MB|GB)?", text.strip())
    if not m:
        raise ReplayError(f"invalid size '{text}'")
    mult = {None: 1, "B": 1, "KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30,
            "KB": 10**3, "MB": 10**6, "GB": 10**9}[m.group(2)]
    val = int(m.group(1)) * mult
    if not (64 << 20) <= val <= (64 << 30):
        raise ReplayError("memory limit must be between 64 MiB and 64 GiB")
    return val


def _constraint_preexec(memory_bytes: int | None, cpus: int | None) -> Callable[[], None] | None:
    if memory_bytes is None and cpus is None:
        return None

    def apply() -> None:
        if memory_bytes is not None:
            hp.apply_address_space_limit(memory_bytes)
        if cpus is not None:
            hp.apply_cpu_affinity(cpus)

    return apply


def _replay_one(r: dict[str, Any]) -> dict[str, Any]:
    notes: list[str] = []
    complete = bool(r["complete"])
    if not complete:
        notes.append("recorded inputs are incomplete (redacted or excluded)")
    if r["request_body"]["state"] == "excluded" and r["request_body"]["length"] > 0:
        notes.append("request body excluded; sent without body")
    qs = urllib.parse.urlencode([(n, v) for n, v in r["query"] if v != REDACTED])
    target = r["path"] + ("?" + qs if qs else "")
    headers = {n: v for n, v in r["headers"]}
    body = None
    if r["request_body"]["state"] == "recorded":
        body = r["request_body"]["data"].encode("utf-8")
        headers["Content-Length"] = str(len(body))
    observed: dict[str, Any]
    try:
        conn = http.client.HTTPConnection(APP_HOST, APP_PORT, timeout=REPLAY_TIMEOUT)
        conn.request(r["method"], target, body=body, headers=headers)
        resp = conn.getresponse()
        resp.read(MAX_RESPONSE_BODY)
        observed = {"status": resp.status, "content_type": resp.getheader("Content-Type", "")}
        conn.close()
    except (OSError, http.client.HTTPException) as exc:
        observed = {"error": type(exc).__name__}
    expected = {
        "status": r["response"]["status"],
        "content_type": next((v for n, v in r["response"]["headers"] if n == "content-type"), None),
    }
    if "error" in observed:
        outcome = RESULT_INCONCLUSIVE if not complete else RESULT_DIVERGED
        notes.append("request failed: " + observed["error"])
    else:
        same = observed["status"] == expected["status"] and (
            expected["content_type"] is None or observed["content_type"].split(";")[0] == expected["content_type"].split(";")[0]
        )
        if same:
            outcome = RESULT_MATCHED if complete else RESULT_INCONCLUSIVE
        else:
            outcome = RESULT_DIVERGED if complete else RESULT_INCONCLUSIVE
            if not complete:
                notes.append("divergence reported as inconclusive because inputs were incomplete")
    return {"seq": r["seq"], "result": outcome, "expected": expected, "observed": observed, "notes": notes}


def aggregate(records: list[dict[str, Any]], partial: bool) -> str:
    results = {r["result"] for r in records}
    if RESULT_DIVERGED in results:
        return RESULT_DIVERGED
    if RESULT_INCONCLUSIVE in results or partial or not records:
        return RESULT_INCONCLUSIVE
    return RESULT_MATCHED


def _require_host(capability: str) -> None:
    try:
        hp.require(capability)
    except hp.PortabilityError as exc:
        raise ReplayError(f"replay refused: {exc}") from exc


def run_replay(*, bundle_path: Path, project_dir: Path, profile: str,
               build: Callable[[Path, str], tuple[Path, Path]], allow_build_drift: bool = False,
               memory_limit: int | None = None, cpu_limit: int | None = None,
               max_duration_s: float = 600.0, expectation: str | None = None,
               assertions: dict[int, int] | None = None) -> dict[str, Any]:
    import envsnap
    import reproduce as rc

    payload, data = load_bundle(bundle_path)
    bundle_sha = hashlib.sha256(data).hexdigest()
    if not isolation_available():
        raise ReplayError("replay blocked: network namespace isolation unavailable (needs unshare and ip)")
    # Fail closed: a requested limit that this host cannot enforce is refused, never silently dropped.
    if memory_limit is not None:
        _require_host("address_space_limit")
    if cpu_limit is not None:
        _require_host("cpu_affinity")
    if cpu_limit is not None:
        if not isinstance(cpu_limit, int) or cpu_limit < 1 or cpu_limit > (os.cpu_count() or 1):
            raise ReplayError("cpu limit must be a whole number of CPUs available on this host (fractional quotas are not enforceable here)")
        aff = hp.cpu_affinity()
        if isinstance(aff, list) and cpu_limit > len(aff):
            raise ReplayError("cpu limit exceeds the CPUs this process may use")
    if not 0 < max_duration_s <= 3600:
        raise ReplayError("max duration must be between 0 and 3600 seconds")
    actual_fp = build_fingerprint(project_dir)
    drift = actual_fp != payload["build"]["fingerprint"]
    if drift and not allow_build_drift:
        raise ReplayError("replay blocked: project does not match the bundle's build fingerprint "
                          "(use --allow-build-drift to replay anyway and report it)")
    app_bin, pub_dir = build(project_dir, profile)
    limits = {"address_space_bytes": memory_limit, "affinity_cpus": cpu_limit}
    storage = Path(tempfile.mkdtemp(prefix="aurora-replay-"))
    try:
        os.chmod(storage, 0o700)
        cmd = ["unshare", "-rn", sys.executable, "-I", str(Path(__file__).resolve()), "--inner",
               str(bundle_path.resolve()), str(app_bin.resolve()), str(project_dir.resolve()),
               str(storage), str(pub_dir.resolve()), profile, json.dumps(limits, sort_keys=True)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max_duration_s + 60,
                                  env=_scrubbed_env(storage, {}), cwd=str(storage),
                                  **hp.pre_exec_kwargs(_constraint_preexec(memory_limit, cpu_limit)))
        except subprocess.TimeoutExpired as exc:
            raise ReplayError(f"replay exceeded the {max_duration_s:g}s duration bound and was stopped") from exc
    finally:
        shutil.rmtree(storage, ignore_errors=True)
    if proc.returncode != 0:
        raise ReplayError("replay runner failed: " + (proc.stderr.strip().splitlines() or ["unknown error"])[-1])
    try:
        inner = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise ReplayError("replay runner produced no valid report") from exc
    partial = payload["recorder"]["evicted"] > 0 or payload["recorder"]["dropped_oversize"] > 0
    result = aggregate(inner["records"], partial)
    current_env = envsnap.snapshot(project=project_dir, app_bin=app_bin, profile=profile,
                                   aurora_version=payload["build"]["aurora_version"], fingerprint=actual_fp,
                                   name=payload["build"]["name"], version=None)
    out: dict[str, Any] = {
        "result": result,
        "bundle_sha256": bundle_sha,
        "build": {"expected": payload["build"]["fingerprint"], "actual": actual_fp, "drift": drift},
        "isolation": {"network_namespace": True, "external_connect": "refused", "storage": "private, removed after run",
                      "env": "scrubbed"},
        "limits": {"requested": {"address_space_bytes": memory_limit, "cpu_count": cpu_limit},
                   "enforced": inner["limits"]["enforced"], "observed": inner["limits"]["observed"],
                   "limitation": ("CPU affinity restricts cores only; it does not simulate another processor"
                                  if cpu_limit is not None else "none")},
        "records": inner["records"],
        "notes": inner["notes"],
        "timeline": inner["timeline"],
        "environment_comparison": rc.compare_environments(payload.get("environment"), current_env,
                                                          memory_limit_bytes=memory_limit, cpu_limit=cpu_limit),
    }
    if expectation is not None:
        out["verdict"] = rc.verdict(inner["records"], expectation, assertions)
    return out


_EXIT = {RESULT_MATCHED: 0, RESULT_DIVERGED: 1, RESULT_INCONCLUSIVE: 2}


def exit_code_for(result: str) -> int:
    return _EXIT[result]


# ---------------------------------------------------------------------------
# Regression test generation (aurora test --from-replay)
# ---------------------------------------------------------------------------

TEST_TEMPLATE = '''#!/usr/bin/env python3
"""Generated by `aurora test --from-replay` from a verified, redacted replay bundle.

Bundle sha256: {sha}
Expectation:   {expect}
Do not edit by hand; regenerate from the bundle instead.
"""

import hashlib
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
BUNDLE = HERE / "fixtures" / "{fixture}"
EXPECTED_SHA256 = "{sha}"
PROJECT = (HERE / "{project_rel}").resolve()
AURORA = pathlib.Path("{aurora_rel}")
WANT_EXIT = {want_exit}


def main() -> int:
    data = BUNDLE.read_bytes()
    if hashlib.sha256(data).hexdigest() != EXPECTED_SHA256:
        print("fixture bundle changed; regenerate the regression test", file=sys.stderr)
        return 2
    proc = subprocess.run(
        [sys.executable, str((HERE / AURORA).resolve()), "replay", "run", str(BUNDLE), "--project", str(PROJECT), "--profile", "dev"],
        check=False,
    )
    if proc.returncode != WANT_EXIT:
        print(f"replay exit {{proc.returncode}}, expected {{WANT_EXIT}} ({expect})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def generate_regression_test(*, bundle_path: Path, project_dir: Path, out_dir: Path, expect: str,
                             aurora_script: Path) -> Path:
    if expect not in ("reproduce", "fixed"):
        raise ReplayError("--expect must be 'reproduce' or 'fixed'")
    payload, data = load_bundle(bundle_path)
    sha = hashlib.sha256(data).hexdigest()
    fixture_name = f"{sha[:16]}.aurora"
    fixtures = out_dir / "fixtures"
    fixtures.mkdir(parents=True, exist_ok=True)
    (fixtures / fixture_name).write_bytes(data)
    test_path = out_dir / f"test_replay_{sha[:16]}.py"
    want_exit = exit_code_for(RESULT_MATCHED if expect == "reproduce" else RESULT_DIVERGED)
    text = TEST_TEMPLATE.format(
        sha=sha,
        fixture=fixture_name,
        expect=("bug reproduces: replay MATCHED" if expect == "reproduce" else "bug fixed: replay DIVERGED from recorded behaviour"),
        project_rel=os.path.relpath(project_dir.resolve(), out_dir.resolve()).replace("\\", "/"),
        aurora_rel=os.path.relpath(aurora_script.resolve(), out_dir.resolve()).replace("\\", "/"),
        want_exit=want_exit,
    )
    test_path.write_text(text, encoding="utf-8")
    return test_path


# ---------------------------------------------------------------------------
# Inner entry point (executed inside the network namespace only)
# ---------------------------------------------------------------------------

def _inner_main(argv: list[str]) -> int:
    bundle, app_bin, app_cwd, storage, pub_dir, profile, limits_json = argv
    sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I drops the script directory
    try:
        report = _inner_replay(Path(bundle), Path(app_bin), Path(app_cwd), Path(storage), Path(pub_dir), profile,
                               json.loads(limits_json))
    except ReplayError as exc:
        print(f"replay error: {exc}", file=sys.stderr)
        return 3
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--inner":
        raise SystemExit(_inner_main(sys.argv[2:]))
    raise SystemExit("replay.py is a library; use `aurora replay`")
