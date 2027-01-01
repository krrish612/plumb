# ADR-0001: plumb, a read-only SQLite MCP server

**Date**: 2027-01-01
**Status**: accepted (2027-01-01)

## 1. Context

`plumb` is a greenfield, standalone MCP server. It gives an MCP client read access to one real, local SQLite file through exactly 3 tools (`list_tables`, `describe_table`, `query_readonly`) and 1 resource (`sqlite://schema`), over stdio.

Forces:

- The SQL comes from a model, so it is untrusted input.
- The server must never change the database or create other files.
- stdout carries JSON-RPC frames only. On this machine Python's default stdout encoding is `cp1252`.
- RAM use stays low. Dependencies are limited to `mcp`, `pytest` and the standard library.

Environment observed on 2027-01-01: empty target directory, Python 3.13.5, `mcp` 1.30.0, `pytest` 9.0.2, SQLite 3.49.1.

## 2. Decision

### 2.1 Data source

Use a local SQLite file instead of GitHub Issues. It is deterministic, needs no network or credentials, and read-only access can be enforced by the engine.

### 2.2 Module boundary

- `plumb/source.py` owns connections, SQL execution, limits and SHA-256 verification. It does not import `mcp`.
- `plumb/server.py` owns MCP registration, input validation and stdio transport. It does not import `sqlite3`.

```
MCP client <--stdio JSON-RPC--> plumb/server.py --> plumb/source.py --> one .db file
                                     |
                                     +--> stderr (logs)
```

### 2.3 Configuration

The operator sets these at startup. No tool accepts a path.

- `PLUMB_DB`: path to the database file.
- `PLUMB_DB_SHA256`: expected SHA-256, 64 hex characters.

Both are required. If either is missing or wrong, the server writes the reason to stderr and exits non-zero.

### 2.4 Tool and resource schemas

**`list_tables`**

- Input: none
- Output: `{"tables": [{"name": str, "type": "table" | "view"}]}`, sorted by name, without `sqlite_*` internals

**`describe_table`**

- Input: `{"table": str}`, 1 to 255 characters
- Output: `{"name": str, "type": "table" | "view", "columns": [{"name": str, "type": str, "nullable": bool, "default": str | null, "primary_key": int}], "foreign_keys": [{"column": str, "references_table": str, "references_column": str | null}]}`
- `primary_key` is 0, or the 1-based position in the key
- An unknown table is an error that points to `list_tables`

**`query_readonly`**

- Input: `{"sql": str, "max_rows": int = 100}`, `sql` 1 to 10,000 characters, `max_rows` 1 to 1000
- Output: `{"columns": [str], "rows": [[value]], "row_count": int, "truncated": bool}`
- Rows are arrays, so duplicate column names survive
- Blobs become `{"base64": str}`. Infinite floats become the strings `"Infinity"` and `"-Infinity"`. Invalid UTF-8 is decoded with replacement characters

**`sqlite://schema`**

- MIME type `application/json`
- Body: `{"sha256": str, "tables": [<describe_table output>]}`

Failures return MCP tool errors (`isError: true`) with a short message. Messages do not contain the absolute database path.

## 3. Security model

Probes run against SQLite 3.49.1 showed that `mode=ro` plus `PRAGMA query_only = ON` is not sufficient for untrusted SQL:

- `PRAGMA query_only = OFF` was accepted.
- `ATTACH` succeeded and created a new empty file.
- `VACUUM INTO` returned an error but still left an empty file on disk.

With an authorizer callback added, all three were denied and no file was created. The layers are therefore:

1. **`mode=ro&immutable=1` URI.** `mode=ro` alone created `-shm` and `-wal` files when opening a WAL-mode database, and `immutable=1` stops that. Built with `Path.as_uri()`, so spaces, `#` and parentheses in paths are safe. A missing file is an error, never created.
2. **`PRAGMA query_only = ON`** on every connection.
3. **Statement allowlist.** After leading comments and whitespace, the first keyword must be `SELECT`, `WITH` or `VALUES`. This gives clear errors. It is not the enforcement layer, because `WITH ... INSERT` passes it.
4. **Authorizer, default deny.** On the query connection only select, read, recursive and function actions are allowed, and `load_extension` is refused. The one exception is `PRAGMA data_version` with no argument, a read-only counter that FTS5 full-text tables need. This blocks writes, `ATTACH`, `VACUUM`, `PRAGMA` and transactions.
5. **One statement per call**, enforced by `sqlite3`'s `execute`.
6. **Resource limits.** 1 MB per value, about 1 MB per response, incremental row fetching, and a 5 s deadline. Each query runs in its own worker process, which ends itself at the deadline. SQLite's progress handler was tried first and is not enough: it is only checked between steps, and a single `instr`, `replace`, `LIKE` or `GLOB` call on large values ran far past the limit.
7. **SHA-256 check.** The file is hashed in chunks before each operation, and a mismatch refuses the call.
8. **Sidecar check.** A non-empty `-wal` or `-journal` file refuses the call. In the probe, a commit held in the WAL left the main file's hash unchanged, so the checksum alone would miss it.
9. **No filesystem access through tools.** The path is fixed at startup.

Table introspection uses fixed SQL with bound parameters on a separate connection that never runs client SQL.

Residual risks:

- The file could change between the hash and the end of the read. `immutable=1` takes no locks, so a write in that window could give an inconsistent result; the next call would then refuse the file. Closing that gap needs a private copy, which is not worth it here.
- Anyone who controls the environment variables controls both the path and the expected hash.
- Every table in the file is readable. There is no per-table or per-column access control.

## 4. Alternatives considered

- **GitHub Issues API.** Realistic shared data, but adds network flakiness, rate limits and tokens, and tests would need mocks.
- **Raw SQLite inside `server.py`.** One file fewer, but mixes transport with security logic, and the read-only rules could not be tested without MCP.
- **Writable connection plus SQL filtering.** Simplest to open, but one parser mistake would become data loss.
- **`mode=ro` and `query_only` without an authorizer.** Less code, but fails the three probes in section 3.
- **Progress handler instead of a worker process.** About 0.2 s faster per query, but one function call could hang the server.
- **Optional checksum.** Easier setup, but the server would silently run unverified.

## 5. Consequences and verification plan

Positive:

- Read-only behavior is enforced by the engine, not by text matching alone.
- `source.py` can be tested without MCP, and the tests need no network.

Negative:

- Any legitimate database change requires a new `PLUMB_DB_SHA256`, so this suits snapshots, not live databases.
- Hashing costs a full file read per operation, which will be slow on very large files. Each query also pays about 0.2 s to start its worker process.
- `EXPLAIN` and `PRAGMA` are unavailable through `query_readonly`.
- No `[build-system]` is declared, because a build backend would be an extra dependency. The server runs from the project root with `python -m plumb.server`.

Packaging: `requires-python >= 3.11` (needed for `Connection.setlimit`), `mcp>=1.30,<2`, and `pytest` with `pytest-cov` as dev dependencies. Async tests use `asyncio.run`, not `pytest-asyncio`.

Verification, run from the project root and repeated in CI:

- Phase 1: `python scripts/make_sample_db.py sample/sample.db` prints a SHA-256. A second run refuses to overwrite the file and exits non-zero.
- Phase 2: `python -m pytest -q tests/test_source.py` fails before `source.py` exists and passes after.
- Phase 3: `python -m pytest -q` passes, then `python scripts/smoke_stdio.py sample/sample.db` calls all 3 tools and reads the resource over real stdio.
