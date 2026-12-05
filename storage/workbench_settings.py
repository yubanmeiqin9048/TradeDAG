"""
本机连接配置；凭据只写入配对配置，不进入业务库和管理视图。
"""

import json
import os
import re
from threading import RLock
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from contracts.common import Problem, Rejected
from management.workbench_forms import ConnectionView, TerminalConfiguration
from storage.workbench import CONFIG_NAME, FormatError, WorkbenchDatabase

ConnectionId = Literal["gushi", "eltdx"]
DEFAULTS: dict[ConnectionId, str] = {"gushi": "https://www.gushi.in/quant_api/v1/", "eltdx": ""}


def _endpoint(kind: ConnectionId, value: str) -> bool:
    if not value:
        return kind == "eltdx"
    if any(ord(c) < 32 for c in value) or any(c in value for c in "@?#"):
        return False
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
    配置文件只由初始化和本类写入，加载时只校验一次终端配置。
    """

    def __init__(self, db: WorkbenchDatabase) -> None:
        self.path = db.directory / CONFIG_NAME
        self.lock = RLock()
        self.document: dict[str, Any] = json.loads(self.path.read_text(encoding="utf-8"))
        connections = self.document.setdefault("connections", {})
        for name, default in DEFAULTS.items():
            connections.setdefault(name, {"endpoint": default, "secret": ""})
        try:
            self._terminal = TerminalConfiguration.model_validate(self.document["terminal"])
        except (KeyError, ValueError) as exc:
            raise FormatError("终端插件配置格式无效") from exc

    def terminal_configuration(self) -> TerminalConfiguration:
        """
        返回已保存的插件选择与配置；运行会话在重启后采用。
        """
        with self.lock:
            return self._terminal

    def configure_terminal(self, configuration: TerminalConfiguration) -> TerminalConfiguration:
        """
        原子保存已由插件校验的配置；重复保存相同内容结果不变。
        """
        with self.lock:
            updated = json.loads(json.dumps(self.document))
            updated["terminal"] = configuration.model_dump()
            self._save(updated)
            self._terminal = configuration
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

    def update(self, kind: ConnectionId, field: Literal["endpoint", "secret"], value: str) -> ConnectionView:
        """
        校验连接位置后原子覆盖写入；重复提交相同设置结果不变。
        """
        if field == "endpoint" and not _endpoint(kind, value):
            raise Rejected(Problem("invalid", "连接位置不合法或含凭据"))
        with self.lock:
            updated = json.loads(json.dumps(self.document))
            updated["connections"][kind][field] = value
            self._save(updated)
        return self.view(kind)
