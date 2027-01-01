"""Talk raw JSON-RPC to `python -m plumb.server` under a hostile cp1252 stdio encoding."""

import hashlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).parents[1]


def server_env(**overrides: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"PLUMB_DB", "PLUMB_DB_SHA256"}}
    return env | {"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"} | overrides


def exchange(db: Path, requests: list[tuple[str, dict[str, Any]]]) -> tuple[list[dict[str, Any]], bytes]:
    """Send requests in turn. Return one response each, plus any leftover stdout."""
    process = subprocess.Popen(
        [sys.executable, "-m", "plumb.server"],
        cwd=ROOT,
        env=server_env(PLUMB_DB=str(db), PLUMB_DB_SHA256=hashlib.sha256(db.read_bytes()).hexdigest()),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    watchdog = threading.Timer(30, process.kill)
    watchdog.start()
    try:

        def send(message: dict[str, Any]) -> None:
            frame = json.dumps({"jsonrpc": "2.0"} | message, ensure_ascii=False)
            process.stdin.write(frame.encode("utf-8") + b"\n")
            process.stdin.flush()

        responses = []
        for number, (method, params) in enumerate(requests):
            send({"id": number, "method": method, "params": params})
            responses.append(json.loads(process.stdout.readline().decode("utf-8")))
            if method == "initialize":
                send({"method": "notifications/initialized"})
        process.stdin.close()
        leftover = process.stdout.read()
        assert process.wait() == 0
        return responses, leftover
    finally:
        watchdog.cancel()
        process.kill()
        process.stdout.close()


INITIALIZE = (
    "initialize",
    {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}},
)


def test_raw_frames_survive_a_cp1252_environment(sample_db: Path) -> None:
    responses, leftover = exchange(
        sample_db,
        [
            INITIALIZE,
            ("tools/call", {"name": "list_tables", "arguments": {}}),
            ("tools/call", {"name": "describe_table", "arguments": {"table": "books"}}),
            (
                "tools/call",
                {"name": "query_readonly", "arguments": {"sql": "SELECT name, '→ż' FROM authors WHERE name = '紫式部'"}},
            ),
            ("tools/call", {"name": "query_readonly", "arguments": {"sql": "DELETE FROM authors -- 紫"}}),
            ("resources/read", {"uri": "sqlite://schema"}),
        ],
    )
    assert leftover == b""
    assert [(r["jsonrpc"], r["id"]) for r in responses] == [("2.0", n) for n in range(6)]
    init, tables, books, query, blocked, schema = (r["result"] for r in responses)
    assert init["serverInfo"]["name"] == "plumb"
    assert len(tables["structuredContent"]["tables"]) == 4
    assert books["structuredContent"]["name"] == "books"
    assert query["structuredContent"]["rows"] == [["紫式部", "→ż"]]
    assert blocked["isError"] is True
    assert len(json.loads(schema["contents"][0]["text"])["tables"]) == 4


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({}, "PLUMB_DB"),
        ({"PLUMB_DB": "{db}"}, "PLUMB_DB_SHA256"),
        ({"PLUMB_DB": "{db}", "PLUMB_DB_SHA256": "0" * 64}, "does not match"),
        ({"PLUMB_DB": "{db}.missing", "PLUMB_DB_SHA256": "0" * 64}, "cannot be read"),
    ],
    ids=["nothing set", "no checksum", "wrong checksum", "missing file"],
)
def test_bad_configuration_exits_nonzero_with_empty_stdout(
    sample_db: Path, config: dict[str, str], message: str
) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "plumb.server"],
        cwd=ROOT,
        env=server_env(**{k: v.format(db=sample_db) for k, v in config.items()}),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
    )
    assert result.returncode == 1
    assert result.stdout == b""
    assert message.encode() in result.stderr
    assert b"Traceback" not in result.stderr


def test_startup_refuses_a_non_empty_wal(sample_db: Path) -> None:
    sample_db.with_name(sample_db.name + "-wal").write_bytes(b"pending")
    result = subprocess.run(
        [sys.executable, "-m", "plumb.server"],
        cwd=ROOT,
        env=server_env(PLUMB_DB=str(sample_db), PLUMB_DB_SHA256=hashlib.sha256(sample_db.read_bytes()).hexdigest()),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
    )
    assert (result.returncode, result.stdout) == (1, b"")
    assert b"uncheckpointed" in result.stderr
