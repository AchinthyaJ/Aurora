# Pure Artha UI & Template Model (`UI.md`)

**Status:** `PROPOSED` (pending approval of `ADR-004`, `ADR-005`, `ADR-006`).
**Independence note:** Aurora UI renders standard HTML/CSS/JS inside web browsers. It has **zero** dependency on ArthaGFX.

## 1. Shared Foundation: `HtmlWriter`

Both Model B server-side templates and Model C Pure Artha UI components compile down to functions writing escaped UTF-8 bytes into a single contiguous `HtmlWriter` buffer (`u8[]` — owned directly inside the reusable `WebResponse` buffer, avoiding intermediate string allocations!).

```mermaid
flowchart LR
    T["Model B: .aurora.html Template"] -->|"aurora build codegen"| FN["Typed Artha render fn(props, inout HtmlWriter)"]
    C["Model C: Pure Artha Component"] --> FN
    FN --> ESC["Context-Aware Escaping (aurora.ui / aurora.security)"]
    ESC --> BUF["Single Contiguous Response Buffer (u8[])"]
    BUF --> HTTP["Browser (Standard HTML + CSS + optional JS)"]
```

### Escaping Contexts (Security by Default)

| Context | Rule | API Behavior |
|---|---|---|
| HTML text body | Escape `&`, `<`, `>`, `"`, `'` | Default for all `{{ expr }}` and `w.text(...)` |
| Quoted HTML attribute (`"..."`) | Escape `&`, `<`, `>`, `"`, `'`, reject unquoted dynamic attrs | `w.attr(name, value)` |
| URL attribute (`href`, `src`, `action`) | Allow safe schemes (`http:`, `https:`, `mailto:`, relative `/`, `#`, `?`); block `javascript:`, `vbscript:`, dangerous `data:` | `w.attr_url(name, value)` |
| HTML tag / attribute names | Static allow-list or strict ASCII identifier validation | Reject arbitrary user-controlled tag/attr names |
| `<script>` / `<style>` context | Never interpolate raw strings directly; serialize JSON data safely inside `<script type="application/json">` escaping `</script>` (`<` → `\u003c`) | Explicit helper |
| Trusted raw HTML | Never implicit | Explicit `{{{ expr }}}` or `w.raw_trusted(...)` (easy to audit) |

## 2. Model B — Server-Side Templates (`.aurora.html`, `ADR-004`)

### Design Goals
- Looks like ordinary HTML so designers and frontend developers can edit it directly.
- Compiles to typed Artha functions at build time (zero runtime template interpreter, zero dynamic `Value` boxing, catches typos/type errors before deployment).
- Fast incremental rebuild: regenerate only modified `.aurora.html` files.

### Proposed Minimal Template Syntax (`PROPOSED` — not implemented)

```html
<!-- templates/greeting.aurora.html (PROPOSED syntax, NOT yet implemented) -->
@layout("layout.aurora.html")
@param(str name)
@param(bool show_badge)

<section class="hero">
  <h1>Hello, {{ name }}</h1>
  @if(show_badge):
    <span class="badge">Member</span>
  @end
</section>
```

- **M1 scope:** Layouts, partials, `{{ expr }}` auto-escaped text, `{{{ expr }}}` explicit raw HTML, `@if`/`@else`, `@for` over simple collections.
- **Deferred:** Slots with named parameters, compile-time CSS scoping, hot in-memory template reload without recompile, direct `arthac` `comptime` integration (`C-09`).

## 3. Model C — Pure Artha UI Components (`ADR-005`)

Because `arthac 0.2.0` has no Virtual DOM-friendly `Drop`-element recursive trees, no stored `Slice[T]` fields, and no closures yet, **immediate-mode streaming `HtmlWriter` components** are both the fastest AND cleanest MVS-native design:

- Every component is a plain Artha function taking typed value props and `inout HtmlWriter w`.
- Zero heap-allocated VDOM nodes, zero tree diffing on SSR, single contiguous response buffer.
- Reusable components compose by calling child component functions directly.
- **Slots/children:** Initially expressed as `open_*` / `close_*` paired helpers (e.g., `card_begin(w, title)` / `card_end(w)`) or generated layout wrappers; once `arthac` adds `FnPtr`/closures (`C-02`), scoped callback slots (`card(w, title, body_fn)`) can layer cleanly on top.
- **Styling:** Developers can use standard CSS files, utility classes, or inline component CSS registration deduplicated by component ID at response/build time (no CSS-in-JS runtime required).

## 4. Browser-Side Interactivity Without Mandatory SPA JS (`ADR-006`)

Progressive interactivity tiers (developers opt in strictly to what a page needs):

| Tier | Mechanism | JS Sent | Best For |
|---|---|---|---|
| **Tier 0 — Static / Pure SSR** | Plain HTML links & `<form>` submissions | **0 bytes** | Docs, blogs, content sites, admin forms |
| **Tier 1 — Aurora Partial Updates** | Optional tiny standard JS helper (`data-aurora-*` attributes) fetching HTML fragments from Artha endpoints and swapping target DOM nodes | Small (~few KB, gzipped) | Live search, inline edits, tabs, modals, pagination, form validation |
| **Tier 2 — Live Updates** | SSE / WebSocket fragment pushes (`aurora.realtime`, deferred past M1) | Same tiny helper | Dashboards, chat, notifications |
| **Tier 3 — Custom JS/TS Islands** | Developer's own ES module / TypeScript / framework widget mounted on a node | App-controlled | Charts, editors, maps, heavy client state |
| **Tier 4 — Future Artha-to-WASM** | Compiling Artha UI logic to `wasm32` (`DEFERRED` — requires `arthac` `C-13`) | Experimental | Compute-heavy browser widgets written purely in Artha |

### State Management Principles
- **Server is the source of truth** for Tiers 0–2 (URL query params, cookies/sessions, DB).
- **Minimal ephemeral UI state** (open/closed menus, active tab) stays in native HTML (`<details>`, `<dialog>`, `:target`, CSS) or tiny `data-aurora-*` client hooks.
- **No hidden RPC serialization magic** in M1: explicit HTTP routes and HTML fragments keep debugging trivial in browser DevTools.

## 5. WebAssembly Feasibility Assessment (`DEFERRED`)

Investigated against `arthac 0.2.0`:
- **Current status:** `arthac` only targets `x86_64-unknown-linux-gnu` via LLVM 23 C API + SysV AMD64 ABI (`sysv.rs`). There is **no** `wasm32` target spec, no WASM ABI lowering, no browser DOM bindings, and no `wasm-ld` driver path.
- **Why it is NOT a prerequisite:** HTML/CSS + optional tiny JS already covers 95%+ of Model A, B, and C applications with smaller initial download sizes, better SEO, faster first paint, and simpler debugging.
- **Future path:** If `arthac` adds a general-purpose `wasm32-unknown-unknown` / WASI target (`C-13`, useful for sandboxed plugins and portable CLIs too), Model C can optionally compile client-side widgets or pure validation logic shared between server and browser.
