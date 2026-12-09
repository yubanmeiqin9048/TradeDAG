from dataclasses import replace
from sqlite3 import Connection

import pytest

from contracts.common import Rejected
from contracts.data import InputSpec
from contracts.formulas import FormulaUse, Output, Reference
from factors import FormulaService, initialize_tables
from factors.builtin_formulas import BUILTIN_FORMULAS
from storage.database import WorkbenchDatabase
from tests.market_fake import configure_batches
from tests.memory_uow import MemoryUnitOfWork

BREAKOUT = next(d for d in BUILTIN_FORMULAS if d.formula_id == "builtin-volume-breakout")


class ReferencesView:
    saved: tuple[Reference, ...] = ()

    def references(self, tx: Connection, formula_id: str) -> tuple[Reference, ...]:
        assert tx.in_transaction
        return tuple(r for r in self.saved if r.use.formula_id == formula_id)


@pytest.fixture
def library():
    uow = MemoryUnitOfWork(initialize_tables, include_account_state=False)
    try:
        yield FormulaService(uow, ReferencesView())
    finally:
        uow.close()


@pytest.fixture
def disk_library(tmp_path):
    uow = replace(WorkbenchDatabase.initialize(tmp_path / "workbench", initialize_tables), synchronous="OFF")
    return FormulaService(uow, ReferencesView())


def test_current_definition_cannot_break_saved_graph_or_change_old_run(disk_library):
    library = disk_library
    current = BREAKOUT
    use = FormulaUse(current.formula_id, ("放量突破",), {"N": 20, "MULT": 2}, InputSpec("day", "none", False, 21))
    library.references_view.saved = (Reference("graph", "revision", "node", "candidate", use),)
    with library.uow.write() as tx:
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
    changed = replace(
        current, text=current.text.replace("V>REF(MA(V,N),1)*MULT AND C>REF(HHV(H,N),1)", "C>REF(HHV(H,N),1)")
    )
    library.save_formula(changed)
    with library.uow.write() as tx:
        new = library.snapshot(tx, "second", use)
    reopened = FormulaService(WorkbenchDatabase.open(library.uow.directory), ReferencesView())
    assert reopened.get_snapshot(old.snapshot_id).definition == current
    assert reopened.get_snapshot(new.snapshot_id).definition == changed
    assert old.snapshot_id != new.snapshot_id


def test_referenced_filter_only_formula_cannot_change_to_named_output(library):
    original = library.get_formula("builtin-exclude-board")
    use = FormulaUse(
        original.formula_id, (), {p.name: p.default for p in original.parameters}, InputSpec("day", "none", False, 1)
    )
    library.references_view.saved = (Reference("graph", "revision", "node", "candidate", use),)
    updated = replace(original, name="更新标题")
    assert library.save_formula(updated).definition == updated
    with pytest.raises(Rejected) as caught:
        library.save_formula(replace(updated, text="指标:1;", outputs=(Output("指标", "number"),)))
    assert caught.value.problem.code == "reference_conflict"
    assert library.get_formula(original.formula_id) == updated


def test_preset_edit_and_delete_never_change_copied_use(library):
    from management.forms import Preset

    original = Preset(preset_id="p", formula_id="builtin-volume-breakout", name="短线", parameters={"N": 5, "MULT": 2})
    copied = library.save_preset(original).parameters.copy()
    edited = original.model_copy(update={"parameters": {"N": 5, "MULT": 3}})
    assert library.save_preset(edited) == edited
    assert library.presets("builtin-volume-breakout") == (edited,)
    assert library.delete_preset("builtin-volume-breakout", "p") == edited
    with pytest.raises(Rejected) as missing:
        library.delete_preset("builtin-volume-breakout", "p")
    assert missing.value.problem.code == "not_found"
    assert library.presets("builtin-volume-breakout") == ()
    assert copied == {"N": 5, "MULT": 2}


def test_formula_routes_trial_draft_and_archive_keep_saved_use(library):
    from datetime import UTC, datetime

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pydantic import TypeAdapter

    from contracts.formulas import Definition
    from factors.api import router

    class Clock:
        def now(self):
            return datetime(2026, 11, 20, 6, tzinfo=UTC)

        def monotonic(self) -> float:
            return 0.0

    from unittest.mock import Mock

    from contracts.data import MarketData
    from contracts.ledger import Ledger

    app = FastAPI()
    app.state.formulas = library
    app.state.market = Mock(spec_set=MarketData)
    app.state.ledger = Mock(spec_set=Ledger)
    app.state.clock = Clock()
    app.include_router(router)
    client = TestClient(app)
    prefix = "/api/workbench/formulas"
    assert client.get(prefix, params={"limit": 1}).json()["total"] == 23
    draft = replace(BREAKOUT, text="放量突破:1;")
    body = TypeAdapter(Definition).dump_python(draft, mode="json")
    use = FormulaUse(draft.formula_id, ("放量突破",), {"N": 20, "MULT": 2}, InputSpec("day", "none", False, 21))
    trial = {
        "definition": body,
        "use": TypeAdapter(FormulaUse).dump_python(use, mode="json"),
        "subject": {"market": "SH", "code": "600000"},
    }
    reply = client.post(prefix + "/trial", json=trial)
    assert reply.status_code == 200, reply.text
    assert (reply.json()["outputs"]["放量突破"], reply.json()["inputs"]) == (1, [])
    assert reply.json()["matched"] is None
    board = library.get_formula("builtin-exclude-board")
    condition_use = FormulaUse(board.formula_id, (), {p.name: p.default for p in board.parameters}, use.inputs)
    for code, matched in (("600000", True), ("688001", False)):
        reply = client.post(
            prefix + "/trial",
            json={
                "definition": TypeAdapter(Definition).dump_python(board, mode="json"),
                "use": TypeAdapter(FormulaUse).dump_python(condition_use, mode="json"),
                "subject": {"market": "SH", "code": code},
            },
        )
        assert reply.status_code == 200, reply.text
        assert (reply.json()["matched"], reply.json()["outputs"], reply.json()["inputs"]) == (matched, {}, [])
    assert client.get(prefix + "/builtin-volume-breakout").json()["text"] == BREAKOUT.text
    assert client.post(prefix + "/builtin-volume-breakout/archive").json()["archived"] is True
    with library.uow.read() as tx:
        library.validate_use(tx, use, "candidate")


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
def test_trial_collects_selected_evidence_and_locates_read_errors(library, age, output, expected):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal
    from unittest.mock import Mock

    from contracts.common import Clock, PositionKey, Problem, Security
    from contracts.data import MarketData, Quote, Stamp
    from contracts.formulas import Definition, Output, PositionContext
    from contracts.ledger import Ledger
    from factors.api import trial_formula
    from management.forms import Trial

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
    trial = Trial(definition=definition, use=use, subject=subject)
    if isinstance(expected, str):
        with pytest.raises(Rejected) as caught:
            trial_formula(library, market, ledger, clock, trial)
        assert (caught.value.problem.code, caught.value.problem.subject, caught.value.problem.output) == (
            expected,
            subject,
            output,
        )
        if expected == "read_failed":
            assert caught.value.problem.line == 4
    else:
        value = trial_formula(library, market, ledger, clock, trial)
        assert (value.outputs[output], value.inputs, value.use) == (expected, (stamp,), use)


def test_multiple_output_references_protect_all_names_and_restore_snapshot(disk_library):
    library = disk_library
    from contracts.formulas import Definition, FormulaUse, Output

    definition = Definition(
        "multi",
        "多输出",
        "甲:1;乙:2;未选:持仓成本价;",
        (),
        (Output("甲", "number"), Output("乙", "number"), Output("未选", "number")),
    )
    library.save_formula(definition)
    use = FormulaUse("multi", ("甲", "乙"), {}, InputSpec("day", "none", False, 5))
    library.references_view.saved = (Reference("graph", "revision", "filter", "candidate", use),)
    with library.uow.write() as tx:
        library.validate_use(tx, use, "candidate")
        snapshot = library.snapshot(tx, "run", use)
        with pytest.raises(Rejected) as position:
            library.validate_use(tx, replace(use, outputs=("甲", "未选")), "candidate")
        assert position.value.problem.output == "未选"
    for changed in (
        replace(definition, text="甲:1;未选:持仓成本价;", outputs=(definition.outputs[0], definition.outputs[2])),
        replace(definition, outputs=(definition.outputs[0], Output("乙", "signal"), definition.outputs[2])),
    ):
        with pytest.raises(Rejected) as caught:
            library.save_formula(changed)
        assert (caught.value.problem.code, caught.value.problem.output, caught.value.problem.node_id) == (
            "reference_conflict",
            "乙",
            "filter",
        )
    library.save_formula(replace(definition, text="甲:3;乙:4;未选:持仓成本价;"))
    reopened = FormulaService(WorkbenchDatabase.open(library.uow.directory), ReferencesView())
    assert reopened.get_snapshot(snapshot.snapshot_id) == snapshot


def test_trial_returns_named_outputs_with_one_dependency_collection(library):
    from unittest.mock import Mock

    from contracts.formulas import Definition, Output
    from factors.api import trial_formula
    from management.forms import Trial
    from tests.test_formula_engine import NOW, fixture

    definition = Definition(
        "trial-multi", "试算多输出", "甲:C;乙:MA(C,3);", (), (Output("甲", "number"), Output("乙", "number"))
    )
    snapshot, inputs = fixture(definition, "甲", 3)
    use = replace(snapshot.use, outputs=("甲", "乙"))
    market = Mock(history=Mock(return_value=inputs.history))
    result = trial_formula(
        library,
        market,
        Mock(),
        Mock(now=Mock(return_value=NOW)),
        Trial(definition=definition, use=use, subject=inputs.subject),
    )
    assert result.outputs == pytest.approx({"甲": 12, "乙": 32 / 3})
    market.history.assert_called_once()
    market.quote.assert_not_called()
    assert result.use.outputs == ("甲", "乙")
