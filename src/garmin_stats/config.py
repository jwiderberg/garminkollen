"""Settings from ~/.garmin-stats-skills/config.toml (created with defaults
on first use). Every key is optional."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from garmin_stats import paths

DEFAULT_TOML = """\
# garmin-stats-skills settings. Edit, then run: garmin-stats schedule
# (only needed after changing sync_interval_minutes).

# Where the local cache lives (SQLite).
db_path = "~/.garmin-stats-skills/garmin.db"

# How far back to keep history, up to 5 years (1826). Older days are
# backfilled gradually, backfill_per_run days per sync, to stay clear of
# Garmin's rate limits. Raise it with: garmin-stats history 5y
# Lowering it deletes the older days from this Mac.
history_days = 365
backfill_per_run = 14

# Each sync re-fetches the most recent days (Garmin keeps revising them).
refresh_days = 3

# Background sync interval on macOS (launchd).
sync_interval_minutes = 60

# Minimum gap between requests to Garmin (random extra 0-50% is added).
# Keeps imports slow enough that Garmin doesn't block you. Don't go below 1.
request_delay_seconds = 1.0

# Keep Garmin's full raw payloads (sleep epochs, HR samples, splits, ...).
# Turn off to keep only the summary tables.
store_raw = true

# "full": everything Garmin keeps — all-day heart rate, stress, Body Battery,
#   SpO2, respiration, steps, hydration, menstrual, workout detail + laps +
#   weather, race predictions, records... (17 requests per day, ~30 s/day)
# "core": sleep, HRV, daily totals, training status, readiness (5 per day, ~8 s)
detail = "full"

# Save each workout's original recording (.fit, zipped) in activities/.
download_fit = true
"""


@dataclass(frozen=True)
class Config:
    db_path: Path
    history_days: int = 365
    backfill_per_run: int = 14
    refresh_days: int = 3
    sync_interval_minutes: int = 60
    store_raw: bool = True
    request_delay_seconds: float = 1.0
    detail: str = "full"
    download_fit: bool = True


def config_file() -> Path:
    return paths.home() / "config.toml"


def load() -> Config:
    f = config_file()
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(DEFAULT_TOML)
    raw = tomllib.loads(f.read_text())
    db = Path(raw.get("db_path", str(paths.home() / "garmin.db"))).expanduser()
    if raw.get("db_path") == "~/.garmin-stats-skills/garmin.db":
        db = paths.home() / "garmin.db"  # follow GARMIN_STATS_HOME overrides
    return Config(
        db_path=db,
        history_days=max(1, int(raw.get("history_days", 365))),
        backfill_per_run=max(0, int(raw.get("backfill_per_run", 14))),
        refresh_days=max(1, int(raw.get("refresh_days", 3))),
        sync_interval_minutes=max(5, int(raw.get("sync_interval_minutes", 60))),
        store_raw=bool(raw.get("store_raw", True)),
        request_delay_seconds=max(0.5, float(raw.get("request_delay_seconds", 1.0))),
        detail="core" if raw.get("detail") == "core" else "full",
        download_fit=bool(raw.get("download_fit", True)),
    )


def set_value(key: str, value: int | float | bool | str) -> None:
    """Rewrite one `key = value` line in config.toml, keeping comments."""
    import re

    load()  # make sure the file exists
    f = config_file()
    lit = (
        ("true" if value else "false")
        if isinstance(value, bool)
        else f'"{value}"'
        if isinstance(value, str)
        else str(value)
    )
    text = f.read_text()
    pattern = re.compile(rf"^{re.escape(key)}\s*=.*$", re.M)
    if pattern.search(text):
        text = pattern.sub(f"{key} = {lit}", text)
    else:
        text += f"\n{key} = {lit}\n"
    # Swap in one step: a sync reading a half-written file would fall back to
    # the default history_days and prune older data.
    tmp = f.with_suffix(".tmp")
    tmp.write_text(text)
    os.replace(tmp, f)
