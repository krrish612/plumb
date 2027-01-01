"""MCP registration, input validation and stdio transport for plumb.

Run from the project root with PLUMB_DB and PLUMB_DB_SHA256 set:

    python -m plumb.server

stdout carries JSON-RPC frames only, so nothing here may print to it. The SDK writes
those frames as UTF-8 whatever the console encoding is, and logs to stderr.
"""

import json
import os
import sys
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from plumb.source import SourceError, SqliteSource

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


class TableRef(BaseModel):
    name: str
    type: Literal["table", "view"]


class TableList(BaseModel):
    tables: list[TableRef]


class Column(BaseModel):
    name: str
    type: str
    nullable: bool = Field(description="False if the column is declared NOT NULL")
    default: str | None = Field(description="Default value as an SQL expression")
    primary_key: int = Field(description="0, or the 1-based position in the primary key")


class ForeignKey(BaseModel):
    column: str
    references_table: str
    references_column: str | None = Field(description="null means the referenced table's primary key")


class TableDescription(TableRef):
    columns: list[Column]
    foreign_keys: list[ForeignKey]


class QueryResult(BaseModel):
    columns: list[str]
    rows: list[list[Any]] = Field(description='Values in column order. Blobs are {"base64": "..."}')
    row_count: int = Field(description="Number of rows returned here, not the total that matched")
    truncated: bool = Field(description="True if more rows matched than were returned")


def create_server(source: SqliteSource) -> FastMCP:
    """Register the three tools and the schema resource on a new server."""
    mcp = FastMCP(
        "plumb",
        instructions="Read-only access to one SQLite database. Read sqlite://schema or call list_tables first.",
        log_level="WARNING",
    )

    @mcp.tool(annotations=READ_ONLY)
    def list_tables() -> TableList:
        """List every table and view in the database."""
        return TableList.model_validate({"tables": source.list_tables()})

    @mcp.tool(annotations=READ_ONLY)
    def describe_table(
        table: Annotated[str, Field(min_length=1, max_length=255, description="Exact name from list_tables")],
    ) -> TableDescription:
        """Show the columns, primary key and foreign keys of one table or view."""
        return TableDescription.model_validate(source.describe_table(table))

    @mcp.tool(annotations=READ_ONLY)
    def query_readonly(
        sql: Annotated[
            str,
            Field(min_length=1, max_length=10_000, description="One SELECT, WITH or VALUES statement in SQLite SQL"),
        ],
        max_rows: Annotated[int, Field(ge=1, le=1000, description="Most rows to return")] = 100,
    ) -> QueryResult:
        """Run one read-only SQL statement. Writes, PRAGMA and ATTACH are refused.

        Queries stop after 5 seconds, and results are cut off at about 1 MB.
        """
        return QueryResult.model_validate(source.query(sql, max_rows))

    @mcp.resource(
        "sqlite://schema",
        name="schema",
        description="Every table and view with its columns and foreign keys, plus the database SHA-256",
        mime_type="application/json",
    )
    def schema() -> str:
        return json.dumps(source.schema(), ensure_ascii=False)

    return mcp


def main() -> int:
    """Check the configuration, then serve over stdio until the client disconnects."""
    for name in ("PLUMB_DB", "PLUMB_DB_SHA256"):
        if not os.environ.get(name):
            print(f"plumb: set {name} before starting the server", file=sys.stderr)
            return 1
    try:
        source = SqliteSource(Path(os.environ["PLUMB_DB"]), os.environ["PLUMB_DB_SHA256"])
    except SourceError as error:
        print(f"plumb: {error}", file=sys.stderr)
        return 1
    create_server(source).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
