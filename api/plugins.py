"""
插件选择与配置接口。
"""

from fastapi import APIRouter

from api.dependencies import AdminDep
from api.forms import PluginConfigUpdate
from contracts.workbench import (
    CapabilitySummaryView,
    MultipleCapabilitySelection,
    PluginConfigView,
    PluginsOverview,
    SingleCapabilitySelection,
)

router = APIRouter(prefix="/api/workbench", tags=["P08"])


@router.get("/plugins", operation_id="list_plugins")
def list_plugins(admin: AdminDep) -> PluginsOverview:
    """
    列出全部已发现或已选用的插件、能力汇总及是否需要重启生效。
    """
    return admin.plugins.overview()


@router.put("/plugins/capabilities/{capability_id}", operation_id="select_capability_plugins")
def select_capability_plugins(
    admin: AdminDep,
    capability_id: str,
    body: SingleCapabilitySelection | MultipleCapabilitySelection,
) -> CapabilitySummaryView:
    """
    按能力选择策略保存选用插件；单选使用 plugin_id，多选使用 plugin_ids，重启后生效。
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
    立即调用插件校验并保存共享配置；未提交或留空的敏感项保留原值，变更重启后生效。
    """
    result = admin.plugins.save_config(plugin_id, body.values)
    admin.on_status_change()
    return result


@router.delete("/plugins/{plugin_id}/secrets/{field_key}", operation_id="clear_plugin_secret")
def clear_plugin_secret(admin: AdminDep, plugin_id: str, field_key: str) -> PluginConfigView:
    """
    显式清空指定插件的一个敏感项字段；非敏感字段将被拒绝，变更重启后生效。
    """
    result = admin.plugins.clear_secret(plugin_id, field_key)
    admin.on_status_change()
    return result
