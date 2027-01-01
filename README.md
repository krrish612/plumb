# plumb

A read-only [MCP](https://modelcontextprotocol.io) server for one local SQLite file. It lets an MCP client explore and query a database without being able to change it.

## What it exposes

| Name | Kind | Purpose |
|---|---|---|
| `list_tables` | tool | List every table and view |
| `describe_table` | tool | Show columns, primary key and foreign keys |
| `query_readonly` | tool | Run one `SELECT`, `WITH` or `VALUES` statement, up to 1000 rows (default 100) |
| `sqlite://schema` | resource | The whole schema as JSON, plus the file's SHA-256 |

## Run it

Requires Python 3.11 or later (tested on 3.11, 3.12 and 3.13). From the project root, in PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install "mcp>=1.30,<2" pytest

$env:PLUMB_DB = "sample/sample.db"
$env:PLUMB_DB_SHA256 = (Get-FileHash $env:PLUMB_DB -Algorithm SHA256).Hash
.venv\Scripts\python -m plumb.server
```

On macOS and Linux, Python is `.venv/bin/python`.

The server speaks JSON-RPC over stdio, so it waits silently for a client.

## Connect a client

For Claude Code, save this as `.mcp.json` in the project where you want to use it. Other MCP clients that take an `mcpServers` block use the same entry.

```json
{
  "mcpServers": {
    "plumb": {
      "type": "stdio",
      "command": "/path/to/plumb/.venv/Scripts/python",
      "args": ["-m", "plumb.server"],
      "env": {
        "PYTHONPATH": "/path/to/plumb",
        "PLUMB_DB": "/path/to/data.db",
        "PLUMB_DB_SHA256": "<64 hex characters>"
      }
    }
  }
}
```

`PYTHONPATH` is the folder that contains this README. Use absolute paths, and on Windows write them with forward slashes. `command` is the Python in the virtual environment, `.venv/bin/python` on macOS and Linux.

`sample/sample.db` is a small made-up library database. Build another copy with `python scripts/make_sample_db.py <new-file.db>`.

## Security model

SQL from a model is untrusted input, so several layers each refuse writes:

- **`mode=ro` and `immutable=1`**: the file is opened read-only, and SQLite creates no `-wal` or `-shm` files beside it.
- **`PRAGMA query_only = ON`** on every connection.
- **Authorizer, deny by default**: SQLite itself refuses anything that is not a read, including `ATTACH`, `VACUUM INTO` and attempts to turn `query_only` off.
- **Required `PLUMB_DB_SHA256`**: the file is checked at startup and before every operation. A mismatch or a non-empty WAL file is refused.
- **Worker process**: each query runs in its own short-lived process, which is ended at the time limit even in the middle of a slow function call.

## Operations

| Limit | Value |
|---|---|
| Query time | 5 seconds |
| SQL length | 10,000 characters |
| Rows | 100 by default, 1000 at most |
| One value | 1 MB |
| One response | about 1 MB of row data, then `truncated` is true |

- **Serve snapshots, not live databases.** `immutable=1` means SQLite takes no locks and assumes the file will not change. A write during a read could give a wrong answer before the next call refuses the file.
- **WAL databases must be checkpointed.** If a non-empty `-wal` file sits beside the database, every call is refused. Run `PRAGMA wal_checkpoint(TRUNCATE)` with a writable connection, close it, then compute the checksum.
- **After any change to the file**, update `PLUMB_DB_SHA256` and restart the server.
- **Cost per call**: the whole file is hashed each time, and each query also starts a Python process (about 0.2 seconds).
- **Large sorts** can use temporary disk space until the query ends.
- **Every table is readable.** Leave out anything the client should not see.
- **Logs** go to stderr. Bad configuration exits with code 1 and a one-line reason.

[DECISION.md](DECISION.md) has the full reasoning, including why `mode=ro` and `query_only` are not enough on their own.

## Verify

```powershell
.venv\Scripts\python -m pytest -q
.venv\Scripts\python scripts/smoke_stdio.py sample/sample.db
```

CI runs both on Ubuntu with Python 3.11, 3.12 and 3.13.

## License

MIT — see [LICENSE](LICENSE).
