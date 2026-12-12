"""
备份与恢复接口。
"""

from typing import Annotated

from fastapi import APIRouter, Query

from api.dependencies import AdminDep
from contracts.common import Page
from contracts.workbench import Backup, BackupEntry, Restored, RestoreTarget

router = APIRouter(prefix="/api/workbench", tags=["P08"])


@router.get("/backups", operation_id="list_backups")
def list_backups(
    admin: AdminDep, offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1)] = 50
) -> Page[BackupEntry]:
    rows, total = admin.backups.list(offset, limit)
    return Page(rows, total, admin.clock.now())


@router.post("/backups", operation_id="create_backup")
def create(admin: AdminDep) -> Backup:
    return admin.backups.create()


@router.post("/backups/{backup_id}/verify", operation_id="verify_backup")
def verify(admin: AdminDep, backup_id: str) -> Backup:
    return admin.backups.verify(backup_id)


@router.post("/backups/{backup_id}/restore", operation_id="restore_backup")
def restore(admin: AdminDep, backup_id: str, body: RestoreTarget) -> Restored:
    return admin.backups.restore(backup_id, body.directory)
