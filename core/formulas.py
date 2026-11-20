"""
统一公式库命令查询；计算与存储通过各自公开边界衔接。
"""

from uuid import UUID

from contracts.common import Clock
from contracts.errors import ContractViolation
from contracts.formulas import (
    Formula,
    FormulaDefinition,
    FormulaOutput,
    FormulaPage,
    FormulaPreset,
    FormulaReference,
    FormulaResult,
    FormulaTrial,
    Scalar,
)
from factors.formula import compile_formula, evaluate_formula, resolve_parameters
from storage.formulas import FormulaRepository, initialize_formulas
from storage.workbench import WorkbenchStore


class FormulaService:
    """
    拥有当前定义和试算；不读取账户、不调用旧 Core 或真实行情。
    """

    def __init__(self, store: WorkbenchStore, clock: Clock) -> None:
        self.store = store
        self.clock = clock
        initialize_formulas(store)

    def save(self, formula_id: UUID, definition: FormulaDefinition) -> Formula:
        """
        完整校验后保存当前定义；稳定身份由调用方生成并用于请求重试。
        """
        compile_formula(definition)
        with self.store.transaction() as unit:
            repository = FormulaRepository(unit.connection)
            current = repository.get(formula_id)
            if current is not None and current.definition == definition:
                return current
            now = self.clock.now()
            formula = Formula(
                formula_id=formula_id,
                definition=definition,
                archived=current.archived if current else False,
                created_at=current.created_at if current else now,
                updated_at=now,
            )
            repository.save(formula)
            unit.commit()
        return formula

    def get(self, formula_id: UUID) -> Formula:
        """
        返回当前公式，不存在抛出 KeyError。
        """
        with self.store.transaction() as unit:
            formula = FormulaRepository(unit.connection).get(formula_id)
        if formula is None:
            raise KeyError(formula_id)
        return formula

    def list_formulas(self, offset: int = 0, limit: int = 50, archived: bool = False) -> FormulaPage:
        """
        分页读取公式，默认仅展示未归档项。
        """
        with self.store.transaction() as unit:
            items, total = FormulaRepository(unit.connection).list_formulas(offset, limit, archived)
        return FormulaPage(items=items, total=total, updated_at=self.clock.now())

    def trial(self, formula_id: UUID, trial: FormulaTrial) -> FormulaResult:
        """
        读取当前定义并在事务外试算一个选定输出。
        """
        return evaluate_formula(compile_formula(self.get(formula_id).definition), trial)

    def validate(self, definition: FormulaDefinition) -> list[FormulaOutput]:
        """
        校验整份草稿，不保存任何状态；返回明确声明的输出。
        """
        return compile_formula(definition).definition.outputs

    def trial_draft(self, definition: FormulaDefinition, trial: FormulaTrial) -> FormulaResult:
        """
        对未保存草稿进行相同的完整校验及单输出试算。
        """
        return evaluate_formula(compile_formula(definition), trial)

    def archive(self, formula_id: UUID, archived: bool) -> Formula:
        """
        只改变可选列表状态，保留定义、预设和现存身份引用，不永久删除。
        """
        with self.store.transaction() as unit:
            repository = FormulaRepository(unit.connection)
            formula = repository.get(formula_id)
            if formula is None:
                raise KeyError(formula_id)
            if formula.archived != archived:
                formula = formula.model_copy(update={"archived": archived, "updated_at": self.clock.now()})
                repository.save(formula)
                unit.commit()
        return formula

    def save_preset(self, formula_id: UUID, preset: FormulaPreset) -> FormulaPreset:
        """
        名称及所有显式参数须有效；与当前定义校验在同一短事务完成。
        """
        if not preset.name.strip() or preset.name != preset.name.strip():
            raise ContractViolation("预设名称不能为空或带首尾空白。", fields=("name",))
        with self.store.transaction() as unit:
            repository = FormulaRepository(unit.connection)
            formula = repository.get(formula_id)
            if formula is None:
                raise KeyError(formula_id)
            resolve_parameters(compile_formula(formula.definition), preset.parameters, explicit=True)
            repository.save_preset(formula_id, preset)
            unit.commit()
        return preset

    def presets(self, formula_id: UUID) -> list[FormulaPreset]:
        """
        读取现有命名预设，应用时再按当前定义校验。
        """
        self.get(formula_id)
        with self.store.transaction() as unit:
            return FormulaRepository(unit.connection).presets(formula_id)

    def copy_preset(self, formula_id: UUID, name: str) -> dict[str, Scalar]:
        """
        返回与预设脱离的完整参数副本；定义变更导致失效时明确拒绝。
        """
        with self.store.transaction() as unit:
            repository = FormulaRepository(unit.connection)
            formula = repository.get(formula_id)
            if formula is None:
                raise KeyError(formula_id)
            preset = next((preset for preset in repository.presets(formula_id) if preset.name == name), None)
            if preset is None:
                raise KeyError(name)
            return resolve_parameters(compile_formula(formula.definition), preset.parameters, explicit=True)

    def references(self, formula_id: UUID) -> list[FormulaReference]:
        """
        当前工作流尚不接纳公式节点，因此没有已保存引用；节点接入票补齐同事务引用查询。
        """
        self.get(formula_id)
        return []
