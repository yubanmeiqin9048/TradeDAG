"""
交易单元管理路由；所有账本写入委托新业务服务。
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Query

from app.workbench import WorkbenchRuntime
from contracts.trading_units import (
    AccountAssetView,
    AssignmentCommand,
    AssignmentPreview,
    CreateUnit,
    FeeRule,
    SaveFeeRule,
    TradingUnit,
    UnitLedger,
    UnitPage,
    UpdateUnit,
)


def unit_routes(runtime: WorkbenchRuntime) -> APIRouter:
    """
    注册独立单元 API，生命周期由工作台统一持有。
    """
    router = APIRouter(prefix="/api/trading-units")

    @router.post("", response_model=TradingUnit, status_code=201)
    def create(command: CreateUnit) -> TradingUnit:
        assert runtime.trading_units is not None
        return runtime.trading_units.create(command)

    @router.get("", response_model=UnitPage)
    def listing(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)) -> UnitPage:
        assert runtime.trading_units is not None
        return runtime.trading_units.list(offset, limit)

    @router.get("/{unit_id}", response_model=TradingUnit)
    def get(unit_id: UUID) -> TradingUnit:
        assert runtime.trading_units is not None
        try:
            return runtime.trading_units.get(unit_id)
        except KeyError:
            raise HTTPException(404, "交易单元不存在。") from None

    @router.patch("/{unit_id}", response_model=TradingUnit)
    def update(unit_id: UUID, command: UpdateUnit) -> TradingUnit:
        assert runtime.trading_units is not None
        try:
            return runtime.trading_units.update(unit_id, command)
        except KeyError:
            raise HTTPException(404, "交易单元不存在。") from None

    @router.get("/{unit_id}/ledger", response_model=UnitLedger)
    def ledger(unit_id: UUID) -> UnitLedger:
        assert runtime.trading_units is not None
        try:
            return runtime.trading_units.ledger(unit_id)
        except KeyError:
            raise HTTPException(404, "交易单元不存在。") from None

    @router.delete("/{unit_id}")
    def delete(unit_id: UUID) -> dict[str, bool]:
        assert runtime.trading_units is not None
        try:
            runtime.trading_units.delete(unit_id)
            return {"deleted": True}
        except KeyError:
            raise HTTPException(404, "交易单元不存在。") from None

    return router


def asset_routes(runtime: WorkbenchRuntime) -> APIRouter:
    """
    账户只从终端读取，客户端只能声明待分配资产及历史成本依据。
    """
    router = APIRouter(prefix="/api")

    @router.get("/fee-rules", response_model=FeeRule | None)
    def fees() -> FeeRule | None:
        assert runtime.trading_units is not None
        return runtime.trading_units.fee_rule()

    @router.put("/fee-rules", response_model=FeeRule)
    def save_fees(command: SaveFeeRule) -> FeeRule:
        assert runtime.trading_units is not None
        return runtime.trading_units.save_fee_rule(command)

    @router.get("/account-assets", response_model=AccountAssetView)
    def assets() -> AccountAssetView:
        assert runtime.trading_units is not None
        return runtime.trading_units.account_assets()

    @router.post("/asset-assignments/preview", response_model=AssignmentPreview, status_code=201)
    def preview(command: AssignmentCommand) -> AssignmentPreview:
        assert runtime.trading_units is not None
        try:
            return runtime.trading_units.preview_assignment(command)
        except KeyError:
            raise HTTPException(404, "交易单元不存在。") from None

    @router.post("/asset-assignments/{preview_id}/confirm", response_model=AssignmentPreview)
    def confirm(preview_id: UUID) -> AssignmentPreview:
        assert runtime.trading_units is not None
        try:
            return runtime.trading_units.confirm_assignment(preview_id)
        except KeyError:
            raise HTTPException(404, "资产预览不存在。") from None

    return router
