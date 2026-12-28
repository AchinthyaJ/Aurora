# Project Aurora Roadmap (`ROADMAP.md`)

**Status:** `ADR-001`–`ADR-012` **ratified 2026-12-27**; **`ADR-013`–`ADR-017` ratified 2026-12-28**. Clean `make ci` (native ASan/UBSan, unit `dev`/`o3`/`san`, integration `dev`/`release`), compiled Contracts runtime validators, and unified `showcase` (`--web` zero GTK/WebKit + `--desktop` WebKit2GTK 4.1 on Wayland) are compiled and verified against `arthac 0.2.0` (`e3297665ec7951b42582a6f85c7161fbb7311246`).

```mermaid
flowchart LR
    S0["Stage 0: Audit & Baseline"] --> S1["Stage 1: Secure HTTP Foundation (M1)"]
    S1 --> S2["Stage 2: Aurora Shield"]
    S2 --> S3["Stage 3: Aurora Contracts"]
    S3 --> S4["Stage 4: Aurora AOT"]
    S4 --> S5["Stage 5: Aurora Live"]
    S5 --> S6["Stage 6: Aurora Fusion (Linux)"]
    S6 --> S7["Stage 7: Showcase, Bench, Audit & Docs"]
```

## Dependency-Ordered Flagship Execution Plan

| Stage | Scope | Status | Verification Gate |
|---|---|---|---|
| **Stage 0** | Pre-implementation audit of Aurora repo, `arthac 0.2.0` (`e329766`), baseline tests, binary sizes, perf (`benchmarks/results/latest.jsonl`), OS headers (`landlock`, `seccomp`, `openat2`, `webkit2gtk-4.1`), ADRs & docs | `IMPLEMENTED` | Existing native + unit (`dev`/`o3`/`san`) + integration tests green; baseline recorded |
| **Stage 1** | Secure HTTP/1.1 foundation (`libllhttp 9.3.1`, `epoll`, `signalfd`, `openat`/`O_NOFOLLOW`, `sendfile`, router, `HtmlState`, `JsonWriter`, `.aurora.html` templates, static/fullstack/ui examples) | `IMPLEMENTED` | Native ASan/UBSan, unit, integration, 4,000-req concurrent load green |
| **Stage 2** | **Aurora Shield**: `[permissions]`/`[limits]` manifest parser, `native/aurora_shield.{h,c}` (Landlock FS/net probe, seccomp `execve`/`fork` block, `rlimit`, env scrub), manifest-aware `aurora audit` | `PARTIAL` | `tests/native/test_shield.c` (ASan/UBSan) + Python manifest/audit tests; Artha runtime hook awaits `arthac` access |
| **Stage 3** | **Aurora Contracts**: explicit public DTO contracts (`contracts/*.contracts.toml`), template/prop/route validation with Levenshtein diagnostics, JSON Schema 2020-12, OpenAPI 3.1.0, TS `.d.ts` + client, Artha `JsonWriter`/validator codegen | `PARTIAL` | Unit/negative tests incl. secret-field rejection; upstream `arthac --emit-schema` (`C-18`) `PROPOSED` |
| **Stage 4** | **Aurora AOT**: `STATIC`/`DYNAMIC`/`INTERACTIVE` classifier (blocks private/auth static pre-render), deterministic route table & shadow/conflict detection, template pruning, whitespace-safe HTML/CSS minify, SHA-256 build cache, optional C `.rodata` asset embed, optimization report | `PARTIAL` | Semantic equivalence, determinism, cache hit/miss, and negative tests in `test_flagship_tooling.py` |
| **Stage 5** | **Aurora Live**: Action-ID `match(...)` codegen, explicit state ownership scopes (`REQUEST`/`SESSION`/`COMPONENT`/`APP_SHARED`/`BROWSER`), CSRF-guarded minimal CSP-clean runtime (`src/live/aurora-live.js`, < 4 KiB) | `PARTIAL` | Payload size check, CSRF/ownership validation, stale-seq logic, Artha dispatch codegen; live compiled server awaits `arthac` |
| **Stage 6** | **Aurora Fusion (Linux x86-64)**: opt-in `native/aurora_fusion.{h,c}` (`webkit2gtk-4.1` + `gtk+-3.0`), typed IPC allowlist, navigation confinement, `--web`/`--desktop` CLI flags | `PROPOSED` | Adapter compiles `-Wall -Wextra -Werror`; policy tests ASan/UBSan green; **`ADR-017` `UNRESOLVED` pending owner decision** |
| **Stage 7** | **Showcase, Benchmarks, Audit & Docs**: `examples/showcase/` unifying all 5 features, reproducible AOT/payload/baseline benchmarks, `aurora audit`, complete doc sync | `PARTIAL` | Full tooling/native/regression test suite green; host `make test` with `arthac` required before production-ready status |

## Post-Flagship / Deferred Work

- `aurora.data.sqlite` (`libsqlite3`) & `aurora.data.pg` (`libpq`), connection pooling, SQL migrations (`ADR-008`, `DEFERRED`).
- CSPRNG session store, Argon2id password hashing, full cookie/CSRF middleware (`DEFERRED`).
- `aurora.realtime`: SSE & RFC 6455 WebSockets (`DEFERRED`).
- Multi-process `SO_REUSEPORT` prefork supervisor & automated worker restart (`DEFERRED`).
- Windows (`WebView2`) and macOS (`WKWebView`) Fusion backends (`DEFERRED` until `arthac` supports those targets).
- `wasm32` client backend (`DEFERRED`).
- Independent human security review of all `native/*.c` and `unsafe:` boundaries (required before any production-ready status).
