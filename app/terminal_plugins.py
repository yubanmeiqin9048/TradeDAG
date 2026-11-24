"""
启动时发现终端插件；加载失败隔离在终端功能，重连只使用当前会话，不重新加载代码。
"""

import importlib.metadata
from dataclasses import asdict
from datetime import timedelta
from typing import cast

from trading_terminal_api.plugin import API_VERSION, ENTRY_POINT_GROUP, TerminalPlugin

from contracts.common import Clock, Problem, Rejected
from contracts.runtime import UnitOfWork
from execution_rules.terminal import WorkbenchTerminal
from management.workbench_forms import (
    ServiceStatus,
    TerminalConfiguration,
    TerminalField,
    TerminalPluginView,
    TerminalView,
)
from storage.workbench_settings import Settings


class TerminalPlugins:
    """
    插件目录和一个启用会话；包安装和配置变更在重启时生效。
    """

    def __init__(
        self, settings: Settings, uow: UnitOfWork, clock: Clock, *, plugins: tuple[TerminalPlugin, ...] | None = None
    ) -> None:
        self.settings, self.clock = settings, clock
        self.active = settings.terminal_configuration()
        self.plugins: dict[str, TerminalPlugin] = {}
        self.views: list[TerminalPluginView] = []
        self.reason: str | None = None
        self.terminal = WorkbenchTerminal(uow, clock)
        if plugins is None:
            try:
                entries = tuple(importlib.metadata.entry_points(group=ENTRY_POINT_GROUP))
            except Exception:  # noqa: BLE001 — 安装元数据损坏不阻止工作台启动。
                entries = ()
                self.reason = "无法读取已安装终端插件，请检查安装后重启"
            names = [entry.name for entry in entries]
            for entry in entries:
                try:
                    if names.count(entry.name) != 1:
                        raise ValueError("插件身份重复")
                    self._register(entry.name, cast(TerminalPlugin, entry.load()))
                except Exception:  # noqa: BLE001 — 不回显第三方导入异常中的环境和配置。
                    self.views.append(
                        TerminalPluginView(
                            plugin_id=entry.name,
                            name=entry.name,
                            available=False,
                            reason="插件加载失败、身份重复或接口不兼容",
                            fields=(),
                        )
                    )
        else:
            for plugin in plugins:
                self._register(plugin.plugin_id, plugin)
        plugin = self.plugins.get(self.active.plugin_id)
        if plugin is None:
            self.reason = self.reason or "未安装或无法加载所选终端插件，请安装兼容版本后重启"
        else:
            try:
                self._validate(self.active)
                self.terminal.session = plugin.create(self.active.values, clock)
            except Exception:  # noqa: BLE001 — 配置或工厂失败只禁用终端功能。
                self.reason = "终端插件配置不完整或会话创建失败，请检查设置后重启"

    def _register(self, identity: str, plugin: TerminalPlugin) -> None:
        if plugin.api_version != API_VERSION or plugin.plugin_id != identity or identity in self.plugins:
            raise ValueError("插件身份或接口版本不兼容")
        fields = tuple(TerminalField.model_validate(asdict(field)) for field in plugin.fields)
        if len({field.key for field in fields}) != len(fields):
            raise ValueError("插件字段重复")
        self.plugins[identity] = plugin
        self.views.append(
            TerminalPluginView(plugin_id=identity, name=plugin.name, available=True, reason=None, fields=fields)
        )

    def _validate(self, configuration: TerminalConfiguration) -> None:
        plugin = self.plugins.get(configuration.plugin_id)
        if plugin is None:
            raise ValueError("插件不可用")
        fields = {field.key: field for field in plugin.fields}
        if configuration.values.keys() - fields.keys():
            raise ValueError("未知配置字段")
        for key, field in fields.items():
            value = configuration.values.get(key)
            if value is None:
                if field.required:
                    raise ValueError("缺必要配置")
                continue
            expected = bool if field.kind == "boolean" else int if field.kind == "integer" else str
            if type(value) is not expected or (field.kind == "choice" and value not in field.choices):
                raise ValueError("配置类型不符")
        plugin.validate(configuration.values)

    def configure(self, configuration: TerminalConfiguration, key: str) -> TerminalView:
        """
        插件校验后保存配置；不热替换已加载的会话。
        """
        try:
            self._validate(configuration)
        except Exception as exc:
            raise Rejected(Problem("invalid", "终端配置无效，请按插件字段说明填写")) from exc
        receipt = self.settings.configure_terminal(configuration, key)
        return self.view().model_copy(update={"configuration": receipt})

    def connect(self) -> TerminalView:
        """
        连接已人工登录的终端并核验原账户，不发送委托。
        """
        if self.active != self.settings.terminal_configuration():
            raise Rejected(Problem("blocked", "终端配置已改变，请重启工作台后连接"))
        self.terminal.account(self.clock.now() + timedelta(seconds=5))
        return self.view()

    def view(self) -> TerminalView:
        """
        返回配置、发现结果和最近核验状态，不把配置存在解释成连通。
        """
        state, checked, reason = "unknown", None, self.reason or "请人工启动并登录终端，再点击连接"
        if self.terminal.session is None:
            state = "limited"
        elif self.terminal.observation:
            checked, ok = self.terminal.observation
            state = "available" if ok else "failed"
            reason = None if ok else "终端读取或原账户核验失败，请检查人工登录状态"
        configuration = self.settings.terminal_configuration()
        if configuration != self.active:
            state, reason = "limited", "终端配置已保存，请重启工作台后连接"
        return TerminalView(
            configuration=configuration,
            plugins=tuple(self.views),
            state=state,
            reason=reason,
            checked_at=checked,
            restart_required=configuration != self.active,
        )

    def status(self) -> ServiceStatus:
        """
        提供状态页上的通用终端服务状态。
        """
        view = self.view()
        return ServiceStatus(service="terminal", state=view.state, checked_at=view.checked_at, reason=view.reason)
