"""
备份与恢复接口。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query

from tradedag.http.core import AdminDep
from tradedag.kernel.types import Page, SortOrder
from tradedag.platform.db import Backup, BackupEntry, Restored, RestoreTarget

router = APIRouter(prefix="/api/workbench", tags=["P08"])


@router.get("/backups", operation_id="list_backups")
def list_backups(
    admin: AdminDep,
    order: SortOrder = "asc",
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1)] = 50,
) -> Page[BackupEntry]:
    """
    分页列出当前工作台已保存的本地备份条目。
    """
    rows, total = admin.backups.list(offset, limit, order=order)
    return Page(rows, total, admin.clock.now())


@router.post("/backups", operation_id="create_backup")
def create(admin: AdminDep) -> Backup:
    """
    为当前工作台数据目录创建一致性离线备份。
    """
    return admin.backups.create()


@router.post("/backups/{backup_id}/verify", operation_id="verify_backup")
def verify(admin: AdminDep, backup_id: str) -> Backup:
    """
    校验指定备份清单与主库、配置完整性。
    """
    return admin.backups.verify(backup_id)


@router.post("/backups/{backup_id}/restore", operation_id="restore_backup")
def restore(admin: AdminDep, backup_id: str, body: RestoreTarget) -> Restored:
    """
    将指定备份恢复至目标空目录。
    """
    return admin.backups.restore(backup_id, body.directory)
