from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from unittest.mock import Mock

import pytest
from tradedag_sdk import BEIJING, Rejected, Security

from tradedag.formula.models import FieldRefValue
from tradedag.watchlist.models import WatchlistMember, WatchlistSnapshotField
from tradedag.workflow.fields import (
    ADVICE_FIELD_SPECS,
    EVENT_FIELD_SPECS,
    FIELD_REGISTRY,
    MARKET_FIELD_SPECS,
    OPEN_ORDER_FIELD_SPECS,
    POSITION_FIELD_SPECS,
    SORT_FIELD_SPECS,
    SOURCE_FIELD_SPECS,
    TRADE_FIELD_SPECS,
    UNIT_FIELD_SPECS,
    WATCHLIST_FIELD_SPECS,
    FieldEvalContext,
    available_fields,
    evaluate_field_ref,
    extract_field_prefetch,
    field_catalog_payload,
)
from tradedag.workflow.models import (
    ComputedValue,
    Edge,
    Graph,
    ManualSchedule,
    Member,
    Node,
    PositionsNode,
    RouteNode,
    SortNode,
    SortTerm,
    TriggerNode,
)

SEC_A = Security("SZ", "000001", "平安银行")
NOW = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)


def test_field_registry_covers_all_static_namespaces_and_evaluators() -> None:
    all_specs = (
        *MARKET_FIELD_SPECS,
        *SOURCE_FIELD_SPECS,
        *ADVICE_FIELD_SPECS,
        *WATCHLIST_FIELD_SPECS,
        *UNIT_FIELD_SPECS,
        *POSITION_FIELD_SPECS,
        *TRADE_FIELD_SPECS,
        *OPEN_ORDER_FIELD_SPECS,
        *SORT_FIELD_SPECS,
        *EVENT_FIELD_SPECS,
    )
    assert len(FIELD_REGISTRY) == len(all_specs)
    assert len(MARKET_FIELD_SPECS) == 17
    assert len(FIELD_REGISTRY) >= 60
    for spec in all_specs:
        registered = FIELD_REGISTRY[(spec.namespace, spec.field)]
        assert registered is spec
        assert spec.label.strip()
        assert spec.expression_token.strip()
        assert callable(spec.evaluate)


def test_extract_field_prefetch_classifies_market_facts_and_ledger_dependencies() -> None:
    quote_prefetch = extract_field_prefetch(FieldRefValue("market", "last"))
    assert "last" in quote_prefetch.quote_fields
    assert quote_prefetch.live_quote is True

    fact_prefetch = extract_field_prefetch(FieldRefValue("market", "upper_limit"))
    assert "upper_limit" in fact_prefetch.fact_fields

    unit_prefetch = extract_field_prefetch(FieldRefValue("unit", "available_cash"))
    assert unit_prefetch.needs_unit is True

    trade_prefetch = extract_field_prefetch(FieldRefValue("trade", "today_buy_shares"))
    assert trade_prefetch.needs_fills is True

    open_order_prefetch = extract_field_prefetch(FieldRefValue("open_order", "inflight_buy_shares"))
    assert open_order_prefetch.needs_open_orders is True


def test_evaluate_field_ref_dispatches_static_and_dynamic_fields_in_memory() -> None:
    ctx = Mock(spec=FieldEvalContext)
    ctx.node_id = "route-1"
    ctx.now = NOW
    ctx.day = date(2026, 11, 20)
    ctx.ttl = 60

    member = Member(
        SEC_A,
        (),
        (),
        88.5,
        3,
        "sort-1",
        None,
        computed_fields=(ComputedValue("comp-1", "评分节点", "alpha_score", 42.25),),
        watchlist_snapshot=WatchlistMember(
            security=SEC_A,
            entered_at=NOW,
            entry_price=Decimal("10.50"),
            entry_price_problem=None,
            entry_quote_at=NOW,
            source_ids=("src-1",),
            entry_rank=2,
            entry_score=77.0,
            snapshot_fields=(WatchlistSnapshotField("snap_pe", 15.5, "number"),),
            updated_at=NOW,
        ),
    )

    sort_res = evaluate_field_ref(
        ctx, FieldRefValue("sort", "rank"), (member,), rank_data_backed=True, local_computed={}
    )
    assert sort_res[SEC_A].value == 3.0
    assert sort_res[SEC_A].problem is None

    comp_res = evaluate_field_ref(
        ctx, FieldRefValue("computed", "alpha_score"), (member,), rank_data_backed=True, local_computed={}
    )
    assert comp_res[SEC_A].value == 42.25
    assert comp_res[SEC_A].problem is None

    wl_res = evaluate_field_ref(
        ctx, FieldRefValue("watchlist", "entry_price"), (member,), rank_data_backed=True, local_computed={}
    )
    assert wl_res[SEC_A].value == 10.5
    assert wl_res[SEC_A].problem is None

    wl_custom = evaluate_field_ref(
        ctx, FieldRefValue("watchlist_field", "snap_pe"), (member,), rank_data_backed=True, local_computed={}
    )
    assert wl_custom[SEC_A].value == 15.5
    assert wl_custom[SEC_A].problem is None

    with pytest.raises(Rejected) as exc_info:
        evaluate_field_ref(
            ctx, FieldRefValue("sort", "nonexistent_field"), (member,), rank_data_backed=True, local_computed={}
        )
    assert exc_info.value.problem.code == "invalid"


def test_available_fields_and_catalog_payload_reflect_capabilities() -> None:
    graph = Graph(
        nodes=(
            Node("trig", 0.0, 0.0, True, TriggerNode("trigger", "入口", ManualSchedule("manual"))),
            Node("pos", 100.0, 0.0, True, PositionsNode("positions", ("u1",))),
            Node(
                "sort",
                200.0,
                0.0,
                True,
                SortNode("sort", "weighted", (SortTerm(FieldRefValue("market", "last"), "descending", 1),)),
            ),
            Node("rt", 300.0, 0.0, True, RouteNode("route", ())),
        ),
        edges=(
            Edge("e0", "trig", "start", "pos", "start", "start"),
            Edge("e1", "pos", "out", "sort", "in", "data"),
            Edge("e2", "sort", "out", "rt", "in", "data"),
        ),
    )
    fields = available_fields(graph, "rt")
    namespaces = {item.namespace for item in fields}
    assert {"market", "sort", "unit", "position", "trade", "open_order"} <= namespaces

    catalog = field_catalog_payload()
    assert len(catalog["node_types"]) == 15
    assert "fields" in catalog
    assert "language" in catalog
