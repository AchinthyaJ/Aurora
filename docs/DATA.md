# Data, Database & Serialization Architecture (`DATA.md`)

**Status:** JSON encoder/decoder `PROPOSED` for M1; Database drivers, pooling, and migrations `DEFERRED` past M1 (design ratified under `ADR-008`).

## 1. Guiding Principles

- **Do not reinvent database engines** (Principle 7): wrap mature C client libraries (`libsqlite3`, `libpq`) via thin, audited `unsafe:` adapters.
- **Parameterized queries only by construction:** Never provide string-interpolated SQL execution helpers as the default API.
- **Zero ORM in early milestones:** Keep SQL explicit, inspectable, and predictable (no hidden N+1 queries or dynamic reflection).
- **No dynamic `Value` boxing for hot JSON paths:** Stream directly to/from typed structs and `u8[]` buffers.

## 2. Serialization (`aurora.data.json`, M1)

### `JsonWriter` (Streaming Encoder)
- Writes directly into `WebResponse`'s reusable `u8[]` buffer (zero intermediate string allocations).
- Automatically escapes `"`, `\`, and control characters `0x00..0x1F` (`\n`, `\r`, `\t`, `\u00XX`).
- Validates/enforces UTF-8 string bytes and rejects `NaN`/`Infinity` floats (RFC 8259 forbids them; caller explicitly picks `null` or error).
- Tracks minimal container stack (`Object`/`Array` comma state) with fixed nesting cap (e.g., `MAX_JSON_DEPTH = 64`).

### `JsonReader` (Bounded Parser, M1/M2)
- Pull-based / token-stream parser operating over `Slice[u8]` (fits `arthac` MVS Option B — zero stored views, zero heap AST required!).
- Enforces hard limits: `max_bytes`, `max_depth` (default `32`–`64`), `max_string_len`, `max_object_keys` (guards against deeply nested or bomb payloads).
- Strict RFC 8259 validation: rejects trailing garbage, invalid UTF-8, unescaped control chars, duplicate-key ambiguity policies documented explicitly.
- Parses numbers into typed `Result[i64, JsonError]` / `Result[f64, JsonError]` (never calls aborting `int(str)`!).

### Future Compile-Time Codegen (`C-09`)
- Once `arthac` gains `comptime` / `interface` (`C-06`, `C-09`), Aurora can generate zero-allocation `write_json(inout w, val)` / `read_json(inout r) -> Result[T, JsonError]` directly from struct definitions (benefiting all Artha projects, not just Aurora).

## 3. Database Architecture (`DEFERRED` past M1)

```mermaid
flowchart TD
    App["App Handler / Repository"] --> API["aurora.data (Query Params, Result[Rows, DbError], Transactions)"]
    API --> SQLite["aurora.data.sqlite (libsqlite3 via extern C)"]
    API --> PG["aurora.data.pg (libpq via extern C)"]
    SQLite --> File["SQLite DB File (WAL mode default)"]
    PG --> Server["PostgreSQL Server (TLS enabled in prod)"]
```

### Engine Roadmap
1. **SQLite (`libsqlite3`) — first DB milestone (post-M1):**
   - Ideal for zero-config single-node apps, prototypes, local dev, and embedded deployments.
   - Safe defaults: `PRAGMA journal_mode = WAL;`, `PRAGMA foreign_keys = ON;`, explicit `busy_timeout`, prepared statement binding (`sqlite3_bind_*` only).
   - Note on `epoll` concurrency (`ADR-002`): SQLite calls are synchronous/file-blocking; keep write transactions short in single-threaded workers or offload heavy queries to dedicated worker processes/threads once `arthac` supports `C-08`.
2. **PostgreSQL (`libpq`) — production multi-node milestone:**
   - Uses `PQexecParams` / `PQprepare` + `PQexecPrepared` (strictly parameterized — never `PQexec` with user input).
   - Enforce TLS (`sslmode=verify-full` in production configs), statement timeouts, and non-blocking libpq polling (`PQconnectPoll`/`PQsendQuery`/`PQflush` integrated with `epoll`) so queries don't stall the event loop!
3. **Additional engines (MySQL, Redis, etc.):** Community/separate packages outside core Aurora.

### Parameter Binding & Safety
- All query APIs accept a static SQL template (`str` / literal) plus typed bound parameter values (`i64`, `f64`, `bool`, `Slice[u8]`, `Null`).
- Prepared statement caching keyed by static query ID (avoids repeated parse/plan cost).
- Resource ownership: `Statement`, `Connection`, and `Transaction` wrap raw C pointers in non-`Copy` structs with deterministic `Drop` (auto-rollback uncommitted transaction on drop!).

### Connection Pooling
- Bounded fixed-size pool (`min_conns`, `max_conns`, `acquire_timeout`, `idle_timeout`, `max_lifetime`).
- Explicit overload behavior (`DbError.PoolExhausted` → HTTP `503` after timeout, never unbounded queueing).
- Health checks on stale connections (`SELECT 1` or libpq status check).

## 4. Schema Migrations (`DEFERRED` past M1)

- Plain ordered SQL files (`migrations/0001_init.sql`, `0002_add_users.sql`).
- Tracked in an `_aurora_migrations` table storing version, SHA-256 checksum, and applied timestamp.
- Reject modified historical migrations (checksum mismatch error).
- Execute each migration inside a transaction where the engine supports transactional DDL (PostgreSQL, SQLite).
- Acquire an advisory/exclusive lock so concurrent startup of multiple prefork workers never races migrations.

## 5. `arthac` Prerequisites for `aurora.data`

- Linker flags `-l sqlite3` / `-l pq` (workaround today: `--emit-obj` + `clang` in `aurora build`, `C-01`).
- Non-aborting number parsing (`C-07`) — critical for `JsonReader`.
- `Map[K, V]` / `Drop`-element `Vec[T]` (`C-04`) and `interface` (`C-06`) — optional ergonomics for generic row mapping and driver abstraction.
