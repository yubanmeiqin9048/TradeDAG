"""
插件选择与配置接口。
"""

from fastapi import APIRouter

from api.dependencies import AdminDep
from api.forms import PluginConfigUpdate
from contracts.workbench import (
    CapabilitySummaryView,
    LocalPluginInstallRequest,
    MultipleCapabilitySelection,
    PluginConfigView,
    PluginInstallPreview,
    PluginsOverview,
    PluginView,
    SingleCapabilitySelection,
)

router = APIRouter(prefix="/api/workbench", tags=["P08"])


@router.get("/plugins", operation_id="list_plugins")
def list_plugins(admin: AdminDep) -> PluginsOverview:
    """
    列出全部已安装或已选用的插件与能力汇总状态。
    """
    return admin.plugins.overview()


@router.post("/plugins/install/local/preview", operation_id="preview_local_plugin_install")
def preview_local_plugin_install(admin: AdminDep, body: LocalPluginInstallRequest) -> PluginInstallPreview:
    """
    预览本地插件源码目录的 plugin.toml 清单、兼容性与重复安装状态；不复制文件也不调用 start()。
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
