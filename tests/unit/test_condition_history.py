from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from tradedag_sdk.data import InputSpec, Quote, Stamp

from tests.unit.test_workflow_service import _finished, _ready
from tradedag.formula.models import (
    ConstantValue,
    Definition,
    Dependencies,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    Output,
)
from tradedag.kernel.types import BEIJING, PositionKey, Problem, Rejected, Security
from tradedag.sources.models import SourceResult
from tradedag.trading.models import Position
from tradedag.workflow.models import (
    CompareCondition,
    Comparison,
    ConditionGroup,
    ConfirmationRule,
    ConstantOperand,
    Edge,
    FieldOperand,
    Graph,
    ManualSchedule,
    Node,
    Pricing,
    RouteNode,
    RouteRule,
    SecuritiesNode,
    SourceNode,
    TradeNode,
    TradeRule,
    TradeSizing,
    TriggerNode,
)

SEC_A = Security("SZ", "000001", "平安银行")
SEC_B = Security("SZ", "000002", "万科A")
INPUT_SPEC = InputSpec("day", "none", False, 1)


def _quote(sec: Security, now: datetime, last: Decimal) -> Quote:
    return Quote(
        sec,
        Stamp(f"q-{sec.code}-{now.isoformat()}", now, None, now.date(), "m"),
        last,
        last,
        last,
        Decimal(0),
        last * Decimal("1.1"),
        last * Decimal("0.9"),
        (),
        (),
        None,
        high=last,
        volume_shares=Decimal(1000),
        amount=last * Decimal(1000),
        low=last,
        problems=(),
    )


def _n(nid: str, cfg, *, x: int = 0, y: int = 0, name: str = "") -> Node:
    return Node(nid, x, y, True, cfg, name=name)


def test_consecutive_count_first_match_rising_edge_and_exclusive_no_fallthrough(workflow_setup) -> None:
    svc, _, _, market, _, _, _, clock = workflow_setup
    prices: dict[Security, Decimal] = {SEC_A: Decimal(15), SEC_B: Decimal(15)}
    market.quote_many.side_effect = lambda secs, dl, *, fields=(): {
        sec: _quote(sec, clock.now(), prices[sec]) for sec in secs
    }

    r1_first = RouteRule(
        "r1",
        "连续3次首次",
        ConditionGroup(
            "all", (CompareCondition(FieldOperand("market", "last"), Comparison("ge", ConstantOperand(10))),)
        ),
        confirmation=ConfirmationRule("consecutive_count", count=3),
        pass_mode="first_match",
    )
    r2_always = RouteRule(
        "r2",
        "兜底高价",
        ConditionGroup(
            "all", (CompareCondition(FieldOperand("market", "last"), Comparison("ge", ConstantOperand(5))),)
        ),
    )
    g = Graph(
        (
            _n("secs", SecuritiesNode("securities", (SEC_A,))),
            _n("route", RouteNode("route", (r1_first, r2_always), match_mode="exclusive")),
        ),
        (Edge("e1", "secs", "out", "route", "in", "data"),),
    )
    wid, rev = _ready(svc, g)

    def run_once(tag: str) -> tuple[list[str], list[str], list[str]]:
        run = svc.trigger(wid, "entry", rev, tag)
        assert _finished(svc, run.run_id).status == "succeeded"
        p1 = [m.security.code for m in svc.port_members(run.run_id, "route", "r1").items]
        p2 = [m.security.code for m in svc.port_members(run.run_id, "route", "r2").items]
        po = [m.security.code for m in svc.port_members(run.run_id, "route", "other").items]
        return p1, p2, po

    assert run_once("t1") == ([], [], [])
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t2") == ([], [], [])
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t3") == (["000001"], [], [])
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t4") == ([], [], [])

    prices[SEC_A] = Decimal(8)
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t5-false") == ([], ["000001"], [])

    prices[SEC_A] = Decimal(15)
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t6") == ([], [], [])
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t7") == ([], [], [])
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t8") == (["000001"], [], [])

    rising_rule = RouteRule(
        "re",
        "严格穿越",
        ConditionGroup(
            "all", (CompareCondition(FieldOperand("market", "last"), Comparison("ge", ConstantOperand(10))),)
        ),
        confirmation=ConfirmationRule("consecutive_count", count=2),
        pass_mode="rising_edge",
    )
    wid_re, rev_re = _ready(
        svc,
        Graph(
            (_n("secs", SecuritiesNode("securities", (SEC_A,))), _n("route", RouteNode("route", (rising_rule,)))),
            (Edge("e1", "secs", "out", "route", "in", "data"),),
        ),
    )

    def run_re(tag: str) -> list[str]:
        run = svc.trigger(wid_re, "entry", rev_re, tag)
        assert _finished(svc, run.run_id).status == "succeeded"
        return [m.security.code for m in svc.port_members(run.run_id, "route", "re").items]

    assert run_re("re1") == []
    clock.now.return_value += timedelta(seconds=10)
    assert run_re("re2") == []
    prices[SEC_A] = Decimal(8)
    clock.now.return_value += timedelta(seconds=10)
    assert run_re("re3-false") == []
    prices[SEC_A] = Decimal(12)
    clock.now.return_value += timedelta(seconds=10)
    assert run_re("re4") == []
    clock.now.return_value += timedelta(seconds=10)
    assert run_re("re5") == ["000001"]
    clock.now.return_value += timedelta(seconds=10)
    assert run_re("re6") == []


def test_duration_seconds_shared_entries_per_unit_and_interruptions(workflow_setup) -> None:
    svc, _, sources, market, _, ledger, execution, clock = workflow_setup
    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 0, tzinfo=BEIJING)
    prices: dict[Security, Decimal | Problem] = {SEC_A: Decimal(15), SEC_B: Decimal(15)}
    active_list: list[Security] = [SEC_A]

    def quote_many(secs, dl, *, fields=()):
        out = {}
        for sec in secs:
            val = prices[sec]
            out[sec] = val if isinstance(val, Problem) else _quote(sec, clock.now(), val)
        return out

    market.quote_many.side_effect = quote_many
    sources.candidates.side_effect = lambda p, s, day, dl: SourceResult(
        p, s, day, "ready", tuple(active_list), clock.now(), snapshot_id=f"snap-{clock.now().isoformat()}"
    )

    dur_rule = RouteRule(
        "dur",
        "持续30秒首次",
        ConditionGroup(
            "all", (CompareCondition(FieldOperand("market", "last"), Comparison("ge", ConstantOperand(10))),)
        ),
        confirmation=ConfirmationRule("duration_seconds", seconds=30),
        pass_mode="first_match",
    )
    w = svc.create("双入口持续确认")
    wid = w.workflow_id
    g = Graph(
        (
            _n("e1", TriggerNode("trigger", "入口一", ManualSchedule("manual"))),
            _n("e2", TriggerNode("trigger", "入口二", ManualSchedule("manual"))),
            _n("src", SourceNode("source", "niulai", "s")),
            _n("route", RouteNode("route", (dur_rule,))),
        ),
        (
            Edge("s1", "e1", "start", "src", "start", "start"),
            Edge("s2", "e2", "start", "src", "start", "start"),
            Edge("d1", "src", "out", "route", "in", "data"),
        ),
    )
    rev = svc.save(wid, w.revision_id, g).revision_id
    svc.control(wid, "resume")

    def trigger_entry(eid: str, tag: str) -> list[str]:
        run = svc.trigger(wid, eid, rev, tag)
        assert _finished(svc, run.run_id).status in ("succeeded", "partial")
        return [m.security.code for m in svc.port_members(run.run_id, "route", "dur").items]

    assert trigger_entry("e1", "d1") == []
    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 20, tzinfo=BEIJING)
    assert trigger_entry("e2", "d2") == []
    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 30, tzinfo=BEIJING)
    assert trigger_entry("e1", "d3") == ["000001"]

    prices[SEC_A] = Decimal(5)
    clock.now.return_value = datetime(2026, 6, 1, 11, 20, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "rearm-am") == []
    prices[SEC_A] = Decimal(15)
    clock.now.return_value = datetime(2026, 6, 1, 11, 29, 40, tzinfo=BEIJING)
    assert trigger_entry("e1", "pre-lunch") == []
    clock.now.return_value = datetime(2026, 6, 1, 13, 0, 20, tzinfo=BEIJING)
    assert trigger_entry("e1", "post-lunch-0s") == []
    clock.now.return_value = datetime(2026, 6, 1, 13, 0, 50, tzinfo=BEIJING)
    assert trigger_entry("e1", "post-lunch-30s") == ["000001"]

    svc.control_entry(wid, "e1", "pause")
    svc.control_entry(wid, "e1", "resume")
    svc.recover()
    clock.now.return_value = datetime(2026, 6, 1, 13, 5, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "still-passed-0") == []
    clock.now.return_value = datetime(2026, 6, 1, 13, 5, 40, tzinfo=BEIJING)
    assert trigger_entry("e1", "still-passed-40") == []

    prices[SEC_A] = Decimal(5)
    clock.now.return_value = datetime(2026, 6, 1, 13, 10, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "rearm-2") == []
    prices[SEC_A] = Decimal(15)
    clock.now.return_value = datetime(2026, 6, 1, 13, 11, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "abs-start") == []
    active_list[:] = [SEC_B]
    clock.now.return_value = datetime(2026, 6, 1, 13, 11, 20, tzinfo=BEIJING)
    assert trigger_entry("e1", "abs-gone") == []
    active_list[:] = [SEC_A]
    clock.now.return_value = datetime(2026, 6, 1, 13, 11, 40, tzinfo=BEIJING)
    assert trigger_entry("e1", "abs-back-0") == []
    prices[SEC_A] = Problem("missing_input", "缺行情", subject=SEC_A)
    clock.now.return_value = datetime(2026, 6, 1, 13, 12, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "unknown-break") == []
    prices[SEC_A] = Decimal(15)
    clock.now.return_value = datetime(2026, 6, 1, 13, 12, 20, tzinfo=BEIJING)
    assert trigger_entry("e1", "after-unknown-0") == []
    clock.now.return_value = datetime(2026, 6, 1, 13, 12, 50, tzinfo=BEIJING)
    assert trigger_entry("e1", "after-unknown-30") == ["000001"]

    clock.now.return_value = datetime(2026, 6, 2, 10, 0, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "day2-0") == []
    clock.now.return_value = datetime(2026, 6, 2, 10, 0, 30, tzinfo=BEIJING)
    assert trigger_entry("e1", "day2-30") == ["000001"]

    moved_rule = RouteRule(
        "dur",
        "改名后规则",
        dur_rule.condition,
        confirmation=dur_rule.confirmation,
        pass_mode=dur_rule.pass_mode,
    )
    g_moved = Graph(
        (
            _n("e1", TriggerNode("trigger", "入口一", ManualSchedule("manual"))),
            _n("e2", TriggerNode("trigger", "入口二", ManualSchedule("manual"))),
            _n("src", SourceNode("source", "niulai", "s")),
            _n("route", RouteNode("route", (moved_rule,)), x=200, y=100, name="改名筛选"),
        ),
        g.edges,
    )
    rev = svc.save(wid, rev, g_moved).revision_id
    clock.now.return_value = datetime(2026, 6, 2, 10, 5, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "after-rename-0") == []
    clock.now.return_value = datetime(2026, 6, 2, 10, 5, 40, tzinfo=BEIJING)
    assert trigger_entry("e1", "after-rename-40") == []

    edited_rule = RouteRule(
        "dur",
        "改阈值",
        ConditionGroup(
            "all", (CompareCondition(FieldOperand("market", "last"), Comparison("ge", ConstantOperand(11))),)
        ),
        confirmation=dur_rule.confirmation,
        pass_mode=dur_rule.pass_mode,
    )
    g_edited = Graph(
        (
            _n("e1", TriggerNode("trigger", "入口一", ManualSchedule("manual"))),
            _n("e2", TriggerNode("trigger", "入口二", ManualSchedule("manual"))),
            _n("src", SourceNode("source", "niulai", "s")),
            _n("route", RouteNode("route", (edited_rule,))),
        ),
        g.edges,
    )
    rev = svc.save(wid, rev, g_edited).revision_id
    clock.now.return_value = datetime(2026, 6, 2, 10, 10, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "edited-0") == []
    clock.now.return_value = datetime(2026, 6, 2, 10, 10, 30, tzinfo=BEIJING)
    assert trigger_entry("e1", "edited-30") == ["000001"]

    ledger.units.side_effect = lambda tx, uids: tuple(
        SimpleNamespace(unit_id=u, archived=False, environment="live") for u in uids
    )
    held: set[tuple[str, Security]] = set()
    ledger.positions.side_effect = lambda tx, uids: tuple(
        Position(PositionKey(u, s), 100, 100, 0, Decimal(10)) for (u, s) in held if u in uids
    )
    pu_rule = RouteRule(
        "flat2",
        "连续2次空仓",
        ConditionGroup(
            "all", (CompareCondition(FieldOperand("position", "shares"), Comparison("eq", ConstantOperand(0))),)
        ),
        confirmation=ConfirmationRule("consecutive_count", count=2),
        pass_mode="first_match",
    )
    wid_pu, rev_pu = _ready(
        svc,
        Graph(
            (
                _n("secs", SecuritiesNode("securities", (SEC_A,))),
                _n("r", RouteNode("route", (pu_rule,), unit_ids=("uA", "uB"))),
            ),
            (Edge("e1", "secs", "out", "r", "in", "data"),),
        ),
    )
    run_pu1 = svc.trigger(wid_pu, "entry", rev_pu, "pu-1")
    assert _finished(svc, run_pu1.run_id).status == "succeeded"
    assert svc.port_members(run_pu1.run_id, "r", "flat2").total == 0
    held.add(("uA", SEC_A))
    run_pu2 = svc.trigger(wid_pu, "entry", rev_pu, "pu-2")
    assert _finished(svc, run_pu2.run_id).status == "succeeded"
    (passed_m,) = svc.port_members(run_pu2.run_id, "r", "flat2").items
    assert (passed_m.security, passed_m.unit_ids) == (SEC_A, ("uB",))

    execution.plan_batch.side_effect = Rejected(Problem("blocked", "规划失败"))
    wid_tf, rev_tf = _ready(
        svc,
        Graph(
            (
                _n("secs", SecuritiesNode("securities", (SEC_A,))),
                _n(
                    "r",
                    RouteNode(
                        "route",
                        (
                            RouteRule(
                                "once",
                                "首次",
                                ConditionGroup(
                                    "all",
                                    (
                                        CompareCondition(
                                            FieldOperand("market", "last"), Comparison("ge", ConstantOperand(10))
                                        ),
                                    ),
                                ),
                                confirmation=ConfirmationRule("immediate"),
                                pass_mode="first_match",
                            ),
                        ),
                    ),
                ),
                _n(
                    "buy",
                    TradeNode(
                        "trade",
                        "buy",
                        "fixed",
                        ("uA",),
                        TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                        TradeRule(0, Pricing("ask", rank=1)),
                    ),
                ),
            ),
            (Edge("e1", "secs", "out", "r", "in", "data"), Edge("e2", "r", "once", "buy", "in", "data")),
        ),
        authorized=True,
    )
    run_tf1 = svc.trigger(wid_tf, "entry", rev_tf, "tf-1")
    _finished(svc, run_tf1.run_id)
    assert [m.security.code for m in svc.port_members(run_tf1.run_id, "r", "once").items] == ["000001"]
    execution.plan_batch.side_effect = None
    run_tf2 = svc.trigger(wid_tf, "entry", rev_tf, "tf-2")
    assert _finished(svc, run_tf2.run_id).status == "succeeded"
    assert svc.port_members(run_tf2.run_id, "r", "once").total == 0


def test_late_old_formula_run_does_not_pollute_new_formula_progress(workflow_setup) -> None:
    from threading import Event

    svc, _, sources, _, formulas, _, _, clock = workflow_setup
    use = FormulaUse("f_ver", ("v",), {}, INPUT_SPEC)
    current_body = {"text": "v:1;"}

    def snap(tx, run_id, u):
        defn = Definition(u.formula_id, "版本公式", current_body["text"], (), (Output("v", "number"),))
        return FormulaSnapshot(f"snap-{run_id}-{current_body['text']}", run_id, defn, u)

    formulas.validate_use.return_value = Dependencies((), (), (), 0)
    formulas.snapshot.side_effect = snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    formulas.evaluate.side_effect = lambda sn, inp: {"v": 20.0 if "20" in sn.definition.text else 0.0}

    release_slow = Event()
    entered_slow = Event()

    def candidates(p, s, day, dl):
        if s == "slow":
            entered_slow.set()
            if not release_slow.is_set():
                return SourceResult(p, s, day, "pending", (), clock.now(), next_check_at=clock.now())
            return SourceResult(p, s, day, "ready", (SEC_A,), clock.now(), snapshot_id="slow-ready")
        return SourceResult(p, s, day, "ready", (SEC_A,), clock.now(), snapshot_id=f"fast-{clock.now().isoformat()}")

    sources.candidates.side_effect = candidates

    rule = RouteRule(
        "hit",
        "连续3次",
        ConditionGroup("all", (CompareCondition(FormulaOutputValue(use, "v"), Comparison("ge", ConstantOperand(10))),)),
        confirmation=ConfirmationRule("consecutive_count", count=3),
        pass_mode="first_match",
    )
    w = svc.create("热更新迟到隔离")
    wid = w.workflow_id
    g = Graph(
        (
            _n("e_slow", TriggerNode("trigger", "慢入口", ManualSchedule("manual"))),
            _n("e_fast", TriggerNode("trigger", "快入口", ManualSchedule("manual"))),
            _n("s_slow", SourceNode("source", "niulai", "slow")),
            _n("s_fast", SourceNode("source", "niulai", "fast")),
            _n("r", RouteNode("route", (rule,))),
        ),
        (
            Edge("es1", "e_slow", "start", "s_slow", "start", "start"),
            Edge("es2", "e_fast", "start", "s_fast", "start", "start"),
            Edge("d1", "s_slow", "out", "r", "in", "data"),
        ),
    )
    g = Graph(
        (
            _n("e_slow", TriggerNode("trigger", "慢入口", ManualSchedule("manual"))),
            _n("e_fast", TriggerNode("trigger", "快入口", ManualSchedule("manual"))),
            _n("src", SourceNode("source", "niulai", "s")),
            _n("r", RouteNode("route", (rule,))),
        ),
        (
            Edge("es1", "e_slow", "start", "src", "start", "start"),
            Edge("es2", "e_fast", "start", "src", "start", "start"),
            Edge("d1", "src", "out", "r", "in", "data"),
        ),
    )
    call_idx = {"n": 0}

    def shared_candidates(p, s, day, dl):
        call_idx["n"] += 1
        if call_idx["n"] == 1:
            entered_slow.set()
            return SourceResult(p, s, day, "pending", (), clock.now(), next_check_at=clock.now() + timedelta(seconds=5))
        if (
            not release_slow.is_set()
            and entered_slow.is_set()
            and clock.now() < datetime(2026, 6, 1, 10, 0, 5, tzinfo=BEIJING)
        ):
            return SourceResult(p, s, day, "ready", (SEC_A,), clock.now(), snapshot_id=f"fast-{call_idx['n']}")
        return SourceResult(p, s, day, "ready", (SEC_A,), clock.now(), snapshot_id=f"ready-{call_idx['n']}")

    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 0, tzinfo=BEIJING)
    sources.candidates.side_effect = shared_candidates
    rev = svc.save(wid, w.revision_id, g).revision_id
    svc.control(wid, "resume")

    slow_run = svc.trigger(wid, "e_slow", rev, "slow-old")
    assert entered_slow.wait(2)

    current_body["text"] = "v:20;"

    r_fast1 = svc.trigger(wid, "e_fast", rev, "fast-1")
    assert _finished(svc, r_fast1.run_id).status == "succeeded"
    assert svc.port_members(r_fast1.run_id, "r", "hit").total == 0

    r_fast2 = svc.trigger(wid, "e_fast", rev, "fast-2")
    assert _finished(svc, r_fast2.run_id).status == "succeeded"
    assert svc.port_members(r_fast2.run_id, "r", "hit").total == 0

    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 6, tzinfo=BEIJING)
    release_slow.set()
    assert _finished(svc, slow_run.run_id).status == "succeeded"
    assert svc.port_members(slow_run.run_id, "r", "other").total == 1

    r_fast3 = svc.trigger(wid, "e_fast", rev, "fast-3")
    assert _finished(svc, r_fast3.run_id).status == "succeeded"
    assert [m.security.code for m in svc.port_members(r_fast3.run_id, "r", "hit").items] == ["000001"]


def test_upstream_failure_interrupts_streak_and_busy_retry_consumes_once(workflow_setup, monkeypatch) -> None:
    from sqlite3 import SQLITE_BUSY, OperationalError

    svc, _, sources, market, _, _, _, clock = workflow_setup
    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 0, tzinfo=BEIJING)
    market.quote_many.side_effect = lambda secs, dl, *, fields=(): {
        sec: _quote(sec, clock.now(), Decimal(15)) for sec in secs
    }
    fail_source = {"fail": False}

    def candidates(p, s, day, dl):
        if fail_source["fail"]:
            raise Rejected(Problem("read_failed", "来源失败"))
        return SourceResult(p, s, day, "ready", (SEC_A,), clock.now(), snapshot_id=f"s-{clock.now().isoformat()}")

    sources.candidates.side_effect = candidates
    rule = RouteRule(
        "r2",
        "连续2次首次",
        ConditionGroup(
            "all", (CompareCondition(FieldOperand("market", "last"), Comparison("ge", ConstantOperand(10))),)
        ),
        confirmation=ConfirmationRule("consecutive_count", count=2),
        pass_mode="first_match",
    )
    wid, rev = _ready(
        svc,
        Graph(
            (_n("src", SourceNode("source", "niulai", "s")), _n("route", RouteNode("route", (rule,)))),
            (Edge("e1", "src", "out", "route", "in", "data"),),
        ),
    )

    run1 = svc.trigger(wid, "entry", rev, "up-1")
    assert _finished(svc, run1.run_id).status == "succeeded"
    assert svc.port_members(run1.run_id, "route", "r2").total == 0

    fail_source["fail"] = True
    clock.now.return_value += timedelta(seconds=10)
    run_fail = svc.trigger(wid, "entry", rev, "up-fail")
    assert _finished(svc, run_fail.run_id).status == "failed"

    fail_source["fail"] = False
    clock.now.return_value += timedelta(seconds=10)
    run2 = svc.trigger(wid, "entry", rev, "up-2")
    assert _finished(svc, run2.run_id).status == "succeeded"
    assert svc.port_members(run2.run_id, "route", "r2").total == 0

    orig_publish = svc._store.publish_node_result
    busy_once = {"fired": False}

    def flaky_publish(tx, result, member_batches=(), condition_history=()):
        if result.node_id == "route" and result.status == "succeeded" and not busy_once["fired"]:
            busy_once["fired"] = True
            err = OperationalError("database is locked")
            err.sqlite_errorcode = SQLITE_BUSY
            raise err
        return orig_publish(tx, result, member_batches, condition_history=condition_history)

    monkeypatch.setattr(svc._store, "publish_node_result", flaky_publish)
    clock.now.return_value += timedelta(seconds=10)
    run3 = svc.trigger(wid, "entry", rev, "up-3-busy")
    assert _finished(svc, run3.run_id).status == "succeeded"
    assert busy_once["fired"] is True
    assert [m.security.code for m in svc.port_members(run3.run_id, "route", "r2").items] == ["000001"]

    clock.now.return_value += timedelta(seconds=10)
    run4 = svc.trigger(wid, "entry", rev, "up-4")
    assert _finished(svc, run4.run_id).status == "succeeded"
    assert svc.port_members(run4.run_id, "route", "r2").total == 0


def test_pausing_one_entry_does_not_interrupt_disjoint_entry_streaks(workflow_setup) -> None:
    svc, _uow, sources, market, _formulas, _ledger, _execution, clock = workflow_setup
    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 0, tzinfo=BEIJING)
    market.quote.side_effect = lambda sec, _dl: _quote(sec, clock.now(), Decimal(15))
    sources.candidates.side_effect = lambda p, s, day, _dl: SourceResult(
        p, s, day, "ready", (SEC_A,), clock.now(), snapshot_id=f"s-{s}-{clock.now().isoformat()}"
    )
    rule = RouteRule(
        "c2",
        "连续2次",
        ConditionGroup(
            "all",
            (CompareCondition(FieldOperand("market", "last"), Comparison("ge", ConstantOperand(10))),),
        ),
        confirmation=ConfirmationRule("consecutive_count", count=2),
        pass_mode="every_match",
    )
    w = svc.create("双入口独立条件历史")
    wid = w.workflow_id
    graph = Graph(
        (
            Node("e1", 0, 0, True, TriggerNode("trigger", "入口一", ManualSchedule("manual"))),
            Node("e2", 0, 200, True, TriggerNode("trigger", "入口二", ManualSchedule("manual"))),
            Node("src1", 100, 0, True, SecuritiesNode("securities", (SEC_A,))),
            Node("src2", 100, 200, True, SecuritiesNode("securities", (SEC_A,))),
            Node("route1", 200, 0, True, RouteNode("route", (rule,))),
            Node("route2", 200, 200, True, RouteNode("route", (rule,))),
        ),
        (
            Edge("s1-st", "e1", "start", "src1", "start", "start"),
            Edge("s1-d", "src1", "out", "route1", "in", "data"),
            Edge("s2-st", "e2", "start", "src2", "start", "start"),
            Edge("s2-d", "src2", "out", "route2", "in", "data"),
        ),
    )
    rev = svc.save(wid, w.revision_id, graph).revision_id
    svc.control_entry(wid, "e1", "resume")
    svc.control_entry(wid, "e2", "resume")

    r1a = svc.trigger(wid, "e1", rev, "e1-1")
    assert _finished(svc, r1a.run_id).status == "succeeded"
    assert svc.port_members(r1a.run_id, "route1", "c2").total == 0

    r2a = svc.trigger(wid, "e2", rev, "e2-1")
    assert _finished(svc, r2a.run_id).status == "succeeded"
    assert svc.port_members(r2a.run_id, "route2", "c2").total == 0

    svc.control_entry(wid, "e1", "pause")

    clock.now.return_value += timedelta(seconds=10)
    r2b = svc.trigger(wid, "e2", rev, "e2-2")
    assert _finished(svc, r2b.run_id).status == "succeeded"
    assert [m.security.code for m in svc.port_members(r2b.run_id, "route2", "c2").items] == ["000001"]

    svc.control_entry(wid, "e1", "resume")
    clock.now.return_value += timedelta(seconds=10)
    r1b = svc.trigger(wid, "e1", rev, "e1-2")
    assert _finished(svc, r1b.run_id).status == "succeeded"
    assert svc.port_members(r1b.run_id, "route1", "c2").total == 0


def test_condition_fingerprint_tracks_nested_formula_uses_and_fallbacks() -> None:
    from tradedag.formula.models import ExpressionValue, FormulaOutputValue, SetStatValue
    from tradedag.workflow.condition_history import condition_fingerprint
    from tradedag.workflow.graph import dump

    def _snap(fid: str, text: str) -> FormulaSnapshot:
        defn = Definition(fid, fid, text, (), (Output("v", "number"),))
        use = FormulaUse(fid, ("v",), {}, INPUT_SPEC)
        return FormulaSnapshot(f"snap-{fid}", "r1", defn, use)

    inner_use = FormulaUse("f_inner", ("v",), {}, INPUT_SPEC)
    fallback_use = FormulaUse("f_fb", ("v",), {}, INPUT_SPEC)
    stat_use = FormulaUse("f_stat", ("v",), {}, INPUT_SPEC)
    outer_use = FormulaUse("f_outer", ("v",), {"p": FormulaOutputValue(inner_use, "v")}, INPUT_SPEC)

    fc = CompareCondition(FormulaOutputValue(outer_use, "v"), Comparison("gt", ConstantOperand(0)))
    expr_with_fb = CompareCondition(
        ExpressionValue("close", fallback=FormulaOutputValue(fallback_use, "v")),
        Comparison("gt", SetStatValue("avg", target=FormulaOutputValue(stat_use, "v"))),
    )
    rule = RouteRule("r1", "嵌套公式", ConditionGroup("all", (fc, expr_with_fb)))
    cfg = RouteNode("route", (rule,))

    base_snaps = {
        dump(outer_use): _snap("f_outer", "v := close"),
        dump(inner_use): _snap("f_inner", "v := 1"),
        dump(fallback_use): _snap("f_fb", "v := 2"),
        dump(stat_use): _snap("f_stat", "v := 3"),
    }
    fp_base = condition_fingerprint(cfg, rule, base_snaps)

    snaps_inner_changed = {**base_snaps, dump(inner_use): _snap("f_inner", "v := 10")}
    snaps_fb_changed = {**base_snaps, dump(fallback_use): _snap("f_fb", "v := 20")}
    snaps_stat_changed = {**base_snaps, dump(stat_use): _snap("f_stat", "v := 30")}

    assert condition_fingerprint(cfg, rule, snaps_inner_changed) != fp_base
    assert condition_fingerprint(cfg, rule, snaps_fb_changed) != fp_base
    assert condition_fingerprint(cfg, rule, snaps_stat_changed) != fp_base


def test_editing_upstream_compute_node_or_its_formula_resets_condition_history(workflow_setup) -> None:
    from tradedag.formula.models import ExpressionValue, FormulaOutputValue
    from tradedag.workflow.models import ComputedField, ComputeNode

    svc, _uow, _sources, market, formulas, _ledger, _execution, clock = workflow_setup
    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 0, tzinfo=BEIJING)
    market.quote.side_effect = lambda sec, _dl: _quote(sec, clock.now(), Decimal(15))

    formula_text = {"text": "v := close"}
    use_f = FormulaUse("f_base", ("v",), {}, INPUT_SPEC)

    def _snapshot(tx, run_id: str, u: FormulaUse) -> FormulaSnapshot:
        defn = Definition(
            u.formula_id,
            "基准公式",
            formula_text["text"],
            (),
            (Output("v", "number"),),
        )
        return FormulaSnapshot(f"snap-{run_id}-{formula_text['text']}", run_id, defn, u)

    dep = Dependencies((), ("last",), (), 0)
    formulas.validate_use.return_value = dep
    formulas.snapshot.side_effect = _snapshot
    formulas.dependencies.return_value = dep
    formulas.evaluate.side_effect = lambda _sn, _inp: {"v": 15.0}

    rule = RouteRule(
        "c2",
        "连续2次",
        ConditionGroup(
            "all",
            (CompareCondition(FieldOperand("computed", "derived"), Comparison("ge", ConstantOperand(20))),),
        ),
        confirmation=ConfirmationRule("consecutive_count", count=2),
        pass_mode="every_match",
    )

    def _graph(c2_expr: str) -> Graph:
        return Graph(
            (
                Node("entry", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual"))),
                Node("secs", 100, 0, True, SecuritiesNode("securities", (SEC_A,))),
                Node(
                    "c1", 200, 0, True, ComputeNode("compute", (ComputedField("base", FormulaOutputValue(use_f, "v")),))
                ),
                Node("c2", 300, 0, True, ComputeNode("compute", (ComputedField("derived", ExpressionValue(c2_expr)),))),
                Node("route", 400, 0, True, RouteNode("route", (rule,))),
            ),
            (
                Edge("e0", "entry", "start", "secs", "start", "start"),
                Edge("e1", "secs", "out", "c1", "in", "data"),
                Edge("e2", "c1", "out", "c2", "in", "data"),
                Edge("e3", "c2", "out", "route", "in", "data"),
            ),
        )

    w = svc.create("上游计算指纹图")
    wid = w.workflow_id
    rev = svc.save(wid, w.revision_id, _graph("base * 2")).revision_id
    svc.control_entry(wid, "entry", "resume")

    r1 = svc.trigger(wid, "entry", rev, "run-1")
    assert _finished(svc, r1.run_id).status == "succeeded"
    assert svc.port_members(r1.run_id, "route", "c2").total == 0

    formula_text["text"] = "v := close + 1"
    clock.now.return_value += timedelta(seconds=10)
    r2 = svc.trigger(wid, "entry", rev, "run-2-formula-edited")
    assert _finished(svc, r2.run_id).status == "succeeded"
    assert svc.port_members(r2.run_id, "route", "c2").total == 0

    rev2 = svc.save(wid, rev, _graph("base * 3")).revision_id
    clock.now.return_value += timedelta(seconds=10)
    r3 = svc.trigger(wid, "entry", rev2, "run-3-compute-edited")
    assert _finished(svc, r3.run_id).status == "succeeded"
    assert svc.port_members(r3.run_id, "route", "c2").total == 0

    clock.now.return_value += timedelta(seconds=10)
    r4 = svc.trigger(wid, "entry", rev2, "run-4-confirm")
    assert _finished(svc, r4.run_id).status == "succeeded"
    assert [m.security.code for m in svc.port_members(r4.run_id, "route", "c2").items] == ["000001"]
