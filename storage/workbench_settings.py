"""
本机连接配置与命令收据；凭据只写入配对配置，不进入业务库和管理视图。
"""

import hashlib
import json
import os
import re
from pathlib import Path
from threading import RLock
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from contracts.common import Problem, Rejected
from management.workbench_forms import ConnectionView, TerminalConfiguration
from storage.workbench import CONFIG_NAME, FormatError, WorkbenchDatabase

ConnectionId = Literal["gushi", "eltdx", "xiadan"]
DEFAULTS: dict[ConnectionId, str] = {"gushi": "https://www.gushi.in/quant_api/v1/", "eltdx": "", "xiadan": ""}


def _endpoint(kind: ConnectionId, value: str) -> bool:
    if not value or any(ord(c) < 32 for c in value) or any(c in value for c in "@?#"):
        return False
    if kind == "xiadan":
        return (
            Path(value).is_absolute() and not value.startswith(("\\\\", "//")) and Path(value).suffix.lower() == ".exe"
        )
    if " " in value:
        return False
    if kind == "eltdx":
        match = re.fullmatch(r"[a-zA-Z0-9.-]+:([0-9]{1,5})", value)
        return bool(match and 0 < int(match[1]) < 65536)
    try:
        url = urlsplit(value)
        return url.scheme == "https" and bool(url.hostname) and not url.username and "\\" not in value and url.port != 0
    except ValueError:
        return False


class Settings:
    """
    配置与备份共用进程锁，整份原子替换；新连接仅在下次启动统一装配。
    """

    def __init__(self, db: WorkbenchDatabase) -> None:
        self.path = db.directory / CONFIG_NAME
        self.lock = RLock()
        self.document: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        if self.document.keys() - {"format", "store_id", "connections", "commands", "terminal"}:
            raise FormatError("配置含不支持的字段")
        connections = self.document.setdefault("connections", {})
        if not isinstance(connections, dict) or connections.keys() - DEFAULTS.keys():
            raise FormatError("不支持的连接配置")
        for name, default in DEFAULTS.items():
            record = connections.setdefault(name, {"endpoint": default, "secret": ""})
            if (
                not isinstance(record, dict)
                or record.keys() != {"endpoint", "secret"}
                or not all(isinstance(v, str) for v in record.values())
                or (record["endpoint"] != default and not _endpoint(name, record["endpoint"]))
            ):
                raise FormatError("连接位置或凭据格式无效")
        self.document.setdefault("commands", {})
        if "terminal" not in self.document:
            old = connections["xiadan"]
            self.document["terminal"] = {
                "plugin_id": "xiadan",
                "values": {"path": old["endpoint"], "account_id": old["secret"]},
            }
        try:
            TerminalConfiguration.model_validate(self.document["terminal"])
        except ValueError as exc:
            raise FormatError("终端插件配置格式无效") from exc

    def terminal_configuration(self) -> TerminalConfiguration:
        """
        旧路径与核验账号仅转换为插件配置；不改写业务数据库。
        """
        with self.lock:
            return TerminalConfiguration.model_validate(self.document["terminal"])

    def configure_terminal(self, configuration: TerminalConfiguration, key: str) -> TerminalConfiguration:
        """
        原子保存已由插件校验的配置；同一命令不能改变内容。
        """
        with self.lock:
            scope = json.dumps(["terminal", key])
            value = configuration.model_dump()
            previous = self.document["commands"].get(scope)
            if previous is not None:
                if previous != value:
                    raise Rejected(Problem("busy", "同一命令身份对应不同终端配置"))
                return TerminalConfiguration.model_validate(previous)
            updated = json.loads(json.dumps(self.document))
            updated["terminal"] = value
            updated["commands"][scope] = value
            self._save(updated)
            return configuration

    def _save(self, updated: dict[str, Any]) -> None:
        tmp = self.path.with_name(f".{uuid4().hex}.tmp")
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(updated, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(self.path)
        self.document = updated

    def parameters(self, kind: ConnectionId) -> tuple[str, str]:
        """
        仅供宿主构造适配器时读取位置与凭据。
        """
        with self.lock:
            entry = self.document["connections"][kind]
            return entry["endpoint"], entry["secret"]

    def view(self, kind: ConnectionId) -> ConnectionView:
        """
        返回不含凭据的已保存设置。
        """
        endpoint, secret = self.parameters(kind)
        return ConnectionView(connection_id=kind, endpoint=endpoint, credential_configured=bool(secret))

    def update(
        self, kind: ConnectionId, field: Literal["endpoint", "secret"], value: str, key: str, action: str
    ) -> ConnectionView:
        """
        同操作重放返回原结果；命令收据不保存旧凭据。
        """
        if field == "endpoint" and not _endpoint(kind, value):
            raise Rejected(Problem("invalid", "连接位置不合法或含凭据"))
        with self.lock:
            scope = json.dumps([action, kind, key])
            commands = self.document["commands"]
            salt = commands[scope][0] if scope in commands else uuid4().hex
            digest = hashlib.pbkdf2_hmac("sha256", value.encode(), salt.encode(), 100000).hex()
            if scope in commands:
                if digest != commands[scope][1]:
                    raise Rejected(Problem("busy", "同一命令身份对应不同设置"))
                return ConnectionView.model_validate(commands[scope][2])
            updated = json.loads(json.dumps(self.document))
            entry = updated["connections"][kind]
            entry[field] = value
            if kind == "xiadan" and updated["terminal"]["plugin_id"] == "xiadan":
                updated["terminal"]["values"]["path" if field == "endpoint" else "account_id"] = value
            result = ConnectionView(
                connection_id=kind, endpoint=entry["endpoint"], credential_configured=bool(entry["secret"])
            )
            updated["commands"][scope] = [salt, digest, result.model_dump()]
            self._save(updated)
            return result
