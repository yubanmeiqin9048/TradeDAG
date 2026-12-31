from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

import pytest

from tests.unit.test_execution import Scene
from tradedag.formula.models import ConstantValue
from tradedag.kernel.types import PositionKey, Rejected, Security
from tradedag.trading.models import AccountHolding, Batch, Intent, Position, UnitConfig
from tradedag.workflow.models import Pricing, TradeAction, TradeRule, TradeSizing


def _intent(
    scene: Scene,
    code: str,
    node: str,
    *,
    unit_id: str = "u",
    action: TradeAction = "buy",
    sizing: TradeSizing | None = None,
    rule: TradeRule | None = None,
    priority: int = 0,
    environment: str = "live",
    sequence: int = 0,
) -> Intent:
    if sizing is None:
        if action == "buy":
            sizing = TradeSizing("fixed_shares", ConstantValue(float(200), "shares"))
        elif action == "sell":
            sizing = TradeSizing("all")
        else:
            sizing = TradeSizing("target_shares", ConstantValue(float(200), "shares"))
    resolved_rule = rule if rule is not None else TradeRule(priority, Pricing("counterparty", 1))
    return Intent(
        f"{node}-{unit_id}-{code}",
        f"res-{node}",
        node,
        sequence,
        PositionKey(unit_id, Security("SH", code)),
        action,
        sizing,
        resolved_rule,
        scene.clock.at + timedelta(minutes=3),
        environment="simulated" if environment == "simulated" else "live",
    )


def _multi_units(scene: Scene, monkeypatch: pytest.MonkeyPatch, *configs: tuple[str, str, int, D | None]) -> None:
    base = scene.books.units

    def units(tx, ids):
        (one,) = base(tx, ())
        result = []
        for uid, env, max_holdings, max_pct in configs:
            result.append(
                replace(
                    one,
                    unit_id=uid,
                    environment=env,
                    cycle_id=f"cycle-{uid}" if env == "simulated" else None,
                    config=UnitConfig(uid, max_holdings, max_pct),
                )
            )
        return tuple(u for u in result if not ids or u.unit_id in ids)

    monkeypatch.setattr(scene.books, "units", units)


def test_buy_increment_vs_rebalance_target_across_two_rounds() -> None:
    scene = Scene()
    pos = PositionKey("u", Security("SH", "600001"))
    scene.books.holdings = (Position(pos, 1000, 1000, 0, D(10)),)

    buy_plan = scene.execution.plan_batch(
        Batch(
            "b-buy-1",
            "w",
            "r1",
            (
                _intent(
                    scene,
                    "600001",
                    "n_buy",
                    action="buy",
                    sizing=TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
                ),
            ),
        )
    )[0]
    assert (
        buy_plan.action,
        buy_plan.side,
        buy_plan.current_shares,
        buy_plan.target_shares,
        buy_plan.delta_shares,
        buy_plan.shares,
    ) == (
        "buy",
        "buy",
        1000,
        1200,
        200,
        200,
    )
    scene.execution.cancel_plan(buy_plan.plan_id)

    reb_plan = scene.execution.plan_batch(
        Batch(
            "b-reb-1",
            "w",
            "r2",
            (
                _intent(
                    scene,
                    "600001",
                    "n_reb",
                    action="rebalance",
                    sizing=TradeSizing("target_shares", ConstantValue(float(1200), "shares")),
                ),
            ),
        )
    )[0]
    assert (
        reb_plan.action,
        reb_plan.side,
        reb_plan.current_shares,
        reb_plan.target_shares,
        reb_plan.delta_shares,
        reb_plan.shares,
    ) == (
        "rebalance",
        "buy",
        1000,
        1200,
        200,
        200,
    )
    scene.execution.cancel_plan(reb_plan.plan_id)

    scene.books.holdings = (Position(pos, 1200, 1000, 200, D(10)),)
    buy_round2 = scene.execution.plan_batch(
        Batch(
            "b-buy-2",
            "w",
            "r3",
            (
                _intent(
                    scene,
                    "600001",
                    "n_buy",
                    action="buy",
                    sizing=TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
                ),
            ),
        )
    )[0]
    assert (buy_round2.current_shares, buy_round2.target_shares, buy_round2.delta_shares, buy_round2.shares) == (
        1200,
        1400,
        200,
        200,
    )
    scene.execution.cancel_plan(buy_round2.plan_id)

    reb_round2 = scene.execution.plan_batch(
        Batch(
            "b-reb-2",
            "w",
            "r4",
            (
                _intent(
                    scene,
                    "600001",
                    "n_reb",
                    action="rebalance",
                    sizing=TradeSizing("target_shares", ConstantValue(float(1200), "shares")),
                ),
            ),
        )
    )
    assert reb_round2 == ()
    with scene.db.read() as tx:
        (skip,) = scene.execution.batch_skips_in_tx(tx, "b-reb-2")
    assert "1200" in skip.reason and "无需交易" in skip.reason


def test_addon_buy_allowed_when_max_holdings_full_and_new_stock_blocked() -> None:
    scene = Scene()
    scene.books.config = UnitConfig("单槽单元", max_holdings=1)
    held = PositionKey("u", Security("SH", "600001"))
    scene.books.holdings = (Position(held, 500, 500, 0, D(10)),)

    addon = _intent(
        scene,
        "600001",
        "n_buy",
        action="buy",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
        sequence=1,
    )
    fresh = _intent(
        scene,
        "600002",
        "n_buy",
        action="buy",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
        sequence=2,
    )
    (plan,) = scene.execution.plan_batch(Batch("b-addon", "w", "r1", (addon, fresh)))
    assert (plan.position.security.code, plan.current_shares, plan.target_shares, plan.shares) == (
        "600001",
        500,
        700,
        200,
    )
    with scene.db.read() as tx:
        (skip,) = scene.execution.batch_skips_in_tx(tx, "b-addon")
    assert skip.intent_id == fresh.intent_id and "名额" in skip.reason


def test_partial_sell_t_plus_1_and_shortage_policy() -> None:
    scene = Scene()
    pos = PositionKey("u", Security("SH", "600001"))
    scene.books.holdings = (Position(pos, 500, 250, 250, D(10)),)

    best_effort = _intent(
        scene,
        "600001",
        "n_sell",
        action="sell",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(300), "shares")),
        rule=TradeRule(0, Pricing("counterparty", 1), shortage_policy="best_effort"),
    )
    (plan,) = scene.execution.plan_batch(Batch("b-sell-be", "w", "r1", (best_effort,)))
    assert (plan.action, plan.side, plan.current_shares, plan.target_shares, plan.delta_shares, plan.shares) == (
        "sell",
        "sell",
        500,
        200,
        -300,
        200,
    )
    scene.execution.cancel_plan(plan.plan_id)

    skip_intent = _intent(
        scene,
        "600001",
        "n_sell",
        action="sell",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(300), "shares")),
        rule=TradeRule(0, Pricing("counterparty", 1), shortage_policy="skip"),
    )
    assert scene.execution.plan_batch(Batch("b-sell-skip", "w", "r2", (skip_intent,))) == ()
    with scene.db.read() as tx:
        (skip,) = scene.execution.batch_skips_in_tx(tx, "b-sell-skip")
    assert "不足" in skip.reason


def test_same_unit_merge_identical_target_across_buy_and_rebalance() -> None:
    scene = Scene()
    pos = PositionKey("u", Security("SH", "600001"))
    scene.books.holdings = (Position(pos, 1000, 1000, 0, D(10)),)
    rule = TradeRule(0, Pricing("counterparty", 1), "manual")
    buy_i = _intent(
        scene,
        "600001",
        "node_buy",
        action="buy",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
        rule=rule,
    )
    reb_i = _intent(
        scene,
        "600001",
        "node_reb",
        action="rebalance",
        sizing=TradeSizing("target_shares", ConstantValue(float(1200), "shares")),
        rule=rule,
    )
    (plan,) = scene.execution.plan_batch(Batch("b-merge", "w", "r1", (buy_i, reb_i)))
    assert set(plan.intent_ids) == {buy_i.intent_id, reb_i.intent_id}
    assert set(plan.source_node_ids) == {"node_buy", "node_reb"}
    assert set(plan.source_actions) == {"buy", "rebalance"}
    assert (plan.target_shares, plan.delta_shares, plan.shares) == (1200, 200, 200)


def test_same_unit_priority_wins_and_tie_skips_with_sources() -> None:
    scene = Scene()
    pos = PositionKey("u", Security("SH", "600001"))
    scene.books.holdings = (Position(pos, 1000, 1000, 0, D(10)),)

    hi = _intent(
        scene,
        "600001",
        "node_hi",
        action="buy",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
        priority=0,
    )
    lo = _intent(
        scene,
        "600001",
        "node_lo",
        action="buy",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(400), "shares")),
        priority=1,
    )
    (plan,) = scene.execution.plan_batch(Batch("b-prio", "w", "r1", (lo, hi)))
    assert (plan.main_node_id, plan.intent_ids, plan.target_shares, plan.shares) == (
        "node_hi",
        (hi.intent_id,),
        1200,
        200,
    )
    with scene.db.read() as tx:
        (skip,) = scene.execution.batch_skips_in_tx(tx, "b-prio")
    assert skip.intent_id == lo.intent_id and "node_hi" in skip.conflicting_node_ids
    scene.execution.cancel_plan(plan.plan_id)

    tie_a = _intent(
        scene,
        "600001",
        "node_a",
        action="buy",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(200), "shares")),
        priority=0,
    )
    tie_b = _intent(
        scene,
        "600001",
        "node_b",
        action="buy",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(400), "shares")),
        priority=0,
    )
    assert scene.execution.plan_batch(Batch("b-tie", "w", "r2", (tie_a, tie_b))) == ()
    with scene.db.read() as tx:
        skips = scene.execution.batch_skips_in_tx(tx, "b-tie")
    assert len(skips) == 2
    assert all("node_a" in s.reason and "node_b" in s.reason for s in skips)
    assert all(set(s.conflicting_node_ids) == {"node_a", "node_b"} for s in skips)


def test_cross_unit_live_symmetric_priority_and_unexecutable_exclusion(monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene()
    _multi_units(
        scene, monkeypatch, ("live_a", "live", 3, None), ("live_b", "live", 3, None), ("live_c", "live", 3, None)
    )
    pos_b = PositionKey("live_b", Security("SH", "600001"))
    scene.books.holdings = (Position(pos_b, 500, 500, 0, D(10)),)
    scene.terminal.snapshot = replace(scene.terminal.snapshot, holdings=(AccountHolding(pos_b.security, 500, 500),))

    buy_eq = _intent(scene, "600001", "n_buy", unit_id="live_a", action="buy", priority=0)
    sell_eq = _intent(scene, "600001", "n_sell", unit_id="live_b", action="sell", priority=0)
    assert scene.execution.plan_batch(Batch("b-live-tie", "w", "r1", (buy_eq, sell_eq))) == ()
    with scene.db.read() as tx:
        skips = scene.execution.batch_skips_in_tx(tx, "b-live-tie")
    assert len(skips) == 2 and all(set(s.conflicting_node_ids) == {"n_buy", "n_sell"} for s in skips)

    buy_hi = _intent(scene, "600001", "n_buy_hi", unit_id="live_a", action="buy", priority=0)
    buy_lo = _intent(scene, "600001", "n_buy_lo", unit_id="live_c", action="buy", priority=2)
    sell_mid = _intent(scene, "600001", "n_sell_mid", unit_id="live_b", action="sell", priority=1)
    plans = scene.execution.plan_batch(Batch("b-live-buy-wins", "w", "r2", (buy_hi, buy_lo, sell_mid)))
    assert {(p.position.unit_id, p.side) for p in plans} == {("live_a", "buy"), ("live_c", "buy")}
    for p in plans:
        scene.execution.cancel_plan(p.plan_id)

    scene.books.holdings = (Position(pos_b, 500, 0, 500, D(10)),)
    (buy_unblocked,) = scene.execution.plan_batch(Batch("b-live-unexec", "w", "r3", (buy_eq, sell_eq)))
    assert (buy_unblocked.position.unit_id, buy_unblocked.side, buy_unblocked.shares) == ("live_a", "buy", 200)


def test_simulated_units_independent_from_live_and_each_other(monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene()
    _multi_units(
        scene,
        monkeypatch,
        ("live_u", "live", 3, None),
        ("sim_1", "simulated", 3, None),
        ("sim_2", "simulated", 3, None),
    )
    pos_sim1 = PositionKey("sim_1", Security("SH", "600001"))
    scene.books.holdings = (Position(pos_sim1, 300, 300, 0, D(10)),)

    live_buy = _intent(scene, "600001", "n_live_buy", unit_id="live_u", action="buy", priority=0, environment="live")
    sim1_sell = _intent(
        scene, "600001", "n_sim1_sell", unit_id="sim_1", action="sell", priority=0, environment="simulated"
    )
    sim2_buy = _intent(
        scene, "600001", "n_sim2_buy", unit_id="sim_2", action="buy", priority=0, environment="simulated"
    )
    plans = scene.execution.plan_batch(Batch("b-mixed", "w", "r1", (live_buy, sim1_sell, sim2_buy)))
    assert {(p.position.unit_id, p.side, p.shares) for p in plans} == {
        ("live_u", "buy", 200),
        ("sim_1", "sell", 300),
        ("sim_2", "buy", 200),
    }


def test_single_position_pct_caps_proactive_buy(monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene()
    _multi_units(scene, monkeypatch, ("u", "live", 3, D("0.10")))
    scene.books.cash = D(100_000)
    pos = PositionKey("u", Security("SH", "600001"))
    scene.books.holdings = (Position(pos, 500, 500, 0, D(10)),)

    buy_i = _intent(
        scene,
        "600001",
        "n_buy",
        unit_id="u",
        action="buy",
        sizing=TradeSizing("fixed_shares", ConstantValue(float(1000), "shares")),
    )
    (plan,) = scene.execution.plan_batch(Batch("b-cap", "w", "r1", (buy_i,)))
    assert plan.shares == 500


def test_unit_config_rejects_invalid_max_single_position_pct() -> None:
    from tradedag.trading.ledger.state import validate_unit_config

    validate_unit_config(UnitConfig("有效", 3, D("0.30")))
    validate_unit_config(UnitConfig("不限", 3, None))
    for bad in (D(0), D("-0.1"), D("1.01")):
        with pytest.raises(Rejected):
            validate_unit_config(UnitConfig("无效", 3, bad))


def test_http_addon_buy_rebalance_two_rounds_and_partial_sell_via_memory_terminal(tmp_path) -> None:
    from tests.support.scenes import Scene
    from tests.support.terminal_fake import fill_fact, order_fact, position_fact

    scene = Scene(tmp_path / "ticket-273-addon")
    scene.window.holdings = (position_fact("000001", "SZ", "1000", "1000"),)
    with scene.open() as s:
        s.call(
            "PUT",
            "account/fee-rule",
            {
                "commission_rate": "0.001",
                "minimum_commission": "5",
                "transfer_fee_rate": "0",
                "stamp_tax_rate": "0.001",
                "etf_commission_rate": "0.00025",
                "etf_minimum_commission": "5",
            },
        )
        live = s.call("POST", "units", {"environment": "live", "name": "实盘主仓", "max_holdings": 1})["unit_id"]
        snapshot = s.call("POST", "account/refresh")["snapshot"]
        preview = s.call(
            "POST",
            "allocations",
            {
                "account_snapshot_id": snapshot["account_snapshot_id"],
                "unit_id": live,
                "cash": 20000,
                "lots": [
                    {
                        "security": {"market": "SZ", "code": "000001"},
                        "shares": 1000,
                        "amount": 9500,
                        "fee": 5,
                        "bought": "2026-11-19",
                    }
                ],
            },
        )
        s.call("POST", f"allocations/{preview['allocation_id']}/confirm")

        rule = {
            "priority": 0,
            "confirmation": "manual",
            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
        }
        sec_node = {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]}
        buy_cfg = {
            "kind": "trade",
            "action": "buy",
            "unit_scope": "fixed",
            "unit_ids": [live],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200, "unit": "shares"}},
            "rule": rule,
        }
        reb_cfg = {
            "kind": "trade",
            "action": "rebalance",
            "unit_scope": "fixed",
            "unit_ids": [live],
            "sizing": {"mode": "target_shares", "value": {"kind": "constant", "value": 1200, "unit": "shares"}},
            "rule": rule,
        }
        wid_merge, rev_merge = s.graph(
            {"sec": sec_node, "node_buy": buy_cfg, "node_reb": reb_cfg},
            [("sec", "node_buy"), ("sec", "node_reb")],
            entries={"entry": ["sec"]},
        )
        rid1 = s.run(wid_merge, rev_merge)
        (batch1,) = s.call("GET", f"batches?run_id={rid1}")["items"]
        (plan1,) = s.call("GET", f"plans?batch_id={batch1['batch_id']}")["items"]
        assert (
            plan1["side"],
            plan1["current_shares"],
            plan1["target_shares"],
            plan1["delta_shares"],
            plan1["shares"],
        ) == ("buy", 1000, 1200, 200, 200)
        assert set(plan1["source_node_ids"]) == {"node_buy", "node_reb"}
        assert set(plan1["source_actions"]) == {"buy", "rebalance"}

        order1 = s.call("POST", f"plans/{plan1['plan_id']}/confirm")
        day_str = s.clock.now().strftime("%Y%m%d")
        contract1 = order1["external_order_id"]
        s.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "买入",
                contract1,
                day_str,
                quantity=200,
                filled=200,
                price=10,
                status="已成",
                cancelled=0,
                amount=2000,
            ),
        )
        s.window.fills = (
            fill_fact(
                "000001",
                "SZ",
                "买入",
                contract1,
                day_str,
                filled_day=day_str,
                identity="F-ADDON-1",
                quantity=200,
                amount=2000,
            ),
        )
        s.window.holdings = (position_fact("000001", "SZ", "1200", "1000"),)
        s.window.available_cash = D(77995)
        reconciled1 = s.call("POST", f"orders/{order1['order_id']}/query")
        assert reconciled1["termination"] == "filled" and reconciled1["filled_shares"] == 200

        wid_buy2, rev_buy2 = s.graph(
            {"sec": sec_node, "node_buy": buy_cfg}, [("sec", "node_buy")], entries={"entry": ["sec"]}
        )
        rid_buy2 = s.run(wid_buy2, rev_buy2)
        (b_buy2,) = s.call("GET", f"batches?run_id={rid_buy2}")["items"]
        (p_buy2,) = s.call("GET", f"plans?batch_id={b_buy2['batch_id']}")["items"]
        assert (p_buy2["current_shares"], p_buy2["target_shares"], p_buy2["delta_shares"], p_buy2["shares"]) == (
            1200,
            1400,
            200,
            200,
        )
        s.call("POST", f"plans/{p_buy2['plan_id']}/cancel")

        wid_reb2, rev_reb2 = s.graph(
            {"sec": sec_node, "node_reb": reb_cfg}, [("sec", "node_reb")], entries={"entry": ["sec"]}
        )
        rid_reb2 = s.run(wid_reb2, rev_reb2)
        (b_reb2,) = s.call("GET", f"batches?run_id={rid_reb2}")["items"]
        assert s.call("GET", f"plans?batch_id={b_reb2['batch_id']}")["items"] == []
        (skip_reb2,) = s.call("GET", f"batches/{b_reb2['batch_id']}/skips")["items"]
        assert "1200" in skip_reb2["reason"] and "无需交易" in skip_reb2["reason"]

        sell_cfg = {
            "kind": "trade",
            "action": "sell",
            "unit_scope": "fixed",
            "unit_ids": [live],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 300, "unit": "shares"}},
            "rule": rule,
        }
        wid_sell, rev_sell = s.graph(
            {"sec": sec_node, "node_sell": sell_cfg}, [("sec", "node_sell")], entries={"entry": ["sec"]}
        )
        rid_sell = s.run(wid_sell, rev_sell)
        (b_sell,) = s.call("GET", f"batches?run_id={rid_sell}")["items"]
        (p_sell,) = s.call("GET", f"plans?batch_id={b_sell['batch_id']}")["items"]
        assert (
            p_sell["action"],
            p_sell["side"],
            p_sell["current_shares"],
            p_sell["target_shares"],
            p_sell["delta_shares"],
            p_sell["shares"],
        ) == ("sell", "sell", 1200, 900, -300, 300)
        order_sell = s.call("POST", f"plans/{p_sell['plan_id']}/confirm")
        contract2 = order_sell["external_order_id"]
        s.window.orders += (
            order_fact(
                "000001",
                "SZ",
                "卖出",
                contract2,
                day_str,
                quantity=300,
                filled=300,
                price=10,
                status="已成",
                cancelled=0,
                amount=3000,
            ),
        )
        s.window.fills += (
            fill_fact(
                "000001",
                "SZ",
                "卖出",
                contract2,
                day_str,
                filled_day=day_str,
                identity="F-SELL-1",
                quantity=300,
                amount=3000,
            ),
        )
        s.window.holdings = (position_fact("000001", "SZ", "900", "700"),)
        reconciled2 = s.call("POST", f"orders/{order_sell['order_id']}/query")
        assert reconciled2["termination"] == "filled" and reconciled2["filled_shares"] == 300
        (pos_after,) = s.call("GET", f"positions?unit_id={live}")["items"]
        assert (pos_after["shares"], pos_after["sellable_shares"]) == (900, 700)


def test_http_mixed_live_sim_conflict_and_unexecutable_exclusion(tmp_path) -> None:
    from tests.support.scenes import Scene
    from tests.support.terminal_fake import position_fact

    scene = Scene(tmp_path / "ticket-273-mixed")
    scene.window.holdings = (
        position_fact("000001", "SZ", "500", "500"),
        position_fact("000002", "SZ", "500", "0"),
    )
    with scene.open() as s:
        live_buyer = s.setup_unit("实盘买方", 20000)
        live_seller = s.setup_unit(
            "实盘卖方",
            0,
            [
                {
                    "security": {"market": "SZ", "code": "000001"},
                    "shares": 500,
                    "amount": 4500,
                    "fee": 0,
                    "bought": "2026-11-19",
                },
                {
                    "security": {"market": "SZ", "code": "000002"},
                    "shares": 500,
                    "amount": 4500,
                    "fee": 0,
                    "bought": "2026-11-20",
                },
            ],
        )
        sim_buyer = s.call(
            "POST",
            "units",
            {"environment": "simulated", "name": "模拟买方", "max_holdings": 2, "initial_cash": "20000"},
        )["unit_id"]

        eq_rule = {
            "priority": 0,
            "confirmation": "manual",
            "pricing": {"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
        }
        sec_both = {
            "kind": "securities",
            "securities": [{"market": "SZ", "code": "000001"}, {"market": "SZ", "code": "000002"}],
        }
        buy_mixed = {
            "kind": "trade",
            "action": "buy",
            "unit_scope": "fixed",
            "unit_ids": [live_buyer, sim_buyer],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200, "unit": "shares"}},
            "rule": eq_rule,
        }
        sell_live = {
            "kind": "trade",
            "action": "sell",
            "unit_scope": "fixed",
            "unit_ids": [live_seller],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 200, "unit": "shares"}},
            "rule": eq_rule,
        }
        wid, rev = s.graph(
            {"sec": sec_both, "buy_mixed": buy_mixed, "sell_live": sell_live},
            [("sec", "buy_mixed"), ("sec", "sell_live")],
            entries={"entry": ["sec"]},
        )
        s.call("PUT", f"workflows/{wid}/entries/entry/authorization", {"environment": "simulated", "authorized": True})
        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        skips = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
        intents_by_id = {i["intent_id"]: i for i in batch["intents"]}

        planned_keys = {(p["position"]["unit_id"], p["position"]["security"]["code"], p["side"]) for p in plans}
        assert planned_keys == {
            (sim_buyer, "000001", "buy"),
            (sim_buyer, "000002", "buy"),
            (live_buyer, "000002", "buy"),
        }
        skipped_by_key = {
            (
                intents_by_id[sk["intent_id"]]["position"]["unit_id"],
                intents_by_id[sk["intent_id"]]["position"]["security"]["code"],
            ): sk
            for sk in skips
        }
        assert "冲突" in skipped_by_key[live_buyer, "000001"]["reason"]
        assert "冲突" in skipped_by_key[live_seller, "000001"]["reason"]
        assert set(skipped_by_key[live_buyer, "000001"]["conflicting_node_ids"]) == {"buy_mixed", "sell_live"}
        assert "无可卖股数" in skipped_by_key[live_seller, "000002"]["reason"]
