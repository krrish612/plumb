"""Read-only access to one checksummed SQLite file.

All SQLite access, limits and integrity checks live here. See DECISION.md, section 3.

Client SQL runs in a short-lived worker process: this file, run as a script. SQLite checks
for interruption only between steps, so one call such as instr() on large values could run
for minutes. Ending the process is the only time limit that always holds.
"""

import base64
import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

QUERY_SECONDS = 5.0
MAX_VALUE_BYTES = 1_000_000
MAX_RESPONSE_BYTES = 1_000_000
TIMED_OUT = 75  # Worker exit code

# Atomic group and possessive repeat: hostile comment runs cannot cause backtracking.
_FIRST_KEYWORD = re.compile(r"(?>\s+|--[^\n]*|/\*.*?\*/)*+([A-Za-z]+)", re.DOTALL)
_READ_KEYWORDS = {"SELECT", "WITH", "VALUES"}
_READ_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_RECURSIVE}


class SourceError(Exception):
    """A failure that is safe to show to the client."""


def _require_read_statement(sql: str) -> None:
    """Give a clear error for non-read SQL. The authorizer is the real barrier."""
    match = _FIRST_KEYWORD.match(sql)
    if match is None or match[1].upper() not in _READ_KEYWORDS:
        raise SourceError("Only a single SELECT, WITH or VALUES statement is allowed.")


def _authorize(action: int, arg1: str | None, arg2: str | None, db: str | None, trigger: str | None) -> int:
    """Deny everything that is not a plain read."""
    if action in _READ_ACTIONS:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() != "load_extension":
        return sqlite3.SQLITE_OK
    # FTS5 reads this counter internally. With no argument it changes nothing.
    if action == sqlite3.SQLITE_PRAGMA and arg1 == "data_version" and arg2 is None:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def _to_json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode("ascii")}
    if isinstance(value, float) and math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    return value


def _verify(path: Path, expected_sha256: str) -> None:
    """Refuse the file if it changed, or if changes are pending outside it."""
    try:
        for suffix, state in (("-wal", "uncheckpointed"), ("-journal", "unfinished")):
            sidecar = path.with_name(path.name + suffix)
            if sidecar.exists() and sidecar.stat().st_size > 0:
                raise SourceError(f"The database has {state} changes in a {suffix} file.")
        with path.open("rb") as file:
            actual = hashlib.file_digest(file, "sha256").hexdigest()
    except OSError as error:
        raise SourceError("The database file cannot be read.") from error
    if actual != expected_sha256:
        raise SourceError("The database file does not match its expected SHA-256.")


def _decode(data: bytes) -> str:
    return data.decode("utf-8", "replace")


@contextmanager
def _connect(path: Path, expected_sha256: str) -> Generator[sqlite3.Connection, None, None]:
    """Verify the file, then open it read-only. SQLite errors become SourceError."""
    _verify(path, expected_sha256)
    conn = None
    try:
        # immutable=1 stops SQLite creating -wal and -shm files for WAL-mode databases.
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
        conn.execute("PRAGMA query_only = ON")
        conn.text_factory = _decode
        yield conn
    except (sqlite3.Error, ValueError) as error:  # ValueError: NUL or lone surrogate in SQL
        raise SourceError(f"SQLite error: {error}") from error
    finally:
        if conn is not None:
            conn.close()


def _run_query(path: Path, expected_sha256: str, sql: str, max_rows: int) -> dict[str, Any]:
    """Run client SQL behind the authorizer and the size limits. Called in the worker."""
    rows: list[list[Any]] = []
    size = 0
    truncated = False
    with _connect(path, expected_sha256) as conn:
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
        conn.set_authorizer(_authorize)
        cursor = conn.execute(sql)
        if cursor.description is None:
            raise SourceError("The statement did not return rows.")
        columns = [column[0] for column in cursor.description]
        for raw in cursor:
            row = [_to_json_value(value) for value in raw]
            size += len(json.dumps(row, ensure_ascii=False).encode("utf-8"))
            if size > MAX_RESPONSE_BYTES and not rows:
                raise SourceError("One row exceeds the 1 MB response limit. Select fewer columns.")
            if len(rows) == max_rows or size > MAX_RESPONSE_BYTES:
                truncated = True
                break
            rows.append(row)
    return {"columns": columns, "rows": rows, "row_count": len(rows), "truncated": truncated}


def _worker_main() -> None:
    """Answer one request from stdin on stdout, or end the process at the deadline."""
    request = json.load(sys.stdin.buffer)
    # sqlite3 releases the GIL while it runs, so this timer fires even inside one long call.
    deadline = threading.Timer(request["seconds"], os._exit, args=(TIMED_OUT,))
    deadline.daemon = True
    deadline.start()
    try:
        reply = {"result": _run_query(Path(request["path"]), request["sha256"], request["sql"], request["max_rows"])}
    except SourceError as error:
        reply = {"error": str(error)}
    deadline.cancel()
    sys.stdout.write(json.dumps(reply))


class SqliteSource:
    """One SQLite file, re-verified against its expected SHA-256 before every operation."""

    def __init__(self, path: Path, expected_sha256: str) -> None:
        """Check the file once so that bad configuration fails at startup.

        Raises:
            SourceError: If the checksum is malformed or the file cannot be trusted or read.
        """
        if not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
            raise SourceError("The expected SHA-256 must be 64 hex characters.")
        self._path = path.resolve()
        self._sha256 = expected_sha256.lower()
        self.list_tables()

    def list_tables(self) -> list[dict[str, Any]]:
        """Return the name and type of every table and view, sorted by name."""
        with _connect(self._path, self._sha256) as conn:
            return self._list_tables(conn)

    def describe_table(self, name: str) -> dict[str, Any]:
        """Return the columns and foreign keys of one table or view."""
        with _connect(self._path, self._sha256) as conn:
            return self._describe_table(conn, name)

    def schema(self) -> dict[str, Any]:
        """Return the file's checksum and a description of every table and view."""
        with _connect(self._path, self._sha256) as conn:
            tables = [self._describe_table(conn, t["name"]) for t in self._list_tables(conn)]
        return {"sha256": self._sha256, "tables": tables}

    def query(self, sql: str, max_rows: int) -> dict[str, Any]:
        """Run one untrusted read statement and return at most max_rows rows."""
        _require_read_statement(sql)
        request = {
            "path": str(self._path),
            "sha256": self._sha256,
            "sql": sql,
            "max_rows": max_rows,
            "seconds": QUERY_SECONDS,
        }
        try:
            # -I ignores PYTHON* variables and the current folder, so neither can inject code.
            worker = subprocess.run(
                [sys.executable, "-I", str(Path(__file__).resolve())],
                input=json.dumps(request).encode("ascii"),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
        except OSError as error:
            raise SourceError("The query process could not start.") from error
        if worker.returncode == TIMED_OUT:
            raise SourceError(f"The query was stopped after {QUERY_SECONDS:g} s.")
        if worker.returncode != 0:
            raise SourceError("The query process failed.")
        reply = json.loads(worker.stdout)
        if "error" in reply:
            raise SourceError(reply["error"])
        return reply["result"]

    @staticmethod
    def _list_tables(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT name, type FROM sqlite_schema"
            " WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
            " ORDER BY name"
        )
        return [{"name": name, "type": kind} for name, kind in rows]

    @classmethod
    def _describe_table(cls, conn: sqlite3.Connection, name: str) -> dict[str, Any]:
        table = next((t for t in cls._list_tables(conn) if t["name"] == name), None)
        if table is None:
            raise SourceError("No such table or view. Call list_tables for the exact names.")
        columns = conn.execute(
            # hidden = 1 marks virtual-table internals; generated columns are 2 and 3.
            'SELECT name, type, "notnull", dflt_value, pk FROM pragma_table_xinfo(?) WHERE hidden <> 1 ORDER BY cid',
            (name,),
        )
        foreign_keys = conn.execute(
            'SELECT "from", "table", "to" FROM pragma_foreign_key_list(?) ORDER BY id, seq', (name,)
        )
        return {
            **table,
            "columns": [
                {"name": column, "type": kind, "nullable": not notnull, "default": default, "primary_key": pk}
                for column, kind, notnull, default, pk in columns
            ],
            "foreign_keys": [
                {"column": column, "references_table": target, "references_column": target_column}
                for column, target, target_column in foreign_keys
            ],
        }


if __name__ == "__main__":
    _worker_main()
