"""
当前定义与轮次快照的仓储及服务。定义保存和整图保存竞争同一 SQLite 写事务。
"""

import json
from collections.abc import Callable
from dataclasses import replace
from sqlite3 import Connection
from typing import Literal
from uuid import uuid4

from pydantic import TypeAdapter

from contracts.common import EntryImpact, Problem, Rejected
from contracts.formulas import (
    Definition,
    Dependencies,
    FormulaSnapshot,
    FormulaUse,
    Reference,
    References,
    SavedFormula,
)
from contracts.runtime import UnitOfWork
from management.workbench_forms import Preset

from .engine import evaluate
from .samples import SAMPLES
from .validation import dependencies, select, validate_definition, validate_parameters

DEFINITION = TypeAdapter(Definition)
SNAPSHOT = TypeAdapter(FormulaSnapshot)


def _affected_entries(refs: tuple[Reference, ...]) -> tuple[EntryImpact, ...]:
    return tuple(dict.fromkeys(entry for ref in refs for entry in ref.entries))


def initialize_tables(tx: Connection) -> None:
    """
    在新库的初始化事务内创建公式表，写入 SAMPLES 中全部可编辑公式；不提交事务。
    """
    tx.execute("CREATE TABLE formula_definition(id TEXT PRIMARY KEY, body BLOB NOT NULL)")
    tx.execute("CREATE TABLE formula_snapshot(id TEXT PRIMARY KEY, run_id TEXT NOT NULL, body BLOB NOT NULL)")
    tx.execute(
        "CREATE TABLE formula_preset(formula_id TEXT REFERENCES formula_definition(id), id TEXT, body BLOB NOT NULL, PRIMARY KEY(formula_id,id))"
    )
    tx.execute(
        "CREATE TABLE formula_command(scope TEXT, key TEXT, request TEXT NOT NULL, response BLOB NOT NULL, PRIMARY KEY(scope,key))"
    )
    tx.executemany(
        "INSERT INTO formula_definition VALUES(?,?)", ((d.formula_id, DEFINITION.dump_json(d)) for d in SAMPLES)
    )


def _definition(tx: Connection, formula_id: str) -> Definition:
    row = tx.execute("SELECT body FROM formula_definition WHERE id=?", (formula_id,)).fetchone()
    if row is None:
        raise Rejected(Problem("not_found", "当前公式不存在", formula_id=formula_id))
    return DEFINITION.validate_json(row[0])


def _validate(definition: Definition, use: FormulaUse, context: Literal["candidate", "position"]) -> None:
    for output, plan in select(definition, use).items():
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


class FormulaService:
    """
    实现 Formulas；由装配方注入同库工作单元及已保存图的引用视图。
    """

    evaluate = staticmethod(evaluate)

    def __init__(self, uow: UnitOfWork, references: References):
        self.uow = uow
        self.references_view = references

    def validate_use(self, tx: Connection, use: FormulaUse, context: Literal["candidate", "position"]) -> None:
        """
        加入图保存事务，按该时点的定义校验所选引用。
        """
        _validate(_definition(tx, use.formula_id), use, context)

    def snapshot(self, tx: Connection, run_id: str, use: FormulaUse) -> FormulaSnapshot:
        """
        加入轮次接纳事务，复制当时的定义、实际参数、输出与输入规范。
        """
        definition = _definition(tx, use.formula_id)
        select(definition, use)
        snap = FormulaSnapshot(uuid4().hex, run_id, definition, replace(use, parameters=use.parameters.copy()))
        tx.execute("INSERT INTO formula_snapshot VALUES(?,?,?)", (snap.snapshot_id, run_id, SNAPSHOT.dump_json(snap)))
        return snap

    def dependencies(self, definition: Definition, use: FormulaUse) -> Dependencies:
        """
        返回所选输出的字段闭包与历史根数；递推返回实际 W。
        """
        return dependencies(select(definition, use))

    def get_snapshot(self, snapshot_id: str) -> FormulaSnapshot:
        """
        读取历史依据，不按当前定义重建。
        """
        with self.uow.read() as tx:
            row = tx.execute("SELECT body FROM formula_snapshot WHERE id=?", (snapshot_id,)).fetchone()
            if not row:
                raise Rejected(Problem("not_found", "轮次公式快照不存在"))
            return SNAPSHOT.validate_json(row[0])

    def get_formula(self, formula_id: str) -> Definition:
        """
        按稳定身份读取当前定义，包括归档公式。
        """
        with self.uow.read() as tx:
            return _definition(tx, formula_id)

    def _command[T](
        self,
        scope: tuple[str, ...],
        key: str,
        request: object,
        model: TypeAdapter[T],
        action: Callable[[Connection], T],
    ) -> T:
        target = json.dumps(scope, ensure_ascii=False)
        content = json.dumps(request, sort_keys=True, ensure_ascii=False)
        with self.uow.write() as tx:
            row = tx.execute(
                "SELECT request,response FROM formula_command WHERE scope=? AND key=?", (target, key)
            ).fetchone()
            if row:
                if row[0] != content:
                    raise Rejected(Problem("reference_conflict", "同一幂等键已用于不同内容", field="Idempotency-Key"))
                return model.validate_json(row[1])
            value = action(tx)
            tx.execute("INSERT INTO formula_command VALUES(?,?,?,?)", (target, key, content, model.dump_json(value)))
            return value

    def save_formula(self, definition: Definition, key: str) -> SavedFormula:
        """
        全部已保存引用在更新所在的短事务内校验；任一不兼容则保留原定义。
        """
        validate_definition(definition)

        def save(tx: Connection) -> SavedFormula:
            refs = self.references_view.references(tx, definition.formula_id)
            affected = ()
            if refs:
                old = _definition(tx, definition.formula_id)
                if old != definition:
                    affected = _affected_entries(refs)
                old_types = {o.name: o.kind for o in old.outputs}
                new_types = {o.name: o.kind for o in definition.outputs}
                for ref in refs:
                    try:
                        _validate(definition, ref.use, ref.context)
                        for output in select(definition, ref.use):
                            if old_types.get(output) != new_types[output]:
                                raise Rejected(
                                    Problem(
                                        "invalid",
                                        "被引用输出的类型变更",
                                        formula_id=definition.formula_id,
                                        output=output,
                                    )
                                )
                    except Rejected as exc:
                        raise Rejected(
                            replace(
                                exc.problem,
                                code="reference_conflict",
                                workflow_id=ref.workflow_id,
                                current_revision_id=ref.revision_id,
                                node_id=ref.node_id,
                            )
                        ) from exc
            tx.execute(
                "INSERT INTO formula_definition VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                (definition.formula_id, DEFINITION.dump_json(definition)),
            )
            return SavedFormula(definition, affected)

        return self._command(
            ("save", definition.formula_id), key, DEFINITION.dump_python(definition), TypeAdapter(SavedFormula), save
        )

    def presets(self, formula_id: str) -> tuple[Preset, ...]:
        """
        返回命名参数副本；运行时不读取此表。
        """
        with self.uow.read() as tx:
            _definition(tx, formula_id)
            return tuple(
                Preset.model_validate_json(row[0])
                for row in tx.execute("SELECT body FROM formula_preset WHERE formula_id=? ORDER BY id", (formula_id,))
            )

    def save_preset(self, preset: Preset, key: str) -> Preset:
        """
        用当前参数规范校验实际值并保存，不更新任何节点。
        """

        def save(tx: Connection) -> Preset:
            if not preset.name.strip() or not preset.preset_id.strip():
                raise Rejected(Problem("invalid", "预设名称和身份不能为空", formula_id=preset.formula_id))
            validate_parameters(_definition(tx, preset.formula_id), preset.parameters)
            tx.execute(
                "INSERT INTO formula_preset VALUES(?,?,?) ON CONFLICT(formula_id,id) DO UPDATE SET body=excluded.body",
                (preset.formula_id, preset.preset_id, preset.model_dump_json()),
            )
            return preset

        return self._command(
            ("preset", preset.formula_id, preset.preset_id), key, preset.model_dump(), TypeAdapter(Preset), save
        )

    def delete_preset(self, formula_id: str, preset_id: str, key: str) -> Preset:
        """
        删除并返回原预设；同键重试仍返回原结果。
        """

        def delete(tx: Connection) -> Preset:
            row = tx.execute(
                "DELETE FROM formula_preset WHERE formula_id=? AND id=? RETURNING body", (formula_id, preset_id)
            ).fetchone()
            if not row:
                raise Rejected(Problem("not_found", "预设不存在", formula_id=formula_id))
            return Preset.model_validate_json(row[0])

        return self._command(("delete", formula_id, preset_id), key, None, TypeAdapter(Preset), delete)

    def list_formulas(self) -> tuple[Definition, ...]:
        """
        读取全部当前定义，归档状态显式返回，不删除仍被引用的公式。
        """
        with self.uow.read() as tx:
            return tuple(
                DEFINITION.validate_json(row[0])
                for row in tx.execute("SELECT body FROM formula_definition ORDER BY id")
            )

    def references(self, formula_id: str) -> tuple[Reference, ...]:
        """
        仅返回当前已保存图中的引用位置。
        """
        with self.uow.read() as tx:
            _definition(tx, formula_id)
            return self.references_view.references(tx, formula_id)

    def archive(self, formula_id: str, key: str) -> Definition:
        """
        归档只改变标记，不使旧引用或历史快照失效。
        """

        def archive(tx: Connection) -> Definition:
            updated = replace(_definition(tx, formula_id), archived=True)
            tx.execute("UPDATE formula_definition SET body=? WHERE id=?", (DEFINITION.dump_json(updated), formula_id))
            return updated

        return self._command(("archive", formula_id), key, None, DEFINITION, archive)

    def preview_impact(self, formula_id: str) -> tuple[EntryImpact, ...]:
        """
        列出当前修订中下一轮将使用此公式的全部入口。
        """
        return _affected_entries(self.references(formula_id))
