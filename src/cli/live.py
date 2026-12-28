"""Aurora Live — explicit state ownership contract validator & Artha dispatch codegen.

Uses ZERO variable-name heuristics. Every [live.state.<name>] entry must explicitly
declare scope, visibility, mutability, and requires_auth.
Generates static integer Action-ID allowlist code compatible with arthac 0.2.0.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

VALID_STATE_SCOPES = frozenset({"REQUEST", "SESSION", "COMPONENT", "APP_SHARED", "BROWSER"})
VALID_VISIBILITY = frozenset({"public", "private"})
VALID_MUTABILITY = frozenset({"read_only", "read_write"})
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class LiveError(Exception):
    pass


@dataclass
class LiveStateContract:
    name: str
    scope: str
    visibility: str
    mutability: str
    requires_auth: bool


@dataclass
class LiveAction:
    name: str
    action_id: int
    mutates: bool = True
    csrf_required: bool = True
    requires_auth: bool = False
    state_scope: str = "SESSION"
    target: str = ""
    swap: str = "inner"


@dataclass
class LiveSpec:
    actions: list[LiveAction] = field(default_factory=list)
    state_fields: dict[str, LiveStateContract] = field(default_factory=dict)


def load_live_spec(manifest_raw: dict[str, object]) -> tuple[LiveSpec, list[str]]:
    errors: list[str] = []
    live_raw = manifest_raw.get("live", {})
    if not isinstance(live_raw, dict):
        return LiveSpec(), ["[live] section must be a table"]

    spec = LiveSpec()
    seen_ids: set[int] = set()
    seen_names: set[str] = set()

    state_raw = live_raw.get("state", {})
    if isinstance(state_raw, dict):
        for sname, cfg in sorted(state_raw.items()):
            if not _IDENT_RE.match(sname):
                errors.append(f"live.state.{sname}: invalid identifier")
                continue
            if not isinstance(cfg, dict):
                errors.append(
                    f"live.state.{sname}: must be an explicit table declaring scope, visibility, mutability, and requires_auth (shorthand strings removed)"
                )
                continue
            for req_key in ("scope", "visibility", "mutability", "requires_auth"):
                if req_key not in cfg:
                    errors.append(f"live.state.{sname}: missing required contract field '{req_key}'")
            if any(req_key not in cfg for req_key in ("scope", "visibility", "mutability", "requires_auth")):
                continue

            scope_s = str(cfg["scope"]).upper()
            vis_s = str(cfg["visibility"]).lower()
            mut_s = str(cfg["mutability"]).lower()
            req_auth = bool(cfg["requires_auth"])

            if scope_s not in VALID_STATE_SCOPES:
                errors.append(f"live.state.{sname}: invalid scope '{scope_s}' (expected one of {sorted(VALID_STATE_SCOPES)})")
                continue
            if vis_s not in VALID_VISIBILITY:
                errors.append(f"live.state.{sname}: invalid visibility '{vis_s}' (expected 'public' or 'private')")
                continue
            if mut_s not in VALID_MUTABILITY:
                errors.append(f"live.state.{sname}: invalid mutability '{mut_s}' (expected 'read_only' or 'read_write')")
                continue

            # Explicit contract-based isolation rules (NO variable-name regex heuristics!).
            if scope_s == "APP_SHARED" and vis_s == "private":
                errors.append(
                    f"live.state.{sname}: APP_SHARED state cannot have visibility = 'private'; use SESSION, COMPONENT, or REQUEST"
                )
                continue
            if scope_s == "APP_SHARED" and req_auth:
                errors.append(
                    f"live.state.{sname}: APP_SHARED state cannot set requires_auth = true; per-user authenticated state must use SESSION or REQUEST"
                )
                continue
            if scope_s == "BROWSER" and vis_s == "private" and req_auth:
                errors.append(
                    f"live.state.{sname}: authenticated private state must not rely on BROWSER-local storage"
                )
                continue

            spec.state_fields[sname] = LiveStateContract(
                name=sname,
                scope=scope_s,
                visibility=vis_s,
                mutability=mut_s,
                requires_auth=req_auth,
            )

    actions_raw = live_raw.get("actions", {})
    if isinstance(actions_raw, dict):
        for aname, adata in sorted(actions_raw.items()):
            if not _IDENT_RE.match(aname):
                errors.append(f"live.actions.{aname}: invalid identifier")
                continue
            if aname in seen_names:
                errors.append(f"live.actions.{aname}: duplicate action name")
                continue
            if not isinstance(adata, dict):
                errors.append(f"live.actions.{aname}: expected table")
                continue
            aid = int(adata.get("id", 0))
            if aid <= 0:
                errors.append(f"live.actions.{aname}: action id must be a positive integer")
                continue
            if aid in seen_ids:
                errors.append(f"live.actions.{aname}: duplicate action id {aid}")
                continue
            mutates = bool(adata.get("mutates", True))
            csrf = bool(adata.get("csrf_required", mutates))
            req_auth = bool(adata.get("requires_auth", False))
            scope_s = str(adata.get("scope", "SESSION")).upper()
            if mutates and not csrf:
                errors.append(f"live.actions.{aname}: mutating Live action must enforce csrf_required = true")
            if scope_s not in VALID_STATE_SCOPES:
                errors.append(f"live.actions.{aname}: invalid state scope '{scope_s}'")
            seen_ids.add(aid)
            seen_names.add(aname)
            spec.actions.append(LiveAction(
                name=aname,
                action_id=aid,
                mutates=mutates,
                csrf_required=csrf,
                requires_auth=req_auth,
                state_scope=scope_s,
                target=str(adata.get("target", "")),
                swap=str(adata.get("swap", "inner")),
            ))
    return spec, errors


def generate_artha_live_dispatch(spec: LiveSpec) -> str:
    """Emits verified arthac 0.2.0 Action-ID constants & static allowlist lookup."""
    lines = [
        "// GENERATED BY aurora live — DO NOT EDIT.",
        "// Strict integer Action-ID allowlist (no dynamic native function calls).",
        "",
    ]
    for a in sorted(spec.actions, key=lambda x: x.action_id):
        lines.append(f"pub const int LIVE_ACTION_{a.name.upper()} = {a.action_id}")
    lines.append("")
    lines.append("pub fn bool live_action_is_allowed(int action_id):")
    for a in sorted(spec.actions, key=lambda x: x.action_id):
        lines.append(f"    if(action_id == {a.action_id}):")
        lines.append("        return true")
    lines.append("    return false")
    lines.append("")
    lines.append("pub fn bool live_action_requires_csrf(int action_id):")
    for a in sorted(spec.actions, key=lambda x: x.action_id):
        if a.csrf_required:
            lines.append(f"    if(action_id == {a.action_id}):")
            lines.append("        return true")
    lines.append("    return false")
    lines.append("")
    lines.append("pub fn bool live_action_requires_auth(int action_id):")
    for a in sorted(spec.actions, key=lambda x: x.action_id):
        if a.requires_auth:
            lines.append(f"    if(action_id == {a.action_id}):")
            lines.append("        return true")
    lines.append("    return false")
    lines.append("")
    return "\n".join(lines)


def page_needs_live_runtime(html_text: str) -> bool:
    return "data-aurora-action=" in html_text or "data-aurora-form=" in html_text
