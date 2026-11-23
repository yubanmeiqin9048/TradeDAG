from dataclasses import replace
from sqlite3 import Connection

import pytest

from contracts.workbench.common import Rejected
from contracts.workbench.data import InputSpec
from contracts.workbench.formulas import FormulaUse, Reference
from factors.workbench import FormulaService, initialize_tables
from factors.workbench.samples import SAMPLES
from storage.workbench import WorkbenchDatabase

BREAKOUT = next(d for d in SAMPLES if d.formula_id == "builtin-volume-breakout")


class ReferencesView:
    saved: tuple[Reference, ...] = ()

    def references(self, tx: Connection, formula_id: str) -> tuple[Reference, ...]:
        assert tx.in_transaction
        return tuple(r for r in self.saved if r.use.formula_id == formula_id)


@pytest.fixture
def library(tmp_path):
    uow = WorkbenchDatabase.initialize(tmp_path / "workbench")
    with uow.write() as tx:
        initialize_tables(tx)
    return FormulaService(uow, ReferencesView())


def test_current_definition_cannot_break_saved_graph_or_change_old_run(library):
    current = BREAKOUT
    use = FormulaUse(current.formula_id, "放量突破", {"N": 20, "MULT": 2}, InputSpec("day", "none", False, 21))
    library.references_view.saved = (Reference("graph", "revision", "node", "candidate", use),)
    with library.uow.write() as tx:
        library.validate_use(tx, use, "candidate")
        old = library.snapshot(tx, "first", use)
    with pytest.raises(Rejected) as caught:
        library.save_formula(
            replace(current, text=current.text.replace("V>REF(MA(V,N),1)*MULT AND C>REF(HHV(H,N),1)", "持仓成本价>0")),
            "bad",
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
    library.save_formula(changed, "good")
    with library.uow.write() as tx:
        new = library.snapshot(tx, "second", use)
    reopened = FormulaService(WorkbenchDatabase.open(library.uow.directory), ReferencesView())
    assert reopened.get_snapshot(old.snapshot_id).definition == current
    assert reopened.get_snapshot(new.snapshot_id).definition == changed
    assert old.snapshot_id != new.snapshot_id


def test_preset_edit_delete_and_retry_never_changes_copied_use(library):
    from management.workbench_forms import Preset

    original = Preset(preset_id="p", formula_id="builtin-volume-breakout", name="短线", parameters={"N": 5, "MULT": 2})
    copied = library.save_preset(original, "first").parameters.copy()
    edited = original.model_copy(update={"parameters": {"N": 5, "MULT": 3}})
    assert library.save_preset(edited, "second") == edited
    assert library.save_preset(original, "first") == original
    with pytest.raises(Rejected):
        library.save_preset(edited, "first")
    assert library.presets("builtin-volume-breakout") == (edited,)
    assert library.delete_preset("builtin-volume-breakout", "p", "remove") == edited
    assert library.delete_preset("builtin-volume-breakout", "p", "remove") == edited
    assert library.presets("builtin-volume-breakout") == ()
    assert copied == {"N": 5, "MULT": 2}


def test_formula_routes_trial_draft_and_archive_keep_saved_use(library):
    from datetime import UTC, datetime

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from pydantic import TypeAdapter

    from contracts.workbench.formulas import Definition
    from factors.workbench.api import create_router

    class Clock:
        def now(self):
            return datetime(2026, 11, 20, 6, tzinfo=UTC)

        def monotonic(self) -> float:
            return 0.0

    from unittest.mock import Mock

    from contracts.workbench.data import MarketData
    from contracts.workbench.ledger import Ledger

    app = FastAPI()
    app.include_router(create_router(library, Mock(spec_set=MarketData), Mock(spec_set=Ledger), Clock()))
    client = TestClient(app)
    prefix = "/api/workbench/formulas"
    headers = {"Idempotency-Key": "once"}
    assert client.get(prefix, params={"limit": 1}).json()["total"] == 23
    draft = replace(BREAKOUT, text="放量突破:1;")
    body = TypeAdapter(Definition).dump_python(draft, mode="json")
    use = FormulaUse(draft.formula_id, "放量突破", {"N": 20, "MULT": 2}, InputSpec("day", "none", False, 21))
    trial = {
        "definition": body,
        "use": TypeAdapter(FormulaUse).dump_python(use, mode="json"),
        "subject": {"market": "SH", "code": "600000"},
    }
    reply = client.post(prefix + "/trial", json=trial, headers=headers)
    assert reply.status_code == 200, reply.text
    assert (reply.json()["value"], reply.json()["inputs"]) == (1, [])
    assert client.get(prefix + "/builtin-volume-breakout").json()["text"] == BREAKOUT.text
    assert client.post(prefix + "/builtin-volume-breakout/archive", headers=headers).json()["archived"] is True
    with library.uow.read() as tx:
        library.validate_use(tx, use, "candidate")


def test_graph_and_definition_saves_have_one_writer_order(library):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from pydantic import TypeAdapter

    class SavedGraph:
        def references(self, tx: Connection, formula_id: str) -> tuple[Reference, ...]:
            return tuple(
                TypeAdapter(Reference).validate_json(row[0])
                for row in tx.execute("SELECT ref FROM saved_graph WHERE id=?", (formula_id,))
            )

    current = BREAKOUT
    use = FormulaUse(current.formula_id, "放量突破", {"N": 20, "MULT": 2}, InputSpec("day", "none", False, 21))
    ref = Reference("graph", "r", "node", "candidate", use)
    service = FormulaService(library.uow, SavedGraph())
    started = Event()

    def competing_save():
        started.set()
        return service.save_formula(
            replace(
                current, text=current.text.replace("V>REF(MA(V,N),1)*MULT AND C>REF(HHV(H,N),1)", "持有交易日数>0")
            ),
            "edit",
        )

    with ThreadPoolExecutor(max_workers=1) as executor:
        with service.uow.write() as tx:
            tx.execute("CREATE TABLE saved_graph(id TEXT,ref BLOB)")
            service.validate_use(tx, use, "candidate")
            future = executor.submit(competing_save)
            assert started.wait(2)
            tx.execute("INSERT INTO saved_graph VALUES(?,?)", (use.formula_id, TypeAdapter(Reference).dump_json(ref)))
        with pytest.raises(Rejected) as caught:
            future.result(5)
    assert caught.value.problem.code == "reference_conflict"
    assert service.get_formula(use.formula_id) == current


def test_rollback_of_run_start_also_rolls_back_snapshot(library):
    use = FormulaUse(
        "builtin-macd-cross",
        "DEA",
        {"SHORT": 12, "LONG": 26, "SIGNAL": 9, "WITHIN": 1},
        InputSpec("day", "none", False, 500),
    )
    with pytest.raises(RuntimeError), library.uow.write() as tx:
        snap = library.snapshot(tx, "interrupted", use)
        raise RuntimeError("轮次接纳失败")
    with pytest.raises(Rejected) as caught:
        library.get_snapshot(snap.snapshot_id)
    assert caught.value.problem.code == "not_found"


@pytest.mark.parametrize(
    ("age", "output", "expected"),
    [
        (5, "现值", 12),
        (5.001, "现值", "expired"),
        (60, "开盘", 10),
        (60, "昨收", 10),
        (5, "涨幅", 0.2),
        (5.001, "涨幅", "expired"),
        (0, "持仓值", 25),
        (0, "失败", "read_failed"),
    ],
)
def test_trial_collects_selected_evidence_and_locates_read_errors(library, age, output, expected):
    from datetime import UTC, datetime, timedelta
    from decimal import Decimal
    from unittest.mock import Mock

    from contracts.common import Clock
    from contracts.workbench.common import PositionKey, Problem, Security
    from contracts.workbench.data import MarketData, Quote, Stamp
    from contracts.workbench.formulas import Definition, Output, PositionContext
    from contracts.workbench.ledger import Ledger
    from factors.workbench.api import trial_formula
    from management.workbench_forms import Trial

    now = datetime(2026, 11, 20, 6, tzinfo=UTC)
    sec = Security("SZ", "000001")
    key = PositionKey("unit", sec)
    stamp = Stamp("q", now - timedelta(seconds=age), None, now.date(), "固定行情")
    clock, market, ledger = Mock(spec_set=Clock), Mock(spec_set=MarketData), Mock(spec_set=Ledger)
    clock.now.return_value = now
    market.quote.return_value = Quote(
        sec, stamp, Decimal(12), Decimal(10), Decimal(10), Decimal(20), None, None, (), (), None
    )
    market.history.side_effect = Rejected(Problem("read_failed", "来源读取失败"))
    ledger.context.return_value = PositionContext(key, Decimal(9), now.date(), 5, Decimal(25))
    definition = Definition(
        "trial",
        "试算",
        "现值:DYNAINFO(7);\n开盘:DYNAINFO(4);\n持仓值:持仓收益率;\n失败:IF(1,2,C);\n昨收:DYNAINFO(3);\n涨幅:DYNAINFO(14);",
        (),
        tuple(Output(name, "number") for name in ("现值", "开盘", "持仓值", "失败", "昨收", "涨幅")),
    )
    use = FormulaUse("trial", output, {}, InputSpec("day", "none", False, 1))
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
        assert (value.value, value.inputs, value.use) == (expected, (stamp,), use)
