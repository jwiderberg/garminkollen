"""How much history to keep: 30 days to 5 years. Anything over 90 days is
fetched in the background by the hourly sync, newest first."""

from __future__ import annotations

import math
import re
from datetime import date
from typing import Any

from garmin_stats import config, db, sync

MAX_DAYS = 1826  # 5 years
FOREGROUND_MAX = 90  # up to this, setup imports everything while you watch
FOREGROUND_FIRST = 30  # beyond it, setup imports this much; the sync does the rest
CHOICES = {
    "30 days": 30,
    "60 days": 60,
    "90 days": 90,
    "1 year": 365,
    "2 years": 730,
    "3 years": 1095,
    "4 years": 1461,
    "5 years": MAX_DAYS,
}


def parse(text: str) -> int:
    """'90', '90 days', '2y', '5 years' → days. ValueError if not 1 day–5 years."""
    m = re.fullmatch(r"\s*(\d+)\s*(d|days?|y|yrs?|years?)?\s*", text, re.IGNORECASE)
    if not m:
        raise ValueError(f"Can't read {text!r}. Use something like 90 days, 2 years or 5y.")
    n = int(m[1])
    if (m[2] or "d").lower().startswith("y"):
        n = CHOICES.get("1 year" if n == 1 else f"{n} years", n * 366)
    if not 1 <= n <= MAX_DAYS:
        raise ValueError("History can be anything from 1 day to 5 years.")
    return n


def label(days: int) -> str:
    return next((k for k, v in CHOICES.items() if v == days), f"{days} days")


def foreground_days(days: int) -> int:
    return days if days <= FOREGROUND_MAX else FOREGROUND_FIRST


def minutes(days: int, cfg: config.Config) -> int:
    per_request = cfg.request_delay_seconds * 1.25 + 0.35  # pacing + Garmin's response time
    return max(1, round(days * sync.calls_per_day(cfg) * per_request / 60))


def background_hours(days: int, cfg: config.Config) -> int | None:
    """Hours the Mac must be awake for the hourly sync to fetch `days` days."""
    if days <= 0:
        return 0
    if not cfg.backfill_per_run:
        return None
    runs = math.ceil(days / cfg.backfill_per_run)
    per_run = minutes(min(days, cfg.backfill_per_run) + cfg.refresh_days, cfg)
    return math.ceil(runs * max(cfg.sync_interval_minutes, per_run) / 60)


def progress(cfg: config.Config, today: date | None = None) -> dict[str, Any]:
    conn = db.connect(cfg.db_path)
    try:
        left = len(sync.missing_days(conn, cfg, today or date.today()))
    finally:
        conn.close()
    return {
        "target": label(cfg.history_days),
        "target_days": cfg.history_days,
        "days_still_to_import": left,
        "awake_hours_left": background_hours(left, cfg),
    }


def extend(days: int) -> dict[str, Any]:
    """Keep more history. Never less: lowering it deletes saved days."""
    current = config.load().history_days
    if days > current:
        config.set_value("history_days", days)
    return {"changed": days > current} | progress(config.load())
