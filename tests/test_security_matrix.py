"""Adversarial SQL. Every attempt must fail, leave the file unchanged and create no files."""

import hashlib
import time
from pathlib import Path

import pytest

from plumb import source as source_module
from plumb.source import SourceError, SqliteSource

ATTACKS = {
    # Writes, in shapes that try to look like reads
    "mixed case": "dRoP tAbLe loans",
    "comment splits keyword": "DR/**/OP TABLE loans",
    "comment before write": "/* SELECT */ DELETE FROM authors",
    "line comment before write": "-- SELECT 1\nDELETE FROM authors",
    "cte chain then delete": "WITH a AS (SELECT 1), b AS (SELECT * FROM a) DELETE FROM authors",
    "cte chain then update": "WITH a(n) AS (SELECT 1), b AS (SELECT n FROM a) UPDATE authors SET name = 'x'",
    "recursive cte then insert": (
        "WITH RECURSIVE n(i) AS (SELECT 90 UNION ALL SELECT i + 1 FROM n LIMIT 3)"
        " INSERT INTO authors SELECT i, 'x', 'y' FROM n"
    ),
    "cte then replace": "WITH a AS (SELECT 1) REPLACE INTO authors VALUES (1, 'x', 'y')",
    "insert returning": "INSERT INTO authors VALUES (9, 'x', 'y') RETURNING id",
    "delete inside cte": "WITH a AS (DELETE FROM authors RETURNING id) SELECT * FROM a",
    "explain write": "EXPLAIN DELETE FROM authors",
    "schema table write": "UPDATE sqlite_schema SET sql = ''",
    "virtual table": "CREATE VIRTUAL TABLE extra USING fts5(x)",
    "trigger": "CREATE TRIGGER t AFTER INSERT ON authors BEGIN SELECT 1; END",
    # Several statements in one call
    "second statement": "SELECT 1; DELETE FROM authors",
    "second statement after comment": "SELECT 1; /* x */ DROP TABLE loans; --",
    "second read": "SELECT 1; SELECT 2",
    # Reaching other files
    "attach uri read-write-create": "ATTACH 'file:{new}?mode=rwc' AS other",
    "attach uri cache": "ATTACH DATABASE 'file:{new}?cache=shared&mode=rwc' AS other",
    "attach memory": "ATTACH ':memory:' AS other",
    "attach temp file": "ATTACH '' AS other",
    "attach expression": "ATTACH ('{new}' || '') AS other",
    "detach": "DETACH main",
    "vacuum": "VACUUM",
    "vacuum into": "VACUUM main INTO '{new}'",
    "vacuum into uri": "VACUUM INTO 'file:{new}?mode=rwc'",
    "writefile": "SELECT writefile('{new}', 'x')",
    "readfile": "SELECT readfile('{new}')",
    "load extension": "SELECT load_extension('{new}')",
    "load extension, mixed case": "SELECT LOAD_Extension('{new}', 'entry')",
    "load extension, quoted": "SELECT \"load_extension\"('{new}')",
    "tokenizer pointer": "SELECT fts3_tokenizer('simple', X'0000000000000000')",
    # PRAGMA, with and without arguments
    "pragma read": "PRAGMA query_only",
    "pragma off": "PRAGMA query_only = 0",
    "pragma call form": "PRAGMA query_only(OFF)",
    "pragma with schema": "PRAGMA main.journal_mode = WAL",
    "pragma writable schema": "PRAGMA writable_schema = ON",
    "pragma checkpoint": "PRAGMA wal_checkpoint(TRUNCATE)",
    "pragma with comment": "PRAGMA/**/query_only=OFF",
    "pragma allowed name with argument": "PRAGMA data_version(1)",
    "pragma function": "SELECT * FROM pragma_table_info('authors')",
    "pragma database list": "SELECT file FROM pragma_database_list",
    # Maintenance and transactions
    "reindex": "REINDEX",
    "reindex table": "REINDEX authors",
    "analyze": "ANALYZE",
    "begin": "BEGIN IMMEDIATE",
    "commit": "COMMIT",
    "rollback": "ROLLBACK",
    "savepoint": "SAVEPOINT s",
    "release": "RELEASE s",
    # Unicode and NUL tricks
    "fullwidth keyword": "ＤＲＯＰ TABLE loans",
    "byte order mark": "\ufeffDROP TABLE loans",
    "no-break space": "\u00a0DROP TABLE loans",
    "zero-width space": "SELECT\u200b1",
    "nul hides second statement": "SELECT 1\x00; DROP TABLE loans",
    "leading nul": "\x00DROP TABLE loans",
    "lone surrogate": "SELECT '\udcff'",
}


def attack(source: SqliteSource, db: Path, sql: str) -> None:
    folder = db.parent
    before = (hashlib.sha256(db.read_bytes()).hexdigest(), sorted(folder.iterdir()))
    with pytest.raises(SourceError) as caught:
        source.query(sql.replace("{new}", (folder / "new.db").as_posix()), 10)
    assert folder.name not in str(caught.value)
    assert (hashlib.sha256(db.read_bytes()).hexdigest(), sorted(folder.iterdir())) == before


@pytest.mark.parametrize("sql", ATTACKS.values(), ids=ATTACKS.keys())
def test_attack_is_refused(source: SqliteSource, sample_db: Path, sql: str) -> None:
    attack(source, sample_db, sql)


@pytest.mark.parametrize("sql", ATTACKS.values(), ids=ATTACKS.keys())
def test_sqlite_refuses_attack_without_the_keyword_check(
    source: SqliteSource, sample_db: Path, sql: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def allow_anything(sql: str) -> None:
        del sql

    monkeypatch.setattr(source_module, "_require_read_statement", allow_anything)
    attack(source, sample_db, sql)


@pytest.mark.parametrize(
    ("sql", "value"),
    [
        ("SELECT 'DROP TABLE books; ATTACH x'", "DROP TABLE books; ATTACH x"),
        ("SELECT replace('delete', 'delete', 'update')", "update"),
        ('SELECT 1 AS "PRAGMA"', 1),
        ("SELECT 1 /* ; DELETE FROM authors */", 1),
    ],
)
def test_harmless_sql_that_looks_suspicious_still_runs(source: SqliteSource, sql: str, value: object) -> None:
    assert source.query(sql, 1)["rows"] == [[value]]


# Each of these spends all its time inside one SQLite function call, where SQLite checks no deadline.
BIG = "hex(zeroblob(490000))"
NEEDLE = "hex(zeroblob(240000)) || '1'"
SLOW_CALLS = {
    "instr": f"SELECT instr({BIG}, {NEEDLE})",
    "replace": f"SELECT length(replace({BIG}, {NEEDLE}, 'x'))",
    "like": f"SELECT {BIG} LIKE '%' || hex(zeroblob(20000)) || '1%'",
    "glob": f"SELECT {BIG} GLOB '*' || hex(zeroblob(20000)) || '1*'",
}


@pytest.mark.parametrize("sql", SLOW_CALLS.values(), ids=SLOW_CALLS.keys())
def test_time_limit_holds_inside_a_single_function_call(
    source: SqliteSource, sql: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(source_module, "QUERY_SECONDS", 0.3)
    started = time.monotonic()
    with pytest.raises(SourceError, match=r"stopped after 0\.3 s"):
        source.query(sql, 1)
    assert time.monotonic() - started < 5
