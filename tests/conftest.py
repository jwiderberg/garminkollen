import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent))  # for `from fakes import ...`


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Every test gets its own GARMIN_STATS_HOME — never the real one — and
    never touches launchd or opens a real Mac window."""
    monkeypatch.setenv("GARMIN_STATS_HOME", str(tmp_path / "gs-home"))
    from garmin_stats import mac, schedule, sync

    def no_windows(*a, **k):
        raise AssertionError(f"test tried to open a real window: {a}")

    monkeypatch.setattr(mac, "subprocess", SimpleNamespace(run=no_windows))

    monkeypatch.setattr(schedule, "install", lambda mins: None)
    monkeypatch.setattr(schedule, "is_installed", lambda: False)
    monkeypatch.setattr(sync, "SLEEP", lambda s: None)
    return tmp_path / "gs-home"
