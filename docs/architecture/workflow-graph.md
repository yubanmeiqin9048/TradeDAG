# 工作流画布与整图修订

`contracts/workflow_graph.py` 定义八种节点，`core/workflow_graph.py:validate_graph` 验证输入数量、集合类型、无环、交易终点及配置关系。节点和连线身份为 UUID，画布位置仅用于展示；买卖节点的 `priority` 数值越小越优先。禁用节点仍须满足配置合同，运行时阻断路径的行为由运行票实现。

`WorkflowService.save_graph` 整图保存并增加修订，保持当前暂停和提交授权状态。`copy` 为工作流、节点和连线生成新身份，并同步改写差集主输入及排序引用。`set_archived` 保留原身份和历史，归档及恢复均暂停并关闭授权。没有永久删除工作流接口。

图保存在现有 `workflows` 和 `workflow_revisions` 的完整 JSON 载荷，当前 schema 仍为 1，不增加表或数据库迁移。#117 的空图载荷可用字段默认值读取。`WorkflowRepository.revision` 通过公开仓储边界读取历史，业务层不执行 SQL。

| 管理入口 | 请求与行为 |
| --- | --- |
| `PUT /api/workflows/{id}/graph` | `{expected_revision, graph}`，整图校验后一次保存；非法图 422，修订冲突 409 |
| `GET /api/workflows/{id}/revisions/{revision}` | 返回完整历史修订，不依赖当前配置重建 |
| `POST /api/workflows/{id}/copy` | `{expected_revision, name, request_id}`，按请求身份幂等复制 |
| `POST /api/workflows/{id}/archive` | `{expected_revision}`，保留图与历史并归档 |
| `POST /api/workflows/{id}/restore` | `{expected_revision}`，恢复配置，保持暂停且关闭授权 |

校验返回 `issues` 中的 `field/message/node_id/edge_id`；冲突返回预期/当前修订及变化的字段、节点、连线位置。界面显示已保存修订与未保存草稿，失败保留草稿，重新载入或离开前确认放弃。画布支持拖动、端口拖线或点击两端、节点/连线删除及右侧配置。

公式引用保存身份、选定输出、实际参数与输入规范，#124 在同一事务继续接入公式兼容性校验。交易单元引用已由 `WorkflowGraph.referenced_unit_ids()` 提取，包括禁用节点；`WorkflowService` 在保存、复制和恢复修订的同一事务内，通过 `TradingUnitRepository` 核验单元存在且未归档，再替换有效引用。归档同事务清空图引用，不释放原单预占；恢复引用的单元已删除或归档时整次拒绝，保留当前状态与历史。引用替换递增账本序号，使先前资产预览失效。

本票不运行图、不改变旧 Core，也不执行真实服务或账户操作。归档的运行停止、未发计划失效及历史原单继续核对由后续运行控制票接入。
