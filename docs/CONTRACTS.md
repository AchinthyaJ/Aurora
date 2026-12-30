# Aurora Contracts — Compile-Time Full-Stack Type Correctness (`CONTRACTS.md`)

**Status:** `PARTIAL` (explicit public contract checker, template-variable/field/prop validator with Levenshtein diagnostics, route-parameter checker, and deterministic generators for JSON Schema 2020-12, OpenAPI 3.1.0, TypeScript `.d.ts` + typed `fetch` client, and Artha `JsonWriter`/validator stubs implemented in [src/toolchain/contracts.artha](../src/toolchain/contracts.artha); native compiler-emitted schema reflection awaits upstream `arthac` proposal `C-18` — see [COMPILER.md](COMPILER.md)).
**ADR:** `ADR-014` (`RATIFIED` 2026-12-28, see [DECISIONS.md](DECISIONS.md)).

## 1. Philosophy

Artha types are the authoritative source of application data contracts. Because `arthac 0.2.0` does not yet expose `--emit-schema` or compile-time reflection (`C-09`/`C-18`), Aurora uses **explicit public contract manifests** (`contracts/*.contracts.toml`) plus conservative cross-checking against `.aurora.html` templates, `src/*.artha` route literals, and `public/` form fields.

We deliberately **do not** invent a fragile, full duplicate Artha parser in Python. Only narrow, verified checks are performed in tooling until `arthac` exports typed metadata directly.

## 2. Explicit Public Contract Model

Private struct fields, credentials, password hashes, tokens, and secrets are **never** serialized automatically. A field only enters an API response or template contract if explicitly declared in a public contract struct and not marked `secret = true` / `private = true`.

```toml
schema = 1

[types.Task]
description = "Public task summary exposed to web and desktop clients"
fields.id = { type = "i64", required = true }
fields.title = { type = "str", required = true, min_len = 1, max_len = 140 }
fields.done = { type = "bool", required = true }
fields.note = { type = "Option[str]", required = false, max_len = 500 }

[endpoints.list_tasks]
method = "GET"
path = "/api/tasks"
response = "Task[]"

[endpoints.get_task]
method = "GET"
path = "/api/tasks/:id"
params.id = "i64"
response = "Task"

[endpoints.create_task]
method = "POST"
path = "/api/tasks"
request = "CreateTaskInput"
response = "Task"
```

## 3. Validation Coverage

| Target | Verified Checks |
|---|---|
| Template variables (`{{ expr }}`) | Undeclared variable rejection, struct field existence, optional/nullable guard hints, Levenshtein "Did you mean ...?" |
| Template directives (`@if`, `@for`) | Variable references validated against contract params |
| Component props | Required vs optional props, declared type compatibility |
| Route parameters (`:id`) | Every `:param` in path matches declared `params.*`; extra unused params flagged |
| Request / response types | Type references resolve to declared public structs or primitives; secret/private fields rejected in response contracts |
| Form fields | Required form fields verified against contract input types |
| Schema compatibility | Deterministic contract hash for detecting breaking changes between builds |

## 4. Actionable Diagnostics Format

Errors include exact file, line, column, source expression, expected type, actual type, and suggestion:

```text
Template compilation failed in pages/profile.aurora.html:12:14.
Expression: user.username
The field 'username' does not exist in 'User'.
Did you mean 'name'?
```

## 5. Deterministic Generated Artifacts

`aurora contracts generate <project> --out <dir>` emits:

1. `schema.json` — JSON Schema Draft 2020-12 for every public contract type (including `minLength`, `maxLength`, `minimum`, `maximum`, `additionalProperties: false`).
2. `openapi.json` — OpenAPI 3.1.0 specification covering all contract endpoints, path parameters, request bodies, and responses.
3. `client.d.ts` — TypeScript definitions for public types and API request/response payloads.
4. `client.ts` — Typed `fetch` client wrapper (strictly annotated: client types never make server inputs trustworthy).
5. `contracts_gen.artha` — Artha `JsonWriter` serializers and bounded input validators using verified `arthac 0.2.0` syntax (`ByteBuf`, `JsonWriter`, `artha.parse` checked parsers, length & UTF-8 checks — zero `unsafe:`, zero aborting `int(s)`).

## 6. Security Requirements

- **Server-side validation is mandatory.** Generated TypeScript types and API clients are ergonomics only — never trust boundaries.
- **No automatic secret leakage.** Any field flagged `secret`, `password`, `token`, `hash`, `api_key`, or `private` is rejected from public response serialization unless explicitly renamed/mapped into a separate safe DTO (and still flagged by `aurora audit`).
- **Bounded parsing:** String `max_len`, integer bounds, valid UTF-8, and `additionalProperties: false` are enforced before accepting untrusted payloads.
