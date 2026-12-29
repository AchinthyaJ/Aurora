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
- **Secure by default.** Request size and time limits, escaped output, path-traversal checks, and an optional permission manifest that sandboxes the server on Linux.

## Quick start

```bash
# serve a static site with live development
python3 src/cli/aurora.py dev examples/static-site

# build and run the Fugo desktop example (Linux)
python3 src/cli/aurora.py build examples/fugo-desktop --desktop
build/dev/fugo-desktop-desktop
```

Create a new project:

```bash
python3 src/cli/aurora.py new my-app --template=fullstack
```

**You need:** Python 3 and the `arthac` 0.2.0 compiler. Desktop builds on Linux also need GTK 3 and WebKitGTK 4.1. Windows desktop builds need the WebView2 runtime; see [Windows](docs/WINDOWS.md).

## What you can build

| Project | What it is | Start with |
|---|---|---|
| **Static site** | HTML, CSS, JavaScript and images, served as they are | [`examples/static-site`](examples/static-site) |
| **Full-stack app** | An Artha backend with routes, server-rendered templates and JSON, plus your front end | [`examples/fullstack-app`](examples/fullstack-app) |
| **Pure Artha UI** | Interfaces written in Artha that compile to HTML and CSS | [`examples/artha-ui-app`](examples/artha-ui-app) |
| **Desktop app** | Your web front end in a native window | [`examples/fugo-desktop`](examples/fugo-desktop) |

## Features

**Ahead-of-time compilation.** Routes and templates are checked at build time. Static parts are classified and pre-rendered, and assets are optimised.

**Contracts.** Define your data types once. Aurora generates the JSON Schema, OpenAPI 3.1 document, TypeScript client and Artha validators, and checks templates and routes against them.

**Shield.** Declare what your app may do in `aurora.toml`: file access, network and resource limits. On Linux, Aurora enforces these with Landlock, seccomp and resource limits. `aurora audit` reports what is and isn't enforced.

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

Apps can offer a recording button through the `replay.toggle` capability. Developers can also let reports be sent automatically to an HTTPS endpoint they run (`auto_send`). That is opt-in, and users are told when a report is sent.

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
