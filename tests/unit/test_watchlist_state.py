from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest
from tradedag_sdk import BEIJING, Problem, Quote, Rejected, Security, Stamp

from tradedag.watchlist.models import WatchlistMeta, WatchlistSnapshotField, WatchlistWriteEntry
from tradedag.watchlist.state import WatchlistState

SEC_A = Security("SZ", "000001", "平安银行")
SEC_B = Security("SH", "600519", "贵州茅台")
SEC_ETF = Security("SH", "510300", "沪深300ETF")
T1 = datetime(2026, 11, 20, 9, 35, tzinfo=BEIJING)
T2 = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
T_NEXT_DAY = datetime(2026, 11, 23, 9, 35, tzinfo=BEIJING)


def _quote(sec: Security, last: Decimal | None, at: datetime) -> Quote:
    stamp = Stamp(f"q-{sec.code}", at, at, at.date(), "mem")
    return Quote(
        security=sec,
        stamp=stamp,
        last=last,
        open=last,
        previous_close=last,
        change_pct=Decimal(0) if last is not None else None,
        upper_limit=None,
        lower_limit=None,
        bids=(),
        asks=(),
        book_stamp=None,
        high=last,
        volume_shares=None,
        amount=None,
        low=last,
        problems=(),
    )


def test_watchlist_state_add_update_replace_remove_and_diffs() -> None:
    state = WatchlistState((WatchlistMeta("wl-1", "核心观察池", "permanent", T1, T1),))
    diff_add = state.apply_write(
        "wl-1",
        "add",
        (
            WatchlistWriteEntry(SEC_A, source_ids=("s1",), entry_rank=1, entry_score=9.5),
            WatchlistWriteEntry(
                SEC_ETF, source_ids=("s1",), snapshot_fields=(WatchlistSnapshotField("custom_tag", 1.0),)
            ),
        ),
        quotes={
            SEC_A: _quote(SEC_A, Decimal("12.34"), T1),
            SEC_ETF: Problem("missing_input", "暂无报价", subject=SEC_ETF),
        },
        at=T1,
    )
    assert [m.security for m in diff_add.joined] == [SEC_ETF, SEC_A]
    assert diff_add.removed == ()
    assert diff_add.updated == ()

    summary, members = state.read_members("wl-1", now=T1)
    assert summary.member_count == 2
    by_code = {m.security.code: m for m in members}
    assert by_code["000001"].entry_price == Decimal("12.34")
    assert by_code["000001"].entry_price_problem is None
    assert by_code["510300"].entry_price is None
    assert by_code["510300"].entry_price_problem is not None

    diff_keep = state.apply_write(
        "wl-1",
        "add",
        (WatchlistWriteEntry(SEC_A, source_ids=("s2",), entry_rank=2),),
        quotes={SEC_A: _quote(SEC_A, Decimal("13.00"), T2)},
        at=T2,
        update_existing=False,
    )
    assert diff_keep.joined == () and diff_keep.updated == ()
    assert {m.security.code: m.entry_price for m in state.read_members("wl-1", now=T2)[1]}["000001"] == Decimal("12.34")

    diff_upd = state.apply_write(
        "wl-1",
        "add",
        (WatchlistWriteEntry(SEC_A, source_ids=("s2",), entry_rank=2),),
        quotes={SEC_A: _quote(SEC_A, Decimal("13.00"), T2)},
        at=T2,
        update_existing=True,
    )
    assert [m.security for m in diff_upd.updated] == [SEC_A]
    assert {m.security.code: m.entry_price for m in state.read_members("wl-1", now=T2)[1]}["000001"] == Decimal("13.00")

    diff_replace = state.apply_write(
        "wl-1",
        "replace",
        (WatchlistWriteEntry(SEC_B),),
        quotes={SEC_B: _quote(SEC_B, Decimal("1500.00"), T2)},
        at=T2,
    )
    assert [m.security for m in diff_replace.joined] == [SEC_B]
    assert {m.security for m in diff_replace.removed} == {SEC_A, SEC_ETF}

    diff_remove = state.apply_write("wl-1", "remove", (WatchlistWriteEntry(SEC_B),), quotes={}, at=T2)
    assert [m.security for m in diff_remove.removed] == [SEC_B]
    assert state.read_members("wl-1", now=T2)[1] == ()


def test_watchlist_state_trading_day_scoping_pruning_and_clone_isolation() -> None:
    state = WatchlistState(
        (
            WatchlistMeta("daily", "当日异动池", "trading_day", T1, T1),
            WatchlistMeta("perm", "长期关注池", "permanent", T1, T1),
        )
    )
    state.apply_write(
        "daily", "add", (WatchlistWriteEntry(SEC_A),), quotes={SEC_A: _quote(SEC_A, Decimal(10), T1)}, at=T1
    )
    state.apply_write(
        "perm", "add", (WatchlistWriteEntry(SEC_B),), quotes={SEC_B: _quote(SEC_B, Decimal(100), T1)}, at=T1
    )

    assert len(state.read_members("daily", now=T1)[1]) == 1
    assert state.read_members("daily", now=T_NEXT_DAY)[1] == ()
    assert len(state.read_members("perm", now=T_NEXT_DAY)[1]) == 1

    cloned = state.clone()
    cloned.apply_write(
        "perm",
        "add",
        (WatchlistWriteEntry(SEC_ETF),),
        quotes={SEC_ETF: _quote(SEC_ETF, Decimal(4), T2)},
        at=T2,
    )
    assert len(cloned.read_members("perm", now=T2)[1]) == 2
    assert len(state.read_members("perm", now=T2)[1]) == 1

    state.prune_expired(date(2026, 11, 23))
    assert not state.has_scope("daily", now=T1)
    assert state.has_scope("perm", now=T1)


def test_watchlist_state_rejects_unsupported_security_and_missing_watchlist() -> None:
    state = WatchlistState((WatchlistMeta("wl-1", "测试池", "permanent", T1, T1),))
    with pytest.raises(Rejected) as missing:
        state.get_meta("does-not-exist")
    assert missing.value.problem.code == "not_found"

    with pytest.raises(Rejected) as invalid_sec:
        state.apply_write(
            "wl-1",
            "add",
            (WatchlistWriteEntry(Security("SH", "000300")),),
            quotes={},
            at=T1,
        )
    assert invalid_sec.value.problem.code == "invalid"
