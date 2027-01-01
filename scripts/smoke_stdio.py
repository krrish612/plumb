"""Start the real server and call every tool and the resource with the official MCP client.

Usage, from the project root: python scripts/smoke_stdio.py sample/sample.db
"""

import asyncio
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import CallToolResult, TextContent, TextResourceContents
from pydantic import AnyUrl

ROOT = Path(__file__).parents[1]


def show(label: str, value: Any) -> None:
    print(f"{label}: {json.dumps(value)[:300]}")  # ASCII escapes: safe on a cp1252 console


def check(condition: bool, message: str) -> None:
    if not condition:
        sys.exit(f"SMOKE FAIL: {message}")


def structured(result: CallToolResult, tool: str) -> dict[str, Any]:
    if result.isError or result.structuredContent is None:
        sys.exit(f"SMOKE FAIL: {tool} failed")
    return result.structuredContent


async def smoke(db: Path, checksum: str) -> None:
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "plumb.server"],
        cwd=ROOT,
        env={"PLUMB_DB": str(db), "PLUMB_DB_SHA256": checksum, "PYTHONIOENCODING": "cp1252"},
    )
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        info = (await client.initialize()).serverInfo
        show("server", info.name)
        show("tools", sorted(tool.name for tool in (await client.list_tools()).tools))
        show("resources", [str(r.uri) for r in (await client.list_resources()).resources])

        tables = structured(await client.call_tool("list_tables", {}), "list_tables")
        names = [table["name"] for table in tables["tables"]]
        show("list_tables", names)
        check(bool(names), "the database has no tables")

        described = await client.call_tool("describe_table", {"table": names[0]})
        show("describe_table", structured(described, "describe_table"))

        quoted = names[0].replace('"', '""')
        queried = await client.call_tool("query_readonly", {"sql": f'SELECT * FROM "{quoted}"', "max_rows": 3})
        show("query_readonly", structured(queried, "query_readonly"))

        blocked = await client.call_tool("query_readonly", {"sql": f'DROP TABLE "{quoted}"'})
        check(blocked.isError is True, "DROP TABLE was not refused")
        show("DROP TABLE refused", [item.text for item in blocked.content if isinstance(item, TextContent)])

        contents = (await client.read_resource(AnyUrl("sqlite://schema"))).contents[0]
        schema = json.loads(contents.text) if isinstance(contents, TextResourceContents) else {"tables": []}
        check([table["name"] for table in schema["tables"]] == names, "sqlite://schema does not match list_tables")
        show("sqlite://schema", {"sha256": schema["sha256"], "tables": len(schema["tables"])})


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/smoke_stdio.py <file.db>")
    db = Path(sys.argv[1]).resolve()
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    asyncio.run(smoke(db, before))
    check(hashlib.sha256(db.read_bytes()).hexdigest() == before, "the database file changed")
    print("SMOKE PASS: database file unchanged")


if __name__ == "__main__":
    main()
