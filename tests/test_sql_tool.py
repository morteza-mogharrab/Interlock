"""The read-only SQL tool server: per-project data, SELECT only."""

from __future__ import annotations

import pytest

from interlock_tools.sql_tool import run_query


def test_only_the_runs_project_exists() -> None:
    aurora = run_query("SELECT DISTINCT project FROM cost_codes", "aurora")
    assert aurora["rows"] == [["AURORA"]]
    # Removing a WHERE clause cannot leak Borealis: its rows are simply not loaded.
    every = run_query("SELECT COUNT(*) FROM commitments", "AURORA")
    assert every["rows"] == [[5]]


def test_numbers_are_numbers() -> None:
    r = run_query("SELECT SUM(budget_cad) FROM cost_codes", "AURORA")
    assert r["rows"][0][0] == 25_570_000


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM cost_codes",
        "UPDATE cost_codes SET budget_cad = 0",
        "INSERT INTO cost_codes VALUES ('AURORA', '1', 'x', 1)",
        "DROP TABLE cost_codes",
        "ATTACH DATABASE '/tmp/x.db' AS x",
        "PRAGMA table_info(cost_codes)",
        "SELECT 1; DELETE FROM cost_codes",
        "SELECT load_extension('x')",
        "CREATE TABLE t (a)",
    ],
)
def test_writes_and_escapes_are_refused(sql: str) -> None:
    with pytest.raises(ValueError):
        run_query(sql, "AURORA")


def test_recursive_queries_are_refused() -> None:
    sql = "WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) SELECT x FROM n"
    with pytest.raises(ValueError):
        run_query(sql, "AURORA")


def test_runaway_query_hits_the_time_budget() -> None:
    import time

    sql = "SELECT COUNT(*) FROM " + ", ".join(f"cost_codes t{i}" for i in range(9))  # 10^9 rows
    started = time.monotonic()
    with pytest.raises(ValueError, match="interrupt"):
        run_query(sql, "AURORA")
    assert time.monotonic() - started < 5
