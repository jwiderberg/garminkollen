"""MCP server (stdio) for Claude (the app and Claude Code) and Codex.

Reads the local SQLite cache that the hourly background sync keeps fresh,
so answers are instant and never touch Garmin's rate limits. Two tools do
reach Garmin, on request: garmin_sync_now (refresh recent days) and
garmin_connect (sign in again via native macOS dialogs). garmin_set_history
only changes a local setting; the hourly sync then fetches the older days.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import date
from typing import Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from garmin_stats import client, config, db, history, mac, paths, schedule, sync

MAX_ROWS = 2000
MAX_CHARS = 60_000  # keep one answer from swamping the conversation
MAX_SECONDS = 20.0
MAX_VALUE_BYTES = 10_000_000
_WRITE = re.compile(
    r"\b(insert|update|delete|replace|drop|alter|create|attach|detach|pragma|vacuum|reindex)\b",
    re.IGNORECASE,
)

mcp = FastMCP("garmin-stats")

# Hints Claude and Codex can use when deciding whether to ask for approval.
READS = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
SETTING = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
USES_GARMIN = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)


def _conn() -> sqlite3.Connection:
    cfg = config.load()
    if not cfg.db_path.exists():
        db.connect(cfg.db_path).close()  # create the empty schema so queries work
    return db.connect(cfg.db_path, readonly=True)


@mcp.tool(annotations=READS)
def garmin_status() -> dict[str, Any]:
    """Start here. Sign-in state, last background sync, what the cache covers,
    and the table schema for garmin_query."""
    cfg = config.load()
    conn = _conn()
    try:
        cov = {
            t: dict(
                conn.execute(
                    f"SELECT count(*) AS rows, min(date) AS first, max(date) AS last FROM {t}"
                ).fetchone()
            )
            for t in ("daily", "activities", "weigh_ins")
        }
        last = conn.execute(
            "SELECT started_at, ok, message FROM sync_log ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        tables = ("daily", "activities", "weigh_ins", "blood_pressure", "raw")
        schema = {t: db.columns(conn, t) for t in tables}
    finally:
        conn.close()
    return {
        "signed_in": paths.token_file().exists(),
        "today": date.today().isoformat(),
        "last_sync": dict(last) if last else None,
        "background_sync": f"every {cfg.sync_interval_minutes} min"
        if schedule.is_installed()
        else "off",
        "history_days_target": cfg.history_days,
        "history": history.progress(cfg),
        "coverage": cov,
        "schema": schema,
    }


@mcp.tool(annotations=READS)
def garmin_query(sql: str) -> dict[str, Any]:
    """Run a read-only SQL SELECT against the local Garmin cache (SQLite).
    Tables: daily (one row per day), activities, weigh_ins, blood_pressure, raw.
    Returns {columns, rows, truncated}, up to 2000 rows or about 60,000
    characters, whichever comes first, and stops after 20 seconds. Over months
    or years, group by week or month. Never select raw.payload itself: use
    json_extract. See garmin_status for columns."""
    if not re.match(r"^\s*(select|with)\b", sql, re.IGNORECASE) or _WRITE.search(sql):
        raise ValueError("Only read-only SELECT / WITH queries are allowed.")
    conn = _conn()
    conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE_BYTES)
    deadline = time.monotonic() + MAX_SECONDS
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10_000)
    rows: list[list[Any]] = []
    size, truncated = 0, False
    try:
        cur = conn.execute(sql)
        cols = [d[0] for d in cur.description or []]
        for r in cur:
            size += sum(len(str(v)) + 2 for v in r)
            if len(rows) >= MAX_ROWS or size > MAX_CHARS:
                truncated = True
                break
            rows.append(list(r))
    except sqlite3.OperationalError as e:
        if "interrupted" in str(e):
            raise ValueError(
                f"Stopped after {MAX_SECONDS:g} seconds. Narrow the dates or the raw kind."
            ) from e
        raise
    finally:
        conn.close()
    out: dict[str, Any] = {"columns": cols, "rows": rows, "truncated": truncated}
    if truncated:
        out["hint"] = (
            "Result cut short, so don't total or average these rows. Select fewer columns, "
            "group by week or month, or use json_extract instead of raw.payload."
        )
    return out


@mcp.tool(annotations=READS)
def garmin_raw(day: str, kind: str) -> Any:
    """Garmin's full original payload for one day, for detail the tables don't
    hold. Day kinds: sleep, stats, hrv, training_status, readiness, heart_rate,
    stress (incl. Body Battery series), body_battery_events, spo2, respiration,
    steps, floors, intensity_minutes, hydration, max_metrics, menstrual,
    all_day_events. Workout kinds: activity:<id>, activity_detail:<id>,
    activity_splits:<id>, activity_hr_zones:<id>, activity_weather:<id>.
    Daily snapshots: snapshot:race_predictions, snapshot:personal_records,
    snapshot:endurance_score, snapshot:hill_score, snapshot:lactate_threshold,
    snapshot:fitness_age, snapshot:devices, snapshot:heart_rate_zones.
    `SELECT DISTINCT kind FROM raw` lists what's cached. Payloads can be large
    (sleep ~150 KB): fetch one at a time, or use json_extract in garmin_query."""
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT payload FROM raw WHERE date = ? AND kind = ?", (day, kind)
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {
            "error": f"No raw '{kind}' payload cached for {day}.",
            "hint": "Raw payloads exist only for synced days, and only if store_raw is on.",
        }
    return json.loads(row[0])


@mcp.tool(annotations=USES_GARMIN)
def garmin_sync_now(days: int = 2) -> dict[str, Any]:
    """Fetch the latest data from Garmin right now (default: today and yesterday,
    max 31 days) instead of waiting for the hourly sync. Use when the user asks
    about today and the last sync is old. The watch must have synced to the
    Garmin Connect phone app first."""
    return sync.run(config.load(), days=max(1, min(int(days), 31)))


@mcp.tool(annotations=SETTING)
def garmin_set_history(period: str) -> dict[str, Any]:
    """Keep more Garmin history: e.g. "1 year", "5 years" (the maximum). Only
    when the user asks. It returns at once; the hourly background sync then
    fetches the older days, newest first, over hours or days. It can't reduce
    history, because that deletes data. Check garmin_status.history for progress."""
    result = history.extend(history.parse(period))
    result["background_sync_on"] = schedule.is_installed()
    if not result["changed"]:
        result["note"] = "Already keeping at least that much; nothing changed."
    return result


@mcp.tool(annotations=USES_GARMIN)
def garmin_connect() -> dict[str, Any]:
    """Sign in to Garmin Connect. Opens native macOS dialogs on the user's Mac
    asking for email, password and (if Garmin asks) a verification code. The
    password is typed into the dialog, never into the chat, and isn't stored.
    Use when garmin_status shows signed_in false or a sync says the sign-in
    expired. Tell the user to look for the dialog before calling this."""
    if not mac.is_mac():
        return {"ok": False, "message": "Run `garmin-stats login` in a terminal on this computer."}
    try:
        email = mac.ask("Garmin Connect email:")
        password = mac.ask("Garmin Connect password:", hidden=True)
        name = client.login(
            email,
            password,
            force=True,
            prompt_mfa=lambda: mac.ask("Garmin sent you a verification code. Enter it:"),
        )
    except mac.Cancelled:
        return {"ok": False, "message": "The sign-in dialog was cancelled."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"Sign-in failed: {e}"}
    if not schedule.is_installed():
        schedule.install(config.load().sync_interval_minutes)
    return {"ok": True, "account": name, "synced": sync.run(config.load(), days=2)}


def serve() -> None:
    mcp.run()
