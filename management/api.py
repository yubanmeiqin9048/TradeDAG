"""
现有本机 HTTP 路径到注入共享核心的适配，不构造实现或读取数据库。
"""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta, timezone
from pathlib import Path
from typing import Annotated, Protocol
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from contracts import configuration as config_contracts
from contracts import management as commands
from contracts import recovery as recovery_contracts
from contracts.acceptance import (
    AcceptanceCapability,
    AcceptanceRecord,
    AcceptanceScope,
    ImplementationIdentity,
    Verification,
)
from contracts.common import Exchange, Side
from contracts.core import Core, OperationAction, OperationRequest
from contracts.errors import ContractViolation, RequestConflict, StorageUnavailable
from contracts.market_rules import Board
from management import schemas, views
from management.maintenance import RESTORE_PATH, RuntimeMaintenance, mount_maintenance
from management.presets import FactorPresetStore
from management.web import mount_web

BEIJING = timezone(timedelta(hours=8))


class LocalSettingsControl(Protocol):
    """
    本机配置的可编辑入口；由外层装配注入，管理模块不读取配置文件。
    """

    def status(self) -> dict[str, object]: ...

    def save(self, update: commands.LocalSettingsUpdate) -> dict[str, object]: ...


def pool_configuration(request: schemas.PoolConfiguration) -> config_contracts.PoolConfiguration:
    """
    HTTP Decimal 及参数对象转为纯配置合同，不运行因子或买卖算法。
    """
    buying, selling = request.buying, request.selling
    return config_contracts.PoolConfiguration(
        request.name,
        request.source,
        request.processing_order,
        request.polling_enabled,
        request.polling_start,
        request.polling_end,
        request.polling_interval_seconds,
        request.sort,
        tuple(
            config_contracts.FactorConfiguration(item.factor_id, item.enabled, tuple(item.parameters.items()))
            for item in request.factors
        ),
        config_contracts.BuyingConfiguration(
            buying.budget_yuan,
            buying.allocation,
            buying.slots,
            buying.commission_rate,
            buying.minimum_commission_yuan,
            buying.transfer_rate,
            buying.fee_basis,
            buying.buy_slippage_pct,
        )
        if buying
        else None,
        config_contracts.SellingConfiguration(
            selling.take_profit_pct,
            selling.stop_loss_pct,
            selling.max_holding_days,
            config_contracts.TimedSell(selling.timed.trading_days, selling.timed.submit_time)
            if selling.timed
            else None,
            selling.sell_slippage_pct,
            selling.auction_discount_pct,
        )
        if selling
        else None,
        request.selection_plan,
        tuple(config_contracts.CombinationConfiguration(**item.model_dump()) for item in request.combinations)
        if request.combinations is not None
        else None,
    )


def local_settings_update(request: schemas.LocalSettingsRequest) -> commands.LocalSettingsUpdate:
    """
    把 HTTP 分段表单转为应用层本机配置更新；秘密只以值传递，不进入响应。
    """
    return commands.LocalSettingsUpdate(
        api_key=request.source.api_key.get_secret_value() if request.source.api_key is not None else None,
        source_timeout_seconds=request.source.timeout_seconds,
        market_host=request.market.host,
        market_port=request.market.port,
        terminal_configured=request.terminal.configured,
        terminal_account_id=(
            request.terminal.account_id.get_secret_value() if request.terminal.account_id is not None else None
        ),
        terminal_path=request.terminal.path,
        terminal_timeout_seconds=request.terminal.timeout_seconds,
        factors_directory=request.factors.directory,
        program_mode=request.program.mode,
        operation_timeout_seconds=request.program.operation_timeout_seconds,
        port=request.program.port,
    )


def external_fill(request: schemas.ExternalFillAttribution) -> recovery_contracts.ExternalFill:
    """
    保留准确原委托日、成交日、合同号和外部归属。
    """
    return recovery_contracts.ExternalFill(
        request.stock_code,
        request.original_order_date,
        request.trading_date,
        request.contract_no,
        request.trade_id,
        Side(request.side),
        request.quantity,
        request.amount_yuan,
        request.fee_yuan,
        request.ownership,
    )


def create_app(
    core: Core,
    *,
    port: int = 8765,
    deployment: dict[str, object] | None = None,
    static_root: Path | None = None,
    maintenance: RuntimeMaintenance | None = None,
    presets: FactorPresetStore | None = None,
    local_settings: LocalSettingsControl | None = None,
) -> FastAPI:
    """
    持有唯一已启动核心；生命周期由外层 CLI/runtime 管理，无反向装配导入。

    :param deployment: 外层提供的脱敏部署信息，不含配置秘密。
    :param static_root: 绝对静态资源位置；未提供时只开放 API。
    :param maintenance: 源码运行进程持有目录锁的维护入口。
    :param presets: 本机因子预设库；未提供时只读目录仍可用，写入返回不可用。
    :param local_settings: 本机配置设置；未提供时页面只显示不可用。
    :return: 仅允许准确本机 client/Host/Origin 的管理应用。
    """
    app = FastAPI(title="本机交易管理", docs_url=None, redoc_url=None)
    deploy = {
        "host": "127.0.0.1",
        "port": port,
        "data_dir": "",
        "workers": 1,
        "schema_revision": "未知",
        "source_credentials_configured": False,
        **(deployment or {}),
    }

    @app.middleware("http")
    async def local_only(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        host = f"127.0.0.1:{port}"
        if request.client is None or request.client.host != "127.0.0.1" or request.headers.get("host") != host:
            return JSONResponse({"detail": "仅允许通过本机 127.0.0.1 地址访问。"}, status_code=403)
        if request.method not in {"GET", "HEAD", "OPTIONS"} and (
            request.headers.get("origin") != f"http://{host}"
            or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
        ):
            return JSONResponse({"detail": "操作来源校验失败，请从本机管理页面重试。"}, status_code=403)
        if maintenance is not None and request.url.path.startswith("/api/") and request.url.path != RESTORE_PATH:
            with maintenance.management_request() as admitted:
                if admitted:
                    response = await call_next(request)
                else:
                    detail = {
                        "restoring": "正在停止交易工作并恢复备份，请等待维护结果。",
                        "restored": "备份已恢复，自动买卖已关闭。请退出程序并重新启动。",
                        "restore_failed": "备份恢复失败，交易工作已停止。请在本机核查备份及维护现场。",
                    }.get(maintenance.status().state, "运行核心已停止。")
                    response = JSONResponse({"detail": detail}, status_code=503)
        else:
            response = await call_next(request)
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
            }
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            {
                "detail": "请求字段非法，请检查输入。",
                "fields": [".".join(map(str, item["loc"])) for item in exc.errors()],
            },
            status_code=422,
        )

    @app.exception_handler(ContractViolation)
    async def contract_error(request: Request, exc: ContractViolation) -> JSONResponse:
        return JSONResponse(
            {"detail": views.safe_text(str(exc)), "fields": [f"body.{field}" for field in exc.fields]},
            status_code=422 if exc.fields else 409,
        )

    @app.exception_handler(RequestConflict)
    async def conflict(request: Request, exc: RequestConflict) -> JSONResponse:
        return JSONResponse({"detail": "请求标识或证据与原记录冲突，请检查原请求。"}, status_code=409)

    @app.exception_handler(StorageUnavailable)
    async def storage_error(request: Request, exc: StorageUnavailable) -> JSONResponse:
        return JSONResponse(
            {"detail": "本地记录保存失败或无法确认，请查询原标识并核对，禁止自动重发。"}, status_code=503
        )

    @app.get("/api/overview")
    def overview() -> dict[str, object]:
        state = core.get_management()
        return {
            "automation": {
                "buy": state.recovery.authorization.buy.enabled,
                "sell": state.recovery.authorization.sell.enabled,
            },
            "configuration_version": state.configuration_version,
            "recent_tasks": [views.task(item).model_dump(mode="json") for item in reversed(state.tasks[-50:])],
            "trading_pauses": views.pauses(state),
        }

    @app.get("/api/status")
    def status() -> dict[str, object]:
        state = core.get_management()
        accepted = views.acceptance(state)
        terminal_available = any(item.available for item in state.terminal.features)
        market_available = all(item["available"] for item in views.plain(accepted["markets"]))
        return {
            "configuration": {"valid": True, "message": "本机配置有效；未配置能力保持不可用。"},
            "deployment": deploy,
            "market_data": views.market_data(state),
            "terminal": {
                "state": "available" if terminal_available else "unavailable",
                "message": "当前查询能力可用。" if terminal_available else "终端未配置、未查询或当前不可用。",
                "last_success": views.plain(state.account.completed_at) if state.account else None,
                "available_cash_yuan": str(state.account.available_cash)
                if state.account and state.account.available_cash is not None
                else None,
            },
            "capabilities": {
                "management": {"available": True, "message": "管理核心可用。"},
                "trading": {
                    "available": terminal_available and market_available and not state.ledger.pauses,
                    "message": "发送仍需逐次完整准入。",
                },
                "sources": {
                    "available": bool(deploy["source_credentials_configured"]),
                    "message": "来源凭据已配置。"
                    if deploy["source_credentials_configured"]
                    else "选股来源凭据尚未配置。",
                },
                "markets": {"available": market_available, "message": "四板块独立现场验收尚未完整满足。"},
            },
        }

    def factor_library() -> dict[str, object]:
        state = core.get_management()
        if presets is None:
            return views.factor_library(state, (), "因子预设存储尚未配置。")
        try:
            values = presets.read()
        except StorageUnavailable as exc:
            return views.factor_library(state, (), views.safe_text(str(exc)))
        return views.factor_library(state, values)

    @app.get("/api/factors")
    def factors() -> dict[str, object]:
        return factor_library()

    @app.post("/api/factors/presets", status_code=201)
    def create_factor_preset(request: schemas.FactorPresetRequest) -> dict[str, object]:
        if presets is None:
            raise ContractViolation("因子预设存储不可用。")
        name = request.name.strip()
        if not name:
            raise ContractViolation("预设名称不能为空。", fields=("name",))
        core.validate_factor_configuration(request.factor_id, tuple(request.parameters.items()))
        presets.save(
            commands.FactorPreset(
                str(uuid4()),
                name,
                request.factor_id,
                tuple(request.parameters.items()),
                request.note.strip(),
            )
        )
        return factor_library()

    @app.put("/api/factors/presets/{preset_id}")
    def update_factor_preset(preset_id: str, request: schemas.FactorPresetRequest) -> dict[str, object]:
        if presets is None:
            raise ContractViolation("因子预设存储不可用。")
        existing = next((item for item in presets.read() if item.preset_id == preset_id), None)
        if existing is None:
            raise HTTPException(404, "预设不存在。")
        name = request.name.strip()
        if not name:
            raise ContractViolation("预设名称不能为空。", fields=("name",))
        core.validate_factor_configuration(request.factor_id, tuple(request.parameters.items()))
        presets.save(
            replace(
                existing,
                name=name,
                factor_id=request.factor_id,
                parameters=tuple(request.parameters.items()),
                note=request.note.strip(),
            )
        )
        return factor_library()

    @app.delete("/api/factors/presets/{preset_id}")
    def delete_factor_preset(preset_id: str) -> dict[str, object]:
        if presets is None:
            raise ContractViolation("因子预设存储不可用。")
        if not any(item.preset_id == preset_id for item in presets.read()):
            raise HTTPException(404, "预设不存在。")
        presets.delete(preset_id)
        return factor_library()

    @app.get("/api/pools")
    def pools() -> dict[str, object]:
        return views.pool_listing(core.get_management())

    @app.get("/api/pools/{pool_id}")
    def pool(pool_id: str) -> dict[str, object]:
        state = core.get_management()
        found = next((item for item in state.pools if item.configuration.pool_id == pool_id), None)
        if found is None:
            raise HTTPException(404, "股池不存在。")
        return views.pool(found, state)

    @app.put("/api/pools/{pool_id}")
    def save_pool(
        pool_id: str,
        request: schemas.PoolConfiguration,
        expected_version: Annotated[int, Header(alias="If-Match", ge=0, description="当前修订号，新建使用 0")],
    ) -> dict[str, object]:
        import re

        if re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", pool_id) is None:
            raise ContractViolation("股池标识非法。", fields=("pool_id",))
        previous = next(
            (item.configuration for item in core.get_management().pools if item.configuration.pool_id == pool_id), None
        )
        if previous and previous.configuration and previous.configuration.legacy_mapping_reason:
            for index, item in enumerate(request.combinations or ()):
                if "selection_plan" not in item.model_fields_set:
                    raise ContractViolation(
                        "请选择组合使用的选股方案。", fields=(f"combinations.{index}.selection_plan",)
                    )
        core.save_pool(pool_id, pool_configuration(request), expected_version=expected_version)
        return pool(pool_id)

    @app.get("/api/pools/{pool_id}/combinations/{combination_id}")
    def combination(pool_id: str, combination_id: str, operation_id: str | None = None) -> dict[str, object]:
        state = core.get_management()
        result = views.combination(state, pool_id, combination_id, operation_id)
        if result is None:
            raise HTTPException(404, "该股池组合或原运行不存在。")
        return result

    @app.post("/api/operations", status_code=202, response_model=schemas.TaskProgress)
    def submit(request: schemas.OperationRequest) -> schemas.TaskProgress:
        if request.action == "pool_poll":
            raise ContractViolation("该动作仅允许可信自动调度入口提交。", fields=("action",))
        actions = {"buy_check": OperationAction.BUY, "sell_check": OperationAction.SELL}
        action = actions.get(request.action) or OperationAction(request.action)
        return views.task(
            core.submit(
                OperationRequest(
                    request.request_id,
                    request.target_id or "",
                    action,
                    target_id=request.target_id,
                    combination_id=request.combination_id,
                )
            ),
            include_screening=True,
        )

    @app.get("/api/operations/{operation_id}", response_model=schemas.TaskProgress)
    def progress(operation_id: str) -> schemas.TaskProgress:
        found = core.get_operation(operation_id)
        if found is None:
            raise HTTPException(404, "任务不存在，请检查操作标识。")
        return views.task(found, include_screening=True)

    @app.get("/api/orders")
    def orders() -> dict[str, object]:
        return views.orders(core.get_management())

    @app.get("/api/holdings")
    def holdings() -> dict[str, object]:
        return views.holdings(core.get_management())

    @app.post("/api/orders/reconcile")
    def reconcile_order(request: schemas.ManualReconciliationRequest) -> dict[str, object]:
        command = recovery_contracts.ManualReconciliation(
            request.request_id,
            request.order_id,
            request.contract_no,
            request.trading_date,
            request.final_status,
            request.filled_quantity,
            request.filled_amount_yuan,
            request.filled_fee_yuan,
            request.pool_id,
            request.pool_quantity,
            request.source,
            tuple(
                recovery_contracts.ReconciledFill(
                    item.trade_id, item.trading_date, item.quantity, item.amount_yuan, item.fee_yuan
                )
                for item in request.fills
            ),
        )
        return views.audit(core.reconcile_manual(command))

    @app.post("/api/orders/reconcile-external")
    def reconcile_external(request: schemas.ExternalReconciliationRequest) -> dict[str, object]:
        return views.audit(
            core.reconcile_external(
                recovery_contracts.ExternalReconciliation(
                    request.request_id,
                    request.stock_code,
                    request.history_start,
                    request.history_end,
                    request.source,
                    tuple(external_fill(item) for item in request.external_fills),
                )
            )
        )

    @app.post("/api/recovery/resume")
    def resume_scope(request: schemas.ResumeRequest) -> dict[str, object]:
        return views.audit(core.resume(recovery_contracts.ResumeRequest(request.request_id, request.scope)))

    @app.post("/api/recovery/catch-up")
    def catch_up(request: schemas.RecoveryCatchupRequest) -> dict[str, object]:
        result = core.catch_up(
            recovery_contracts.RecoveryCatchUp(
                request.request_id,
                request.recovery_id,
                tuple(tuple(item) for item in request.confirmed_differences),
                request.source,
                tuple(external_fill(item) for item in request.external_fills),
            )
        )
        return (
            views.audit(result) if isinstance(result, recovery_contracts.ReconciliationAudit) else views.plain(result)
        )

    @app.post("/api/recovery/time")
    def time_recovery(request: schemas.TimeRecoveryRequest) -> dict[str, object]:
        return views.plain(
            core.recover_time(
                commands.TimeRecoveryRequest(
                    request.request_id, request.scope, request.confirmed_date, request.confirmed_phase, request.source
                )
            )
        )

    @app.get("/api/automation")
    def automation() -> dict[str, object]:
        state = core.get_management()
        authority = state.recovery.authorization
        scopes = []
        for item in state.pools:
            snapshot = item.configuration
            config = snapshot.configuration
            if config is None:
                continue
            for side, combo, source, plan, polling in [("sell", None, None, None, None)] + (
                [("buy", None, config.source, config.selection_plan, config.polling_enabled)]
                if config.combinations is None
                else [
                    ("buy", entry.combination_id, entry.source, entry.selection_plan, entry.polling_enabled)
                    for entry in config.combinations
                ]
            ):
                scopes.append(
                    {
                        "side": side,
                        "pool_id": snapshot.pool_id,
                        "combination_id": combo,
                        "pool_name": config.name,
                        "source": source,
                        "selection_plan": plan,
                        "polling_enabled": polling,
                        "enabled": getattr(authority, side).generation_for(snapshot.pool_id, combo) is not None,
                    }
                )
        return {
            "buy": authority.buy.enabled,
            "sell": authority.sell.enabled,
            "scopes": scopes,
            **views.plain(core.automation_settings()),
        }

    @app.get("/api/automation/preview/{side}")
    def automation_preview(
        side: str, pool_id: str | None = None, combination_id: str | None = None
    ) -> dict[str, object]:
        if side not in ("buy", "sell"):
            raise HTTPException(404, "自动类型不存在。")
        preview = core.automation_preview(side, pool_id, combination_id)
        state = core.get_management()
        return {
            "side": side,
            "enabled": preview.enabled,
            "pool_id": preview.pool_id,
            "combination_id": preview.combination_id,
            "preview_token": preview.preview_token,
            "blockers": list(preview.blockers),
            "pauses": views.pauses(state),
            "pools": [
                {
                    "pool_id": item.pool_id,
                    "version": item.version,
                    "selection": views.plain(item.selection),
                    "configuration": views.configuration(item.configuration),
                    "positions": [
                        {"stock_code": position.security.code, "quantity": position.quantity}
                        for position in state.positions
                        if position.pool_id == item.pool_id
                    ],
                }
                for item in preview.pools
            ],
        }

    @app.post("/api/automation")
    def automation_change(request: schemas.AutomationChange) -> dict[str, object]:
        return views.plain(
            core.automation_change(
                commands.AutomationChange(
                    request.request_id,
                    request.side,
                    request.enabled,
                    request.preview_token,
                    tuple(request.confirmed_pool_ids),
                    request.pool_id,
                    request.combination_id,
                )
            )
        )

    @app.put("/api/automation/settings")
    def automation_settings(request: schemas.AutomationSettings) -> dict[str, object]:
        core.save_automation_settings(
            commands.AutomationSettings(request.sell_interval_seconds, request.order_tracking)
        )
        return automation()

    @app.get("/api/settings/local")
    def local_settings_view() -> dict[str, object]:
        if local_settings is None:
            return {
                "available": False,
                "restart_required": False,
                "message": "本机设置存储不可用。",
                "source": {"configured": False, "timeout_seconds": 5.0},
                "market": {"host": None, "port": None},
                "terminal": {"configured": False, "account_configured": False, "path": None, "timeout_seconds": 5.0},
                "factors": {"directory": None},
                "program": {
                    "host": "127.0.0.1",
                    "mode": "production",
                    "operation_timeout_seconds": 5.0,
                    "port": 8765,
                },
            }
        return local_settings.status()

    @app.put("/api/settings/local")
    def save_local_settings(request: schemas.LocalSettingsRequest) -> dict[str, object]:
        if local_settings is None:
            raise ContractViolation("本机设置存储不可用。")
        return local_settings.save(local_settings_update(request))

    @app.get("/api/acceptance")
    def acceptance() -> dict[str, object]:
        return views.acceptance(core.get_management())

    @app.post("/api/acceptance/evidence")
    def evidence(request: schemas.AcceptanceRecord) -> dict[str, object]:
        state = core.get_management()
        at = request.verified_at or state.at
        identity = (
            ImplementationIdentity(
                request.implementation.implementation_id,
                request.implementation.version,
                request.implementation.simulated,
            )
            if request.implementation
            else ImplementationIdentity("未提供独立实现身份", request.version, True)
        )
        applicability = request.applicability
        scope = (
            AcceptanceScope(
                Exchange(applicability.exchange),
                Board(applicability.board),
                applicability.start,
                applicability.end,
                applicability.date_basis,
                applicability.rule_version,
                applicability.account_id,
            )
            if applicability
            else AcceptanceScope(
                Exchange.SZ,
                Board.MAIN,
                at.astimezone(BEIJING).date(),
                at.astimezone(BEIJING).date(),
                "未提供独立适用范围",
                "",
                "",
            )
        )
        verification = (
            Verification(request.verification) if applicability and request.implementation else Verification.OFFLINE
        )
        record = AcceptanceRecord(
            request.evidence_id,
            request.scope,
            request.key,
            request.item,
            request.result,
            verification,
            request.version,
            views.safe_text(request.reference),
            views.safe_text(request.notes),
            at,
            identity,
            AcceptanceCapability(request.capability) if request.capability else AcceptanceCapability.QUERY,
            scope,
            reviewed_by=request.reviewed_by,
        )
        core.acceptance_evidence(record)
        return {"status": "passed", "message": "验收登记已可靠保存；离线或缺适用范围的记录不开放生产交易。"}

    if maintenance is not None:
        mount_maintenance(app, maintenance)
    if static_root is not None:
        mount_web(app, static_root)
    return app
