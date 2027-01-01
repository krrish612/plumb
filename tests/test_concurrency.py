"""Parallel use of one source, repeated open and close, and limits under load."""

import hashlib
import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from plumb import source as source_module
from plumb.source import SourceError, SqliteSource

WORKERS = 4  # Enough to overlap, small enough for a low-memory machine.
RUNAWAY = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n"
OVERSIZED = (
    "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n LIMIT 500) SELECT i, hex(zeroblob(5000)) FROM n"
)


def outcome(call: Callable[[], Any]) -> Any:
    try:
        return call()
    except SourceError as error:
        return str(error)


def test_parallel_requests_return_the_same_answers_as_serial_ones(source: SqliteSource, sample_db: Path) -> None:
    calls: list[Callable[[], Any]] = [
        source.list_tables,
        source.schema,
        lambda: source.describe_table("books"),
        lambda: source.query("SELECT * FROM books ORDER BY id", 10),
        lambda: source.query("SELECT name FROM authors ORDER BY id", 2),
        lambda: source.query("DROP TABLE books", 10),
    ]
    before = hashlib.sha256(sample_db.read_bytes()).hexdigest()
    expected = [outcome(call) for call in calls]
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(outcome, calls * 6))
    assert results == expected * 6
    assert hashlib.sha256(sample_db.read_bytes()).hexdigest() == before
    assert list(sample_db.parent.iterdir()) == [sample_db]


def test_repeated_open_and_close_leaves_no_open_handle(sample_db: Path) -> None:
    checksum = hashlib.sha256(sample_db.read_bytes()).hexdigest()
    for _ in range(200):
        assert len(SqliteSource(sample_db, checksum).list_tables()) == 4
    SqliteSource(sample_db, checksum).query("SELECT 1", 1)
    # Windows refuses to rename a file that is still open.
    sample_db.rename(sample_db.with_name("moved.db"))


def test_time_limit_holds_under_load_and_the_source_recovers(
    source: SqliteSource, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(source_module, "QUERY_SECONDS", 0.5)
        started = time.monotonic()
        with ThreadPoolExecutor(WORKERS) as pool:
            results = list(pool.map(lambda _: outcome(lambda: source.query(RUNAWAY, 1)), range(WORKERS)))
        elapsed = time.monotonic() - started
    assert results == ["The query was stopped after 0.5 s."] * WORKERS
    assert elapsed < 10
    assert source.query("SELECT 1", 1)["rows"] == [[1]]


def test_response_cap_holds_under_load(source: SqliteSource) -> None:
    with ThreadPoolExecutor(WORKERS) as pool:
        results = list(pool.map(lambda _: source.query(OVERSIZED, 1000), range(WORKERS)))
    for result in results:
        assert result["truncated"] is True
        assert 0 < len(json.dumps(result["rows"])) <= source_module.MAX_RESPONSE_BYTES + 1000
