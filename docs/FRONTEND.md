# Frontend Integration (`FRONTEND.md`)

**Status:** `PROPOSED` (implements Principle 2: standard HTML, CSS, JavaScript, and TypeScript are first-class citizens).

## 1. Philosophy

Aurora does **not** force developers into a custom markup language, proprietary CSS compiler, or mandatory JavaScript bundler. Existing websites, design systems, Tailwind/PostCSS pipelines, vanilla JS modules, or React/Vue/Svelte/Vite SPAs work unchanged alongside Aurora.

## 2. Standard Project Layout (Convention Over Configuration)

```text
my-app/
├── public/                 # Static assets served directly (Model A needs ONLY this!)
│   ├── index.html
│   ├── styles.css
│   ├── app.js
│   ├── fonts/
│   └── images/
├── templates/              # Optional server-side HTML templates (Model B)
│   ├── layout.aurora.html
│   └── home.aurora.html
├── src/                    # Optional Artha backend / Model C UI (Models B & C)
│   └── main.artha
└── aurora.toml             # Optional configuration override
```

- **Model A (Static):** Only `public/` exists. `aurora dev` serves it with zero Artha code.
- **Model B (Full-Stack):** Artha serves API routes and `templates/`, while `public/` holds standard CSS/JS/media. JavaScript is strictly optional for classic HTML-form + SSR apps.
- **Model C (Pure Artha):** Artha generates HTML/CSS directly; `public/` holds optional static images, fonts, or custom scripts.

## 3. Static Asset Serving & Caching (`aurora.assets`)

- **MIME types:** Built-in table for common web formats (`text/html; charset=utf-8`, `text/css; charset=utf-8`, `text/javascript; charset=utf-8`, `application/json; charset=utf-8`, `image/svg+xml`, `image/png`, `image/jpeg`, `image/webp`, `font/woff2`, `application/wasm`, etc.) with safe fallback `application/octet-stream` and `X-Content-Type-Options: nosniff`.
- **Conditional requests:** `ETag` (weak/strong hash or size+mtime in dev) + `If-None-Match` → `304 Not Modified`.
- **Cache-Control defaults:**
  - **Dev mode:** `no-cache` (instant edits, no stale assets).
  - **Production:**
    - Fingerprinted assets (e.g., `app.<hash>.css`): `public, max-age=31536000, immutable`.
    - HTML pages & unhashed assets: `no-cache` or short `max-age` with `ETag` revalidation.
- **Compression:** Pre-compressed `.br` / `.gz` sibling negotiation (generated at `aurora build` time — zero hot-path CPU penalty!) in production; dynamic gzip/brotli deferred behind reverse proxy or opt-in middleware.
- **Range requests (`Accept-Ranges: bytes`):** `PROPOSED` for video/audio/large downloads (post-M1).

## 4. TypeScript, Bundlers & External Frontend Toolchains

Aurora intentionally does **not** reimplement Vite, esbuild, LightningCSS, or Sass:
- **Vanilla HTML/CSS/ES modules:** Work directly with zero Node/npm required.
- **Optional external toolchain:** If a project uses TypeScript, Tailwind, Vite, etc., `aurora.toml` can declare a build hook and dev proxy target (or watch output directory `dist/`):
  - Dev: `aurora dev` serves backend routes + proxies frontend dev server (preserving HMR) OR watches `dist/`.
  - Prod: external bundler outputs hashed assets + manifest JSON into `dist/`; Aurora serves `dist/` (or embeds it via `--embed-assets`).
- Keeping Aurora decoupled from Node.js keeps simple apps lightweight and dependency-free.

## 5. Development Mode Experience (`PROPOSED`, M2)

- **Model A:** `aurora dev` watches `public/` (`inotify` on Linux) and optionally injects a tiny dev-only live-reload WebSocket/SSE script (stripped completely in production builds, never weakens production CSP).
- **Model B:** Recompiles changed `.aurora.html` templates and Artha code, restarts the worker cleanly on success, and keeps serving a clear error page or terminal diagnostic if compilation fails (never silently serves stale code without warning).
- **Source hygiene:** `public/` never serves dotfiles (`.env`, `.git`, `.htaccess`), backup files, or paths outside the canonical root ([SECURITY.md](SECURITY.md)).

## 6. Forms, Progressive Enhancement & Islands

- Standard `<form method="POST" action="...">` + `application/x-www-form-urlencoded` (and `multipart/form-data` post-M1) work with **zero JavaScript**.
- Rich client components ("islands") can mount on any HTML element rendered by Model B templates or Model C Artha components using standard `<script type="module" src="...">`.
- `aurora.ui` shares the same escaping guarantees regardless of whether JS is present.
