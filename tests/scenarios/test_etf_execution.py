from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from tradedag_sdk import BEIJING, BookLevel, Quote, Rejected, Security, SecurityFacts, Stamp

from tests.support.terminal_fake import fill_fact, order_fact, position_fact
from tradedag.formula.models import ConstantValue
from tradedag.kernel.rules import quantity_rule
from tradedag.trading.rules import price_at
from tradedag.workflow.models import Pricing, TradeRule

from ._helpers import AuctionScene, MatchingScene, securities_node, sell_node
from ._helpers import create_sim_unit as _create_sim_unit
from ._helpers import save_graph as _save_graph

SH_ETF = Security("SH", "510300")
STAR_ETF_588 = Security("SH", "588000")
STAR_ETF_589 = Security("SH", "589000")
SZ_ETF = Security("SZ", "159915")
STAR_STOCK = Security("SH", "688001")
MAIN_STOCK = Security("SZ", "000001")


def _buy_trade_node(
    unit_ids: list[str],
    *,
    shares: int,
    pricing: dict[str, object],
    confirmation: str = "manual",
    shortage_policy: str = "best_effort",
    opening_auction: bool = False,
    closing_auction: bool = False,
) -> dict[str, object]:
    return {
        "kind": "trade",
        "action": "buy",
        "unit_scope": "fixed",
        "unit_ids": unit_ids,
        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}},
        "rule": {
            "priority": 1,
            "pricing": pricing,
            "confirmation": confirmation,
            "shortage_policy": shortage_policy,
            "opening_auction": opening_auction,
            "closing_auction": closing_auction,
            "pre_submit": False,
        },
    }


def _run_and_get_plans(
    scene: MatchingScene, wid: str, rev: str, *, advance_clock: bool = True
) -> tuple[str, list[dict]]:
    rid = scene.run(wid, rev, advance_clock=advance_clock)
    batches = scene.call("GET", f"batches?run_id={rid}")["items"]
    if not batches:
        return rid, []
    plans = scene.call("GET", f"plans?batch_id={batches[0]['batch_id']}")["items"]
    return rid, plans


def _configure_etf_quote(
    scene: MatchingScene,
    security: Security,
    *,
    last: str = "1.234",
    lower: str = "1.111",
    upper: str = "1.359",
    bid: tuple[str, int] = ("1.234", 1000),
    ask: tuple[str, int] = ("1.235", 1000),
) -> None:
    scene.last_price[security] = Decimal(last)
    scene.lower_limit[security] = Decimal(lower)
    scene.upper_limit[security] = Decimal(upper)
    scene.bids[security] = (BookLevel(1, Decimal(bid[0]), Decimal(bid[1])),)
    scene.asks[security] = (BookLevel(1, Decimal(ask[0]), Decimal(ask[1])),)


def test_etf_quantity_rules_including_star_etf_and_odd_lot_sell_via_http(tmp_path: Path) -> None:
    assert quantity_rule(SH_ETF) == (100, 100, 1_000_000)
    assert quantity_rule(STAR_ETF_588) == (100, 100, 1_000_000)
    assert quantity_rule(STAR_ETF_589) == (100, 100, 1_000_000)
    assert quantity_rule(SZ_ETF) == (100, 100, 1_000_000)
    assert quantity_rule(STAR_STOCK) == (200, 1, 100_000)

    for unsupported in (Security("SH", "510301"), Security("SZ", "160101")):
        with pytest.raises(Rejected) as caught:
            quantity_rule(unsupported)
        assert caught.value.problem.code == "unsupported"

    scene = MatchingScene(tmp_path / "etf_qty_rules")
    _configure_etf_quote(scene, STAR_ETF_588, last="1.000", lower="0.800", upper="1.200", ask=("1.000", 1000))
    _configure_etf_quote(scene, STAR_ETF_589, last="1.000", lower="0.800", upper="1.200", ask=("1.000", 1000))
    scene.last_price[STAR_STOCK] = Decimal("10.00")
    scene.lower_limit[STAR_STOCK] = Decimal("8.00")
    scene.upper_limit[STAR_STOCK] = Decimal("12.00")
    scene.asks[STAR_STOCK] = (BookLevel(1, Decimal("10.00"), Decimal(1000)),)

    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "ETF 数量规则单元", initial_cash="5000000", max_holdings=5)
        uid = unit["unit_id"]

        wf = s.call("POST", "workflows", {"name": "科创ETF与科创股数量规则"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "s588": securities_node(STAR_ETF_588),
                "b588": _buy_trade_node(
                    [uid],
                    shares=150,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 1.0, "unit": "yuan"}},
                ),
                "s589": securities_node(STAR_ETF_589),
                "b589": _buy_trade_node(
                    [uid],
                    shares=1_000_000,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 1.0, "unit": "yuan"}},
                ),
                "s688": securities_node(STAR_STOCK),
                "b688": _buy_trade_node(
                    [uid],
                    shares=201,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                ),
            },
            [("s588", "b588"), ("s589", "b589"), ("s688", "b688")],
            {"entry": ["s588", "s589", "s688"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        _, plans = _run_and_get_plans(s, wid, rev)
        by_code = {p["position"]["security"]["code"]: p for p in plans}
        assert by_code["588000"]["shares"] == 100
        assert by_code["589000"]["shares"] == 1_000_000
        assert by_code["688001"]["shares"] == 201

        wf_over = s.call("POST", "workflows", {"name": "科创ETF超限与科创股不足200"})
        owid, orev = wf_over["workflow_id"], wf_over["revision_id"]
        saved_over = _save_graph(
            s,
            owid,
            orev,
            {
                "s589": securities_node(STAR_ETF_589),
                "b589_over": _buy_trade_node(
                    [uid],
                    shares=1_000_100,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 1.0, "unit": "yuan"}},
                ),
                "s688": securities_node(STAR_STOCK),
                "b688_under": _buy_trade_node(
                    [uid],
                    shares=150,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 10.0, "unit": "yuan"}},
                ),
            },
            [("s589", "b589_over"), ("s688", "b688_under")],
            {"entry": ["s589", "s688"]},
        )
        orev = saved_over["revision_id"]
        s.call("POST", f"workflows/{owid}/resume")
        s.call("POST", f"workflows/{owid}/entries/entry/resume")
        s.call("PUT", f"workflows/{owid}/authorization", {"environment": "simulated", "authorized": True})
        _, over_plans = _run_and_get_plans(s, owid, orev)
        assert over_plans == []

        oid = s.call("POST", f"plans/{by_code['588000']['plan_id']}/confirm")["order_id"]
        s.asks[STAR_ETF_588] = (BookLevel(1, Decimal("1.000"), Decimal(35)),)
        s.tick_market(STAR_ETF_588)
        assert s.call("GET", f"orders/{oid}")["filled_shares"] == 35
        s.call("POST", f"orders/{oid}/cancel")

    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    _configure_etf_quote(scene, STAR_ETF_588, last="1.005", lower="0.800", upper="1.200", bid=("1.005", 1000))
    with scene.open_sim(plugin_available=False) as s:
        wf_part = s.call("POST", "workflows", {"name": "零股部分卖出拒绝"})
        pwid, prev = wf_part["workflow_id"], wf_part["revision_id"]
        saved_part = _save_graph(
            s,
            pwid,
            prev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid]},
                "sell_part": {
                    "kind": "trade",
                    "action": "sell",
                    "unit_scope": "inherit",
                    "unit_ids": [],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 20, "unit": "shares"}},
                    "rule": {
                        "priority": 1,
                        "pricing": {"mode": "value", "value": {"kind": "constant", "value": 1.005, "unit": "yuan"}},
                        "confirmation": "manual",
                        "opening_auction": False,
                        "closing_auction": False,
                        "pre_submit": False,
                    },
                },
            },
            [("pos", "sell_part")],
            {"entry": ["pos"]},
        )
        prev = saved_part["revision_id"]
        s.call("POST", f"workflows/{pwid}/resume")
        s.call("POST", f"workflows/{pwid}/entries/entry/resume")
        s.call("PUT", f"workflows/{pwid}/authorization", {"environment": "simulated", "authorized": True})
        _, part_plans = _run_and_get_plans(s, pwid, prev)
        assert part_plans == []

        wf_all = s.call("POST", "workflows", {"name": "零股一次性清仓"})
        awid, arev = wf_all["workflow_id"], wf_all["revision_id"]
        saved_all = _save_graph(
            s,
            awid,
            arev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid]},
                "sell_all": sell_node(confirmation="manual", price="1.005"),
            },
            [("pos", "sell_all")],
            {"entry": ["pos"]},
        )
        arev = saved_all["revision_id"]
        s.call("POST", f"workflows/{awid}/resume")
        s.call("POST", f"workflows/{awid}/entries/entry/resume")
        s.call("PUT", f"workflows/{awid}/authorization", {"environment": "simulated", "authorized": True})
        _, all_plans = _run_and_get_plans(s, awid, arev)
        assert len(all_plans) == 1
        assert all_plans[0]["shares"] == 35
        assert Decimal(all_plans[0]["limit_price"]) == Decimal("1.005")


def test_etf_market_status_identity_and_st_exemption() -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    stamp = Stamp("s1", now, now, now.date(), "test")

    def make_quote(sec: Security, price: str) -> Quote:
        p = Decimal(price)
        return Quote(
            security=sec,
            stamp=stamp,
            last=p,
            open=p,
            previous_close=p,
            change_rate=Decimal(0),
            bids=(BookLevel(1, p, Decimal(1000)),),
            asks=(BookLevel(1, p, Decimal(1000)),),
            book_stamp=stamp,
            high=p,
            volume_shares=Decimal(10000),
            amount=p * Decimal(10000),
            low=p,
            problems=(),
        )

    etf_quote = make_quote(SH_ETF, "1.235")
    etf_rule = TradeRule(1, Pricing("value", value=ConstantValue(1.235, "yuan")), "auto")

    valid_etf_facts = SecurityFacts(
        security=SH_ETF,
        stamp=stamp,
        ordinary_a_share=False,
        st=None,
        suspended=False,
        exchange_traded_etf=True,
        upper_limit=Decimal("1.359"),
        lower_limit=Decimal("1.111"),
    )
    resolved = price_at(SH_ETF, etf_rule, etf_quote, valid_etf_facts, now)
    assert resolved.price == Decimal("1.235")

    with pytest.raises(Rejected) as mismatch_false:
        price_at(SH_ETF, etf_rule, etf_quote, replace(valid_etf_facts, exchange_traded_etf=False), now)
    assert mismatch_false.value.problem.code == "unsupported"

    with pytest.raises(Rejected) as mismatch_stock:
        price_at(
            SH_ETF,
            etf_rule,
            etf_quote,
            replace(valid_etf_facts, ordinary_a_share=True, exchange_traded_etf=None),
            now,
        )
    assert mismatch_stock.value.problem.code == "unsupported"

    with pytest.raises(Rejected) as missing_etf_kind:
        price_at(SH_ETF, etf_rule, etf_quote, replace(valid_etf_facts, exchange_traded_etf=None), now)
    assert missing_etf_kind.value.problem.code == "missing_input"

    with pytest.raises(Rejected) as suspended_etf:
        price_at(SH_ETF, etf_rule, etf_quote, replace(valid_etf_facts, suspended=True), now)
    assert suspended_etf.value.problem.code == "blocked"

    with pytest.raises(Rejected) as missing_suspended_etf:
        price_at(SH_ETF, etf_rule, etf_quote, replace(valid_etf_facts, suspended=None), now)
    assert missing_suspended_etf.value.problem.code == "missing_input"

    stock_quote = make_quote(MAIN_STOCK, "10.00")
    stock_rule = TradeRule(1, Pricing("value", value=ConstantValue(10.0, "yuan")), "auto")
    stock_facts = SecurityFacts(
        security=MAIN_STOCK,
        stamp=stamp,
        ordinary_a_share=True,
        st=None,
        suspended=False,
        exchange_traded_etf=False,
        upper_limit=Decimal("11.00"),
        lower_limit=Decimal("9.00"),
    )
    with pytest.raises(Rejected) as stock_missing_st:
        price_at(MAIN_STOCK, stock_rule, stock_quote, stock_facts, now)
    assert stock_missing_st.value.problem.code == "missing_input"

    with pytest.raises(Rejected) as stock_etf_mismatch:
        price_at(
            MAIN_STOCK,
            stock_rule,
            stock_quote,
            replace(stock_facts, ordinary_a_share=None, exchange_traded_etf=True, st=False),
            now,
        )
    assert stock_etf_mismatch.value.problem.code == "unsupported"

    bad_sec = Security("SH", "510301")
    with pytest.raises(Rejected) as unsupported_static:
        price_at(
            bad_sec,
            etf_rule,
            make_quote(bad_sec, "1.235"),
            replace(valid_etf_facts, security=bad_sec),
            now,
        )
    assert unsupported_static.value.problem.code == "unsupported"


def test_etf_and_stock_per_tick_pricing_offsets_and_bounds_via_http(tmp_path: Path) -> None:
    scene = MatchingScene(tmp_path / "etf_tick_pricing")
    _configure_etf_quote(scene, SZ_ETF, last="1.234", lower="1.111", upper="1.359")
    _configure_etf_quote(scene, SH_ETF, last="1.234", lower="1.111", upper="1.359")
    scene.last_price[MAIN_STOCK] = Decimal("10.00")
    scene.lower_limit[MAIN_STOCK] = Decimal("9.00")
    scene.upper_limit[MAIN_STOCK] = Decimal("11.00")

    with scene.open_sim(plugin_available=False) as s:
        u_amt = _create_sim_unit(s, "ETF 金额偏移单元", initial_cash="100000", max_holdings=3)
        u_pct = _create_sim_unit(s, "ETF 比例偏移单元", initial_cash="100000", max_holdings=3)
        u_bad = _create_sim_unit(s, "非法步长校验单元", initial_cash="100000", max_holdings=3)

        wf = s.call("POST", "workflows", {"name": "最小报价步长与偏移"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved = _save_graph(
            s,
            wid,
            rev,
            {
                "etf1": securities_node(SZ_ETF),
                "buy_amt": _buy_trade_node(
                    [u_amt["unit_id"]],
                    shares=100,
                    pricing={
                        "mode": "value",
                        "value": {"kind": "field", "namespace": "market", "field": "last"},
                        "offset_mode": "amount",
                        "offset_value": "0.0015",
                    },
                ),
                "buy_pct": _buy_trade_node(
                    [u_pct["unit_id"]],
                    shares=100,
                    pricing={
                        "mode": "value",
                        "value": {"kind": "field", "namespace": "market", "field": "last"},
                        "offset_mode": "ratio",
                        "offset_value": "0.015",
                    },
                ),
                "buy_bad_etf": _buy_trade_node(
                    [u_bad["unit_id"]],
                    shares=100,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 1.2355, "unit": "yuan"}},
                ),
                "stk": securities_node(MAIN_STOCK),
                "buy_stk_pct": _buy_trade_node(
                    [u_pct["unit_id"]],
                    shares=100,
                    pricing={
                        "mode": "value",
                        "value": {"kind": "field", "namespace": "market", "field": "last"},
                        "offset_mode": "ratio",
                        "offset_value": "0.0015",
                    },
                ),
                "buy_bad_stk": _buy_trade_node(
                    [u_bad["unit_id"]],
                    shares=100,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 10.005, "unit": "yuan"}},
                ),
            },
            [
                ("etf1", "buy_amt"),
                ("etf1", "buy_pct"),
                ("etf1", "buy_bad_etf"),
                ("stk", "buy_stk_pct"),
                ("stk", "buy_bad_stk"),
            ],
            {"entry": ["etf1", "stk"]},
        )
        rev = saved["revision_id"]
        s.call("POST", f"workflows/{wid}/resume")
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/authorization", {"environment": "simulated", "authorized": True})

        _, plans = _run_and_get_plans(s, wid, rev)
        by_key = {(p["position"]["unit_id"], p["position"]["security"]["code"]): p for p in plans}
        assert len(plans) == 3
        assert Decimal(by_key[(u_amt["unit_id"], "159915")]["limit_price"]) == Decimal("1.236")
        assert Decimal(by_key[(u_pct["unit_id"], "159915")]["limit_price"]) == Decimal("1.253")
        assert Decimal(by_key[(u_pct["unit_id"], "000001")]["limit_price"]) == Decimal("10.02")

        confirm_ok = s.call("POST", f"plans/{by_key[(u_amt['unit_id'], '159915')]['plan_id']}/confirm")
        assert confirm_ok["acceptance"] == "accepted"

        s.upper_limit[SZ_ETF] = Decimal("1.250")
        s.clear_market_facts_cache()
        s.advance(s.clock.now() + timedelta(seconds=6))
        resp = s.http.post(
            f"plans/{by_key[(u_pct['unit_id'], '159915')]['plan_id']}/confirm",
            headers={"Idempotency-Key": uuid4().hex},
        )
        assert resp.status_code == 422
        assert resp.json()["code"] == "invalid"

        s.upper_limit[SZ_ETF] = Decimal("1.3595")
        s.clear_market_facts_cache()
        s.advance(s.clock.now() + timedelta(seconds=6))
        _, bad_limit_plans = _run_and_get_plans(s, wid, rev)
        assert all(p["position"]["security"]["code"] != "159915" for p in bad_limit_plans)


def test_simulated_continuous_matching_quantizes_odd_lot_etf_fill_amount_to_cent(tmp_path: Path) -> None:
    zero_fee = {
        "commission_rate": "0",
        "minimum_commission": "0",
        "transfer_fee_rate": "0",
        "stamp_tax_rate": "0",
        "etf_commission_rate": "0",
        "etf_minimum_commission": "0",
    }
    scene = MatchingScene(tmp_path / "sim_cont_etf_cent")
    _configure_etf_quote(scene, SZ_ETF, last="1.235", lower="1.111", upper="1.359", ask=("1.236", 1000))

    with scene.open_sim(plugin_available=False) as s:
        unit = _create_sim_unit(s, "连续竞价零股单元", initial_cash="1000.00", max_holdings=2, fee_rule=zero_fee)
        uid = unit["unit_id"]

        wf_b = s.call("POST", "workflows", {"name": "买入ETF形成零股"})
        bwid, brev = wf_b["workflow_id"], wf_b["revision_id"]
        saved_b = _save_graph(
            s,
            bwid,
            brev,
            {
                "etf": securities_node(SZ_ETF),
                "buy": _buy_trade_node(
                    [uid],
                    shares=100,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 1.235, "unit": "yuan"}},
                ),
            },
            [("etf", "buy")],
            {"entry": ["etf"]},
        )
        brev = saved_b["revision_id"]
        s.call("POST", f"workflows/{bwid}/resume")
        s.call("POST", f"workflows/{bwid}/entries/entry/resume")
        s.call("PUT", f"workflows/{bwid}/authorization", {"environment": "simulated", "authorized": True})

        _, buy_plans = _run_and_get_plans(s, bwid, brev)
        buy_oid = s.call("POST", f"plans/{buy_plans[0]['plan_id']}/confirm")["order_id"]

        s.asks[SZ_ETF] = (BookLevel(1, Decimal("1.235"), Decimal(35)),)
        s.tick_market(SZ_ETF)
        buy_order = s.call("GET", f"orders/{buy_oid}")
        assert buy_order["filled_shares"] == 35
        assert Decimal(buy_order["filled_amount"]) == Decimal("43.23")
        buy_matches = s.call("GET", f"orders/{buy_oid}/matches")["items"]
        assert Decimal(buy_matches[-1]["filled_amount"]) == Decimal("43.23")
        assert Decimal(buy_matches[-1]["levels"][0]["amount"]) == Decimal("43.23")

        s.call("POST", f"orders/{buy_oid}/cancel")
        unit_after_buy = s.call("GET", f"units/{uid}")
        assert Decimal(unit_after_buy["cash"]) == Decimal("956.77")

    scene.clock.at = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
    _configure_etf_quote(scene, SZ_ETF, last="1.231", lower="1.111", upper="1.359", bid=("1.230", 1000))
    with scene.open_sim(plugin_available=False) as s:
        wf_s = s.call("POST", "workflows", {"name": "连续竞价卖出零股ETF"})
        swid, srev = wf_s["workflow_id"], wf_s["revision_id"]
        saved_s = _save_graph(
            s,
            swid,
            srev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid]},
                "sell": sell_node(confirmation="manual", price="1.231"),
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        srev = saved_s["revision_id"]
        s.call("POST", f"workflows/{swid}/resume")
        s.call("POST", f"workflows/{swid}/entries/entry/resume")
        s.call("PUT", f"workflows/{swid}/authorization", {"environment": "simulated", "authorized": True})

        _, sell_plans = _run_and_get_plans(s, swid, srev)
        assert sell_plans[0]["shares"] == 35
        sell_oid = s.call("POST", f"plans/{sell_plans[0]['plan_id']}/confirm")["order_id"]

        s.bids[SZ_ETF] = (BookLevel(1, Decimal("1.231"), Decimal(35)),)
        s.tick_market(SZ_ETF)
        sell_order = s.call("GET", f"orders/{sell_oid}")
        assert sell_order["filled_shares"] == 35
        assert sell_order["termination"] == "filled"
        assert Decimal(sell_order["filled_amount"]) == Decimal("43.09")
        sell_matches = s.call("GET", f"orders/{sell_oid}/matches")["items"]
        assert Decimal(sell_matches[-1]["filled_amount"]) == Decimal("43.09")
        assert Decimal(sell_matches[-1]["levels"][0]["amount"]) == Decimal("43.09")

        unit_after_sell = s.call("GET", f"units/{uid}")
        assert Decimal(unit_after_sell["cash"]) == Decimal("999.86")


def test_simulated_open_and_close_auction_quantize_odd_lot_etf_fill_amount_to_cent(tmp_path: Path) -> None:
    zero_fee = {
        "commission_rate": "0",
        "minimum_commission": "0",
        "transfer_fee_rate": "0",
        "stamp_tax_rate": "0",
        "etf_commission_rate": "0",
        "etf_minimum_commission": "0",
    }
    scene = AuctionScene(tmp_path / "sim_auction_etf_cent", start=datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING))
    _configure_etf_quote(scene, SZ_ETF, last="1.235", lower="1.111", upper="1.359", ask=("1.236", 1000))
    _configure_etf_quote(scene, SH_ETF, last="1.235", lower="1.111", upper="1.359", ask=("1.236", 1000))

    with scene.open_sim(plugin_available=False) as s:
        u_open = _create_sim_unit(s, "开盘集合竞价零股", initial_cash="1000.00", max_holdings=2, fee_rule=zero_fee)
        u_close = _create_sim_unit(s, "收盘集合竞价零股", initial_cash="1000.00", max_holdings=2, fee_rule=zero_fee)
        uid_open, uid_close = u_open["unit_id"], u_close["unit_id"]

        wf_b = s.call("POST", "workflows", {"name": "买入ETF形成两份零股"})
        bwid, brev = wf_b["workflow_id"], wf_b["revision_id"]
        saved_b = _save_graph(
            s,
            bwid,
            brev,
            {
                "sz": securities_node(SZ_ETF),
                "b_open": _buy_trade_node(
                    [uid_open],
                    shares=100,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 1.235, "unit": "yuan"}},
                ),
                "sh": securities_node(SH_ETF),
                "b_close": _buy_trade_node(
                    [uid_close],
                    shares=100,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 1.235, "unit": "yuan"}},
                ),
            },
            [("sz", "b_open"), ("sh", "b_close")],
            {"entry": ["sz", "sh"]},
        )
        brev = saved_b["revision_id"]
        s.call("POST", f"workflows/{bwid}/resume")
        s.call("POST", f"workflows/{bwid}/entries/entry/resume")
        s.call("PUT", f"workflows/{bwid}/authorization", {"environment": "simulated", "authorized": True})
        _, b_plans = _run_and_get_plans(s, bwid, brev)
        by_unit = {p["position"]["unit_id"]: p for p in b_plans}
        oid_open_b = s.call("POST", f"plans/{by_unit[uid_open]['plan_id']}/confirm")["order_id"]
        oid_close_b = s.call("POST", f"plans/{by_unit[uid_close]['plan_id']}/confirm")["order_id"]

        s.asks[SZ_ETF] = (BookLevel(1, Decimal("1.235"), Decimal(35)),)
        s.asks[SH_ETF] = (BookLevel(1, Decimal("1.235"), Decimal(33)),)
        s.tick_market(SZ_ETF)
        s.tick_market(SH_ETF)
        s.call("POST", f"orders/{oid_open_b}/cancel")
        s.call("POST", f"orders/{oid_close_b}/cancel")
        assert Decimal(s.call("GET", f"units/{uid_open}")["cash"]) == Decimal("956.77")
        assert Decimal(s.call("GET", f"units/{uid_close}")["cash"]) == Decimal("959.24")

    scene.clock.at = datetime(2026, 11, 23, 9, 18, tzinfo=BEIJING)
    _configure_etf_quote(scene, SZ_ETF, last="1.235", lower="1.111", upper="1.359")
    _configure_etf_quote(scene, SH_ETF, last="1.231", lower="1.111", upper="1.359")
    with scene.open_sim(plugin_available=False) as s:
        wf_open = s.call("POST", "workflows", {"name": "开盘集合竞价卖零股"})
        owid, orev = wf_open["workflow_id"], wf_open["revision_id"]
        saved_open = _save_graph(
            s,
            owid,
            orev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid_open]},
                "sell": {
                    "kind": "trade",
                    "action": "sell",
                    "unit_scope": "inherit",
                    "unit_ids": [],
                    "sizing": {"mode": "all"},
                    "rule": {
                        "priority": 1,
                        "pricing": {"mode": "value", "value": {"kind": "constant", "value": 1.235, "unit": "yuan"}},
                        "confirmation": "manual",
                        "opening_auction": True,
                        "closing_auction": False,
                        "pre_submit": False,
                    },
                },
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        orev = saved_open["revision_id"]
        s.call("POST", f"workflows/{owid}/resume")
        s.call("POST", f"workflows/{owid}/entries/entry/resume")
        s.call("PUT", f"workflows/{owid}/authorization", {"environment": "simulated", "authorized": True})

        _, open_plans = _run_and_get_plans(s, owid, orev, advance_clock=False)
        open_oid = s.call("POST", f"plans/{open_plans[0]['plan_id']}/confirm")["order_id"]

        s.auctions[(SZ_ETF, "open")] = (Decimal("1.235"), 500, None)
        s.tick_at(datetime(2026, 11, 23, 9, 25, 15, tzinfo=BEIJING), security=SZ_ETF)

        open_order = s.call("GET", f"orders/{open_oid}")
        assert open_order["filled_shares"] == 35
        assert open_order["termination"] == "filled"
        assert Decimal(open_order["filled_amount"]) == Decimal("43.23")
        open_matches = s.call("GET", f"orders/{open_oid}/matches")["items"]
        assert open_matches[-1]["mode"] == "open_auction"
        assert Decimal(open_matches[-1]["filled_amount"]) == Decimal("43.23")
        assert Decimal(s.call("GET", f"units/{uid_open}")["cash"]) == Decimal("1000.00")

        s.advance(datetime(2026, 11, 23, 14, 58, tzinfo=BEIJING))
        wf_close = s.call("POST", "workflows", {"name": "收盘集合竞价卖零股"})
        cwid, crev = wf_close["workflow_id"], wf_close["revision_id"]
        saved_close = _save_graph(
            s,
            cwid,
            crev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid_close]},
                "sell": {
                    "kind": "trade",
                    "action": "sell",
                    "unit_scope": "inherit",
                    "unit_ids": [],
                    "sizing": {"mode": "all"},
                    "rule": {
                        "priority": 1,
                        "pricing": {"mode": "value", "value": {"kind": "constant", "value": 1.231, "unit": "yuan"}},
                        "confirmation": "manual",
                        "opening_auction": False,
                        "closing_auction": True,
                        "pre_submit": False,
                    },
                },
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        crev = saved_close["revision_id"]
        s.call("POST", f"workflows/{cwid}/resume")
        s.call("POST", f"workflows/{cwid}/entries/entry/resume")
        s.call("PUT", f"workflows/{cwid}/authorization", {"environment": "simulated", "authorized": True})

        _, close_plans = _run_and_get_plans(s, cwid, crev, advance_clock=False)
        close_oid = s.call("POST", f"plans/{close_plans[0]['plan_id']}/confirm")["order_id"]

        s.auctions[(SH_ETF, "close")] = (Decimal("1.231"), 500, None)
        s.tick_at(datetime(2026, 11, 23, 15, 0, 15, tzinfo=BEIJING), security=SH_ETF)

        close_order = s.call("GET", f"orders/{close_oid}")
        assert close_order["filled_shares"] == 33
        assert close_order["termination"] == "filled"
        assert Decimal(close_order["filled_amount"]) == Decimal("40.62")
        close_matches = s.call("GET", f"orders/{close_oid}/matches")["items"]
        assert close_matches[-1]["mode"] == "close_auction"
        assert Decimal(close_matches[-1]["filled_amount"]) == Decimal("40.62")
        assert Decimal(s.call("GET", f"units/{uid_close}")["cash"]) == Decimal("999.86")


@pytest.mark.parametrize("reported", [Decimal("9.84"), None])
def test_live_etf_odd_lot_fill_evidence_rounds_limit_amount_to_cent(tmp_path: Path, reported: Decimal | None) -> None:
    scene = MatchingScene(tmp_path / "live_etf_evidence_cent")
    _configure_etf_quote(scene, SH_ETF, last="1.231", lower="1.100", upper="1.360")
    scene.window.holdings = (position_fact("510300", "SH", quantity="8", sellable="8"),)

    with scene.open(plugin_available=True) as s:
        uid = s.setup_unit(
            "实盘ETF核对单元",
            "5000",
            lots=[
                {
                    "security": {"market": "SH", "code": "510300"},
                    "bought": "2026-11-19",
                    "shares": 8,
                    "amount": "9.60",
                    "fee": "0",
                }
            ],
        )

        wf_sell = s.call("POST", "workflows", {"name": "实盘卖出零股ETF"})
        swid, srev = wf_sell["workflow_id"], wf_sell["revision_id"]
        saved_sell = _save_graph(
            s,
            swid,
            srev,
            {
                "pos": {"kind": "positions", "unit_ids": [uid]},
                "sell": sell_node(confirmation="manual", price="1.231"),
            },
            [("pos", "sell")],
            {"entry": ["pos"]},
        )
        srev = saved_sell["revision_id"]
        s.call("POST", f"workflows/{swid}/resume")
        s.call("POST", f"workflows/{swid}/entries/entry/resume")
        s.call("PUT", f"workflows/{swid}/authorization", {"environment": "live", "authorized": True})

        _, sell_plans = _run_and_get_plans(s, swid, srev)
        assert len(sell_plans) == 1 and sell_plans[0]["shares"] == 8
        sell_oid = s.call("POST", f"plans/{sell_plans[0]['plan_id']}/confirm")["order_id"]

        s.window.orders = (
            order_fact(
                "510300",
                "SH",
                "卖出",
                "0001",
                "20261120",
                quantity="8",
                filled="8",
                price="1.231",
                status="已成",
                cancelled="0",
                amount="9.83",
            ),
        )
        s.window.fills = (
            fill_fact(
                "510300",
                "SH",
                "卖出",
                "0001",
                "20261120",
                filled_day="20261120",
                identity="sell_bad",
                quantity="8",
                amount="9.83",
            ),
        )
        bad_sell_resp = s.http.post(f"orders/{sell_oid}/query", headers={"Idempotency-Key": uuid4().hex})
        assert bad_sell_resp.status_code == 422
        assert bad_sell_resp.json()["code"] == "invalid"

        s.window.fills = tuple(
            fill_fact(
                "510300",
                "SH",
                "卖出",
                "0001",
                "20261120",
                filled_day="20261120",
                identity=identity,
                quantity="4",
                amount="4.92",
            )
            for identity in ("sell_1", "sell_2")
        )
        s.window.orders = (replace(s.window.orders[0], filled_amount=Decimal("9.85")),)
        mismatch = s.http.post(f"orders/{sell_oid}/query", headers={"Idempotency-Key": uuid4().hex})
        assert mismatch.status_code == 422
        s.window.orders = (replace(s.window.orders[0], filled_amount=reported),)
        if reported is None:
            first, second = s.window.fills
            (original,) = s.window.orders
            s.window.orders = (replace(original, filled_quantity=4, status="accepted"),)
            s.window.fills = (first,)
            assert s.call("POST", f"orders/{sell_oid}/query")["filled_shares"] == 4
            s.window.orders = (original,)
            s.window.fills = (second,)
        sell_done = s.call("POST", f"orders/{sell_oid}/query")
        assert sell_done["reconciliation"] == "reconciled"
        assert sell_done["termination"] == "filled"
        assert Decimal(sell_done["filled_amount"]) == Decimal("9.84")

        s.window.orders = (replace(s.window.orders[0], filled_amount=Decimal("9.84")),)
        s.window.fills = ()
        repeated = s.call("POST", f"orders/{sell_oid}/query")
        assert repeated["filled_shares"] == 8

        wf_buy = s.call("POST", "workflows", {"name": "实盘买入ETF零股部分成交"})
        bwid, brev = wf_buy["workflow_id"], wf_buy["revision_id"]
        saved_buy = _save_graph(
            s,
            bwid,
            brev,
            {
                "etf": securities_node(SH_ETF),
                "buy": _buy_trade_node(
                    [uid],
                    shares=100,
                    pricing={"mode": "value", "value": {"kind": "constant", "value": 1.235, "unit": "yuan"}},
                ),
            },
            [("etf", "buy")],
            {"entry": ["etf"]},
        )
        brev = saved_buy["revision_id"]
        s.call("POST", f"workflows/{bwid}/resume")
        s.call("POST", f"workflows/{bwid}/entries/entry/resume")
        s.call("PUT", f"workflows/{bwid}/authorization", {"environment": "live", "authorized": True})

        _, buy_plans = _run_and_get_plans(s, bwid, brev)
        buy_oid = s.call("POST", f"plans/{buy_plans[0]['plan_id']}/confirm")["order_id"]

        s.window.orders = (
            order_fact(
                "510300",
                "SH",
                "买入",
                "0002",
                "20261120",
                quantity="100",
                filled="35",
                price="1.235",
                status="已报",
                cancelled="0",
                amount="43.24",
            ),
        )
        s.window.fills = (
            fill_fact(
                "510300",
                "SH",
                "买入",
                "0002",
                "20261120",
                filled_day="20261120",
                identity="buy_bad",
                quantity="35",
                amount="43.24",
            ),
        )
        bad_buy_resp = s.http.post(f"orders/{buy_oid}/query", headers={"Idempotency-Key": uuid4().hex})
        assert bad_buy_resp.status_code == 422
        assert bad_buy_resp.json()["code"] == "invalid"

        s.window.orders = (
            order_fact(
                "510300",
                "SH",
                "买入",
                "0002",
                "20261120",
                quantity="100",
                filled="35",
                price="1.235",
                status="已报",
                cancelled="0",
                amount="43.23",
            ),
        )
        s.window.fills = (
            fill_fact(
                "510300",
                "SH",
                "买入",
                "0002",
                "20261120",
                filled_day="20261120",
                identity="buy_ok",
                quantity="35",
                amount="43.23",
            ),
        )
        buy_part = s.call("POST", f"orders/{buy_oid}/query")
        assert buy_part["filled_shares"] == 35
        assert Decimal(buy_part["filled_amount"]) == Decimal("43.23")

        (buy_order,) = s.window.orders
        (buy_fill,) = s.window.fills
        for shares, gross in ((36, "44.47"), (37, "45.71")):
            s.window.orders = (replace(buy_order, filled_quantity=shares, filled_amount=Decimal(gross)),)
            s.window.fills = (replace(buy_fill, fill_id=f"buy_{shares}", quantity=1, amount=Decimal("1.24")),)
            updated = s.call("POST", f"orders/{buy_oid}/query")
            assert updated["filled_shares"] == shares
            assert Decimal(updated["filled_amount"]) == Decimal(gross)
