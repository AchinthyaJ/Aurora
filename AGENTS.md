# AGENTS.md — Mandatory Engineering Rules for AI Agents

**Applies to:** Every AI agent working on Project Aurora.
**Status:** Active during Architecture, Specification, and all future implementation phases.

## 1. Phase Gate & Scope Discipline

- **Current phase:** Milestone 1A–1F foundation + Flagship Features `ADR-013`–`ADR-017` (ratified 2026-12-28; see [docs/DECISIONS.md](docs/DECISIONS.md)). Do **not** modify `arthac` without separate approval.
- Never silently ratify an `UNRESOLVED` or `PROPOSED` ADR. Record owner decisions explicitly before building on them.
- Keep Aurora strictly independent of ArthaGFX. Under `ADR-017` (ratified 2026-12-28), GTK (`gtk+-3.0`) and WebKitGTK (`webkit2gtk-4.1`) are permitted **exclusively** for the optional Linux desktop target (`--desktop`). Aurora Web (`--web`) must contain zero GTK, WebKit, or ArthaGFX linkage.

## 2. Artha Accuracy Rules (Zero Hallucinated Syntax)

- Before writing Artha code or citing compiler capabilities, verify against the actual `arthac` source tree (`../torsu`) and [docs/COMPILER.md](docs/COMPILER.md).
- **Do not invent unsupported Artha syntax** and present it as working code. In documentation, clearly mark any future/proposed API sketches that rely on missing compiler features (`FnPtr`, `interface`, `Map[K, V]`, `try`, standalone string interpolation, `Send`/`Sync`, `comptime`).
- Remember `arthac 0.2.0` (`foundation/v0.3`, commit `e329766`)'s verified constraints:
  - Block syntax is `:` + spaces-only indentation (no `{}` blocks, no `;` terminators).
  - Braces `{}` are reserved for map literals (currently rejected `E0412`) and string interpolation (currently `output(...)`-only, `E0412` elsewhere).
  - Type-first declarations (`int x = 10`, `fn int add(int a, int b):`).
  - `match(...)` is currently a statement in `artha-syntax` (cannot be used on the RHS of `=` yet).
  - Prefix `try expr` propagation works on `Result[T, E]` and `Option[T]`. Checked non-aborting parsers live in `stdlib/artha/parse.artha`.
  - `FileId`-scoped module symbol tables and selective imports (`import mod (a, b as c)`) work.
  - No safe stored references/views (`Slice[T]`, `MutSlice[T]`, `Str` cannot live in structs/enums/heap containers — `E0410`).
  - `str` uses **non-atomic** refcounting and is single-threaded only.
  - `Vec[T]`, `Box[T]`, and `__Grow[T]` safely support non-`Copy` (`Drop`) elements with checked allocation (`try_with_capacity`, `try_reserve`, `try_push`, `try_new`).
  - Direct Artha sanitizer support works (`--sanitize=address|undefined|thread`).
  - No `extern "C"` linker flags (`-l`/`-L`) in `arthac` CLI yet; link external C libraries via `--emit-obj` + external `clang -fuse-ld=mold` invocation.

## 3. Compiler Integration Boundary

- **Do not modify `arthac`** during Aurora work unless explicitly authorized in a separate compiler task.
- **Never propose Aurora-specific hacks in `arthac`.** Every compiler change proposal in [docs/COMPILER.md](docs/COMPILER.md) must be general-purpose and beneficial to the wider Artha ecosystem.

## 4. Security & Correctness Rules (Non-Negotiable)

- Never write custom cryptography, TLS stacks, password hashing, CSPRNG, HTTP parsers, or database engines where mature, audited libraries exist.
- Never disable output escaping, path-traversal checks, request size/timeout limits, or parameterized query enforcement to chase benchmarks.
- Never rely on `panic=abort` as error handling for untrusted network input: parse and validate into `Result[T, E]` (explicitly matched) so malformed requests cannot crash the server process.
- Wrap all `extern "C"` handles and raw pointers in minimal, audited `unsafe:` boundaries with deterministic `Drop` where ownership applies.
- Audit every third-party native dependency (version, license, CVE posture, build reproducibility) before adopting it.

## 5. Performance & Benchmarking Rules

- Never claim Aurora is "faster than X" or "zero-overhead" without reproducible benchmark measurements recorded under [docs/BENCHMARKS.md](docs/BENCHMARKS.md).
- Report throughput, p50/p95/p99 latency, CPU utilization, peak RSS, error rate, compiler versions, and exact flags. Include failed/slow results honestly.
- Profile before optimizing. Avoid speculative caching, custom allocators, or lock-free tricks until measurements identify a real bottleneck.

## 6. Verification & Honesty Rules

- Use exact status tags: `IMPLEMENTED`, `PARTIAL`, `MISSING`, `PROPOSED`, `UNRESOLVED`, `DEFERRED`.
- Do not mark a feature `IMPLEMENTED` until it compiles cleanly under `arthac` (with `--verify-ir` where applicable) and passes automated tests covering both happy and adversarial paths.
- Keep documentation synchronized with reality in the same change whenever behavior or ADRs change.
- Distinguish clearly between facts verified from source inspection and architectural proposals.

## 7. Repository & Documentation Hygiene

- Keep all specification/architecture docs inside `docs/` (except root `README.md` and `AGENTS.md`).
- Prefer small, cohesive modules over monolithic files.
- Keep PRs/commits focused on one clear milestone item; do not mix unrelated refactors or premature abstractions (ORM, WASM, distributed queues) into early milestones.
