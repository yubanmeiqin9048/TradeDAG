from datetime import date
from pathlib import Path

import pytest

from tests.support.xshg_snapshot import DATELIST, SESSIONS
from tradedag.kernel.calendar import CACHE_FILE, _default_cache_file, _read_cache, _SessionStore, decode_datelist


def test_decode_datelist_matches_offline_snapshot() -> None:
    assert decode_datelist(DATELIST) == SESSIONS
    assert len(SESSIONS) == 8796
    assert SESSIONS[0] == date(1990, 12, 19)
    assert SESSIONS[-1] == date(2026, 12, 31)
    assert sum(1 for day in SESSIONS if day.year == 2024) == 242
    assert all(day.weekday() < 5 for day in SESSIONS)
    assert date(2024, 10, 1) not in SESSIONS


@pytest.mark.parametrize("text", ["", "AAAA", "!!!!"])
def test_decode_rejects_malformed_bitstream(text: str) -> None:
    with pytest.raises(ValueError):
        decode_datelist(text)


def test_store_fetches_once_per_day_when_snapshot_covers_today(tmp_path: Path) -> None:
    path = tmp_path / "sessions.txt"
    calls: list[int] = []

    def fetch() -> tuple[date, ...]:
        calls.append(1)
        return SESSIONS

    store = _SessionStore(path, fetch=fetch, today=lambda: date(2026, 12, 12))
    assert store.sessions() == SESSIONS
    assert store.sessions() == SESSIONS
    assert calls == [1]
    assert _read_cache(path) == SESSIONS


def test_store_refetches_when_cache_no_longer_covers_today(tmp_path: Path) -> None:
    path = tmp_path / "sessions.txt"
    path.write_text("1990-12-19\n1990-12-20\n", encoding="utf-8")
    store = _SessionStore(path, fetch=lambda: SESSIONS, today=lambda: date(2026, 12, 12))
    assert store.sessions() == SESSIONS
    assert _read_cache(path) == SESSIONS


def test_store_keeps_stale_snapshot_when_refresh_fails(tmp_path: Path) -> None:
    path = tmp_path / "sessions.txt"
    stale = SESSIONS[:100]
    path.write_text("\n".join(day.isoformat() for day in stale) + "\n", encoding="utf-8")

    def fail() -> tuple[date, ...]:
        raise OSError("offline")

    store = _SessionStore(path, fetch=fail, today=lambda: date(2026, 12, 12))
    assert store.sessions() == stale
    assert _read_cache(path) == stale


def test_store_throttles_failed_refresh(tmp_path: Path) -> None:
    calls: list[int] = []

    def fail() -> tuple[date, ...]:
        calls.append(1)
        raise OSError("offline")

    store = _SessionStore(tmp_path / "a.txt", fetch=fail, today=lambda: date(2026, 12, 12), retry_seconds=3600)
    assert store.sessions() == ()
    assert store.sessions() == ()
    assert len(calls) == 1

    retry_now = _SessionStore(tmp_path / "b.txt", fetch=fail, today=lambda: date(2026, 12, 12), retry_seconds=0)
    assert retry_now.sessions() == ()
    assert retry_now.sessions() == ()
    assert len(calls) == 3


def test_store_refetches_after_year_rollover(tmp_path: Path) -> None:
    today = [date(2026, 12, 31)]
    calls: list[date] = []

    def fetch() -> tuple[date, ...]:
        calls.append(today[0])
        return SESSIONS if today[0].year == 2026 else (*SESSIONS, date(2027, 1, 4))

    store = _SessionStore(tmp_path / "sessions.txt", fetch=fetch, today=lambda: today[0], retry_seconds=0)
    assert store.sessions()[-1] == date(2026, 12, 31)
    today[0] = date(2027, 1, 4)
    assert store.sessions()[-1] == date(2027, 1, 4)
    assert calls == [date(2026, 12, 31), date(2027, 1, 4)]


def test_default_cache_file_stays_outside_default_workbench_data_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default_data_dir = Path.home() / ".config" / "tradedag"
    assert not CACHE_FILE.is_relative_to(default_data_dir)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local-app-data"))
    resolved = _default_cache_file()
    assert resolved.name == "xshg_sessions.txt"
    assert resolved.parent.name == "tradedag"
    assert not resolved.is_relative_to(default_data_dir)
