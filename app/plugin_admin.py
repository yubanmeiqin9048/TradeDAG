"""
通用插件管理接口：提供插件配置、能力选择和状态视图。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from app.plugin_store import LocalInstallPreview, PendingPluginUpgrade, UpgradeNotice
from app.plugins import CapabilitySpec, PluginManager, PluginOperationOutcome, PluginRecord
from contracts.common import Problem, Rejected
from contracts.workbench import (
    CapabilitySummaryView,
    MultipleCapabilitySelection,
    PendingPluginUpgradeView,
    PluginCapabilityView,
    PluginConfigFieldView,
    PluginConfigView,
    PluginInstallCapabilityView,
    PluginInstallPreview,
    PluginInstallRequest,
    PluginOperationResult,
    PluginsOverview,
    PluginUninstallResult,
    PluginUpgradeNoticeView,
    PluginView,
    RestartRequestResult,
    SingleCapabilitySelection,
    TerminalCheckView,
    TerminalSessionStatus,
)


@dataclass(frozen=True)
class _CapabilityCopy:
    unselected: str
    unknown: str
    failed: str


_CAPABILITY_COPY: dict[str, _CapabilityCopy] = {
    TERMINAL_CAPABILITY_ID: _CapabilityCopy(
        unselected="未选择终端插件，请在插件页面选择兼容终端插件",
        unknown="请确认终端已就绪，再点击连接",
        failed="终端读取或原账户核验失败，请检查终端状态",
    ),
}


def _copy_for(spec: CapabilitySpec[Any]) -> _CapabilityCopy:
    override = _CAPABILITY_COPY.get(spec.capability_id)
    if override is not None:
        return override
    return _CapabilityCopy(
        unselected=f"未选择{spec.name}插件，请在插件页面选择兼容插件",
        unknown="插件已启动，尚无可验证的外部读取证据",
        failed="插件已启动，但最近外部读取失败",
    )


def _selection_tuple(value: str | None | tuple[str, ...]) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    return value


class PluginAdmin:
    """
    面向管理路由的通用插件管理服务，封装插件总览、配置读写、敏感项清空、能力选择与能力状态汇总。
    """

    def __init__(
        self,
        manager: PluginManager,
        capability_observation: Callable[[str], tuple[datetime, bool] | None],
        *,
        terminal_status: Callable[[], TerminalSessionStatus] | None = None,
    ) -> None:
        self.manager = manager
        self._capability_observation = capability_observation
        self._terminal_status = terminal_status

    def _plugin_view(self, record: PluginRecord) -> PluginView:
        registered_order = [spec.capability_id for spec in self.manager.capabilities.all()]
        extra = sorted(cap_id for cap_id in record.capabilities if cap_id not in registered_order)
        ordered_ids = [cap_id for cap_id in registered_order if cap_id in record.capabilities] + extra
        caps = tuple(
            PluginCapabilityView(
                capability_id=status.capability_id,
                declared_version=status.declared_version,
                state=status.state,
                selected=status.selected,
                reason=status.reason,
            )
            for cap_id in ordered_ids
            for status in (record.capabilities[cap_id],)
        )
        entry = self.manager.store_entry(record.plugin_id)
        dev_mode = self.manager.developer_mode()
        source_kind: Literal["local", "zip", "git", "dev_source", "directory", "memory"]
        if entry is not None:
            source_kind = entry.source_kind
        elif self.manager.store is None:
            source_kind = "memory"
        else:
            source_kind = "directory"
        source_location: str | None = None
        if source_kind == "git" and entry is not None:
            source_location = entry.source_location
        elif dev_mode:
            if entry is not None and entry.source_location:
                source_location = entry.source_location
            elif self.manager.store is not None:
                located = self.manager.store.plugin_directory(record.plugin_id)
                source_location = str(located) if located is not None else None
        checked_at = (
            datetime.fromisoformat(entry.update_checked_at) if entry is not None and entry.update_checked_at else None
        )
        is_managed = source_kind in ("local", "zip", "git")
        can_reload = dev_mode and self.manager.store is not None and record.state != "not_found"
        return PluginView(
            plugin_id=record.plugin_id,
            name=record.name,
            version=record.version,
            framework_version=record.framework_version,
            requires_python=record.requires_python,
            state=record.state,
            reason=record.reason,
            dependencies=record.dependencies,
            configurable=self.manager.is_configurable(record.plugin_id),
            capabilities=caps,
            source_kind=source_kind,
            source_location=source_location,
            source_ref=entry.source_ref if entry is not None else None,
            installed_commit=entry.installed_commit if entry is not None else None,
            previous_version=entry.previous_version if entry is not None else None,
            can_rollback=self.manager.has_rollback(record.plugin_id),
            latest_version=entry.latest_version if entry is not None else None,
            latest_tag=entry.latest_tag if entry is not None else None,
            update_checked_at=checked_at,
            can_reload=can_reload,
            reload_epoch=self.manager.reload_epoch(record.plugin_id),
            is_managed=is_managed,
        )

    def _pending_view(self, item: PendingPluginUpgrade) -> PendingPluginUpgradeView:
        return PendingPluginUpgradeView(
            plugin_id=item.plugin_id,
            operation=item.operation,
            version=item.version,
            source_kind=item.source_kind,
            packages=item.packages,
            created_at=datetime.fromisoformat(item.created_at),
        )

    def _notice_view(self, item: UpgradeNotice) -> PluginUpgradeNoticeView:
        return PluginUpgradeNoticeView(
            plugin_id=item.plugin_id,
            version=item.version,
            message=item.message,
            created_at=datetime.fromisoformat(item.created_at),
        )

    def _preview_view(self, preview: LocalInstallPreview) -> PluginInstallPreview:
        return PluginInstallPreview(
            plugin_id=preview.plugin_id,
            name=preview.name,
            version=preview.version,
            framework_version=preview.framework_version,
            requires_python=preview.requires_python,
            capabilities=tuple(
                PluginInstallCapabilityView(
                    capability_id=cap.capability_id,
                    declared_version=cap.declared_version,
                    state=cap.state,
                    reason=cap.reason,
                )
                for cap in preview.capabilities
            ),
            dependencies=preview.dependencies,
            compatible=preview.compatible,
            already_installed=preview.already_installed,
            installed_version=preview.installed_version,
            can_install=preview.can_install,
            reason=preview.reason,
            source_kind=preview.source_kind,
            dependency_conflicts=preview.dependency_conflicts,
            dependencies_to_install=preview.dependencies_to_install,
            restart_packages=preview.restart_packages,
        )

    def _outcome_view(self, outcome: PluginOperationOutcome) -> PluginOperationResult:
        return PluginOperationResult(
            status=outcome.status,
            plugin=self._plugin_view(outcome.plugin) if outcome.plugin is not None else None,
            pending_upgrade=(
                self._pending_view(outcome.pending_upgrade) if outcome.pending_upgrade is not None else None
            ),
            installed_dependencies=outcome.installed_dependencies,
            message=outcome.message,
        )

    def _capability_summary(self, spec: CapabilitySpec[Any]) -> CapabilitySummaryView:
        active = _selection_tuple(self.manager.active_selection(spec.capability_id))
        configured = _selection_tuple(self.manager.configured_selection(spec.capability_id))
        copy = _copy_for(spec)

        plugin_state: Literal["unselected", "unavailable", "partial", "available"]
        plugin_reason: str | None = None
        if self.manager.directory_error:
            plugin_state = "unavailable"
            plugin_reason = self.manager.directory_error
        elif not active:
            plugin_state = "unselected"
            plugin_reason = copy.unselected
        else:
            available_count = 0
            failed_reasons: list[str] = []
            for plugin_id in active:
                record = self.manager.record(plugin_id)
                cap = record.capabilities.get(spec.capability_id) if record is not None else None
                if record is not None and record.state == "available" and cap is not None and cap.state == "available":
                    available_count += 1
                else:
                    failed_reasons.append(
                        (cap.reason if cap is not None and cap.reason else None)
                        or (record.reason if record is not None and record.reason else None)
                        or f"{spec.name}插件当前不可用，请检查插件配置与状态"
                    )
            if available_count == len(active):
                plugin_state = "available"
            elif available_count > 0:
                plugin_state = "partial"
                plugin_reason = f"部分已选用{spec.name}插件不可用，请检查插件状态"
            else:
                plugin_state = "unavailable"
                plugin_reason = failed_reasons[0]

        evidence = self._capability_observation(spec.capability_id)
        checked_at = evidence[0] if evidence is not None else None
        terminal_session: TerminalSessionStatus | None = None
        if spec.capability_id == TERMINAL_CAPABILITY_ID and self._terminal_status is not None:
            if plugin_state == "unselected":
                terminal_session = TerminalSessionStatus(
                    connection_state="unselected",
                    login=TerminalCheckView(state="unverified", reason="尚未选用终端插件"),
                    identity=TerminalCheckView(state="unverified", reason="尚未选用终端插件，无法核验账户"),
                    reconciliation=TerminalCheckView(
                        state="unverified", reason="未选用终端插件，已阻止新委托且未将账户视为空"
                    ),
                    orders_blocked=True,
                    checked_at=None,
                    recovery_action="select_plugin",
                    recovery_hint=copy.unselected,
                )
            elif plugin_state == "unavailable":
                terminal_session = TerminalSessionStatus(
                    connection_state="unavailable",
                    login=TerminalCheckView(state="unverified", reason=plugin_reason or "终端插件不可用"),
                    identity=TerminalCheckView(state="unverified", reason="终端插件不可用，尚未核验账户"),
                    reconciliation=TerminalCheckView(
                        state="unverified", reason="终端插件不可用，已阻止新委托且未将账户视为空"
                    ),
                    orders_blocked=True,
                    checked_at=None,
                    recovery_action="configure_plugin",
                    recovery_hint=plugin_reason or "请检查终端插件配置与状态",
                )
            else:
                terminal_session = self._terminal_status()

        service_state: Literal["available", "limited", "failed", "unknown"]
        reason: str | None
        if plugin_state in ("unselected", "unavailable"):
            service_state = "limited"
            checked_at = None
            reason = plugin_reason
        elif terminal_session is not None:
            checked_at = terminal_session.checked_at
            if terminal_session.connection_state == "connected" and not terminal_session.orders_blocked:
                service_state = "available"
                reason = None
            elif terminal_session.connection_state == "reconnecting":
                service_state = "unknown"
                reason = "终端已切换，正在自动重连并重新核验账户"
            elif terminal_session.connection_state == "offline":
                if terminal_session.login.state == "failed":
                    service_state = "failed"
                    reason = terminal_session.login.reason or copy.failed
                else:
                    service_state = "unknown"
                    reason = terminal_session.recovery_hint or copy.unknown
            elif terminal_session.identity.state == "failed":
                service_state = "failed"
                reason = terminal_session.identity.reason or copy.failed
            else:
                service_state = "limited"
                reason = terminal_session.reconciliation.reason or terminal_session.recovery_hint or copy.failed
        elif plugin_state == "partial":
            if evidence is not None and not evidence[1]:
                service_state = "failed"
                reason = f"部分{spec.name}插件不可用且最近外部读取失败"
            else:
                service_state = "limited"
                reason = plugin_reason
        elif evidence is None:
            service_state = "unknown"
            reason = copy.unknown
        elif evidence[1]:
            service_state = "available"
            reason = None
        else:
            service_state = "failed"
            reason = copy.failed

        return CapabilitySummaryView(
            capability_id=spec.capability_id,
            name=spec.name,
            api_version=spec.api_version,
            selection=spec.selection,
            active_selection=active,
            configured_selection=configured,
            plugin_state=plugin_state,
            service_state=service_state,
            checked_at=checked_at,
            reason=reason,
            terminal_session=terminal_session,
        )

    def overview(self) -> PluginsOverview:
        """
        返回全部已发现或已选用插件、能力汇总、开发者模式状态及待重启升级列表。
        """
        plugins = tuple(self._plugin_view(record) for record in self.manager.records())
        capabilities = tuple(self._capability_summary(spec) for spec in self.manager.capabilities.all())
        pending = tuple(self._pending_view(item) for item in self.manager.pending_upgrades())
        notices = tuple(self._notice_view(item) for item in self.manager.upgrade_notices())
        return PluginsOverview(
            plugins=plugins,
            capabilities=capabilities,
            directory_error=self.manager.directory_error,
            developer_mode=self.manager.developer_mode(),
            pending_upgrades=pending,
            upgrade_notices=notices,
        )

    def capability_summary(self, capability_id: str) -> CapabilitySummaryView | None:
        """
        返回指定能力的选择、插件启动状态和外部读取状态；能力未注册时返回 None。
        """
        spec = self.manager.capabilities.get(capability_id)
        return self._capability_summary(spec) if spec is not None else None

    def config_view(self, plugin_id: str) -> PluginConfigView:
        """
        读取插件的配置字段和非敏感字段的当前值。敏感字段只显示是否已设置，不返回密文。

        :param plugin_id: 插件唯一标识。
        :return: 插件配置视图。
        :raises Rejected: 插件不存在返回 not_found；插件加载失败或框架不兼容返回 invalid。
        """
        record = self.manager.record(plugin_id)
        if record is None or record.state == "not_found":
            raise Rejected(Problem("not_found", "未找到指定插件"))
        if not self.manager.is_configurable(plugin_id):
            raise Rejected(Problem("invalid", "插件加载失败或框架版本不兼容，无法读取配置"))
        public_values, secret_configured = self.manager.plugin_config_view(plugin_id)
        fields = tuple(PluginConfigFieldView.model_validate(asdict(field)) for field in record.fields)
        return PluginConfigView(
            plugin_id=record.plugin_id,
            name=record.name,
            fields=fields,
            values=public_values,
            secrets=secret_configured,
        )

    def save_config(self, plugin_id: str, values: Mapping[str, Any]) -> PluginConfigView:
        """
        立即校验、保存并切换插件配置，返回不含密文的最新配置视图。
        """
        self.manager.save_plugin_config(plugin_id, values)
        return self.config_view(plugin_id)

    def clear_secret(self, plugin_id: str, field_key: str) -> PluginConfigView:
        """
        显式清空指定插件的一个敏感项字段并立即撤销旧实例使用权限，返回更新后的配置视图。
        """
        self.manager.clear_plugin_secret(plugin_id, field_key)
        return self.config_view(plugin_id)

    def preview_local_install(self, directory: str) -> PluginInstallPreview:
        """
        核验本地源码目录的 `plugin.toml` 清单、兼容性与重复安装状态；不复制文件也不调用 `start()`。
        """
        if not directory.strip():
            raise Rejected(Problem("invalid", "插件源码目录不能为空"))
        return self._preview_view(self.manager.preview_local_install(Path(directory)))

    def install_local_plugin(self, directory: str) -> PluginView:
        """
        从本地源码目录安装插件到工作台共享存储；仅登记声明，不自动选用任何能力。
        """
        if not directory.strip():
            raise Rejected(Problem("invalid", "插件源码目录不能为空"))
        record = self.manager.install_local_plugin(Path(directory))
        return self._plugin_view(record)

    def preview_install(
        self, request: PluginInstallRequest, *, upgrade_target: str | None = None
    ) -> PluginInstallPreview:
        """
        统一预览本地目录、ZIP 或 Git 安装包的清单、兼容性、依赖冲突与重复安装状态。
        """
        preview = self.manager.preview_install_source(
            request.source_kind,
            directory=request.directory,
            filename=request.filename,
            content_base64=request.content_base64,
            repo_url=request.repo_url,
            ref=request.ref,
            upgrade_target=upgrade_target,
        )
        return self._preview_view(preview)

    def install_plugin(self, request: PluginInstallRequest) -> PluginOperationResult:
        """
        统一从本地目录、ZIP 或 Git 首次安装插件；不自动选用任何能力。
        """
        outcome = self.manager.install_from_source(
            request.source_kind,
            directory=request.directory,
            filename=request.filename,
            content_base64=request.content_base64,
            repo_url=request.repo_url,
            ref=request.ref,
        )
        return self._outcome_view(outcome)

    def upgrade_plugin(self, plugin_id: str, request: PluginInstallRequest) -> PluginOperationResult:
        """
        统一从本地目录、ZIP 或 Git 升级同 `plugin_id` 插件；失败自动恢复原版本。
        """
        outcome = self.manager.upgrade_plugin(
            plugin_id,
            request.source_kind,
            directory=request.directory,
            filename=request.filename,
            content_base64=request.content_base64,
            repo_url=request.repo_url,
            ref=request.ref,
        )
        return self._outcome_view(outcome)

    def rollback_plugin(self, plugin_id: str) -> PluginOperationResult:
        """
        手动回退指定插件至上一可用版本，保留当前有效凭据且不恢复已删除敏感项。
        """
        return self._outcome_view(self.manager.rollback_plugin(plugin_id))

    def uninstall_plugin(self, plugin_id: str, *, delete_config: bool = False) -> PluginUninstallResult:
        """
        卸载指定插件；默认保留配置与工作流引用，允许显式删除当前数据目录配置。
        """
        config_deleted, deactivated, files_deleted = self.manager.uninstall_plugin(
            plugin_id, delete_config=delete_config
        )
        note = "已同时删除当前数据目录配置" if config_deleted else "已保留当前数据目录配置"
        if not files_deleted:
            note += "，已保留原源码目录或独立版本库"
        return PluginUninstallResult(
            plugin_id=plugin_id,
            config_deleted=config_deleted,
            files_deleted=files_deleted,
            deactivated_capabilities=deactivated,
            message=f"已卸载插件 {plugin_id}，{note}；工作流引用已保留",
        )

    def check_updates(self) -> PluginsOverview:
        """
        检查全部 Git 来源插件的新版本标签并返回刷新后的插件总览。
        """
        self.manager.check_git_updates()
        return self.overview()

    def set_developer_mode(self, enabled: bool) -> PluginsOverview:
        """
        开启或关闭工作台级开发者模式开关并返回刷新后的插件总览。
        """
        self.manager.set_developer_mode(enabled)
        return self.overview()

    def load_developer_source(self, directory: str) -> PluginView:
        """
        开发者模式下直接登记本地源码目录，不复制原工作树。
        """
        if not directory.strip():
            raise Rejected(Problem("invalid", "插件源码目录不能为空"))
        return self._plugin_view(self.manager.load_developer_source(Path(directory)))

    def reload_plugin(self, plugin_id: str) -> PluginView:
        """
        开发者模式下手动重载指定插件的源码与资源，即使版本号相同也生效。
        """
        return self._plugin_view(self.manager.reload_plugin_sources(plugin_id))

    def request_restart(self) -> RestartRequestResult:
        """
        由用户发起工作台重启以应用待处理的共享依赖替换。
        """
        count = self.manager.request_restart()
        return RestartRequestResult(
            scheduled=True,
            pending_count=count,
            message="正在重启工作台并完成共享依赖更新，完成后将恢复原端口与数据目录",
        )

    def select_capability(
        self,
        capability_id: str,
        body: SingleCapabilitySelection | MultipleCapabilitySelection,
    ) -> CapabilitySummaryView:
        """
        按能力选择策略保存选用插件，并返回更新后的能力汇总视图。
        """
        spec = self.manager.capabilities.get(capability_id)
        if spec is None:
            raise Rejected(Problem("not_found", "未知的插件能力类型"))
        if spec.selection == "single":
            if not isinstance(body, SingleCapabilitySelection):
                raise Rejected(Problem("invalid", "单选能力须提交 plugin_id 字段"))
            if body.plugin_id is not None:
                if not body.plugin_id.strip():
                    raise Rejected(Problem("invalid", "插件标识不能为空"))
                if not self.manager.is_selectable(body.plugin_id, capability_id):
                    raise Rejected(Problem("invalid", "所选插件不存在或未提供兼容的该项能力"))
            self.manager.set_capability_selection(capability_id, body.plugin_id)
        else:
            if not isinstance(body, MultipleCapabilitySelection):
                raise Rejected(Problem("invalid", "多选能力须提交 plugin_ids 字段"))
            self.manager.set_capability_selection(capability_id, body.plugin_ids)
        return self._capability_summary(spec)
