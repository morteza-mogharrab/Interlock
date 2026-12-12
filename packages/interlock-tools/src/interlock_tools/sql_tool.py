"""``sql`` MCP server: read-only SQL over a project's cost, commitment and schedule tables.

Defence in depth, because "let the model write SQL" is a classic way to leak data:

1. The gateway checks that the ``project`` argument equals the run's project (Cedar
   ``tool-arguments-stay-in-run-project``) and that the human is in project controls.
2. This server builds a fresh in-memory SQLite database *per call* that contains only that
   project's rows. Another project's data is not filtered out by a WHERE clause the model
   could remove; it is simply not there.
3. A SQLite authorizer allows SELECT and reads only, so the model cannot write, attach
   files, or call PRAGMAs. Results are capped in rows and the query has a time budget.
"""

from __future__ import annotations

import csv
import sqlite3
import time
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from interlock_tools.corpus import data_dir
from interlock_tools.serving import build_app, serve

TABLES = ("cost_codes", "commitments", "invoices", "schedule")
MAX_ROWS = 200
TIME_BUDGET_SECONDS = 2.0
_NUMERIC_SUFFIXES = ("_cad", "_usd")

server = MCPServer(
    "sql",
    instructions=(
        "Read-only SQL (SQLite dialect) over one project's cost_codes, commitments, invoices "
        "and schedule tables. Call list_tables first to see columns."
    ),
)


def _load_rows(table: str, project: str, root: Path) -> tuple[list[str], list[list[Any]]]:
    with (root / f"{table}.csv").open(newline="", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        rows: list[list[Any]] = []
        for raw in reader:
            if raw and raw[0].upper() == project:
                rows.append(
                    [
                        int(v) if h.endswith(_NUMERIC_SUFFIXES) and v.isdigit() else v
                        for h, v in zip(header, raw, strict=True)
                    ]
                )
    return header, rows


def _project_db(project: str, root: Path | None = None) -> sqlite3.Connection:
    base = root or data_dir()
    conn = sqlite3.connect(":memory:")
    for table in TABLES:
        header, rows = _load_rows(table, project, base)
        cols = ", ".join(
            f'"{h}" {"INTEGER" if h.endswith(_NUMERIC_SUFFIXES) else "TEXT"}' for h in header
        )
        conn.execute(f'CREATE TABLE "{table}" ({cols})')
        marks = ", ".join("?" for _ in header)
        conn.executemany(f'INSERT INTO "{table}" VALUES ({marks})', rows)  # noqa: S608 - constant table names
    conn.commit()
    conn.set_authorizer(_read_only_authorizer)
    return conn


_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
_BLOCKED_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"}


def _read_only_authorizer(
    action: int, arg1: str | None, arg2: str | None, _db: str | None, _trigger: str | None
) -> int:
    if action == sqlite3.SQLITE_FUNCTION:
        name = (arg2 or "").lower()
        return sqlite3.SQLITE_DENY if name in _BLOCKED_FUNCTIONS else sqlite3.SQLITE_OK
    if action in _ALLOWED_ACTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def run_query(sql: str, project: str, root: Path | None = None) -> dict[str, Any]:
    statement = sql.strip().rstrip(";")
    if ";" in statement:
        raise ValueError("one statement per query")
    conn = _project_db(project.upper(), root)
    deadline = time.monotonic() + TIME_BUDGET_SECONDS
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cur = conn.execute(statement)
        columns = [d[0] for d in cur.description or ()]
        rows = cur.fetchmany(MAX_ROWS + 1)
    except sqlite3.DatabaseError as exc:  # includes "interrupted" from the time budget
        raise ValueError(f"query rejected: {exc}") from exc
    finally:
        conn.close()
    return {
        "project": project.upper(),
        "columns": columns,
        "rows": [list(r) for r in rows[:MAX_ROWS]],
        "truncated": len(rows) > MAX_ROWS,
        "source": "synthetic project controls extract",
    }


@server.tool()
def list_tables(project: str) -> dict[str, Any]:
    """List the tables and columns available for a project."""
    conn = _project_db(project.upper())
    conn.set_authorizer(None)
    out: dict[str, Any] = {}
    for table in TABLES:
        cols = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        count = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]  # noqa: S608
        out[table] = {"columns": [c[1] for c in cols], "rows": count}
    conn.close()
    return {"project": project.upper(), "tables": out}


@server.tool()
def query(sql: str, project: str) -> dict[str, Any]:
    """Run one read-only SELECT (SQLite dialect) against the project's tables."""
    return run_query(sql, project)


app = build_app(server)


def main() -> None:
    serve(app, default_port=9103)


if __name__ == "__main__":
    main()
