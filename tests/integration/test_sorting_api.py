from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from tradedag_sdk import BookLevel, Quote, Security, Stamp

from tests.support.scenes import Scene
from tradedag.backtest._sql import StoredRoundPayload
from tradedag.backtest.models import (
    BacktestDailyPosition,
    BacktestDividendRecord,
    BacktestFillRecord,
    BacktestMatchingConfig,
    BacktestOrderRecord,
    BacktestRoundSummary,
    BacktestTaskStatus,
    LockedBacktestConfig,
    LockedBacktestWorkflowMeta,
    LockedBacktestWorkflowSnapshot,
    ReplayCancelRecord,
    ReplayRoundSummary,
)
from tradedag.backtest.runner import RecordedRoundTrace, port_members_from_round
from tradedag.formula.models import ConstantValue
from tradedag.kernel.types import BEIJING, HistoricalApproximations, PositionKey
from tradedag.platform.db import canonical_json
from tradedag.platform.db.tx_runtime import write_conn
from tradedag.trading.analytics.valuation import (
    OverviewLedgerSnapshot,
    _BuyLotReplay,
    _ClosedTradeRecord,
    query_overview_attributions,
    query_overview_buys,
    query_overview_closed_trades,
    query_overview_positions,
)
from tradedag.trading.models import (
    DEFAULT_SIMULATION_FEE,
    Batch,
    BookedFill,
    ExternalAllocation,
    ExternalFill,
    ExternalOrderRef,
    LedgerPosting,
    Lot,
    Order,
    OverviewClosedTrade,
    OverviewDistributions,
    OverviewExecutionFunnel,
    Plan,
    Pricing,
    SimulatedMatch,
    TerminalOrderEvidence,
    TradeRule,
    Unit,
    UnitConfig,
)
from tradedag.workflow.models import Graph, Member, NodeResult, PortResult, Run, ScheduleSkip
from tradedag.workflow.nodes import PortDelivery

D1 = date(2026, 4, 1)
D2 = date(2026, 4, 2)
D3 = date(2026, 4, 3)
T0 = datetime(2026, 4, 3, 10, 0, tzinfo=BEIJING)

SEC_A = Security("SH", "600001", "浦发银行")
SEC_B = Security("SZ", "000001", "平安银行")
SEC_C = Security("SZ", "300001", "特锐德")
BENCH_HS300 = Security("SH", "000300", "沪深300")


def _member(sec: Security) -> Member:
    return Member(
        subject=sec,
        source_ids=("s1",),
        evaluations=(),
        score=None,
        rank=None,
        sort_node_id=None,
        shares=None,
        problem=None,
    )


def _node_result(result_id: str, run_id: str, total: int, skipped_total: int) -> NodeResult:
    return NodeResult(
        result_id=result_id,
        run_id=run_id,
        node_id="n1",
        status="succeeded",
        total=total,
        deadline=T0,
        inputs=(),
        snapshot_ids=(),
        problem=None,
        skipped_total=skipped_total,
        ports=(PortResult(result_id, run_id, "n1", "out", "succeeded", total, skipped_total),),
    )


def _quote(sec: Security, last: Decimal, prev: Decimal = Decimal(10)) -> Quote:
    stamp = Stamp(f"q-{sec.code}", T0, T0, D3, "mem")
    return Quote(
        security=sec,
        stamp=stamp,
        last=last,
        open=prev,
        previous_close=prev,
        change_rate=(last - prev) / prev,
        bids=(BookLevel(1, last - Decimal("0.01"), Decimal(100)),),
        asks=(BookLevel(1, last + Decimal("0.01"), Decimal(100)),),
        book_stamp=stamp,
        high=last,
        low=last,
        volume_shares=Decimal(10000),
        amount=last * Decimal(10000),
        problems=(),
        iopv=None,
    )


def _posting(fill_id: str, order_id: str, sec: Security, day: date) -> LedgerPosting:
    return LedgerPosting(
        fill_id=fill_id,
        order_id=order_id,
        plan_id=f"p-{order_id}",
        unit_id="u1",
        cycle_id="c1",
        environment="simulated",
        security=sec,
        side="buy",
        trading_date=day,
        shares=100,
        amount=Decimal(1000),
        fee=Decimal(0),
        cost_removed=Decimal(0),
        batch_id="b1",
        main_node_id="n1",
        limit_price=Decimal(10),
        confirmation="auto",
        commission_rate=Decimal("0.0003"),
        minimum_commission=Decimal(5),
    )


def _sample_overview_snapshot() -> tuple[OverviewLedgerSnapshot, dict[Security, Quote]]:
    unit = Unit(
        unit_id="u1",
        config=UnitConfig(name="单元甲", max_holdings=5, max_single_position_pct=Decimal("0.5")),
        archived=False,
        cash=Decimal(100000),
        reserved_cash=Decimal(0),
        occupied_holding_quota=3,
        blockers=(),
        environment="simulated",
        cycle_id="c1",
    )
    buys = (
        _BuyLotReplay(
            fill_id="fb1",
            order_id="ob1",
            plan_id="pb1",
            unit_id="u1",
            unit_name="单元甲",
            environment="simulated",
            security=SEC_A,
            board_key="sh_main",
            board_label="沪市主板",
            workflow_id="wf1",
            workflow_name="图一",
            main_node_id="n1",
            main_node_name="买点",
            confirmation="auto",
            bought_date=D1,
            filled_at=T0 - timedelta(days=2),
            bought_shares=100,
            bought_cost=Decimal(1000),
            remaining_shares=0,
            remaining_amount=Decimal(0),
            remaining_fee=Decimal(0),
            sold_shares=100,
            sold_realized_pnl=Decimal(300),
            last_sold_date=D2,
        ),
        _BuyLotReplay(
            fill_id="fb2",
            order_id="ob2",
            plan_id="pb2",
            unit_id="u1",
            unit_name="单元甲",
            environment="simulated",
            security=SEC_B,
            board_key="sz_main",
            board_label="深市主板",
            workflow_id="wf1",
            workflow_name="图一",
            main_node_id="n1",
            main_node_name="买点",
            confirmation="auto",
            bought_date=D2,
            filled_at=T0 - timedelta(days=1),
            bought_shares=100,
            bought_cost=Decimal(1000),
            remaining_shares=0,
            remaining_amount=Decimal(0),
            remaining_fee=Decimal(0),
            sold_shares=100,
            sold_realized_pnl=Decimal(-100),
            last_sold_date=D3,
        ),
        _BuyLotReplay(
            fill_id="fb3",
            order_id="ob3",
            plan_id="pb3",
            unit_id="u1",
            unit_name="单元甲",
            environment="simulated",
            security=SEC_C,
            board_key="chinext",
            board_label="创业板",
            workflow_id="wf1",
            workflow_name="图一",
            main_node_id="n1",
            main_node_name="买点",
            confirmation="auto",
            bought_date=D3,
            filled_at=T0,
            bought_shares=100,
            bought_cost=Decimal(1000),
            remaining_shares=100,
            remaining_amount=Decimal(1000),
            remaining_fee=Decimal(0),
        ),
    )
    closed = (
        _ClosedTradeRecord(
            view=OverviewClosedTrade(
                fill_id="fc1",
                order_id="oc1",
                plan_id="pc1",
                unit_id="u1",
                unit_name="单元甲",
                environment="simulated",
                security=SEC_A,
                board="沪市主板",
                trading_date=D1,
                buy_date=D1,
                holding_days=1,
                holding_trading_days=1,
                buy_workflow_id="wf1",
                buy_workflow_name="图一",
                sell_workflow_id="wf1",
                sell_workflow_name="图一",
                sell_node_id="n2",
                sell_node_name="卖点",
                shares=100,
                cost=Decimal(1000),
                proceeds=Decimal(1300),
                fee=Decimal(0),
                realized_pnl=Decimal(300),
                return_rate=Decimal("0.3"),
            ),
            board_key="sh_main",
            buy_filled_at=T0,
            confirmation="auto",
            buy_confirmation="auto",
        ),
        _ClosedTradeRecord(
            view=OverviewClosedTrade(
                fill_id="fc2",
                order_id="oc2",
                plan_id="pc2",
                unit_id="u1",
                unit_name="单元甲",
                environment="simulated",
                security=SEC_B,
                board="深市主板",
                trading_date=D2,
                buy_date=D1,
                holding_days=2,
                holding_trading_days=2,
                buy_workflow_id="wf1",
                buy_workflow_name="图一",
                sell_workflow_id="wf1",
                sell_workflow_name="图一",
                sell_node_id="n2",
                sell_node_name="卖点",
                shares=100,
                cost=Decimal(1000),
                proceeds=Decimal(900),
                fee=Decimal(0),
                realized_pnl=Decimal(-100),
                return_rate=Decimal("-0.1"),
            ),
            board_key="sz_main",
            buy_filled_at=T0,
            confirmation="auto",
            buy_confirmation="auto",
        ),
        _ClosedTradeRecord(
            view=OverviewClosedTrade(
                fill_id="fc3",
                order_id="oc3",
                plan_id="pc3",
                unit_id="u1",
                unit_name="单元甲",
                environment="simulated",
                security=SEC_C,
                board="创业板",
                trading_date=D3,
                buy_date=D1,
                holding_days=3,
                holding_trading_days=3,
                buy_workflow_id="wf1",
                buy_workflow_name="图一",
                sell_workflow_id="wf1",
                sell_workflow_name="图一",
                sell_node_id="n2",
                sell_node_name="卖点",
                shares=100,
                cost=Decimal(0),
                proceeds=Decimal(0),
                fee=Decimal(0),
                realized_pnl=Decimal(0),
                return_rate=None,
            ),
            board_key="chinext",
            buy_filled_at=T0,
            confirmation="auto",
            buy_confirmation="auto",
        ),
    )
    active_lots = (
        Lot("l1", PositionKey("u1", SEC_A), D1, 100, Decimal(1000), Decimal(0), "fb1"),
        Lot("l2", PositionKey("u1", SEC_B), D2, 100, Decimal(1000), Decimal(0), "fb2"),
        Lot("l3", PositionKey("u1", SEC_C), D3, 100, Decimal(1000), Decimal(0), "fb3"),
    )
    postings = (
        _posting("fb1", "ob1", SEC_A, D1),
        _posting("fb1b", "ob1b", SEC_A, D1),
        _posting("fb2", "ob2", SEC_B, D2),
        _posting("fb3", "ob3", SEC_C, D3),
    )
    snapshot = OverviewLedgerSnapshot(
        today=date(2026, 4, 10),
        units=(unit,),
        unit_map={"u1": unit},
        workflow_names={"wf1": "图一"},
        node_names={("wf1", "n1"): "买点", ("wf1", "n2"): "卖点"},
        scoped_postings=postings,
        posting_workflow={},
        scoped_buys=buys,
        scoped_closed=closed,
        all_buys_by_fill={b.fill_id: b for b in buys},
        active_lots=active_lots,
        sell_reserved_by_pos={},
        needed_securities=(SEC_A, SEC_B, SEC_C),
        capital_base=Decimal(100000),
        equity_curve=(),
        max_drawdown_amount=Decimal(0),
        max_drawdown=None,
        max_drawdown_days=0,
        current_drawdown_amount=Decimal(0),
        distributions=OverviewDistributions(
            return_buckets=(),
            holding_days_buckets=(),
            session_buckets=(),
            weekday_buckets=(),
            monthly_pnl=(),
        ),
        execution_funnel=OverviewExecutionFunnel(
            intent_count=0,
            skipped_intent_count=0,
            plan_count=0,
            pending_plan_count=0,
            expired_plan_count=0,
            cancelled_plan_count=0,
            replaced_plan_count=0,
            other_invalid_plan_count=0,
            submitted_order_count=0,
            filled_order_count=0,
            partial_cancelled_order_count=0,
            rejected_order_count=0,
            open_order_count=0,
            fill_rate=None,
            avg_slippage_bps=None,
            buy_slippage_bps=None,
            sell_slippage_bps=None,
            slippage_sample_count=0,
            top_skip_reasons=(),
            confirmation_stats=(),
        ),
        today_realized_pnl=Decimal(0),
        workflow_filter=None,
    )
    quotes = {
        SEC_A: _quote(SEC_A, Decimal(15), Decimal(10)),
        SEC_B: _quote(SEC_B, Decimal(8), Decimal(10)),
    }
    return snapshot, quotes


def test_overview_sorting_and_nulls_last() -> None:
    snap, quotes = _sample_overview_snapshot()

    for key in ("market_value", "unrealized_pnl", "unrealized_return", "today_pnl"):
        desc, _ = query_overview_positions(snap, quotes, None, None, sort=key, order="desc")
        asc, _ = query_overview_positions(snap, quotes, None, None, sort=key, order="asc")
        assert [p.security.code for p in desc] == ["600001", "000001", "300001"]
        assert [p.security.code for p in asc] == ["000001", "600001", "300001"]

    hd_desc, _ = query_overview_positions(snap, quotes, None, None, sort="holding_days", order="desc")
    hd_asc, _ = query_overview_positions(snap, quotes, None, None, sort="holding_days", order="asc")
    assert [p.security.code for p in hd_desc] == ["600001", "000001", "300001"]
    assert [p.security.code for p in hd_asc] == ["300001", "000001", "600001"]

    buys_d_desc, _ = query_overview_buys(snap, quotes, None, None, sort="date", order="desc")
    buys_d_asc, _ = query_overview_buys(snap, quotes, None, None, sort="date", order="asc")
    assert [b.fill_id for b in buys_d_desc] == ["fb3", "fb2", "fb1"]
    assert [b.fill_id for b in buys_d_asc] == ["fb1", "fb2", "fb3"]

    for bkey in ("pnl", "return_rate"):
        b_desc, _ = query_overview_buys(snap, quotes, None, None, sort=bkey, order="desc")
        b_asc, _ = query_overview_buys(snap, quotes, None, None, sort=bkey, order="asc")
        assert [b.fill_id for b in b_desc] == ["fb1", "fb2", "fb3"]
        assert [b.fill_id for b in b_asc] == ["fb2", "fb1", "fb3"]

    c_d_desc, _ = query_overview_closed_trades(snap, sort="date", order="desc")
    c_d_asc, _ = query_overview_closed_trades(snap, sort="date", order="asc")
    assert [c.fill_id for c in c_d_desc] == ["fc3", "fc2", "fc1"]
    assert [c.fill_id for c in c_d_asc] == ["fc1", "fc2", "fc3"]

    c_pnl_desc, _ = query_overview_closed_trades(snap, sort="realized_pnl", order="desc")
    c_pnl_asc, _ = query_overview_closed_trades(snap, sort="realized_pnl", order="asc")
    assert [c.fill_id for c in c_pnl_desc] == ["fc1", "fc3", "fc2"]
    assert [c.fill_id for c in c_pnl_asc] == ["fc2", "fc3", "fc1"]

    c_ret_desc, total_ret = query_overview_closed_trades(snap, sort="return_rate", order="desc", offset=1, limit=2)
    c_ret_asc, _ = query_overview_closed_trades(snap, sort="return_rate", order="asc")
    assert total_ret == 3
    assert [c.fill_id for c in c_ret_desc] == ["fc2", "fc3"]
    assert [c.fill_id for c in c_ret_asc] == ["fc2", "fc1", "fc3"]

    a_tp_desc, _ = query_overview_attributions(
        snap, quotes, None, None, dimension="security", sort="total_pnl", order="desc"
    )
    a_tp_asc, _ = query_overview_attributions(
        snap, quotes, None, None, dimension="security", sort="total_pnl", order="asc"
    )
    assert [r.security.code for r in a_tp_desc if r.security] == ["600001", "000001", "300001"]
    assert [r.security.code for r in a_tp_asc if r.security] == ["000001", "600001", "300001"]

    a_rp_desc, _ = query_overview_attributions(
        snap, quotes, None, None, dimension="security", sort="realized_pnl", order="desc"
    )
    a_rp_asc, _ = query_overview_attributions(
        snap, quotes, None, None, dimension="security", sort="realized_pnl", order="asc"
    )
    assert [r.security.code for r in a_rp_desc if r.security] == ["600001", "300001", "000001"]
    assert [r.security.code for r in a_rp_asc if r.security] == ["000001", "300001", "600001"]

    a_wr_desc, _ = query_overview_attributions(
        snap, quotes, None, None, dimension="security", sort="win_rate", order="desc"
    )
    a_wr_asc, _ = query_overview_attributions(
        snap, quotes, None, None, dimension="security", sort="win_rate", order="asc"
    )
    assert [r.security.code for r in a_wr_desc if r.security] == ["600001", "000001", "300001"]
    assert [r.security.code for r in a_wr_asc if r.security] == ["000001", "300001", "600001"]

    from dataclasses import replace

    snap_no_c_close = replace(snap, scoped_closed=snap.scoped_closed[:2])
    a_wr_null_desc, _ = query_overview_attributions(
        snap_no_c_close, quotes, None, None, dimension="security", sort="win_rate", order="desc"
    )
    a_wr_null_asc, _ = query_overview_attributions(
        snap_no_c_close, quotes, None, None, dimension="security", sort="win_rate", order="asc"
    )
    assert [r.security.code for r in a_wr_null_desc if r.security] == ["600001", "000001", "300001"]
    assert [r.security.code for r in a_wr_null_asc if r.security] == ["000001", "600001", "300001"]

    a_tc_desc, _ = query_overview_attributions(
        snap, quotes, None, None, dimension="security", sort="trade_count", order="desc"
    )
    a_tc_asc, _ = query_overview_attributions(
        snap, quotes, None, None, dimension="security", sort="trade_count", order="asc"
    )
    assert [r.security.code for r in a_tc_desc if r.security] == ["600001", "000001", "300001"]
    assert [r.security.code for r in a_tc_asc if r.security] == ["000001", "300001", "600001"]


def test_backtest_sorting_and_nulls_last_http(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "wb_bt_sort")
    locked_cfg = LockedBacktestConfig(
        workflows=(LockedBacktestWorkflowMeta("wf1", "图一", "rev1", "revision"),),
        formula_snapshots=(),
        units=(),
        manual_schedules={},
        matching=BacktestMatchingConfig(),
        approximations=HistoricalApproximations(),
        benchmark_security=BENCH_HS300,
        retain_all_node_traces=True,
    )
    locked_wf = (LockedBacktestWorkflowSnapshot("wf1", "图一", "rev1", "revision", Graph(nodes=(), edges=())),)
    specs: tuple[
        tuple[str, BacktestTaskStatus, int, date, tuple[str | None, str | None, str | None, str | None, str | None]],
        ...,
    ] = (
        ("bt-1", "completed", 1, D3, ("10.0", "20.0", "5.0", "1.2", "110000")),
        ("bt-2", "completed", 2, D1, ("-5.0", "-8.0", "15.0", "-0.4", "95000")),
        ("bt-3", "completed", 3, D2, ("25.0", "50.0", "2.0", "2.5", "125000")),
        ("bt-4", "queued", 4, D1, (None, None, None, None, None)),
    )
    with scene.open(plugin_available=False) as s:
        assert isinstance(s.http.app, FastAPI)
        store = s.http.app.state.backtests._store
        assert store.path is not None
        for rid, status, minute, start_day, _ in specs:
            store.create_task(
                report_id=rid,
                name=rid,
                notes="",
                origin="formal",
                status=status,
                created_at=T0 + timedelta(minutes=minute),
                start_date=start_day,
                end_date=D3,
                total_days=1,
                initial_capital=Decimal(100000),
                locked_config=locked_cfg,
                locked_workflows=locked_wf,
            )
        with closing(sqlite3.connect(store.path)) as conn:
            for rid, _, _, _, (ret, cagr, dd, sharpe, eq) in specs:
                conn.execute(
                    "UPDATE backtest_reports SET total_return=?, cagr=?, max_drawdown=?, "
                    "sharpe_ratio=?, ending_equity=? WHERE report_id=?",
                    (ret, cagr, dd, sharpe, eq, rid),
                )
            dummy_order = Order(
                "bo1",
                "bp1",
                None,
                "terminal_received",
                "accepted",
                "filled",
                "none",
                100,
                Decimal(1000),
                Decimal(5),
                "reconciled",
                "simulated",
            )
            for seq, oid in ((1, "bo1"), (2, "bo2")):
                ord_rec = BacktestOrderRecord(
                    oid,
                    "bp1",
                    "bb1",
                    "wf1",
                    "图一",
                    "r1",
                    "n1",
                    "u1",
                    "单元",
                    SEC_A,
                    "buy",
                    D1,
                    T0,
                    Decimal(10),
                    100,
                    Decimal(5),
                    dummy_order,
                    impediments=None,
                )
                fill_rec = BacktestFillRecord(
                    f"bf{seq}",
                    "",
                    oid,
                    "bp1",
                    "bb1",
                    "wf1",
                    "r1",
                    "n1",
                    "c1",
                    "simulated",
                    PositionKey("u1", SEC_A),
                    "buy",
                    D1,
                    T0,
                    100,
                    Decimal(10),
                    Decimal(1000),
                    Decimal(5),
                    None,
                    Decimal(0),
                    (),
                )
                cancel_rec = ReplayCancelRecord(
                    cancel_id=f"bc{seq}",
                    run_id="r1",
                    workflow_id="wf1",
                    node_id="n1",
                    order_id=oid,
                    unit_id="u1",
                    security=SEC_A,
                    side="buy",
                    requested_at=T0,
                    outcome="confirmed",
                    cancelled_shares=0,
                )
                div_rec = BacktestDividendRecord(
                    f"bd{seq}", "u1", SEC_A, D1, 100, Decimal(1), Decimal(0), Decimal(10), 0
                )
                pos_rec = BacktestDailyPosition(
                    D1,
                    "u1",
                    "单元",
                    SEC_A,
                    100 * seq,
                    100,
                    Decimal(10),
                    Decimal(10),
                    Decimal(1000 * seq),
                    Decimal(0),
                    Decimal(0),
                    Decimal(1),
                    D1,
                    1,
                )
                rnd_sum = BacktestRoundSummary(
                    f"r{seq}",
                    seq,
                    "wf1",
                    "图一",
                    "rev1",
                    D1,
                    T0,
                    "e1",
                    "入口",
                    "manual",
                    "succeeded",
                    1,
                    1,
                    0,
                    0,
                    0,
                    True,
                    "available",
                    issue_node_count=1,
                )
                run_obj = Run(f"r{seq}", "wf1", "rev1", "e1", ("n1",), 60, 60, 60, f"t{seq}", T0, T0, T0, "succeeded")
                payload = StoredRoundPayload(
                    run=run_obj,
                    trigger_kind="manual",
                    snapshot_ids=(),
                    node_results=(_node_result(f"nr{seq}", f"r{seq}", 2, 1),),
                )
                conn.execute(
                    "INSERT INTO backtest_orders VALUES (?,?,?,?,?,?,?,?)",
                    ("bt-1", seq, oid, "u1", D1.isoformat(), "buy", canonical_json(ord_rec), "[]"),
                )
                conn.execute(
                    "INSERT INTO backtest_fills VALUES (?,?,?,?,?,?,?,?)",
                    ("bt-1", seq, f"bf{seq}", oid, "u1", D1.isoformat(), "buy", canonical_json(fill_rec)),
                )
                conn.execute(
                    "INSERT INTO backtest_cancels VALUES (?,?,?,?,?)",
                    ("bt-1", seq, "u1", D1.isoformat(), canonical_json(cancel_rec)),
                )
                conn.execute(
                    "INSERT INTO backtest_dividends VALUES (?,?,?,?,?)",
                    ("bt-1", seq, "u1", D1.isoformat(), canonical_json(div_rec)),
                )
                conn.execute(
                    "INSERT INTO backtest_daily_positions VALUES (?,?,?,?,?)",
                    ("bt-1", seq, D1.isoformat(), "u1", canonical_json(pos_rec)),
                )
                conn.execute(
                    "INSERT INTO backtest_rounds VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        "bt-1",
                        seq,
                        f"r{seq}",
                        "wf1",
                        "e1",
                        D1.isoformat(),
                        1,
                        "available",
                        canonical_json(rnd_sum),
                        canonical_json(payload),
                    ),
                )
            delivered = (_member(SEC_A), _member(SEC_B), _member(SEC_C))
            skipped = (_member(SEC_A), _member(SEC_B))
            conn.execute(
                "INSERT INTO backtest_round_port_members VALUES (?,?,?,?,?,?)",
                ("bt-1", "r1", "n1", "out", canonical_json(delivered), canonical_json(skipped)),
            )
            conn.commit()

        assert [r["report_id"] for r in s.call("GET", "backtests")["items"]] == ["bt-4", "bt-3", "bt-2", "bt-1"]
        assert [r["report_id"] for r in s.call("GET", "backtests?sort=created_at&order=asc")["items"]] == [
            "bt-1",
            "bt-2",
            "bt-3",
            "bt-4",
        ]
        assert [r["report_id"] for r in s.call("GET", "backtests?sort=start_date&order=desc")["items"]] == [
            "bt-1",
            "bt-3",
            "bt-4",
            "bt-2",
        ]
        assert [r["report_id"] for r in s.call("GET", "backtests?sort=start_date&order=asc")["items"]] == [
            "bt-2",
            "bt-4",
            "bt-3",
            "bt-1",
        ]

        for metric in ("total_return", "cagr", "sharpe_ratio", "ending_equity"):
            assert [r["report_id"] for r in s.call("GET", f"backtests?sort={metric}&order=desc")["items"]] == [
                "bt-3",
                "bt-1",
                "bt-2",
                "bt-4",
            ]
            assert [r["report_id"] for r in s.call("GET", f"backtests?sort={metric}&order=asc")["items"]] == [
                "bt-2",
                "bt-1",
                "bt-3",
                "bt-4",
            ]
        assert [r["report_id"] for r in s.call("GET", "backtests?sort=max_drawdown&order=desc")["items"]] == [
            "bt-2",
            "bt-1",
            "bt-3",
            "bt-4",
        ]
        assert [r["report_id"] for r in s.call("GET", "backtests?sort=max_drawdown&order=asc")["items"]] == [
            "bt-3",
            "bt-1",
            "bt-2",
            "bt-4",
        ]

        paged = s.call("GET", "backtests?sort=total_return&order=asc&offset=1&limit=2")
        assert paged["total"] == 4
        assert [r["report_id"] for r in paged["items"]] == ["bt-1", "bt-3"]

        assert [r["order_id"] for r in s.call("GET", "backtests/bt-1/orders")["items"]] == ["bo1", "bo2"]
        assert [r["order_id"] for r in s.call("GET", "backtests/bt-1/orders?order=desc")["items"]] == ["bo2", "bo1"]
        assert [r["fill_id"] for r in s.call("GET", "backtests/bt-1/fills")["items"]] == ["bf1", "bf2"]
        assert [r["fill_id"] for r in s.call("GET", "backtests/bt-1/fills?order=desc")["items"]] == ["bf2", "bf1"]
        assert [r["cancel_id"] for r in s.call("GET", "backtests/bt-1/cancels")["items"]] == ["bc1", "bc2"]
        assert [r["cancel_id"] for r in s.call("GET", "backtests/bt-1/cancels?order=desc")["items"]] == ["bc2", "bc1"]
        assert [r["dividend_id"] for r in s.call("GET", "backtests/bt-1/dividends")["items"]] == ["bd1", "bd2"]
        assert [r["dividend_id"] for r in s.call("GET", "backtests/bt-1/dividends?order=desc")["items"]] == [
            "bd2",
            "bd1",
        ]
        assert [r["shares"] for r in s.call("GET", "backtests/bt-1/positions")["items"]] == [100, 200]
        assert [r["shares"] for r in s.call("GET", "backtests/bt-1/positions?order=desc")["items"]] == [200, 100]
        assert [r["run_id"] for r in s.call("GET", "backtests/bt-1/runs")["items"]] == ["r1", "r2"]
        assert [r["run_id"] for r in s.call("GET", "backtests/bt-1/runs?order=desc")["items"]] == ["r2", "r1"]

        base_port = "backtests/bt-1/runs/r1/nodes/n1/ports/out"
        assert [m["subject"]["code"] for m in s.call("GET", f"{base_port}/members")["items"]] == [
            "600001",
            "000001",
            "300001",
        ]
        assert [
            m["subject"]["code"] for m in s.call("GET", f"{base_port}/members?order=desc&offset=0&limit=2")["items"]
        ] == [
            "300001",
            "000001",
        ]
        assert [m["subject"]["code"] for m in s.call("GET", f"{base_port}/skipped-members")["items"]] == [
            "600001",
            "000001",
        ]
        assert [m["subject"]["code"] for m in s.call("GET", f"{base_port}/skipped-members?order=desc")["items"]] == [
            "000001",
            "600001",
        ]

    trace = RecordedRoundTrace(
        summary=ReplayRoundSummary(
            run_id="r1",
            sequence=1,
            workflow_id="wf1",
            revision_id="rev1",
            trading_date=D1,
            virtual_time=T0,
            entry_id="e1",
            entry_name="入口",
            trigger_kind="manual",
            status="succeeded",
            plan_count=0,
            submitted_order_count=0,
            skip_count=0,
            cancel_request_count=0,
            watchlist_change_count=0,
            has_trade_action=False,
            problem=None,
        ),
        run=Run("r1", "wf1", "rev1", "e1", ("n1",), 60, 60, 60, "t1", T0, T0, T0, "succeeded"),
        workflow_id="wf1",
        revision_id="rev1",
        graph=Graph(nodes=(), edges=()),
        formula_snapshots=(),
        node_results=(_node_result("nr1", "r1", 3, 0),),
        port_deliveries={
            ("n1", "out"): PortDelivery("out", delivered=(_member(SEC_A), _member(SEC_B), _member(SEC_C)), skipped=())
        },
        plans=(),
        skips=(),
        trace_skips=(),
        order_ids=(),
        cancels=(),
        watchlist_diffs=(),
    )
    assert [m.security.code for m in port_members_from_round(trace, "n1", "out", order="asc", fetched_at=T0).items] == [
        "600001",
        "000001",
        "300001",
    ]
    assert [
        m.security.code
        for m in port_members_from_round(trace, "n1", "out", order="desc", offset=0, limit=2, fetched_at=T0).items
    ] == ["300001", "000001"]


def test_execution_sorting_http(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "wb_exec_sort")
    with scene.open(plugin_available=False) as s:
        assert isinstance(s.http.app, FastAPI)
        execution = s.http.app.state.execution
        store = execution.store
        rule = TradeRule(
            priority=1,
            pricing=Pricing(mode="value", value=ConstantValue(10.0, "yuan")),
            confirmation="manual",
            shortage_policy="skip",
        )
        with execution.uow.write() as tx:
            store.save_batch(tx, Batch("b1", "wf1", "r1", ()))
            for idx, sec in enumerate((SEC_A, SEC_B, SEC_C), start=1):
                plan = Plan(
                    f"p{idx}",
                    "b1",
                    (),
                    "n1",
                    PositionKey("u1", sec),
                    "buy",
                    Decimal(10),
                    100,
                    Decimal(5),
                    DEFAULT_SIMULATION_FEE,
                    rule,
                    (),
                    T0,
                    T0 + timedelta(minutes=1),
                    "submitted",
                    None,
                    "c1",
                    "simulated",
                )
                order = Order(
                    f"o{idx}",
                    f"p{idx}",
                    None,
                    "terminal_received",
                    "accepted",
                    "filled",
                    "none",
                    100,
                    Decimal(1000),
                    Decimal(5),
                    "reconciled",
                    "simulated",
                )
                store.save_plan(tx, plan)
                store.save_order(tx, order)
                store.insert_origin(tx, order.order_id, D1)
            # Non-monotonic (time, price=amount/shares, shares, amount) plus shares=0 edge case:
            # f1: price=10, shares=100, amount=1000
            # f2: price=30, shares=150, amount=4500
            # f3: price=20, shares=200, amount=4000
            # f0: price=None (shares=0), shares=0, amount=0
            store.save_fill(tx, BookedFill("f1", "o1", "e1", D1, 100, Decimal(1000), broker_fill_id="bf1"))
            store.save_fill(tx, BookedFill("f2", "o1", "e1", D1, 150, Decimal(4500), broker_fill_id="bf2"))
            store.save_fill(tx, BookedFill("f3", "o1", "e1", D1, 200, Decimal(4000), broker_fill_id="bf3"))
            store.save_fill(tx, BookedFill("f0", "o1", "e1", D1, 0, Decimal(0), broker_fill_id="bf0"))
            for idx in (1, 2, 3):
                store.save_sim_match(
                    tx,
                    SimulatedMatch(
                        f"m{idx}",
                        "o1",
                        "continuous",
                        "filled",
                        None,
                        T0,
                        T0 + timedelta(seconds=idx),
                        None,
                        None,
                        None,
                        (),
                    ),
                )
                store.save_evidence(
                    tx,
                    TerminalOrderEvidence(
                        f"ev{idx}",
                        "o1",
                        None,
                        T0 + timedelta(seconds=idx),
                        D1,
                        f"ref{idx}",
                        "accepted",
                        None,
                        None,
                        (),
                        None,
                        False,
                    ),
                )

        assert [o["order_id"] for o in s.call("GET", "orders")["items"]] == ["o1", "o2", "o3"]
        assert [o["order_id"] for o in s.call("GET", "orders?order=desc")["items"]] == ["o3", "o2", "o1"]

        assert [f["fill_id"] for f in s.call("GET", "fills")["items"]] == ["f0", "f3", "f2", "f1"]
        assert [f["fill_id"] for f in s.call("GET", "fills?sort=time&order=asc")["items"]] == ["f1", "f2", "f3", "f0"]
        assert [f["fill_id"] for f in s.call("GET", "fills?sort=price&order=desc")["items"]] == ["f2", "f3", "f1", "f0"]
        assert [f["fill_id"] for f in s.call("GET", "fills?sort=price&order=asc")["items"]] == ["f1", "f3", "f2", "f0"]
        assert [f["fill_id"] for f in s.call("GET", "fills?sort=shares&order=desc")["items"]] == [
            "f3",
            "f2",
            "f1",
            "f0",
        ]
        assert [f["fill_id"] for f in s.call("GET", "fills?sort=shares&order=asc")["items"]] == ["f0", "f1", "f2", "f3"]
        assert [f["fill_id"] for f in s.call("GET", "fills?sort=amount&order=desc")["items"]] == [
            "f2",
            "f3",
            "f1",
            "f0",
        ]
        assert [f["fill_id"] for f in s.call("GET", "fills?sort=amount&order=asc")["items"]] == ["f0", "f1", "f3", "f2"]

        assert [f["fill_id"] for f in s.call("GET", "orders/o1/fills")["items"]] == ["f1", "f2", "f3", "f0"]
        assert [f["fill_id"] for f in s.call("GET", "orders/o1/fills?order=desc&offset=0&limit=2")["items"]] == [
            "f0",
            "f3",
        ]
        assert [m["match_id"] for m in s.call("GET", "orders/o1/matches")["items"]] == ["m1", "m2", "m3"]
        assert [m["match_id"] for m in s.call("GET", "orders/o1/matches?order=desc")["items"]] == ["m3", "m2", "m1"]
        assert [e["evidence_id"] for e in s.call("GET", "orders/o1/evidence")["items"]] == ["ev1", "ev2", "ev3"]
        assert [e["evidence_id"] for e in s.call("GET", "orders/o1/evidence?order=desc")["items"]] == [
            "ev3",
            "ev2",
            "ev1",
        ]


def test_portfolio_workflows_backups_formulas_sorting_http(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "wb_misc_sort")
    with scene.open(plugin_available=False) as s:
        assert isinstance(s.http.app, FastAPI)
        ledger = s.http.app.state.ledger
        wf_service = s.http.app.state.workflows
        admin = s.http.app.state.admin

        u1 = s.call(
            "POST",
            "units",
            {"environment": "simulated", "name": "模拟一", "max_holdings": 5, "initial_cash": "100000"},
        )
        uid = u1["unit_id"]
        c1_id = u1["cycle_id"]
        u1_reset = s.call("POST", f"units/{uid}/reset", {"cycle_id": c1_id, "initial_cash": "200000"})
        c2_id = u1_reset["cycle_id"]

        with ledger.uow.write() as tx:
            conn = write_conn(tx)
            conn.execute(
                "INSERT INTO wb_lot VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                ("l1", uid, "SH", "600001", "浦发", D2.isoformat(), 300, "3000", "5", None),
            )
            conn.execute(
                "INSERT INTO wb_lot VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                ("l2", uid, "SZ", "000001", "平安", D1.isoformat(), 100, "5000", "5", None),
            )
            conn.execute(
                "INSERT INTO wb_lot VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                ("l3", uid, "SZ", "300001", "特锐德", D3.isoformat(), 200, "2000", "5", None),
            )
            conn.execute(
                "INSERT INTO wb_reservation VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("rs1", "ord1", "pl1", "{}", uid, "SH", "600001", "浦发", "3000", 0, "active", c2_id),
            )
            conn.execute(
                "INSERT INTO wb_reservation VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("rs2", "ord2", "pl2", "{}", uid, "SZ", "000001", "平安", "1000", 50, "active", c2_id),
            )
            conn.execute(
                "INSERT INTO wb_reservation VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("rs3", "ord3", "pl3", "{}", uid, "SZ", "300001", "特锐德", "2000", 100, "active", c2_id),
            )
            for idx, fid in ((1, "ex1"), (2, "ex2")):
                ef = ExternalFill(
                    reference=ExternalOrderRef("acc1", D1, f"c{idx}"),
                    fill_date=D1,
                    fill_id=fid,
                    security=SEC_A,
                    side="buy",
                    quantity=100,
                    amount=Decimal(1000),
                    occurred_at=T0 + timedelta(minutes=idx),
                )
                alloc = ExternalAllocation(
                    unit_id=uid,
                    shares=100,
                    amount=Decimal(1000),
                    calculated_fee=Decimal(5),
                    cash_delta=Decimal(-1005),
                )
                conn.execute(
                    "INSERT INTO wb_external_fill VALUES (?,?,?)",
                    (fid, canonical_json(ef), canonical_json((alloc,))),
                )

        assert [c["cycle_id"] for c in s.call("GET", f"units/{uid}/cycles")["items"]] == [c2_id, c1_id]
        assert [c["cycle_id"] for c in s.call("GET", f"units/{uid}/cycles?order=asc")["items"]] == [c1_id, c2_id]

        assert [
            p["position"]["security"]["code"]
            for p in s.call("GET", f"positions?unit_id={uid}&sort=security&order=asc")["items"]
        ] == ["600001", "000001", "300001"]
        assert [
            p["position"]["security"]["code"]
            for p in s.call("GET", f"positions?unit_id={uid}&sort=security&order=desc")["items"]
        ] == ["300001", "000001", "600001"]
        assert [p["shares"] for p in s.call("GET", f"positions?unit_id={uid}&sort=shares&order=desc")["items"]] == [
            300,
            200,
            100,
        ]
        assert [
            p["sellable_shares"]
            for p in s.call("GET", f"positions?unit_id={uid}&sort=sellable_shares&order=asc")["items"]
        ] == [50, 100, 300]
        assert [
            p["reserved_shares"]
            for p in s.call("GET", f"positions?unit_id={uid}&sort=reserved_shares&order=desc")["items"]
        ] == [100, 50, 0]
        assert [
            Decimal(p["cost_price"]).quantize(Decimal("0.001"))
            for p in s.call("GET", f"positions?unit_id={uid}&sort=cost_price&order=desc")["items"]
        ] == [Decimal("50.050"), Decimal("10.025"), Decimal("10.017")]
        pos_def = [p["position"]["security"]["code"] for p in s.call("GET", f"positions?unit_id={uid}")["items"]]
        assert [
            p["position"]["security"]["code"] for p in s.call("GET", f"positions?unit_id={uid}&order=desc")["items"]
        ] == list(reversed(pos_def))

        assert [lot["lot_id"] for lot in s.call("GET", f"lots?unit_id={uid}&sort=trading_date&order=asc")["items"]] == [
            "l2",
            "l1",
            "l3",
        ]
        assert [
            lot["lot_id"] for lot in s.call("GET", f"lots?unit_id={uid}&sort=trading_date&order=desc")["items"]
        ] == ["l3", "l1", "l2"]
        assert [lot["lot_id"] for lot in s.call("GET", f"lots?unit_id={uid}&sort=security&order=asc")["items"]] == [
            "l1",
            "l2",
            "l3",
        ]
        assert [
            lot["lot_id"] for lot in s.call("GET", f"lots?unit_id={uid}&sort=remaining_shares&order=desc")["items"]
        ] == ["l1", "l3", "l2"]
        assert [
            lot["lot_id"] for lot in s.call("GET", f"lots?unit_id={uid}&sort=remaining_amount&order=desc")["items"]
        ] == ["l2", "l1", "l3"]

        assert [r["reservation_id"] for r in s.call("GET", f"reservations?unit_id={uid}")["items"]] == [
            "rs1",
            "rs2",
            "rs3",
        ]
        assert [r["reservation_id"] for r in s.call("GET", f"reservations?unit_id={uid}&order=desc")["items"]] == [
            "rs3",
            "rs2",
            "rs1",
        ]
        assert [
            r["reservation_id"] for r in s.call("GET", f"reservations?unit_id={uid}&sort=security&order=desc")["items"]
        ] == ["rs3", "rs2", "rs1"]
        assert [
            r["reservation_id"] for r in s.call("GET", f"reservations?unit_id={uid}&sort=cash&order=desc")["items"]
        ] == ["rs1", "rs3", "rs2"]
        assert [
            r["reservation_id"] for r in s.call("GET", f"reservations?unit_id={uid}&sort=shares&order=desc")["items"]
        ] == ["rs3", "rs2", "rs1"]

        assert [t["fill_id"] for t in s.call("GET", "account/external-trades")["items"]] == ["ex2", "ex1"]
        assert [t["fill_id"] for t in s.call("GET", "account/external-trades?order=asc")["items"]] == ["ex1", "ex2"]

        wf = s.call("POST", "workflows", {"name": "排序测试图"})
        wid = wf["workflow_id"]
        rev_id = wf["revision_id"]
        with wf_service.uow.write() as tx:
            wfs = wf_service._store
            for idx in (1, 2, 3):
                run = Run(
                    f"wr{idx}",
                    wid,
                    rev_id,
                    "e1",
                    ("n1",),
                    60,
                    60,
                    60,
                    f"tr{idx}",
                    T0 + timedelta(minutes=idx),
                    T0 + timedelta(minutes=idx),
                    T0 + timedelta(minutes=idx),
                    "succeeded",
                )
                wfs.insert_run(tx, run, live_permitted=False, simulated_permitted=False)
                wfs.finish_run(tx, run)
                wfs.record_schedule_skip(
                    tx,
                    wid,
                    "e1",
                    (T0 + timedelta(minutes=idx)).isoformat(),
                    ScheduleSkip(
                        revision_id=rev_id,
                        scheduled_at=T0 + timedelta(minutes=idx),
                        checked_at=T0 + timedelta(minutes=idx),
                        reason="busy",
                        current_run_id=f"wr{idx}",
                    ),
                )
            wfs.insert_result(tx, _node_result("wnr1", "wr1", 3, 2))
            wfs.insert_members(
                tx, "wnr1", (_member(SEC_A), _member(SEC_B), _member(SEC_C)), port_id="out", kind="delivered"
            )
            wfs.insert_members(tx, "wnr1", (_member(SEC_A), _member(SEC_B)), port_id="out", kind="skipped")

        assert [r["run_id"] for r in s.call("GET", f"workflows/{wid}/runs")["items"]] == ["wr3", "wr2", "wr1"]
        assert [r["run_id"] for r in s.call("GET", f"workflows/{wid}/runs?order=asc")["items"]] == ["wr1", "wr2", "wr3"]
        assert [sk["current_run_id"] for sk in s.call("GET", f"workflows/{wid}/entries/e1/skips")["items"]] == [
            "wr3",
            "wr2",
            "wr1",
        ]
        assert [
            sk["current_run_id"] for sk in s.call("GET", f"workflows/{wid}/entries/e1/skips?order=asc")["items"]
        ] == ["wr1", "wr2", "wr3"]
        assert [m["subject"]["code"] for m in s.call("GET", "runs/wr1/nodes/n1/ports/out/members")["items"]] == [
            "600001",
            "000001",
            "300001",
        ]
        assert [
            m["subject"]["code"]
            for m in s.call("GET", "runs/wr1/nodes/n1/ports/out/members?order=desc&offset=0&limit=2")["items"]
        ] == ["300001", "000001"]
        assert [
            m["subject"]["code"] for m in s.call("GET", "runs/wr1/nodes/n1/ports/out/skipped-members")["items"]
        ] == ["600001", "000001"]
        assert [
            m["subject"]["code"]
            for m in s.call("GET", "runs/wr1/nodes/n1/ports/out/skipped-members?order=desc")["items"]
        ] == ["000001", "600001"]

        bdir = admin.backups.root
        bdir.mkdir(parents=True, exist_ok=True)
        for bid in ("a" * 32, "b" * 32, "c" * 32):
            (bdir / bid).mkdir()
        assert [b["backup_id"] for b in s.call("GET", "backups")["items"]] == ["a" * 32, "b" * 32, "c" * 32]
        assert [b["backup_id"] for b in s.call("GET", "backups?order=desc")["items"]] == ["c" * 32, "b" * 32, "a" * 32]

        formula_def: dict[str, Any] = {
            "formula_id": "f_sort",
            "name": "排序因子",
            "text": "价:C",
            "parameters": [],
            "outputs": [{"name": "价", "kind": "number"}],
            "archived": False,
        }
        s.call("PUT", "formulas/f_sort", formula_def)
        formula_use = {
            "formula_id": "f_sort",
            "outputs": ["价"],
            "parameters": {},
            "inputs": {"period": "day", "adjustment": "forward", "include_in_progress": True, "window": None},
        }
        wl_id = s.call("POST", "watchlists", {"name": "排序池", "lifetime": "permanent"})["watchlist_id"]
        for idx in (1, 2):
            w_ref = s.call("POST", "workflows", {"name": f"引用图{idx}"})
            graph = {
                "nodes": [
                    {
                        "node_id": "trig",
                        "x": 0,
                        "y": 0,
                        "name": "触发",
                        "enabled": True,
                        "config": {
                            "kind": "trigger",
                            "name": "触发",
                            "schedule": {"mode": "manual"},
                            "run_seconds": 60,
                            "result_seconds": 60,
                            "plan_seconds": 60,
                        },
                    },
                    {
                        "node_id": "src",
                        "x": 100,
                        "y": 0,
                        "name": "股票池",
                        "enabled": True,
                        "config": {"kind": "watchlist", "watchlist_id": wl_id},
                    },
                    {
                        "node_id": "route",
                        "x": 200,
                        "y": 0,
                        "name": "判定",
                        "enabled": True,
                        "config": {
                            "kind": "route",
                            "match_mode": "exclusive",
                            "show_other": False,
                            "rules": [
                                {
                                    "port_id": "hit",
                                    "name": "命中",
                                    "condition": {
                                        "kind": "group",
                                        "combine": "all",
                                        "items": [
                                            {
                                                "kind": "compare",
                                                "left": {"kind": "formula", "use": formula_use, "output": "价"},
                                                "comparison": {
                                                    "operator": "ge",
                                                    "threshold": {"kind": "constant", "value": 1.0},
                                                },
                                            }
                                        ],
                                    },
                                }
                            ],
                        },
                    },
                ],
                "edges": [
                    {
                        "edge_id": "e1",
                        "source_node_id": "trig",
                        "source_port_id": "start",
                        "target_node_id": "src",
                        "target_port_id": "start",
                        "kind": "start",
                    },
                    {
                        "edge_id": "e2",
                        "source_node_id": "src",
                        "source_port_id": "out",
                        "target_node_id": "route",
                        "target_port_id": "in",
                        "kind": "data",
                    },
                ],
            }
            s.call(
                "POST",
                f"workflows/{w_ref['workflow_id']}/revisions",
                {"expected_revision_id": w_ref["revision_id"], "graph": graph},
            )
        refs_asc = [r["workflow_id"] for r in s.call("GET", "formulas/f_sort/references")["items"]]
        refs_desc = [r["workflow_id"] for r in s.call("GET", "formulas/f_sort/references?order=desc")["items"]]
        assert len(refs_asc) == 2
        assert refs_desc == list(reversed(refs_asc))
