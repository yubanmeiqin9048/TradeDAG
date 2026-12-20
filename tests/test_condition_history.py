from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from contracts.common import BEIJING, PositionKey, Problem, Rejected, Security
from contracts.data import InputSpec, Quote, Stamp
from contracts.formulas import Definition, Dependencies, FormulaSnapshot, FormulaUse, Output
from contracts.ledger import Position
from contracts.sources import SourceResult
from contracts.workflows import (
    CompareCondition,
    Comparison,
    ConditionGroup,
    ConfirmationRule,
    ConstantOperand,
    Edge,
    FieldOperand,
    FormulaCondition,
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
from tests.test_workflow_service import _finished, _ready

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

    # 1st & 2nd match: still confirming -> NOT delivered on r1, AND exclusive does NOT fall through to r2 or other!
    assert run_once("t1") == ([], [], [])
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t2") == ([], [], [])
    # 3rd match: passes once! (first_match includes initially-matching item)
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t3") == (["000001"], [], [])
    # 4th match: already passed -> NOT delivered on r1, AND STILL does NOT fall through to r2 or other!
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t4") == ([], [], [])

    # Explicit not_matched re-arms first_match (and falls to r2 since price=8 >= 5)
    prices[SEC_A] = Decimal(8)
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t5-false") == ([], ["000001"], [])

    # After re-arm, 3 consecutive matches pass again once
    prices[SEC_A] = Decimal(15)
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t6") == ([], [], [])
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t7") == ([], [], [])
    clock.now.return_value += timedelta(seconds=10)
    assert run_once("t8") == (["000001"], [], [])

    # Rising edge requires prior explicit not_matched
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

    # Initially matching: blocked even after 2+ matches!
    assert run_re("re1") == []
    clock.now.return_value += timedelta(seconds=10)
    assert run_re("re2") == []
    # Explicit not_matched arms rising_edge
    prices[SEC_A] = Decimal(8)
    clock.now.return_value += timedelta(seconds=10)
    assert run_re("re3-false") == []
    # Now 2 consecutive matches pass once, then 3rd is blocked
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

    # Duration seconds shared across two entries of same workflow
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

    # Entry 1 at 10:00:00 (0s), Entry 2 at 10:00:20 (20s), Entry 1 at 10:00:30 (30s -> passes!)
    assert trigger_entry("e1", "d1") == []
    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 20, tzinfo=BEIJING)
    assert trigger_entry("e2", "d2") == []
    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 30, tzinfo=BEIJING)
    assert trigger_entry("e1", "d3") == ["000001"]

    # Lunch break interrupts streak but preserves passed_in_streak!
    # Re-arm first with explicit not_matched at 11:20
    prices[SEC_A] = Decimal(5)
    clock.now.return_value = datetime(2026, 6, 1, 11, 20, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "rearm-am") == []
    # Match at 11:29:40 (0s), then after lunch at 13:00:20 -> lunch interrupted streak, so 0s again!
    prices[SEC_A] = Decimal(15)
    clock.now.return_value = datetime(2026, 6, 1, 11, 29, 40, tzinfo=BEIJING)
    assert trigger_entry("e1", "pre-lunch") == []
    clock.now.return_value = datetime(2026, 6, 1, 13, 0, 20, tzinfo=BEIJING)
    assert trigger_entry("e1", "post-lunch-0s") == []
    clock.now.return_value = datetime(2026, 6, 1, 13, 0, 50, tzinfo=BEIJING)
    assert trigger_entry("e1", "post-lunch-30s") == ["000001"]

    # Absence, unknown, pause, and recover interrupt streaks while preserving passed_in_streak!
    # First: SEC_A already passed -> pause/recover/absence do NOT re-arm passed_in_streak!
    svc.control_entry(wid, "e1", "pause")
    svc.control_entry(wid, "e1", "resume")
    svc.recover()
    clock.now.return_value = datetime(2026, 6, 1, 13, 5, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "still-passed-0") == []
    clock.now.return_value = datetime(2026, 6, 1, 13, 5, 40, tzinfo=BEIJING)
    assert trigger_entry("e1", "still-passed-40") == []

    # Re-arm via explicit not_matched, then test absence interrupts streak
    prices[SEC_A] = Decimal(5)
    clock.now.return_value = datetime(2026, 6, 1, 13, 10, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "rearm-2") == []
    prices[SEC_A] = Decimal(15)
    clock.now.return_value = datetime(2026, 6, 1, 13, 11, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "abs-start") == []
    # Stock absent from input
    active_list[:] = [SEC_B]
    clock.now.return_value = datetime(2026, 6, 1, 13, 11, 20, tzinfo=BEIJING)
    assert trigger_entry("e1", "abs-gone") == []
    # Stock returns at 13:11:40 -> streak was reset by absence, so 0s (not 40s)!
    active_list[:] = [SEC_A]
    clock.now.return_value = datetime(2026, 6, 1, 13, 11, 40, tzinfo=BEIJING)
    assert trigger_entry("e1", "abs-back-0") == []
    # Unknown (incomputable) interrupts streak
    prices[SEC_A] = Problem("missing_input", "缺行情", subject=SEC_A)
    clock.now.return_value = datetime(2026, 6, 1, 13, 12, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "unknown-break") == []
    prices[SEC_A] = Decimal(15)
    clock.now.return_value = datetime(2026, 6, 1, 13, 12, 20, tzinfo=BEIJING)
    assert trigger_entry("e1", "after-unknown-0") == []
    clock.now.return_value = datetime(2026, 6, 1, 13, 12, 50, tzinfo=BEIJING)
    assert trigger_entry("e1", "after-unknown-30") == ["000001"]

    # New Beijing trading day resets completely (even without explicit not_matched)
    clock.now.return_value = datetime(2026, 6, 2, 10, 0, 0, tzinfo=BEIJING)
    assert trigger_entry("e1", "day2-0") == []
    clock.now.return_value = datetime(2026, 6, 2, 10, 0, 30, tzinfo=BEIJING)
    assert trigger_entry("e1", "day2-30") == ["000001"]

    # Rename/move preserves history; substantive edit resets!
    # Currently SEC_A already passed on day2. Rename node/rule & move (x,y) -> STILL passed!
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

    # Substantive threshold edit resets history -> passes after 30s!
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

    # Per-unit condition history isolates uA vs uB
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
    # Round 1: both uA and uB flat (1/2)
    run_pu1 = svc.trigger(wid_pu, "entry", rev_pu, "pu-1")
    assert _finished(svc, run_pu1.run_id).status == "succeeded"
    assert svc.port_members(run_pu1.run_id, "r", "flat2").total == 0
    # Round 2: uA now holds SEC_A (not_matched), uB still flat (2/2 -> passes ONLY uB!)
    held.add(("uA", SEC_A))
    run_pu2 = svc.trigger(wid_pu, "entry", rev_pu, "pu-2")
    assert _finished(svc, run_pu2.run_id).status == "succeeded"
    (passed_m,) = svc.port_members(run_pu2.run_id, "r", "flat2").items
    assert (passed_m.security, passed_m.unit_ids) == (SEC_A, ("uB",))

    # Downstream trade failure does NOT refund first_match opportunity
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
                        TradeSizing("fixed_shares", 100),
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
    # Old body returns 0 (not_matched), new body returns 20 (matched)!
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
        ConditionGroup("all", (FormulaCondition(use, {"v": Comparison("ge", ConstantOperand(10))}, "all"),)),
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
            # Use two separate sources? Route takes 1 input, so share one source node with slow/fast or check via entry_id!
            Edge("d1", "s_slow", "out", "r", "in", "data"),
        ),
    )
    # Better: share ONE source node started by BOTH e_slow and e_fast, toggling slow vs fast per call!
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

    # Start slow run with OLD formula (body "v:1;" -> evaluates to 0 = not_matched!)
    slow_run = svc.trigger(wid, "e_slow", rev, "slow-old")
    assert entered_slow.wait(2)

    # Update formula to NEW body ("v:20;" -> evaluates to 20 = matched!)
    current_body["text"] = "v:20;"

    # Fast entry accumulates 2 matches under NEW formula
    r_fast1 = svc.trigger(wid, "e_fast", rev, "fast-1")
    assert _finished(svc, r_fast1.run_id).status == "succeeded"
    assert svc.port_members(r_fast1.run_id, "r", "hit").total == 0

    r_fast2 = svc.trigger(wid, "e_fast", rev, "fast-2")
    assert _finished(svc, r_fast2.run_id).status == "succeeded"
    assert svc.port_members(r_fast2.run_id, "r", "hit").total == 0

    # Now release slow run (OLD formula) which evaluates to not_matched!
    clock.now.return_value = datetime(2026, 6, 1, 10, 0, 6, tzinfo=BEIJING)
    release_slow.set()
    assert _finished(svc, slow_run.run_id).status == "succeeded"
    assert svc.port_members(slow_run.run_id, "r", "other").total == 1

    # Fast entry 3rd match under NEW formula MUST STILL PASS (old formula run did NOT pollute new progress)!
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

    # Match 1/2
    run1 = svc.trigger(wid, "entry", rev, "up-1")
    assert _finished(svc, run1.run_id).status == "succeeded"
    assert svc.port_members(run1.run_id, "route", "r2").total == 0

    # Upstream fails -> route becomes blocked -> interrupts streak!
    fail_source["fail"] = True
    clock.now.return_value += timedelta(seconds=10)
    run_fail = svc.trigger(wid, "entry", rev, "up-fail")
    assert _finished(svc, run_fail.run_id).status == "failed"

    # Next match starts back at 1/2 (NOT 2/2)
    fail_source["fail"] = False
    clock.now.return_value += timedelta(seconds=10)
    run2 = svc.trigger(wid, "entry", rev, "up-2")
    assert _finished(svc, run2.run_id).status == "succeeded"
    assert svc.port_members(run2.run_id, "route", "r2").total == 0

    # Inject a transient SQLite busy error on publish_node_result during the 2nd consecutive match:
    # retry must roll back the failed attempt and consume the opportunity exactly once (delivering SEC_A)!
    orig_publish = svc.store.publish_node_result
    busy_once = {"fired": False}

    def flaky_publish(tx, result, member_batches=(), condition_history=()):
        if result.node_id == "route" and result.status == "succeeded" and not busy_once["fired"]:
            busy_once["fired"] = True
            err = OperationalError("database is locked")
            err.sqlite_errorcode = SQLITE_BUSY
            raise err
        return orig_publish(tx, result, member_batches, condition_history=condition_history)

    monkeypatch.setattr(svc.store, "publish_node_result", flaky_publish)
    clock.now.return_value += timedelta(seconds=10)
    run3 = svc.trigger(wid, "entry", rev, "up-3-busy")
    assert _finished(svc, run3.run_id).status == "succeeded"
    assert busy_once["fired"] is True
    assert [m.security.code for m in svc.port_members(run3.run_id, "route", "r2").items] == ["000001"]

    # 3rd match is blocked because first_match was consumed once
    clock.now.return_value += timedelta(seconds=10)
    run4 = svc.trigger(wid, "entry", rev, "up-4")
    assert _finished(svc, run4.run_id).status == "succeeded"
    assert svc.port_members(run4.run_id, "route", "r2").total == 0
