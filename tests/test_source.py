import hashlib
import io
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from plumb import source as source_module
from plumb.source import SourceError, SqliteSource


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_db(path: Path, sql: str) -> Path:
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(sql)
    return path


def open_source(path: Path) -> SqliteSource:
    return SqliteSource(path, sha256(path))


# --- normal use ---


def test_list_tables_returns_tables_and_views_sorted(source: SqliteSource) -> None:
    assert source.list_tables() == [
        {"name": "authors", "type": "table"},
        {"name": "book_list", "type": "view"},
        {"name": "books", "type": "table"},
        {"name": "loans", "type": "table"},
    ]


def test_list_tables_hides_only_sqlite_internals(tmp_path: Path) -> None:
    db = make_db(
        tmp_path / "t.db",
        "CREATE TABLE sqliteish(id INTEGER PRIMARY KEY AUTOINCREMENT); INSERT INTO sqliteish VALUES (1);",
    )
    assert open_source(db).list_tables() == [{"name": "sqliteish", "type": "table"}]


def test_describe_table_returns_columns_and_foreign_keys(source: SqliteSource) -> None:
    assert source.describe_table("books") == {
        "name": "books",
        "type": "table",
        "columns": [
            {"name": "id", "type": "INTEGER", "nullable": True, "default": None, "primary_key": 1},
            {"name": "author_id", "type": "INTEGER", "nullable": False, "default": None, "primary_key": 0},
            {"name": "title", "type": "TEXT", "nullable": False, "default": None, "primary_key": 0},
            {"name": "price", "type": "REAL", "nullable": True, "default": None, "primary_key": 0},
            {"name": "cover", "type": "BLOB", "nullable": True, "default": None, "primary_key": 0},
        ],
        "foreign_keys": [{"column": "author_id", "references_table": "authors", "references_column": "id"}],
    }


def test_describe_table_reports_composite_key_order_and_implicit_reference(source: SqliteSource) -> None:
    loans = source.describe_table("loans")
    assert {c["name"]: c["primary_key"] for c in loans["columns"]} == {
        "book_id": 2,
        "borrower": 1,
        "due": 0,
    }
    assert loans["foreign_keys"] == [{"column": "book_id", "references_table": "books", "references_column": None}]


def test_describe_table_reports_defaults(source: SqliteSource) -> None:
    assert source.describe_table("authors")["columns"][2]["default"] == "'unknown'"


def test_describe_table_handles_views(source: SqliteSource) -> None:
    view = source.describe_table("book_list")
    assert view["type"] == "view"
    assert [c["name"] for c in view["columns"]] == ["title", "author"]


def test_describe_table_includes_generated_columns(tmp_path: Path) -> None:
    db = make_db(tmp_path / "t.db", "CREATE TABLE t(a INT, b INT AS (a * 2));")
    assert [c["name"] for c in open_source(db).describe_table("t")["columns"]] == ["a", "b"]


@pytest.mark.parametrize("name", ["nope", "books; DROP TABLE books", "sqlite_schema"])
def test_describe_unknown_table_points_to_list_tables(source: SqliteSource, name: str) -> None:
    with pytest.raises(SourceError, match="list_tables"):
        source.describe_table(name)


def test_query_returns_columns_and_rows(source: SqliteSource) -> None:
    assert source.query("SELECT id, name FROM authors ORDER BY id", 10) == {
        "columns": ["id", "name"],
        "rows": [[1, "Jorge Luis Borges"], [2, "Stanisław Lem"], [3, "紫式部"]],
        "row_count": 3,
        "truncated": False,
    }


def test_query_with_no_matching_rows_keeps_columns(source: SqliteSource) -> None:
    assert source.query("SELECT borrower, due FROM loans", 10) == {
        "columns": ["borrower", "due"],
        "rows": [],
        "row_count": 0,
        "truncated": False,
    }


@pytest.mark.parametrize(("max_rows", "count", "truncated"), [(2, 2, True), (3, 3, False)])
def test_query_reports_truncation(source: SqliteSource, max_rows: int, count: int, truncated: bool) -> None:
    result = source.query("SELECT id FROM authors", max_rows)
    assert (result["row_count"], len(result["rows"]), result["truncated"]) == (count, count, truncated)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1;",
        "select 1",
        "  \n-- note\n/* DROP TABLE books */ SELECT 1",
        "WITH x(n) AS (SELECT 1) SELECT n FROM x",
        "VALUES (1)",
        "SELECT count(*) FROM book_list WHERE author = 'Jorge Luis Borges'",
    ],
)
def test_query_accepts_read_statements(source: SqliteSource, sql: str) -> None:
    assert source.query(sql, 10)["rows"] == [[1]]


def test_query_keeps_duplicate_column_names(source: SqliteSource) -> None:
    result = source.query("SELECT 1 AS a, 2 AS a", 10)
    assert (result["columns"], result["rows"]) == (["a", "a"], [[1, 2]])


def test_query_can_use_full_text_search(tmp_path: Path) -> None:
    db = make_db(tmp_path / "t.db", "CREATE VIRTUAL TABLE f USING fts5(x); INSERT INTO f VALUES ('hello world');")
    assert open_source(db).query("SELECT x FROM f WHERE f MATCH 'hello'", 10)["rows"] == [["hello world"]]


def test_schema_describes_everything(source: SqliteSource, sample_db: Path) -> None:
    schema = source.schema()
    assert schema["sha256"] == sha256(sample_db)
    assert [t["name"] for t in schema["tables"]] == ["authors", "book_list", "books", "loans"]
    assert schema["tables"][2] == source.describe_table("books")


# --- blocked SQL ---

BLOCKED = [
    "INSERT INTO authors VALUES (9, 'x', 'y')",
    "UPDATE authors SET name = 'x'",
    "DELETE FROM authors",
    "DROP TABLE loans",
    "ALTER TABLE authors ADD COLUMN extra",
    "CREATE TABLE extra(a)",
    "CREATE TEMP TABLE extra(a)",
    "ATTACH '{new}' AS other",
    "VACUUM INTO '{new}'",
    "VACUUM",
    "PRAGMA query_only = OFF",
    "PRAGMA journal_mode = WAL",
    "PRAGMA data_version = 1",
    "BEGIN",
    "WITH x(n) AS (SELECT 9) INSERT INTO authors SELECT n, 'x', 'y' FROM x",
    "WITH x(n) AS (SELECT 1) DELETE FROM authors WHERE id IN (SELECT n FROM x)",
    "SELECT load_extension('x')",
    "SELECT * FROM pragma_query_only(0)",
    "SELECT 1; DROP TABLE loans",
]


def assert_refused_without_side_effects(source: SqliteSource, db: Path, sql: str) -> None:
    before = (sha256(db), sorted(db.parent.iterdir()))
    with pytest.raises(SourceError):
        source.query(sql.format(new=(db.parent / "new.db").as_posix()), 10)
    assert (sha256(db), sorted(db.parent.iterdir())) == before


@pytest.mark.parametrize("sql", BLOCKED)
def test_blocked_sql_is_refused(source: SqliteSource, sample_db: Path, sql: str) -> None:
    assert_refused_without_side_effects(source, sample_db, sql)


@pytest.mark.parametrize("sql", BLOCKED)
def test_engine_refuses_blocked_sql_even_without_the_keyword_check(
    source: SqliteSource, sample_db: Path, sql: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(source_module, "_require_read_statement", lambda sql: None)
    assert_refused_without_side_effects(source, sample_db, sql)


@pytest.mark.parametrize("sql", ["", "   ", "-- only a comment", "/* unclosed SELECT 1", "EXPLAIN SELECT 1"])
def test_non_read_statements_get_a_helpful_error(source: SqliteSource, sql: str) -> None:
    with pytest.raises(SourceError, match="SELECT, WITH or VALUES"):
        source.query(sql, 10)


def test_keyword_check_is_fast_on_hostile_comments(source: SqliteSource) -> None:
    started = time.monotonic()
    with pytest.raises(SourceError):
        source.query("/**/" * 2500, 10)
    assert time.monotonic() - started < 2


# --- integrity ---


def test_wrong_checksum_is_refused_at_startup(sample_db: Path) -> None:
    with pytest.raises(SourceError, match="SHA-256"):
        SqliteSource(sample_db, "0" * 64)


@pytest.mark.parametrize("bad", ["", "abc", "g" * 64])
def test_malformed_checksum_is_refused(sample_db: Path, bad: str) -> None:
    with pytest.raises(SourceError, match="64 hex"):
        SqliteSource(sample_db, bad)


def test_uppercase_checksum_is_accepted(sample_db: Path) -> None:
    SqliteSource(sample_db, sha256(sample_db).upper())


@pytest.mark.parametrize(
    "call",
    [
        lambda s: s.list_tables(),
        lambda s: s.describe_table("books"),
        lambda s: s.query("SELECT 1", 1),
        lambda s: s.schema(),
    ],
    ids=["list_tables", "describe_table", "query", "schema"],
)
def test_change_after_startup_is_refused_by_every_operation(
    source: SqliteSource, sample_db: Path, call: Callable[[SqliteSource], Any]
) -> None:
    with closing(sqlite3.connect(sample_db)) as conn:
        conn.execute("UPDATE authors SET name = 'tampered' WHERE id = 1")
        conn.commit()
    with pytest.raises(SourceError, match="SHA-256"):
        call(source)


def test_missing_file_is_refused_and_not_created(tmp_path: Path) -> None:
    with pytest.raises(SourceError, match="cannot be read"):
        SqliteSource(tmp_path / "secret-name.db", "0" * 64)
    assert list(tmp_path.iterdir()) == []


def test_file_that_is_not_a_database_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "t.db"
    path.write_bytes(b"this is not a database" * 100)
    with pytest.raises(SourceError, match="not a database"):
        open_source(path)


@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_non_empty_sidecar_is_refused_and_empty_one_is_allowed(
    source: SqliteSource, sample_db: Path, suffix: str
) -> None:
    sidecar = sample_db.with_name(sample_db.name + suffix)
    sidecar.write_bytes(b"")
    assert source.query("SELECT 1", 1)["rows"] == [[1]]
    sidecar.write_bytes(b"pending")
    with pytest.raises(SourceError, match="uncheckpointed|unfinished"):
        source.query("SELECT 1", 1)


def test_real_uncheckpointed_wal_commit_is_refused(tmp_path: Path) -> None:
    db = make_db(tmp_path / "t.db", "PRAGMA journal_mode = WAL; CREATE TABLE t(a);")
    source = open_source(db)
    with closing(sqlite3.connect(db)) as writer:
        writer.execute("INSERT INTO t VALUES (1)")
        writer.commit()
        with pytest.raises(SourceError, match="uncheckpointed"):
            source.query("SELECT * FROM t", 10)


def test_reading_a_wal_mode_database_creates_no_files(tmp_path: Path) -> None:
    db = make_db(tmp_path / "t.db", "PRAGMA journal_mode = WAL; CREATE TABLE t(a); INSERT INTO t VALUES (1);")
    assert open_source(db).query("SELECT a FROM t", 10)["rows"] == [[1]]
    assert list(tmp_path.iterdir()) == [db]


def test_normal_reads_create_no_files(source: SqliteSource, sample_db: Path) -> None:
    source.list_tables()
    source.schema()
    source.query("SELECT * FROM books ORDER BY title", 10)
    assert list(sample_db.parent.iterdir()) == [sample_db]


# --- limits and values ---


@pytest.mark.parametrize(
    "sql", ["SELECT FROM WHERE", "SELECT * FROM nope", "SELECT ?", "SELECT 1\x00", "SELECT '\ud800'"]
)
def test_bad_sql_raises_source_error(source: SqliteSource, sql: str) -> None:
    with pytest.raises(SourceError):
        source.query(sql, 10)


def test_runaway_query_is_stopped(source: SqliteSource, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(source_module, "QUERY_SECONDS", 0.2)
    started = time.monotonic()
    with pytest.raises(SourceError, match="0.2 s"):
        source.query("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n", 1)
    assert time.monotonic() - started < 3


def test_oversized_value_is_refused(source: SqliteSource) -> None:
    with pytest.raises(SourceError, match="too big"):
        source.query("SELECT zeroblob(2000000)", 1)


def test_oversized_result_is_truncated(source: SqliteSource) -> None:
    result = source.query(
        "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n LIMIT 500)"
        " SELECT i, hex(zeroblob(5000)) FROM n",
        1000,
    )
    assert result["truncated"] is True
    assert 90 <= result["row_count"] < 100
    assert len(result["rows"]) == result["row_count"]


def test_single_row_over_the_response_limit_is_an_error(source: SqliteSource) -> None:
    with pytest.raises(SourceError, match="fewer columns"):
        source.query("SELECT hex(zeroblob(300000)), hex(zeroblob(300000))", 1)


def test_values_are_json_safe(source: SqliteSource) -> None:
    sql = "SELECT X'00FF10', 9e999, -9e999, NULL, 9007199254740993, 1.5, CAST(X'41FF' AS TEXT)"
    assert source.query(sql, 1)["rows"] == [
        [{"base64": "AP8Q"}, "Infinity", "-Infinity", None, 9007199254740993, 1.5, "A\ufffd"]
    ]


def test_errors_do_not_reveal_the_path(tmp_path: Path) -> None:
    with pytest.raises(SourceError) as caught:
        SqliteSource(tmp_path / "secret-name.db", "0" * 64)
    assert "secret-name" not in str(caught.value)


# --- the worker process ---


def run_worker(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], db: Path, sql: str) -> Any:
    """Run the worker's entry point in this process, as `python source.py` would."""
    request = {"path": str(db), "sha256": sha256(db), "sql": sql, "max_rows": 1, "seconds": 30}
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(request).encode())))
    source_module._worker_main()
    return json.loads(capsys.readouterr().out)


def test_worker_replies_with_a_result(
    sample_db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sql = "SELECT name, X'00', 9e999, -9e999 FROM authors ORDER BY id DESC"
    assert run_worker(monkeypatch, capsys, sample_db, sql) == {
        "result": {
            "columns": ["name", "X'00'", "9e999", "-9e999"],
            "rows": [["紫式部", {"base64": "AA=="}, "Infinity", "-Infinity"]],
            "row_count": 1,
            "truncated": True,
        }
    }


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("DELETE FROM authors", "not authorized"),
        ("SELECT load_extension('x')", "not authorized"),
        ("REINDEX authors", "did not return rows"),
        ("SELECT hex(zeroblob(300000)), hex(zeroblob(300000))", "fewer columns"),
    ],
)
def test_worker_replies_with_an_error(
    sample_db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], sql: str, message: str
) -> None:
    assert message in run_worker(monkeypatch, capsys, sample_db, sql)["error"]


def test_worker_allows_full_text_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = make_db(tmp_path / "t.db", "CREATE VIRTUAL TABLE f USING fts5(x); INSERT INTO f VALUES ('hello world');")
    reply = run_worker(monkeypatch, capsys, db, "SELECT x FROM f WHERE f MATCH 'hello'")
    assert reply["result"]["rows"] == [["hello world"]]


def test_worker_that_cannot_start_is_a_source_error(source: SqliteSource, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.executable", "no-such-python-executable")
    with pytest.raises(SourceError, match="could not start"):
        source.query("SELECT 1", 1)


def test_worker_crash_is_a_source_error(source: SqliteSource, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(source_module, "__file__", str(tmp_path / "missing.py"))
    with pytest.raises(SourceError, match="process failed"):
        source.query("SELECT 1", 1)
