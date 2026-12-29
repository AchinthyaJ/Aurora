# Aurora Replay — Record, Ship and Reproduce Bugs (`REPLAY.md`)

**Status:** `PROPOSED` (not ratified). Owner decisions in §5 are required before implementation, per `AGENTS.md` §1 ("never silently ratify an `PROPOSED` ADR"). Proposed ADR: `ADR-018`.

## 1. Problem

A user hits a bug that the developer cannot reproduce. The developer's machine has a dependency, environment, or data the user lacks, or the reverse. Today the developer has to guess, or ask the user for details that are slow to collect and often incomplete or private.

## 2. Goal

Aurora Replay records the request and input stream that triggered a bug, together with the build identity needed to interpret it, and packages it into a single **replay bundle**. The developer runs the bundle on their own machine and sees the same requests produced against the same build, with the same responses.

Non-goals for the first version:
- Recording or replaying native code paths outside the HTTP boundary (no syscall or memory-level recording).
- Full determinism of arbitrary application logic. Only nondeterministic inputs that Aurora controls are captured (§4.3).
- Replay of Fusion desktop IPC or Live WebSocket-style state (later phase).

## 3. What the bundle contains

| Part | Content | Why |
|---|---|---|
| Header | Aurora version, `arthac` version and commit, `--profile`, target triple, build hash of the app binary | Detect "this bundle belongs to a different build" before replaying |
| Request log | Ordered HTTP requests: method, path, query, selected headers, body, arrival offset | Reproduces the input stream |
| Response log | Status, selected headers, body hash (and body if small) | Lets replay report divergence |
| Captured nondeterminism | Clock readings and random seeds that Aurora's runtime hands out during the recorded session | Keeps replay from diverging on time or randomness |
| Config snapshot | Effective `aurora.toml` values with secrets removed | Same configuration on replay |
| Redaction report | List of fields removed or hashed, and why | Lets the reporter see exactly what left their machine |

Format: one file, length-prefixed binary with a fixed header and a SHA-256 over the body. The reader rejects unknown major versions and oversized sections, consistent with `AGENTS.md` §4 (bounded parsing).

## 4. Design

### 4.1 Capture
- Recording is opt-in per run (`aurora run --record=<file>`), off by default, so release builds pay nothing unless asked.
- Capture happens at the HTTP parser boundary in `native/aurora_http.c`, after the request has been validated and before dispatch. Requests that fail validation are recorded as rejected, since malformed input is often the bug.
- A bounded ring buffer holds the most recent N requests (default 200, configurable) so a long-running server cannot grow without bound. The recorder can be dumped on demand or on crash.

### 4.2 Redaction (before anything is written)
- Headers `Authorization`, `Cookie`, `Set-Cookie`, and any name matching a configured secret list are removed.
- Bodies are not captured by default for `application/x-www-form-urlencoded` and `multipart/form-data`. The user must opt in with `--record-bodies`.
- Shield's secret declarations (from `src/shield`) define additional fields to remove.
- The redaction report is written into the bundle so the reporter can review it before sharing.

### 4.3 Replay
- `aurora replay <bundle>` builds the app from the same source and checks that the build hash matches the header. A mismatch is a hard error unless `--allow-build-drift` is given, and the drift is then printed in the report.
- The runtime is started with the captured clock and random seed. The requests are replayed in order at their recorded offsets (or as fast as possible with `--fast`).
- Each response is compared with the recorded one. Mismatches are reported with the request index, the differing fields, and a diff of small bodies.
- Replay runs against a local listener on loopback only, with no outbound network access, so it cannot touch real services.

### 4.4 "Compiled" replay
The bundle is data, and the replay runner is the app's own compiled binary plus the `aurora replay` subcommand. A standalone runner (a small binary that embeds the bundle and the app) is possible, but it is a second artifact to build and secure. This proposal uses the first option (`aurora replay` inside the same build) unless the owner decides otherwise (§5, decision D2).

## 5. Owner decisions required

- **D1 — Capture scope:** HTTP boundary only (this proposal), or also Live actions and Fusion IPC in phase 1?
- **D2 — Replay artifact:** (a) `aurora replay <bundle>` using the same build (proposed), or (b) a standalone runner binary that embeds the bundle and app, shippable to the developer as a single file.
- **D3 — Bodies by default:** keep bodies out unless `--record-bodies` is given (proposed), or include bodies and redact only known secret fields?
- **D4 — Clock and randomness:** capture and replay the runtime's clock and seed (proposed), or record them as observations only and report divergence?
- **D5 — Retention:** the ring buffer size default (proposed 200 requests), and whether crash dumps are written automatically.

## 6. Verification plan (once decisions are made)

- Round-trip test: record a fixed request sequence against the example apps, replay it, and require byte-identical responses.
- Adversarial tests: truncated bundle, bad checksum, oversized section, unknown version, build-hash mismatch, redaction of `Authorization` and `Cookie`, and a request body that is not valid UTF-8.
- Replay must not open outbound connections (verified in tests with a sandboxed network namespace).
- Results recorded in `docs/BENCHMARKS.md` style if any overhead number is claimed (`AGENTS.md` §5). No overhead claim is made until measured.

## 7. Status of work

- Nothing implemented. Existing capabilities used as hook points: HTTP parser in `native/aurora_http.c`, request dispatch in `src/web/mod.artha`, Shield policy in `src/shield/mod.artha`.
