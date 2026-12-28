"""Shared aurora.toml manifest loader and strict unit parsers (stdlib only)."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_SIZE_RE = re.compile(r"^\s*(\d+)\s*(B|KB|MB|GB|KiB|MiB|GiB)?\s*$", re.IGNORECASE)
_DUR_RE = re.compile(r"^\s*(\d+)\s*(ms|s|m)\s*$", re.IGNORECASE)

_SIZE_MULT = {
    "": 1,
    "b": 1,
    "kb": 1000,
    "mb": 1000 * 1000,
    "gb": 1000 * 1000 * 1000,
    "kib": 1024,
    "mib": 1024 * 1024,
    "gib": 1024 * 1024 * 1024,
}


class ManifestError(Exception):
    pass


def parse_size_bytes(raw: str | int) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        if raw <= 0:
            raise ManifestError(f"size must be positive, got {raw}")
        return raw
    if not isinstance(raw, str):
        raise ManifestError(f"invalid size value: {raw!r}")
    m = _SIZE_RE.match(raw)
    if not m:
        raise ManifestError(f"invalid size format '{raw}' (expected e.g. '2MB', '512KB', '4096B')")
    num = int(m.group(1))
    unit = (m.group(2) or "b").lower()
    val = num * _SIZE_MULT[unit]
    if val <= 0 or val > 256 * 1024 * 1024:
        raise ManifestError(f"size '{raw}' ({val} bytes) out of allowed bounds (1..256 MiB)")
    return val


def parse_duration_ms(raw: str | int) -> int:
    if isinstance(raw, int) and not isinstance(raw, bool):
        if raw <= 0:
            raise ManifestError(f"duration must be positive, got {raw}")
        return raw
    if not isinstance(raw, str):
        raise ManifestError(f"invalid duration value: {raw!r}")
    m = _DUR_RE.match(raw)
    if not m:
        raise ManifestError(f"invalid duration format '{raw}' (expected e.g. '500ms', '5s', '1m')")
    num = int(m.group(1))
    unit = m.group(2).lower()
    mult = {"ms": 1, "s": 1000, "m": 60_000}[unit]
    val = num * mult
    if val <= 0 or val > 300_000:
        raise ManifestError(f"duration '{raw}' ({val} ms) out of allowed bounds (1..300000 ms)")
    return val


@dataclass
class PermissionsConfig:
    filesystem_read: list[str] = field(default_factory=lambda: ["./public"])
    filesystem_write: list[str] = field(default_factory=list)
    network: list[str] = field(default_factory=list)
    process: bool = False
    environment: list[str] = field(default_factory=list)


@dataclass
class LimitsConfig:
    request_size_bytes: int = 1024 * 1024
    request_timeout_ms: int = 15_000
    connections: int = 1024
    memory_mb: int = 256
    max_open_files: int = 4096


@dataclass
class AotConfig:
    enabled: bool = True
    minify_assets: bool = True
    embed_assets: bool = False
    embed_warn_bytes: int = 2 * 1024 * 1024
    static_pages: list[str] = field(default_factory=list)
    cache_dir: str = ".aurora-cache"


@dataclass
class FusionConfig:
    title: str = "Aurora App"
    width: int = 1024
    height: int = 720
    resizable: bool = True
    allowed_origins: list[str] = field(default_factory=lambda: ["http://127.0.0.1"])
    capabilities: list[str] = field(default_factory=list)
    icon: str = ""
    desktop_id: str = ""


@dataclass
class AuroraManifest:
    schema: int = 1
    name: str = "aurora-app"
    model: str = "fullstack"
    public_dir: str = "public"
    templates_dir: str = "templates"
    contracts_dir: str = "contracts"
    entry: str = "src/main.artha"
    permissions: PermissionsConfig = field(default_factory=PermissionsConfig)
    limits: LimitsConfig = field(default_factory=LimitsConfig)
    aot: AotConfig = field(default_factory=AotConfig)
    fusion: FusionConfig = field(default_factory=FusionConfig)
    raw: dict[str, Any] = field(default_factory=dict)
    source_path: Path | None = None


def load_manifest(project_dir: Path) -> AuroraManifest:
    path = project_dir / "aurora.toml"
    if not path.is_file():
        return AuroraManifest(name=project_dir.name)

    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"{path}: invalid TOML: {exc}") from exc

    schema = data.get("schema", 1)
    if schema != 1:
        raise ManifestError(f"{path}: unsupported schema version {schema!r} (expected 1)")

    srv = data.get("server", {})
    perm_raw = data.get("permissions", {})
    lim_raw = data.get("limits", {})
    aot_raw = data.get("aot", {})
    fusion_raw = data.get("fusion", {})

    perms = PermissionsConfig(
        filesystem_read=list(perm_raw.get("filesystem_read", ["./public"])),
        filesystem_write=list(perm_raw.get("filesystem_write", [])),
        network=list(perm_raw.get("network", [])),
        process=bool(perm_raw.get("process", False)),
        environment=list(perm_raw.get("environment", [])),
    )

    lim = LimitsConfig(
        request_size_bytes=parse_size_bytes(lim_raw.get("request_size", srv.get("max_body_bytes", 1024 * 1024))),
        request_timeout_ms=parse_duration_ms(lim_raw.get("request_timeout", srv.get("body_timeout_ms", 15_000))),
        connections=int(lim_raw.get("connections", srv.get("max_connections", 1024))),
        memory_mb=int(lim_raw.get("memory_mb", 256)),
        max_open_files=int(lim_raw.get("max_open_files", 4096)),
    )
    if lim.connections < 1 or lim.connections > 65536:
        raise ManifestError(f"{path}: limits.connections={lim.connections} out of bounds (1..65536)")
    if lim.memory_mb < 16 or lim.memory_mb > 65536:
        raise ManifestError(f"{path}: limits.memory_mb={lim.memory_mb} out of bounds (16..65536)")
    if lim.max_open_files < lim.connections or lim.max_open_files > 1_048_576:
        raise ManifestError(
            f"{path}: limits.max_open_files={lim.max_open_files} must be >= limits.connections ({lim.connections})"
        )

    aot = AotConfig(
        enabled=bool(aot_raw.get("enabled", True)),
        minify_assets=bool(aot_raw.get("minify_assets", True)),
        embed_assets=bool(aot_raw.get("embed_assets", False)),
        embed_warn_bytes=parse_size_bytes(aot_raw.get("embed_warn_bytes", "2MB")),
        static_pages=list(aot_raw.get("static_pages", [])),
        cache_dir=str(aot_raw.get("cache_dir", ".aurora-cache")),
    )

    fusion = FusionConfig(
        title=str(fusion_raw.get("title", data.get("name", project_dir.name))),
        width=int(fusion_raw.get("width", 1024)),
        height=int(fusion_raw.get("height", 720)),
        resizable=bool(fusion_raw.get("resizable", True)),
        allowed_origins=list(fusion_raw.get("allowed_origins", ["http://127.0.0.1"])),
        capabilities=list(fusion_raw.get("capabilities", [])),
        icon=str(fusion_raw.get("icon", "")),
        desktop_id=str(fusion_raw.get("desktop_id", "")),
    )

    return AuroraManifest(
        schema=schema,
        name=str(data.get("name", project_dir.name)),
        model=str(data.get("model", "fullstack")),
        public_dir=str(srv.get("public_dir", "public")),
        templates_dir=str(srv.get("templates_dir", "templates")),
        contracts_dir=str(data.get("contracts", {}).get("dir", "contracts")),
        entry=str(srv.get("entry", "src/main.artha")),
        permissions=perms,
        limits=lim,
        aot=aot,
        fusion=fusion,
        raw=data,
        source_path=path,
    )
