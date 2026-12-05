"""
启动时发现终端插件；加载失败隔离在终端功能，重连只使用当前会话，不重新加载代码。
"""

from dataclasses import asdict
from datetime import timedelta
from pathlib import Path

from app.terminal_api.loading import load_plugin, normalize_config
from app.terminal_api.plugin import TerminalPlugin
from app.terminal_api.session import ManagedSession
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
    插件目录和一个启用会话；源码和配置变更在重启时生效。
    """

    def __init__(
        self,
        settings: Settings,
        uow: UnitOfWork,
        clock: Clock,
        *,
        plugins: tuple[type[TerminalPlugin], ...] | None = None,
        directory: Path | None = None,
    ) -> None:
        self.settings, self.clock = settings, clock
        self.active = settings.terminal_configuration()
        self.plugins: dict[str, type[TerminalPlugin]] = {}
        self.views: list[TerminalPluginView] = []
        self.reason: str | None = None
        self.terminal = WorkbenchTerminal(uow, clock)
        if plugins is None:
            directory = directory if directory is not None else Path(__file__).resolve().parent.parent / "terminals"
            try:
                directories = (
                    sorted(path for path in directory.iterdir() if path.is_dir() and not path.name.startswith("."))
                    if directory.exists()
                    else []
                )
            except OSError:
                directories = []
                self.reason = "无法读取终端插件目录，请检查目录权限后重启"
            for path in directories:
                if path.name == "__pycache__":
                    continue
                try:
                    self._register(path.name, load_plugin(path))
                except Exception:  # noqa: BLE001 — 导入异常可能含配置与环境信息，只显示目录身份。
                    self.views.append(
                        TerminalPluginView(
                            plugin_id=path.name,
                            name=path.name,
                            version=None,
                            api_version=None,
                            available=False,
                            reason=f"terminals/{path.name}：加载失败、声明不完整或接口不兼容",
                            fields=(),
                        )
                    )
        else:
            for plugin in plugins:
                self._register(plugin.plugin_id, plugin)
        plugin = self.plugins.get(self.active.plugin_id)
        if plugin is None:
            self.reason = self.reason or "未找到或无法加载所选终端插件，请复制兼容源码到 terminals 后重启"
        else:
            try:
                values = normalize_config(plugin, self.active.values)
                self.terminal.session = ManagedSession(plugin(values, clock), clock)
            except Exception:  # noqa: BLE001 — 配置或工厂失败只禁用终端功能。
                self.reason = "终端插件配置不完整或会话创建失败，请检查设置后重启"

    def _register(self, identity: str, plugin: type[TerminalPlugin]) -> None:
        if identity in self.plugins:
            raise ValueError("插件身份重复")
        fields = tuple(TerminalField.model_validate(asdict(field)) for field in plugin.fields)
        self.plugins[identity] = plugin
        self.views.append(
            TerminalPluginView(
                plugin_id=identity,
                name=plugin.name,
                version=plugin.version,
                api_version=plugin.api_version,
                available=True,
                reason=None,
                fields=fields,
            )
        )

    def configure(self, configuration: TerminalConfiguration) -> TerminalView:
        """
        插件校验后保存配置；不热替换已加载的会话。
        """
        try:
            plugin = self.plugins[configuration.plugin_id]
            configuration = configuration.model_copy(update={"values": normalize_config(plugin, configuration.values)})
        except Exception as exc:
            raise Rejected(Problem("invalid", "终端配置无效，请按插件字段说明填写")) from exc
        self.settings.configure_terminal(configuration)
        return self.view()

    def connect(self) -> TerminalView:
        """
        连接已人工登录的终端并核验原账户，不发送委托。
        """
        self.require_active_configuration()
        self.terminal.invalidate_account()
        self.terminal.account(self.clock.now() + timedelta(seconds=5))
        return self.view()

    def require_active_configuration(self) -> None:
        """
        重连只使用当前会话；已保存的配置变化在重启后生效。
        """
        if self._restart_required(self.settings.terminal_configuration()):
            raise Rejected(Problem("blocked", "终端配置已改变，请重启工作台后连接"))

    def _restart_required(self, configuration: TerminalConfiguration) -> bool:
        if configuration.plugin_id != self.active.plugin_id:
            return True
        plugin = self.plugins.get(configuration.plugin_id)
        defaults = {field.key: field.default for field in plugin.fields if field.default is not None} if plugin else {}
        return defaults | configuration.values != defaults | self.active.values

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
        restart_required = self._restart_required(configuration)
        if restart_required:
            state, reason = "limited", "终端配置已保存，请重启工作台后连接"
        return TerminalView(
            configuration=configuration,
            plugins=tuple(self.views),
            state=state,
            reason=reason,
            checked_at=checked,
            restart_required=restart_required,
        )

    def status(self) -> ServiceStatus:
        """
        提供状态页上的通用终端服务状态。
        """
        view = self.view()
        return ServiceStatus(service="terminal", state=view.state, checked_at=view.checked_at, reason=view.reason)
