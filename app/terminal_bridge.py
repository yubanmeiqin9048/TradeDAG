"""
终端视图与重连桥接层：把通用 `PluginManager` 的终端能力状态与 `WorkbenchTerminal` 接入现有管理接口。
"""

from dataclasses import asdict

from app.plugin_api import Problem, Rejected
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID, TerminalSession
from app.plugins import PluginManager
from execution_rules.terminal import WorkbenchTerminal
from management.workbench_forms import (
    ServiceStatus,
    TerminalConfiguration,
    TerminalField,
    TerminalPluginView,
    TerminalView,
)
from storage.workbench_settings import Settings


class TerminalBridge:
    """
    将通用插件管理器中的 `terminal` 单选能力映射为当前终端管理视图、保存配置与重连检查。
    """

    def __init__(self, manager: PluginManager, terminal: WorkbenchTerminal, settings: Settings) -> None:
        self.manager = manager
        self.terminal = terminal
        self.settings = settings
        session = manager.single_capability(TERMINAL_CAPABILITY_ID)
        if session is not None:
            self.terminal.session = session

    def attach(self, session: TerminalSession | None) -> None:
        """
        显式绑定或清空当前终端会话。
        """
        self.terminal.session = session

    def configure(self, configuration: TerminalConfiguration) -> TerminalView:
        """
        经插件校验后原子保存终端能力选择与对应插件配置；不热替换当前会话。

        :param configuration: 终端插件选择与配置值。
        :return: 更新后的终端管理视图。
        :raises Rejected: 插件不存在、未提供兼容终端能力或配置校验失败时抛出。
        """
        record = self.manager.record(configuration.plugin_id)
        cap = record.capabilities.get(TERMINAL_CAPABILITY_ID) if record is not None else None
        if (
            record is None
            or record.state in ("load_failed", "incompatible", "not_found")
            or cap is None
            or cap.state == "incompatible"
        ):
            raise Rejected(Problem("invalid", "所选插件不存在或未提供兼容的终端接入能力"))
        normalized = self.manager.save_plugin_config(configuration.plugin_id, configuration.values)
        self.settings.save_plugin_and_single_selection(TERMINAL_CAPABILITY_ID, configuration.plugin_id, normalized)
        return self.view()

    def require_active_configuration(self) -> None:
        """
        重连仅使用当前启动会话；配置或插件选择已变更时要求先重启工作台。
        """
        if self.manager.capability_restart_required(TERMINAL_CAPABILITY_ID):
            raise Rejected(Problem("blocked", "终端配置已改变，请重启工作台后连接"))

    def _limited_reason(self) -> str:
        if self.manager.directory_error:
            return self.manager.directory_error
        active = self.manager.active_selection(TERMINAL_CAPABILITY_ID)
        if not isinstance(active, str):
            return "未选择终端插件，请在设置中选择兼容终端插件并重启"
        record = self.manager.record(active)
        if record is None:
            return "未找到所选终端插件，请确认源码目录存在后重启"
        cap = record.capabilities.get(TERMINAL_CAPABILITY_ID)
        if cap is not None and cap.reason:
            return cap.reason
        if record.reason:
            return record.reason
        return "终端插件当前不可用，请检查设置后重启"

    def _plugin_views(self) -> tuple[TerminalPluginView, ...]:
        views: list[TerminalPluginView] = []
        for record in self.manager.records():
            if record.state == "not_found":
                continue
            cap = record.capabilities.get(TERMINAL_CAPABILITY_ID)
            if record.state == "load_failed":
                views.append(
                    TerminalPluginView(
                        plugin_id=record.plugin_id,
                        name=record.name,
                        version=None,
                        api_version=None,
                        available=False,
                        reason=record.reason,
                        fields=(),
                    )
                )
                continue
            if cap is None:
                continue
            compatible = record.state != "incompatible" and cap.state != "incompatible"
            fields = tuple(TerminalField.model_validate(asdict(field)) for field in record.fields) if compatible else ()
            views.append(
                TerminalPluginView(
                    plugin_id=record.plugin_id,
                    name=record.name,
                    version=record.version,
                    api_version=cap.declared_version,
                    available=compatible,
                    reason=None if compatible else (cap.reason or record.reason),
                    fields=fields,
                )
            )
        return tuple(views)

    def view(self) -> TerminalView:
        """
        返回已保存的终端插件配置、发现结果及当前运行会话状态。
        """
        selected = self.settings.single_selection(TERMINAL_CAPABILITY_ID)
        if selected is None:
            configuration = TerminalConfiguration(plugin_id="", values={})
        else:
            record = self.manager.record(selected)
            if record is not None and record.fields:
                public_values, _ = self.manager.plugin_config_view(selected)
                configuration = TerminalConfiguration(plugin_id=selected, values=public_values)
            else:
                configuration = TerminalConfiguration(plugin_id=selected, values=self.settings.plugin_config(selected))

        state, checked, reason = "unknown", None, "请人工启动并登录终端，再点击连接"
        if self.terminal.session is None:
            state = "limited"
            reason = self._limited_reason()
        elif self.terminal.observation:
            checked, ok = self.terminal.observation
            state = "available" if ok else "failed"
            reason = None if ok else "终端读取或原账户核验失败，请检查人工登录状态"
        restart_required = self.manager.capability_restart_required(TERMINAL_CAPABILITY_ID)
        if restart_required:
            state, reason = "limited", "终端配置已保存，请重启工作台后连接"
        return TerminalView(
            configuration=configuration,
            plugins=self._plugin_views(),
            state=state,
            reason=reason,
            checked_at=checked,
            restart_required=restart_required,
        )

    def status(self) -> ServiceStatus:
        """
        提供状态栏中的终端服务状态。
        """
        view = self.view()
        return ServiceStatus(service="terminal", state=view.state, checked_at=view.checked_at, reason=view.reason)
