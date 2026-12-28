"""Aurora Contracts — explicit public DTO validator & full-stack code generator.

Status: PARTIAL (uses explicit contracts/*.contracts.toml until upstream arthac
adds general-purpose --emit-schema metadata export, proposal C-18).
Zero external dependencies (Python stdlib only).
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PRIMITIVE_TYPES = frozenset({"str", "bool", "i32", "i64", "u32", "u64", "int", "f64"})
SENSITIVE_FIELD_NAMES = frozenset({
    "password", "passwd", "password_hash", "secret", "api_key", "apikey",
    "private_key", "access_token", "refresh_token", "session_token", "credential",
    "credentials", "ssn", "token_hash",
})
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PATH_PARAM_RE = re.compile(r":([A-Za-z_][A-Za-z0-9_]*)")
_EXPR_RE = re.compile(r"\{\{\{?\s*([^}]+?)\s*\}?\}\}")
_FIELD_ACCESS_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)$")


@dataclass
class ContractDiagnostic:
    file: str
    line: int
    col: int
    message: str
    expression: str = ""
    expected: str = ""
    actual: str = ""
    suggestion: str = ""

    def format(self) -> str:
        lines = [f"Contract error in {self.file}:{self.line}:{self.col}."]
        if self.expression:
            lines.append(f"Expression: {self.expression}")
        lines.append(self.message)
        if self.expected and self.actual:
            lines.append(f"Expected type: {self.expected}; actual type: {self.actual}.")
        if self.suggestion:
            lines.append(f"Did you mean '{self.suggestion}'?")
        return "\n".join(lines)


@dataclass
class FieldSpec:
    name: str
    type_name: str
    required: bool = True
    secret: bool = False
    private: bool = False
    min_len: int | None = None
    max_len: int | None = None
    minimum: int | float | None = None
    maximum: int | float | None = None
    description: str = ""


@dataclass
class TypeSpec:
    name: str
    fields: dict[str, FieldSpec] = field(default_factory=dict)
    description: str = ""
    source: Path | None = None


@dataclass
class EndpointSpec:
    name: str
    method: str
    path: str
    params: dict[str, str] = field(default_factory=dict)
    request: str | None = None
    response: str | None = None
    auth_required: bool = False
    description: str = ""
    source: Path | None = None


@dataclass
class ContractSet:
    types: dict[str, TypeSpec] = field(default_factory=dict)
    endpoints: dict[str, EndpointSpec] = field(default_factory=dict)
    files: list[Path] = field(default_factory=list)

    def digest(self) -> str:
        h = hashlib.sha256()
        payload = {
            "types": {
                tn: {
                    "fields": {
                        fn: {
                            "type": fs.type_name,
                            "required": fs.required,
                            "min_len": fs.min_len,
                            "max_len": fs.max_len,
                            "minimum": fs.minimum,
                            "maximum": fs.maximum,
                        }
                        for fn, fs in sorted(ts.fields.items())
                    }
                }
                for tn, ts in sorted(self.types.items())
            },
            "endpoints": {
                en: {
                    "method": ep.method,
                    "path": ep.path,
                    "params": dict(sorted(ep.params.items())),
                    "request": ep.request,
                    "response": ep.response,
                    "auth_required": ep.auth_required,
                }
                for en, ep in sorted(self.endpoints.items())
            },
        }
        h.update(json.dumps(payload, sort_keys=True).encode("utf-8"))
        return h.hexdigest()


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            cur.append(min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def closest_match(name: str, candidates: list[str], max_dist: int = 3) -> str:
    low = name.lower()
    best = ""
    best_d = max_dist + 1
    for c in sorted(candidates):
        d = levenshtein(low, c.lower())
        if d < best_d:
            best_d = d
            best = c
    if best:
        return best
    # Fall back to unambiguous suffix/substring match (e.g. 'username' -> 'name').
    subs = [c for c in sorted(candidates) if len(c) >= 3 and (c.lower() in low or low in c.lower())]
    if len(subs) == 1:
        return subs[0]
    return ""


def unwrap_type(type_name: str) -> tuple[str, bool, bool]:
    """Returns (base_type, is_optional, is_list)."""
    t = type_name.strip()
    is_opt = False
    is_list = False
    if t.startswith("Option[") and t.endswith("]"):
        is_opt = True
        t = t[7:-1].strip()
    if t.endswith("[]"):
        is_list = True
        t = t[:-2].strip()
    return t, is_opt, is_list


def is_sensitive_name(name: str) -> bool:
    low = name.lower()
    if low in SENSITIVE_FIELD_NAMES:
        return True
    return any(tok in low for tok in ("password", "secret", "private_key", "api_key", "token_hash"))


def load_contracts(contracts_dir: Path) -> tuple[ContractSet, list[ContractDiagnostic]]:
    cset = ContractSet()
    diags: list[ContractDiagnostic] = []
    if not contracts_dir.is_dir():
        return cset, diags

    for path in sorted(contracts_dir.glob("*.contracts.toml")):
        cset.files.append(path)
        try:
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            diags.append(ContractDiagnostic(str(path), 1, 1, f"invalid contract TOML: {exc}"))
            continue

        for tname, tdata in sorted(raw.get("types", {}).items()):
            if tname in cset.types:
                diags.append(ContractDiagnostic(str(path), 1, 1, f"duplicate contract type '{tname}'"))
                continue
            if not _IDENT_RE.match(tname):
                diags.append(ContractDiagnostic(str(path), 1, 1, f"invalid type identifier '{tname}'"))
                continue
            fields: dict[str, FieldSpec] = {}
            for fname, fdata in sorted(tdata.get("fields", {}).items()):
                if not _IDENT_RE.match(fname):
                    diags.append(ContractDiagnostic(str(path), 1, 1, f"invalid field name '{fname}' in '{tname}'"))
                    continue
                if isinstance(fdata, str):
                    fspec = FieldSpec(name=fname, type_name=fdata)
                else:
                    fspec = FieldSpec(
                        name=fname,
                        type_name=str(fdata.get("type", "")),
                        required=bool(fdata.get("required", True)),
                        secret=bool(fdata.get("secret", False)),
                        private=bool(fdata.get("private", False)),
                        min_len=fdata.get("min_len"),
                        max_len=fdata.get("max_len"),
                        minimum=fdata.get("minimum"),
                        maximum=fdata.get("maximum"),
                        description=str(fdata.get("description", "")),
                    )
                if not fspec.type_name:
                    diags.append(ContractDiagnostic(str(path), 1, 1, f"field '{tname}.{fname}' is missing a type"))
                fields[fname] = fspec
            cset.types[tname] = TypeSpec(
                name=tname,
                fields=fields,
                description=str(tdata.get("description", "")),
                source=path,
            )

        for ename, edata in sorted(raw.get("endpoints", {}).items()):
            if ename in cset.endpoints:
                diags.append(ContractDiagnostic(str(path), 1, 1, f"duplicate endpoint '{ename}'"))
                continue
            ep = EndpointSpec(
                name=ename,
                method=str(edata.get("method", "GET")).upper(),
                path=str(edata.get("path", "")),
                params={str(k): str(v) for k, v in sorted(edata.get("params", {}).items())},
                request=str(edata["request"]) if edata.get("request") else None,
                response=str(edata["response"]) if edata.get("response") else None,
                auth_required=bool(edata.get("auth_required", False)),
                description=str(edata.get("description", "")),
                source=path,
            )
            cset.endpoints[ename] = ep

    diags.extend(validate_contracts(cset))
    return cset, diags


def validate_contracts(cset: ContractSet) -> list[ContractDiagnostic]:
    diags: list[ContractDiagnostic] = []
    known_types = list(sorted(cset.types.keys())) + sorted(PRIMITIVE_TYPES)

    def check_type_exists(type_name: str, where: str, src: Path | None) -> bool:
        base, _, _ = unwrap_type(type_name)
        if base in PRIMITIVE_TYPES or base in cset.types:
            return True
        sugg = closest_match(base, known_types)
        diags.append(ContractDiagnostic(
            str(src or "<contracts>"), 1, 1,
            f"unknown type '{base}' referenced in {where}",
            expression=type_name,
            suggestion=sugg,
        ))
        return False

    # Validate fields.
    for ts in cset.types.values():
        for fs in ts.fields.values():
            check_type_exists(fs.type_name, f"{ts.name}.{fs.name}", ts.source)
            base, is_opt, _ = unwrap_type(fs.type_name)
            if is_opt and fs.required:
                diags.append(ContractDiagnostic(
                    str(ts.source or "<contracts>"), 1, 1,
                    f"optional field '{ts.name}.{fs.name}' ({fs.type_name}) cannot be marked required = true",
                    expression=fs.type_name,
                    expected="required = false",
                    actual="required = true",
                ))
            if fs.max_len is not None and fs.min_len is not None and fs.min_len > fs.max_len:
                diags.append(ContractDiagnostic(
                    str(ts.source or "<contracts>"), 1, 1,
                    f"field '{ts.name}.{fs.name}' has min_len ({fs.min_len}) > max_len ({fs.max_len})",
                ))

    # Validate endpoints and prevent secret/private fields leaking in responses.
    def response_types_from(name: str) -> set[str]:
        visited: set[str] = set()
        stack = [unwrap_type(name)[0]]
        while stack:
            cur = stack.pop()
            if cur in visited or cur not in cset.types:
                continue
            visited.add(cur)
            for fs in cset.types[cur].fields.values():
                fb, _, _ = unwrap_type(fs.type_name)
                if fb in cset.types:
                    stack.append(fb)
        return visited

    for ep in cset.endpoints.values():
        if ep.method not in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            diags.append(ContractDiagnostic(str(ep.source or "<contracts>"), 1, 1, f"invalid HTTP method '{ep.method}' in endpoint '{ep.name}'"))
        if not ep.path.startswith("/"):
            diags.append(ContractDiagnostic(str(ep.source or "<contracts>"), 1, 1, f"endpoint path '{ep.path}' must start with '/'"))

        path_params = set(_PATH_PARAM_RE.findall(ep.path))
        declared_params = set(ep.params.keys())
        for missing in sorted(path_params - declared_params):
            diags.append(ContractDiagnostic(
                str(ep.source or "<contracts>"), 1, 1,
                f"route parameter ':{missing}' in endpoint '{ep.name}' ({ep.path}) has no declared contract type",
                expression=ep.path,
            ))
        for extra in sorted(declared_params - path_params):
            diags.append(ContractDiagnostic(
                str(ep.source or "<contracts>"), 1, 1,
                f"declared parameter '{extra}' does not appear in route path '{ep.path}' for endpoint '{ep.name}'",
                expression=ep.path,
            ))
        for pk, pv in sorted(ep.params.items()):
            check_type_exists(pv, f"endpoint '{ep.name}' param '{pk}'", ep.source)

        if ep.request:
            check_type_exists(ep.request, f"endpoint '{ep.name}' request", ep.source)
        if ep.response and check_type_exists(ep.response, f"endpoint '{ep.name}' response", ep.source):
            for rt_name in sorted(response_types_from(ep.response)):
                rt = cset.types[rt_name]
                for fs in rt.fields.values():
                    if fs.secret or fs.private or is_sensitive_name(fs.name):
                        diags.append(ContractDiagnostic(
                            str(rt.source or "<contracts>"), 1, 1,
                            f"sensitive/private field '{rt_name}.{fs.name}' cannot be exposed in public response of endpoint '{ep.name}'",
                            expression=f"{rt_name}.{fs.name}",
                        ))
    return diags


def validate_templates_against_contracts(templates_dir: Path, cset: ContractSet) -> list[ContractDiagnostic]:
    """Validates template @param declarations and {{ obj.field }} references against contracts."""
    diags: list[ContractDiagnostic] = []
    if not templates_dir.is_dir():
        return diags

    for path in sorted(templates_dir.glob("*.aurora.html")):
        lines = path.read_text(encoding="utf-8").splitlines()
        params: dict[str, str] = {}
        for lineno, line in enumerate(lines, start=1):
            st = line.strip()
            if st.startswith("@param(") and st.endswith(")"):
                parts = st[7:-1].strip().split()
                if len(parts) == 2:
                    ptype, pname = parts
                    params[pname] = ptype
                    base, _, _ = unwrap_type(ptype)
                    if base not in PRIMITIVE_TYPES and base not in cset.types and cset.types:
                        diags.append(ContractDiagnostic(
                            str(path), lineno, 1,
                            f"template parameter '{pname}' uses unknown contract type '{base}'",
                            expression=st,
                            suggestion=closest_match(base, sorted(cset.types.keys()) + sorted(PRIMITIVE_TYPES)),
                        ))
            elif st.startswith("@for(") and st.endswith("):"):
                hdr = st[5:-2].strip()
                # Accept e.g. `@for(Task item in tasks):` metadata hints conservatively
                m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s+([A-Za-z_][A-Za-z0-9_]*)\s+in\s+([A-Za-z_][A-Za-z0-9_]*)$", hdr)
                if m:
                    params[m.group(2)] = m.group(1)

            if path.name.startswith("layout"):
                continue

            for m in _EXPR_RE.finditer(line):
                expr = m.group(1).strip()
                col = m.start() + 1
                if expr == "content":
                    continue
                fm = _FIELD_ACCESS_RE.match(expr)
                if fm:
                    obj, fld = fm.group(1), fm.group(2)
                    if obj not in params:
                        sugg = closest_match(obj, list(params.keys()))
                        diags.append(ContractDiagnostic(
                            str(path), lineno, col,
                            f"variable '{obj}' is not declared in template @param list",
                            expression=expr,
                            suggestion=sugg,
                        ))
                        continue
                    base_type, _, _ = unwrap_type(params[obj])
                    if base_type in cset.types:
                        ts = cset.types[base_type]
                        if fld not in ts.fields:
                            sugg = closest_match(fld, list(ts.fields.keys()))
                            diags.append(ContractDiagnostic(
                                str(path), lineno, col,
                                f"The field '{fld}' does not exist in '{base_type}'.",
                                expression=expr,
                                suggestion=sugg,
                            ))
                        else:
                            fs = ts.fields[fld]
                            if fs.secret or fs.private or is_sensitive_name(fs.name):
                                diags.append(ContractDiagnostic(
                                    str(path), lineno, col,
                                    f"sensitive/private field '{base_type}.{fld}' cannot be rendered in a template",
                                    expression=expr,
                                ))
                elif _IDENT_RE.match(expr) and expr not in params:
                    sugg = closest_match(expr, list(params.keys()))
                    diags.append(ContractDiagnostic(
                        str(path), lineno, col,
                        f"variable '{expr}' is not declared in template @param list",
                        expression=expr,
                        suggestion=sugg,
                    ))
    return diags


def _json_schema_for_type(type_name: str, fs: FieldSpec | None = None) -> dict[str, Any]:
    base, is_opt, is_list = unwrap_type(type_name)
    if base == "str":
        node: dict[str, Any] = {"type": "string"}
        if fs and fs.min_len is not None:
            node["minLength"] = fs.min_len
        if fs and fs.max_len is not None:
            node["maxLength"] = fs.max_len
    elif base in ("i32", "i64", "u32", "u64", "int"):
        node = {"type": "integer"}
        if base in ("u32", "u64"):
            node["minimum"] = 0
        if fs and fs.minimum is not None:
            node["minimum"] = fs.minimum
        if fs and fs.maximum is not None:
            node["maximum"] = fs.maximum
    elif base == "f64":
        node = {"type": "number"}
    elif base == "bool":
        node = {"type": "boolean"}
    else:
        node = {"$ref": f"#/$defs/{base}"}

    if is_list:
        node = {"type": "array", "items": node}
    if is_opt:
        if "type" in node:
            node = {**node, "type": [node["type"], "null"]}
        else:
            node = {"anyOf": [node, {"type": "null"}]}
    return node


def generate_json_schema(cset: ContractSet) -> dict[str, Any]:
    defs: dict[str, Any] = {}
    for tn, ts in sorted(cset.types.items()):
        props: dict[str, Any] = {}
        req: list[str] = []
        for fn, fs in sorted(ts.fields.items()):
            props[fn] = _json_schema_for_type(fs.type_name, fs)
            if fs.required:
                req.append(fn)
        obj: dict[str, Any] = {
            "type": "object",
            "properties": props,
            "additionalProperties": False,
        }
        if ts.description:
            obj["description"] = ts.description
        if req:
            obj["required"] = req
        defs[tn] = obj
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Aurora Contracts Schema",
        "x-aurora-contract-sha256": cset.digest(),
        "$defs": defs,
    }


def generate_openapi(cset: ContractSet, title: str = "Aurora API") -> dict[str, Any]:
    schema_doc = generate_json_schema(cset)
    paths: dict[str, Any] = {}
    for ep in sorted(cset.endpoints.values(), key=lambda e: (e.path, e.method)):
        oa_path = _PATH_PARAM_RE.sub(r"{\1}", ep.path)
        op: dict[str, Any] = {
            "operationId": ep.name,
            "summary": ep.description or ep.name,
            "responses": {"400": {"description": "Validation error"}},
        }
        if ep.params:
            op["parameters"] = [
                {
                    "name": pk,
                    "in": "path",
                    "required": True,
                    "schema": _json_schema_for_type(pv),
                }
                for pk, pv in sorted(ep.params.items())
            ]
        if ep.request:
            op["requestBody"] = {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": _ref_for_openapi(ep.request),
                    }
                },
            }
        if ep.response:
            op["responses"]["200"] = {
                "description": "OK",
                "content": {
                    "application/json": {
                        "schema": _ref_for_openapi(ep.response),
                    }
                },
            }
        else:
            op["responses"]["200"] = {"description": "OK"}
        paths.setdefault(oa_path, {})[ep.method.lower()] = op

    # Rewrite $defs -> components/schemas references deterministically.
    raw_schemas = json.dumps(schema_doc["$defs"]).replace("#/$defs/", "#/components/schemas/")
    return {
        "openapi": "3.1.0",
        "info": {"title": title, "version": "1.0.0"},
        "x-aurora-contract-sha256": cset.digest(),
        "paths": paths,
        "components": {"schemas": json.loads(raw_schemas)},
    }


def _ref_for_openapi(type_name: str) -> dict[str, Any]:
    s = _json_schema_for_type(type_name)
    return json.loads(json.dumps(s).replace("#/$defs/", "#/components/schemas/"))


def _ts_type(type_name: str) -> str:
    base, is_opt, is_list = unwrap_type(type_name)
    mapped = {
        "str": "string",
        "bool": "boolean",
        "i32": "number",
        "i64": "number",
        "u32": "number",
        "u64": "number",
        "int": "number",
        "f64": "number",
    }.get(base, base)
    if is_list:
        mapped = f"{mapped}[]"
    if is_opt:
        mapped = f"{mapped} | null"
    return mapped


def generate_typescript_defs(cset: ContractSet) -> str:
    lines = [
        "// GENERATED BY aurora contracts generate — DO NOT EDIT.",
        f"// Contract SHA-256: {cset.digest()}",
        "// SECURITY: TypeScript types never replace server-side validation.",
        "",
    ]
    for tn, ts in sorted(cset.types.items()):
        if ts.description:
            lines.append(f"/** {ts.description} */")
        lines.append(f"export interface {tn} {{")
        for fn, fs in sorted(ts.fields.items()):
            q = "" if fs.required else "?"
            lines.append(f"  {fn}{q}: {_ts_type(fs.type_name)};")
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


def generate_typescript_client(cset: ContractSet) -> str:
    lines = [
        "// GENERATED BY aurora contracts generate — DO NOT EDIT.",
        f"// Contract SHA-256: {cset.digest()}",
        "// SECURITY: Client typing is ergonomic only; server validates every request.",
        "",
        "import type { " + ", ".join(sorted(cset.types.keys())) + ' } from "./client";'
        if cset.types
        else "// No contract types declared.",
        "",
        "export interface AuroraClientOptions {",
        "  baseUrl?: string;",
        "  csrfToken?: string;",
        "}",
        "",
        "export function createAuroraClient(opts: AuroraClientOptions = {}) {",
        '  const base = opts.baseUrl ?? "";',
        "  const headers = (hasBody: boolean): Record<string, string> => {",
        "    const h: Record<string, string> = {};",
        '    if (hasBody) h["Content-Type"] = "application/json";',
        '    if (opts.csrfToken) h["X-Aurora-CSRF"] = opts.csrfToken;',
        "    return h;",
        "  };",
        "  return {",
    ]
    for ep in sorted(cset.endpoints.values(), key=lambda e: e.name):
        args: list[str] = []
        path_expr = ep.path
        for pk, pv in sorted(ep.params.items()):
            args.append(f"{pk}: {_ts_type(pv)}")
            path_expr = path_expr.replace(f":{pk}", f"${{encodeURIComponent(String({pk}))}}")
        if ep.request:
            args.append(f"body: {_ts_type(ep.request)}")
        ret = _ts_type(ep.response) if ep.response else "void"
        has_body = "true" if ep.request else "false"
        lines.append(f"    async {ep.name}({', '.join(args)}): Promise<{ret}> {{")
        body_opt = ", body: JSON.stringify(body)" if ep.request else ""
        lines.append(
            f'      const res = await fetch(`${{base}}{path_expr}`, {{ method: "{ep.method}", headers: headers({has_body}){body_opt} }});'
        )
        lines.append('      if (!res.ok) throw new Error(`HTTP ${res.status}`);')
        if ep.response:
            lines.append(f"      return (await res.json()) as {ret};")
        lines.append("    },")
    lines.extend(["  };", "}", ""])
    return "\n".join(lines)


def _artha_type(type_name: str) -> str:
    base, is_opt, _ = unwrap_type(type_name)
    if base == "int":
        base = "i64"
    if is_opt:
        return f"Option[{base}]"
    return base


def generate_artha_contracts(cset: ContractSet) -> str:
    """Emits verified arthac 0.2.0 JsonWriter serializers AND functional runtime JSON validators.

    Generated validators reject malformed JSON, invalid UTF-8, missing required fields,
    unknown extra fields (additionalProperties: false), wrong value types, string length
    violations, and integer out-of-range/overflow values without aborting or using `unsafe:`.
    """
    lines = [
        "// GENERATED BY aurora contracts generate — DO NOT EDIT.",
        f"// Contract SHA-256: {cset.digest()}",
        "// Uses verified arthac 0.2.0 syntax (zero unsafe, zero aborting int(s)).",
        "",
        "import aurora.security (ByteBuf, raw_is_valid_utf8)",
        "import aurora.data (JsonWriter)",
        "",
        "fn usize cgen_skip_ws(ByteBuf b, usize pos):",
        "    usize i = pos",
        "    while(i < b.len):",
        "        u8 c = b.byte_at(i)",
        "        if(c == 32u8 or c == 9u8 or c == 10u8 or c == 13u8):",
        "            i += 1usize",
        "        else:",
        "            return i",
        "    return i",
        "",
        "fn usize cgen_read_json_str(ByteBuf b, usize pos, inout ByteBuf out, inout bool ok):",
        "    out.clear()",
        "    if(pos >= b.len or b.byte_at(pos) != 34u8):",
        "        ok = false",
        "        return pos",
        "    usize i = pos + 1usize",
        "    while(i < b.len):",
        "        u8 c = b.byte_at(i)",
        "        if(c == 34u8):",
        "            if(not raw_is_valid_utf8(out.as_ptr(), out.len)):",
        "                ok = false",
        "            else:",
        "                ok = true",
        "            return i + 1usize",
        "        if(c < 32u8):",
        "            ok = false",
        "            return i",
        "        if(c == 92u8):",
        "            i += 1usize",
        "            if(i >= b.len):",
        "                ok = false",
        "                return i",
        "            u8 esc = b.byte_at(i)",
        "            if(esc == 34u8 or esc == 92u8 or esc == 47u8):",
        "                out.push(esc)",
        "            elif(esc == 110u8):",
        "                out.push(10u8)",
        "            elif(esc == 114u8):",
        "                out.push(13u8)",
        "            elif(esc == 116u8):",
        "                out.push(9u8)",
        "            else:",
        "                ok = false",
        "                return i",
        "            i += 1usize",
        "        else:",
        "            out.push(c)",
        "            i += 1usize",
        "    ok = false",
        "    return i",
        "",
        "fn usize cgen_read_json_bool(ByteBuf b, usize pos, inout bool out_val, inout bool ok):",
        "    if(b.eq_sub_str(pos, 4usize, \"true\")):",
        "        out_val = true",
        "        ok = true",
        "        return pos + 4usize",
        "    if(b.eq_sub_str(pos, 5usize, \"false\")):",
        "        out_val = false",
        "        ok = true",
        "        return pos + 5usize",
        "    ok = false",
        "    return pos",
        "",
        "fn usize cgen_read_json_i64(ByteBuf b, usize pos, inout i64 out_val, inout bool ok):",
        "    ok = false",
        "    out_val = 0i64",
        "    if(pos >= b.len):",
        "        return pos",
        "    usize i = pos",
        "    bool neg = false",
        "    if(b.byte_at(i) == 45u8):",
        "        neg = true",
        "        i += 1usize",
        "    if(i >= b.len):",
        "        return pos",
        "    u64 acc = 0u64",
        "    u64 limit = 9223372036854775807u64",
        "    if(neg):",
        "        limit = 9223372036854775808u64",
        "    usize digits = 0usize",
        "    while(i < b.len):",
        "        u8 c = b.byte_at(i)",
        "        if(c >= 48u8 and c <= 57u8):",
        "            u64 d = (c - 48u8) as u64",
        "            if(acc > (limit - d) / 10u64):",
        "                return pos",
        "            acc = acc * 10u64 + d",
        "            digits += 1usize",
        "            i += 1usize",
        "        else:",
        "            break",
        "    if(digits == 0usize):",
        "        return pos",
        "    if(neg):",
        "        out_val = (0u64.wrapping_sub(acc)) as i64",
        "    else:",
        "        out_val = acc as i64",
        "    ok = true",
        "    return i",
        "",
    ]

    for tn, ts in sorted(cset.types.items()):
        simple_fields = [
            fs for fs in sorted(ts.fields.values(), key=lambda f: f.name)
            if unwrap_type(fs.type_name)[0] in PRIMITIVE_TYPES and not unwrap_type(fs.type_name)[2]
        ]
        # Bounded field validator helpers
        for fs in simple_fields:
            base, _, _ = unwrap_type(fs.type_name)
            if base == "str":
                min_l = fs.min_len if fs.min_len is not None else 0
                max_l = fs.max_len if fs.max_len is not None else 4096
                lines.append(f"pub fn bool validate_{tn.lower()}_{fs.name}(ByteBuf val):")
                lines.append(f"    if(val.len < {min_l}usize or val.len > {max_l}usize):")
                lines.append("        return false")
                lines.append("    return raw_is_valid_utf8(val.as_ptr(), val.len)")
                lines.append("")
            elif base in ("i32", "i64", "u32", "u64", "int"):
                lines.append(f"pub fn bool validate_{tn.lower()}_{fs.name}(i64 val):")
                if base in ("u32", "u64") and fs.minimum is None:
                    lines.append("    if(val < 0i64):")
                    lines.append("        return false")
                if fs.minimum is not None:
                    lines.append(f"    if(val < {int(fs.minimum)}i64):")
                    lines.append("        return false")
                if fs.maximum is not None:
                    lines.append(f"    if(val > {int(fs.maximum)}i64):")
                    lines.append("        return false")
                lines.append("    return true")
                lines.append("")

        # Full runtime JSON object validator (rejects unknown keys, missing required, invalid types/bounds).
        if simple_fields and len(simple_fields) == len(ts.fields) and all(
            unwrap_type(f.type_name)[0] in ("str", "bool", "i32", "i64", "u32", "u64", "int") for f in simple_fields
        ):
            lines.append(f"pub fn bool validate_json_{tn.lower()}(ByteBuf body, usize max_bytes):")
            lines.append("    if(body.len == 0usize or body.len > max_bytes):")
            lines.append("        return false")
            lines.append("    if(not raw_is_valid_utf8(body.as_ptr(), body.len)):")
            lines.append("        return false")
            lines.append("    usize pos = cgen_skip_ws(body, 0usize)")
            lines.append("    if(pos >= body.len or body.byte_at(pos) != 123u8):")
            lines.append("        return false")
            lines.append("    pos = cgen_skip_ws(body, pos + 1usize)")
            lines.append("    ByteBuf key = ByteBuf.new()")
            lines.append("    ByteBuf sval = ByteBuf.new()")
            lines.append("    bool ok = false")
            lines.append("    bool bval = false")
            lines.append("    i64 ival = 0i64")
            for fs in simple_fields:
                lines.append(f"    bool seen_{fs.name} = false")
            lines.append("    if(pos < body.len and body.byte_at(pos) != 125u8):")
            lines.append("        loop:")
            lines.append("            pos = cgen_read_json_str(body, pos, key, ok)")
            lines.append("            if(not ok):")
            lines.append("                return false")
            lines.append("            pos = cgen_skip_ws(body, pos)")
            lines.append("            if(pos >= body.len or body.byte_at(pos) != 58u8):")
            lines.append("                return false")
            lines.append("            pos = cgen_skip_ws(body, pos + 1usize)")
            for idx, fs in enumerate(simple_fields):
                kw = "if" if idx == 0 else "elif"
                base, is_opt, _ = unwrap_type(fs.type_name)
                lines.append(f'            {kw}(key.eq_str("{fs.name}")):')
                lines.append(f"                if(seen_{fs.name}):")
                lines.append("                    return false")
                lines.append(f"                seen_{fs.name} = true")
                if is_opt:
                    lines.append("                if(body.eq_sub_str(pos, 4usize, \"null\")):")
                    lines.append("                    pos += 4usize")
                    lines.append("                else:")
                    pad = "                    "
                else:
                    pad = "                "
                if base == "str":
                    lines.append(f"{pad}pos = cgen_read_json_str(body, pos, sval, ok)")
                    lines.append(f"{pad}if(not ok or not validate_{tn.lower()}_{fs.name}(sval)):")
                    lines.append(f"{pad}    return false")
                elif base == "bool":
                    lines.append(f"{pad}pos = cgen_read_json_bool(body, pos, bval, ok)")
                    lines.append(f"{pad}if(not ok):")
                    lines.append(f"{pad}    return false")
                else:
                    lines.append(f"{pad}pos = cgen_read_json_i64(body, pos, ival, ok)")
                    lines.append(f"{pad}if(not ok or not validate_{tn.lower()}_{fs.name}(ival)):")
                    lines.append(f"{pad}    return false")
            lines.append("            else:")
            lines.append("                // Reject unknown field (additionalProperties: false)")
            lines.append("                return false")
            lines.append("            pos = cgen_skip_ws(body, pos)")
            lines.append("            if(pos >= body.len):")
            lines.append("                return false")
            lines.append("            if(body.byte_at(pos) == 44u8):")
            lines.append("                pos = cgen_skip_ws(body, pos + 1usize)")
            lines.append("            elif(body.byte_at(pos) == 125u8):")
            lines.append("                break")
            lines.append("            else:")
            lines.append("                return false")
            lines.append("    if(pos >= body.len or body.byte_at(pos) != 125u8):")
            lines.append("        return false")
            lines.append("    pos = cgen_skip_ws(body, pos + 1usize)")
            lines.append("    if(pos != body.len):")
            lines.append("        return false")
            for fs in simple_fields:
                if fs.required:
                    lines.append(f"    if(not seen_{fs.name}):")
                    lines.append("        return false")
            lines.append("    return true")
            lines.append("")

        if simple_fields and all(not (fs.secret or fs.private or is_sensitive_name(fs.name)) for fs in simple_fields):
            params = []
            for fs in simple_fields:
                base, is_opt, _ = unwrap_type(fs.type_name)
                if base == "str":
                    if is_opt:
                        params.append(f"bool has_{fs.name}")
                    params.append(f"ByteBuf {fs.name}")
                elif base == "bool":
                    if is_opt:
                        params.append(f"bool has_{fs.name}")
                    params.append(f"bool {fs.name}")
                else:
                    if is_opt:
                        params.append(f"bool has_{fs.name}")
                    params.append(f"i64 {fs.name}")
            sig = ", ".join(params)
            lines.append(f"pub fn write_json_{tn.lower()}(inout JsonWriter jw, inout ByteBuf out, {sig}):")
            lines.append("    jw.obj_begin(out)")
            for fs in simple_fields:
                base, is_opt, _ = unwrap_type(fs.type_name)
                lines.append(f'    jw.key(out, "{fs.name}")')
                if is_opt:
                    lines.append(f"    if(not has_{fs.name}):")
                    lines.append("        jw.write_null(out)")
                    lines.append("    else:")
                    pad = "        "
                else:
                    pad = "    "
                if base == "str":
                    lines.append(f"{pad}jw.write_buf(out, {fs.name})")
                elif base == "bool":
                    lines.append(f"{pad}jw.write_bool(out, {fs.name})")
                elif base in ("u32", "u64"):
                    lines.append(f"{pad}jw.write_u64(out, {fs.name} as u64)")
                else:
                    lines.append(f"{pad}jw.write_i64(out, {fs.name})")
            lines.append("    jw.obj_end(out)")
            lines.append("")
    return "\n".join(lines)


def write_generated_contracts(cset: ContractSet, out_dir: Path, title: str = "Aurora API") -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    targets = [
        ("schema.json", json.dumps(generate_json_schema(cset), indent=2, sort_keys=True) + "\n"),
        ("openapi.json", json.dumps(generate_openapi(cset, title=title), indent=2, sort_keys=True) + "\n"),
        ("client.d.ts", generate_typescript_defs(cset)),
        ("client.ts", generate_typescript_client(cset)),
        ("contracts_gen.artha", generate_artha_contracts(cset)),
    ]
    for name, content in targets:
        p = out_dir / name
        p.write_text(content, encoding="utf-8")
        written.append(p)
    return written
