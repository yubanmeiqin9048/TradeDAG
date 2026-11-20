"""
公式仓储公开边界验证共享短事务、初始化及新格式备份恢复。
"""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from contracts.formulas import Formula, FormulaDefinition, FormulaOutput, FormulaPreset
from contracts.workbench import Workflow
from storage.formulas import FormulaRepository, initialize_formulas
from storage.workbench import WorkbenchStore


def test_formula_tables_share_transactions_and_backup_with_existing_schema_one(tmp_path: Path) -> None:
    directory = tmp_path / "new"
    directory.mkdir()
    store = WorkbenchStore.open(directory)
    now = datetime(2026, 11, 20, tzinfo=UTC)
    workflow = Workflow(workflow_id=uuid4(), revision=1, name="现有工作流", created_at=now, updated_at=now)
    formula = Formula(
        formula_id=uuid4(),
        definition=FormulaDefinition(
            name="当前定义", source="结果:7;", outputs=[FormulaOutput(name="结果", kind="number")]
        ),
        created_at=now,
        updated_at=now,
    )
    preset = FormulaPreset(name="无参数", parameters={})
    try:
        with store.transaction() as unit:
            unit.workflows.insert(workflow, uuid4())
            unit.commit()
        initialize_formulas(store)
        with store.transaction() as unit:
            repository = FormulaRepository(unit.connection)
            repository.save(formula)
            repository.save_preset(formula.formula_id, preset)
        with store.transaction() as unit:
            repository = FormulaRepository(unit.connection)
            assert repository.get(formula.formula_id) is None
            assert repository.presets(formula.formula_id) == []
            repository.save(formula)
            repository.save_preset(formula.formula_id, preset)
            unit.commit()
        initialize_formulas(store)
        backup = tmp_path / "backup"
        store.backup_to(backup)
    finally:
        store.close()
    restored = tmp_path / "restored"
    WorkbenchStore.restore_to(backup, restored)
    reopened = WorkbenchStore.open(restored)
    try:
        initialize_formulas(reopened)
        with reopened.transaction() as unit:
            repository = FormulaRepository(unit.connection)
            assert unit.workflows.get(workflow.workflow_id) == workflow
            assert repository.get(formula.formula_id) == formula
            assert repository.presets(formula.formula_id) == [preset]
    finally:
        reopened.close()
