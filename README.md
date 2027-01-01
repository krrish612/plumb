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

Requires Python 3.11 or later (tested on 3.13). From the project root, in PowerShell:

```powershell
python -m pip install "mcp>=1.30,<2" pytest

$env:PLUMB_DB = "sample/sample.db"
$env:PLUMB_DB_SHA256 = (Get-FileHash $env:PLUMB_DB -Algorithm SHA256).Hash
python -m plumb.server
```

The server speaks JSON-RPC over stdio, so it waits silently for a client. To register it with one, run the same command with the project root as the working directory and both variables set.

`sample/sample.db` is a small made-up library database. Build another copy with `python scripts/make_sample_db.py <new-file.db>`.

## Security model

SQL from a model is untrusted input, so several layers each refuse writes:

- **`mode=ro` and `immutable=1`**: the file is opened read-only, and SQLite creates no `-wal` or `-shm` files beside it.
- **`PRAGMA query_only = ON`** on every connection.
- **Authorizer, deny by default**: SQLite itself refuses anything that is not a read, including `ATTACH`, `VACUUM INTO` and attempts to turn `query_only` off.
- **Required `PLUMB_DB_SHA256`**: the file is checked at startup and before every operation. A mismatch or a non-empty WAL file is refused.
- **Limits**: 5 seconds per query, 1 MB per value and about 1 MB per response.

Limitations:

- It is meant for snapshots. Any change to the database needs a new checksum, and the file should not be written to while it is being served.
- Every table in the file is readable.

[DECISION.md](DECISION.md) has the full reasoning, including why `mode=ro` and `query_only` are not enough on their own.

## Verify

```powershell
python -m pytest -q
python scripts/smoke_stdio.py sample/sample.db
```

## License

MIT — see [LICENSE](LICENSE).
