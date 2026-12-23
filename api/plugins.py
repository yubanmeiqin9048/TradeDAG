"""
插件选择与配置接口。
"""

from fastapi import APIRouter, Query

from api.dependencies import AdminDep
from api.forms import PluginConfigUpdate
from contracts.workbench import (
    CapabilitySummaryView,
    DeveloperModeRequest,
    LocalPluginInstallRequest,
    MultipleCapabilitySelection,
    PluginConfigView,
    PluginInstallPreview,
    PluginInstallRequest,
    PluginOperationResult,
    PluginsOverview,
    PluginUninstallResult,
    PluginView,
    RestartRequestResult,
    SingleCapabilitySelection,
)

router = APIRouter(prefix="/api/workbench", tags=["P08"])


@router.get("/plugins", operation_id="list_plugins")
def list_plugins(admin: AdminDep) -> PluginsOverview:
    """
    列出全部已安装或已选用的插件、能力汇总状态、开发者模式与待重启升级列表。
    """
    return admin.plugins.overview()


@router.post("/plugins/install/local/preview", operation_id="preview_local_plugin_install")
def preview_local_plugin_install(admin: AdminDep, body: LocalPluginInstallRequest) -> PluginInstallPreview:
    """
    预览本地插件源码目录的 plugin.toml 清单、兼容性、依赖与重复安装状态；不复制文件也不调用 start()。
    """
    return admin.plugins.preview_local_install(body.directory)


@router.post("/plugins/install/local", operation_id="install_local_plugin")
def install_local_plugin(admin: AdminDep, body: LocalPluginInstallRequest) -> PluginView:
    """
    从本地插件源码目录安装插件到工作台共享安装存储；仅登记并加载声明，不自动选用能力。
    """
    result = admin.plugins.install_local_plugin(body.directory)
    admin.on_status_change()
    return result


@router.post("/plugins/install/preview", operation_id="preview_plugin_install")
def preview_plugin_install(admin: AdminDep, body: PluginInstallRequest) -> PluginInstallPreview:
    """
    统一预览本地目录、ZIP 或 Git 来源的清单、兼容性、依赖冲突与重复安装状态。
    """
    return admin.plugins.preview_install(body)


@router.post("/plugins/install", operation_id="install_plugin")
def install_plugin(admin: AdminDep, body: PluginInstallRequest) -> PluginOperationResult:
    """
    统一从本地目录、ZIP 或 Git 首次安装插件；不自动选用能力，需替换已加载依赖时进入待重启状态。
    """
    result = admin.plugins.install_plugin(body)
    admin.on_status_change()
    return result


@router.post("/plugins/updates/check", operation_id="check_plugin_updates")
def check_plugin_updates(admin: AdminDep) -> PluginsOverview:
    """
    手动触发全部已安装 Git 来源插件的新版本标签检查；仅展示更新提示，不自动升级。
    """
    result = admin.plugins.check_updates()
    admin.on_status_change()
    return result


@router.put("/plugins/developer-mode", operation_id="set_plugin_developer_mode")
def set_plugin_developer_mode(admin: AdminDep, body: DeveloperModeRequest) -> PluginsOverview:
    """
    开启或关闭工作台级开发者模式开关。
    """
    result = admin.plugins.set_developer_mode(body.enabled)
    admin.on_status_change()
    return result


@router.post("/plugins/developer/load", operation_id="load_developer_plugin_source")
def load_developer_plugin_source(admin: AdminDep, body: LocalPluginInstallRequest) -> PluginView:
    """
    开发者模式下直接登记本地源码目录路径，不复制或修改原目录与版本库。
    """
    result = admin.plugins.load_developer_source(body.directory)
    admin.on_status_change()
    return result


@router.post("/plugins/restart", operation_id="restart_workbench_for_plugins")
def restart_workbench_for_plugins(admin: AdminDep) -> RestartRequestResult:
    """
    由用户确认发起工作台重启，并在重启引导期完成待处理的已加载共享依赖替换。
    """
    return admin.plugins.request_restart()


@router.put("/plugins/capabilities/{capability_id}", operation_id="select_capability_plugins")
def select_capability_plugins(
    admin: AdminDep,
    capability_id: str,
    body: SingleCapabilitySelection | MultipleCapabilitySelection,
) -> CapabilitySummaryView:
    """
    按能力选择策略保存并立即切换选用插件；单选使用 plugin_id，多选使用 plugin_ids。
    """
    result = admin.plugins.select_capability(capability_id, body)
    admin.on_status_change()
    return result


@router.post("/plugins/{plugin_id}/upgrade/preview", operation_id="preview_plugin_upgrade")
def preview_plugin_upgrade(admin: AdminDep, plugin_id: str, body: PluginInstallRequest) -> PluginInstallPreview:
    """
    统一预览同 ID 插件升级包的清单、兼容性与依赖冲突；不修改运行版本。
    """
    return admin.plugins.preview_install(body, upgrade_target=plugin_id)


@router.post("/plugins/{plugin_id}/upgrade", operation_id="upgrade_plugin")
def upgrade_plugin(admin: AdminDep, plugin_id: str, body: PluginInstallRequest) -> PluginOperationResult:
    """
    从本地目录、ZIP 或 Git 升级同 ID 插件；校验配置与选用，失败自动恢复，成功保留单步回退快照。
    """
    result = admin.plugins.upgrade_plugin(plugin_id, body)
    admin.on_status_change()
    return result


@router.post("/plugins/{plugin_id}/rollback", operation_id="rollback_plugin")
def rollback_plugin(admin: AdminDep, plugin_id: str) -> PluginOperationResult:
    """
    手动回退指定插件至上一可用版本；沿用当前有效凭据，不恢复用户已清空的敏感项。
    """
    result = admin.plugins.rollback_plugin(plugin_id)
    admin.on_status_change()
    return result


@router.post("/plugins/{plugin_id}/reload", operation_id="reload_plugin")
def reload_plugin(admin: AdminDep, plugin_id: str) -> PluginView:
    """
    开发者模式下手动重载指定插件的源码与资源文件，即使版本号相同也生效。
    """
    result = admin.plugins.reload_plugin(plugin_id)
    admin.on_status_change()
    return result


@router.delete("/plugins/{plugin_id}", operation_id="uninstall_plugin")
def uninstall_plugin(
    admin: AdminDep,
    plugin_id: str,
    delete_config: bool = Query(default=False, description="是否同时删除当前数据目录中的插件配置与凭据"),
) -> PluginUninstallResult:
    """
    卸载插件并停用其全部能力；默认保留当前数据目录配置并始终保留工作流引用。
    """
    result = admin.plugins.uninstall_plugin(plugin_id, delete_config=delete_config)
    admin.on_status_change()
    return result


@router.get("/plugins/{plugin_id}/config", operation_id="get_plugin_config")
def get_plugin_config(admin: AdminDep, plugin_id: str) -> PluginConfigView:
    """
    读取指定插件的配置字段定义、非敏感当前值与敏感项是否已设置状态；未选用插件也可读取。
    """
    return admin.plugins.config_view(plugin_id)


@router.put("/plugins/{plugin_id}/config", operation_id="save_plugin_config")
def save_plugin_config(admin: AdminDep, plugin_id: str, body: PluginConfigUpdate) -> PluginConfigView:
    """
    立即校验、保存并应用插件共享配置；未提交或留空的敏感项保留原值，失败时恢复原配置与实例。
    """
    result = admin.plugins.save_config(plugin_id, body.values)
    admin.on_status_change()
    return result


@router.delete("/plugins/{plugin_id}/secrets/{field_key}", operation_id="clear_plugin_secret")
def clear_plugin_secret(admin: AdminDep, plugin_id: str, field_key: str) -> PluginConfigView:
    """
    显式清空指定插件的一个敏感项字段并立即停止旧实例继续使用旧值；非敏感字段将被拒绝。
    """
    result = admin.plugins.clear_secret(plugin_id, field_key)
    admin.on_status_change()
    return result
