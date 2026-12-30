# Aurora AOT — Ahead-of-Time Application Optimization (`AOT.md`)

The native web server reads embedded entries through the same path validator as external assets and streams the selected bytes without a temporary file. Use `--embed-assets` with AOT and a populated public directory. The integration suite exercises GET, HEAD, conditional requests and traversal rejection after copying only the binary. Fusion continues to ship its asset directory. Only explicitly published static pages are emitted, with dynamic layouts and private references rejected.

**Status:** `PARTIAL` (build-time route-conflict check, `.aurora.html` template compilation, STATIC/DYNAMIC/INTERACTIVE classifier, deterministic build cache, asset minification, optional `.rodata` asset embedding, and optimization report implemented in [src/toolchain/aot.artha](../src/toolchain/aot.artha); full `arthac` compile-time `comptime` and dead-code elimination of arbitrary Artha functions remain `PROPOSED` / upstream-blocked — see [COMPILER.md](COMPILER.md)).
**ADR:** `ADR-013` (`RATIFIED` 2026-12-28, see [DECISIONS.md](DECISIONS.md)).

## 1. Goals

Move safe, deterministic work from request time to build time without changing application semantics or weakening security guarantees:

- Compile `.aurora.html` templates into typed native Artha rendering functions (`HtmlWriter` / `ByteBuf`) with context-aware auto-escaping.
- Generate deterministic route lookup tables and reject duplicate/conflicting routes during builds (both literal duplicates and equivalent `:param` shapes such as `/users/:id` vs `/users/:name`).
- Generate typed JSON serializers and bounded input validators from [Aurora Contracts](CONTRACTS.md).
- Pre-render explicitly verified `STATIC` pages inside a bounded, secret-free build-time sandbox.
- Optionally embed static assets into native executables via generated C `.rodata` tables (`--embed-assets`), keeping external `public/` as the default (`ADR-010`).
- Precompute immutable application metadata (`asset-manifest.json`, SHA-256 ETags, MIME types).
- Eliminate unreachable generated template functions (report kept vs pruned with reasons).
- Optimize static assets deterministically (whitespace-safe HTML/CSS minification preserving `<pre>`, `<code>`, `<script>`, `<style>`, and quoted strings).
- Content-address unchanged intermediate build artifacts in `.aurora-cache/` (SHA-256 keyed).
- Emit reproducible, deterministic builds (sorted traversal, stable identifiers, zero embedded timestamps in generated code).

## 2. Static / Dynamic / Interactive Classification

Every route, template, and component is classified conservatively:

| Class | Meaning | Build-Time Action |
|---|---|---|
| `STATIC` | Pure, request-independent, auth-free, secret-free | Safe to pre-render to HTML + immutable `ETag` at build time |
| `DYNAMIC` | Depends on request params, query, headers, cookies, POST body, auth, DB, time, or unknown state | Retained for runtime Artha handler execution |
| `INTERACTIVE` | Contains [Aurora Live](LIVE.md) actions/forms or client-side interactivity hooks | Retained for runtime + minimal component-scoped Live script |

### Safety Invariants (Non-Negotiable)

1. **Default to `DYNAMIC`:** Whenever staticness cannot be proven, AOT retains runtime execution and records the exact reason in the report.
2. **Never pre-render private/authenticated/request-dependent content:** If a template or route marked `@static` references auth/session/user/request markers (`session`, `user`, `cookie`, `csrf`, `param`, `query`, `header`, `body`, `env`, `now`, `rand`), the build **aborts with a diagnostic error**.
3. **Isolated build-time evaluation:** Static rendering runs with zero network access, zero environment secret access, and zero writes outside the build directory.

## 3. Build-Time Pipeline

```mermaid
flowchart LR
    Src["Templates + Contracts + public/ + src/"] --> Contracts["Aurora Contracts Check"]
    Contracts --> Classify["Classify STATIC / DYNAMIC / INTERACTIVE"]
    Classify --> Routes["Route Table & Conflict/Shadow Check"]
    Classify --> Cache["SHA-256 Cache (.aurora-cache/)"]
    Cache --> Tpl["Compile Templates + Prune Unreachable"]
    Cache --> Assets["Optimize & Fingerprint Assets"]
    Assets --> Embed["Optional C .rodata Embed (--embed-assets)"]
    Tpl --> Artha["arthac --emit-obj --verify-ir"]
    Routes --> Artha
    Artha --> Link["clang -fuse-ld=mold"]
    Link --> Report["AOT Optimization Report (text + JSON)"]
```

## 4. Optimization Report

Every `aurora build` prints a concise summary (and `--aot-report <path>` writes full JSON):

- `build_duration_ms`
- `routes_compiled`, `route_conflicts`, `route_shadows`
- `static_pages_generated`, `dynamic_routes_retained`, `interactive_routes`
- `templates_compiled`, `templates_pruned`
- `assets_optimized`, `assets_bytes_before`, `assets_bytes_after`, `embedded_assets_bytes`
- `generated_code_bytes`
- `cache_hits`, `cache_misses`
- `decisions[]`: per-item classification, action, and explicit reason

## 5. Semantic Equivalence Guarantee

Automated tests in [tests/unit/test_flagship_tooling.py](../tests/unit/test_flagship_tooling.py) verify that:
- Minified HTML/CSS preserves exact semantics inside `<pre>`, `<code>`, `<script>`, `<style>`, and quoted CSS strings.
- Pre-rendered `STATIC` output matches unoptimized rendering byte-for-byte in meaningful markup/content.
- Content-addressed rebuilds with unchanged inputs are deterministic (identical SHA-256 of generated outputs) and hit the cache.
- Modifying any input invalidates only affected cache entries.

## 6. Upstream Compiler Dependencies

Full in-compiler dead-code elimination of user Artha components, typed `comptime` evaluation, and native `include_bytes` resource embedding require `arthac` proposals `C-09`, `C-10`, and `C-11` ([COMPILER.md](COMPILER.md)). Until then, Aurora AOT executes cleanly in build tooling with zero `arthac` modifications.
