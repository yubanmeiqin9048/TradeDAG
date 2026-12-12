"""
一致新格式副本。只从配对现场的 SQLite 快照复制，隔离恢复永不覆盖或切换现场。
"""

import hashlib
import json
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from app.data_directory import DataDirectory
from contracts.common import Problem, Rejected
from contracts.workbench import Backup, BackupEntry, Restored
from storage.database import BACKUP_FORMAT, CONFIG_NAME, DATABASE_NAME, WorkbenchDatabase
from storage.settings import Settings
from storage.tx import _read_conn

FILES = (CONFIG_NAME, DATABASE_NAME)
SQLITE_SIDECARS = (f"{DATABASE_NAME}-wal", f"{DATABASE_NAME}-shm", f"{DATABASE_NAME}-journal")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Backups:
    """
    备份身份只在本库内寻址；先复制到临时目录，验证完才发布。
    """

    def __init__(self, db: WorkbenchDatabase, settings: Settings) -> None:
        self.db, self.settings = db, settings
        self.root = db.directory / "backups"

    def verify(self, identity: str) -> Backup:
        """
        校验备份清单、内容哈希、配置、库身份与完整性；拒绝残留的 SQLite 日志伴随文件，忽略无关系统文件。
        """
        if not re.fullmatch(r"[0-9a-f]{32}", identity) or not (folder := self.root / identity).is_dir():
            raise Rejected(Problem("not_found", "备份不存在"))
        return self._verify(folder, identity)

    def _verify(self, folder: Path, identity: str) -> Backup:
        result = Backup(backup_id=identity, store_id=str(self.db.store_id), format=BACKUP_FORMAT)
        try:
            if any((folder / name).exists() for name in SQLITE_SIDECARS):
                raise ValueError
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            if manifest != {**result.model_dump(), "sha256": {name: _digest(folder / name) for name in FILES}}:
                raise ValueError
            candidate = WorkbenchDatabase.open(folder)
            Settings(candidate)
            with candidate.read() as tx:
                conn = _read_conn(tx)
                if (
                    candidate.store_id != self.db.store_id
                    or conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or conn.execute("PRAGMA foreign_key_check").fetchone()
                ):
                    raise ValueError
        except (ValueError, OSError, sqlite3.DatabaseError) as exc:
            raise Rejected(Problem("format_mismatch", "备份内容或配对格式不符")) from exc
        return result

    def create(self) -> Backup:
        """
        每次调用生成一份新快照，不把运行中的数据库文件当作停机副本。
        """
        identity = uuid4().hex
        with self.settings.lock:
            self.root.mkdir(exist_ok=True)
            with TemporaryDirectory(dir=self.root) as stage:
                copy = Path(stage) / "snapshot"
                copy.mkdir()
                with self.db.read() as source, closing(sqlite3.connect(copy / DATABASE_NAME)) as target:
                    _read_conn(source).backup(target)
                    shutil.copyfile(self.db.directory / CONFIG_NAME, copy / CONFIG_NAME)
                manifest = {
                    "backup_id": identity,
                    "store_id": str(self.db.store_id),
                    "format": BACKUP_FORMAT,
                    "sha256": {n: _digest(copy / n) for n in FILES},
                }
                (copy / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                result = self._verify(copy, identity)
                copy.rename(self.root / identity)
            return result

    def list(self, offset: int = 0, limit: int = 50) -> tuple[tuple[BackupEntry, ...], int]:
        """
        先分页再读清单；单项错误随条目返回，不读取数据库或计算内容哈希。
        :return: 当前页条目及目录总数；根目录不可读取时抛出文件错误。
        """
        with self.settings.lock:
            try:
                folders = sorted(p for p in self.root.iterdir() if re.fullmatch(r"[0-9a-f]{32}", p.name))
            except FileNotFoundError:
                return (), 0
            return tuple(self._entry(p) for p in folders[offset : offset + limit]), len(folders)

    def _entry(self, folder: Path) -> BackupEntry:
        store_id = str(self.db.store_id)
        try:
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            if manifest.get("store_id") != store_id or manifest.get("format") != BACKUP_FORMAT:
                raise ValueError
        except (ValueError, OSError, AttributeError):
            return BackupEntry(
                backup_id=folder.name,
                store_id=None,
                format=None,
                problem=Problem("format_mismatch", "备份清单无法读取或格式不符"),
            )
        return BackupEntry(backup_id=folder.name, store_id=store_id, format=BACKUP_FORMAT, problem=None)

    def restore(self, identity: str, destination: str) -> Restored:
        """
        校验备份一次，在目标同级暂存后整体发布到新的空目录；不改写源备份或既有文件。
        中途失败只留下目标空目录或无目录，用户换空目录重试即可。
        """
        target = Path(destination)
        if not target.is_absolute():
            raise Rejected(Problem("busy", "目标必须是独立绝对路径"))
        target = target.resolve()
        if target.is_relative_to(self.db.directory) or self.db.directory.is_relative_to(target):
            raise Rejected(Problem("busy", "目标必须是独立绝对路径"))
        with self.settings.lock:
            backup = self.verify(identity)
            with DataDirectory(target), TemporaryDirectory(dir=target.parent) as stage:
                if any(target.iterdir()):
                    raise Rejected(Problem("busy", "隔离恢复不覆盖非空目录"))
                copy = Path(stage) / "verified"
                copy.mkdir()
                for name in FILES:
                    shutil.copyfile(self.root / identity / name, copy / name)
                target.rmdir()
                copy.rename(target)
        return Restored(directory=str(target), backup_id=identity, store_id=backup.store_id)
