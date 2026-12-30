<p align="center">
  <img src="docs/assets/aurora-icon.svg" width="132" alt="Aurora icon">
</p>

<h1 align="center">Aurora</h1>

<p align="center">
  <strong>Web and desktop apps in Artha.</strong><br>
  Static types, memory safety, and the web platform you already know.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#why-aurora">Why Aurora</a> ·
  <a href="#desktop-apps">Desktop apps</a> ·
  <a href="#aurora-replay-under-development">Replay</a> ·
  <a href="#documentation">Docs</a>
</p>

---

## Why Aurora

Aurora builds complete applications with [Artha](../torsu), a statically typed language with predictable memory ownership. Your interface stays standard HTML, CSS and JavaScript, so you keep the tools and skills you already have.

- **Start small.** A folder with an `index.html` is a working site. No boilerplate.
- **Grow when you need to.** Add an Artha backend for routes, templates and JSON when the project needs it.
- **Write the whole UI in Artha** if you prefer. Aurora emits plain HTML and CSS, and only adds a small script where a page must respond to input.
- **Ship to the web or the desktop** from the same project. The desktop build uses the system web view, with no open network ports.
- **Secure by default.** Request size and time limits, escaped output, path-traversal checks, and Linux Shield controls for applications that activate them.

## Quick start

On x86-64 Linux, install Make, Clang, a linker, binutils, pkg-config, libllhttp 9.3.x, OpenSSL and zlib development files. Use [arthac 0.3.0](docs/COMPILER.md) with its matching standard library in `../torsu/stdlib`. Set `ARTHAC` and `ARTHA_STDLIB` to absolute paths for other layouts. GTK 3 and WebKitGTK 4.1 are optional desktop dependencies.

```bash
make bootstrap check-deps
make install PREFIX="$HOME/.local"
export PATH="$HOME/.local/bin:$PATH"
aurora new my-app --template=fullstack
aurora dev my-app
```

Open `http://127.0.0.1:8080/` and stop the server with Ctrl+C. The installed command links to this checkout. Keep it and its build directory available. You can also run `build/aurora` directly.

```bash
aurora contracts check examples/showcase
aurora build examples/showcase --web --profile=release
aurora package my-app --out delivery
aurora build examples/fugo-desktop --desktop
```

Linux builds, launches and packages use the native Artha CLI. Python remains in the optional test and benchmark tools and the separate [Windows workflow](docs/WINDOWS.md). See the [migration report](docs/NATIVE_MIGRATION.md) for measured results, test coverage and release blockers.

## What you can build

| Project | What it is | Start with |
|---|---|---|
| **Showcase** | Multi-page website with SSR, forms, APIs, Contracts, Shield and Live | [`examples/showcase`](examples/showcase) |
| **Static site** | HTML, CSS, JavaScript and images, served as they are | [`examples/static-site`](examples/static-site) |
| **Full-stack app** | An Artha backend with routes, server-rendered templates and JSON, plus your front end | [`examples/fullstack-app`](examples/fullstack-app) |
| **Pure Artha UI** | Interfaces written in Artha that compile to HTML and CSS | [`examples/artha-ui-app`](examples/artha-ui-app) |
| **Desktop app** | Your web front end in a native window | [`examples/fugo-desktop`](examples/fugo-desktop) |

## Features

**Ahead-of-time compilation.** Routes and templates are checked at build time. Static parts are classified and pre-rendered, and assets are optimised.

**Contracts.** Define your data types once. Aurora generates the JSON Schema, OpenAPI 3.1 document, TypeScript client and Artha validators, and checks templates and routes against them.

**Shield.** Declare what your app may do in `aurora.toml`: file access, network and resource limits. The Showcase app explicitly enables Linux confinement. Use `aurora audit` for static policy checks and verify enforcement in your application.

**Live.** Interactive pages with explicit state and a runtime under 4 KiB. Actions are checked against CSRF tokens and sequence numbers.

**Fusion.** One project, two deployments: the web and a desktop window. The desktop build opens your page with `aurora://app`, typed IPC and a capability list. It never opens a TCP port.

## Desktop apps

Aurora Fusion turns your web front end into a native window with its own title bar, rounded corners, minimum size and fullscreen support.

```toml
# Linux reads these keys under [fusion]. Windows reads [fusion.windows] (see docs/WINDOWS.md).
[fusion]
title = "Fugo"
width = 1280
height = 720
min_width = 960
min_height = 580
borderless = true
rounded_corners = true
capabilities = ["window.minimize", "window.toggle_maximize", "window.close", "window.begin_drag"]
```

- **Linux:** GTK 3 and WebKitGTK 4.1. The desktop binary has no listening sockets.
- **Windows x64:** Microsoft Edge WebView2. Early support; see [docs/WINDOWS.md](docs/WINDOWS.md).
- **macOS:** not yet available.

Desktop apps get only the capabilities they list. Anything else is refused.

## Aurora Replay (under development)

> **Under development.** Replay is built and covered by automated tests on Linux, but live use is still being tested. Its interface and report format may change. It is off unless you turn it on.

Replay lets a person report a bug with a recording of what they did, not just a description. It captures the steps and, if they choose, screenshots of the app window.

**For people using an app that has Replay on:**

- **Super+Shift+F6** starts recording. A red indicator stays on screen while it runs. Press it again to stop.
- **F10** takes a screenshot of the app window while recording.
- When you stop, you can add a note describing the problem.
- The report is saved on your computer and its location is shown. **Nothing is uploaded.** You decide whether to send the file.
- Screenshots are left out unless you tick **Include screenshots**.
- Recording only covers the app's own window. It never captures other windows or your whole screen, and it does not record keystrokes outside the app.

**For developers:** turn it on in `aurora.toml`:

```toml
[replay]
enabled = true
```

Apps can offer a recording button through the `replay.toggle` capability. Review the summary and masked screenshots before saving. The native toolchain rejects `auto_send = true`. Use `aurora inspect report.aurbug` to open the standalone Aurora Replay Inspector (or `aurora inspect` for a file picker and drag-and-drop), `aurora inspect --text report.aurbug` / `--json` for headless output, or `aurora replay inspect-bug report.aurbug`. Run `aurora associations install` on Linux to register double-click support for `.aurbug` files. HTTP reproduction uses a separate `.aurora` fixture.

### Simplified CLI

Project-dependent commands discover `aurora.toml` automatically (explicit path > current directory > nearest parent):

```bash
aurora new myapp
cd myapp
aurora dev
aurora build            # or --desktop / --web
aurora run
aurora contracts        # defaults to check
aurora aot
aurora audit
aurora doctor
aurora clean            # removes generated build artifacts only
aurora inspect bug.aurbug
aurora replay prepare incident.aurora
aurora replay run incident.aurora
aurora completions bash # or fish / zsh
```

Full design and limits: [docs/REPLAY.md](docs/REPLAY.md).

## Documentation

| Guide | |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | How the pieces fit together |
| [Models and API](docs/API.md) | Static, full-stack and pure Artha UI |
| [Frontend](docs/FRONTEND.md) | Working with HTML, CSS and JavaScript |
| [AOT](docs/AOT.md) · [Contracts](docs/CONTRACTS.md) · [Shield](docs/SHIELD.md) · [Live](docs/LIVE.md) | The flagship features in detail |
| [Fusion](docs/FUSION.md) · [Windows](docs/WINDOWS.md) | Desktop apps |
| [Replay](docs/REPLAY.md) | Bug reports with recordings |
| [Security](docs/SECURITY.md) · [Deployment](docs/DEPLOYMENT.md) | Running Aurora safely |
| [Testing](docs/TESTING.md) · [Benchmarks](docs/BENCHMARKS.md) | Running the test suites and measuring performance |
| [Decisions](docs/DECISIONS.md) | Design decisions and their reasons |

## Principles

1. **Artha first.** Aurora is written in Artha and built by `arthac`.
2. **Standard web.** HTML, CSS and JavaScript are first-class, not shims.
3. **Simple to start.** Small projects need almost no setup.
4. **Lean.** Few dependencies, little runtime overhead.
5. **Reuse proven code.** No homemade cryptography, TLS or HTTP parsing.
6. **Measure before claiming.** Performance and security claims come with reproducible tests.

## Contributing

Read [AGENTS.md](AGENTS.md) for the engineering rules, then run the suites with `make test`. Keep changes focused, and update the docs in the same change as the behaviour.
