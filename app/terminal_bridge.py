"""
终端运行态与重连桥接层：把通用 `PluginManager` 的终端会话与 `WorkbenchTerminal` 接入运行态管理接口。
"""

from app.plugin_api import Problem, Rejected
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID, TerminalSession
from app.plugins import PluginManager
from execution_rules.terminal import WorkbenchTerminal
from management.workbench_forms import ServiceStatus, TerminalRuntimeView


class TerminalBridge:
    """
    将通用插件管理器中的 `terminal` 单选能力映射为终端运行态视图与重连前置检查；配置与选用均由通用插件接口承担。
    """

    def __init__(self, manager: PluginManager, terminal: WorkbenchTerminal) -> None:
        self.manager = manager
        self.terminal = terminal
        session = manager.single_capability(TERMINAL_CAPABILITY_ID)
        if session is not None:
            self.terminal.session = session

    def attach(self, session: TerminalSession | None) -> None:
        """
        显式绑定或清空当前终端会话。
        """
        self.terminal.session = session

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
            return "未选择终端插件，请在插件页面选择兼容终端插件并重启"
        record = self.manager.record(active)
        if record is None:
            return "未找到所选终端插件，请确认源码目录存在后重启"
        cap = record.capabilities.get(TERMINAL_CAPABILITY_ID)
        if cap is not None and cap.reason:
            return cap.reason
        if record.reason:
            return record.reason
        return "终端插件当前不可用，请检查插件页面后重启"

    def view(self) -> TerminalRuntimeView:
        """
        返回当前启动生效终端插件的运行会话状态与核验结果，不暴露配置值与插件列表。
        """
        active = self.manager.active_selection(TERMINAL_CAPABILITY_ID)
        plugin_id = active if isinstance(active, str) else None
        record = self.manager.record(plugin_id) if plugin_id is not None else None
        plugin_name = record.name if record is not None else None
        plugin_version = record.version if record is not None else None
        session_ready = self.terminal.session is not None

        state, checked, reason = "unknown", None, "请人工启动并登录终端，再点击连接"
        if not session_ready:
            state = "limited"
            reason = self._limited_reason()
        elif self.terminal.observation:
            checked, ok = self.terminal.observation
            state = "available" if ok else "failed"
            reason = None if ok else "终端读取或原账户核验失败，请检查人工登录状态"
        restart_required = self.manager.capability_restart_required(TERMINAL_CAPABILITY_ID)
        if restart_required:
            state, reason = "limited", "终端配置已保存，请重启工作台后连接"
        return TerminalRuntimeView(
            plugin_id=plugin_id,
            plugin_name=plugin_name,
            plugin_version=plugin_version,
            session_ready=session_ready,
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
