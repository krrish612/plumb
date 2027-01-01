"""Talk raw JSON-RPC to `python -m plumb.server` under a hostile cp1252 stdio encoding."""

import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

ROOT = Path(__file__).parents[1]


def server_env(**overrides: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in {"PLUMB_DB", "PLUMB_DB_SHA256"}}
    return env | {"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"} | overrides


def configured_env(db: Path) -> dict[str, str]:
    return server_env(PLUMB_DB=str(db), PLUMB_DB_SHA256=hashlib.sha256(db.read_bytes()).hexdigest())


class Server:
    """A running server. Every line it prints must be a JSON-RPC message."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        assert process.stdin and process.stdout
        self.process = process
        self.stdin: IO[bytes] = process.stdin
        self.stdout: IO[bytes] = process.stdout
        self.last_id = 0

    def send(self, frame: bytes) -> None:
        self.stdin.write(frame + b"\n")
        self.stdin.flush()

    def read(self) -> dict[str, Any]:
        message = json.loads(self.stdout.readline().decode("utf-8"))
        assert message["jsonrpc"] == "2.0"
        return message

    def request(self, method: str, params: Any = None) -> dict[str, Any]:
        self.last_id += 1
        frame = {"jsonrpc": "2.0", "id": self.last_id, "method": method, "params": params or {}}
        self.send(json.dumps(frame, ensure_ascii=False).encode("utf-8"))
        response = self.read()
        assert response["id"] == self.last_id
        return response

    def call(self, tool: str, arguments: Any) -> dict[str, Any]:
        return self.request("tools/call", {"name": tool, "arguments": arguments})["result"]

    def close(self) -> tuple[int, bytes]:
        """End the input. Return the exit code and any leftover output."""
        self.stdin.close()
        leftover = self.stdout.read()
        return self.process.wait(), leftover


@contextmanager
def running_server(db: Path) -> Generator[Server, None, None]:
    process = subprocess.Popen(
        [sys.executable, "-m", "plumb.server"],
        cwd=ROOT,
        env=configured_env(db),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    watchdog = threading.Timer(60, process.kill)
    watchdog.start()
    server = Server(process)
    try:
        client = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}
        assert server.request("initialize", client)["result"]["serverInfo"]["name"] == "plumb"
        server.send(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}')
        yield server
    finally:
        watchdog.cancel()
        process.kill()
        process.wait()
        server.stdout.close()


def test_raw_frames_survive_a_cp1252_environment(sample_db: Path) -> None:
    with running_server(sample_db) as server:
        assert len(server.call("list_tables", {})["structuredContent"]["tables"]) == 4
        assert server.call("describe_table", {"table": "books"})["structuredContent"]["name"] == "books"
        query = server.call("query_readonly", {"sql": "SELECT name, '→ż' FROM authors WHERE name = '紫式部'"})
        assert query["structuredContent"]["rows"] == [["紫式部", "→ż"]]
        assert server.call("query_readonly", {"sql": "DELETE FROM authors -- 紫"})["isError"] is True
        schema = server.request("resources/read", {"uri": "sqlite://schema"})["result"]["contents"][0]["text"]
        assert len(json.loads(schema)["tables"]) == 4
        assert server.close() == (0, b"")


def test_malformed_input_gets_an_error_and_the_server_stays_up(sample_db: Path) -> None:
    with running_server(sample_db) as server:
        # Bad tool calls come back as tool errors.
        oversized = server.call("query_readonly", {"sql": "S" * 5_000_000})
        assert oversized["isError"] is True
        assert len(oversized["content"][0]["text"]) < 1000
        for tool, arguments in [
            ("no_such_tool", {}),
            ("query_readonly", {}),
            ("query_readonly", {"sql": None}),
            ("query_readonly", {"sql": "SELECT 1", "max_rows": "many"}),
            ("describe_table", {"table": ["books"]}),
        ]:
            assert server.call(tool, arguments)["isError"] is True, (tool, arguments)

        # Bad requests come back as JSON-RPC errors.
        for method, params in [
            ("tools/call", {"name": "query_readonly", "arguments": ["SELECT 1"]}),
            ("tools/call", {"arguments": {}}),
            ("resources/read", {"uri": "sqlite://other"}),
            ("resources/read", {"uri": "file:///etc/passwd"}),
            ("resources/read", {}),
            ("no/such/method", {}),
        ]:
            response = server.request(method, params)
            assert "error" in response, (method, params)
            assert "result" not in response

        # Lines that are not JSON-RPC have no id to answer, so the SDK sends a notification.
        for frame in [b"{not json", b"\xff\xfe\x00", b"[]", b'{"jsonrpc": "1.0", "id": 1, "method": "ping"}']:
            server.send(frame)
            assert server.read()["method"] == "notifications/message"

        assert server.call("query_readonly", {"sql": "SELECT 1"})["structuredContent"]["rows"] == [[1]]
        assert server.close() == (0, b"")


def test_sigterm_stops_the_server_promptly_without_stray_output(sample_db: Path) -> None:
    before = sample_db.read_bytes()
    with running_server(sample_db) as server:
        server.call("list_tables", {})
        server.process.terminate()
        code = server.process.wait(timeout=10)
        # Windows has no SIGTERM: terminate() ends the process with exit code 1.
        assert code == (1 if sys.platform == "win32" else -signal.SIGTERM)
        assert server.stdout.read() == b""
    assert sample_db.read_bytes() == before
    assert list(sample_db.parent.iterdir()) == [sample_db]


def run_to_exit(env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", "plumb.server"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
    )


def test_bad_configuration_exits_nonzero_with_empty_stdout(sample_db: Path) -> None:
    result = run_to_exit(server_env(PLUMB_DB=str(sample_db), PLUMB_DB_SHA256="0" * 64))
    assert (result.returncode, result.stdout) == (1, b"")
    assert b"does not match" in result.stderr
    assert b"Traceback" not in result.stderr


def test_startup_refuses_a_non_empty_wal(sample_db: Path) -> None:
    sample_db.with_name(sample_db.name + "-wal").write_bytes(b"pending")
    result = run_to_exit(configured_env(sample_db))
    assert (result.returncode, result.stdout) == (1, b"")
    assert b"uncheckpointed" in result.stderr
