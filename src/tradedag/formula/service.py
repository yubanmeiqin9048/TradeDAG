from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Literal
from uuid import uuid4

from tradedag_sdk.types import Problem, Rejected, Security

from tradedag.kernel.tx import ReadTx, UnitOfWork, WriteTx
from tradedag.kernel.types import EntryImpact
from tradedag.market.cache import LruCache

from ._sql import FormulaStore
from .builtins import BUILTIN_FORMULAS
from .engine import evaluate, matches
from .models import (
    ConstantValue,
    Definition,
    Dependencies,
    FormulaInputs,
    FormulaSnapshot,
    FormulaUse,
    Preset,
    Reference,
    References,
    SavedFormula,
)
from .validation import dependencies, enrich_definition, select, validate_parameters

type ReferenceLookup = References | Callable[[ReadTx, str], tuple[Reference, ...]]


def _affected_entries(refs: tuple[Reference, ...]) -> tuple[EntryImpact, ...]:
    return tuple(dict.fromkeys(entry for ref in refs for entry in ref.entries))


def _validate(definition: Definition, use: FormulaUse, context: Literal["candidate", "position"]) -> Dependencies:
    plans = select(definition, use)
    for output, plan in plans.items():
        if plan.deps.position_fields and context != "position":
            raise Rejected(
                Problem(
                    "invalid",
                    "候选不能使用持仓字段",
                    formula_id=definition.formula_id,
                    output=output,
                    line=plan.root.token.line,
                    column=plan.root.token.column,
                    field=plan.deps.position_fields[0],
                )
            )
    return dependencies(plans)


class FormulaService:
    """
    实现 Formulas；由装配方注入同库工作单元及可选的工作流引用查询回调，内部封装公式持久化表。
    """

    def __init__(self, uow: UnitOfWork, references: ReferenceLookup | None = None) -> None:
        self._uow = uow
        self._references = references
        self._store = FormulaStore()
        self._history_values: LruCache[tuple, dict[str, float] | bool] = LruCache(4096)

    def _lookup_references(self, tx: ReadTx, formula_id: str) -> tuple[Reference, ...]:
        if self._references is None:
            return ()
        if isinstance(self._references, References):
            return self._references.references(tx, formula_id)
        return self._references(tx, formula_id)

    def ensure_builtins(self) -> None:
        """
        确保全部内置只读公式模板已写入公式库；已存在条目保持不变。
        """
        with self._uow.write() as tx:
            for builtin in BUILTIN_FORMULAS:
                if self._store.get_definition(tx, builtin.formula_id) is None:
                    self._store.save_definition(tx, builtin)

    def _history_key(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> tuple | None:
        history = inputs.history
        use = snapshot.use
        target_sec = use.security or inputs.subject
        if (
            history is None
            or not isinstance(target_sec, Security)
            or history.security != target_sec
            or use.inputs.include_in_progress
            or history.spec != use.inputs
            or inputs.current is not None
            or inputs.position is not None
            or inputs.facts is not None
            or inputs.limit_events is not None
            or inputs.dragon_boards
            or inputs.variables
            or inputs.parameter_values
            or not history.bars
            or not all(bar.complete for bar in history.bars)
        ):
            return None
        static_params: list[tuple[str, float]] = []
        for name, value in sorted(use.parameters.items()):
            if isinstance(value, ConstantValue):
                static_params.append((name, float(value.value)))
            else:
                return None
        return (
            snapshot.definition,
            use.formula_id,
            use.outputs,
            tuple(static_params),
            use.inputs,
            target_sec,
            history.stamp,
        )

    def _compute(self, snapshot: FormulaSnapshot, inputs: FormulaInputs, *, signal: bool) -> dict[str, float] | bool:
        key = self._history_key(snapshot, inputs)
        if key is not None:
            key = (signal, key)
            cached = self._history_values.get(key)
            if cached is not None:
                return cached.copy() if isinstance(cached, dict) else cached
        result = matches(snapshot, inputs) if signal else evaluate(snapshot, inputs)
        if key is not None:
            self._history_values.put(key, result.copy() if isinstance(result, dict) else result)
        return result

    def evaluate(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> dict[str, float]:
        """
        仅相同已完成历史依据和公式定义复用成功数值，返回本次调用独立的输出映射。
        """
        result = self._compute(snapshot, inputs, signal=False)
        assert isinstance(result, dict)
        return result

    def matches(self, snapshot: FormulaSnapshot, inputs: FormulaInputs) -> bool:
        """
        按相同历史依据复用筛选公式布尔值，不共享分流归属或交易资格。
        """
        result = self._compute(snapshot, inputs, signal=True)
        assert isinstance(result, bool)
        return result

    def _require_definition(self, tx: ReadTx, formula_id: str) -> Definition:
        definition = self._store.get_definition(tx, formula_id)
        if definition is None:
            raise Rejected(Problem("not_found", "当前公式不存在", formula_id=formula_id))
        return definition

    def validate_use(self, tx: ReadTx, use: FormulaUse, context: Literal["candidate", "position"]) -> Dependencies:
        """
        加入图保存事务，按该时点的定义校验所选引用并返回其依赖闭包。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param use: 待校验的公式引用配置。
        :param context: 引用所在的候选或持仓上下文。
        :return: 所选输出合并后的依赖闭包（含是否仅依赖常量标记）。
        :raises Rejected: 公式不存在、参数非法或候选上下文使用了持仓字段时抛出。
        """
        return _validate(self._require_definition(tx, use.formula_id), use, context)

    def snapshot(self, tx: WriteTx, run_id: str, use: FormulaUse) -> FormulaSnapshot:
        """
        加入轮次接纳事务，复制当时的定义、实际参数、输出与输入规范并写入不可变快照。

        :param tx: 调用方提供的活动可写短事务句柄。
        :param run_id: 所属工作流轮次标识。
        :param use: 轮次启动时固定的公式引用。
        :return: 已持久化的轮次公式快照。
        :raises Rejected: 所引用公式不存在时抛出。
        """
        definition = self._require_definition(tx, use.formula_id)
        snap = FormulaSnapshot(uuid4().hex, run_id, definition, use)
        self._store.save_snapshot(tx, snap)
        return snap

    def preview_snapshot(self, tx: ReadTx, run_id: str, use: FormulaUse) -> FormulaSnapshot:
        """
        在只读事务内构造试运行专用内存公式快照，不落盘且不影响正式快照表。
        """
        definition = self._require_definition(tx, use.formula_id)
        return FormulaSnapshot(uuid4().hex, run_id, definition, use)

    def dependencies(self, definition: Definition, use: FormulaUse) -> Dependencies:
        """
        返回所选输出的字段闭包与历史根数；递推返回实际 W。
        """
        return dependencies(select(definition, use))

    def get_snapshot_in_tx(self, tx: ReadTx, snapshot_id: str) -> FormulaSnapshot | None:
        """
        在调用方只读事务内按快照标识读取历史轮次公式快照，不按当前定义重建。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param snapshot_id: 轮次公式快照标识。
        :return: 找到时返回历史轮次固定的公式快照，缺失时返回 None。
        """
        return self._store.get_snapshot(tx, snapshot_id)

    def get_snapshot(self, snapshot_id: str) -> FormulaSnapshot:
        """
        读取历史依据，不按当前定义重建。

        :param snapshot_id: 轮次公式快照标识。
        :return: 历史轮次固定的公式快照。
        :raises Rejected: 指定快照不存在时抛出。
        """
        with self._uow.read() as tx:
            snap = self._store.get_snapshot(tx, snapshot_id)
            if snap is None:
                raise Rejected(Problem("not_found", "轮次公式快照不存在"))
            return snap

    def get_formula(self, formula_id: str) -> Definition:
        """
        按稳定身份读取当前定义，包括归档公式。

        :param formula_id: 公式稳定标识。
        :return: 当前保存的公式定义。
        :raises Rejected: 公式不存在时抛出。
        """
        with self._uow.read() as tx:
            return self._require_definition(tx, formula_id)

    def save_formula(self, definition: Definition) -> SavedFormula:
        """
        全部已保存引用在更新所在的同一写事务内通过工作流引用接口复核；任一不兼容则回滚并保留原定义。

        :param definition: 待保存的公式定义。
        :return: 已保存定义及受影响的入口列表。
        :raises Rejected: 语法校验失败或与现有工作流引用冲突时抛出。
        """
        enriched = enrich_definition(replace(definition, builtin=False))
        with self._uow.write() as tx:
            existing = self._store.get_definition(tx, enriched.formula_id)
            if existing is not None and existing.builtin:
                raise Rejected(
                    Problem("blocked", "内置公式模板不可修改，请复制为自定义公式", formula_id=enriched.formula_id)
                )
            refs = self._lookup_references(tx, enriched.formula_id)
            affected: tuple[EntryImpact, ...] = ()
            if refs:
                old = existing if existing is not None else self._require_definition(tx, enriched.formula_id)
                if old != enriched:
                    affected = _affected_entries(refs)
                old_types = {o.name: o.kind for o in old.outputs}
                new_types = {o.name: o.kind for o in enriched.outputs}
                for ref in refs:
                    try:
                        _validate(enriched, ref.use, ref.context)
                        for output in select(enriched, ref.use):
                            if output is not None and old_types.get(output) != new_types[output]:
                                raise Rejected(
                                    Problem(
                                        "invalid",
                                        f"被引用输出 {output} 的类型变更",
                                        formula_id=enriched.formula_id,
                                        output=output,
                                    )
                                )
                    except Rejected as exc:
                        workflow_label = ref.entries[0].workflow_name if ref.entries else ref.workflow_id
                        raise Rejected(
                            replace(
                                exc.problem,
                                code="reference_conflict",
                                message=f"工作流「{workflow_label}」节点 {ref.node_id} 引用冲突：{exc.problem.message}",
                                workflow_id=ref.workflow_id,
                                current_revision_id=ref.revision_id,
                                node_id=ref.node_id,
                            )
                        ) from exc
            self._store.save_definition(tx, enriched)
            return SavedFormula(enriched, affected)

    def presets(self, formula_id: str) -> tuple[Preset, ...]:
        """
        返回指定公式下的命名参数预设副本；运行时不读取此表。

        :param formula_id: 公式稳定标识。
        :return: 按 preset_id 排序的命名参数预设元组。
        :raises Rejected: 公式不存在时抛出。
        """
        with self._uow.read() as tx:
            self._require_definition(tx, formula_id)
            return self._store.list_presets(tx, formula_id)

    def save_preset(self, preset: Preset) -> Preset:
        """
        用当前参数规范校验实际值并保存，不更新任何既有工作流节点。

        :param preset: 待保存的参数预设。
        :return: 已保存的参数预设。
        :raises Rejected: 标识或名称为空、公式不存在或参数不符合约束时抛出。
        """
        if not preset.name.strip() or not preset.preset_id.strip():
            raise Rejected(Problem("invalid", "预设名称和身份不能为空", formula_id=preset.formula_id))
        with self._uow.write() as tx:
            validate_parameters(self._require_definition(tx, preset.formula_id), preset.parameters)
            self._store.save_preset(tx, preset)
            return preset

    def delete_preset(self, formula_id: str, preset_id: str) -> Preset:
        """
        删除并返回原预设；目标不存在时返回 not_found。

        :param formula_id: 所属公式稳定标识。
        :param preset_id: 待删除预设的稳定标识。
        :return: 删除前的参数预设。
        :raises Rejected: 指定预设不存在时抛出。
        """
        with self._uow.write() as tx:
            deleted = self._store.delete_preset(tx, formula_id, preset_id)
            if deleted is None:
                raise Rejected(Problem("not_found", "预设不存在", formula_id=formula_id))
            return deleted

    def list_formulas(self) -> tuple[Definition, ...]:
        """
        经内部公式存储读取全部当前定义，归档状态显式返回，不删除仍被引用的公式。
        """
        with self._uow.read() as tx:
            return self._store.list_definitions(tx)

    def references(self, formula_id: str) -> tuple[Reference, ...]:
        """
        仅返回当前已保存图中的引用位置。

        :param formula_id: 公式稳定标识。
        :return: 当前工作流修订中引用该公式的全部位置。
        :raises Rejected: 公式不存在时抛出。
        """
        with self._uow.read() as tx:
            self._require_definition(tx, formula_id)
            return self._lookup_references(tx, formula_id)

    def archive(self, formula_id: str) -> Definition:
        """
        归档只改变标记，不使旧引用或历史快照失效。

        :param formula_id: 公式稳定标识。
        :return: 归档后的公式定义。
        :raises Rejected: 公式不存在或尝试归档内置公式时抛出。
        """
        with self._uow.write() as tx:
            current = self._require_definition(tx, formula_id)
            if current.builtin:
                raise Rejected(Problem("blocked", "内置公式模板不可归档", formula_id=formula_id))
            updated = replace(current, archived=True)
            self._store.save_definition(tx, updated)
            return updated

    def preview_impact(self, formula_id: str) -> tuple[EntryImpact, ...]:
        """
        列出当前修订中下一轮将使用此公式的全部入口。
        """
        return _affected_entries(self.references(formula_id))
