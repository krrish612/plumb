import ast
import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, McpError
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult, TextContent, TextResourceContents
from pydantic import AnyUrl

from plumb.server import create_server, main
from plumb.source import SqliteSource

ROOT = Path(__file__).parents[1]


def with_client(db: Path, use: Callable[[ClientSession], Awaitable[Any]]) -> Any:
    """Run one exchange against the server through the real MCP protocol, in memory."""

    async def run() -> Any:
        server = create_server(SqliteSource(db, hashlib.sha256(db.read_bytes()).hexdigest()))
        async with create_connected_server_and_client_session(server) as client:
            return await use(client)

    return asyncio.run(run())


def call(db: Path, tool: str, arguments: dict[str, Any] | None = None) -> CallToolResult:
    return with_client(db, lambda client: client.call_tool(tool, arguments or {}))


def structured(result: CallToolResult) -> dict[str, Any]:
    assert not result.isError
    assert result.structuredContent is not None
    return result.structuredContent


def error_text(result: CallToolResult) -> str:
    assert result.isError
    assert isinstance(result.content[0], TextContent)
    return result.content[0].text


def test_exposes_exactly_three_tools_all_marked_read_only(sample_db: Path) -> None:
    tools = with_client(sample_db, lambda client: client.list_tools()).tools
    assert sorted(tool.name for tool in tools) == ["describe_table", "list_tables", "query_readonly"]
    for tool in tools:
        assert tool.description
        assert tool.outputSchema
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.destructiveHint is False
        assert tool.annotations.openWorldHint is False


def test_exposes_exactly_one_resource(sample_db: Path) -> None:
    resources = with_client(sample_db, lambda client: client.list_resources()).resources
    assert [(str(r.uri), r.mimeType) for r in resources] == [("sqlite://schema", "application/json")]
    assert with_client(sample_db, lambda client: client.list_resource_templates()).resourceTemplates == []


def test_input_schema_publishes_limits(sample_db: Path) -> None:
    tools = with_client(sample_db, lambda client: client.list_tools()).tools
    query = next(tool for tool in tools if tool.name == "query_readonly").inputSchema
    assert query["required"] == ["sql"]
    assert (query["properties"]["sql"]["minLength"], query["properties"]["sql"]["maxLength"]) == (1, 10_000)
    max_rows = query["properties"]["max_rows"]
    assert (max_rows["minimum"], max_rows["maximum"], max_rows["default"]) == (1, 1000, 100)


def test_list_tables(sample_db: Path) -> None:
    result = structured(call(sample_db, "list_tables"))
    assert [t["name"] for t in result["tables"]] == ["authors", "book_list", "books", "loans"]


def test_describe_table(sample_db: Path) -> None:
    result = structured(call(sample_db, "describe_table", {"table": "books"}))
    assert result["columns"][1] == {
        "name": "author_id",
        "type": "INTEGER",
        "nullable": False,
        "default": None,
        "primary_key": 0,
    }


def test_query_returns_structured_and_text_content(sample_db: Path) -> None:
    result = call(sample_db, "query_readonly", {"sql": "SELECT name, NULL FROM authors WHERE id = 3"})
    expected = {"columns": ["name", "NULL"], "rows": [["紫式部", None]], "row_count": 1, "truncated": False}
    assert structured(result) == expected
    assert isinstance(result.content[0], TextContent)
    assert json.loads(result.content[0].text) == expected


def test_query_defaults_to_100_rows(sample_db: Path) -> None:
    sql = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n LIMIT 150) SELECT i FROM n"
    result = structured(call(sample_db, "query_readonly", {"sql": sql}))
    assert (result["row_count"], result["truncated"]) == (100, True)


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("query_readonly", {}),
        ("query_readonly", {"sql": ""}),
        ("query_readonly", {"sql": "SELECT 1 " + " " * 10_000}),
        ("query_readonly", {"sql": "SELECT 1", "max_rows": 0}),
        ("query_readonly", {"sql": "SELECT 1", "max_rows": 1001}),
        ("query_readonly", {"sql": 5}),
        ("describe_table", {"table": ""}),
        ("describe_table", {"table": "x" * 256}),
    ],
)
def test_invalid_input_is_rejected(sample_db: Path, tool: str, arguments: dict[str, Any]) -> None:
    assert "validation error" in error_text(call(sample_db, tool, arguments))


def test_blocked_sql_is_a_tool_error(sample_db: Path) -> None:
    text = error_text(call(sample_db, "query_readonly", {"sql": "DROP TABLE books"}))
    assert "SELECT, WITH or VALUES" in text


def test_changed_file_fails_tools_and_resource_without_revealing_the_path(sample_db: Path) -> None:
    async def use(client: ClientSession) -> tuple[CallToolResult, str]:
        with sample_db.open("ab") as file:
            file.write(b"x")
        result = await client.call_tool("list_tables", {})
        with pytest.raises(McpError) as caught:
            await client.read_resource(AnyUrl("sqlite://schema"))
        return result, str(caught.value)

    result, resource_error = with_client(sample_db, use)
    for text in (error_text(result), resource_error):
        assert "SHA-256" in text
        assert sample_db.parent.name not in text


def test_schema_resource(sample_db: Path) -> None:
    contents = with_client(sample_db, lambda client: client.read_resource(AnyUrl("sqlite://schema"))).contents
    assert isinstance(contents[0], TextResourceContents)
    assert contents[0].mimeType == "application/json"
    schema = json.loads(contents[0].text)
    assert schema["sha256"] == hashlib.sha256(sample_db.read_bytes()).hexdigest()
    assert [t["name"] for t in schema["tables"]] == ["authors", "book_list", "books", "loans"]


@pytest.mark.parametrize(("module", "forbidden"), [("server.py", "sqlite3"), ("source.py", "mcp")])
def test_module_boundary(module: str, forbidden: str) -> None:
    tree = ast.parse((ROOT / "plumb" / module).read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert forbidden not in {name.split(".")[0] for name in imported}


# --- startup ---


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({}, "set PLUMB_DB before"),
        ({"PLUMB_DB": "{db}"}, "set PLUMB_DB_SHA256 before"),
        ({"PLUMB_DB": "{db}", "PLUMB_DB_SHA256": ""}, "set PLUMB_DB_SHA256 before"),
        ({"PLUMB_DB": "{db}", "PLUMB_DB_SHA256": "abc"}, "64 hex"),
        ({"PLUMB_DB": "{db}.missing", "PLUMB_DB_SHA256": "0" * 64}, "cannot be read"),
    ],
    ids=["nothing set", "no checksum", "empty checksum", "malformed checksum", "missing file"],
)
def test_main_reports_bad_configuration_on_stderr_only(
    sample_db: Path,
    config: dict[str, str],
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in ("PLUMB_DB", "PLUMB_DB_SHA256"):
        monkeypatch.delenv(name, raising=False)
    for name, value in config.items():
        monkeypatch.setenv(name, value.format(db=sample_db))
    assert main() == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert message in output.err


def test_main_serves_over_stdio(sample_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runs: list[tuple[Any, ...]] = []
    monkeypatch.setattr("plumb.server.FastMCP.run", lambda self, *args: runs.append(args))
    monkeypatch.setenv("PLUMB_DB", str(sample_db))
    monkeypatch.setenv("PLUMB_DB_SHA256", hashlib.sha256(sample_db.read_bytes()).hexdigest())
    assert main() == 0
    assert runs == [()]  # No arguments means the default transport, stdio
