# 工作台接口使用

接入客户端或修改跨模块接口时，以[共享类型](../contracts/)、[HTTP 合同](../management/api.py)和[请求与响应模型](../management/forms.py)为准。字段、签名和路由直接从这些定义读取；修改接口时同步检查生产方、消费方、替身及合同测试。

## 取得 HTTP 合同

在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -m management.api
```

命令向标准输出提供 OpenAPI JSON，不启动服务或连接终端。客户端按 `operationId` 和请求、响应 schema 接入；联调步骤与开发检查见 [README](../README.md#本地开发)。

更新 Web 合同时执行 `npm --prefix web run contract`，该命令先从同一套真实路由重新导出 `web/openapi.json`，再生成 `web/src/api/schema.ts`。默认使用项目 `.venv` 中的 Python；共用其他虚拟环境时可通过 `WORKBENCH_PYTHON` 指定解释器绝对路径。

## 调用与恢复

- 写请求携带同源 `Origin`。只有交易命令必须携带非空 `Idempotency-Key`：`POST /plans/{plan_id}/confirm`、`POST /plans/{plan_id}/cancel`、`POST /orders/{order_id}/query`、`POST /orders/{order_id}/cancel`、`POST /orders/{order_id}/evidence` 和手动触发 `POST /workflows/{workflow_id}/entries/{entry_id}/runs`。因响应丢失重试这些命令时，沿用原键和原内容。其余写请求不读取该头、直接写入：结果未知时先重新读取核对，再决定是否重发；新建类请求重发可能产生重复资源，按资源 id 的 `PUT`（公式、参数预设）和按预览 id 的确认分配天然幂等。取舍见 [ADR-0011](adr/0011-idempotency-only-for-trading-commands.md)。收到修订冲突后先重新读取资源，再决定新的修改。
- 编辑整图时，用 `preview_revision_impact` 将草稿与预期修订比较。编辑公式时，用 `preview_formula_impact` 查询当前引用它的入口。保存回执的 `affected_entries` 给出提交时的工作流、入口和变更类型；保存整图结果未知时重新读取工作流，已保存的修订会使原预期修订的重发返回修订冲突。公式试算只返回本次计算结果和输入采集信息，不返回过期状态。
- `PUT /workflows/{workflow_id}/authorization` 批量设置当前全部触发入口的提交许可，`PUT /workflows/{workflow_id}/entries/{entry_id}/authorization` 只设置指定入口。`Workflow.authorized` 仅汇总是否有入口且全部允许提交，不参与判断；新轮只取发起入口的许可。禁止提交使对应未发送计划失效但不停止计算；重新允许不恢复旧轮或计划。
- 最终发送许可复查通过后，并发暂停、撤销授权或重连不保证阻止本次发送。这些操作成功不表示原单未发送或已撤销；原单及预占继续按既定流程核对，处理时沿用原单身份。发送许可与事务边界见[通用插件开发指南](plugin-development.md#发送许可时序与事务边界)与 [ADR-0012](adr/0012-generic-plugin-framework.md)。
- 保存修订保留已有入口的暂停状态和提交许可。新建或复制入口默认暂停且禁止提交。删除入口会中断其活动轮次并使未发送计划失效。手动启动时提交预期修订，遇忙可按响应中的当前轮次查看进度。同一键重发已接纳的手动触发返回该轮次的当前状态（`run_id` 不变）；被拒绝的触发不记录，换键或同键重发都会重新判断。历史结果按轮次保存的入口和原修订解释。
- 单张计划取消与发送按同一身份裁决。收到已生成原单的响应时，按返回的原单身份查询核对状态或申请撤单。刷新或重试时沿用原计划、原单及命令身份。
- 展示节点结果时分别读取有效、未通过和不可计算成员。不能用当前分页长度判断整节点是否成功，也不能把不可计算显示成条件不满足。买卖节点的计算结果只代表交易意图；批次交接受阻看 `submission_problem`，有批次时按意图身份关联固定计划。计划已生成原单不等于终端已受理或已成交。
- `GET /account` 返回最近保存的终端实测快照，`GET /account/reconciliation` 返回最近一轮核对的实测与检查结果，`GET /account/resources` 返回按基准、已确认成交及原单预占推算的账户可用资源。推算基准标明原始实测、核对时间和连续活动范围。推算采用本地费用规则，现金或个别证券无有效证据时对应数量为空，真实零值仍为零。普通读取只访问本地数据，主动刷新使用 `POST /account/refresh`。
- 备份列表只读取当前页清单，单项异常随条目返回；可列出不代表内容校验通过。进入页面、创建备份或手动刷新时重读列表，校验结果与时间只在本次页面内展示。创建、显式校验及隔离恢复均完整检查备份内容。每次创建都生成新快照。隔离恢复校验备份后在目标同级暂存，再整体移到目标空目录；目标已存在且非空时返回 `busy`。恢复结果未知时，先检查目标目录：已恢复成功则重发会因目标非空被拒绝。

## 实时变化通知

同源客户端可在 `GET /api/workbench/events` 打开一条 SSE 连接。`change` 事件的 `data` 是 JSON 数组，例如 `["orders", "plans"]`。`plans` 表示固定计划变化（含后台到期），`orders` 表示原单、成交或核对证据变化，`runs` 表示轮次、节点结果、调度记录或交易批次变化。通知只在事务提交后发送，可合并，不包含交易内容，不保证重放。客户端收到通知后按主题调用现有查询。首次连接或重连时重新读取所有已订阅查询，连接不可用时回退到轮询。通知不会触发终端查询，成交发现仍依赖后台核对。

## 已有公式的调整

编辑已有公式前，先试算并核对阈值单位。旧文本中的即时行情名称按下表改写；保存当前定义不会改写旧修订或历史快照。

| 已有写法 | 当前写法 |
| --- | --- |
| `当前最新价` | `DYNAINFO(7)` |
| `当日实际开盘价` | `DYNAINFO(4)` |
| `有效昨收` | `DYNAINFO(3)` |
| `当日涨跌幅` | `(DYNAINFO(14)*100)`，保持原百分数阈值及运算顺序 |
| `LAST_VALUE(X)` | `CONST(X)` |

`DYNAINFO(14)` 的 `0.05` 表示 5%，持仓收益率的 `5` 表示 5%；混用前须统一口径。即时快照与历史指标组合时，先用 `CONST` 固定历史窗口末值。累计指标以本次配置的历史窗口为界，扩大窗口后应重新试算，不能将其当作上市以来的累计值。

## 仅筛选公式

仅筛选公式（如内置的「板块排除」「排除 ST 与退市」）不声明命名输出，文本以未命名条件表达式结尾，前面可用 `:=` 定义中间变量。结果为 `1` 时通过、`0` 时不通过，不可计算不等于未通过。筛选节点引用时设 `use.outputs: []`、`comparisons: {}`、`combine: "all"`，不配置数值比较，也不能用于排序。试算返回 `matched` 表示通过与否，`outputs` 仍为空。已有库的内置定义和已保存引用不会自动改写。

## 决策依据

- [终端接入与交易业务分开维护](adr/0001-extract-terminal-access.md)
- [外部人工成交归属](adr/0003-external-manual-trade-attribution.md)
- [原单、账本与工作流的事务边界](adr/0004-atomic-trading-state.md)
- [不可计算成员与公式输入](adr/0005-incomplete-formula-inputs.md)
- [共享来源发布与独立轮次消费](adr/0006-shared-source-publications.md)
- [触发入口、轮次和交易批次](adr/0008-trigger-scoped-workflow-runs.md)
- [已有计划和未决原单的冲突裁决](adr/0009-preserve-existing-trade-plans.md)
- [按交易需求采集账户事实](adr/0010-demand-driven-account-collection.md)
- [只有交易命令保留请求身份](adr/0011-idempotency-only-for-trading-commands.md)
- [统一外部插件框架，能力类型由宿主定义](adr/0012-generic-plugin-framework.md)
- [按业务职责集中存储，共享显式短事务](adr/0013-centralized-storage-with-explicit-transactions.md)

安装、更新或开发外部插件时，参见[通用插件安装与开发指南](plugin-development.md)。
