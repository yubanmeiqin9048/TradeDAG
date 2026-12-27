from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, StrictBool, StrictInt, StrictStr
from tradedag_sdk.terminal import TERMINAL_CAPABILITY_ID

from tradedag.kernel.types import Form, Problem, Rejected

from .manager import CapabilitySpec, PluginManager, PluginOperationOutcome, PluginRecord
from .packages import LocalInstallPreview, PendingPluginUpgrade, UpgradeNotice


class TerminalCheckView(Form):
    """
    终端连接过程中的单项检查结果，分别表达人工登录、账户身份核验与完整账户核对状态。
    """

    state: Literal["verified", "failed", "unverified", "pending"] = Field(
        description="检查状态：已通过、失败、未核验或待执行"
    )
    reason: str | None = Field(default=None, description="脱敏后的检查说明；通过时为空")


class TerminalSessionStatus(Form):
    """
    终端会话的连接、人工登录、绑定账户核验与完整账户核对状态，供插件页与状态接口统一展示恢复路径。
    """

    connection_state: Literal["unselected", "unavailable", "offline", "reconnecting", "connected", "blocked"] = Field(
        description="终端连接状态：未选用、插件不可用、离线等待用户连接、自动重连中、已连接或身份/核对受阻"
    )
    login: TerminalCheckView = Field(description="终端运行与人工登录检查结果")
    identity: TerminalCheckView = Field(description="绑定账户与交易日的身份核验结果")
    reconciliation: TerminalCheckView = Field(description="完整账户核对（活动、资金、持仓、冻结）结果")
    orders_blocked: bool = Field(description="当前是否阻止提交新委托；完整核对通过前固定为 true")
    checked_at: datetime | None = Field(default=None, description="最近一次当前会话核对时间；尚未核对为空")
    recovery_action: (
        Literal["select_plugin", "configure_plugin", "check_login", "verify_account", "connect", "reconcile"] | None
    ) = Field(default=None, description="建议用户执行的下一步恢复操作；已连接且核对通过时为空")
    recovery_hint: str | None = Field(default=None, description="面向用户的下一步操作提示；正常时为空")


class PluginCapabilityView(Form):
    """
    单个插件某项声明或被选能力的兼容与启用状态。
    """

    capability_id: str = Field(description="能力类型标识")
    declared_version: int | None = Field(description="插件声明的能力接口主版本；加载失败或未声明时为空")
    state: Literal["discovered", "incompatible", "unselected", "unavailable", "available"] = Field(
        description="该插件此项能力的兼容与启用状态"
    )
    selected: bool = Field(description="本次启动时是否被该能力选中")
    reason: str | None = Field(description="脱敏后的不可用或不兼容说明")


class PluginView(Form):
    """
    通用插件目录中的单个已安装 Python 插件包快照；状态仅反映加载与启动结果，不代表外部服务可达。
    """

    plugin_id: str = Field(description="pyproject.toml [tool.tradedag] 声明的插件唯一标识")
    package_name: str | None = Field(default=None, description="Python 发行版包名（[project].name）")
    name: str = Field(description="插件展示名称")
    version: str | None = Field(description="pyproject.toml 声明的版本号；无法加载或未发现时为空")
    framework_version: int | None = Field(description="插件声明的通用框架主版本；无法加载或未发现时为空")
    requires_python: str | None = Field(
        default=None,
        description="pyproject.toml 声明的 Python 版本要求；无法解析或未发现时为空",
    )
    state: Literal[
        "discovered",
        "incompatible",
        "unselected",
        "load_failed",
        "pending_config",
        "invalid_config",
        "start_failed",
        "available",
        "close_failed",
        "not_found",
    ] = Field(description="插件加载与启动生命周期状态")
    reason: str | None = Field(description="脱敏后的状态或失败说明")
    dependencies: tuple[str, ...] = Field(description="插件声明的第三方依赖列表")
    configurable: bool = Field(description="当前插件是否允许查看与保存配置")
    capabilities: tuple[PluginCapabilityView, ...] = Field(description="插件声明或被选中的各项能力状态")
    source_kind: Literal["git", "zip", "local", "editable", "package", "memory"] = Field(
        default="package",
        description="插件包安装来源类型；editable 表示可编辑本地源码链接（pip install -e）",
    )
    source_location: str | None = Field(
        default=None,
        description="Git 脱敏仓库地址，或开启开发者模式/本地源码时展示的路径",
    )
    source_ref: str | None = Field(default=None, description="Git 分支或标签引用")
    installed_commit: str | None = Field(default=None, description="Git 安装时的完整提交 SHA")
    repository_url: str | None = Field(
        default=None,
        description="自动绑定的上游 Git 仓库地址（来自 Git 安装源或 pyproject.toml [project.urls].Repository）",
    )
    editable: bool = Field(default=False, description="是否为可编辑本地源码链接（卸载仅解除链接，不删原目录）")
    previous_version: str | None = Field(default=None, description="可回退的上一可用版本号")
    can_rollback: bool = Field(default=False, description="是否存在可手动回退的上一可用版本快照")
    latest_version: str | None = Field(default=None, description="自动检查到的更高可用版本号")
    latest_tag: str | None = Field(default=None, description="自动检查到的最新可用标签名")
    update_checked_at: datetime | None = Field(default=None, description="最近一次检查上游更新的时间")
    can_reload: bool = Field(default=False, description="当前开发者模式下是否允许手动重载源码及资源")
    reload_epoch: int = Field(default=0, description="当前运行代次的手动重载计数")
    is_managed: bool = Field(default=False, description="是否由工作台托管安装（非可编辑本地源码且非内存替身）")


class CapabilitySummaryView(Form):
    """
    宿主已注册能力的汇总状态与选择；区分插件自身启动状态与外部读取观测状态。
    """

    capability_id: str = Field(description="宿主注册的能力类型标识")
    name: str = Field(description="能力类型中文名")
    api_version: int = Field(description="宿主当前要求的能力接口主版本")
    selection: Literal["single", "multiple"] = Field(description="能力选择策略：单选或多选")
    active_selection: tuple[str, ...] = Field(description="当前生效的插件标识列表；单选未选时为空列表")
    configured_selection: tuple[str, ...] = Field(description="已持久化的插件标识列表；保存后立即切换生效")
    plugin_state: Literal["unselected", "unavailable", "partial", "available"] = Field(
        description="所选插件的加载与启动汇总状态"
    )
    service_state: Literal["available", "limited", "failed", "unknown"] = Field(
        description="结合插件状态与最近外部观测的综合可用状态"
    )
    checked_at: datetime | None = Field(description="最近外部读取或核验时刻；尚无观测时为空")
    reason: str | None = Field(description="脱敏后的能力可用性说明")
    terminal_session: TerminalSessionStatus | None = Field(
        default=None,
        description="终端接入能力的登录、身份核验与完整核对细分状态；非终端能力为空",
    )


class PendingPluginUpgradeView(Form):
    """
    因需要替换已加载的共享依赖而等待用户发起重启的插件安装或升级记录。
    """

    plugin_id: str = Field(description="目标插件标识")
    operation: Literal["install", "upgrade"] = Field(description="操作类型：首次安装或升级")
    version: str = Field(description="待应用的语义化版本号")
    source_kind: Literal["zip", "git"] = Field(description="安装包来源类型")
    packages: tuple[str, ...] = Field(description="需在重启期间更新的已加载共享依赖规范")
    created_at: datetime = Field(description="进入待重启队列的时间")


class PluginUpgradeNoticeView(Form):
    """
    重启更新依赖或启动核验失败时保留的脱敏恢复通知。
    """

    plugin_id: str = Field(description="相关插件标识")
    version: str | None = Field(default=None, description="相关目标版本号")
    message: str = Field(description="脱敏后的中文恢复说明")
    created_at: datetime = Field(description="通知记录时间")


class PluginsOverview(Form):
    """
    通用插件管理页的完整快照，包含全部插件、能力汇总、开发者模式与待重启升级列表。
    """

    plugins: tuple[PluginView, ...] = Field(description="已发现或已选用的全部插件状态列表")
    capabilities: tuple[CapabilitySummaryView, ...] = Field(description="宿主已注册能力的汇总状态与选择")
    directory_error: str | None = Field(default=None, description="读取插件目录失败时的脱敏提示；正常时为空")
    developer_mode: bool = Field(default=False, description="工作台级开发者模式开关状态")
    pending_upgrades: tuple[PendingPluginUpgradeView, ...] = Field(
        default=(),
        description="因替换已加载依赖而等待用户发起重启的升级列表",
    )
    upgrade_notices: tuple[PluginUpgradeNoticeView, ...] = Field(
        default=(),
        description="重启后依赖更新或自动回退产生的脱敏通知",
    )


class PluginConfigFieldView(Form):
    """
    插件声明的单个配置字段元数据；宿主据此渲染表单控件与必填提示。
    """

    key: str = Field(description="配置字段键名")
    label: str = Field(description="配置字段显示名称")
    kind: Literal["text", "path", "integer", "boolean", "choice", "secret"] = Field(description="配置控件类型")
    description: str = Field(description="配置字段填写说明")
    required: bool = Field(description="是否必填")
    choices: tuple[str, ...] = Field(description="可选项列表，仅用于 choice 类型")
    default: str | int | bool | None = Field(default=None, description="未填写时的默认值；secret 字段固定为空")


class PluginConfigView(Form):
    """
    同一插件的各项能力共用这份配置。敏感字段只显示是否已设置，不返回密文。
    """

    plugin_id: str = Field(description="插件唯一标识")
    name: str = Field(description="插件展示名称")
    fields: tuple[PluginConfigFieldView, ...] = Field(description="插件声明的全部配置字段元数据")
    values: dict[str, StrictStr | StrictInt | StrictBool] = Field(
        description="已保存的非敏感字段当前值，已补全声明的默认值；不含 secret 字段"
    )
    secrets: dict[str, bool] = Field(description="各 secret 字段是否已设置，不含密文")


class SingleCapabilitySelection(Form):
    """
    单选能力的插件选择提交体；传空值表示取消选用。
    """

    plugin_id: StrictStr | None = Field(description="选用的单个插件标识；空值表示不选用")


class MultipleCapabilitySelection(Form):
    """
    多选能力的插件选择提交体；传空列表表示不选用任何插件。
    """

    plugin_ids: list[StrictStr] = Field(description="选用的插件标识列表，按顺序去重保存")


class LocalPluginInstallRequest(Form):
    """
    开发者模式下预览或以可编辑方式链接本机插件源码目录的请求体。
    """

    directory: StrictStr = Field(min_length=1, description="本机插件源码目录路径")


class PluginInstallRequest(Form):
    """
    统一插件安装或升级请求体，支持 ZIP（Base64）与 Git 分支或标签两种来源。
    """

    source_kind: Literal["zip", "git"] = Field(description="安装包来源类型")
    filename: StrictStr | None = Field(default=None, description="source_kind 为 zip 时的原始文件名")
    content_base64: StrictStr | None = Field(default=None, description="source_kind 为 zip 时的 Base64 编码压缩包内容")
    repo_url: StrictStr | None = Field(default=None, description="source_kind 为 git 时的仓库地址")
    ref: StrictStr | None = Field(default=None, description="source_kind 为 git 时的分支或标签名称")


class DeveloperModeRequest(Form):
    """
    工作台级开发者模式开关请求体。
    """

    enabled: StrictBool = Field(description="是否开启开发者模式")


class PluginOperationResult(Form):
    """
    统一插件安装、升级或回退操作的结果视图。
    """

    status: Literal["installed", "upgraded", "rolled_back", "restart_required"] = Field(
        description="最终操作状态：已安装、已升级、已回退或待用户重启完成依赖替换"
    )
    plugin: PluginView | None = Field(default=None, description="已生效或已登记的插件视图；待重启时为空")
    pending_upgrade: PendingPluginUpgradeView | None = Field(
        default=None, description="待重启升级记录；仅 status 为 restart_required 时非空"
    )
    installed_dependencies: tuple[str, ...] = Field(default=(), description="本次自动补齐或更新的依赖规范")
    message: str = Field(description="面向用户的脱敏中文操作结果说明")


class PluginUninstallResult(Form):
    """
    插件卸载操作结果，明确是否删除配置以及停用的能力列表。
    """

    plugin_id: str = Field(description="已卸载的插件标识")
    config_deleted: bool = Field(description="是否已删除当前数据目录中的插件配置与凭据")
    files_deleted: bool = Field(description="是否删除了工作台托管的安装目录文件")
    deactivated_capabilities: tuple[str, ...] = Field(description="本次停用的能力标识列表")
    message: str = Field(description="脱敏后的中文卸载结果说明")


class RestartRequestResult(Form):
    """
    用户发起重启并完成待处理依赖升级的响应结果。
    """

    scheduled: bool = Field(description="是否已调度工作台退出并重启")
    pending_count: int = Field(description="待重启应用的升级项数量")
    message: str = Field(description="面向用户的中文重启提示")


class PluginInstallCapabilityView(Form):
    """
    安装前预览中单项声明能力的兼容性判断结果。
    """

    capability_id: str = Field(description="能力类型标识")
    declared_version: int = Field(description="插件声明的能力接口主版本")
    state: Literal["discovered", "incompatible"] = Field(description="与当前宿主的兼容性状态")
    reason: str | None = Field(description="脱敏后的不兼容说明")


class PluginInstallPreview(Form):
    """
    插件安装或升级前的静态清单、兼容性与依赖核验结果；不修改虚拟环境也不调用 start()。
    """

    plugin_id: str = Field(description="pyproject.toml 声明的插件唯一标识")
    package_name: str = Field(default="", description="Python 发行版包名（[project].name）")
    name: str = Field(description="插件展示名称")
    version: str = Field(description="pyproject.toml 声明的版本号")
    framework_version: int = Field(description="插件声明的框架主版本")
    requires_python: str = Field(description="pyproject.toml 声明的 Python 版本要求")
    capabilities: tuple[PluginInstallCapabilityView, ...] = Field(description="声明的能力及兼容性列表")
    dependencies: tuple[str, ...] = Field(description="声明的 PEP 508 依赖列表")
    compatible: bool = Field(description="框架、Python 与全部声明能力是否均兼容当前宿主")
    already_installed: bool = Field(description="当前环境是否已安装同 plugin_id 的插件包")
    installed_version: str | None = Field(description="已安装版本号；未安装或未知时为空")
    can_install: bool = Field(description="是否允许执行本次安装或升级（不含需重启冲突阻断）")
    reason: str | None = Field(description="脱敏后的不兼容、依赖冲突、需重启或重复安装升级指引")
    source_kind: Literal["zip", "git", "editable"] = Field(default="zip", description="安装包来源类型")
    dependency_conflicts: tuple[str, ...] = Field(default=(), description="联合依赖检查发现的冲突说明列表")
    dependencies_to_install: tuple[str, ...] = Field(default=(), description="安装时将自动补齐或升级的依赖")
    restart_packages: tuple[str, ...] = Field(default=(), description="因已加载而需用户重启后替换的依赖")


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


def _coerce_terminal_status(value: object) -> TerminalSessionStatus:
    if isinstance(value, TerminalSessionStatus):
        return value
    return TerminalSessionStatus.model_validate(value, from_attributes=True)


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
        pkg = self.manager.discovered_package(record.plugin_id)
        dev_mode = self.manager.developer_mode()
        source_kind: Literal["git", "zip", "local", "editable", "package", "memory"]
        if pkg is not None:
            source_kind = pkg.source_kind
        elif self.manager.store is None:
            source_kind = "memory"
        else:
            source_kind = "package"

        source_location: str | None = None
        if pkg is not None and (pkg.source_kind == "git" or dev_mode or pkg.editable):
            source_location = pkg.source_location

        update = pkg.update if pkg is not None else None
        checked_at = datetime.fromisoformat(update.checked_at) if update is not None and update.checked_at else None
        rollback = pkg.rollback if pkg is not None else None
        editable = pkg.editable if pkg is not None else False
        is_managed = pkg is not None and not editable
        can_reload = dev_mode and self.manager.store is not None and record.state != "not_found"
        return PluginView(
            plugin_id=record.plugin_id,
            package_name=pkg.package_name if pkg is not None else None,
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
            source_ref=pkg.source_ref if pkg is not None else None,
            installed_commit=pkg.installed_commit if pkg is not None else None,
            repository_url=pkg.repository_url if pkg is not None else None,
            editable=editable,
            previous_version=rollback.version if rollback is not None else None,
            can_rollback=self.manager.has_rollback(record.plugin_id),
            latest_version=update.latest_version if update is not None else None,
            latest_tag=update.latest_tag if update is not None else None,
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
            package_name=preview.package_name,
            name=preview.name,
            version=preview.version,
            framework_version=preview.framework_version,
            requires_python=preview.requires_python,
            capabilities=tuple(
                PluginInstallCapabilityView(
                    capability_id=cap_id,
                    declared_version=declared_ver,
                    state=cap_state,
                    reason=cap_reason,
                )
                for cap_id, declared_ver, cap_state, cap_reason in preview.capabilities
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
                terminal_session = _coerce_terminal_status(self._terminal_status())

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

    def preview_install(
        self, request: PluginInstallRequest, *, upgrade_target: str | None = None
    ) -> PluginInstallPreview:
        """
        统一预览 ZIP 或 Git 安装包的清单、兼容性、依赖冲突与重复安装状态。
        """
        preview = self.manager.preview_install_source(
            request.source_kind,
            filename=request.filename,
            content_base64=request.content_base64,
            repo_url=request.repo_url,
            ref=request.ref,
            upgrade_target=upgrade_target,
        )
        return self._preview_view(preview)

    def install_plugin(self, request: PluginInstallRequest) -> PluginOperationResult:
        """
        统一从 ZIP 或 Git 首次安装插件；不自动选用任何能力。
        """
        outcome = self.manager.install_from_source(
            request.source_kind,
            filename=request.filename,
            content_base64=request.content_base64,
            repo_url=request.repo_url,
            ref=request.ref,
        )
        return self._outcome_view(outcome)

    def upgrade_plugin(self, plugin_id: str, request: PluginInstallRequest) -> PluginOperationResult:
        """
        统一从 ZIP 或 Git 升级同 `plugin_id` 插件；失败自动恢复原版本。
        """
        outcome = self.manager.upgrade_plugin(
            plugin_id,
            request.source_kind,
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
            note += "，已解除虚拟环境链接并保留本地源码目录"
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

    def clear_notices(self) -> PluginsOverview:
        """
        清空重启依赖更新或自动回退产生的通知并返回刷新后的插件总览。
        """
        self.manager.clear_upgrade_notices()
        return self.overview()

    def set_developer_mode(self, enabled: bool) -> PluginsOverview:
        """
        开启或关闭工作台级开发者模式开关并返回刷新后的插件总览。
        """
        self.manager.set_developer_mode(enabled)
        return self.overview()

    def preview_developer_source(self, directory: str) -> PluginInstallPreview:
        """
        开发者模式下预览本地源码目录的清单、兼容性与依赖冲突，不修改虚拟环境。
        """
        cleaned = directory.strip()
        if not cleaned:
            raise Rejected(Problem("invalid", "插件源码目录不能为空"))
        return self._preview_view(self.manager.preview_developer_source(Path(cleaned)))

    def load_developer_source(self, directory: str) -> PluginView:
        """
        开发者模式下以可编辑方式链接本地源码目录，不复制或修改原工作树。
        """
        cleaned = directory.strip()
        if not cleaned:
            raise Rejected(Problem("invalid", "插件源码目录不能为空"))
        return self._plugin_view(self.manager.load_developer_source(Path(cleaned)))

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


__all__ = [
    "CapabilitySummaryView",
    "DeveloperModeRequest",
    "LocalPluginInstallRequest",
    "MultipleCapabilitySelection",
    "PendingPluginUpgradeView",
    "PluginAdmin",
    "PluginCapabilityView",
    "PluginConfigFieldView",
    "PluginConfigView",
    "PluginInstallCapabilityView",
    "PluginInstallPreview",
    "PluginInstallRequest",
    "PluginOperationResult",
    "PluginUninstallResult",
    "PluginUpgradeNoticeView",
    "PluginView",
    "PluginsOverview",
    "RestartRequestResult",
    "SingleCapabilitySelection",
    "TerminalCheckView",
    "TerminalSessionStatus",
]
