from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import Mock, create_autospec

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from tradedag_sdk import Bar, History, InputSpec, Quote, Security, Stamp
from tradedag_sdk.sources import ObservedMember, SourceObservation, SourceReadMode, SourceStrategy
from tradedag_sdk.types import Clock, PositionKey, Problem, Rejected

from tests.support.market_fake import configure_batches
from tests.support.memory_uow import MemoryUnitOfWork
from tradedag.formula._sql import FormulaStore
from tradedag.formula.builtins import BUILTIN_FORMULAS
from tradedag.formula.models import (
    ConstantValue,
    Definition,
    FormulaInputs,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    Output,
    Parameter,
    PositionContext,
    Preset,
    Reference,
)
from tradedag.formula.service import FormulaService
from tradedag.http.routes.formulas import router as formulas_router
from tradedag.kernel.tx import ReadTx, TransactionError, UnitOfWork, WriteTx
from tradedag.kernel.types import ChangeTopic
from tradedag.market.models import MarketData
from tradedag.platform.db import WorkbenchDatabase, resource_revision
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources.models import SourceResult, Sources, Strategy
from tradedag.sources.service import MultiSourceService, SourcePluginEntry
from tradedag.trading.models import Execution, Ledger
from tradedag.watchlist import WatchlistService
from tradedag.workflow import WorkflowReferences, WorkflowService
from tradedag.workflow.models import (
    Edge,
    Graph,
    ManualSchedule,
    Node,
    SetNode,
    SortNode,
    SortTerm,
    SourceNode,
    TakeNode,
    TriggerNode,
    WatchlistNode,
)
from tradedag.workflow.trial import BatchTrialOutcome, run_batch_trial

BREAKOUT = next(d for d in BUILTIN_FORMULAS if d.formula_id == "builtin-volume-breakout")
BJ = timezone(timedelta(hours=8))
START = datetime(2026, 11, 20, 9, 27, tzinfo=BJ)
END = START + timedelta(minutes=3)
ENGINE_NOW = datetime(2026, 11, 20, 8, tzinfo=UTC)
ENGINE_SECURITY = Security("SZ", "000001")
ENGINE_STAMP = Stamp("bars", ENGINE_NOW, None, ENGINE_NOW.date(), "固定输入")
STRATEGIES = (
    SourceStrategy("alpha", "策略甲"),
    SourceStrategy("beta", "策略乙"),
)


class _ReferencesView:
    def __init__(self) -> None:
        self.saved: tuple[Reference, ...] = ()

    def references(self, tx: ReadTx, formula_id: str) -> tuple[Reference, ...]:
        assert resource_revision(tx) >= 0
        return tuple(r for r in self.saved if r.use.formula_id == formula_id)


class _SourceClock:
    def __init__(self) -> None:
        self.at = START

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return (self.at - START).total_seconds()


class _FakeSourceReader:
    def __init__(
        self,
        handler: Callable[[str, date, datetime, tuple[ObservedMember, ...]], SourceObservation],
        *,
        catalog: tuple[SourceStrategy, ...] = STRATEGIES,
    ) -> None:
        self._handler = handler
        self._catalog = catalog

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return self._catalog

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
        mode: SourceReadMode = "live",
    ) -> SourceObservation:
        del as_of, mode
        return self._handler(strategy_id, trading_date, deadline, observed)


def _securities(*codes: str, name: str | None = "样本") -> tuple[Security, ...]:
    return tuple(Security("SH" if code.startswith(("6", "9")) else "SZ", code, name) for code in codes)


def _engine_fixture(
    definition: Definition, output: str | None, count: int, close: int = 12, volume: int = 30000
) -> tuple[FormulaSnapshot, FormulaInputs]:
    spec = InputSpec("1m", "none", False, count)
    starts = [
        datetime(2026, 11, day, 1, 30, tzinfo=UTC) + timedelta(minutes=i + (90 if i >= 120 else 0))
        for day in (18, 19, 20)
        for i in range(240)
    ][-count:]
    prices = [10] * (count - 1) + [close]
    bars = tuple(
        Bar(
            starts[i],
            starts[i] + timedelta(minutes=1),
            True,
            Decimal(10),
            Decimal(12 if definition.formula_id == "builtin-kdj" or i == count - 1 else 11),
            Decimal(8),
            Decimal(price),
            Decimal(volume if i == count - 1 else 10000),
            Decimal((volume if i == count - 1 else 10000) * price),
        )
        for i, price in enumerate(prices)
    )
    use = FormulaUse(
        definition.formula_id,
        (output,) if output is not None else (),
        {p.name: ConstantValue(p.default) for p in definition.parameters},
        spec,
    )
    return FormulaSnapshot("snap", "run", definition, use), FormulaInputs(
        ENGINE_SECURITY, History(ENGINE_SECURITY, spec, ENGINE_STAMP, bars), None, None
    )


@pytest.fixture
def library() -> Iterator[tuple[FormulaService, MemoryUnitOfWork, _ReferencesView]]:
    uow = MemoryUnitOfWork()
    refs = _ReferencesView()
    try:
        yield FormulaService(uow, refs), uow, refs
    finally:
        uow.close()


@pytest.fixture
def disk_library(tmp_path: Path) -> tuple[FormulaService, WorkbenchDatabase, _ReferencesView]:
    uow = replace(
        WorkbenchDatabase.initialize(tmp_path / "workbench", components=ALL_SCHEMA_COMPONENTS),
        synchronous="OFF",
    )
    refs = _ReferencesView()
    return FormulaService(uow, refs), uow, refs


def test_current_definition_cannot_break_saved_graph_or_change_old_run(
    disk_library: tuple[FormulaService, WorkbenchDatabase, _ReferencesView],
) -> None:
    library, uow, refs = disk_library
    current = library.save_formula(replace(BREAKOUT, formula_id="custom-breakout", builtin=False)).definition
    use = FormulaUse(
        current.formula_id,
        ("放量突破",),
        {"N": ConstantValue(20), "MULT": ConstantValue(2)},
        InputSpec("day", "none", False, 21),
    )
    refs.saved = (Reference("graph", "revision", "node", "candidate", use),)
    with uow.write() as tx:
        library.validate_use(tx, use, "candidate")
        old = library.snapshot(tx, "first", use)
    with pytest.raises(Rejected) as caught:
        library.save_formula(
            replace(current, text=current.text.replace("V>REF(MA(V,N),1)*MULT AND C>REF(HHV(H,N),1)", "持仓成本价>0"))
        )
    assert (caught.value.problem.code, caught.value.problem.workflow_id, caught.value.problem.node_id) == (
        "reference_conflict",
        "graph",
        "node",
    )
    assert library.get_formula(use.formula_id) == current
    changed = library.save_formula(
        replace(current, text=current.text.replace("V>REF(MA(V,N),1)*MULT AND C>REF(HHV(H,N),1)", "C>REF(HHV(H,N),1)"))
    ).definition
    with uow.write() as tx:
        new = library.snapshot(tx, "second", use)
    reopened = FormulaService(
        WorkbenchDatabase.open(uow.directory, components=ALL_SCHEMA_COMPONENTS), _ReferencesView()
    )
    assert reopened.get_snapshot(old.snapshot_id).definition == current
    assert reopened.get_snapshot(new.snapshot_id).definition == changed
    assert old.snapshot_id != new.snapshot_id


def test_referenced_filter_only_formula_cannot_change_to_named_output(
    library: tuple[FormulaService, MemoryUnitOfWork, _ReferencesView],
) -> None:
    service, _uow, refs = library
    builtin_board = service.get_formula("builtin-exclude-board")
    original = service.save_formula(replace(builtin_board, formula_id="custom-exclude-board", builtin=False)).definition
    use = FormulaUse(
        original.formula_id,
        (),
        {p.name: ConstantValue(p.default) for p in original.parameters},
        InputSpec("day", "none", False, 1),
    )
    refs.saved = (Reference("graph", "revision", "node", "candidate", use),)
    updated = service.save_formula(replace(original, name="更新标题")).definition
    assert updated.name == "更新标题"
    with pytest.raises(Rejected) as caught:
        service.save_formula(replace(updated, text="指标:1;", outputs=(Output("指标", "number"),)))
    assert caught.value.problem.code == "reference_conflict"
    assert service.get_formula(original.formula_id) == updated


def test_preset_edit_and_delete_never_change_copied_use(
    library: tuple[FormulaService, MemoryUnitOfWork, _ReferencesView],
) -> None:
    service, _uow, _refs = library
    original = Preset(preset_id="p", formula_id="builtin-volume-breakout", name="短线", parameters={"N": 5, "MULT": 2})
    copied = service.save_preset(original).parameters.copy()
    edited = original.model_copy(update={"parameters": {"N": 5, "MULT": 3}})
    assert service.save_preset(edited) == edited
    assert service.presets("builtin-volume-breakout") == (edited,)
    assert service.delete_preset("builtin-volume-breakout", "p") == edited
    with pytest.raises(Rejected) as missing:
        service.delete_preset("builtin-volume-breakout", "p")
    assert missing.value.problem.code == "not_found"
    assert service.presets("builtin-volume-breakout") == ()
    assert copied == {"N": 5, "MULT": 2}


def test_formula_routes_trial_draft_and_archive_keep_saved_use(
    library: tuple[FormulaService, MemoryUnitOfWork, _ReferencesView],
) -> None:
    service, uow, _refs = library

    class TrialClock:
        def now(self) -> datetime:
            return datetime(2026, 11, 20, 6, tzinfo=UTC)

        def monotonic(self) -> float:
            return 0.0

    app = FastAPI()
    app.state.formulas = service
    app.state.workflows = Mock()
    app.state.market = Mock(spec_set=MarketData)
    app.state.market.cached_name.return_value = None
    app.state.ledger = Mock(spec_set=Ledger)
    app.state.clock = TrialClock()
    app.include_router(formulas_router)
    client = TestClient(app)
    prefix = "/api/workbench/formulas"
    assert client.get(prefix, params={"limit": 1}).json()["total"] == len(BUILTIN_FORMULAS)
    custom = service.save_formula(replace(BREAKOUT, formula_id="custom-volume-breakout", builtin=False)).definition
    draft = replace(custom, text="放量突破:1;")
    body = TypeAdapter(Definition).dump_python(draft, mode="json")
    use = FormulaUse(
        draft.formula_id,
        ("放量突破",),
        {"N": ConstantValue(20), "MULT": ConstantValue(2)},
        InputSpec("day", "none", False, 21),
    )
    trial = {
        "mode": "security",
        "security": {"market": "SH", "code": "600000"},
        "definition": body,
        "use": TypeAdapter(FormulaUse).dump_python(use, mode="json"),
    }
    reply = client.post(prefix + "/trial-batch", json=trial)
    assert reply.status_code == 200, reply.text
    (item,) = reply.json()["items"]
    assert (item["outputs"]["放量突破"], reply.json()["stamps"]) == (1, [])
    assert item["matched"] is None
    board = service.get_formula("builtin-exclude-board")
    condition_use = FormulaUse(
        board.formula_id, (), {p.name: ConstantValue(p.default) for p in board.parameters}, use.inputs
    )
    for code, matched in (("600000", True), ("688001", False)):
        reply = client.post(
            prefix + "/trial-batch",
            json={
                "mode": "security",
                "security": {"market": "SH", "code": code},
                "definition": TypeAdapter(Definition).dump_python(board, mode="json"),
                "use": TypeAdapter(FormulaUse).dump_python(condition_use, mode="json"),
            },
        )
        assert reply.status_code == 200, reply.text
        (item,) = reply.json()["items"]
        assert (item["matched"], item["outputs"], reply.json()["stamps"]) == (matched, {}, [])
    assert client.get(prefix + "/custom-volume-breakout").json()["text"] == custom.text
    assert client.post(prefix + "/custom-volume-breakout/archive").json()["archived"] is True
    with uow.read() as tx:
        service.validate_use(tx, use, "candidate")


@pytest.mark.parametrize(
    ("age", "output", "expected"),
    [
        (5, "现值", 12),
        (60, "开盘", 10),
        (60, "昨收", 10),
        (5, "涨幅", 0.2),
        (5, "最低", 9),
        (0, "持仓值", 25),
        (0, "失败", "read_failed"),
    ],
)
def test_trial_collects_selected_evidence_and_locates_read_errors(
    library: tuple[FormulaService, MemoryUnitOfWork, _ReferencesView],
    age: int,
    output: str,
    expected: float | str,
) -> None:
    service, _uow, _refs = library
    now = datetime(2026, 11, 20, 6, tzinfo=UTC)
    sec = Security("SZ", "000001")
    key = PositionKey("unit", sec)
    stamp = Stamp("q", now - timedelta(seconds=age), None, now.date(), "固定行情")
    clock, market, ledger = Mock(spec_set=Clock), Mock(spec_set=MarketData), Mock(spec_set=Ledger)
    configure_batches(market)
    clock.now.return_value = now
    market.quote.return_value = Quote(
        sec,
        stamp,
        Decimal(12),
        Decimal(10),
        Decimal(10),
        Decimal(20),
        None,
        None,
        (),
        (),
        None,
        low=Decimal(9),
        high=None,
        volume_shares=None,
        amount=None,
        problems=(),
    )
    market.history.side_effect = Rejected(Problem("read_failed", "来源读取失败"))
    ledger.positions.return_value = ()
    ledger.context.return_value = PositionContext(key, Decimal(9), now.date(), 5, Decimal(25))
    definition = Definition(
        "trial",
        "试算",
        "现值:DYNAINFO(7);\n开盘:DYNAINFO(4);\n持仓值:持仓收益率;\n失败:IF(1,2,C);\n昨收:DYNAINFO(3);\n涨幅:DYNAINFO(14);\n最低:DYNAINFO(6);",
        (),
        tuple(Output(name, "number") for name in ("现值", "开盘", "持仓值", "失败", "昨收", "涨幅", "最低")),
    )
    use = FormulaUse("trial", (output,), {}, InputSpec("day", "none", False, 1))
    subject = key if output == "持仓值" else sec
    if expected == "read_failed":
        with pytest.raises(Rejected) as caught:
            run_batch_trial(
                service,
                None,
                market,
                ledger,
                clock,
                mode="holding" if output == "持仓值" else "security",
                security=None if output == "持仓值" else sec,
                position=key if output == "持仓值" else None,
                definition=definition,
                use=use,
            )
        assert caught.value.problem.code == "read_failed"
    else:
        outcome = run_batch_trial(
            service,
            None,
            market,
            ledger,
            clock,
            mode="holding" if output == "持仓值" else "security",
            security=None if output == "持仓值" else sec,
            position=key if output == "持仓值" else None,
            definition=definition,
            use=use,
        )
        (item,) = outcome.items
        if isinstance(expected, str):
            assert item.status == "not_computable"
            assert item.problem is not None
            assert (item.problem.code, item.problem.subject, item.problem.output) == (
                expected,
                subject,
                output,
            )
        else:
            assert item.status == "ok"
            assert item.outputs[output] == expected
            assert stamp in outcome.stamps


def test_multiple_output_references_protect_all_names_and_restore_snapshot(
    disk_library: tuple[FormulaService, WorkbenchDatabase, _ReferencesView],
) -> None:
    service, uow, refs = disk_library
    definition = Definition(
        "multi",
        "多输出",
        "甲:1;乙:2;未选:持仓成本价;",
        (),
        (Output("甲", "number"), Output("乙", "number"), Output("未选", "number")),
    )
    service.save_formula(definition)
    use = FormulaUse("multi", ("甲", "乙"), {}, InputSpec("day", "none", False, 5))
    refs.saved = (Reference("graph", "revision", "filter", "candidate", use),)
    with uow.write() as tx:
        service.validate_use(tx, use, "candidate")
        snapshot = service.snapshot(tx, "run", use)
        with pytest.raises(Rejected) as position:
            service.validate_use(tx, replace(use, outputs=("甲", "未选")), "candidate")
        assert position.value.problem.output == "未选"
    for changed, expected_fragment in (
        (
            replace(definition, text="甲:1;未选:持仓成本价;", outputs=(definition.outputs[0], definition.outputs[2])),
            "缺少输出 乙",
        ),
        (
            replace(definition, outputs=(definition.outputs[0], Output("乙", "signal"), definition.outputs[2])),
            "被引用输出 乙 的类型变更",
        ),
    ):
        with pytest.raises(Rejected) as caught:
            service.save_formula(changed)
        assert (caught.value.problem.code, caught.value.problem.output, caught.value.problem.node_id) == (
            "reference_conflict",
            "乙",
            "filter",
        )
        assert caught.value.problem.line is None
        assert caught.value.problem.column is None
        assert expected_fragment in caught.value.problem.message
        assert "filter" in caught.value.problem.message
    service.save_formula(replace(definition, text="甲:3;乙:4;未选:持仓成本价;"))
    reopened = FormulaService(
        WorkbenchDatabase.open(uow.directory, components=ALL_SCHEMA_COMPONENTS), _ReferencesView()
    )
    assert reopened.get_snapshot(snapshot.snapshot_id) == snapshot


@pytest.fixture
def draft_trial(
    library: tuple[FormulaService, MemoryUnitOfWork, _ReferencesView],
) -> Iterator[tuple[Callable[..., BatchTrialOutcome], list[SourceObservation], MultiSourceService]]:
    service, uow, _refs = library
    clock = _SourceClock()
    market = Mock(spec_set=MarketData)
    ledger = Mock(spec_set=Ledger)
    observations: list[SourceObservation] = []
    reader = _FakeSourceReader(lambda *_args: observations.pop(0))
    sources = MultiSourceService(clock, [SourcePluginEntry("sample", "测试来源", reader)])
    workflows = WorkflowService(
        uow,
        sources,
        market,
        service,
        ledger,
        Mock(spec_set=Execution),
        clock,
        watchlists=WatchlistService(uow, clock, market),
    )

    def trial(*configs: SourceNode | WatchlistNode) -> BatchTrialOutcome:
        nodes = tuple(Node(str(index), 0, 0, True, config) for index, config in enumerate(configs))
        target = Node("end", 200, 0, True, TakeNode("take", 1))
        if len(nodes) == 1:
            graph = Graph((*nodes, target), (Edge("output", nodes[0].node_id, "out", "end", "in", "data"),))
        else:
            graph = Graph(
                (*nodes, Node("union", 100, 0, True, SetNode("set", "union")), target),
                (
                    *(Edge(node.node_id, node.node_id, "out", "union", "in", "data") for node in nodes),
                    Edge("output", "union", "out", "end", "in", "data"),
                ),
            )
        return run_batch_trial(
            service,
            workflows,
            market,
            ledger,
            clock,
            mode="collection",
            graph=graph,
            node_id="end",
            value_spec=ConstantValue(1),
        )

    try:
        yield trial, observations, sources
    finally:
        workflows.close()
        sources.close()


def test_draft_trial_does_not_treat_missing_watchlist_as_empty(
    draft_trial: tuple[Callable[..., BatchTrialOutcome], list[SourceObservation], MultiSourceService],
) -> None:
    trial, _, _ = draft_trial
    with pytest.raises(Rejected) as error:
        trial(WatchlistNode("watchlist", "deleted"))
    assert error.value.problem.code == "not_found"
    assert "deleted" in error.value.problem.message


def test_draft_trial_rejects_pending_source_without_publishing_partial_members(
    draft_trial: tuple[Callable[..., BatchTrialOutcome], list[SourceObservation], MultiSourceService],
) -> None:
    trial, observations, sources = draft_trial
    observations.extend(
        [
            SourceObservation("pending", _securities("600001"), START),
            SourceObservation("complete", (), START, available_at=START),
        ]
    )
    with pytest.raises(Rejected, match="尚未完成"):
        trial(SourceNode("source", "sample", "alpha"))
    formal = sources.candidates("sample", "alpha", START.date(), END)
    assert (formal.status, formal.members) == ("ready", ())


def test_draft_trial_shares_confirmed_pit_response_across_channel(
    draft_trial: tuple[Callable[..., BatchTrialOutcome], list[SourceObservation], MultiSourceService],
) -> None:
    trial, observations, sources = draft_trial
    observations.extend(
        SourceObservation("complete", _securities(code), START, available_at=START)
        for code in ("600001", "600002", "600003")
    )
    src = SourceNode("source", "sample", "alpha")
    for _ in range(2):
        (item,) = trial(src, src).items
        assert (item.subject, item.status, item.outputs) == (_securities("600001")[0], "ok", {"结果": 1.0})
    assert sources.candidates("sample", "alpha", START.date(), END).members == _securities("600001")


def test_trial_returns_named_outputs_with_one_dependency_collection(
    library: tuple[FormulaService, MemoryUnitOfWork, _ReferencesView],
) -> None:
    service, _uow, _refs = library
    definition = Definition(
        "trial-multi", "试算多输出", "甲:C;乙:MA(C,3);", (), (Output("甲", "number"), Output("乙", "number"))
    )
    snapshot, inputs = _engine_fixture(definition, "甲", 3)
    use = replace(snapshot.use, outputs=("甲", "乙"))
    market = Mock(history=Mock(return_value=inputs.history))
    assert isinstance(inputs.subject, Security)
    outcome = run_batch_trial(
        service,
        None,
        market,
        Mock(),
        Mock(now=Mock(return_value=ENGINE_NOW)),
        mode="security",
        security=inputs.subject,
        definition=definition,
        use=use,
    )
    (item,) = outcome.items
    assert item.status == "ok"
    assert item.outputs == pytest.approx({"甲": 12, "乙": 32 / 3})
    market.history.assert_called_once()
    market.quote.assert_not_called()


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_formula_store_typed_crud_and_tx_boundary(kind: str, tmp_path: Path) -> None:
    close: Callable[[], None]
    if kind == "disk":
        uow: UnitOfWork = replace(
            WorkbenchDatabase.initialize(tmp_path / "workbench", components=ALL_SCHEMA_COMPONENTS),
            synchronous="OFF",
        )
        close = lambda: None
    else:
        mem = MemoryUnitOfWork()
        uow = mem
        close = mem.close

    store = FormulaStore()
    definition = Definition(
        "custom-alpha",
        "自定义因子",
        "得分:C+K;",
        (Parameter("K", "number", 1.0, 0.0, 10.0),),
        (Output("得分", "number"),),
    )
    updated_definition = replace(definition, name="自定义因子修订", archived=True)
    preset_b = Preset(preset_id="p-b", formula_id="custom-alpha", name="激进", parameters={"K": 3.0})
    preset_a = Preset(preset_id="p-a", formula_id="custom-alpha", name="稳健", parameters={"K": 1.0})
    use = FormulaUse("custom-alpha", ("得分",), {"K": ConstantValue(1.0)}, InputSpec("day", "none", False, 5))
    snap = FormulaSnapshot("snap-1", "run-1", definition, use)

    try:
        with uow.read() as rtx:
            assert store.get_definition(rtx, "custom-alpha") is None
            assert store.get_snapshot(rtx, "snap-1") is None
            assert store.list_presets(rtx, "custom-alpha") == ()
            with pytest.raises(TransactionError):
                store.save_definition(cast(WriteTx, rtx), definition)
            with pytest.raises(TransactionError):
                store.save_preset(cast(WriteTx, rtx), preset_a)
            with pytest.raises(TransactionError):
                store.delete_preset(cast(WriteTx, rtx), "custom-alpha", "p-a")
            with pytest.raises(TransactionError):
                store.save_snapshot(cast(WriteTx, rtx), snap)

        with pytest.raises(TransactionError):
            store.get_definition(rtx, "custom-alpha")
        with pytest.raises(TransactionError):
            store.get_snapshot(rtx, "snap-1")
        with pytest.raises(TransactionError):
            store.list_presets(rtx, "custom-alpha")

        with uow.write() as wtx:
            store.save_definition(wtx, definition)
            store.save_preset(wtx, preset_b)
            store.save_preset(wtx, preset_a)
            store.save_snapshot(wtx, snap)

        with uow.read() as rtx:
            assert store.get_definition(rtx, "custom-alpha") == definition
            assert store.list_presets(rtx, "custom-alpha") == (preset_a, preset_b)
            assert store.get_snapshot(rtx, "snap-1") == snap

        with uow.write() as wtx:
            store.save_definition(wtx, updated_definition)
            deleted = store.delete_preset(wtx, "custom-alpha", "p-a")
            missing = store.delete_preset(wtx, "custom-alpha", "p-a")
        assert deleted == preset_a
        assert missing is None

        with uow.read() as rtx:
            assert store.get_definition(rtx, "custom-alpha") == updated_definition
            assert store.list_presets(rtx, "custom-alpha") == (preset_b,)
            assert store.get_snapshot(rtx, "snap-1") == snap
    finally:
        close()


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_formula_save_preset_and_snapshot_rollback_and_post_commit_notifications(kind: str, tmp_path: Path) -> None:
    observed: list[tuple[tuple[ChangeTopic, ...], Definition | None, tuple[Preset, ...]]] = []
    service_ref: list[FormulaService] = []

    def on_change(topics: tuple[ChangeTopic, ...]) -> None:
        svc = service_ref[0]
        if "formulas" in topics:
            current_def = svc.get_formula("alpha")
            current_presets = svc.presets("alpha")
            observed.append((topics, current_def, current_presets))
        else:
            observed.append((topics, None, ()))

    close: Callable[[], None]
    if kind == "disk":
        uow: UnitOfWork = replace(
            WorkbenchDatabase.initialize(tmp_path / "workbench", components=ALL_SCHEMA_COMPONENTS),
            synchronous="OFF",
            on_change=on_change,
        )
        close = lambda: None
    else:
        mem = MemoryUnitOfWork(on_change=on_change)
        uow = mem
        close = mem.close

    checked_tx_read_only: list[bool] = []
    real_refs = WorkflowReferences()

    class ObservingReferences:
        def references(self, tx: ReadTx, formula_id: str) -> tuple[Reference, ...]:
            checked_tx_read_only.append(tx.read_only)
            return real_refs.references(tx, formula_id)

    formulas = FormulaService(uow, ObservingReferences())
    service_ref.append(formulas)

    sources, market, ledger, execution, clock = (
        create_autospec(t, instance=True) for t in (Sources, MarketData, Ledger, Execution, Clock)
    )
    clock.now.return_value = datetime(2026, 11, 20, 9, 30, tzinfo=BJ)
    sources.strategies.return_value = (Strategy("niulai", "s1", "策略1"),)
    sources.candidates.side_effect = lambda p, s, d, deadline: SourceResult(
        p, s, d, "ready", (), clock.now(), deadline, snapshot_id="src-1"
    )
    market.trading_day.return_value = "open"
    market.cached_name.return_value = None
    configure_batches(market)
    workflows = WorkflowService(uow, sources, market, formulas, ledger, execution, clock)

    initial = Definition(
        "alpha",
        "动量因子",
        "分数:C+K;",
        (Parameter("K", "number", 1.0, 0.0, 10.0),),
        (Output("分数", "number"),),
    )

    try:
        saved = formulas.save_formula(initial)
        initial = saved.definition
        assert initial.input_requirement.mode == "kline"
        assert saved.affected_entries == ()
        assert len(observed) == 1
        assert observed[-1] == (("formulas",), initial, ())

        preset = Preset(preset_id="p1", formula_id="alpha", name="默认档", parameters={"K": 2.0})
        formulas.save_preset(preset)
        assert len(observed) == 2
        assert observed[-1] == (("formulas",), initial, (preset,))

        bad_preset = Preset(preset_id="p-bad", formula_id="alpha", name="越界", parameters={"K": 99.0})
        with pytest.raises(Rejected) as bad:
            formulas.save_preset(bad_preset)
        assert bad.value.problem.code == "invalid"
        assert len(observed) == 2
        assert formulas.presets("alpha") == (preset,)

        copied_use = FormulaUse(
            "alpha",
            ("分数",),
            {k: ConstantValue(v) for k, v in preset.parameters.items()},
            InputSpec("day", "none", False, 5),
        )
        wf = workflows.create("实盘策略")
        graph = Graph(
            nodes=(
                Node("t1", 0.0, 0.0, True, TriggerNode("trigger", "早盘入口", ManualSchedule("manual"))),
                Node("s1", 10.0, 0.0, True, SourceNode("source", "niulai", "s1")),
                Node(
                    "sort1",
                    20.0,
                    0.0,
                    True,
                    SortNode("sort", "single", (SortTerm(FormulaOutputValue(copied_use, "分数"), "descending", 1.0),)),
                ),
            ),
            edges=(
                Edge("e1", "t1", "start", "s1", "start", "start"),
                Edge("e2", "s1", "out", "sort1", "in", "data"),
            ),
        )
        rev = workflows.save(wf.workflow_id, wf.revision_id, graph)
        observed.clear()
        checked_tx_read_only.clear()

        edited_preset = preset.model_copy(update={"parameters": {"K": 5.0}})
        formulas.save_preset(edited_preset)
        assert len(observed) == 1
        assert observed[-1] == (("formulas",), initial, (edited_preset,))
        formulas.save_preset(edited_preset)
        assert len(observed) == 1

        assert formulas.delete_preset("alpha", "p1") == edited_preset
        assert len(observed) == 2
        assert observed[-1] == (("formulas",), initial, ())
        with pytest.raises(Rejected) as missing_preset:
            formulas.delete_preset("alpha", "p1")
        assert missing_preset.value.problem.code == "not_found"
        assert len(observed) == 2

        sort_node = next(
            n for n in workflows.get_revision(wf.workflow_id, rev.revision_id).graph.nodes if n.node_id == "sort1"
        )
        assert isinstance(sort_node.config, SortNode)
        term_val = sort_node.config.terms[0].value
        assert isinstance(term_val, FormulaOutputValue)
        assert term_val.use.parameters == {"K": ConstantValue(2.0)}

        refs = formulas.references("alpha")
        assert len(refs) == 1
        assert (refs[0].workflow_id, refs[0].revision_id, refs[0].node_id) == (
            wf.workflow_id,
            rev.revision_id,
            "sort1",
        )
        assert checked_tx_read_only == [True]
        impact = formulas.preview_impact("alpha")
        assert len(impact) == 1
        assert impact[0].workflow_id == wf.workflow_id

        observed.clear()
        checked_tx_read_only.clear()
        incompatible = replace(initial, text="分数:持仓成本价+K;")
        with pytest.raises(Rejected) as conflict:
            formulas.save_formula(incompatible)
        assert conflict.value.problem.code == "reference_conflict"
        assert conflict.value.problem.workflow_id == wf.workflow_id
        assert conflict.value.problem.current_revision_id == rev.revision_id
        assert conflict.value.problem.node_id == "sort1"
        assert checked_tx_read_only == [False]
        assert observed == []
        assert formulas.get_formula("alpha") == initial

        updated = replace(initial, text="分数:C+K*2;")
        result = formulas.save_formula(updated)
        assert result.definition == updated
        assert len(result.affected_entries) == 1
        assert result.affected_entries[0].workflow_id == wf.workflow_id
        assert checked_tx_read_only == [False, False]
        assert len(observed) == 1
        assert observed[-1] == (("formulas",), updated, ())

        formulas.save_formula(updated)
        assert len(observed) == 1

        observed.clear()
        with pytest.raises(RuntimeError), uow.write() as tx:
            rolled_back = formulas.snapshot(tx, "run-rolled-back", copied_use)
            raise RuntimeError("abort run admission")
        with pytest.raises(Rejected) as gone:
            formulas.get_snapshot(rolled_back.snapshot_id)
        assert gone.value.problem.code == "not_found"
        assert observed == []

        with uow.write() as tx:
            with pytest.raises(ValueError), tx.savepoint("snap_abort"):
                sp_aborted = formulas.snapshot(tx, "run-sp-abort", copied_use)
                raise ValueError("abort savepoint")
            committed_snap = formulas.snapshot(tx, "run-committed", copied_use)
        assert observed == []
        with pytest.raises(Rejected) as sp_gone:
            formulas.get_snapshot(sp_aborted.snapshot_id)
        assert sp_gone.value.problem.code == "not_found"
        assert formulas.get_snapshot(committed_snap.snapshot_id) == committed_snap

        later = replace(updated, text="分数:C+K*3;")
        formulas.save_formula(later)
        archived = formulas.archive("alpha")
        assert archived.archived is True
        assert len(observed) == 2
        formulas.archive("alpha")
        assert len(observed) == 2
        assert formulas.get_snapshot(committed_snap.snapshot_id).definition == updated

        if kind == "disk":
            reopened = FormulaService(
                WorkbenchDatabase.open(tmp_path / "workbench", components=ALL_SCHEMA_COMPONENTS),
                WorkflowReferences(),
            )
            assert reopened.get_formula("alpha") == archived
            assert reopened.presets("alpha") == ()
            assert reopened.get_snapshot(committed_snap.snapshot_id) == committed_snap
    finally:
        workflows.close()
        close()
