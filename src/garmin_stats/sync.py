"""Garmin Connect → local SQLite. The only code that talks to Garmin.

Each run (hourly via launchd):
  1. refreshes the last `refresh_days` days (Garmin revises recent days),
  2. backfills up to `backfill_per_run` missing older days, newest first,
     until `history_days` of history exist,
  3. pulls activities, weigh-ins and blood pressure for those spans (for
     older days, before the days themselves: a saved day counts as done),
  4. prunes anything older than `history_days`.
Every Garmin request is spaced `request_delay_seconds` apart (plus random
jitter), so even a 5-year import looks like a person browsing, not a
scraper. If Garmin still pushes back, a patient run (the first import)
waits 1, 3, then 5 minutes; an hourly run just stops and the next one picks
up where it left off. Only one sync runs at a time (file lock).
"""

from __future__ import annotations

import fcntl
import random
import time
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from garmin_stats import client, db, paths, summarize
from garmin_stats.config import Config

SLEEP: Callable[[float], None] = time.sleep  # swapped out in tests
BACKOFF_S = (60, 180, 300)  # patient runs: waits after Garmin says "slow down"
Progress = Callable[..., None]


class Throttled:
    """Wraps a garminconnect client so consecutive requests are at least
    `delay` seconds apart (+0–50% jitter), and Garmin's 429 becomes
    client.RateLimited."""

    def __init__(self, garmin: Any, delay: float, progress: Progress | None = None) -> None:
        self._g = garmin
        self._delay = delay
        self._next = 0.0
        self._progress = progress or (lambda *a, **k: None)

    def __getattr__(self, name: str) -> Any:
        fn = getattr(self._g, name)

        def call(*args: Any, **kwargs: Any) -> Any:
            wait = self._next - time.monotonic()
            if wait > 0:
                self._progress("wait", seconds=wait)
                SLEEP(wait)
            self._progress("request", method=name)
            try:
                return fn(*args, **kwargs)
            except Exception as e:
                if "TooManyRequests" in type(e).__name__:
                    raise client.RateLimited("Garmin asked us to slow down.") from e
                raise
            finally:
                self._next = time.monotonic() + self._delay * (1 + random.random() * 0.5)

        return call


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _is_outage(e: BaseException | None) -> bool:
    """True if a network failure is anywhere in the error's cause chain (as
    opposed to Garmin answering "no data" or "not supported")."""
    while e is not None:
        if isinstance(e, (ConnectionError, TimeoutError)) or type(e).__name__ in (
            "ConnectionError",  # requests / curl_cffi have their own
            "ConnectTimeout",
            "ReadTimeout",
            "Timeout",
        ):
            return True
        e = e.__cause__ or e.__context__
    return False


def _try(fn: Callable[[], Any], essential: bool = False) -> Any:
    """One endpoint failing (feature unsupported on this watch) shouldn't
    sink the day; rate limits and auth problems still propagate. So does a
    lost connection on an `essential` call: otherwise we'd save a blank."""
    try:
        return fn()
    except (client.RateLimited, client.NotLoggedIn, client.Unreachable):
        raise
    except Exception as e:
        name = type(e).__name__
        if "TooManyRequests" in name or "Authentication" in name:
            raise
        if essential and _is_outage(e):
            raise client.Unreachable(
                "Couldn't reach Garmin. The next hourly sync will carry on from here."
            ) from e
        return None


# detail = "full": everything else Garmin keeps per day, stored raw (kind → method).
FULL_DAY = (
    ("heart_rate", "get_heart_rates"),
    ("stress", "get_stress_data"),  # includes the Body Battery series
    ("body_battery_events", "get_body_battery_events"),
    ("spo2", "get_spo2_data"),
    ("respiration", "get_respiration_data"),
    ("steps", "get_steps_data"),
    ("floors", "get_floors"),
    ("intensity_minutes", "get_intensity_minutes_data"),
    ("hydration", "get_hydration_data"),
    ("max_metrics", "get_max_metrics"),
    ("menstrual", "get_menstrual_data_for_date"),
    ("all_day_events", "get_all_day_events"),
)
CORE_CALLS_PER_DAY = 5


def calls_per_day(cfg: Config) -> int:
    return CORE_CALLS_PER_DAY + (len(FULL_DAY) if cfg.detail == "full" else 0)


def missing_days(conn, cfg: Config, today: date) -> list[date]:
    """Days still to backfill, newest first."""
    have = {r[0] for r in conn.execute("SELECT date FROM daily")}
    ages = range(cfg.refresh_days, cfg.history_days)
    days = (today - timedelta(days=i) for i in ages)
    return [d for d in days if d.isoformat() not in have]


def plan(conn, cfg: Config, today: date) -> tuple[list[date], list[date]]:
    """(refresh_days, backfill_days) for this run."""
    refresh = [today - timedelta(days=i) for i in range(cfg.refresh_days)]
    return refresh, missing_days(conn, cfg, today)[: cfg.backfill_per_run]


def day_row(g: Any, day: date, conn, store_raw: bool, full: bool = False) -> dict[str, Any]:
    iso = day.isoformat()
    if full and store_raw:
        for kind, method in FULL_DAY:
            db.put_raw(conn, iso, kind, _try(lambda m=method: getattr(g, m)(iso)))
    stats = _try(lambda: g.get_stats(iso), essential=True)
    sleep = _try(lambda: g.get_sleep_data(iso), essential=True)
    hrv = _try(lambda: g.get_hrv_data(iso), essential=True)
    ts = _try(lambda: g.get_training_status(iso), essential=True)
    ready = _try(lambda: g.get_training_readiness(iso), essential=True)
    if store_raw:
        for kind, payload in (
            ("stats", stats),
            ("sleep", sleep),
            ("hrv", hrv),
            ("training_status", ts),
            ("readiness", ready),
        ):
            db.put_raw(conn, iso, kind, payload)

    d, s, h = summarize.daily(stats), summarize.sleep(sleep), summarize.hrv(hrv)
    t, r = summarize.training_status(ts), summarize.training_readiness(ready)
    row = {
        k: v
        for k, v in d.items()
        if k not in ("date", "resting_hr_7d_avg", "sedentary_min", "active_min")
    }
    row |= {
        k: s[k]
        for k in (
            "sleep_score",
            "sleep_min",
            "deep_min",
            "light_min",
            "rem_min",
            "awake_min",
            "nap_min",
            "sleep_start_local",
            "sleep_end_local",
            "avg_sleep_hr",
            "avg_sleep_stress",
            "skin_temp_deviation_c",
        )
    }
    row |= {
        "hrv_last_night_ms": h["last_night_avg_ms"],
        "hrv_weekly_avg_ms": h["weekly_avg_ms"],
        "hrv_status": h["status"],
        "hrv_baseline_low_ms": h["baseline_low_ms"],
        "hrv_baseline_high_ms": h["baseline_high_ms"],
        "training_status": t["status"],
        "acute_load_7d": t["acute_load_7d"],
        "chronic_load_28d": t["chronic_load_28d"],
        "acute_chronic_ratio": t["acute_chronic_ratio"],
        "acwr_status": t["acwr_status"],
        "vo2max": t["vo2max"],
        "fitness_age": t["fitness_age"],
        "readiness_score": r["score"],
        "readiness_level": r["level"],
    }
    row["date"] = iso
    row["synced_at"] = _now()
    return row


def activity_detail(g: Any, conn, activity_id: str, day: str, cfg: Config) -> None:
    """Full record, laps, HR zones, weather, and the original FIT file."""
    if conn.execute(
        "SELECT 1 FROM raw WHERE kind = ?", (f"activity_detail:{activity_id}",)
    ).fetchone():
        return  # already have it; activities don't change
    # Fetch everything before saving anything, so a workout cut off halfway
    # isn't mistaken for a finished one.
    payloads = [
        (kind, _try(lambda m=method: getattr(g, m)(activity_id), essential=True))
        for kind, method in (
            ("activity_detail", "get_activity"),
            ("activity_splits", "get_activity_splits"),
            ("activity_hr_zones", "get_activity_hr_in_timezones"),
            ("activity_weather", "get_activity_weather"),
        )
    ]
    if cfg.download_fit:
        from garminconnect import Garmin

        data = _try(
            lambda: g.download_activity(activity_id, dl_fmt=Garmin.ActivityDownloadFormat.ORIGINAL),
            essential=True,
        )
        if data:
            folder = paths.home() / "activities"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{day}_{activity_id}.zip").write_bytes(data)
    for kind, payload in payloads:
        db.put_raw(conn, day, f"{kind}:{activity_id}", payload)
    conn.commit()


SNAPSHOTS = (
    ("race_predictions", lambda g, t: g.get_race_predictions()),
    ("personal_records", lambda g, t: g.get_personal_record()),
    ("endurance_score", lambda g, t: g.get_endurance_score(_ago(t, 364), t)),
    ("hill_score", lambda g, t: g.get_hill_score(_ago(t, 364), t)),
    ("lactate_threshold", lambda g, t: g.get_lactate_threshold()),
    ("fitness_age", lambda g, t: g.get_fitnessage_data(t)),
    ("devices", lambda g, t: g.get_devices()),
    ("heart_rate_zones", lambda g, t: g.get_heart_rate_zones_v2()),
    ("user_profile", lambda g, t: g.get_user_profile()),
)


def _ago(iso: str, days: int) -> str:
    return (date.fromisoformat(iso) - timedelta(days=days)).isoformat()


def snapshots(g: Any, conn, today: date) -> None:
    """Things Garmin keeps as 'current' rather than per day: once a day."""
    t = today.isoformat()
    for name, fetch in SNAPSHOTS:
        kind = f"snapshot:{name}"
        if conn.execute("SELECT 1 FROM raw WHERE date = ? AND kind = ?", (t, kind)).fetchone():
            continue
        db.put_raw(conn, t, kind, _try(lambda f=fetch: f(g, t)))
    conn.commit()


def spans(g: Any, conn, start: date, end: date, store_raw: bool, cfg: Config | None = None) -> int:
    """Activities, weigh-ins and BP for [start, end]. Returns activity count."""
    s, e = start.isoformat(), end.isoformat()
    acts = _try(lambda: g.get_activities_by_date(s, e), essential=True) or []
    for a in acts:
        row = summarize.activity(a)
        if row["activity_id"] is None:
            continue
        row["activity_id"] = str(row["activity_id"])
        row["date"] = (row["start_local"] or "")[:10] or None
        row.pop("vo2max", None)
        row["synced_at"] = _now()
        db.upsert(conn, "activities", row)
        if store_raw and row["date"]:
            db.put_raw(conn, row["date"], f"activity:{row['activity_id']}", a)
            if cfg is not None and cfg.detail == "full":
                activity_detail(g, conn, row["activity_id"], row["date"], cfg)
    for w in summarize.weigh_ins(_try(lambda: g.get_body_composition(s, e), essential=True)):
        if w["date"] and w["weight_kg"] is not None:
            db.upsert(conn, "weigh_ins", w)
    for b in summarize.blood_pressure(_try(lambda: g.get_blood_pressure(s, e), essential=True)):
        if b["measured_local"]:
            db.upsert(conn, "blood_pressure", b)
    return len(acts)


def _patiently(fn: Callable[[], Any], patient: bool, progress: Progress) -> Any:
    for attempt in range(len(BACKOFF_S) + 1):
        try:
            return fn()
        except client.RateLimited:
            if not patient or attempt == len(BACKOFF_S):
                raise
            progress("pause", seconds=BACKOFF_S[attempt])
            SLEEP(BACKOFF_S[attempt])
    raise AssertionError("unreachable")


def run(
    cfg: Config,
    garmin: Any | None = None,
    today: date | None = None,
    days: int | None = None,
    patient: bool = False,
    progress: Progress | None = None,
) -> dict[str, Any]:
    """One sync pass. `days` imports/refreshes exactly the last N days
    (newest first); otherwise refresh + gradual backfill. `progress` gets
    ("plan", days=, per_day=), ("request", method=), ("wait", seconds=),
    ("day", i=, n=, date=, row=), ("pause", seconds=) and ("extras",)."""
    progress = progress or (lambda *a, **k: None)
    today = today or date.today()
    report: dict[str, Any] = {"refreshed": 0, "backfilled": 0, "activities": 0, "ok": True}

    paths.home().mkdir(parents=True, exist_ok=True)
    lock = (paths.home() / "sync.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return report | {"skipped": "another sync is already running"}

    started = _now()
    conn = db.connect(cfg.db_path)
    try:
        if days:
            refresh, backfill = [today - timedelta(days=i) for i in range(days)], []
        else:
            refresh, backfill = plan(conn, cfg, today)
        g = Throttled(garmin or client.session_client(), cfg.request_delay_seconds, progress)
        progress("plan", days=len(refresh) + len(backfill), per_day=calls_per_day(cfg))
        todo = refresh + backfill
        # The last 31 days of workouts are re-checked every run (below). Older
        # ones are fetched once, a chunk at a time, before their days are saved.
        recent_start = today - timedelta(days=max(30, cfg.refresh_days - 1))
        older = [d for d in todo if d < recent_start]
        chunks = {c[0]: c for c in (older[i : i + 28] for i in range(0, len(older), 28))}
        full = cfg.detail == "full"
        for i, d in enumerate(todo, 1):
            progress("day_start", i=i, n=len(todo), date=d.isoformat())
            if chunk := chunks.get(d):
                report["activities"] += _patiently(
                    lambda c=chunk: spans(g, conn, min(c), max(c), cfg.store_raw, cfg),
                    patient,
                    progress,
                )
            row = _patiently(
                lambda day=d: day_row(g, day, conn, cfg.store_raw, full=full), patient, progress
            )
            db.upsert(conn, "daily", row)
            conn.commit()
            report["refreshed" if d in refresh else "backfilled"] += 1
            progress("day", i=i, n=len(todo), date=d.isoformat(), row=row)
        progress("extras")
        report["activities"] += _patiently(
            lambda: spans(g, conn, recent_start, today, cfg.store_raw, cfg), patient, progress
        )
        if cfg.detail == "full" and cfg.store_raw:
            snapshots(g, conn, today)
        conn.commit()
        cutoff = (today - timedelta(days=cfg.history_days - 1)).isoformat()
        for table in ("daily", "activities", "weigh_ins", "raw"):
            conn.execute(f"DELETE FROM {table} WHERE date < ?", (cutoff,))
        conn.execute("DELETE FROM blood_pressure WHERE substr(measured_local,1,10) < ?", (cutoff,))
        for f in (paths.home() / "activities").glob("*.zip"):
            if f.name[:10] < cutoff:
                f.unlink(missing_ok=True)
    except (client.NotLoggedIn, client.RateLimited, client.Unreachable) as e:
        report |= {"ok": False, "message": str(e)}
    except KeyboardInterrupt:
        report |= {"ok": False, "message": "stopped", "interrupted": True}
    finally:
        conn.execute(
            "INSERT INTO sync_log VALUES (?, ?, ?, ?, ?)",
            (
                started,
                _now(),
                f"{report['refreshed']}+{report['backfilled']}",
                int(report["ok"]),
                report.get("message", ""),
            ),
        )
        conn.execute(
            "DELETE FROM sync_log WHERE rowid NOT IN "
            "(SELECT rowid FROM sync_log ORDER BY started_at DESC LIMIT 200)"
        )
        conn.commit()
        conn.close()
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    return report
