from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from time import monotonic, sleep
from typing import Any, cast

import pytest
from tradedag_sdk.data import BookLevel, Quote, SecurityFacts, Stamp

from tradedag.formula.models import ConstantValue, FieldRefValue
from tradedag.kernel.types import BEIJING, PositionKey, Rejected, Security, Side
from tradedag.trading.models import FeeRule, Plan
from tradedag.trading.rules import price_at, verify_plan_submission_price
from tradedag.workflow.models import Pricing, PricingOffsetMode, TradeRule


def _quote(now: datetime, *, last: D | None = D("10.04"), age_seconds: int = 0) -> Quote:
    sec = Security("SH", "600001")
    received = now - timedelta(seconds=age_seconds)
    stamp = Stamp("q-1", received, received, received.astimezone(BEIJING).date(), "mem")
    book_stamp = Stamp("b-1", received, received, received.astimezone(BEIJING).date(), "mem")
    return Quote(
        security=sec,
        stamp=stamp,
        last=last,
        open=D("10.02"),
        previous_close=D("10.00"),
        change_rate=D("0.0040"),
        bids=tuple(BookLevel(i, D("10.00") - D("0.01") * (i - 1), D(1000)) for i in range(1, 6)),
        asks=tuple(BookLevel(i, D("10.05") + D("0.01") * (i - 1), D(1000)) for i in range(1, 6)),
        book_stamp=book_stamp,
        high=D("10.50"),
        volume_shares=D(10000),
        amount=D(100000),
        low=D("9.50"),
        problems=(),
    )


def _facts(
    now: datetime,
    *,
    upper_limit: D | None = D("11.00"),
    lower_limit: D | None = D("9.00"),
) -> SecurityFacts:
    sec = Security("SH", "600001")
    stamp = Stamp("f-1", now, now, now.astimezone(BEIJING).date(), "mem")
    return SecurityFacts(sec, stamp, True, False, False, upper_limit=upper_limit, lower_limit=lower_limit)


@pytest.mark.parametrize(
    ("side", "pricing", "resolved_base", "resolved_rt", "expected_price", "expected_kind"),
    [
        ("buy", Pricing("counterparty"), None, None, D("10.05"), "realtime"),
        ("sell", Pricing("counterparty"), None, None, D("10.00"), "realtime"),
        ("buy", Pricing("counterparty", rank=2), None, None, D("10.06"), "realtime"),
        ("buy", Pricing("same_side"), None, None, D("10.00"), "realtime"),
        ("sell", Pricing("same_side"), None, None, D("10.05"), "realtime"),
        ("buy", Pricing("same_side", rank=3), None, None, D("9.98"), "realtime"),
        ("sell", Pricing("same_side", rank=4), None, None, D("10.08"), "realtime"),
        ("buy", Pricing("value", value=FieldRefValue("market", "last")), None, None, D("10.04"), "realtime"),
        ("buy", Pricing("value", value=ConstantValue(10.12, "yuan")), None, None, D("10.12"), "frozen"),
        ("buy", Pricing("value", value=FieldRefValue("market", "previous_close")), None, None, D("10.00"), "frozen"),
        ("buy", Pricing("value", value=FieldRefValue("market", "open")), None, None, D("10.02"), "frozen"),
        ("buy", Pricing("value", value=FieldRefValue("market", "upper_limit")), None, None, D("11.00"), "frozen"),
        ("sell", Pricing("value", value=FieldRefValue("market", "lower_limit")), None, None, D("9.00"), "frozen"),
        (
            "buy",
            Pricing("value", value=FieldRefValue("computed", "target_px")),
            D("10.1234"),
            False,
            D("10.12"),
            "frozen",
        ),
        (
            "buy",
            Pricing("value", value=FieldRefValue("market", "last")),
            D("10.126"),
            True,
            D("10.13"),
            "realtime",
        ),
    ],
)
def test_price_at_supports_all_modes_and_source_kinds(
    side: Side,
    pricing: Pricing,
    resolved_base: D | None,
    resolved_rt: bool | None,
    expected_price: D,
    expected_kind: str,
) -> None:
    now = datetime(2026, 11, 23, 10, 30, tzinfo=BEIJING)
    sec = Security("SH", "600001")
    res = price_at(
        sec,
        TradeRule(0, pricing),
        _quote(now),
        _facts(now),
        now,
        side=side,
        resolved_base_price=resolved_base,
        resolved_realtime=resolved_rt,
        resolved_observed_at=now if resolved_rt else None,
    )
    assert res.price == expected_price
    assert res.source_kind == expected_kind


@pytest.mark.parametrize(
    ("offset_mode", "offset_value", "expected"),
    [
        ("none", D(0), D("10.05")),
        ("amount", D("0.03"), D("10.08")),
        ("amount", D("-0.05"), D("10.00")),
        ("ratio", D("0.02"), D("10.25")),
        ("ratio", D("-0.015"), D("9.90")),
    ],
)
def test_price_at_applies_amount_and_pct_offsets_with_tick_rounding(
    offset_mode: PricingOffsetMode, offset_value: D, expected: D
) -> None:
    now = datetime(2026, 11, 23, 10, 30, tzinfo=BEIJING)
    sec = Security("SH", "600001")
    pricing = Pricing("counterparty", offset_mode=offset_mode, offset_value=offset_value)
    res = price_at(sec, TradeRule(0, pricing), _quote(now), _facts(now), now, side="buy")
    assert res.price == expected


def test_price_at_value_constant_exact_tick_and_last_realtime_freshness() -> None:
    now = datetime(2026, 11, 23, 10, 30, tzinfo=BEIJING)
    sec = Security("SH", "600001")

    with pytest.raises(Rejected) as bad_tick:
        price_at(
            sec,
            TradeRule(0, Pricing("value", value=ConstantValue(10.005, "yuan"), offset_mode="none")),
            _quote(now),
            _facts(now),
            now,
            side="buy",
        )
    assert bad_tick.value.problem.code == "invalid"

    rounded = price_at(
        sec,
        TradeRule(
            0,
            Pricing("value", value=ConstantValue(10.005, "yuan"), offset_mode="amount", offset_value=D("0.01")),
        ),
        _quote(now),
        _facts(now),
        now,
        side="buy",
    )
    assert rounded.price == D("10.02") and rounded.source_kind == "frozen"

    fresh = price_at(
        sec,
        TradeRule(0, Pricing("value", value=FieldRefValue("market", "last"))),
        _quote(now, age_seconds=5),
        _facts(now),
        now,
        side="buy",
    )
    assert fresh.price == D("10.04") and fresh.source_kind == "realtime"

    with pytest.raises(Rejected) as stale_last:
        price_at(
            sec,
            TradeRule(0, Pricing("value", value=FieldRefValue("market", "last"))),
            _quote(now, age_seconds=6),
            _facts(now),
            now,
            side="buy",
        )
    assert stale_last.value.problem.code == "expired"


def test_price_at_rejects_offset_breaching_limit_bounds() -> None:
    now = datetime(2026, 11, 23, 10, 30, tzinfo=BEIJING)
    sec = Security("SH", "600001")
    pricing = Pricing(
        "value",
        value=FieldRefValue("market", "upper_limit"),
        offset_mode="amount",
        offset_value=D("0.01"),
    )
    with pytest.raises(Rejected) as exc:
        price_at(sec, TradeRule(0, pricing), _quote(now), _facts(now), now, side="buy")
    assert exc.value.problem.code == "invalid"


@pytest.mark.parametrize(
    ("side", "pricing", "quote_patch", "resolved_base", "expected"),
    [
        (
            "buy",
            Pricing(
                "value",
                value=FieldRefValue("market", "open"),
                offset_mode="ratio",
                offset_value=D("0.025"),
                clamp_to_limits=True,
            ),
            {"open": D("10.80")},
            None,
            D("11.00"),
        ),
        (
            "buy",
            Pricing("counterparty", rank=1, offset_mode="amount", offset_value=D("0.01"), clamp_to_limits=True),
            {"asks": (BookLevel(1, D("11.00"), D(1000)),)},
            None,
            D("11.00"),
        ),
        (
            "sell",
            Pricing(
                "value",
                value=FieldRefValue("market", "lower_limit"),
                offset_mode="amount",
                offset_value=D("-0.05"),
                clamp_to_limits=True,
            ),
            {},
            None,
            D("9.00"),
        ),
        (
            "sell",
            Pricing(
                "value",
                value=FieldRefValue("market", "previous_close"),
                offset_mode="amount",
                offset_value=D("-20.00"),
                clamp_to_limits=True,
            ),
            {},
            None,
            D("9.00"),
        ),
        (
            "buy",
            Pricing("value", value=FieldRefValue("market", "open"), clamp_to_limits=True),
            {},
            D("11.50"),
            D("11.00"),
        ),
    ],
)
def test_price_at_clamps_to_limit_bounds_when_enabled(
    side: Side,
    pricing: Pricing,
    quote_patch: dict[str, object],
    resolved_base: D | None,
    expected: D,
) -> None:
    now = datetime(2026, 11, 23, 10, 30, tzinfo=BEIJING)
    sec = Security("SH", "600001")
    quote = replace(_quote(now), **quote_patch)
    res = price_at(
        sec,
        TradeRule(0, pricing),
        quote,
        _facts(now),
        now,
        side=side,
        resolved_base_price=resolved_base,
        resolved_realtime=False if resolved_base is not None else None,
    )
    assert res.price == expected


def test_price_at_clamps_etf_with_milli_tick_and_rejects_missing_limits_or_bad_fixed_tick() -> None:
    now = datetime(2026, 11, 23, 10, 30, tzinfo=BEIJING)
    etf = Security("SH", "510300")
    stamp = Stamp("q-etf", now, now, now.astimezone(BEIJING).date(), "mem")
    etf_quote = Quote(
        security=etf,
        stamp=stamp,
        last=D("4.360"),
        open=D("4.350"),
        previous_close=D("4.000"),
        change_rate=D("0.0900"),
        bids=(),
        asks=(),
        book_stamp=None,
        high=D("4.380"),
        volume_shares=D(10000),
        amount=D(43500),
        low=D("4.300"),
        problems=(),
    )
    etf_facts = SecurityFacts(
        etf,
        Stamp("f-etf", now, now, now.astimezone(BEIJING).date(), "mem"),
        False,
        False,
        False,
        exchange_traded_etf=True,
        upper_limit=D("4.400"),
        lower_limit=D("3.600"),
    )
    res = price_at(
        etf,
        TradeRule(
            0,
            Pricing(
                "value",
                value=FieldRefValue("market", "open"),
                offset_mode="ratio",
                offset_value=D("0.025"),
                clamp_to_limits=True,
            ),
        ),
        etf_quote,
        etf_facts,
        now,
        side="buy",
    )
    assert res.price == D("4.400")

    sec = Security("SH", "600001")
    no_limit_facts = replace(_facts(now), upper_limit=None)
    with pytest.raises(Rejected) as exc_missing:
        price_at(
            sec,
            TradeRule(
                0,
                Pricing(
                    "value",
                    value=FieldRefValue("market", "open"),
                    offset_mode="ratio",
                    offset_value=D("0.025"),
                    clamp_to_limits=True,
                ),
            ),
            _quote(now),
            no_limit_facts,
            now,
            side="buy",
        )
    assert exc_missing.value.problem.code == "invalid"

    with pytest.raises(Rejected) as exc_tick:
        price_at(
            sec,
            TradeRule(0, Pricing("value", value=ConstantValue(10.005, "yuan"), clamp_to_limits=True)),
            _quote(now),
            _facts(now),
            now,
            side="buy",
        )
    assert exc_tick.value.problem.code == "invalid"


def test_http_workflow_clamp_to_limits_roundtrip_and_plan_generation(tmp_path) -> None:
    from tests.support.scenes import Scene

    scene = Scene(tmp_path / "clamp-http")
    scene.window.available_cash = D(100000)
    orig_quotes = scene.market_capability.quotes

    def custom_quotes(
        securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop=None
    ) -> dict[Security, Any]:
        return {
            security: replace(
                entry,
                open=D("10.80"),
                last=D("10.85"),
                previous_close=D("10.00"),
            )
            if isinstance(entry, Quote)
            else entry
            for security, entry in orig_quotes(securities, deadline, fields=fields, stop=stop).items()
        }

    scene.market_capability.quotes = custom_quotes
    with scene.open() as s:
        u_clamp = s.setup_unit("截断单元", 20000)
        u_strict = s.setup_unit("严格单元", 20000)
        wid, rev = s.graph(
            {
                "sec": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                "t_clamp": {
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [u_clamp],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100, "unit": "shares"}},
                    "rule": {
                        "priority": 0,
                        "pricing": {
                            "mode": "value",
                            "value": {"kind": "field", "namespace": "market", "field": "open"},
                            "offset_mode": "ratio",
                            "offset_value": "0.025",
                            "clamp_to_limits": True,
                        },
                        "confirmation": "manual",
                    },
                },
                "t_strict": {
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [u_strict],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100, "unit": "shares"}},
                    "rule": {
                        "priority": 0,
                        "pricing": {
                            "mode": "value",
                            "value": {"kind": "field", "namespace": "market", "field": "open"},
                            "offset_mode": "ratio",
                            "offset_value": "0.025",
                            "clamp_to_limits": False,
                        },
                        "confirmation": "manual",
                    },
                },
            },
            [("sec", "t_clamp"), ("sec", "t_strict")],
            entries={"entry": ["sec"]},
        )
        saved = s.call("GET", f"workflows/{wid}/revisions/{rev}")
        by_id = {n["node_id"]: n["config"] for n in saved["graph"]["nodes"]}
        assert by_id["t_clamp"]["rule"]["pricing"]["clamp_to_limits"] is True
        assert by_id["t_strict"]["rule"]["pricing"]["clamp_to_limits"] is False

        rid = s.run(wid, rev)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]
        skips = s.call("GET", f"batches/{batch['batch_id']}/skips")["items"]
        assert len(plans) == 1
        assert plans[0]["position"]["unit_id"] == u_clamp
        assert D(plans[0]["limit_price"]) == D("11.00")
        assert plans[0]["rule"]["pricing"]["clamp_to_limits"] is True
        assert len(skips) == 1
        assert "涨跌停" in skips[0]["reason"]


def test_verify_plan_submission_price_manual_keeps_fixed_price_when_book_moves_and_auto_checks_freshness() -> None:
    t0 = datetime(2026, 11, 23, 10, 30, tzinfo=BEIJING)
    t_later = t0 + timedelta(seconds=12)
    sec = Security("SH", "600001")
    fee = FeeRule(D("0.00025"), D(5), D("0.00001"), D("0.0005"), D("0.00025"), D(5))

    manual_plan = Plan(
        "p-manual",
        "b-1",
        ("i-1",),
        "n-1",
        PositionKey("u-1", sec),
        "buy",
        D("10.05"),
        200,
        D(5),
        fee,
        TradeRule(0, Pricing("counterparty"), "manual"),
        ("f-1", "q-1", "b-1"),
        t0,
        t0 + timedelta(seconds=60),
        "pending",
        None,
        pricing_source_kind="realtime",
        pricing_observed_at=t0,
    )
    moved_quote = replace(
        _quote(t_later),
        asks=tuple(BookLevel(i, D("10.30") + D("0.01") * (i - 1), D(1000)) for i in range(1, 6)),
    )
    verify_plan_submission_price(sec, manual_plan, moved_quote, _facts(t_later), t_later)

    auto_rt_plan = replace(
        manual_plan,
        plan_id="p-auto-rt",
        rule=TradeRule(0, Pricing("counterparty"), "auto"),
        status="authorized",
    )
    with pytest.raises(Rejected) as exc:
        verify_plan_submission_price(sec, auto_rt_plan, moved_quote, _facts(t_later), t_later)
    assert exc.value.problem.code == "expired"

    auto_frozen_plan = replace(
        auto_rt_plan,
        plan_id="p-auto-frozen",
        rule=TradeRule(0, Pricing("value", value=FieldRefValue("computed", "px")), "auto"),
        pricing_source_kind="frozen",
        pricing_observed_at=None,
    )
    verify_plan_submission_price(sec, auto_frozen_plan, moved_quote, _facts(t_later), t_later)


def test_graph_validates_all_pricing_modes_offsets_and_collects_formula_uses() -> None:
    from tradedag_sdk.data import InputSpec

    from tradedag.formula.models import ExpressionValue, FormulaOutputValue, FormulaUse
    from tradedag.workflow.graph import analyze, uses
    from tradedag.workflow.models import (
        ComputedField,
        ComputeNode,
        Edge,
        Graph,
        ManualSchedule,
        Node,
        SecuritiesNode,
        TradeNode,
        TradeSizing,
        TriggerNode,
        default_trade_pricing,
    )

    assert default_trade_pricing("rebalance") == Pricing("counterparty", rank=1)

    sec = Security("SH", "600001")
    use = FormulaUse("f-px", ("target",), {}, InputSpec("day", "forward", False, 20))
    trade_formula = TradeNode(
        "trade",
        "rebalance",
        "fixed",
        ("u-1",),
        TradeSizing("target_shares", ConstantValue(float(200), "shares")),
        TradeRule(
            0,
            Pricing(
                "value",
                value=FormulaOutputValue(use, "target"),
                offset_mode="amount",
                offset_value=D("0.02"),
            ),
        ),
    )
    assert uses(trade_formula) == (use,)

    graph = Graph(
        nodes=(
            Node("t", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual"))),
            Node("s", 1, 0, True, SecuritiesNode("securities", (sec,))),
            Node(
                "c",
                2,
                0,
                True,
                ComputeNode("compute", (ComputedField("base_px", ExpressionValue("DYNAINFO(3) * 1.01")),)),
            ),
            Node(
                "tr1",
                3,
                0,
                True,
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("u-1",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    TradeRule(
                        0,
                        Pricing(
                            "value",
                            value=FieldRefValue("computed", "base_px"),
                            offset_mode="ratio",
                            offset_value=D("-0.01"),
                        ),
                    ),
                ),
            ),
            Node("tr2", 3, 1, True, trade_formula),
        ),
        edges=(
            Edge("e1", "t", "start", "s", "start", "start"),
            Edge("e2", "s", "out", "c", "in", "data"),
            Edge("e3", "c", "out", "tr1", "in", "data"),
            Edge("e4", "c", "out", "tr2", "in", "data"),
        ),
    )
    analyze(graph)

    bad_book_auction = replace(
        graph,
        nodes=graph.nodes[:-2]
        + (
            Node(
                "tr1",
                3,
                0,
                True,
                TradeNode(
                    "trade",
                    "rebalance",
                    "fixed",
                    ("u-1",),
                    TradeSizing("target_shares", ConstantValue(float(100), "shares")),
                    TradeRule(0, Pricing("counterparty", rank=1), opening_auction=True),
                ),
            ),
        ),
        edges=graph.edges[:-1],
    )
    with pytest.raises(Rejected):
        analyze(bad_book_auction)

    bad_pct = replace(
        graph,
        nodes=graph.nodes[:-2]
        + (
            Node(
                "tr1",
                3,
                0,
                True,
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("u-1",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    TradeRule(
                        0,
                        Pricing(
                            "value",
                            value=FieldRefValue("market", "last"),
                            offset_mode="ratio",
                            offset_value=D(-1),
                        ),
                    ),
                ),
            ),
        ),
        edges=graph.edges[:-1],
    )
    with pytest.raises(Rejected):
        analyze(bad_pct)


def test_same_source_quote_only_preserves_plan_and_target_change_replaces_atomically(tmp_path) -> None:
    from tests.unit.test_execution import Scene
    from tradedag.trading.models import Batch, Intent, Position
    from tradedag.workflow.models import TradeAction, TradeSizing

    scene = Scene(tmp_path / "db")
    sec = Security("SH", "600001")
    pos = PositionKey("u", sec)
    scene.books.holdings = (Position(pos, 1000, 1000, 0, D(10)),)

    def make_intent(
        iid: str,
        node: str,
        action: TradeAction,
        sizing: TradeSizing,
        *,
        pricing: Pricing | None = None,
    ) -> Intent:
        resolved_pricing = pricing if pricing is not None else Pricing("counterparty")
        return Intent(
            iid,
            f"res-{iid}",
            node,
            0,
            pos,
            action,
            sizing,
            TradeRule(0, resolved_pricing, "manual"),
            scene.clock.at + timedelta(minutes=3),
        )

    (p1,) = scene.execution.plan_batch(
        Batch(
            "b1",
            "wf-1",
            "r1",
            (make_intent("i1", "node-a", "buy", TradeSizing("fixed_shares", ConstantValue(float(200), "shares"))),),
            60,
        )
    )
    assert (p1.limit_price, p1.shares, p1.deadline) == (D(10), 200, scene.clock.at + timedelta(seconds=60))

    scene.clock.at += timedelta(seconds=10)
    orig_quote = scene.market.quote

    def shifted_quote(security: Security, deadline: datetime) -> Quote:
        base = orig_quote(security, deadline)
        return replace(
            base,
            asks=tuple(replace(lv, price=lv.price + D("0.50")) for lv in base.asks),
            bids=tuple(replace(lv, price=lv.price + D("0.50")) for lv in base.bids),
        )

    scene.market.quote = shifted_quote

    same_target_plans = scene.execution.plan_batch(
        Batch(
            "b2",
            "wf-1",
            "r2",
            (make_intent("i2", "node-a", "buy", TradeSizing("fixed_shares", ConstantValue(float(200), "shares"))),),
            60,
        )
    )
    assert same_target_plans == ()
    still_p1 = scene.execution.get_plan(p1.plan_id)
    assert still_p1.status == "pending"
    assert still_p1.limit_price == p1.limit_price
    assert still_p1.deadline == p1.deadline
    with scene.db.read() as tx:
        skips = scene.execution.batch_skips_in_tx(tx, "b2")
    assert len(skips) == 1 and skips[0].blocking_plan_id == p1.plan_id

    diff_node_plans = scene.execution.plan_batch(
        Batch(
            "b3",
            "wf-1",
            "r3",
            (make_intent("i3", "node-other", "buy", TradeSizing("fixed_shares", ConstantValue(float(400), "shares"))),),
            60,
        )
    )
    assert diff_node_plans == ()
    assert scene.execution.get_plan(p1.plan_id).status == "pending"
    with scene.db.read() as tx:
        diff_skips = scene.execution.batch_skips_in_tx(tx, "b3")
    assert len(diff_skips) == 1 and diff_skips[0].blocking_plan_id == p1.plan_id

    diff_wf_plans = scene.execution.plan_batch(
        Batch(
            "b4",
            "wf-other",
            "r4",
            (make_intent("i4", "node-a", "buy", TradeSizing("fixed_shares", ConstantValue(float(400), "shares"))),),
            60,
        )
    )
    assert diff_wf_plans == ()
    assert scene.execution.get_plan(p1.plan_id).status == "pending"

    (p2,) = scene.execution.plan_batch(
        Batch(
            "b5",
            "wf-1",
            "r5",
            (make_intent("i5", "node-a", "buy", TradeSizing("fixed_shares", ConstantValue(float(400), "shares"))),),
            60,
        )
    )
    assert p2.shares == 400
    assert p2.limit_price == D("10.50")
    assert p2.replaces_plan_id == p1.plan_id
    replaced_p1 = scene.execution.get_plan(p1.plan_id)
    assert replaced_p1.status == "invalid"
    assert replaced_p1.replaced_by_plan_id == p2.plan_id
    with pytest.raises(Rejected) as stale:
        scene.execution.confirm_plan(p1.plan_id)
    assert stale.value.problem.code == "expired"
    assert not scene.terminal.sent

    (p3,) = scene.execution.plan_batch(
        Batch(
            "b6",
            "wf-1",
            "r6",
            (make_intent("i6", "node-a", "sell", TradeSizing("fixed_shares", ConstantValue(float(300), "shares"))),),
            60,
        )
    )
    assert p3.side == "sell" and p3.shares == 300 and p3.replaces_plan_id == p2.plan_id
    assert scene.execution.get_plan(p2.plan_id).replaced_by_plan_id == p3.plan_id

    no_trade_plans = scene.execution.plan_batch(
        Batch(
            "b7",
            "wf-1",
            "r7",
            (
                make_intent(
                    "i7", "node-a", "rebalance", TradeSizing("target_shares", ConstantValue(float(1000), "shares"))
                ),
            ),
            60,
        )
    )
    assert no_trade_plans == ()
    invalidated_p3 = scene.execution.get_plan(p3.plan_id)
    assert invalidated_p3.status == "invalid" and invalidated_p3.replaced_by_plan_id is None


def test_http_pricing_modes_offsets_and_frozen_vs_realtime_freshness(tmp_path) -> None:
    from tests.support.scenes import Scene

    scene = Scene(tmp_path / "ticket-275-pricing")
    scene.window.available_cash = D(100000)
    book_prices: dict[str, tuple[D, D, D]] = {"000001": (D("10.00"), D("10.05"), D("10.03"))}
    orig_quotes = scene.market_capability.quotes

    def custom_quotes(
        securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop=None
    ) -> dict[Security, Any]:
        want_book = "book" in fields
        out: dict[Security, Any] = {}
        for security, entry in orig_quotes(securities, deadline, fields=fields, stop=stop).items():
            if not isinstance(entry, Quote):
                out[security] = entry
                continue
            bid1, ask1, last = book_prices.get(security.code, (D("10.00"), D("10.05"), D("10.03")))
            out[security] = replace(
                entry,
                last=last,
                open=D("10.02"),
                previous_close=D("10.00"),
                bids=tuple(BookLevel(i, bid1 - D("0.01") * (i - 1), D(1000)) for i in range(1, 6)) if want_book else (),
                asks=tuple(BookLevel(i, ask1 + D("0.01") * (i - 1), D(1000)) for i in range(1, 6)) if want_book else (),
            )
        return out

    scene.market_capability.quotes = custom_quotes

    with scene.open() as s:
        u1 = s.setup_unit("字段冻结单元", 20000)
        u2 = s.setup_unit("公式手动单元", 20000)
        u3 = s.setup_unit("实时自动单元", 20000)
        u4 = s.setup_unit("调仓对手单元", 20000)

        fid = "f_target_275"
        s.call(
            "PUT",
            f"formulas/{fid}",
            {
                "formula_id": fid,
                "name": "均线目标价",
                "text": "target: MA(C, 2);",
                "parameters": [],
                "outputs": [{"name": "target", "kind": "number"}],
                "archived": False,
            },
        )

        sec_node = {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]}
        compute_node = {
            "kind": "compute",
            "fields": [
                {
                    "kind": "field",
                    "name": "base_px",
                    "unit": "yuan",
                    "value": {"kind": "expression", "text": "DYNAINFO(3) * 1.01"},
                }
            ],
        }
        trade_field = {
            "kind": "trade",
            "action": "buy",
            "unit_scope": "fixed",
            "unit_ids": [u1],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100, "unit": "shares"}},
            "rule": {
                "priority": 0,
                "pricing": {
                    "mode": "value",
                    "value": {"kind": "field", "namespace": "computed", "field": "base_px"},
                    "offset_mode": "amount",
                    "offset_value": "0.03",
                },
                "confirmation": "auto",
            },
        }
        trade_formula = {
            "kind": "trade",
            "action": "buy",
            "unit_scope": "fixed",
            "unit_ids": [u2],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100, "unit": "shares"}},
            "rule": {
                "priority": 0,
                "pricing": {
                    "mode": "value",
                    "value": {
                        "kind": "formula",
                        "output": "target",
                        "use": {
                            "formula_id": fid,
                            "outputs": ["target"],
                            "parameters": {},
                            "inputs": {
                                "period": "day",
                                "adjustment": "forward",
                                "include_in_progress": False,
                                "window": 5,
                            },
                        },
                    },
                    "offset_mode": "ratio",
                    "offset_value": "0.02",
                },
                "confirmation": "manual",
            },
        }
        trade_last_auto = {
            "kind": "trade",
            "action": "buy",
            "unit_scope": "fixed",
            "unit_ids": [u3],
            "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100, "unit": "shares"}},
            "rule": {
                "priority": 0,
                "pricing": {
                    "mode": "value",
                    "value": {"kind": "field", "namespace": "market", "field": "last"},
                    "offset_mode": "amount",
                    "offset_value": "0.02",
                },
                "confirmation": "auto",
            },
        }
        trade_rebalance = {
            "kind": "trade",
            "action": "rebalance",
            "unit_scope": "fixed",
            "unit_ids": [u4],
            "sizing": {"mode": "target_shares", "value": {"kind": "constant", "value": 100, "unit": "shares"}},
            "rule": {
                "priority": 0,
                "pricing": {"mode": "counterparty", "rank": 1},
                "confirmation": "manual",
            },
        }

        wid, rev = s.graph(
            {
                "sec": sec_node,
                "cmp": compute_node,
                "t_field": trade_field,
                "t_formula": trade_formula,
                "t_last": trade_last_auto,
                "t_reb": trade_rebalance,
            },
            [
                ("sec", "cmp"),
                ("cmp", "t_field"),
                ("cmp", "t_formula"),
                ("cmp", "t_last"),
                ("cmp", "t_reb"),
            ],
            entries={"entry": ["sec"]},
        )

        refs = s.call("GET", f"formulas/{fid}/references")["items"]
        assert any(r["workflow_id"] == wid and r["node_id"] == "t_formula" for r in refs)

        rid = s.run(wid, rev, advance_clock=False)
        (batch,) = s.call("GET", f"batches?run_id={rid}")["items"]
        plans = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={batch['batch_id']}")["items"]}
        assert D(plans[u1]["limit_price"]) == D("10.13")
        assert plans[u1]["pricing_source_kind"] == "frozen"
        assert D(plans[u2]["limit_price"]) == D("10.20")
        assert plans[u2]["pricing_source_kind"] == "frozen"
        assert D(plans[u3]["limit_price"]) == D("10.05")
        assert plans[u3]["pricing_source_kind"] == "realtime"
        assert D(plans[u4]["limit_price"]) == D("10.05")
        assert plans[u4]["pricing_source_kind"] == "realtime"

        auto_ids = {plans[u1]["plan_id"], plans[u3]["plan_id"]}
        deadline = monotonic() + 8
        while True:
            orders = s.call("GET", "orders")["items"]
            if auto_ids <= {o["plan_id"] for o in orders if o["external_order_id"]}:
                break
            assert monotonic() < deadline, orders
            sleep(0.01)

        book_prices["000001"] = (D("10.25"), D("10.30"), D("10.28"))
        s.advance(scene.clock.at + timedelta(seconds=12))
        order_u4 = s.call("POST", f"plans/{plans[u4]['plan_id']}/confirm")
        assert order_u4["plan_id"] == plans[u4]["plan_id"]
        assert D(s.call("GET", f"plans/{plans[u4]['plan_id']}")["limit_price"]) == D("10.05")
        assert "10.05 100" in scene.window.commands[-1]

    scene2 = Scene(tmp_path / "ticket-275-freshness")
    orig_q2 = scene2.market_capability.quotes

    def custom_q2(
        securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop=None
    ) -> dict[Security, Any]:
        want_book = "book" in fields
        return {
            security: replace(
                entry,
                last=D("10.03"),
                open=D("10.02"),
                previous_close=D("10.00"),
                bids=(BookLevel(1, D("10.00"), D(1000)),) if want_book else (),
                asks=(BookLevel(1, D("10.05"), D(1000)),) if want_book else (),
            )
            if isinstance(entry, Quote)
            else entry
            for security, entry in orig_q2(securities, deadline, fields=fields, stop=stop).items()
        }

    scene2.market_capability.quotes = custom_q2
    with scene2.open() as s:
        u_rt = s.setup_unit("自动实时", 20000)
        u_frz = s.setup_unit("自动冻结", 20000)
        cast(Any, s.http.app).state.execution._on_authorized_plans = None
        wid2, rev2 = s.graph(
            {
                "sec": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                "cmp": {
                    "kind": "compute",
                    "fields": [
                        {
                            "kind": "field",
                            "name": "frozen_px",
                            "unit": "yuan",
                            "value": {"kind": "expression", "text": "DYNAINFO(3) + 0.05"},
                        }
                    ],
                },
                "auto_rt": {
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [u_rt],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100, "unit": "shares"}},
                    "rule": {"priority": 0, "pricing": {"mode": "counterparty", "rank": 1}, "confirmation": "auto"},
                },
                "auto_frz": {
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [u_frz],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 100, "unit": "shares"}},
                    "rule": {
                        "priority": 0,
                        "pricing": {
                            "mode": "value",
                            "value": {"kind": "field", "namespace": "computed", "field": "frozen_px"},
                        },
                        "confirmation": "auto",
                    },
                },
            },
            [("sec", "cmp"), ("cmp", "auto_rt"), ("cmp", "auto_frz")],
            entries={"entry": ["sec"]},
        )
        rid2 = s.run(wid2, rev2, advance_clock=False)
        (b2,) = s.call("GET", f"batches?run_id={rid2}")["items"]
        p2 = {p["position"]["unit_id"]: p for p in s.call("GET", f"plans?batch_id={b2['batch_id']}")["items"]}
        assert p2[u_rt]["status"] == "authorized" and p2[u_rt]["pricing_source_kind"] == "realtime"
        assert p2[u_frz]["status"] == "authorized" and p2[u_frz]["pricing_source_kind"] == "frozen"

        s.advance(scene2.clock.at + timedelta(seconds=10))
        res_rt = s.http.post(f"plans/{p2[u_rt]['plan_id']}/confirm")
        assert res_rt.is_error and "过期" in res_rt.json()["message"]
        invalid_rt = s.call("GET", f"plans/{p2[u_rt]['plan_id']}")
        assert invalid_rt["status"] == "invalid" and "过期" in (invalid_rt["reason"] or "")

        res_frz = s.call("POST", f"plans/{p2[u_frz]['plan_id']}/confirm")
        assert res_frz["plan_id"] == p2[u_frz]["plan_id"]


def test_http_same_source_replace_stale_confirm_and_concurrent_contention(tmp_path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from tests.support.scenes import Scene

    scene = Scene(tmp_path / "ticket-275-replace-race")
    ask_price = D("10.00")
    orig_quotes = scene.market_capability.quotes

    def custom_quotes(
        securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop=None
    ) -> dict[Security, Any]:
        want_book = "book" in fields
        return {
            security: replace(
                entry,
                last=ask_price,
                open=D("10.00"),
                previous_close=D("10.00"),
                bids=(BookLevel(1, ask_price - D("0.01"), D(1000)),) if want_book else (),
                asks=(BookLevel(1, ask_price, D(1000)),) if want_book else (),
            )
            if isinstance(entry, Quote)
            else entry
            for security, entry in orig_quotes(securities, deadline, fields=fields, stop=stop).items()
        }

    scene.market_capability.quotes = custom_quotes

    with scene.open() as s:
        uid = s.setup_unit("替换与竞争单元", 15000)

        def make_graph(shares: int, sec_code: str = "000001") -> dict:
            return {
                "nodes": [
                    {
                        "node_id": "entry",
                        "x": 0,
                        "y": 0,
                        "enabled": True,
                        "config": {
                            "kind": "trigger",
                            "name": "入口",
                            "schedule": {"mode": "manual"},
                            "run_seconds": 60,
                            "result_seconds": 60,
                            "plan_seconds": 60,
                        },
                    },
                    {
                        "node_id": "sec",
                        "x": 1,
                        "y": 0,
                        "enabled": True,
                        "config": {"kind": "securities", "securities": [{"market": "SZ", "code": sec_code}]},
                    },
                    {
                        "node_id": "buy",
                        "x": 2,
                        "y": 0,
                        "enabled": True,
                        "config": {
                            "kind": "trade",
                            "action": "buy",
                            "unit_scope": "fixed",
                            "unit_ids": [uid],
                            "sizing": {
                                "mode": "fixed_shares",
                                "value": {"kind": "constant", "value": shares, "unit": "shares"},
                            },
                            "rule": {
                                "priority": 0,
                                "pricing": {"mode": "counterparty", "rank": 1},
                                "confirmation": "manual",
                            },
                        },
                    },
                ],
                "edges": [
                    {
                        "edge_id": "e1",
                        "source_node_id": "entry",
                        "source_port_id": "start",
                        "target_node_id": "sec",
                        "target_port_id": "start",
                        "kind": "start",
                    },
                    {
                        "edge_id": "e2",
                        "source_node_id": "sec",
                        "source_port_id": "out",
                        "target_node_id": "buy",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                ],
            }

        wf = s.call("POST", "workflows", {"name": "计划替换流程"})
        wid, rev = wf["workflow_id"], wf["revision_id"]
        saved1 = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": make_graph(200)})
        rev = saved1["revision_id"]
        s.call("POST", f"workflows/{wid}/entries/entry/resume")
        s.call("PUT", f"workflows/{wid}/entries/entry/authorization", {"environment": "live", "authorized": True})

        r1 = s.run(wid, rev)
        (b1,) = s.call("GET", f"batches?run_id={r1}")["items"]
        (p1,) = s.call("GET", f"plans?batch_id={b1['batch_id']}")["items"]
        assert D(s.call("GET", f"units/{uid}")["reserved_cash"]) == D(0)

        scene.clock.at += timedelta(seconds=10)
        ask_price = D("10.40")
        r2 = s.run(wid, rev)
        (b2,) = s.call("GET", f"batches?run_id={r2}")["items"]
        assert s.call("GET", f"plans?batch_id={b2['batch_id']}")["items"] == []
        p1_after = s.call("GET", f"plans/{p1['plan_id']}")
        assert p1_after["status"] == "pending"
        assert p1_after["limit_price"] == p1["limit_price"]
        assert p1_after["deadline"] == p1["deadline"]

        saved2 = s.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": make_graph(400)})
        rev = saved2["revision_id"]
        r3 = s.run(wid, rev)
        (b3,) = s.call("GET", f"batches?run_id={r3}")["items"]
        (p2,) = s.call("GET", f"plans?batch_id={b3['batch_id']}")["items"]
        assert p2["shares"] == 400 and D(p2["limit_price"]) == D("10.40")
        assert p2["replaces_plan_id"] == p1["plan_id"]
        p1_replaced = s.call("GET", f"plans/{p1['plan_id']}")
        assert p1_replaced["status"] == "invalid" and p1_replaced["replaced_by_plan_id"] == p2["plan_id"]

        stale_resp = s.http.post(f"plans/{p1['plan_id']}/confirm")
        assert stale_resp.is_error
        assert scene.window.commands == []
        s.call("POST", f"plans/{p2['plan_id']}/cancel")

        scene.clock.at += timedelta(seconds=6)
        ask_price = D("10.00")
        wf_a = s.graph(
            {
                "sec": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                "buy": {
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [uid],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 1000, "unit": "shares"}},
                    "rule": {"priority": 0, "pricing": {"mode": "counterparty", "rank": 1}, "confirmation": "manual"},
                },
            },
            [("sec", "buy")],
            entries={"entry": ["sec"]},
        )
        wf_b = s.graph(
            {
                "sec": {"kind": "securities", "securities": [{"market": "SZ", "code": "000002"}]},
                "buy": {
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [uid],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 1000, "unit": "shares"}},
                    "rule": {"priority": 0, "pricing": {"mode": "counterparty", "rank": 1}, "confirmation": "manual"},
                },
            },
            [("sec", "buy")],
            entries={"entry": ["sec"]},
        )
        ra = s.run(*wf_a)
        rb = s.run(*wf_b)
        (pa,) = s.call("GET", f"plans?batch_id={s.call('GET', f'batches?run_id={ra}')['items'][0]['batch_id']}")[
            "items"
        ]
        (pb,) = s.call("GET", f"plans?batch_id={s.call('GET', f'batches?run_id={rb}')['items'][0]['batch_id']}")[
            "items"
        ]
        assert D(s.call("GET", f"units/{uid}")["reserved_cash"]) == D(0)

        barrier = Barrier(2, timeout=5)
        base_quotes = scene.market_capability.quotes

        def synced_quotes(
            securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop=None
        ) -> dict[Security, Any]:
            barrier.wait()
            return base_quotes(securities, deadline, fields=fields, stop=stop)

        monkeypatch.setattr(scene.market_capability, "quotes", synced_quotes)

        def confirm_one(pid: str):
            resp = s.http.post(f"plans/{pid}/confirm")
            if resp.is_success:
                return ("ok", resp.json())
            return ("rejected", resp.json())

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(confirm_one, (pa["plan_id"], pb["plan_id"])))

        monkeypatch.setattr(scene.market_capability, "quotes", base_quotes)
        ok_list = [o for o in outcomes if o[0] == "ok"]
        rej_list = [o for o in outcomes if o[0] == "rejected"]
        assert len(ok_list) == 1 and len(rej_list) == 1
        assert len(scene.window.commands) == 1
        loser_id = pb["plan_id"] if ok_list[0][1]["plan_id"] == pa["plan_id"] else pa["plan_id"]
        loser = s.call("GET", f"plans/{loser_id}")
        assert loser["status"] == "invalid"
        assert loser["shares"] == 1000 and D(loser["limit_price"]) == D("10.00")
        assert loser["reason"] and "不足" in loser["reason"]


def test_http_unknown_send_partial_fill_reopen_reconcile_and_inflight_serial(tmp_path) -> None:
    from tests.support.scenes import Scene
    from tests.support.terminal_fake import fill_fact, order_fact, position_fact

    scene = Scene(tmp_path / "ticket-275-reconcile")
    orig_quotes = scene.market_capability.quotes

    def custom_quotes(
        securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop=None
    ) -> dict[Security, Any]:
        want_book = "book" in fields
        return {
            security: replace(
                entry,
                last=D("10.00"),
                open=D("10.00"),
                previous_close=D("10.00"),
                bids=(BookLevel(1, D("9.99"), D(1000)),) if want_book else (),
                asks=(BookLevel(1, D("10.00"), D(1000)),) if want_book else (),
            )
            if isinstance(entry, Quote)
            else entry
            for security, entry in orig_quotes(securities, deadline, fields=fields, stop=stop).items()
        }

    scene.market_capability.quotes = custom_quotes
    day_str = scene.clock.at.astimezone(BEIJING).strftime("%Y%m%d")
    send_calls = 0

    orig_send = scene.window.send

    def timeout_send(request, gate):
        nonlocal send_calls
        send_calls += 1
        gate.dispatch(lambda: scene.window.commands.append(f"send-{send_calls}"))
        raise TimeoutError("终端发送回执超时")

    scene.window.send = timeout_send

    with scene.open() as s:
        uid = s.setup_unit("核对单元", 20000)
        wf_ref = s.graph(
            {
                "sec": {"kind": "securities", "securities": [{"market": "SZ", "code": "000001"}]},
                "buy": {
                    "kind": "trade",
                    "action": "buy",
                    "unit_scope": "fixed",
                    "unit_ids": [uid],
                    "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": 300, "unit": "shares"}},
                    "rule": {"priority": 0, "pricing": {"mode": "counterparty", "rank": 1}, "confirmation": "manual"},
                },
            },
            [("sec", "buy")],
            entries={"entry": ["sec"]},
        )
        r1 = s.run(*wf_ref)
        (b1,) = s.call("GET", f"batches?run_id={r1}")["items"]
        (p1,) = s.call("GET", f"plans?batch_id={b1['batch_id']}")["items"]

        order = s.call("POST", f"plans/{p1['plan_id']}/confirm")
        oid = order["order_id"]
        assert order["send_state"] == "possibly_sent" and order["reconciliation"] == "needs_evidence"
        assert send_calls == 1
        unit_after_send = s.call("GET", f"units/{uid}")
        assert D(unit_after_send["reserved_cash"]) == D(3005)
        assert unit_after_send["occupied_holding_quota"] == 1

        r2 = s.run(*wf_ref)
        (b2,) = s.call("GET", f"batches?run_id={r2}")["items"]
        assert s.call("GET", f"plans?batch_id={b2['batch_id']}")["items"] == []
        (skip2,) = s.call("GET", f"batches/{b2['batch_id']}/skips")["items"]
        assert skip2["blocking_order_id"] == oid

    scene.window.send = orig_send
    with scene.open() as s:
        assert send_calls == 1
        unit_reopened = s.call("GET", f"units/{uid}")
        assert D(unit_reopened["reserved_cash"]) == D(3005)

        scene.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "买入",
                "C-275",
                day_str,
                quantity=300,
                filled=100,
                price=10,
                status="已报",
                cancelled=0,
                amount=1000,
            ),
        )
        scene.window.fills = (
            fill_fact(
                "000001",
                "SZ",
                "买入",
                "C-275",
                day_str,
                filled_day=day_str,
                identity="F-275-1",
                quantity=100,
                amount=1000,
            ),
        )
        scene.window.holdings = (position_fact("000001", "SZ", "100", "0"),)
        scene.window.available_cash = D(16995)

        trade_day_iso = scene.clock.at.astimezone(BEIJING).date().isoformat()
        partial = s.call(
            "POST",
            f"orders/{oid}/evidence",
            {
                "evidence_id": "ev-275-partial",
                "order_id": oid,
                "external_order_id": "C-275",
                "observed_at": scene.clock.at.isoformat(),
                "trading_date": trade_day_iso,
                "source_reference": "券商对账单",
                "fact": "accepted",
                "cumulative_shares": 100,
                "cancelled_shares": None,
                "cumulative_amount": "1000",
                "fills": [
                    {
                        "fill_id": "F-275-1",
                        "order_id": oid,
                        "external_order_id": "C-275",
                        "trading_date": trade_day_iso,
                        "shares": 100,
                        "amount": "1000",
                    }
                ],
            },
        )
        assert partial["filled_shares"] == 100
        assert partial["termination"] == "open"
        assert partial["reconciliation"] == "tracking"
        assert D(partial["calculated_fee"]) == D(5)
        (pos,) = s.call("GET", f"positions?unit_id={uid}")["items"]
        assert pos["shares"] == 100
        assert D(s.call("GET", f"units/{uid}")["reserved_cash"]) > D(0)

        r3 = s.run(*wf_ref)
        (b3,) = s.call("GET", f"batches?run_id={r3}")["items"]
        assert s.call("GET", f"plans?batch_id={b3['batch_id']}")["items"] == []
        (skip3,) = s.call("GET", f"batches/{b3['batch_id']}/skips")["items"]
        assert skip3["blocking_order_id"] == oid

        scene.window.orders = (
            order_fact(
                "000001",
                "SZ",
                "买入",
                "C-275",
                day_str,
                quantity=300,
                filled=100,
                price=10,
                status="已撤",
                cancelled=200,
                amount=1000,
            ),
        )
        scene.window.available_cash = D("18994.99")
        terminal = s.call("POST", f"orders/{oid}/query")
        assert terminal["termination"] == "remainder_cancelled"
        assert terminal["reconciliation"] == "reconciled"
        assert D(s.call("GET", f"units/{uid}")["reserved_cash"]) == D(0)
        assert send_calls == 1

        r4 = s.run(*wf_ref)
        (b4,) = s.call("GET", f"batches?run_id={r4}")["items"]
        (p4,) = s.call("GET", f"plans?batch_id={b4['batch_id']}")["items"]
        assert p4["shares"] == 300 and p4["status"] == "pending"


def test_concurrent_replace_confirm_and_cancel_atomic_winner(tmp_path, monkeypatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from tests.unit.test_execution import Scene
    from tradedag.trading.models import Batch, Intent
    from tradedag.workflow.models import TradeSizing

    scene = Scene(tmp_path / "db-race")
    sec = Security("SH", "600001")
    pos = PositionKey("u", sec)

    def make_intent(iid: str, shares: int) -> Intent:
        return Intent(
            iid,
            f"res-{iid}",
            "node-a",
            0,
            pos,
            "buy",
            TradeSizing("fixed_shares", ConstantValue(float(shares), "shares")),
            TradeRule(0, Pricing("counterparty"), "manual"),
            scene.clock.at + timedelta(minutes=3),
        )

    (p1,) = scene.execution.plan_batch(Batch("b1", "wf", "r1", (make_intent("i1", 200),), 60))

    barrier = Barrier(2, timeout=3)
    orig_quote = scene.market.quote

    def synced_quote(security: Security, deadline: datetime):
        barrier.wait()
        return orig_quote(security, deadline)

    monkeypatch.setattr(scene.market, "quote", synced_quote)

    def do_confirm():
        try:
            return ("confirmed", scene.execution.confirm_plan(p1.plan_id))
        except Rejected as exc:
            return ("confirm_rejected", exc.problem)

    def do_replace():
        return ("replaced", scene.execution.plan_batch(Batch("b2", "wf", "r2", (make_intent("i2", 400),), 60)))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_confirm = pool.submit(do_confirm)
        f_replace = pool.submit(do_replace)
        c_res = f_confirm.result(timeout=5)
        r_res = f_replace.result(timeout=5)

    monkeypatch.setattr(scene.market, "quote", orig_quote)
    p1_final = scene.execution.get_plan(p1.plan_id)
    if c_res[0] == "confirmed":
        assert p1_final.status == "submitted"
        assert r_res[1] == ()
        assert len(scene.terminal.sent) == 1
        with scene.db.read() as tx:
            (skip,) = scene.execution.batch_skips_in_tx(tx, "b2")
        assert skip.blocking_order_id == c_res[1].order_id
    else:
        assert c_res[0] == "confirm_rejected"
        assert p1_final.status == "invalid"
        assert len(r_res[1]) == 1 and p1_final.replaced_by_plan_id == r_res[1][0].plan_id
        assert scene.terminal.sent == []
