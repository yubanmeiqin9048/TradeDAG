from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from app.plugin_api import BookLevel, Problem, Quote, Security, SecurityFacts
from app.plugin_api.market import StopSignal
from contracts.common import BEIJING, Rejected
from contracts.execution import Fill
from contracts.ledger import UnitRiskConstraint
from tests.terminal_fake import position_fact
from tests.test_trading_journeys import OfflineMarketCapability, Scene


class _RiskMarket(OfflineMarketCapability):
    def __init__(
        self,
        clock,
        *,
        prices: dict[str, Decimal] | None = None,
        missing: set[str] | None = None,
    ) -> None:
        super().__init__(clock)
        self.prices = {} if prices is None else prices
        self.missing = set() if missing is None else missing

    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        if security.code in self.missing:
            self.calls.append(("quote", security))
            raise Rejected(Problem("missing_input", "行情缺失"))
        base = super().quote(security, deadline, stop=stop)
        px = self.prices.get(security.code, Decimal(10))
        asks = tuple(BookLevel(i, px, Decimal(10_000)) for i in range(1, 6))
        bids = tuple(BookLevel(i, px, Decimal(10_000)) for i in range(1, 6))
        return replace(
            base,
            last=px,
            open=px,
            previous_close=px,
            change_pct=Decimal(0),
            upper_limit=px * 2,
            lower_limit=Decimal("0.01"),
            asks=asks,
            bids=bids,
            amount=px * Decimal(100_000),
        )

    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ) -> SecurityFacts:
        base = super().facts(security, deadline, financial=financial, stop=stop)
        return replace(base, suspended=False)


class _RiskScene(Scene):
    def __init__(self, root: Path, *, prices: dict[str, Decimal] | None = None) -> None:
        self._prices = prices or {}
        self.missing: set[str] = set()
        self.market_cap: _RiskMarket | None = None
        super().__init__(root)

    def _create_market_capability(self) -> OfflineMarketCapability:
        self.market_cap = _RiskMarket(self.clock, prices=self._prices, missing=self.missing)
        return self.market_cap


def _zero_fee_sim_unit(
    s,
    name: str,
    cash: str,
    *,
    max_holdings: int = 10,
    max_total_position_pct: str = "1",
    default_trading_mode: str = "allow_all",
    default_total_position_pct: str | None = None,
) -> str:
    payload: dict[str, object] = {
        "environment": "simulated",
        "name": name,
        "max_holdings": max_holdings,
        "initial_cash": cash,
        "max_total_position_pct": max_total_position_pct,
        "default_trading_mode": default_trading_mode,
    }
    if default_total_position_pct is not None:
        payload["default_total_position_pct"] = default_total_position_pct
    uid = s.call("POST", "units", payload)["unit_id"]
    s.call(
        "PUT",
        f"units/{uid}/fee-rule",
        {
            "commission_rate": "0",
            "minimum_commission": "0",
            "transfer_fee_rate": "0",
            "stamp_tax_rate": "0",
        },
    )
    return uid


def _buy_graph(unit_id: str, code: str, amount: float, *, confirmation: str = "manual"):
    nodes = {
        "sec": {"kind": "securities", "securities": [{"market": "SZ", "code": code}]},
        "buy": {
            "kind": "trade",
            "action": "buy",
            "unit_scope": "fixed",
            "unit_ids": [unit_id],
            "sizing": {"mode": "fixed_amount", "value": {"kind": "constant", "value": amount, "unit": "yuan"}},
            "rule": {"priority": 0, "confirmation": confirmation, "pricing": {"mode": "fixed", "price": "10"}},
        },
    }
    return nodes, [("sec", "buy")], {"entry": ["sec"]}


def _sell_graph(unit_id: str, code: str, shares: float):
    nodes = {
        "sec": {"kind": "securities", "securities": [{"market": "SZ", "code": code}]},
        "sell": {
            "kind": "trade",
            "action": "sell",
            "unit_scope": "fixed",
            "unit_ids": [unit_id],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}},
            "rule": {"priority": 0, "confirmation": "manual", "pricing": {"mode": "fixed", "price": "10"}},
        },
    }
    return nodes, [("sec", "sell")], {"entry": ["sec"]}


def _plan_for_run(s, run_id: str) -> dict:
    (batch,) = s.call("GET", f"batches?run_id={run_id}")["items"]
    (plan,) = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
    return plan


def _graph(s, spec: tuple[dict, list, dict]) -> tuple[str, str]:
    nodes, edges, entries = spec
    return s.graph(nodes, edges, entries=entries)


def _seed_sim_holding(s, uid: str, cycle_id: str, code: str, shares: int) -> None:
    amount = Decimal(shares * 10)
    s.call("POST", f"units/{uid}/adjustments", {"cycle_id": cycle_id, "amount": str(amount)})
    wid, rev = _graph(s, _buy_graph(uid, code, float(amount)))
    plan_json = _plan_for_run(s, s.run(wid, rev))
    order_json = s.call("POST", f"plans/{plan_json['plan_id']}/confirm")
    ledger = s.http.app.state.ledger
    execution = s.http.app.state.execution
    yesterday = s.http.app.state.clock.now().astimezone(BEIJING).date() - timedelta(days=1)
    with ledger.uow.write() as tx:
        plan_obj = execution.store.get_plan(tx, plan_json["plan_id"])
        order_obj = execution.store.get_order(tx, order_json["order_id"])
        fill = Fill(uuid4().hex, order_obj.order_id, order_obj.order_id, yesterday, shares, amount)
        ledger.apply_fill(tx, plan_obj, fill, 0, Decimal(0))
        ledger.release_remainder(tx, order_obj.order_id)
        execution.store.save_order(
            tx,
            replace(
                order_obj,
                termination="filled",
                reconciliation="reconciled",
                filled_shares=shares,
                filled_amount=amount,
                remaining_shares=0,
                waiting_reason=None,
            ),
        )


def test_http_risk_mode_tightening_invalidates_unsent_plans_preserves_sells_and_inflight_orders(tmp_path: Path) -> None:
    scene = _RiskScene(tmp_path / "risk-invalidate")
    with scene.open() as s:
        uid = _zero_fee_sim_unit(s, "风控失效测试", "100000")
        cycle_id = s.call("GET", f"units/{uid}")["cycle_id"]
        _seed_sim_holding(s, uid, cycle_id, "000009", 500)

        wid_h, rev_h = _graph(s, _buy_graph(uid, "000001", 10000))
        plan_h = _plan_for_run(s, s.run(wid_h, rev_h))
        inflight = s.call("POST", f"plans/{plan_h['plan_id']}/confirm")
        assert inflight["termination"] == "open"

        wid_b1, rev_b1 = _graph(s, _buy_graph(uid, "000002", 10000))
        buy_pending = _plan_for_run(s, s.run(wid_b1, rev_b1))
        wid_s1, rev_s1 = _graph(s, _sell_graph(uid, "000009", 200))
        sell_pending = _plan_for_run(s, s.run(wid_s1, rev_s1))

        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "0.50", "locked_today": True},
        )
        assert s.call("GET", f"plans/{buy_pending['plan_id']}")["status"] == "pending"
        assert s.call("GET", f"plans/{sell_pending['plan_id']}")["status"] == "pending"

        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "reduce_only", "total_position_pct": "0.50", "locked_today": True},
        )
        inv_buy = s.call("GET", f"plans/{buy_pending['plan_id']}")
        assert inv_buy["status"] == "invalid"
        assert "只减不增" in inv_buy["reason"]
        assert s.call("GET", f"plans/{sell_pending['plan_id']}")["status"] == "pending"
        assert s.call("GET", f"orders/{inflight['order_id']}")["termination"] == "open"

        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "paused", "total_position_pct": "0.50", "locked_today": True},
        )
        inv_sell = s.call("GET", f"plans/{sell_pending['plan_id']}")
        assert inv_sell["status"] == "invalid"
        assert "暂停委托" in inv_sell["reason"]
        assert s.call("GET", f"orders/{inflight['order_id']}")["termination"] == "open"


def test_http_cap_lowering_missing_valuation_and_full_cap_skip_holding_quote(tmp_path: Path) -> None:
    scene = _RiskScene(tmp_path / "risk-recheck")
    with scene.open() as s:
        uid = _zero_fee_sim_unit(s, "复核单元", "100000")
        cycle_id = s.call("GET", f"units/{uid}")["cycle_id"]
        _seed_sim_holding(s, uid, cycle_id, "000009", 2000)

        wid_full, rev_full = _graph(s, _buy_graph(uid, "000001", 10000))
        plan_full = _plan_for_run(s, s.run(wid_full, rev_full))
        assert scene.market_cap is not None
        scene.market_cap.calls.clear()
        scene.missing.add("000009")
        scene.clock.at += timedelta(seconds=6)
        confirmed_full = s.call("POST", f"plans/{plan_full['plan_id']}/confirm")
        assert confirmed_full["termination"] == "open"
        assert not any(
            kind == "quote" and isinstance(sec, Security) and sec.code == "000009"
            for kind, sec in scene.market_cap.calls
        )

        wid_b1, rev_b1 = _graph(s, _buy_graph(uid, "000002", 40000))
        plan_cap = _plan_for_run(s, s.run(wid_b1, rev_b1))
        wid_b2, rev_b2 = _graph(s, _buy_graph(uid, "000003", 10000))
        plan_mv = _plan_for_run(s, s.run(wid_b2, rev_b2))

        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "0.50", "locked_today": True},
        )
        assert s.call("GET", f"plans/{plan_mv['plan_id']}")["status"] == "pending"
        scene.clock.at += timedelta(seconds=6)
        resp_mv = s.http.post(f"plans/{plan_mv['plan_id']}/confirm")
        assert resp_mv.status_code >= 400
        assert "缺少有效估值" in resp_mv.json()["message"]
        assert s.call("GET", f"plans/{plan_mv['plan_id']}")["status"] == "invalid"

        scene.missing.clear()
        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "0.40", "locked_today": True},
        )
        resp_cap = s.http.post(f"plans/{plan_cap['plan_id']}/confirm")
        assert resp_cap.status_code >= 400
        assert resp_cap.json()["code"] == "blocked"
        assert "总仓位上限" in resp_cap.json()["message"]
        assert s.call("GET", f"plans/{plan_cap['plan_id']}")["status"] == "invalid"


def test_http_concurrent_confirmations_do_not_breach_total_position_cap(tmp_path: Path) -> None:
    scene = _RiskScene(tmp_path / "risk-concurrency")
    with scene.open() as s:
        uid = _zero_fee_sim_unit(s, "并发控仓", "100000")
        cycle_id = s.call("GET", f"units/{uid}")["cycle_id"]
        _seed_sim_holding(s, uid, cycle_id, "000009", 2000)

        wid1, rev1 = _graph(s, _buy_graph(uid, "000001", 30000))
        plan1 = _plan_for_run(s, s.run(wid1, rev1))
        wid2, rev2 = _graph(s, _buy_graph(uid, "000002", 30000))
        plan2 = _plan_for_run(s, s.run(wid2, rev2))

        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "0.50", "locked_today": True},
        )

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(lambda: s.http.post(f"plans/{plan1['plan_id']}/confirm"))
            f2 = pool.submit(lambda: s.http.post(f"plans/{plan2['plan_id']}/confirm"))
            r1, r2 = f1.result(), f2.result()

        statuses = sorted([r1.status_code, r2.status_code])
        assert statuses[0] == 200
        assert statuses[1] >= 400
        failed = r1 if r1.status_code >= 400 else r2
        assert failed.json()["code"] == "blocked"
        assert "总仓位上限" in failed.json()["message"]

        unit = s.call("GET", f"units/{uid}")
        assert Decimal(unit["reserved_cash"]) == Decimal("30000.00")


def test_http_live_permit_send_checks_cap_after_staging_excluding_own_reservation(tmp_path: Path) -> None:
    scene = _RiskScene(tmp_path / "risk-permit-send")
    scene.window.available_cash = Decimal(100000)
    scene.window.holdings = (position_fact("000009", "SZ", 2000, 2000),)
    with scene.open() as s:
        s.call(
            "PUT",
            "account/fee-rule",
            {"commission_rate": "0", "minimum_commission": "0", "transfer_fee_rate": "0", "stamp_tax_rate": "0"},
        )
        uid = s.call(
            "POST",
            "units",
            {"environment": "live", "name": "实盘控仓", "max_holdings": 5, "max_total_position_pct": "0.80"},
        )["unit_id"]
        account = s.call("POST", "account/refresh")["snapshot"]
        day_prev = (scene.clock.now().astimezone(BEIJING).date() - timedelta(days=1)).isoformat()
        aid = s.call(
            "POST",
            "allocations",
            {
                "unit_id": uid,
                "cash": 100000,
                "account_snapshot_id": account["account_snapshot_id"],
                "lots": [
                    {
                        "security": {"market": "SZ", "code": "000009"},
                        "shares": 2000,
                        "amount": 20000,
                        "fee": 0,
                        "bought": day_prev,
                    }
                ],
            },
        )["allocation_id"]
        s.call("POST", f"allocations/{aid}/confirm")

        wid, rev = _graph(s, _buy_graph(uid, "000001", 30000))
        plan_json = _plan_for_run(s, s.run(wid, rev))
        execution = s.http.app.state.execution
        ledger = s.http.app.state.ledger
        attempt = execution.attempt_stage_plan(plan_json["plan_id"], allow_refresh=False)
        assert attempt.staged is True
        order, plan_obj = attempt.order, attempt.plan

        execution.permit_send(order.order_id, plan_obj)

        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "0.40", "locked_today": True},
        )
        try:
            execution.permit_send(order.order_id, plan_obj)
            raise AssertionError("lowered cap must reject permit_send")
        except Rejected as exc:
            assert exc.problem.code == "blocked"
            assert "总仓位上限" in exc.problem.message
        assert not scene.window.commands
        with ledger.uow.read() as tx:
            assert ledger.store.list_active_unit_reservations(tx, (uid,))


def test_http_edit_config_clear_override_and_clear_constraint_invalidate_unsent_plans(tmp_path: Path) -> None:
    scene = _RiskScene(tmp_path / "risk-transitions")
    with scene.open() as s:
        uid = _zero_fee_sim_unit(s, "状态切换", "100000")
        cycle_id = s.call("GET", f"units/{uid}")["cycle_id"]
        _seed_sim_holding(s, uid, cycle_id, "000009", 500)

        wid_b, rev_b = _graph(s, _buy_graph(uid, "000002", 10000))
        buy_plan = _plan_for_run(s, s.run(wid_b, rev_b))
        wid_s, rev_s = _graph(s, _sell_graph(uid, "000009", 200))
        sell_plan = _plan_for_run(s, s.run(wid_s, rev_s))

        now = scene.clock.now()
        ledger = s.http.app.state.ledger
        with ledger.uow.write() as tx:
            ledger.store.save_unit_risk_constraint(
                tx,
                UnitRiskConstraint(
                    unit_id=uid,
                    workflow_id="wf-r",
                    entry_id="e-r",
                    trading_mode="reduce_only",
                    total_position_pct=None,
                    validity="trading_day",
                    trading_date=now.astimezone(BEIJING).date(),
                    run_id="run-r",
                    updated_at=now,
                    label="只减不增约束",
                ),
            )
        s.call(
            "PUT",
            f"units/{uid}/risk",
            {"trading_mode": "allow_all", "total_position_pct": "1", "locked_today": True},
        )
        s.call(
            "PUT",
            f"units/{uid}",
            {
                "name": "状态切换",
                "max_holdings": 10,
                "max_total_position_pct": "1",
                "default_trading_mode": "paused",
            },
        )
        assert s.call("GET", f"plans/{buy_plan['plan_id']}")["status"] == "pending"
        assert s.call("GET", f"plans/{sell_plan['plan_id']}")["status"] == "pending"

        s.call("DELETE", f"units/{uid}/risk/override")
        assert s.call("GET", f"plans/{buy_plan['plan_id']}")["status"] == "invalid"
        assert s.call("GET", f"plans/{sell_plan['plan_id']}")["status"] == "pending"

        s.call("DELETE", f"units/{uid}/risk/constraints/wf-r/e-r")
        assert s.call("GET", f"plans/{sell_plan['plan_id']}")["status"] == "invalid"
