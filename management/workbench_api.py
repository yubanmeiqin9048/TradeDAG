"""
新工作台的离线 OpenAPI 合同，不安装占位路由或调用服务。python -m management.workbench_api 输出 JSON。
"""

import json
import re
from dataclasses import dataclass
from typing import Any

from pydantic import TypeAdapter
from pydantic.json_schema import JsonSchemaMode

from contracts.common import EntryImpact, Page, Problem
from contracts.data import Strategy
from contracts.execution import (
    Batch,
    BookedFill,
    Order,
    OrderEvidence,
    Plan,
    PlanCancellationConflict,
    PlanningSkip,
    PlanResources,
)
from contracts.formulas import Definition, FormulaSnapshot, Reference, SavedFormula
from contracts.ledger import AccountSnapshot, ExternalTrade, FeeRule, Lot, Position, Reservation, Unit, UnitConfig
from contracts.workflows import (
    Entry,
    EntryOverview,
    Graph,
    Member,
    NodeResult,
    Revision,
    Run,
    SavedRevision,
    ScheduleSkip,
    Workflow,
)
from management import workbench_forms as forms
from management.workbench_events import EVENTS_OPERATION, EVENTS_PATH


@dataclass(frozen=True)
class SaveGraph:
    """
    客户端看到的预期修订和整份草稿；服务端在同一写事务校验和保存。
    """

    expected_revision_id: str
    graph: Graph


@dataclass(frozen=True)
class Operation:
    """
    HTTP 操作及其业务归属；写命令统一携带 Idempotency-Key，纯查询无需业务去重。
    """

    owner: str
    name: str
    method: str
    path: str
    response: Any
    body: Any = None
    paged: bool = False
    filters: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    conflict: type[Problem] = Problem


OPERATIONS = (
    Operation("P02", "list_strategies", "get", "/strategies", Page[Strategy], paged=True),
    Operation("P04", "node_types", "get", "/node-types", tuple[forms.NodeType, ...]),
    Operation("P04", "list_workflows", "get", "/workflows", Page[Workflow], paged=True),
    Operation("P04", "create_workflow", "post", "/workflows", Workflow, forms.Name),
    Operation("P04", "get_workflow", "get", "/workflows/{workflow_id}", Workflow),
    Operation("P04", "rename_workflow", "patch", "/workflows/{workflow_id}", Workflow, forms.Name),
    Operation("P04", "copy_workflow", "post", "/workflows/{workflow_id}/copy", Workflow, forms.Name),
    *(
        Operation("P04", f"{action}_workflow", "post", f"/workflows/{{workflow_id}}/{action}", Workflow)
        for action in ("archive", "restore", "pause", "resume")
    ),
    Operation("P04", "set_authorization", "put", "/workflows/{workflow_id}/authorization", Workflow, forms.Permission),
    Operation("P04", "validate_graph", "post", "/workflows/{workflow_id}/validate", forms.Validation, Graph),
    Operation("P04", "save_revision", "post", "/workflows/{workflow_id}/revisions", SavedRevision, SaveGraph),
    Operation(
        "P04",
        "preview_revision_impact",
        "post",
        "/workflows/{workflow_id}/revision-impact",
        tuple[EntryImpact, ...],
        SaveGraph,
    ),
    Operation("P04", "get_revision", "get", "/workflows/{workflow_id}/revisions/{revision_id}", Revision),
    Operation("P04", "list_entries", "get", "/workflows/{workflow_id}/entries", Page[EntryOverview], paged=True),
    Operation(
        "P04",
        "list_entry_skips",
        "get",
        "/workflows/{workflow_id}/entries/{entry_id}/skips",
        Page[ScheduleSkip],
        paged=True,
    ),
    Operation("P04", "pause_entry", "post", "/workflows/{workflow_id}/entries/{entry_id}/pause", Entry),
    Operation("P04", "resume_entry", "post", "/workflows/{workflow_id}/entries/{entry_id}/resume", Entry),
    Operation(
        "P04",
        "set_entry_authorization",
        "put",
        "/workflows/{workflow_id}/entries/{entry_id}/authorization",
        Entry,
        forms.Permission,
    ),
    Operation("P04", "trigger_run", "post", "/workflows/{workflow_id}/entries/{entry_id}/runs", Run, forms.Trigger),
    Operation("P04", "list_runs", "get", "/workflows/{workflow_id}/runs", Page[Run], paged=True),
    Operation("P04", "list_all_runs", "get", "/runs", Page[Run], paged=True, filters=("status",)),
    Operation("P04", "get_run", "get", "/runs/{run_id}", Run),
    Operation("P04", "node_results", "get", "/runs/{run_id}/results", Page[NodeResult], paged=True),
    Operation("P04", "rejected_members", "get", "/results/{result_id}/rejected-members", Page[Member], paged=True),
    Operation("P04", "result_members", "get", "/results/{result_id}/members", Page[Member], paged=True),
    Operation("P04", "skipped_members", "get", "/results/{result_id}/skipped-members", Page[Member], paged=True),
    Operation("P03", "formula_snapshot", "get", "/snapshots/{snapshot_id}", FormulaSnapshot),
    Operation("P03", "list_formulas", "get", "/formulas", Page[Definition], paged=True),
    Operation("P03", "get_formula", "get", "/formulas/{formula_id}", Definition),
    Operation("P03", "validate_formula", "post", "/formulas/validate", forms.Validation, Definition),
    Operation("P03", "trial_formula", "post", "/formulas/trial", forms.TrialValue, forms.Trial),
    Operation("P03", "save_formula", "put", "/formulas/{formula_id}", SavedFormula, Definition),
    Operation("P03", "preview_formula_impact", "get", "/formulas/{formula_id}/impact", tuple[EntryImpact, ...]),
    Operation("P03", "archive_formula", "post", "/formulas/{formula_id}/archive", Definition),
    Operation("P03", "formula_references", "get", "/formulas/{formula_id}/references", Page[Reference], paged=True),
    Operation("P03", "list_presets", "get", "/formulas/{formula_id}/presets", Page[forms.Preset], paged=True),
    Operation("P03", "save_preset", "put", "/formulas/{formula_id}/presets/{preset_id}", forms.Preset, forms.Preset),
    Operation("P03", "delete_preset", "delete", "/formulas/{formula_id}/presets/{preset_id}", forms.Preset),
    Operation("P05", "list_units", "get", "/units", Page[Unit], paged=True),
    Operation("P05", "create_unit", "post", "/units", Unit, UnitConfig),
    Operation("P05", "get_unit", "get", "/units/{unit_id}", Unit),
    Operation("P05", "edit_unit", "put", "/units/{unit_id}", Unit, UnitConfig),
    Operation("P05", "archive_unit", "post", "/units/{unit_id}/archive", Unit),
    Operation("P05", "list_positions", "get", "/positions", Page[Position], paged=True, filters=("unit_id",)),
    Operation("P05", "list_lots", "get", "/lots", Page[Lot], paged=True, filters=("unit_id", "market", "code")),
    Operation(
        "P05",
        "list_reservations",
        "get",
        "/reservations",
        Page[Reservation],
        paged=True,
        filters=("unit_id", "order_id"),
    ),
    Operation("P05", "account_snapshot", "get", "/account", AccountSnapshot),
    Operation("P05", "refresh_account", "post", "/account/refresh", AccountSnapshot),
    Operation("P05", "unassigned_assets", "get", "/account/unassigned", forms.Unassigned),
    Operation("P05", "external_trades", "get", "/account/external-trades", Page[ExternalTrade], paged=True),
    Operation("P05", "get_fee_rule", "get", "/account/fee-rule", FeeRule),
    Operation("P05", "set_fee_rule", "put", "/account/fee-rule", FeeRule, FeeRule),
    Operation("P05", "preview_allocation", "post", "/allocations", forms.AllocationView, forms.Allocation),
    Operation("P05", "confirm_allocation", "post", "/allocations/{allocation_id}/confirm", forms.AllocationView),
    Operation("P06", "list_batches", "get", "/batches", Page[Batch], paged=True, filters=("run_id",)),
    Operation("P06", "get_batch", "get", "/batches/{batch_id}", Batch),
    Operation("P06", "batch_skips", "get", "/batches/{batch_id}/skips", Page[PlanningSkip], paged=True),
    Operation(
        "P06",
        "list_plans",
        "get",
        "/plans",
        Page[Plan],
        paged=True,
        filters=("batch_id", "unit_id", "status"),
        flags=("expired",),
    ),
    Operation("P06", "get_plan", "get", "/plans/{plan_id}", Plan),
    Operation("P06", "plan_resources", "get", "/plans/{plan_id}/resources", PlanResources),
    Operation("P06", "confirm_plan", "post", "/plans/{plan_id}/confirm", Order),
    Operation("P06", "cancel_plan", "post", "/plans/{plan_id}/cancel", Plan, conflict=PlanCancellationConflict),
    Operation(
        "P06",
        "list_orders",
        "get",
        "/orders",
        Page[Order],
        paged=True,
        filters=("plan_id", "unit_id", "reconciliation"),
    ),
    Operation("P06", "get_order", "get", "/orders/{order_id}", Order),
    Operation("P06", "query_order", "post", "/orders/{order_id}/query", Order),
    Operation("P06", "cancel_order", "post", "/orders/{order_id}/cancel", Order),
    Operation("P06", "order_fills", "get", "/orders/{order_id}/fills", Page[BookedFill], paged=True),
    Operation("P06", "order_evidence", "get", "/orders/{order_id}/evidence", Page[OrderEvidence], paged=True),
    Operation("P06", "reconcile_order", "post", "/orders/{order_id}/evidence", Order, OrderEvidence),
    Operation("P08", "connections", "get", "/connections", tuple[forms.ConnectionView, ...]),
    Operation("P08", "get_terminal", "get", "/terminal", forms.TerminalView),
    Operation("P08", "configure_terminal", "put", "/terminal", forms.TerminalView, forms.TerminalConfiguration),
    Operation("P08", "connect_terminal", "post", "/terminal/connect", forms.TerminalView),
    Operation(
        "P08",
        "configure_connection",
        "put",
        "/connections/{connection_id}",
        forms.ConnectionView,
        forms.ConnectionSettings,
    ),
    Operation(
        "P08",
        "set_credential",
        "put",
        "/connections/{connection_id}/credential",
        forms.ConnectionView,
        forms.Credential,
    ),
    Operation("P08", "clear_credential", "delete", "/connections/{connection_id}/credential", forms.ConnectionView),
    Operation("P08", "get_status", "get", "/status", tuple[forms.ServiceStatus, ...]),
    Operation("P08", "refresh_status", "post", "/status/refresh", tuple[forms.ServiceStatus, ...]),
    Operation("P08", "list_backups", "get", "/backups", Page[forms.Backup], paged=True),
    Operation("P08", "create_backup", "post", "/backups", forms.Backup),
    Operation("P08", "verify_backup", "post", "/backups/{backup_id}/verify", forms.Backup),
    Operation("P08", "restore_backup", "post", "/backups/{backup_id}/restore", forms.Restored, forms.RestoreTarget),
)


def openapi_contract() -> dict[str, Any]:
    """
    返回可序列化的 OpenAPI 3.1 文档，供前端替身、各线真实路由与集成验证共用。
    """
    adapters: dict[tuple[Any, JsonSchemaMode], TypeAdapter[Any]] = {
        (Problem, "serialization"): TypeAdapter(Problem),
        (PlanCancellationConflict, "serialization"): TypeAdapter(PlanCancellationConflict),
    }
    for op in OPERATIONS:
        adapters[op.response, "serialization"] = TypeAdapter(op.response)
        if op.body is not None:
            adapters[op.body, "validation"] = TypeAdapter(op.body)
    schemas, definitions = TypeAdapter.json_schemas(
        ((model, mode, adapter) for (model, mode), adapter in adapters.items()),
        ref_template="#/components/schemas/{model}",
    )

    def content(model: Any, mode: JsonSchemaMode = "serialization") -> dict[str, Any]:
        return {"content": {"application/json": {"schema": schemas[model, mode]}}}

    paths: dict[str, Any] = {}
    for op in OPERATIONS:
        params = [
            {"in": "path", "name": key, "required": True, "schema": {"type": "string"}}
            for key in re.findall(r"{(\w+)}", op.path)
        ]
        if op.method != "get":
            params.append(
                {
                    "in": "header",
                    "name": "Idempotency-Key",
                    "required": True,
                    "schema": {"type": "string", "minLength": 1},
                }
            )
        if op.paged:
            for key, default, minimum in [("offset", 0, 0), ("limit", 50, 1)]:
                params.append(
                    {"in": "query", "name": key, "schema": {"type": "integer", "default": default, "minimum": minimum}}
                )
        params.extend({"in": "query", "name": key, "schema": {"type": "string"}} for key in op.filters)
        params.extend({"in": "query", "name": key, "schema": {"type": "boolean", "default": False}} for key in op.flags)
        operation = {
            "operationId": op.name,
            "tags": [op.owner],
            "parameters": params,
            "responses": {
                "200": {"description": "已完成", **content(op.response)},
                **{
                    code: {"description": label, **content(op.conflict if code == "409" else Problem)}
                    for code, label in [
                        ("404", "身份不存在"),
                        ("409", "状态或修订冲突"),
                        ("422", "输入或证据不合法"),
                        ("503", "读取失败或提交结果未知"),
                    ]
                },
            },
        }
        if op.body is not None:
            operation["requestBody"] = {"required": True, **content(op.body, "validation")}
        paths.setdefault(f"/api/workbench{op.path}", {})[op.method] = operation
    paths[EVENTS_PATH] = {
        "get": {
            "operationId": EVENTS_OPERATION,
            "tags": ["P08"],
            "description": '只通知查询变化，不重放历史。`change` 事件的 data 是 JSON 数组，取值为 "plans"、"orders"、"runs"。',
            "responses": {
                "200": {
                    "description": "工作台查询变化事件流",
                    "content": {"text/event-stream": {"schema": {"type": "string"}}},
                }
            },
        }
    }
    return {
        "openapi": "3.1.0",
        "info": {"title": "本地交易工作台", "version": "1"},
        "paths": paths,
        "components": {"schemas": definitions["$defs"]},
    }


if __name__ == "__main__":
    print(json.dumps(openapi_contract(), ensure_ascii=False, indent=2))
