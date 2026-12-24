from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import cast

import pytest

from contracts.common import PositionKey, Rejected, Security
from contracts.data import MarketData
from contracts.execution import Fill
from contracts.ledger import (
    Position,
    RiskConstraintValidity,
    TradingMode,
    Unit,
    UnitConfig,
    UnitManualRiskOverride,
    UnitRiskConstraint,
    synthesize_unit_risk,
)
from portfolio.ledger import WorkbenchLedger, compute_unit_risk_metrics
from storage.change_tracking import ChangeTopic
from storage.database import SCHEMA_VERSION
from storage.portfolio import PortfolioStore
from tests.memory_uow import MemoryUnitOfWork
from tests.terminal_fake import position_fact
from tests.test_ledger import Evidence, plan
from tests.test_trading_journeys import Scene

BEIJING = timezone(timedelta(hours=8))
DAY1 = date(2026, 12, 24)
DAY2 = date(2026, 12, 25)
T1 = datetime(2026, 12, 24, 10, 0, tzinfo=BEIJING)


def _constraint(
    *,
    workflow_id: str = "wf-1",
    entry_id: str = "e-1",
    mode: TradingMode = "allow_all",
    cap: D | None = None,
    validity: RiskConstraintValidity = "trading_day",
    trading_date: date = DAY1,
) -> UnitRiskConstraint:
    return UnitRiskConstraint(
        unit_id="u1",
        workflow_id=workflow_id,
        entry_id=entry_id,
        trading_mode=mode,
        total_position_pct=cap,
        validity=validity,
        trading_date=trading_date,
        run_id="run-1",
        updated_at=T1,
        label="测试控仓",
    )


def test_synthesize_unit_risk_defaults_constraints_locking_and_cross_day() -> None:
    cfg = UnitConfig(
        name="择时单元",
        max_holdings=5,
        max_single_position_pct=D("0.30"),
        max_total_position_pct=D("0.80"),
        default_trading_mode="reduce_only",
        default_total_position_pct=D("0.50"),
    )

    mode, cap, ov, cons = synthesize_unit_risk(cfg, None, (), DAY1)
    assert (mode, cap, ov, cons) == ("reduce_only", D("0.50"), None, ())

    c1 = _constraint(workflow_id="wf-1", entry_id="e1", mode="allow_all", cap=D("0.90"), validity="trading_day")
    c2 = _constraint(workflow_id="wf-2", entry_id="e2", mode="reduce_only", cap=D("0.40"), validity="permanent")
    mode, cap, ov, cons = synthesize_unit_risk(cfg, None, (c1, c2), DAY1)
    assert (mode, cap) == ("reduce_only", D("0.40"))
    assert len(cons) == 2

    c_no_cap = _constraint(workflow_id="wf-3", entry_id="e3", mode="reduce_only", cap=None, validity="trading_day")
    mode, cap, ov, cons = synthesize_unit_risk(cfg, None, (c_no_cap,), DAY1)
    assert (mode, cap) == ("reduce_only", D("0.50"))
    assert cons == (c_no_cap,)

    locked = UnitManualRiskOverride(
        trading_mode="allow_all",
        total_position_pct=D("0.95"),
        trading_date=DAY1,
        locked_today=True,
        updated_at=T1,
        note="盘中人工放开",
    )
    mode, cap, ov, cons = synthesize_unit_risk(cfg, locked, (c1, c2), DAY1)
    assert (mode, cap) == ("allow_all", D("0.80"))
    assert ov == locked

    unlocked = UnitManualRiskOverride(
        trading_mode="paused",
        total_position_pct=D("0.20"),
        trading_date=DAY1,
        locked_today=False,
        updated_at=T1,
        note="未锁定覆写",
    )
    mode, cap, ov, cons = synthesize_unit_risk(cfg, unlocked, (c1,), DAY1)
    assert (mode, cap) == ("allow_all", D("0.80"))
    assert ov == unlocked

    mode, cap, ov, cons = synthesize_unit_risk(cfg, unlocked, (), DAY1)
    assert (mode, cap) == ("paused", D("0.20"))

    mode, cap, ov, cons = synthesize_unit_risk(cfg, locked, (c1, c2), DAY2)
    assert ov is None
    assert cons == (c2,)
    assert (mode, cap) == ("reduce_only", D("0.40"))

    mode, cap, ov, cons = synthesize_unit_risk(cfg, locked, (c1,), DAY2)
    assert (mode, cap, ov, cons) == ("reduce_only", D("0.50"), None, ())


def test_portfolio_store_risk_tables_v22_and_change_topics() -> None:
    assert SCHEMA_VERSION == 22
    topics: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=topics.append)
    store = PortfolioStore()
    cfg = UnitConfig("存储风控", 4, None, D("0.75"), "reduce_only", D("0.50"))
    with uow.write() as tx:
        store.create_unit(tx, "u1", cfg)
    topics.clear()

    ov = UnitManualRiskOverride("paused", D("0.40"), DAY1, True, T1, "人工暂停")
    with uow.write() as tx:
        store.save_unit_risk_override(tx, "u1", ov)
    assert topics == [("account",)]
    topics.clear()

    with uow.read() as tx:
        assert store.list_unit_risk_overrides(tx, ("u1",)) == {"u1": ov}

    con = _constraint(workflow_id="wf-a", entry_id="entry-a", mode="reduce_only", cap=D("0.60"), validity="trading_day")
    with uow.write() as tx:
        store.save_unit_risk_constraint(tx, con)
    assert topics == [("account",)]
    topics.clear()

    with uow.read() as tx:
        assert store.list_unit_risk_constraints(tx, ("u1",)) == {"u1": (con,)}

    with uow.write() as tx:
        store.prune_expired_unit_risk_state(tx, DAY2)
    assert topics == [("account",)]
    with uow.read() as tx:
        assert store.list_unit_risk_overrides(tx, ("u1",)) == {}
        assert store.list_unit_risk_constraints(tx, ("u1",)) == {}
    topics.clear()

    perm = _constraint(workflow_id="wf-b", entry_id="entry-b", mode="paused", cap=None, validity="permanent")
    with uow.write() as tx:
        store.save_unit_risk_constraint(tx, perm)
        store.prune_expired_unit_risk_state(tx, DAY2)
    with uow.read() as tx:
        assert store.list_unit_risk_constraints(tx, ("u1",)) == {"u1": (perm,)}

    topics.clear()
    with uow.write() as tx:
        deleted = store.delete_unit_risk_constraint(tx, "u1", "wf-b", "entry-b")
    assert deleted is True
    assert topics == [("account",)]
    with uow.read() as tx:
        assert store.list_unit_risk_constraints(tx, ("u1",)) == {}

    uow.close()


class _MutableEvidence(Evidence):
    def __init__(self, db: MemoryUnitOfWork, at: datetime) -> None:
        super().__init__(db)
        self.at = at

    def now(self) -> datetime:
        return self.at


def test_ledger_risk_override_config_validation_submission_and_cross_day() -> None:
    uow = MemoryUnitOfWork()
    facts = _MutableEvidence(uow, T1)
    ledger = WorkbenchLedger(uow, cast(MarketData, facts), facts)

    with pytest.raises(Rejected):
        ledger.create_unit(UnitConfig("越界上限", 2, None, D("1.10")), environment="simulated", initial_cash=D(10000))
    with pytest.raises(Rejected):
        ledger.create_unit(
            UnitConfig("默认超硬顶", 2, None, D("0.70"), "allow_all", D("0.80")),
            environment="simulated",
            initial_cash=D(10000),
        )

    sim = ledger.create_unit(
        UnitConfig("风控模拟", 3, None, D("0.80"), "reduce_only", D("0.50")),
        environment="simulated",
        initial_cash=D(10000),
    )
    assert sim.effective_trading_mode == "reduce_only"
    assert sim.effective_total_position_pct == D("0.50")

    buy_plan = replace(plan(sim.unit_id), cycle_id=sim.cycle_id, shares=100, generated_at=facts.at)
    with pytest.raises(Rejected) as exc, uow.write() as tx:
        ledger.reserve(tx, "buy-blocked", buy_plan, None)
    assert exc.value.problem.code == "blocked"

    opened = ledger.set_unit_risk_override(
        sim.unit_id,
        trading_mode="allow_all",
        total_position_pct=D("0.95"),
        locked_today=True,
        note="人工解锁",
    )
    assert opened.effective_trading_mode == "allow_all"
    assert opened.effective_total_position_pct == D("0.80")
    assert opened.manual_override is not None and opened.manual_override.locked_today is True

    with uow.write() as tx:
        ledger.reserve(tx, "buy-ok", buy_plan, None)
        ledger.apply_fill(
            tx,
            buy_plan,
            Fill("fill-1", "buy-ok", "", DAY1, 100, D(1000)),
            0,
            D(0),
        )

    facts.at = datetime(2026, 12, 25, 10, 0, tzinfo=BEIJING)
    with uow.read() as tx:
        next_day = ledger.get_unit(tx, sim.unit_id)
    assert next_day.manual_override is None
    assert next_day.effective_trading_mode == "reduce_only"
    assert next_day.effective_total_position_pct == D("0.50")

    sell_plan = replace(buy_plan, plan_id="sell-1", side="sell", shares=100, generated_at=facts.at)
    with uow.write() as tx:
        ledger.reserve(tx, "sell-ok", sell_plan, None)

    paused = ledger.reset_simulation(sim.unit_id, sim.cycle_id or "", D(5000))
    assert paused.effective_trading_mode == "paused"
    assert paused.manual_override is not None
    assert paused.manual_override.locked_today is True
    assert paused.manual_override.note == "模拟重置后暂停委托"

    cleared = ledger.clear_unit_risk_override(sim.unit_id)
    assert cleared.manual_override is None
    assert cleared.effective_trading_mode == "reduce_only"

    uow.close()


def test_compute_unit_risk_metrics_handles_missing_quotes_and_overweight() -> None:
    sec = Security("SH", "600000", "浦发银行")
    pos = (Position(PositionKey("u1", sec), 1000, 1000, 0, D("10.00")),)

    unit_full = Unit(
        "u1",
        UnitConfig("全仓", 2),
        False,
        D("5000.00"),
        D("1000.00"),
        1,
        (),
        effective_total_position_pct=D(1),
    )
    m_full_missing = compute_unit_risk_metrics(unit_full, pos, {}, fallback_reason="行情服务暂不可用")
    assert m_full_missing.market_value is None
    assert m_full_missing.total_assets is None
    assert m_full_missing.current_position_pct is None
    assert m_full_missing.position_with_open_orders_pct is None
    assert m_full_missing.overweight_pct is None
    assert m_full_missing.incrementable_budget == D("4000.00")
    assert m_full_missing.valuation_reason == "行情服务暂不可用"

    unit_capped = Unit(
        "u1",
        UnitConfig("控仓", 2, max_total_position_pct=D("0.50")),
        False,
        D("5000.00"),
        D("1000.00"),
        1,
        (),
        effective_total_position_pct=D("0.50"),
    )
    m_cap_missing = compute_unit_risk_metrics(unit_capped, pos, {}, fallback_reason="行情服务暂不可用")
    assert m_cap_missing.incrementable_budget is None
    assert m_cap_missing.valuation_reason == "行情服务暂不可用"

    m_under = compute_unit_risk_metrics(
        unit_capped,
        pos,
        {sec: D("3.00")},
    )
    assert m_under.market_value == D("3000.00")
    assert m_under.total_assets == D("8000.00")
    assert m_under.current_position_pct == D("0.375000")
    assert m_under.position_with_open_orders_pct == D("0.500000")
    assert m_under.incrementable_budget == D("0.00")
    assert m_under.overweight_pct == D(0)
    assert m_under.valuation_reason is None

    m_over = compute_unit_risk_metrics(
        unit_capped,
        pos,
        {sec: D("15.00")},
    )
    assert m_over.market_value == D("15000.00")
    assert m_over.total_assets == D("20000.00")
    assert m_over.current_position_pct == D("0.750000")
    assert m_over.position_with_open_orders_pct == D("0.800000")
    assert m_over.incrementable_budget == D("0.00")
    assert m_over.overweight_pct == D("0.250000")

    unit_room = Unit(
        "u1",
        UnitConfig("有余量", 2, max_total_position_pct=D("0.80")),
        False,
        D("10000.00"),
        D("1000.00"),
        1,
        (),
        effective_total_position_pct=D("0.80"),
    )
    m_room = compute_unit_risk_metrics(unit_room, pos, {sec: D("10.00")})
    assert m_room.market_value == D("10000.00")
    assert m_room.total_assets == D("20000.00")
    assert m_room.current_position_pct == D("0.500000")
    assert m_room.position_with_open_orders_pct == D("0.550000")
    assert m_room.incrementable_budget == D("5000.00")
    assert m_room.overweight_pct == D(0)


def test_http_unit_risk_api_valuation_persistence_and_cross_day(tmp_path: Path) -> None:
    scene = Scene(tmp_path)
    day = scene.clock.now().astimezone(BEIJING).date()
    scene.window.holdings = (position_fact("600001", "SH", 1000, 1000),)

    with scene.open(tmp_path) as s:
        created = s.call(
            "POST",
            "units",
            {
                "name": "HTTP风控单元",
                "environment": "live",
                "max_holdings": 4,
                "max_single_position_pct": "0.50",
                "max_total_position_pct": "0.80",
                "default_trading_mode": "reduce_only",
                "default_total_position_pct": "0.50",
            },
        )
        uid = created["unit_id"]
        assert "submission_paused" not in created
        assert created["effective_trading_mode"] == "reduce_only"
        assert D(created["effective_total_position_pct"]) == D("0.50")

        s.call("POST", "account/refresh")
        unassigned = s.call("GET", "account/unassigned")
        preview = s.call(
            "POST",
            "allocations",
            {
                "account_snapshot_id": unassigned["account_snapshot_id"],
                "unit_id": uid,
                "cash": "10000",
                "lots": [
                    {
                        "security": {"market": "SH", "code": "600001"},
                        "shares": 1000,
                        "amount": "10000",
                        "fee": "5",
                        "bought": (day - timedelta(days=1)).isoformat(),
                    }
                ],
            },
        )
        s.call("POST", f"allocations/{preview['allocation_id']}/confirm")

        snap = s.call("GET", f"units/{uid}")
        metrics = snap["risk_metrics"]
        assert D(metrics["market_value"]) == D("10000.00")
        assert D(metrics["total_assets"]) == D("20000.00")
        assert D(metrics["current_position_pct"]) == D("0.50")
        assert D(metrics["position_with_open_orders_pct"]) == D("0.50")
        assert D(metrics["incrementable_budget"]) == D("0.00")
        assert D(metrics["overweight_pct"]) == D(0)

        ledger = s.http.app.state.ledger
        with ledger.uow.read() as tx:
            rev_before = ledger.change_revisions_in_tx(tx)["account"]

        updated = s.call(
            "PUT",
            f"units/{uid}/risk",
            {
                "trading_mode": "allow_all",
                "total_position_pct": "0.95",
                "locked_today": True,
                "note": "盘中放开",
            },
        )
        assert updated["effective_trading_mode"] == "allow_all"
        assert D(updated["effective_total_position_pct"]) == D("0.80")
        assert updated["manual_override"]["locked_today"] is True
        assert D(updated["risk_metrics"]["incrementable_budget"]) == D("6000.00")

        with ledger.uow.read() as tx:
            rev_after = ledger.change_revisions_in_tx(tx)["account"]
        assert rev_after > rev_before

        assert s.http.post(f"units/{uid}/resume", json={"cycle_id": "any"}).status_code in (404, 405)

    with scene.open(tmp_path) as reopened:
        reloaded = reopened.call("GET", f"units/{uid}")
        assert reloaded["effective_trading_mode"] == "allow_all"
        assert D(reloaded["effective_total_position_pct"]) == D("0.80")
        assert reloaded["manual_override"]["locked_today"] is True

        ledger = reopened.http.app.state.ledger
        now = reopened.clock.now()
        constraint = UnitRiskConstraint(
            unit_id=uid,
            workflow_id="wf-risk",
            entry_id="entry-risk",
            trading_mode="paused",
            total_position_pct=D("0.30"),
            validity="trading_day",
            trading_date=now.astimezone(BEIJING).date(),
            run_id="run-1",
            updated_at=now,
            label="择时停手",
        )
        with ledger.uow.write() as tx:
            ledger.store.save_unit_risk_constraint(tx, constraint)

        still_locked = reopened.call("GET", f"units/{uid}")
        assert still_locked["effective_trading_mode"] == "allow_all"
        assert len(still_locked["risk_constraints"]) == 1

        unlocked = reopened.call("DELETE", f"units/{uid}/risk/override")
        assert unlocked["manual_override"] is None
        assert unlocked["effective_trading_mode"] == "paused"
        assert D(unlocked["effective_total_position_pct"]) == D("0.30")
        assert D(unlocked["risk_metrics"]["overweight_pct"]) == D("0.20")

        removed = reopened.call("DELETE", f"units/{uid}/risk/constraints/wf-risk/entry-risk")
        assert removed["risk_constraints"] == []
        assert removed["effective_trading_mode"] == "reduce_only"
        assert D(removed["effective_total_position_pct"]) == D("0.50")

        reopened.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "0.80", "locked_today": True, "note": "次日自动解冻"},
        )
        reopened.clock.at = reopened.clock.at + timedelta(days=1)
        next_day = reopened.call("GET", f"units/{uid}")
        assert next_day["manual_override"] is None
        assert next_day["effective_trading_mode"] == "reduce_only"
        assert D(next_day["effective_total_position_pct"]) == D("0.50")
