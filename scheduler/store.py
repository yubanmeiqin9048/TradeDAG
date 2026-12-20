"""
工作流跨模块只读视图与通用标识/规范化键辅助；所有持久化读写经类型化 WorkflowStore 完成，不持有 SQL 或数据库连接。
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from contracts.common import EntryImpact, Problem, Rejected
from contracts.formulas import Reference
from contracts.ledger import TradingEnvironment
from contracts.runtime import ReadTx
from contracts.workflows import SortNode, SubmissionPermissions
from scheduler.graph import analyze, dump, entry_scopes, unit_ids, uses, watchlist_ids
from storage.workflows import WorkflowStore

__all__ = ["SubmissionGate", "WorkflowReferences", "dump", "identity"]


def identity() -> str:
    """
    创建不携带业务含义的新标识。

    :return: 32 位十六进制随机标识字符串。
    """
    return uuid4().hex


class WorkflowReferences:
    """
    公式与账本服务在自身事务内读取当前整图引用（含禁用节点，不包含历史修订）。
    """

    def __init__(self, store: WorkflowStore | None = None) -> None:
        self._store = store if store is not None else WorkflowStore()

    def references(self, tx: ReadTx, formula_id: str) -> tuple[Reference, ...]:
        """
        返回全部工作流当前修订对指定公式的引用；归档工作流仍保留公式依据。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param formula_id: 公式稳定标识。
        :return: 引用记录元组，按工作流标识有序返回。
        """
        references: list[Reference] = []
        for wf, rev in self._store.list_current_revisions(tx):
            steps = analyze(rev.graph)
            matches = [(s, u) for s in steps for u in uses(s.node.config) if u.formula_id == formula_id]
            if not matches:
                continue
            coverage: dict[str, list[EntryImpact]] = {}
            for eid, (config, scope) in entry_scopes(rev.graph, steps).items():
                entry = EntryImpact(rev.workflow_id, wf.name, eid, config.name, "updated")
                for step in scope:
                    coverage.setdefault(step.node.node_id, []).append(entry)
            references.extend(
                Reference(
                    rev.workflow_id,
                    rev.revision_id,
                    s.node.node_id,
                    "candidate" if isinstance(s.node.config, SortNode) and len(s.holding_unit_ids) > 1 else s.context,
                    u,
                    tuple(coverage.get(s.node.node_id, ())),
                )
                for s, u in matches
            )
        return tuple(references)

    def unit_references(self, tx: ReadTx, unit_id: str) -> tuple[str, ...]:
        """
        列出未归档工作流当前修订中引用了指定交易单元的工作流标识；归档图恢复前重新校验。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param unit_id: 交易单元标识。
        :return: 引用该单元的活动工作流标识元组。
        """
        return tuple(
            rev.workflow_id
            for wf, rev in self._store.list_current_revisions(tx)
            if not wf.archived and any(unit_id in unit_ids(n.config) for n in rev.graph.nodes)
        )

    def watchlist_references(self, tx: ReadTx, watchlist_id: str) -> tuple[str, ...]:
        """
        列出未归档工作流当前修订中引用了指定股票池的工作流标识；删除股票池前调用。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param watchlist_id: 股票池稳定标识。
        :return: 引用该股票池的活动工作流标识元组。
        """
        return tuple(
            rev.workflow_id
            for wf, rev in self._store.list_current_revisions(tx)
            if not wf.archived and any(watchlist_id in watchlist_ids(n.config) for n in rev.graph.nodes)
        )


class SubmissionGate:
    """
    在交易执行规划与发送前同一短事务内重验工作流控制状态、入口按环境授权与本轮许可；保存新修订不撤销旧轮。
    """

    def __init__(self, store: WorkflowStore | None = None) -> None:
        self._store = store if store is not None else WorkflowStore()

    def require_planning(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> SubmissionPermissions:
        """
        校验指定轮次在当前时刻是否仍可生成交易批次及计划，并返回实盘与模拟两项独立提交许可。
        未获授权时仍允许预览规划，仅当工作流或入口已暂停、归档、删除或轮次过期时拒绝。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param run_id: 轮次标识。
        :param now: 当前判定时刻。
        :return: 本轮在实盘与模拟两个交易环境上的提交许可状态。
        :raises Rejected: 资源缺失、工作流或入口暂停/归档、入口删除或轮次依据已失效时抛出。
        """
        w = self._store.get_workflow(tx, workflow_id)
        if w is None:
            raise Rejected(Problem("not_found", "未找到指定工作流资源"))
        r = self._store.get_run(tx, run_id)
        if r is None:
            raise Rejected(Problem("not_found", "未找到指定工作流资源"))
        if w.archived:
            raise Rejected(Problem("paused", "工作流已归档"))
        gate = self._store.get_submission_gate_state(tx, workflow_id, run_id)
        if gate is None:
            raise Rejected(Problem("paused", "入口已删除", workflow_id, entry_id=r.entry_id))
        if gate.entry_paused:
            raise Rejected(Problem("paused", "入口已暂停", workflow_id, entry_id=r.entry_id))
        if now >= r.deadline or r.status not in ("running", "succeeded", "partial"):
            raise Rejected(Problem("expired", "轮次依据已失效"))
        return SubmissionPermissions(
            live=gate.entry_live_authorized and gate.run_live_permitted,
            simulated=gate.entry_simulated_authorized and gate.run_simulated_permitted,
        )

    def require_submission(
        self,
        tx: ReadTx,
        workflow_id: str,
        run_id: str,
        now: datetime,
        *,
        environment: TradingEnvironment = "live",
    ) -> None:
        """
        校验指定轮次在当前时刻及目标交易环境下是否仍具备提交资格；关闭授权后再开启不恢复任何旧轮。

        :param tx: 调用方提供的活动只读或可写短事务句柄。
        :param workflow_id: 工作流标识。
        :param run_id: 轮次标识。
        :param now: 当前判定时刻。
        :param environment: 目标交易环境（live 或 simulated）。
        :raises Rejected: 资源缺失、工作流或入口暂停/归档、该环境未授权或轮次依据已失效时抛出。
        """
        perms = self.require_planning(tx, workflow_id, run_id, now)
        if not perms.allows(environment):
            r = self._store.get_run(tx, run_id)
            env_name = "实盘" if environment == "live" else "模拟"
            raise Rejected(
                Problem(
                    "unauthorized",
                    f"本轮未获{env_name}提交授权",
                    workflow_id,
                    entry_id=r.entry_id if r is not None else None,
                )
            )
