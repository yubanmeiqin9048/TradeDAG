"""
运行维护的本机 HTTP 接口；仅公开校验清单中的非秘密字段。
"""

from contextlib import AbstractContextManager
from typing import Protocol

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, StrictBool

from contracts.errors import ContractViolation, StorageUnavailable
from contracts.lifecycle import RuntimeStatus
from storage.sqlite.backups import BACKUP_ID_PATTERN, BackupManifest

RESTORE_PATH = "/api/settings/backups/restore"


class RuntimeMaintenance(Protocol):
    """
    外层运行对象持续持有数据目录锁，HTTP 入口只委托维护操作。
    """

    def create_backup(self) -> tuple[str, BackupManifest]:
        """
        创建并返回已校验副本的编号和清单。
        """
        ...

    def list_backups(self) -> list[tuple[str, BackupManifest]]:
        """
        列出完整且已校验的备份。
        """
        ...

    def management_request(self) -> AbstractContextManager[bool]:
        """
        仅在正常运行时放行并跟踪使用核心的 HTTP 请求。
        """
        ...

    def status(self) -> RuntimeStatus:
        """
        返回当前运行或恢复状态，不读取业务存储。
        """
        ...

    def restore_backup(self, backup_id: str) -> str:
        """
        收尾并恢复所选备份，等待结果且不重启核心。
        """
        ...


class BackupView(BaseModel):
    """
    本机已校验备份的选择依据。
    """

    backup_id: str = Field(description="本机备份目录编号")
    database_version: int = Field(description="备份的数据库版本")
    created_at: str = Field(description="备份创建时间，含时区")


class RestoreRequest(BaseModel):
    """
    恢复请求必须包含备份选择及明确确认。
    """

    backup_id: str = Field(pattern=rf"^{BACKUP_ID_PATTERN}$", description="从已校验列表选择的备份编号")
    confirmed: StrictBool = Field(description="确认停止交易工作并替换当前记录")


def mount_maintenance(app: FastAPI, maintenance: RuntimeMaintenance) -> None:
    """
    为持有锁的正常运行应用注册本机备份接口。
    """

    def view(backup_id: str, manifest: BackupManifest) -> BackupView:
        return BackupView(
            backup_id=backup_id, database_version=manifest.database_version, created_at=manifest.created_at.isoformat()
        )

    @app.get("/api/settings/backups")
    def backups() -> list[BackupView]:
        return [view(*item) for item in maintenance.list_backups()]

    @app.post("/api/settings/backups", status_code=201)
    def create_backup() -> BackupView:
        return view(*maintenance.create_backup())

    @app.post(RESTORE_PATH)
    def restore_backup(request: RestoreRequest) -> dict[str, str]:
        if not request.confirmed:
            raise ContractViolation("请先确认恢复所选备份。", fields=("confirmed",))
        try:
            message = maintenance.restore_backup(request.backup_id)
        except StorageUnavailable as exc:
            raise HTTPException(503, str(exc)) from None
        return {"message": message}
