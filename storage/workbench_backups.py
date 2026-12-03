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
from uuid import uuid5

from app.data_directory import DataDirectory
from contracts.common import Problem, Rejected
from management.workbench_forms import Backup, BackupEntry, Restored
from storage.workbench import BACKUP_FORMAT, CONFIG_NAME, DATABASE_NAME, WorkbenchDatabase
from storage.workbench_settings import Settings

FILES = (CONFIG_NAME, DATABASE_NAME)


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class Backups:
    """
    稳定备份身份只在本库内寻址；先复制到临时目录，验证完才发布。
    """

    def __init__(self, db: WorkbenchDatabase, settings: Settings) -> None:
        self.db, self.settings = db, settings
        self.root = db.directory / "backups"

    def verify(self, identity: str) -> Backup:
        """
        校验备份清单、内容哈希、配置、库身份与完整性；拒绝额外的日志或间接文件。
        """
        if not re.fullmatch(r"[0-9a-f]{32}", identity) or not (folder := self.root / identity).is_dir():
            raise Rejected(Problem("not_found", "备份不存在"))
        return self._verify(folder, identity)

    def _verify(self, folder: Path, identity: str) -> Backup:
        result = Backup(backup_id=identity, store_id=str(self.db.store_id), format=BACKUP_FORMAT)
        try:
            if (
                folder.resolve() != folder
                or {p.name for p in folder.iterdir()} != {*FILES, "manifest.json"}
                or any(not p.is_file() or p.resolve() != p for p in folder.iterdir())
            ):
                raise ValueError
            manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
            if manifest != {**result.model_dump(), "sha256": {name: _digest(folder / name) for name in FILES}}:
                raise ValueError
            candidate = WorkbenchDatabase.open(folder)
            Settings(candidate)
            with candidate.read() as tx:
                if (
                    candidate.store_id != self.db.store_id
                    or tx.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                    or tx.execute("PRAGMA foreign_key_check").fetchone()
                ):
                    raise ValueError
        except (ValueError, OSError, sqlite3.DatabaseError) as exc:
            raise Rejected(Problem("format_mismatch", "备份内容或配对格式不符")) from exc
        return result

    def create(self, key: str) -> Backup:
        """
        同命令返回同一快照，不把运行中的数据库文件当作停机副本。
        """
        identity = uuid5(self.db.store_id, "backup/" + key).hex
        folder = self.root / identity
        with self.settings.lock:
            if folder.exists():
                return self.verify(identity)
            self.root.mkdir(exist_ok=True)
            if self.root.resolve() != self.root:
                raise Rejected(Problem("invalid", "备份根目录不可重定向"))
            with TemporaryDirectory(dir=self.root) as stage:
                copy = Path(stage) / "snapshot"
                copy.mkdir()
                with self.db.read() as source, closing(sqlite3.connect(copy / DATABASE_NAME)) as target:
                    source.backup(target)
                    shutil.copyfile(self.db.directory / CONFIG_NAME, copy / CONFIG_NAME)
                manifest = {
                    "backup_id": identity,
                    "store_id": str(self.db.store_id),
                    "format": BACKUP_FORMAT,
                    "sha256": {n: _digest(copy / n) for n in FILES},
                }
                (copy / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
                result = self._verify(copy, identity)
                copy.rename(folder)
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
        try:
            manifest_path = folder / "manifest.json"
            if folder.resolve() != folder or manifest_path.resolve() != manifest_path:
                raise ValueError
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            metadata = {"backup_id": folder.name, "store_id": str(self.db.store_id), "format": BACKUP_FORMAT}
            if (
                not isinstance(manifest, dict)
                or manifest.keys() != {*metadata, "sha256"}
                or any(manifest[key] != value for key, value in metadata.items())
                or not isinstance(manifest["sha256"], dict)
                or manifest["sha256"].keys() != set(FILES)
                or any(
                    not isinstance(v, str) or not re.fullmatch(r"[0-9a-f]{64}", v) for v in manifest["sha256"].values()
                )
            ):
                raise ValueError
            return BackupEntry(
                backup_id=folder.name, store_id=str(self.db.store_id), format=BACKUP_FORMAT, problem=None
            )
        except (ValueError, OSError):
            return BackupEntry(
                backup_id=folder.name,
                store_id=None,
                format=None,
                problem=Problem("format_mismatch", "备份清单无法读取或格式不符"),
            )

    def restore(self, identity: str, destination: str, key: str) -> Restored:
        """
        独占新的本机目录；在同一磁盘暂存、复验后发布，不改写既有文件。
        """
        target = Path(destination)
        if (
            not target.is_absolute()
            or target.resolve() != target
            or target.is_relative_to(self.db.directory)
            or self.db.directory.is_relative_to(target)
        ):
            raise Rejected(Problem("busy", "目标必须是独立绝对路径"))
        with self.settings.lock:
            backup = self.verify(identity)
            restore_id = uuid5(self.db.store_id, f"restore/{identity}/{key}").hex
            result = Restored(
                directory=str(target), backup_id=identity, store_id=backup.store_id, restore_id=restore_id
            )
            with self.db.read() as tx:
                prior = tx.execute(
                    "SELECT destination FROM wb_restore WHERE backup=? AND command=?", (identity, key)
                ).fetchone()
            if prior is not None:
                if prior != (str(target),):
                    raise Rejected(Problem("busy", "同一恢复命令不能更换目录"))
                return result
            with DataDirectory(target), TemporaryDirectory(dir=target.parent) as stage:
                hashes = {name: _digest(self.root / identity / name) for name in FILES}
                expected = json.dumps(hashes, sort_keys=True)
                occupied = any(target.iterdir())
                with self.db.write() as tx:
                    tx.execute(
                        "CREATE TABLE IF NOT EXISTS wb_restore_intent(id TEXT PRIMARY KEY, destination TEXT NOT NULL, hashes TEXT NOT NULL)"
                    )
                    intent = tx.execute(
                        "SELECT destination,hashes FROM wb_restore_intent WHERE id=?", (restore_id,)
                    ).fetchone()
                    if intent and intent != (str(target), expected):
                        raise Rejected(Problem("busy", "恢复意图已绑定其他目录或备份内容"))
                    if not intent:
                        if occupied:
                            raise Rejected(Problem("busy", "隔离恢复不覆盖非空目录"))
                        tx.execute("INSERT INTO wb_restore_intent VALUES (?,?,?)", (restore_id, str(target), expected))
                marker = "restore.id"
                if occupied:
                    if (
                        {p.name for p in target.iterdir()} != {*FILES, marker}
                        or any(not p.is_file() or p.resolve() != p for p in target.iterdir())
                        or (target / marker).read_bytes() != restore_id.encode("ascii")
                        or any(_digest(target / n) != h for n, h in hashes.items())
                    ):
                        raise Rejected(Problem("busy", "目录不是本恢复意图发布的完整副本，不覆盖"))
                else:
                    copy = Path(stage) / "verified"
                    copy.mkdir()
                    for name in (*FILES, "manifest.json"):
                        shutil.copyfile(self.root / identity / name, copy / name)
                    self._verify(copy, identity)
                    if any(_digest(copy / n) != h for n, h in hashes.items()):
                        raise Rejected(Problem("format_mismatch", "备份内容在恢复时改变"))
                    (copy / "manifest.json").unlink()
                    (copy / marker).write_text(restore_id, encoding="utf-8")
                    target.rmdir()
                    copy.rename(target)
                with self.db.write() as tx:
                    tx.execute("INSERT INTO wb_restore VALUES (?,?,?)", (identity, key, str(target)))
                    tx.execute("DELETE FROM wb_restore_intent WHERE id=?", (restore_id,))
            return result
