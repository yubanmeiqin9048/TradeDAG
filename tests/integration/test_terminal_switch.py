from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
    BookLevel,
    Clock,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    Stamp,
    SystemClock,
)
from tradedag_sdk.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID, MarketCapability
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    SourceObservation,
    SourceReadMode,
    SourcesCapability,
    SourceStrategy,
)
from tradedag_sdk.terminal import (
    TERMINAL_API_VERSION,
    TERMINAL_CAPABILITY_ID,
    AccountEvidence,
    ExternalOrderRef,
    OrderEvidence,
    OrderRequest,
    QueryEvidence,
    ReconciliationEvidence,
    SendEvidence,
    SendGate,
    StopSignal,
    TerminalSecurity,
)

from tests.support.terminal_fake import Control, OfflineTerminal, order_fact
from tradedag.formula.models import ConstantValue
from tradedag.kernel.types import PositionKey, Side
from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.plugin_host import ManagedTerminalReader, PluginManager
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading import LateReplyStore, TerminalCall, TerminalQueryResult, TerminalSession
from tradedag.trading.models import Allocation, Batch, FeeRule, Intent, Pricing, TradeRule, TradeSizing, UnitConfig

RULE = FeeRule(Decimal("0.002"), Decimal(5), Decimal(0), Decimal("0.001"), Decimal("0.00025"), Decimal(5))


def _make_intent(
    now: datetime,
    code: str,
    node: str,
    priority: int,
    *,
    unit_id: str,
    side: Side = "buy",
    shares: int = 100,
    deadline: datetime | None = None,
) -> Intent:
    sizing = (
        TradeSizing("fixed_shares", ConstantValue(float(shares), "shares")) if side == "buy" else TradeSizing("all")
    )
    return Intent(
        node + code,
        "r" + node,
        node,
        0,
        PositionKey(unit_id, Security("SH", code)),
        side,
        sizing,
        TradeRule(priority, Pricing("counterparty", 1)),
        deadline if deadline is not None else now + timedelta(minutes=3),
    )


def _call(clock: Clock, budget: float, *, request_id: str = "") -> TerminalCall:
    return TerminalCall(
        deadline=clock.now() + timedelta(seconds=budget),
        budget_seconds=budget,
        request_id=request_id,
    )


def _request(clock: SystemClock) -> OrderRequest:
    return OrderRequest("test", clock.now().date(), TerminalSecurity("SH", "600001"), "buy", Decimal("10.00"), 100)


class _ControlledTerminal(OfflineTerminal):
    def __init__(self, clock: SystemClock, *, account_id: str = "test") -> None:
        super().__init__({"account_id": account_id}, clock)
        self.entered = Event()
        self.release = Event()
        self.finished = Event()
        self.send_count = 0
        self.cancel_count = 0
        self.query_count = 0
        self.order_to_return: OrderEvidence | None = None

    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        gate.dispatch(lambda: setattr(self, "send_count", self.send_count + 1))
        self.entered.set()
        try:
            assert self.release.wait(5)
            return SendEvidence("echo", ExternalOrderRef(self.account_id, request.order_date, "0008"), "回显")
        finally:
            self.finished.set()

    def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
        del request
        gate.dispatch(lambda: setattr(self, "cancel_count", self.cancel_count + 1))
        self.entered.set()
        try:
            assert self.release.wait(5)
            return SendEvidence("echo", reference, "撤单回显")
        finally:
            self.finished.set()

    def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        self.entered.set()
        try:
            assert self.release.wait(5)
            return super().account(deadline, stop=stop)
        finally:
            self.finished.set()

    def query(
        self,
        reference: ExternalOrderRef,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> QueryEvidence:
        del deadline, stop
        self.query_count += 1
        return QueryEvidence(self.order_to_return, ())


def test_managed_terminal_reader_tracks_trades_and_pauses_new_calls() -> None:
    clock = SystemClock()
    adapter = _ControlledTerminal(clock)
    reader = ManagedTerminalReader(adapter)
    req = _request(clock)
    ref = ExternalOrderRef("test", req.order_date, "0008")

    class _InstantGate:
        def __init__(self) -> None:
            self.dispatched = False

        def remaining(self) -> float:
            return 5.0

        def check(self) -> None:
            return None

        def dispatch(self, action: Callable[[], Any], *, verify_identity: Callable[[], None] | None = None) -> Any:
            if verify_identity is not None:
                verify_identity()
            self.dispatched = True
            return action()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(reader.cancel, req, ref, _InstantGate())
        assert adapter.entered.wait(2)
        assert reader.has_in_flight
        assert reader.has_in_flight_trade

        reader.pause_new_calls()
        with pytest.raises(Rejected) as read_err:
            reader.account(clock.now() + timedelta(seconds=5))
        assert read_err.value.problem.code == "busy"
        with pytest.raises(Rejected) as write_err:
            reader.send(req, _InstantGate())
        assert write_err.value.problem.code == "timeout"

        adapter.release.set()
        assert future.result(timeout=2).status == "echo"

    assert not reader.has_in_flight
    assert not reader.has_in_flight_trade
    reader.resume_new_calls()
    assert reader.query(ref, clock.now() + timedelta(seconds=5)).order is None


def test_session_begin_switch_vetoes_stuck_trade_and_allows_lingering_read() -> None:
    clock = SystemClock()
    trade_adapter = _ControlledTerminal(clock)
    trade_session = TerminalSession(trade_adapter, clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(trade_session.send, _request(clock), _call(clock, 5, request_id="o1"))
        try:
            assert trade_adapter.entered.wait(2)
            assert trade_session.has_in_flight_trade
            assert trade_session.begin_switch(0.05) is False
            assert trade_session.has_in_flight_trade
        finally:
            trade_adapter.release.set()
        assert pending.result(timeout=2).status == "echo"
    assert trade_session.begin_switch(0.05) is True
    assert trade_session.send(_request(clock), _call(clock, 1)).status == "not_sent"
    trade_session.resume_new_calls()
    trade_session.close()

    read_adapter = _ControlledTerminal(clock)
    read_session = TerminalSession(read_adapter, clock)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(read_session.account, _call(clock, 5))
        try:
            assert read_adapter.entered.wait(2)
            assert not read_session.has_in_flight_trade
            assert read_session.begin_switch(0.05) is True
            with pytest.raises(Rejected) as paused_err:
                read_session.account(_call(clock, 1))
            assert paused_err.value.problem.code == "busy"
        finally:
            read_adapter.release.set()
        assert reading.result(timeout=2).account_id == "test"
    read_session.close()


def test_late_send_and_cancel_replies_survive_session_replacement_once() -> None:
    clock = SystemClock()
    store = LateReplyStore()
    first_send_adapter = _ControlledTerminal(clock)
    first_session = TerminalSession(first_send_adapter, clock, late_replies=store)
    req = _request(clock)
    ref = ExternalOrderRef("test", req.order_date, "0008")

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending_send = pool.submit(first_session.send, req, _call(clock, 0.05, request_id="ord-send"))
        assert first_send_adapter.entered.wait(2)
        assert pending_send.result(timeout=2).status == "unknown"
        first_send_adapter.release.set()
        assert first_session.begin_switch(1.0) is True
    first_session.close()

    first_cancel_adapter = _ControlledTerminal(clock)
    cancel_session = TerminalSession(first_cancel_adapter, clock, late_replies=store)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending_cancel = pool.submit(cancel_session.cancel, req, ref, _call(clock, 0.05, request_id="ord-cancel"))
        assert first_cancel_adapter.entered.wait(2)
        assert pending_cancel.result(timeout=2).status == "unknown"
        first_cancel_adapter.release.set()
        assert cancel_session.begin_switch(1.0) is True
    cancel_session.close()

    second_adapter = _ControlledTerminal(clock)
    second_adapter.order_to_return = OrderEvidence(
        ref,
        TerminalSecurity("SH", "600001"),
        "buy",
        100,
        Decimal("10.00"),
        0,
        Decimal(0),
        "cancelled",
        100,
    )
    second_session = TerminalSession(second_adapter, clock, late_replies=store)
    try:
        send_res = second_session.query(None, _call(clock, 1, request_id="ord-send"))
        assert send_res.late_send is not None and send_res.late_send.reference == ref
        assert second_session.query(None, _call(clock, 1, request_id="ord-send")).late_send is None

        cancel_res = second_session.query(ref, _call(clock, 1, request_id="ord-cancel"))
        assert cancel_res.late_send is None
        assert cancel_res.late_cancel is not None and cancel_res.late_cancel.reference == ref
        assert cancel_res.query.order is not None and cancel_res.query.order.status == "cancelled"
        assert second_adapter.query_count == 1
        second_cancel_res = second_session.query(ref, _call(clock, 1, request_id="ord-cancel"))
        assert second_cancel_res.late_cancel is None
    finally:
        second_session.close()


class _SwitchableClock:
    def __init__(self, now: datetime) -> None:
        self._now = now
        self._mono = 100.0
        self.scheduler_wake = Event()

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono


def _wait_until(predicate: Callable[[], bool], *, timeout: float = 5.0, message: str) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if predicate():
            return
        sleep(0.01)
    raise AssertionError(message)


def _http_client(app: Any) -> TestClient:
    base = "http://127.0.0.1:9001"
    return TestClient(app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214), headers={"Origin": base})


def _api_call(http: TestClient, method: str, path: str, body: Any = None, *, expected: int | None = None) -> Any:
    headers = {"Idempotency-Key": uuid4().hex}
    resp = (
        http.request(method, path, headers=headers, json=body)
        if body is not None
        else http.request(method, path, headers=headers)
    )
    if expected is not None:
        assert resp.status_code == expected, f"{method} {path} -> {resp.status_code}: {resp.text}"
    else:
        assert resp.status_code < 400, f"{method} {path} -> {resp.status_code}: {resp.text}"
    return resp.json()


def _make_scripted_terminal_plugin(
    plugin_id: str,
    control: Control,
    *,
    with_sources: bool = False,
    with_secret: bool = False,
    mode_state: dict[str, Any] | None = None,
) -> PluginDescriptor:
    state = mode_state if mode_state is not None else {}

    class _SrcCap(SourcesCapability):
        def __init__(self, mode: str) -> None:
            self._mode = mode

        def strategies(self) -> tuple[SourceStrategy, ...]:
            return (SourceStrategy("s1", f"策略-{self._mode}"),)

        def read(
            self,
            strategy_id: str,
            trading_date: date,
            as_of: datetime,
            deadline: datetime,
            *,
            observed: tuple[Any, ...] = (),
            mode: SourceReadMode = "live",
            stop: StopSignal | None = None,
        ) -> SourceObservation:
            del strategy_id, trading_date, observed, mode, stop
            return SourceObservation(
                "complete", members=(Security("SZ", "000001"),), received_at=as_of, available_at=as_of
            )

    class _TermCap(OfflineTerminal):
        def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
            super().__init__(config, clock, control=control)

        def reconciliation(
            self,
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> ReconciliationEvidence:
            state["recon_calls"] = state.get("recon_calls", 0) + 1
            if state.get("recon_entered") is not None:
                state["recon_entered"].set()
            if state.get("recon_release") is not None:
                assert state["recon_release"].wait(5)
            if state.get("not_logged_in"):
                raise Rejected(Problem("read_failed", "未检测到已登录终端窗口"))
            if state.get("wrong_account"):
                return ReconciliationEvidence(
                    self.activity(start_date, end_date, deadline, stop=stop),
                    AccountEvidence("wrong-acct", self.clock.now(), Decimal(0), Decimal(0), (), ()),
                )
            if state.get("recon_incomplete"):
                return ReconciliationEvidence(
                    None,
                    self.account(deadline, stop=stop),
                    activity_error="历史委托读取失败：表格未复制成功",
                )
            return super().reconciliation(start_date, end_date, deadline, stop=stop)

        def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
            if state.get("block_send"):

                def dispatch() -> None:
                    control.commands.append(f"buy {request.security.code}")

                gate.dispatch(dispatch)
                state["send_entered"].set()
                assert state["send_release"].wait(5)
                return SendEvidence(
                    "echo",
                    ExternalOrderRef(self.account_id, request.order_date, control.contract),
                    "迟到回报",
                )
            return super().send(request, gate)

        def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
            if state.get("block_cancel"):
                gate.dispatch(lambda: control.commands.append(f"cancel -h {reference.contract_number}"))
                state["cancel_entered"].set()
                assert state["cancel_release"].wait(5)
                return SendEvidence("echo", reference, "迟到撤单回报")
            return super().cancel(request, reference, gate)

    class _Plugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._mode = str(config.get("mode", "v1"))
            self._term = _TermCap(config, context.clock)
            self._src = _SrcCap(self._mode)

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            fields = [
                ConfigField("account_id", "账户", "text", "核验身份"),
                ConfigField("mode", "模式", "text", "运行模式", default="v1"),
            ]
            if with_secret:
                fields.append(ConfigField("token", "凭据", "secret", "访问凭据", required=True))
            return tuple(fields)

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            if capability_id == TERMINAL_CAPABILITY_ID:
                return self._term
            if with_sources and capability_id == SOURCES_CAPABILITY_ID:
                return self._src
            return None

        def close(self) -> None:
            return None

    caps = {TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION}
    if with_sources:
        caps[SOURCES_CAPABILITY_ID] = SOURCES_API_VERSION
    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id=plugin_id,
            name=plugin_id,
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities=caps,
        ),
        plugin_class=_Plugin,
    )


def _make_market_plugin(clock: _SwitchableClock) -> PluginDescriptor:
    class _MktCap(MarketCapability):
        def _stamp(self) -> Stamp:
            at = clock.now()
            return Stamp("mkt-s", at, None, at.astimezone(BEIJING).date(), "mkt")

        def quotes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, Quote | Problem]:
            del deadline, stop
            want_book = "book" in fields
            st = self._stamp()
            levels = tuple(BookLevel(i, Decimal(9 + i), Decimal(200)) for i in range(1, 6)) if want_book else ()
            return {
                security: Quote(
                    security=security,
                    stamp=st,
                    last=Decimal("10.00"),
                    open=Decimal("10.00"),
                    previous_close=Decimal("10.00"),
                    change_rate=Decimal(0),
                    bids=levels,
                    asks=levels,
                    book_stamp=st if want_book else None,
                    high=Decimal("10.00"),
                    volume_shares=None,
                    amount=None,
                    low=Decimal("10.00"),
                    problems=(),
                )
                for security in securities
            }

        def facts(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, SecurityFacts | Problem]:
            del deadline, fields, stop
            st = self._stamp()
            return {
                security: SecurityFacts(
                    security,
                    st,
                    True,
                    False,
                    False,
                    upper_limit=Decimal("15.00"),
                    lower_limit=Decimal("8.00"),
                )
                for security in securities
            }

        def histories(
            self,
            securities: tuple[Security, ...],
            spec: Any,
            as_of: datetime,
            deadline: datetime,
            *,
            stop: Any = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

        def intraday_bars(
            self, securities: tuple[Security, ...], trading_date: date, deadline: datetime, *, stop: Any = None
        ) -> dict[Security, Any]:
            raise NotImplementedError

        def daily_bars_range(
            self,
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: Any = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

        def capital_changes(
            self, securities: tuple[Security, ...], deadline: datetime, *, stop: Any = None
        ) -> dict[Security, Any]:
            raise NotImplementedError

    class _MktPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return _MktCap() if capability_id == MARKET_CAPABILITY_ID else None

        def close(self) -> None:
            return None

    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="mkt",
            name="mkt",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
        ),
        plugin_class=_MktPlugin,
    )


def _create_live_run(http: TestClient, name: str) -> tuple[str, str]:
    wf = _api_call(http, "POST", "workflows", {"name": name})
    wid = wf["workflow_id"]
    graph = {
        "nodes": [
            {
                "node_id": "entry",
                "x": 0,
                "y": 0,
                "enabled": True,
                "config": {"kind": "trigger", "name": "手动入口", "schedule": {"mode": "manual"}},
            },
            {
                "node_id": "secs",
                "x": 200,
                "y": 0,
                "enabled": True,
                "config": {
                    "kind": "securities",
                    "securities": [{"market": "SH", "code": "600001"}],
                },
            },
        ],
        "edges": [
            {
                "edge_id": "e1",
                "source_node_id": "entry",
                "source_port_id": "start",
                "target_node_id": "secs",
                "target_port_id": "start",
                "kind": "start",
            }
        ],
    }
    saved_rev = _api_call(
        http,
        "POST",
        f"workflows/{wid}/revisions",
        {"expected_revision_id": wf["revision_id"], "graph": graph},
    )
    _api_call(http, "POST", f"workflows/{wid}/resume")
    _api_call(http, "POST", f"workflows/{wid}/entries/entry/resume")
    auth_before = _api_call(
        http,
        "PUT",
        f"workflows/{wid}/authorization",
        {"environment": "live", "authorized": True},
    )
    assert auth_before["live_authorized"] is True
    run_id = _api_call(
        http,
        "POST",
        f"workflows/{wid}/entries/entry/runs",
        {"revision_id": saved_rev["revision_id"]},
    )["run_id"]
    _wait_until(
        lambda: _api_call(http, "GET", f"runs/{run_id}")["status"] == "succeeded",
        message="初始轮次未完成",
    )
    return wid, run_id


def _terminal_cap(http: TestClient) -> dict[str, Any]:
    overview = _api_call(http, "GET", "plugins")
    return next(item for item in overview["capabilities"] if item["capability_id"] == "terminal")


def test_plugin_manager_calls_on_switch_abort_when_persist_fails() -> None:
    events: list[str] = []
    clock = SystemClock()
    control = Control(clock)

    class _FailingMemorySettings:
        def __init__(self) -> None:
            self.configs: dict[str, dict[str, ConfigValue]] = {"term_a": {"account_id": "test", "mode": "v1"}}
            self.single: dict[str, str | None] = {"terminal": "term_a"}
            self.multi: dict[str, tuple[str, ...]] = {}
            self.fail_save = False

        def plugin_config(self, plugin_id: str) -> Any:
            return dict(self.configs.get(plugin_id, {}))

        def save_plugin_config(self, plugin_id: str, values: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            if self.fail_save:
                raise OSError("disk full")
            self.configs[plugin_id] = dict(values)
            return dict(values)

        def update_plugin_config(
            self,
            plugin_id: str,
            updater: Callable[[Any], dict[str, ConfigValue]],
        ) -> dict[str, ConfigValue]:
            updated = updater(self.plugin_config(plugin_id))
            return self.save_plugin_config(plugin_id, updated)

        def remove_plugin_config_key(self, plugin_id: str, key: str) -> bool:
            return self.configs.get(plugin_id, {}).pop(key, None) is not None

        def delete_plugin_config(self, plugin_id: str) -> bool:
            return self.configs.pop(plugin_id, None) is not None

        def single_selection(self, capability_id: str) -> str | None:
            return self.single.get(capability_id)

        def multiple_selection(self, capability_id: str) -> tuple[str, ...]:
            return self.multi.get(capability_id, ())

        def set_single_selection(self, capability_id: str, plugin_id: str | None) -> str | None:
            self.single[capability_id] = plugin_id
            return plugin_id

        def update_multiple_selection(
            self, capability_id: str, updater: Callable[[tuple[str, ...]], Any]
        ) -> tuple[str, ...]:
            updated = tuple(updater(self.multiple_selection(capability_id)))
            self.multi[capability_id] = updated
            return updated

    settings = _FailingMemorySettings()
    manager = PluginManager(
        settings,
        clock,
        plugins=(_make_scripted_terminal_plugin("term_a", control),),
    )
    manager.set_switch_hooks(
        before_switch=lambda plan: events.append(f"before:{plan.replaced_plugins}"),
        on_switch=lambda plan: events.append(f"on:{plan.replaced_plugins}"),
        on_switch_abort=lambda plan: events.append(f"abort:{plan.replaced_plugins}"),
    )
    settings.fail_save = True
    try:
        with pytest.raises(Rejected):
            manager.save_plugin_config("term_a", {"account_id": "test", "mode": "v2"})
        assert events == ["before:('term_a',)", "abort:('term_a',)"]
    finally:
        manager.close()


@pytest.mark.parametrize("trade_op", ["send", "cancel"])
def test_host_in_flight_trade_vetoes_multi_capability_switch_holistically(tmp_path: Path, trade_op: str) -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    clock = _SwitchableClock(now)
    control = Control(clock)
    state: dict[str, Any] = {
        "block_send": trade_op == "send",
        "block_cancel": trade_op == "cancel",
        "send_entered": Event(),
        "send_release": Event(),
        "cancel_entered": Event(),
        "cancel_release": Event(),
    }
    combo = _make_scripted_terminal_plugin("combo", control, with_sources=True, mode_state=state)
    alt = _make_scripted_terminal_plugin("alt", control)
    data_dir = tmp_path / "data"
    settings = Settings(
        replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.save_plugin_config("combo", {"account_id": "test", "mode": "v1"})
    settings.save_plugin_config("alt", {"account_id": "test", "mode": "v2"})
    settings.set_single_selection("terminal", "combo")
    settings.update_multiple_selection("sources", lambda _cur: ("combo",))

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            plugins=(combo, alt),
            scheduler_wake=clock.scheduler_wake,
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        _wait_until(
            lambda: _terminal_cap(http)["terminal_session"]["connection_state"] == "connected",
            message="初始组合终端未完成连接核对",
        )
        session = app.state.execution.venue.session
        assert session is not None
        req = OrderRequest("test", now.date(), TerminalSecurity("SH", "600001"), "buy", Decimal("10.00"), 100)
        ref = ExternalOrderRef("test", now.date(), "0007")
        entered = state["send_entered"] if trade_op == "send" else state["cancel_entered"]
        release = state["send_release"] if trade_op == "send" else state["cancel_release"]

        with ThreadPoolExecutor(max_workers=1) as pool:
            if trade_op == "send":
                in_flight = pool.submit(session.send, req, _call(clock, 30, request_id="o-trade"))
            else:
                in_flight = pool.submit(session.cancel, req, ref, _call(clock, 30, request_id="o-trade"))
            try:
                assert entered.wait(2)
                rejected_save = _api_call(
                    http,
                    "PUT",
                    "plugins/combo/config",
                    {"values": {"account_id": "test", "mode": "v2"}},
                    expected=409,
                )
                assert "下单或撤单" in rejected_save["message"]
                cfg = _api_call(http, "GET", "plugins/combo/config")
                assert cfg["values"]["mode"] == "v1"
                strategies = _api_call(http, "GET", "strategies")
                assert strategies[0]["strategies"][0]["name"] == "策略-v1"

                rejected_select = _api_call(
                    http,
                    "PUT",
                    "plugins/capabilities/terminal",
                    {"plugin_id": "alt"},
                    expected=409,
                )
                assert "下单或撤单" in rejected_select["message"]
                assert _terminal_cap(http)["active_selection"] == ["combo"]
            finally:
                release.set()
            assert in_flight.result(timeout=3).status == "echo"

        switched = _api_call(http, "PUT", "plugins/combo/config", {"values": {"account_id": "test", "mode": "v2"}})
        assert switched["values"]["mode"] == "v2"
        strategies = _api_call(http, "GET", "strategies")
        assert strategies[0]["strategies"][0]["name"] == "策略-v2"


def test_host_secret_clear_still_revokes_immediately_during_in_flight_trade(tmp_path: Path) -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    clock = _SwitchableClock(now)
    control = Control(clock)
    state: dict[str, Any] = {
        "block_send": True,
        "send_entered": Event(),
        "send_release": Event(),
    }
    term = _make_scripted_terminal_plugin("term_sec", control, with_secret=True, mode_state=state)
    data_dir = tmp_path / "data"
    settings = Settings(
        replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.save_plugin_config("term_sec", {"account_id": "test", "mode": "v1", "token": "TOP_SECRET"})
    settings.set_single_selection("terminal", "term_sec")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            plugins=(term,),
            scheduler_wake=clock.scheduler_wake,
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        _wait_until(
            lambda: _terminal_cap(http)["terminal_session"]["connection_state"] == "connected",
            message="终端未完成连接",
        )
        old_session = app.state.execution.venue.session
        assert old_session is not None
        req = OrderRequest("test", now.date(), TerminalSecurity("SH", "600001"), "buy", Decimal("10.00"), 100)
        with ThreadPoolExecutor(max_workers=1) as pool:
            in_flight = pool.submit(old_session.send, req, _call(clock, 30, request_id="o-sec"))
            try:
                assert state["send_entered"].wait(2)
                cleared = _api_call(http, "DELETE", "plugins/term_sec/secrets/token", expected=200)
                assert cleared["secrets"]["token"] is False
                assert old_session.send(req, _call(clock, 1)).status == "not_sent"
            finally:
                state["send_release"].set()
            assert in_flight.result(timeout=3).status == "echo"


def test_host_terminal_switch_preserves_orders_late_reply_permissions_and_handles_recovery_states(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    clock = _SwitchableClock(now)
    control = Control(clock)
    state_a: dict[str, Any] = {}
    state_b: dict[str, Any] = {"recon_entered": Event(), "recon_release": Event()}
    state_offline: dict[str, Any] = {"not_logged_in": True}
    state_bad_acct: dict[str, Any] = {"wrong_account": True}
    state_incomplete: dict[str, Any] = {"recon_incomplete": True}
    term_a = _make_scripted_terminal_plugin("term_a", control, mode_state=state_a)
    term_b = _make_scripted_terminal_plugin("term_b", control, mode_state=state_b)
    term_offline = _make_scripted_terminal_plugin("term_offline", control, mode_state=state_offline)
    term_bad_acct = _make_scripted_terminal_plugin("term_bad_acct", control, mode_state=state_bad_acct)
    term_incomplete = _make_scripted_terminal_plugin("term_incomplete", control, mode_state=state_incomplete)

    data_dir = tmp_path / "data"
    settings = Settings(
        replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    for pid in ("term_a", "term_b", "term_offline", "term_bad_acct", "term_incomplete"):
        settings.save_plugin_config(pid, {"account_id": "test", "mode": pid})
    settings.set_single_selection("terminal", "term_a")
    settings.set_single_selection("market", "mkt")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            plugins=(term_a, term_b, term_offline, term_bad_acct, term_incomplete, _make_market_plugin(clock)),
            scheduler_wake=clock.scheduler_wake,
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        _wait_until(
            lambda: _terminal_cap(http)["terminal_session"]["connection_state"] == "connected",
            message="初始终端未连接",
        )
        ledger = app.state.ledger
        account = app.state.account
        execution = app.state.execution
        unit = ledger.create_unit(UnitConfig("实盘单元", 2))
        ledger.set_fee_rule(RULE)
        snapshot = account.latest_account()
        alloc = Allocation(
            unit_id=unit.unit_id,
            account_snapshot_id=snapshot.account_snapshot_id,
            cash=Decimal(60000),
            lots=(),
        )
        app.state.coordinator.confirm_allocation(account.preview_allocation(alloc).allocation_id)

        wid, run_id = _create_live_run(http, "许可保留工作流")
        intent = _make_intent(
            now,
            "600001",
            "buy",
            0,
            unit_id=unit.unit_id,
            shares=100,
            deadline=now + timedelta(minutes=10),
        )
        (plan_open, plan_waiting) = execution.plan_batch(
            Batch(
                "b1",
                wid,
                run_id,
                (
                    intent,
                    replace(
                        intent,
                        intent_id="wait-2",
                        position=replace(intent.position, security=Security("SZ", "000001")),
                    ),
                ),
            )
        )
        control.orders = (
            order_fact(
                "600001",
                "SH",
                "买入",
                "0007",
                "20261120",
                quantity=plan_open.shares,
                filled=0,
                price=str(plan_open.limit_price),
                status="已报",
                cancelled=0,
                amount=0,
            ),
        )
        original_deadline = plan_waiting.deadline
        original_order = app.state.coordinator.confirm_plan(plan_open.plan_id)
        with ledger.uow.read() as tx:
            reservations_before = ledger.reservations(tx, (unit.unit_id,))
        assert reservations_before

        _api_call(http, "PUT", "plugins/capabilities/terminal", {"plugin_id": "term_b"})
        assert state_b["recon_entered"].wait(2)
        reconnecting_view = _terminal_cap(http)["terminal_session"]
        assert reconnecting_view["connection_state"] == "reconnecting"
        assert reconnecting_view["orders_blocked"] is True
        with pytest.raises(Rejected), ledger.uow.read() as tx:
            execution.account_submission_check(tx, plan_waiting)
        state_b["recon_release"].set()
        _wait_until(
            lambda: _terminal_cap(http)["terminal_session"]["connection_state"] == "connected",
            message="同账户热切后未自动重连完成",
        )
        with ledger.uow.read() as tx:
            assert ledger.reservations(tx, (unit.unit_id,)) == reservations_before
            assert execution.get_plan_in_tx(tx, plan_waiting.plan_id).deadline == original_deadline
        assert execution.get_order(original_order.order_id).external_order_id == "0007"
        assert _api_call(http, "GET", f"workflows/{wid}")["live_authorized"] is True

        _api_call(http, "PUT", "plugins/capabilities/terminal", {"plugin_id": "term_bad_acct"})
        _wait_until(
            lambda: _terminal_cap(http)["terminal_session"]["identity"]["state"] == "failed",
            message="错误账户未被拒绝",
        )
        bad_view = _terminal_cap(http)["terminal_session"]
        assert bad_view["connection_state"] == "blocked"
        assert bad_view["orders_blocked"] is True
        assert bad_view["recovery_action"] == "verify_account"

        recon_calls_before = state_offline.get("recon_calls", 0)
        _api_call(http, "PUT", "plugins/capabilities/terminal", {"plugin_id": "term_offline"})
        offline_view = _terminal_cap(http)["terminal_session"]
        assert offline_view["connection_state"] == "offline"
        assert offline_view["orders_blocked"] is True
        assert offline_view["recovery_action"] == "connect"
        clock.scheduler_wake.set()
        assert state_offline.get("recon_calls", 0) == recon_calls_before

        _api_call(http, "POST", "terminal/connect", expected=503)
        not_logged_view = _terminal_cap(http)["terminal_session"]
        assert not_logged_view["login"]["state"] == "failed"
        assert not_logged_view["identity"]["state"] == "unverified"
        assert not_logged_view["orders_blocked"] is True
        assert not_logged_view["recovery_action"] == "check_login"
        status_rows = {row["service"]: row for row in _api_call(http, "GET", "status")}
        assert status_rows["terminal"]["state"] == "failed"
        assert account.latest_account().available_cash == Decimal(60000)

        _api_call(http, "PUT", "plugins/capabilities/terminal", {"plugin_id": "term_incomplete"})
        assert _terminal_cap(http)["terminal_session"]["connection_state"] == "offline"
        incomplete_cap = _api_call(http, "POST", "terminal/connect", expected=200)
        assert incomplete_cap["service_state"] == "limited"
        inc_view = incomplete_cap["terminal_session"]
        assert inc_view["login"]["state"] == "verified"
        assert inc_view["identity"]["state"] == "verified"
        assert inc_view["reconciliation"]["state"] == "failed"
        assert inc_view["orders_blocked"] is True
        assert inc_view["recovery_action"] == "reconcile"
        assert account.latest_account().available_cash == Decimal(60000)

        _api_call(http, "PUT", "plugins/capabilities/terminal", {"plugin_id": "term_a"})
        recovered_cap = _api_call(http, "POST", "terminal/connect", expected=200)
        assert recovered_cap["service_state"] == "available"
        assert recovered_cap["terminal_session"]["orders_blocked"] is False
        assert execution.get_order(original_order.order_id).external_order_id == "0007"
        with ledger.uow.read() as tx:
            assert ledger.reservations(tx, (unit.unit_id,)) == reservations_before


def test_host_late_send_callback_preserved_across_switch_with_zero_resend(tmp_path: Path) -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    clock = _SwitchableClock(now)
    control = Control(clock)
    state_a: dict[str, Any] = {
        "block_send": True,
        "send_entered": Event(),
        "send_release": Event(),
    }
    term_a = _make_scripted_terminal_plugin("term_a", control, mode_state=state_a)
    term_b = _make_scripted_terminal_plugin("term_b", control)
    data_dir = tmp_path / "data"
    settings = Settings(
        replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.save_plugin_config("term_a", {"account_id": "test", "mode": "a"})
    settings.save_plugin_config("term_b", {"account_id": "test", "mode": "b"})
    settings.set_single_selection("terminal", "term_a")
    settings.set_single_selection("market", "mkt")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            plugins=(term_a, term_b, _make_market_plugin(clock)),
            scheduler_wake=clock.scheduler_wake,
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        _wait_until(
            lambda: _terminal_cap(http)["terminal_session"]["connection_state"] == "connected",
            message="初始终端未连接",
        )
        ledger = app.state.ledger
        account = app.state.account
        execution = app.state.execution
        unit = ledger.create_unit(UnitConfig("实盘单元", 2))
        ledger.set_fee_rule(RULE)
        snapshot = account.latest_account()
        alloc = Allocation(
            unit_id=unit.unit_id,
            account_snapshot_id=snapshot.account_snapshot_id,
            cash=Decimal(60000),
            lots=(),
        )
        app.state.coordinator.confirm_allocation(account.preview_allocation(alloc).allocation_id)

        wid, run_id = _create_live_run(http, "迟到回报工作流")
        intent = _make_intent(
            now,
            "600001",
            "buy",
            0,
            unit_id=unit.unit_id,
            shares=100,
            deadline=now + timedelta(minutes=10),
        )
        (plan,) = execution.plan_batch(Batch("b-late", wid, run_id, (intent,)))
        plan_short = replace(plan, deadline=now + timedelta(seconds=0.08))
        with ledger.uow.write() as tx:
            execution.store.save_plan(tx, plan_short)

        order = app.state.coordinator.confirm_plan(plan_short.plan_id)
        assert order.external_order_id is None and order.termination == "unknown"
        assert state_a["send_entered"].wait(2)
        with ledger.uow.read() as tx:
            reserves_before = ledger.reservations(tx, (unit.unit_id,))
        assert reserves_before

        state_a["send_release"].set()
        _wait_until(
            lambda: not app.state.execution.venue.session.has_in_flight_trade,
            message="在途发送线程未结束",
        )

        _api_call(http, "PUT", "plugins/capabilities/terminal", {"plugin_id": "term_b"})
        _wait_until(
            lambda: _terminal_cap(http)["terminal_session"]["connection_state"] == "connected",
            message="切换后未自动重连",
        )
        queried = app.state.coordinator.query_order(order.order_id)
        assert queried.external_order_id == control.contract
        assert len(control.commands) == 1
        assert app.state.coordinator.confirm_plan(plan_short.plan_id).order_id == order.order_id
        with ledger.uow.read() as tx:
            assert ledger.reservations(tx, (unit.unit_id,)) == reserves_before


def test_host_late_cancel_callback_preserved_across_switch_and_surfaced_by_order_evidence(tmp_path: Path) -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    clock = _SwitchableClock(now)
    control = Control(clock)
    state_a: dict[str, Any] = {
        "block_cancel": True,
        "cancel_entered": Event(),
        "cancel_release": Event(),
    }
    term_a = _make_scripted_terminal_plugin("term_a", control, mode_state=state_a)
    term_b = _make_scripted_terminal_plugin("term_b", control)
    data_dir = tmp_path / "data"
    settings = Settings(
        replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.save_plugin_config("term_a", {"account_id": "test", "mode": "a"})
    settings.save_plugin_config("term_b", {"account_id": "test", "mode": "b"})
    settings.set_single_selection("terminal", "term_a")
    settings.set_single_selection("market", "mkt")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            plugins=(term_a, term_b, _make_market_plugin(clock)),
            scheduler_wake=clock.scheduler_wake,
            synchronous="OFF",
        ) as app,
        _http_client(app) as http,
    ):
        _wait_until(
            lambda: _terminal_cap(http)["terminal_session"]["connection_state"] == "connected",
            message="初始终端未连接",
        )
        ledger = app.state.ledger
        account = app.state.account
        execution = app.state.execution
        unit = ledger.create_unit(UnitConfig("实盘单元", 2))
        ledger.set_fee_rule(RULE)
        snapshot = account.latest_account()
        alloc = Allocation(
            unit_id=unit.unit_id,
            account_snapshot_id=snapshot.account_snapshot_id,
            cash=Decimal(60000),
            lots=(),
        )
        app.state.coordinator.confirm_allocation(account.preview_allocation(alloc).allocation_id)

        wid, run_id = _create_live_run(http, "迟到撤单工作流")
        intent = _make_intent(
            now,
            "600001",
            "buy",
            0,
            unit_id=unit.unit_id,
            shares=100,
            deadline=now + timedelta(minutes=10),
        )
        (plan,) = execution.plan_batch(Batch("b-late-cancel", wid, run_id, (intent,)))
        order = app.state.coordinator.confirm_plan(plan.plan_id)
        assert order.external_order_id == control.contract
        with ledger.uow.read() as tx:
            reserves_before = ledger.reservations(tx, (unit.unit_id,))
        assert reserves_before

        commands_before_cancel = len(control.commands)
        with pytest.raises((TimeoutError, Rejected)):
            app.state.execution.venue.cancel(order, now + timedelta(seconds=0.08))
        assert state_a["cancel_entered"].wait(2)
        state_a["cancel_release"].set()
        _wait_until(
            lambda: not app.state.execution.venue.session.has_in_flight_trade,
            message="在途撤单线程未结束",
        )

        _api_call(http, "PUT", "plugins/capabilities/terminal", {"plugin_id": "term_b"})
        _wait_until(
            lambda: _terminal_cap(http)["terminal_session"]["connection_state"] == "connected",
            message="切换后未自动重连",
        )

        status_items = _api_call(http, "GET", "status")
        term_status = next(item for item in status_items if item["service"] == "terminal")
        assert term_status["terminal_session"]["connection_state"] == "connected"

        terminal = app.state.execution.venue
        ref = ExternalOrderRef("test", now.date(), control.contract)
        unmatched_res = terminal.session.query(None, _call(clock, 5, request_id=order.order_id))
        assert unmatched_res.late_cancel is not None and unmatched_res.late_cancel.reference == ref
        late_ev = terminal.order_evidence(order, unmatched_res, require_match=True)
        assert late_ev.fact == "accepted"
        assert late_ev.external_order_id == control.contract
        assert "迟到撤单回报" in late_ev.source_reference
        assert late_ev.cancelled_shares is None

        terminal.late_replies.record_cancel(order.order_id, unmatched_res.late_cancel)
        queried_ev = terminal.query(order, now + timedelta(seconds=5))
        assert queried_ev.external_order_id == control.contract
        assert "迟到撤单回报" in queried_ev.source_reference
        with pytest.raises(Rejected) as second_exc:
            terminal.query(order, now + timedelta(seconds=5))
        assert second_exc.value.problem.code == "insufficient_evidence"

        matched_query = QueryEvidence(
            order=OrderEvidence(
                ref,
                TerminalSecurity(plan.position.security.market, plan.position.security.code),
                plan.side,
                plan.shares,
                plan.limit_price,
                0,
                Decimal(0),
                "cancelled",
                plan.shares,
            ),
            fills=(),
            not_found=False,
        )
        matched_ev = terminal.order_evidence(
            order,
            TerminalQueryResult(query=matched_query, late_cancel=unmatched_res.late_cancel),
            require_match=True,
        )
        assert matched_ev.fact == "remainder_cancelled"
        assert "迟到撤单回报" in matched_ev.source_reference

        assert len(control.commands) == commands_before_cancel + 1
        with ledger.uow.read() as tx:
            assert ledger.reservations(tx, (unit.unit_id,)) == reserves_before
