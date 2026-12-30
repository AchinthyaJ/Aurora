# Aurora native migration report

**2026-12-30 · Linux x86-64 · `PARTIAL`**

The native Linux CLI built, packaged and served a release application without a Python interpreter. This establishes the tested Linux development path. Full platform parity and production readiness remain open.

## What changed

The starting checkout contained a Python driver, optional Windows tooling and an unfinished Artha toolchain. Missing tracked runtime modules, example assets, unit tests and benchmark inputs were included from the workspace. The matching compiler was `../torsu/target/release/arthac`, 0.3.0 at `a149cf5`. The old dependency check required 0.2.0 at `e329766` and blocked the initial suite. The baseline ran with that version check bypassed after verifying the available compiler. Host loopback and sanitizer support were required. Baseline static and fullstack dev binaries were 943,472 and 1,002,992 bytes. No compiler source changed.

The Linux toolchain comprises 21 Artha modules, 10,444 source lines excluding scaffolds and the unbuilt sender draft. This is a source count, not branch coverage. The build includes the Artha stdlib C support archive. The HTTP parser, Linux isolation, file descriptors, WebKit/GTK and window lifecycle remain in native adapters. The Inspector frontend uses HTML, CSS and JavaScript.

| Area | Status | Evidence and boundary |
|---|---|---|
| Bootstrap, install and Linux builds | `IMPLEMENTED` | Make builds the CLI and helpers. Install symlinks to the checkout. Compiler codegen caching remains enabled. Three scaffold builds and a release package passed in a clean filesystem view. |
| Contracts | `PARTIAL` | Two projects produced equivalent JSON Schema and OpenAPI documents and matching TypeScript after trimming. Native output including Artha generation was deterministic. Invalid DTOs, routes and secret fields were rejected. The generated Artha stubs and every diagnostic have not been exhaustively compared. |
| AOT and templates | `PARTIAL` | Checks literal routes and template contexts, prunes unreachable templates, hashes assets and caches optimized output. Static publication requires explicit marking. A copied embedded web binary served GET, HEAD and conditional requests and refused traversal. Source scanning cannot prove properties of arbitrary dynamic routing. |
| Shield and Doctor | `PARTIAL` | Policy validation, scrubbed web launch, reload and static ELF, library, kernel, CPU, package, tool and asset checks are native. Explicit launch is a bounded process check. The richer reference supervisor and universal sandbox enforcement remain gaps. |
| Replay HTTP | `IMPLEMENTED` for the tested Linux flow | The native recorder produced v2 data readable by the reference. An HTTP 500 was recorded, prepared and reproduced by a compiled local harness. A false fix failed. Source drift was refused by default. An explicit assertion on the corrected build verified 200. |
| Fusion reports and Inspector | `PARTIAL` | Native PNG masking, capture consent, owner-only export, ZIP round trip, path rejection, resource data and two-way format checks passed. The Inspector window loaded a synthetic report. The final preview dialog and all window controls were not manually exercised after edits. UI events cannot drive an HTTP reproduction. |
| Deployment | `PARTIAL` | Local release HTTP, startup, concurrent requests and termination passed. No public deployment, database, production soak or independent security review was performed. |

## Installation and the Python boundary

Use the [quick start](../README.md#quick-start) and [dependencies](../DEPS.md). The application build no longer invokes a Python script for templates, manifest handling, code generation or native linking. Neither ordinary Linux startup nor the native recording, export or deployment path invokes Python. Native Fusion packages select native helpers explicitly. No Python fallback is selected if an executable is missing.

`bash tests/integration/no_python.sh` builds inside a fresh Bubblewrap mount and network namespace with an explicit executable inventory, host headers, shared libraries and matching Artha stdlib. It mounts framework sources without `src/cli`, excludes the host home and Python executables, runs Make install and Doctor, compiles static, fullstack, UI and Showcase projects, packages fullstack, checks HTTP 200 and stops with SIGTERM. This is an isolated build test on a Linux host, not a second distribution or a Python-free desktop certification.

### Python source inventory

The following groups cover the baseline Python sources and new optional measurement and test drivers. Paths without a suffix in the table denote `.py` files.

| Directory | Files and responsibilities |
|---|---|
| `src/cli` | `aurora` dispatch, compile, link, template and launcher reference. `manifest` handles TOML and permissions. `contracts`, `aot` and `live` supply validation and generation references. |
| `src/cli` | `doctor` dependency checks, `envsnap` system inventory, `hostplat` platform boundaries, `supervisor` process monitoring and `windows_fusion` WebView2 builds. Windows still uses this path. |
| `src/cli` | `replay` HTTP format and proxy, `reproduce` packages and verdicts, `report` offline reports, `recording` desktop session model, `bugreport` container, `pngsafe` image validation, `replay_capture` masking, `replay_export` export and `replay_send` legacy ZIP/sending tests. The native workflow disables uploads. |
| `scripts` | `check_deps` optional legacy compiler and dependency audit, including strict revision checking. |
| `benchmarks` | `run_benchmarks` web loads and comparison server, `replay_overhead` legacy proxy costs and `toolchain` comparative CLI timings. |
| `tests/unit` | `test_replay`, `test_phase2`, `test_bugreport`, `test_replay_send`, `test_native_replay`, `test_flagship_tooling` and `test_zero_port` exercise the reference, adapters, privacy and linkage. |
| `tests/integration` | `run_integration` HTTP behavior and lifecycle, `test_showcase` flagship application and `test_toolchain` native differential, security and reproduction cases. |
| `tests` and `tests/live` | `test_windows_fusion` platform packaging, `pointer` and the existing local `fusion_window_live` manual desktop checks. |

The reference tree remains because Windows and differential tests import it, and diagnostic and privacy parity across all configurations has not been demonstrated. The Linux release package excludes these files. Existing Windows and macOS work was left separate.

## Verification and limits

- `make test` passed. The run included Artha dev, o3 and sanitized builds, C ASan/UBSan suites, native and reference screenshot helpers, 24 reference Replay cases, 42 Phase 2 cases, 63 bug-report cases and six legacy sender tests. The reference s09 Fusion IPC scenario and Windows-only execution were skipped. Older v1 HTTP and AURBUG1 readers were additionally checked offline.
- `make PROFILE=release test-integration` passed. Dev and release each completed 4,000 keep-alive requests across 16 clients without errors. Tests also covered malformed input, upload limits, slow clients, path confinement, escaping and SIGTERM.
- `make fuzz-http` completed 1,000,000 seeded libFuzzer iterations with address and undefined-behavior sanitizers. This covers the request parser. It does not establish equivalent fuzz coverage for every file format.
- [Showcase](../examples/showcase) exercises routing, static resources, server-rendered pages, JSON, validated task input, session isolation, Live CSRF/origin/sequence checks, Contracts, AOT and explicit Shield confinement. The fullstack and UI examples additionally exercise dynamic parameters, compiled templates and form POST. Storage is in-memory. SQL adapters remain `DEFERRED`.
- Live Linux Fugo windows reached app-ready. A synthetic Inspector report reached WebKit load-finished. A later timer cleanup and review changes were verified by build and headless checks only. The release Replay-enabled desktop package was built without launching it. No Windows or macOS native CLI was tested.
- Replay uses Linux namespaces, loopback, a clean application environment and temporary home directories. Isolation does not provide a filesystem jail. Keep real credentials and production data out of the project. Supported resource controls are per-process address space, CPU affinity and elapsed time checks. Socket operations can delay cancellation. The source fingerprint covers standard project roots. It cannot attest to the entire toolchain, custom external inputs or a reporter's identity.
- The native proxy handles one exchange per connection and captures fewer headers than the reference. Redaction can make sessions inconclusive. Inventory comparisons cover resolvable ELF dependencies. The desktop graphs use process CPU time and peak RSS, excluding child WebViews. Cross-machine reproduction and automatic desktop event playback remain unverified.
- [Compiler notes](COMPILER.md) include the reproduced large-array compiler crash and general-purpose improvement. The current CI job needs a runner provisioned with the matching compiler, stdlib and native dependencies. Hosted CI was not executed.

## Measurements

See [benchmarks](BENCHMARKS.md) for raw samples, flags, CPU, memory and latency. Median CLI help measured 72.53 ms for Python and 1.09 ms for Artha. Unchanged dev rebuilds took 149.62 and 74.62 ms. Native report export was slower at 57.52 ms versus 46.39 ms, and the earlier native desktop app-ready median was 738.40 ms versus 670.10 ms. The tested release packages were below 10 MB excluding system dependencies. The release HTTP benchmark recorded 57,474.8 plaintext requests/s and 853.3 µs p99 on the final run. Host load varied substantially. These measurements do not establish production performance.
