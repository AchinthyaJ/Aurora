# Aurora Live — Interactive Applications Without Developer-Written JavaScript (`LIVE.md`)

**Status:** `PARTIAL` (minimal progressive-enhancement runtime [src/live/aurora-live.js](../src/live/aurora-live.js) and typed action/state validator + Artha dispatch codegen [src/cli/live.py](../src/cli/live.py) implemented and unit-tested; full end-to-end compiled Artha Live server demo awaits `arthac` access in build environment).
**ADR:** `ADR-016` (`RATIFIED` 2026-12-28, see [DECISIONS.md](DECISIONS.md)).

## 1. Design Principles

- **Ordinary Artha code:** Zero decorators, zero closures, zero `FnPtr` requirement. Reuses the verified Route-ID / Action-ID `match(...)` pattern (`ADR-003`).
- **Standard HTML & CSS first:** Semantic HTML, keyboard accessibility, focus preservation, `aria-live` announcements.
- **Zero JS for static pages:** The Live runtime is **only** injected on pages that declare interactive actions/components.
- **No mandatory virtual DOM:** Targeted DOM region swaps (`innerHTML` sanitized server HTML or `textContent` / `outerHTML` replacement) driven by server-rendered fragments.
- **Progressive enhancement:** Standard `<form method="post">` and `<a href="...">` continue working even with JavaScript disabled.

## 2. Verified `arthac 0.2.0`-Compatible Public API Shape

```artha
// Compatible with arthac 0.2.0 (no closures, no decorators, no FnPtr)
const int ACTION_INCREMENT = 101
const int ACTION_ADD_TASK = 102
const int ACTION_TOGGLE_TASK = 103

fn dispatch_live(int action_id, LiveContext ctx, inout HtmlState st, inout ByteBuf out):
    match(action_id):
        case ACTION_INCREMENT:
            // validated state update -> render updated counter fragment
            render_counter(st, out, ctx.counter)
        case ACTION_ADD_TASK:
            render_task_list(st, out, ctx.tasks)
        case ACTION_TOGGLE_TASK:
            render_task_list(st, out, ctx.tasks)
        default:
            // Unknown action IDs are rejected with 403/404 — never dispatched dynamically!
            int _reject = 0
```

## 3. Explicit State Ownership Model

Every piece of Live state MUST declare its ownership scope. Global mutable variables are **forbidden** as private per-user state (checked by `src/cli/live.py` and `aurora audit`):

| Scope | Lifetime | Visibility | Typical Use |
|---|---|---|---|
| `REQUEST` | Single HTTP request | Current request only | Form input, validation errors, flash message |
| `SESSION` | User session (TTL) | Single authenticated/anonymous browser session (CSPRNG ID) | Shopping cart, preferences, counter per user |
| `COMPONENT` | Single mounted component instance | Deterministic component ID within session | Expanded accordion, sort column, inline edit state |
| `APP_SHARED` | Process lifetime | All users (explicitly opt-in, public non-secret data only) | Read-mostly public config, aggregate counters |
| `BROWSER` | Client tab / DOM | Single browser tab | Unsaved draft input, focus state |

## 4. Minimal Browser Runtime (`src/live/aurora-live.js`)

- Zero dependencies, strict CSP-compliant (no `eval`, no `new Function`, no inline event handlers).
- Declarative attributes:
  - `data-aurora-action="<id>"` — dispatches registered integer action ID via `fetch` POST.
  - `data-aurora-target="<css-selector>"` — DOM region updated with returned fragment.
  - `data-aurora-swap="inner|outer|append|prepend|text"` — explicit swap strategy (`text` avoids HTML parsing entirely).
  - `data-aurora-confirm="<msg>"` — accessible confirmation before destructive action.
  - `data-aurora-csrf` (meta tag `<meta name="aurora-csrf" content="...">`) — attached as `X-Aurora-CSRF` header.
- Reliability guards:
  - Monotonic `X-Aurora-Seq` counter discards stale out-of-order responses!
  - `aria-busy="true"` + in-flight dedup prevents accidental duplicate non-idempotent submissions!
  - Network/error states announce via `aria-live="polite"` without wiping user input!

## 5. Security Model

- **Strict integer action allowlist:** Client sends numeric/registered action ID; server dispatches via static `match(action_id)` only — **impossible** for a client to invoke arbitrary native functions.
- **Mandatory CSRF protection** on every mutating Live action (`POST`/`PUT`/`PATCH`/`DELETE`), verified alongside `Origin`/`Sec-Fetch-Site`.
- **Session isolation & authorization:** Server validates session ownership on every component update.
- **Payload & rate limits:** Enforced identically to regular routes via [Aurora Shield](SHIELD.md).

## 6. Measured Payload Budget

| Metric | Target | Current (`src/live/aurora-live.js`) |
|---|---|---|
| Static page JS payload | `0 B` | `0 B` |
| Interactive runtime raw size | `< 4 KiB` | **`3,310 B`** (`src/live/aurora-live.js`, verified in `tests/unit/test_flagship_tooling.py`) |
| Interactive runtime gzip size | `< 2 KiB` | **`1,272 B`** (gzip -9, verified in `tests/unit/test_flagship_tooling.py`) |
| Virtual DOM library | `0 B` | `0 B` (none) |
