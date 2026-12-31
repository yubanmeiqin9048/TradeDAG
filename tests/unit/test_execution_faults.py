from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from pathlib import Path
from sqlite3 import OperationalError
from threading import Barrier, Event

import pytest

from tests.unit.test_execution import Clock, Market, Scene
from tradedag.formula.models import ConstantValue, FieldRefValue
from tradedag.kernel.types import Rejected, Security
from tradedag.trading.execution.service import WorkbenchExecution
from tradedag.trading.models import Batch, Fill, PlanCancellationConflict, TerminalOrderEvidence
from tradedag.trading.rules import phase_end, price_at
from tradedag.workflow.models import Pricing, TradeRule


class FaultyDriver:
    def __init__(self, db, mode):
        self.db, self.mode = db, mode

    def read(self):
        return self.db.read()

    @contextmanager
    def write(self):
        mode, self.mode = self.mode, None
        with self.db.write() as tx:
            yield tx
            if mode == "before":
                raise OperationalError("模拟提交前中断")
        if mode == "after":
            raise OperationalError("模拟提交回执丢失")


@pytest.mark.parametrize("mode", ["before", "after"])
def test_unconfirmed_commit_never_calls_terminal(tmp_path: Path, mode):
    s = Scene(tmp_path / "db")
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    ex = WorkbenchExecution(
        FaultyDriver(s.db, mode),
        s.gate,
        s.books,
        s.market,
        s.terminal,
        s.clock,
        submission_resources=s.submission_resources,
        account_submission_check=lambda tx, plan: None,
    )
    if mode == "before":
        with pytest.raises(Rejected, match="事务未确认"):
            ex.confirm_plan(p.plan_id)
        assert s.execution.get_plan(p.plan_id).status == "pending"
    else:
        o = ex.confirm_plan(p.plan_id)
        assert (o.send_state, o.reconciliation) == ("possibly_sent", "needs_evidence")
        assert s.execution.confirm_plan(p.plan_id) == o
    with s.db.read() as tx:
        assert len(s.books.events(tx)) == int(mode == "after")
    assert not s.terminal.sent


@pytest.mark.parametrize("mode", ["before", "after"])
def test_unconfirmed_fill_commit_rereads_stable_evidence(tmp_path: Path, mode):
    s = Scene(tmp_path / "db")
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    o = s.execution.confirm_plan(p.plan_id)
    ex = WorkbenchExecution(
        FaultyDriver(s.db, mode),
        s.gate,
        s.books,
        s.market,
        s.terminal,
        s.clock,
        submission_resources=s.submission_resources,
        account_submission_check=lambda tx, plan: None,
    )
    now = s.clock.at
    f = Fill("f", o.order_id, "007", now.date(), 100, D(990))
    e = TerminalOrderEvidence("e", o.order_id, "007", now, now.date(), "原始券商明细", "accepted", 100, None, (f,))
    if mode == "before":
        with pytest.raises(Rejected) as err:
            ex.reconcile_order(o.order_id, e)
        assert err.value.problem.code == "commit_unknown"
        assert s.execution.get_order(o.order_id).filled_shares == 0
    else:
        assert ex.reconcile_order(o.order_id, e).filled_shares == 100
    assert s.execution.reconcile_order(o.order_id, e).filled_shares == 100


@pytest.mark.parametrize(
    ("pricing", "hour", "minute", "flags", "expected"),
    [
        (Pricing("same_side", 5), 10, 30, {}, D(14)),
        (Pricing("counterparty", 2), 10, 30, {}, D(11)),
        (Pricing("counterparty", 6), 10, 30, {}, None),
        (Pricing("counterparty", 1), 9, 27, {"pre_submit": True}, None),
        (Pricing("value", value=ConstantValue(10.0, "yuan")), 9, 27, {}, None),
        (Pricing("value", value=FieldRefValue("market", "open")), 9, 27, {"pre_submit": True}, None),
        (
            Pricing(
                "value",
                value=FieldRefValue("market", "previous_close"),
                offset_mode="ratio",
                offset_value=D("0.01"),
            ),
            9,
            27,
            {"pre_submit": True},
            D("10.10"),
        ),
        (Pricing("value", value=FieldRefValue("market", "upper_limit")), 9, 15, {"opening_auction": True}, D(15)),
        (Pricing("value", value=FieldRefValue("market", "lower_limit")), 14, 57, {"closing_auction": True}, D(8)),
        (Pricing("value", value=FieldRefValue("market", "lower_limit")), 15, 0, {"closing_auction": True}, None),
        (Pricing("value", value=ConstantValue(10.001, "yuan")), 10, 0, {}, None),
        (Pricing("value", value=ConstantValue(16.0, "yuan")), 10, 0, {}, None),
    ],
)
def test_price_and_phase_contract(
    pricing: Pricing, hour: int, minute: int, flags: dict[str, bool], expected: D | None
) -> None:
    clock = Clock()
    clock.at = clock.at.replace(hour=hour, minute=minute, second=45)
    rule = TradeRule(
        1,
        pricing,
        "auto",
        opening_auction=flags.get("opening_auction", False),
        closing_auction=flags.get("closing_auction", False),
        pre_submit=flags.get("pre_submit", False),
    )
    market = Market(clock)
    security = Security("SH", "600001")

    def quote() -> D:
        phase_end(clock.now(), rule)
        return price_at(
            security, rule, market.quote(security, clock.now()), market.facts(security, clock.now()), clock.now()
        ).price

    if expected is None:
        with pytest.raises(Rejected):
            quote()
    else:
        assert quote() == expected


def test_auto_plan_applies_price_phase_and_original_lifetime(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    rule = TradeRule(1, Pricing("counterparty", 2), "auto")
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "n", 1, rule),), 17))
    assert plan.limit_price == 11 and plan.status == "authorized" and not scene.terminal.sent
    scene.execution.retry_authorized_plans()
    assert scene.execution.get_plan(plan.plan_id).status == "submitted" and len(scene.terminal.sent) == 1
    assert plan.deadline == scene.clock.at + timedelta(seconds=17)
    scene.clock.at = scene.clock.at.replace(hour=15)
    assert scene.execution.plan_batch(Batch("closed", "w", "closed-run", (scene.intent("600002", "n", 1, rule),))) == ()
    assert len(scene.terminal.sent) == 1


def test_concurrent_confirmation_returns_the_same_precommitted_original(tmp_path: Path, monkeypatch):
    s = Scene(tmp_path / "db")
    (p,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    rendezvous = Barrier(2, timeout=3)
    quote = s.market.quote

    def synchronized_quote(security, deadline):
        rendezvous.wait()
        return quote(security, deadline)

    monkeypatch.setattr(s.market, "quote", synchronized_quote)
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = tuple(workers.map(s.execution.confirm_plan, (p.plan_id, p.plan_id)))
    assert len({o.order_id for o in results}) == 1
    assert s.terminal.sent == [results[0].order_id]


def test_cancel_at_deadline_records_expiry(tmp_path: Path) -> None:
    s = Scene(tmp_path / "db")
    (plan,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    s.clock.at = plan.deadline
    with pytest.raises(Rejected, match="固定计划已过期") as refused:
        s.execution.cancel_plan(plan.plan_id)
    assert refused.value.problem.code == "expired"
    assert s.execution.get_plan(plan.plan_id) == replace(plan, status="invalid", reason="固定计划已过期")
    assert not s.terminal.sent


@pytest.mark.parametrize("send_first", [False, True])
def test_cancel_races_authorized_plan_retry_at_terminal_boundary(tmp_path: Path, monkeypatch, send_first: bool) -> None:
    s = Scene(tmp_path / "db")
    (plan,) = s.execution.plan_batch(Batch("b", "w", "r", (s.intent("600001", "n", 1),)))
    snapshot = s.terminal.snapshot
    s.terminal.snapshot = replace(snapshot, available_cash=None)
    with pytest.raises(Rejected, match="等待有效现金证据"):
        s.execution.confirm_plan(plan.plan_id)
    assert s.execution.get_plan(plan.plan_id).status == "authorized"
    s.terminal.snapshot = snapshot

    entered, resume = Event(), Event()
    collaborator, boundary = (s.terminal, "send") if send_first else (s.market, "quote")
    original = getattr(collaborator, boundary)

    def wait_for_cancel(*args, **kwargs):
        entered.set()
        assert resume.wait(timeout=5)
        return original(*args, **kwargs)

    monkeypatch.setattr(collaborator, boundary, wait_for_cancel)
    with ThreadPoolExecutor(max_workers=1) as worker:
        retry = worker.submit(s.execution.retry_authorized_plans)
        try:
            assert entered.wait(timeout=5)
            if send_first:
                with pytest.raises(Rejected) as refused:
                    s.execution.cancel_plan(plan.plan_id)
                conflict = refused.value.problem
                assert isinstance(conflict, PlanCancellationConflict) and conflict.order
                assert conflict.order.plan_id == plan.plan_id and conflict.order.send_state == "possibly_sent"
                order_id = conflict.order.order_id
            else:
                assert s.execution.cancel_plan(plan.plan_id).reason == "用户已取消计划"
        finally:
            resume.set()
        retry.result(timeout=5)

    if send_first:
        assert s.execution.confirm_plan(plan.plan_id).order_id == order_id
        assert s.terminal.sent == [order_id]
    else:
        assert s.execution.get_plan(plan.plan_id).status == "invalid"
        with pytest.raises(Rejected, match="用户已取消计划"):
            s.execution.confirm_plan(plan.plan_id)
        assert not s.terminal.sent


def test_failed_first_target_does_not_consume_holding_slot(tmp_path: Path):
    s = Scene(tmp_path / "db")
    s.books.config = replace(s.books.config, max_holdings=2)
    a = s.intent("600001", "a", 0, TradeRule(0, Pricing("value", value=FieldRefValue("market", "open"))), shares=2900)
    b = s.intent("600002", "b", 1, shares=2900)
    c = s.intent("600003", "c", 2, shares=2900)
    p1, p2 = s.execution.plan_batch(Batch("b", "w", "r", (a, b, c)))
    assert (p1.position, p1.shares) == (b.position, 2900)
    assert (p2.position, p2.shares) == (c.position, 2900)


@pytest.mark.parametrize(
    ("case", "expected_code", "expected_message"),
    [
        ("quote_security", "missing_input", "行情或证券状态与目标证券不一致"),
        ("facts_security", "missing_input", "行情或证券状态与目标证券不一致"),
        ("facts_expired", "expired", "证券状态依据已过期或非当日数据"),
        ("quote_other_day", "expired", "当日行情依据非当日数据或时点无效"),
        ("non_a_share", "unsupported", "证券不属于支持的沪深普通股票"),
        ("missing_ordinary", "missing_input", "缺少证券分类依据，无法确认普通 A 股身份"),
        ("suspended", "blocked", "证券处于停牌状态"),
        ("missing_suspended", "missing_input", "缺少证券停牌状态依据"),
        ("missing_st", "missing_input", "缺少证券风险警示（ST）状态依据"),
    ],
)
def test_price_at_reports_specific_rejection_reasons(case: str, expected_code: str, expected_message: str) -> None:
    clock = Clock()
    market = Market(clock)
    security = Security("SZ", "003032")
    other = Security("SH", "600001")
    rule = TradeRule(1, Pricing("value", value=ConstantValue(10.0, "yuan")), "auto")
    quote = market.quote(security, clock.now())
    facts = market.facts(security, clock.now())
    now = clock.now()

    if case == "quote_security":
        quote = replace(quote, security=other)
    elif case == "facts_security":
        facts = replace(facts, security=other)
    elif case == "facts_expired":
        facts = replace(facts, stamp=replace(facts.stamp, received_at=now - timedelta(seconds=6)))
    elif case == "quote_other_day":
        quote = replace(
            quote,
            stamp=replace(
                quote.stamp,
                received_at=now - timedelta(days=1),
                trading_date=(now - timedelta(days=1)).date(),
            ),
        )
    elif case == "non_a_share":
        facts = replace(facts, ordinary_a_share=False)
    elif case == "missing_ordinary":
        facts = replace(facts, ordinary_a_share=None)
    elif case == "suspended":
        facts = replace(facts, suspended=True)
    elif case == "missing_suspended":
        facts = replace(facts, suspended=None)
    elif case == "missing_st":
        facts = replace(facts, st=None)

    with pytest.raises(Rejected) as caught:
        price_at(security, rule, quote, facts, now)
    assert (caught.value.problem.code, caught.value.problem.message) == (expected_code, expected_message)
