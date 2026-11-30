import asyncio
from datetime import date

import pytest
from fakes import FakeGarmin

from garmin_stats import config, server, sync


@pytest.fixture()
def synced():
    sync.run(config.load(), garmin=FakeGarmin(), today=date.today(), days=3)


def test_tools():
    names = {t.name for t in asyncio.run(server.mcp.list_tools())}
    assert names == {
        "garmin_status",
        "garmin_query",
        "garmin_raw",
        "garmin_sync_now",
        "garmin_set_history",
        "garmin_connect",
    }


def test_status_on_empty_cache():
    s = server.garmin_status()
    assert s["signed_in"] is False and s["coverage"]["daily"]["rows"] == 0
    assert "sleep_score" in s["schema"]["daily"]


def test_query(synced):
    r = server.garmin_query("SELECT date, steps FROM daily ORDER BY date")
    assert r["columns"] == ["date", "steps"] and len(r["rows"]) == 3 and not r["truncated"]


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM daily",
        "UPDATE daily SET steps=0",
        "DROP TABLE daily",
        "SELECT 1; DELETE FROM daily",
        "PRAGMA table_info(daily)",
        "WITH x AS (SELECT 1) INSERT INTO daily(date) SELECT 1",
        "ATTACH DATABASE '/tmp/x' AS x",
    ],
)
def test_query_rejects_writes(synced, sql):
    with pytest.raises(ValueError):
        server.garmin_query(sql)


def test_query_connection_is_readonly_even_if_regex_missed(synced):
    import sqlite3

    conn = server._conn()
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("INSERT INTO daily(date) VALUES ('x')")


def test_raw(synced):
    today = date.today().isoformat()
    assert server.garmin_raw(today, "sleep")["sleepLevels"]
    assert "error" in server.garmin_raw("1999-01-01", "sleep")


def test_set_history_only_ever_extends():
    config.set_value("history_days", 90)
    r = server.garmin_set_history("5 years")
    assert r["changed"] and r["target"] == "5 years" and r["awake_hours_left"] > 24
    assert server.garmin_status()["history"]["days_still_to_import"] > 1800
    r = server.garmin_set_history("30 days")
    assert not r["changed"] and config.load().history_days == 1826
    with pytest.raises(ValueError):
        server.garmin_set_history("10 years")


def test_five_years_of_daily_rows_fit_but_huge_results_are_cut():
    days = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i < {}) "
    r = server.garmin_query(days.format(1826) + "SELECT i, i*2, i*3 FROM n")
    assert len(r["rows"]) == 1826 and not r["truncated"]
    r = server.garmin_query(days.format(50) + "SELECT i, hex(zeroblob(5000)) FROM n")
    assert r["truncated"] and 0 < len(r["rows"]) < 50 and "json_extract" in r["hint"]


def test_runaway_query_is_stopped(monkeypatch):
    monkeypatch.setattr(server, "MAX_SECONDS", 0.05)
    with pytest.raises(ValueError, match="Stopped after"):
        server.garmin_query(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n) SELECT count(*) FROM n"
        )


def test_only_the_reading_tools_claim_to_be_read_only():
    tools = asyncio.run(server.mcp.list_tools())
    reads = {t.name for t in tools if t.annotations.readOnlyHint}
    assert reads == {"garmin_status", "garmin_query", "garmin_raw"}
