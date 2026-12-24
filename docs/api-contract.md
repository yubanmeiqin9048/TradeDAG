# 工作台接口使用

接入客户端或修改跨模块接口时，以[共享类型](../contracts/)、[HTTP 合同](../api/application.py)和[请求与响应模型](../api/forms.py)为准。字段、签名和路由直接从这些定义读取；修改接口时同步检查生产方、消费方、替身及合同测试。

## 取得 HTTP 合同

在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -m api.application
```

```bash
./.venv/bin/python -m api.application
```

命令向标准输出提供 OpenAPI JSON，不启动服务或连接终端。客户端按 `operationId` 和请求、响应 schema 接入；联调步骤与开发检查见 [README](../README.md#本地开发)。

更新 Web 合同时执行 `npm --prefix web run contract`，该命令先从同一套真实路由重新导出 `web/openapi.json`，再生成 `web/src/api/schema.ts`。默认使用项目 `.venv` 中的 Python；共用其他虚拟环境时可通过 `WORKBENCH_PYTHON` 指定解释器绝对路径。

## 调用与恢复

- 证券对象统一包含 `market`、六位字符串 `code` 和可空的 `name`，例如 `{"market":"SZ","code":"002164","name":"宁波东力"}`。名称由数据来源提供，不参与证券身份、持仓归属、交易核对或去重。计划和成交读取 `position.security`，账户持仓和总览成交读取 `security`，工作流成员与追溯读取 `subject` 或 `subject.security`。历史记录使用保存时的证券，读取时不查外部行情。归属申请只需提供市场和代码，预览以账户记录为准。
- 写请求携带同源 `Origin`。只有需要按命令收据去重的原单命令和手动触发必须携带非空 `Idempotency-Key`：`POST /orders/{order_id}/query`、`POST /orders/{order_id}/cancel`、`POST /orders/{order_id}/evidence` 和 `POST /workflows/{workflow_id}/entries/{entry_id}/runs`。因响应丢失重试这些命令时，沿用原键和原内容。确认与取消固定计划（`POST /plans/{plan_id}/confirm`、`POST /plans/{plan_id}/cancel`）按 `plan_id` 天然幂等，其余写请求同样不读取该头、直接写入：结果未知时先重新读取核对，再决定是否重发；新建类请求重发可能产生重复资源，按资源 id 的 `PUT`（公式、参数预设）和按预览 id 的确认分配天然幂等。取舍见 [ADR-0011](adr/0011-idempotency-only-for-trading-commands.md)。收到修订冲突后先重新读取资源，再决定新的修改。
- 编辑整图时，所有节点通过 `GET /api/workbench/node-types` 按触发、获取、处理、执行四类声明端口契约与新建默认配置（`default_config`），数据端口统一传递股票集合（`stocks`）；静态业务字段（含 10 项全市场广度指标 `market_breadth` 与 7 项单元风控/事件字段）、完整公式语言目录（函数/内置字段/关键字/序列函数/编号）、SSE 变更主题、代码规则与参考指数、交易/分流静态规则、15 类节点目录与模式切换默认模板均通过 `GET /api/workbench/field-catalog` 运行时统一下发。15 类核心节点包括 `trigger`（支持 `manual` / 多时刻 `daily` / `interval` / `watchlist_event` / `order_event` / `unit_risk_event`）、`source`、`watchlist`、`positions`、`open_orders`、`securities`、`route`、`compute`（`route` 与 `compute` 均支持 `flow_mode: "stocks" | "control"`）、`sort`（支持内联 `top_n`）、`take`、`set`（差集以 `minuend` / `subtrahend` 区分角色）、`watchlist_write`、`trade`（`buy` / `sell` / `rebalance` 原位切换）、`cancel` 与 `unit_risk`（按触发入口写入单元交易模式与总仓位上限约束）。`unit_risk_event` 触发入口同时暴露 `out`（输出目标单元当前持仓）与 `start`（携带风控变化事件事实）端口，仅在最终生效模式变严或总仓位上限下调时入队并在事务外按需估值判定 `only_when_overweight`。
- 草稿自动暂存与恢复由 `GET/PUT/DELETE /workflows/{workflow_id}/draft` 提供，携带单调递增 `draft_version` 防止迟到写入覆盖或复活已放弃草稿。草稿全量检查调用 `POST /workflows/{workflow_id}/inspect`（单次返回全量校验问题 `issues` 与静态规则警告 `warnings`，供编辑器即时定位与提示），保存修订时可传 `draft_version` 仅清理对应版本草稿；`POST /workflows/{workflow_id}/fields` 返回目标节点当前可用的可搜索字段，`POST /formulas/validate` 校验公式草稿并返回后端 AST 推导的 `input_requirement`，`POST /formulas/trial-batch` 统一提供单股、单份持仓与集合批量试算。内置公式通过 `Definition.builtin = true` 标识并由后端拒绝修改或归档。
- 试运行由 `POST /workflows/{workflow_id}/dry-run`、`POST /workflows/{workflow_id}/dry-run/reset` 与 `GET /workflows/{workflow_id}/entries/{entry_id}/event-samples`（支持 `unit_risk_event` 所需的 `change_kind` 与 `only_when_overweight` 筛选参数）提供：支持整图、单入口、全部入口独立预览及运行到选定节点，连续调试状态隔离在编辑器会话内，不改变正式股票池、条件历史、来源进度、计划或账本；事件入口支持选取真实记录或通过 `event_sample.unit_risk_event` 等载荷传入手动样本。
- 交易单元风控由 `PUT /units/{unit_id}/risk`（写入当日人工覆盖及可选锁定）、`DELETE /units/{unit_id}/risk/override`（清除当日人工覆盖）与 `DELETE /units/{unit_id}/risk/constraints/{workflow_id}/{entry_id}`（解除指定入口的风控约束）管理；原独立 `resume` 接口已移除，虚拟单元重置周期后会将当日人工交易模式置为 `paused`，需通过上述风控接口切换或清除覆盖后方可继续接受新委托。单元读模型返回生效风控状态与 `risk_metrics`（含可增持预算 `incrementable_budget` 等指标）。
- 具名股票池由 `/watchlists` 及其 `/members` 接口提供，支持 `permanent` 与北京时间 `trading_day` 两种有效期；事件入口排队、去重、过期与防循环记录由 `GET /workflows/{workflow_id}/entries/{entry_id}/events` 查询。
- 历史轮次追溯与保留策略：
  - `GET /runs/{run_id}/trace?query=...` 按证券代码或简称在冻结原修订与公式快照上检索跨分支路径、各节点计数、集合统计分母及分单元计划/跳过/原单/成交，返回 `detail_state`（`available` / `pruned` / `empty`）；应保留的原修订或公式快照缺失或损坏时返回 HTTP `503`（`code: "read_failed"`）。
  - `GET/PUT /settings/retention` 读取或更新工作台统一的 `detail_retention_days`（默认 `30`，传 `null` 表示永久保留）；清理仅针对超过期限且不受保护的普通逐股中间明细，永久保护轮次摘要、出口统计、统计分母、原修订、公式快照及全部实盘/模拟交易依据（含已发未成交原单）与活动轮次。
- `POST /workflows/{workflow_id}/pause` 与 `/resume` 批量设置当前全部触发入口的暂停状态，不存在独立的工作流第二层暂停位；`Workflow.run_state`（`"running" | "partial" | "paused"`）、`running_entries` 与 `paused` 均按入口汇总。`PUT /workflows/{workflow_id}/authorization` 按请求体 `{ "environment": "live" | "simulated", "authorized": true | false }` 批量设置当前全部触发入口对应交易环境的提交许可，`PUT /workflows/{workflow_id}/entries/{entry_id}/authorization` 只设置指定入口的指定环境。`Workflow.live_authorized` 与 `Workflow.simulated_authorized` 分别汇总是否有入口且全部允许对应环境提交，不参与判断；新轮只取发起入口的两类许可。新建与复制入口默认暂停且两项许可关闭；已有入口的实盘与模拟许可持久保存，跨日、暂停恢复、重启、修改工作流/公式/单元或交易参数均沿用，直到主动关闭。单个环境关闭提交许可时，该环境仍执行上游并生成 `status: "preview"` 的预览计划（不进入待确认队列，不可确认或自动提交），撤销许可仅使对应环境的未发送计划失效，不影响另一环境；重新允许不恢复旧轮或旧计划。`DailySchedule` 使用 `times: string[]` 支持同一交易日多个北京时间时刻（重复时刻按精确到秒仅触发一次），调度时刻独立于交易时段且自动窗口结束不截断已接纳轮次；`NodeResult.deadline_reason` 与 `Plan.deadline_reason` 标明生效截止来源。
- 交易节点 `TradeNode` 使用 `unit_ids: string[]`（非空、去重、非空白）选择任意组合的实盘与虚拟交易单元，同一候选序列会为每个目标单元分别生成意图并在同一 `Batch` 内规划；买入仓位支持 `fixed_shares` / `fixed_amount` / `total_assets_pct` / `equal_batch` 4 种模式，卖出支持 `all` / `fixed_shares` / `fixed_amount` / `position_pct` / `sellable_pct`，调仓支持 `target_shares` / `target_value` / `target_weight_pct` / `equal_weight_batch`；`PositionsNode` 混选实盘与虚拟单元时保留逐单元持仓身份。`Intent`、`Plan`、`PlanResources` 与 `Order` 均显式携带 `environment: "live" | "simulated"`。实盘单元共享真实账户约束，虚拟单元按单元独立校验现金、持仓、已有计划与未决原单冲突，不同虚拟单元之间及虚拟与实盘之间允许反向交易。模拟计划的确认、自动提交、查询与撤单均在本地完成，不调用真实终端插件。模拟委托提交成功即生效（`effective_at`），遵守北京时间交易日历与节点时段设置（09:15–09:20 可报可撤、09:20–09:25 可报禁撤、09:25 处理开盘集合竞价、09:25–09:30 允许的预提交等待开市、09:30–11:30 与 13:00–14:57 连续竞价、11:30–13:00 午休停撮留单、14:57–15:00 收盘集合竞价禁撤、15:00 先处理收盘集合竞价再终结当日剩余模拟委托并释放冻结资源；禁撤时段立即拒绝且不排队）。连续竞价仅消费生效后的新有效五档对手盘，集合竞价按 `(security, trading_day, session)` 唯一识别且同场至多撮合一次（买入限价不低于、卖出限价不高于可靠最终成交价时按最终价成交，各虚拟单元独立享有全额场次量且同单元合计不超量，缺失可靠价量或迟到时跳过不补算）；按原单累计成交金额补扣费用差额（最低佣金每单仅计一次，零成交零费用）；通过 `GET /orders/{order_id}/matches` 查询生效与行情时间、各档成交价量、竞价依据、中断/跳过原因、费用差额与剩余数量，不伪造实盘 `OrderEvidence`。重启恢复时，同日保留账本、模拟委托、预占及水线并仅接受恢复后的新有效行情（停机跨过竞价直接记跳过且不补算），跨交易日先终结前日模拟余单并释放预占；实盘原单与账户核对基准始终独立按真实终端终结证据处理。
- 总览交易数据分析看板与实盘/模拟记录筛选及全范围统计：
  - `GET /overview` 返回 `WorkbenchOverview` 只读交易分析快照（支持可选参数 `environment: "live" | "simulated"` 与 `range: "7d" | "30d" | "90d" | "all"`，默认 `all`），在单次短只读事务读取账本、执行与工作流快照后配合非阻断批量现价估值返回，绝不触发外部终端访问：
    - `counts`（`OverviewCounts`）提供全范围无截断工作脉搏计数：运行中工作流（`running_workflows`，未归档且未暂停）、待确认计划（`pending_plans`，先落盘到期计划）、未完成委托（`open_orders`，`tracking + needs_evidence`）与异常事项（`anomalies`，结果未知原单 + 需补证据原单 + 当日失败与超时轮次），与各目标业务页对应筛选范围严格一致。
    - `summary`（`OverviewPerformanceSummary`）汇总选定环境与时间范围内的核心绩效：已实现净收益（`realized_pnl`，扣买卖费且排除资金调整）、当前活跃持仓浮盈亏（`unrealized_pnl` / `unrealized_pnl_pct`，缺行情时为空并附 `valuation_reason`）、综合总收益（`total_pnl`）、累计费用、买入/平仓/总交易笔数、平仓胜率、每笔平均收益与收益率、盈亏比（`profit_factor`）、均盈/均亏、最大单笔盈亏、累计已实现曲线最大回撤与平均持有天数。
    - `equity_curve`（`OverviewDailyPnl[]`）按交易日升序提供每日已实现盈亏、累计收益曲线、峰值回撤、买卖笔数与费用序列。
    - `closed_trades`（`OverviewClosedTrade[]`）按卖出日倒序返回每笔平仓的 FIFO 成本、卖出净额、费用、净盈亏、收益率与持有天数；`buy_records`（`OverviewBuyPerformance[]`）按买入日倒序追踪每笔历史买入的当前状态（持仓中 / 部分卖出 / 已清仓）、已落袋收益、剩余持仓浮盈亏与综合收益率。
    - `unit_stats`（`OverviewUnitPerformance[]`）与 `security_stats`（`OverviewSecurityPerformance[]`）分别按活跃交易单元与证券标的聚合买卖笔数、胜率与收益归因排行。
  - `GET /units`、`GET /positions`、`GET /lots`、`GET /reservations`、`GET /plans`、`GET /orders`、`GET /orders/summary`、`GET /fills` 与 `GET /pending` 均支持可选参数 `environment: "live" | "simulated"`（省略表示全部），列表的 `Page.total` 与摘要计数均按完整筛选范围返回，不受当前页条数或首屏切片上限截断。
  - `GET /plans`、`GET /orders`、`GET /orders/summary` 与 `GET /fills` 均支持按 `cycle_id` 筛选历史或当前模拟周期记录；`GET /orders` 另支持 `open_only=true` 筛选未终结原单。
  - `GET /fills` 按成交入账倒序分页返回工作台已入账成交 `Page[FillRecord]`（含 `environment`、`position`、`side`、`price`、`shares`、`amount`、`fee`、`filled_at` 及 `order_id` / `plan_id` / `batch_id` / `workflow_id` / `run_id` / `main_node_id` / `cycle_id` 全链路溯源；缺失成交时刻时 `filled_at` 为空不造假），严格排除实盘外部人工成交（`GET /account/external-trades` 独立展示）。
  - `GET /pending` 返回 `PendingOverview`（含 `counts: PendingCounts`），`failed_runs` / `timed_out_runs` 与对应计数统一按北京时间当日返回；其中 `active_unit_cash` 在筛选 `simulated` 时仅统计未归档虚拟单元，筛选 `live` 或全部时仅统计未归档实盘单元，不混算实盘与虚拟资金。全部原单接口（`GET /orders`、`GET /orders/{order_id}`、`GET /pending` 及确认/查询/撤单/补录回执）均附带后端统一计算的 `actions: OrderActions`（撤单、查询、补录证据、结果未知资格）与精确 `remaining_shares`。
  - 实盘专属边界：终端账户核对（`POST /account/refresh`）、外部人工成交（`GET /account/external-trades`）与原单补录证据（`POST /orders/{order_id}/evidence`）仅适用于实盘，对模拟委托提交实盘证据一律以 `blocked` 拒绝；无终端插件时仍可查询模拟记录并撤销允许撤单的模拟余单，且零终端调用。
- 最终发送许可复查通过后，并发暂停、撤销授权或重连不保证阻止本次发送。这些操作成功不表示原单未发送或已撤销；原单及预占继续按既定流程核对，处理时沿用原单身份。发送许可与事务边界见[通用插件开发指南](plugin-development.md#发送许可时序与事务边界)与 [ADR-0012](adr/0012-generic-plugin-framework.md)。
- 保存修订（包括调整节点目标单元）保留已有入口的暂停状态与实盘、模拟两类提交许可。新建或复制入口默认暂停且两类提交许可均为关闭。删除入口会中断其活动轮次并使未发送计划失效。暂停入口作用于该入口的全部环境；暂停、计划过期或撤销提交许可均不终结已提交的原单。手动启动时提交预期修订，遇忙可按响应中的当前轮次查看进度。同一键重发已接纳的手动触发返回该轮次的当前状态（`run_id` 不变）；被拒绝的触发不记录，换键或同键重发都会重新判断。历史结果按轮次保存的入口和原修订解释。
- 单张计划取消与发送按同一身份裁决。收到已生成原单的响应时，按返回的原单身份查询核对状态或申请撤单。刷新或重试时沿用原计划、原单及命令身份。
- 展示节点结果时，每个节点在单轮内至多计算一次并原子发布全部输出端口（含零命中与未连接出口）。`GET /runs/{run_id}/results` 返回包含 `input_total` 与 `ports: PortResult[]` 的节点结果；按端口查询使用 `GET /runs/{run_id}/nodes/{node_id}/ports/{port_id}`、`GET /runs/{run_id}/nodes/{node_id}/ports/{port_id}/members` 与 `GET /runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members`。反查单个成员在整轮中的实际经过节点、连线、各跳实测值、三值条件求值树（`matched` / `not_matched` / `not_computable` / `not_evaluated`）、命中出口与停止原因使用 `GET /runs/{run_id}/member-trace`（按原修订与冻结快照回放，不读取新行情）。不能用当前分页长度判断整节点是否成功，也不能把不可计算显示成条件不满足。买卖节点的计算结果只代表交易意图；批次交接受阻看 `submission_problem`，有批次时按意图身份关联固定计划。计划已生成原单不等于终端已受理或已成交。当前 SQLite 基线版本为 `SCHEMA_VERSION = 23`。
- `GET /account` 返回最近保存的终端实测快照，`GET /account/reconciliation` 返回最近一轮核对的实测与检查结果，`GET /account/resources` 返回按基准、已确认成交及原单预占推算的账户可用资源。推算基准标明原始实测、核对时间和连续活动范围。推算采用本地费用规则，现金或个别证券无有效证据时对应数量为空，真实零值仍为零。普通读取只访问本地数据，主动刷新使用 `POST /account/refresh`。
- 备份列表只读取当前页清单，单项异常随条目返回；可列出不代表内容校验通过。进入页面、创建备份或手动刷新时重读列表，校验结果与时间只在本次页面内展示。创建、显式校验及隔离恢复均完整检查备份内容。每次创建都生成新快照。隔离恢复校验备份后在目标同级暂存，再整体移到目标空目录；目标已存在且非空时返回 `busy`。恢复结果未知时，先检查目标目录：已恢复成功则重发会因目标非空被拒绝。

## 条件分流

`RouteNode.match_mode` 必填，仅允许 `exclusive` 和 `independent`。`exclusive` 遇首个命中或不可计算即停止。`independent` 逐路判断，允许重复条件，取消跨规则遮蔽提示。每个命中出口分别保存成员，`member-trace` 可返回同一节点的多条 `hops`。按 `port_id` 区分实际去向，`matched_port_id` 表示该条分流记录的出口。独立匹配的 `stop_reason` 为空，`evaluations` 按原修订顺序保留所有规则的判断和原因。

独立匹配下，普通出口的 `skipped-members` 只包含本路归属未知的成员。没有命中且仍有未知时，`other` 也保留未知。`incomputable` 对每个有不可计算规则的输入只交付一次。节点 `total` 对普通和兜底出口的确定成员去重，与 `skipped_total` 可能重叠。出口占比用各自的 `total` 除以节点 `input_total`，空输入不计算比例。

## 实时变化通知

同源客户端可在 `GET /api/workbench/events` 打开一条 SSE 连接。`change` 事件的 `data` 是 JSON 数组，例如 `["orders", "plans"]`，覆盖 `plans`、`orders`、`runs`、`watchlists` 等主题。`plans` 表示固定计划变化（含后台到期与替换），`orders` 表示原单、成交或核对证据变化，`runs` 表示轮次、节点结果、调度记录或交易批次变化，`watchlists` 表示股票池成员变化。通知只在事务提交后发送，可合并，不包含交易内容，不保证重放。客户端收到通知后按主题调用现有查询。首次连接或重连时重新读取所有已订阅查询，连接不可用时回退到轮询。通知不会触发终端查询，成交发现仍依赖后台核对。

## 公式约定

- **口径与窗口边界**：百分比统一按比例口径计算（`0.2` 表示 `20%`，`0.05` 表示 `5%`），金额单位统一为元。即时快照与历史指标混算时，自动按所选周期、复权与进行中 K 线口径取对应历史末值；末值无效时不回填旧值，即时快照不扩成历史序列。支持指定参考证券或指数，支持显式配置单股字段缺失替代值（不掩盖公共数据源故障）。
- **仅筛选公式**：仅筛选公式不声明命名输出，文本以未命名条件表达式结尾，前面可用 `:=` 定义中间变量。结果为 `1` 时通过、`0` 时不通过，不可计算不等于未通过。试算返回 `matched` 表示通过与否，`outputs` 仍为空。

## 决策依据

- [终端接入与交易业务分开维护](adr/0001-extract-terminal-access.md)
- [外部人工成交归属](adr/0003-external-manual-trade-attribution.md)
- [原单、账本与工作流的事务边界](adr/0004-atomic-trading-state.md)
- [轻量化交易意图与统一目标仓位](adr/0022-lightweight-trading-intent.md)
- [统一股票集合与具名股票池](adr/0023-stock-collections-and-watchlists.md)
- [股票池写入语义](adr/0024-watchlist-writes.md)
- [条件历史与确认放行](adr/0025-condition-history.md)
- [交易数量、定价与资金分配](adr/0026-trade-sizing-and-pricing.md)
- [交易计划裁决与生命周期](adr/0027-trade-plan-arbitration.md)
- [工作流事件驱动与在途委托来源](adr/0028-workflow-events.md)
- [表达式、公式库与集合统计](adr/0029-expressions-and-formulas.md)
- [画布交互、草稿与试运行](adr/0030-workflow-canvas.md)
- [运行追溯与明细保留策略](adr/0031-workflow-run-history.md)
- [插件热重载与重启边界](adr/0032-plugin-hot-reload.md)
- [单元风控与择时控制流](adr/0033-unit-risk-control-and-timing.md)
- [不可计算成员与公式输入](adr/0005-incomplete-formula-inputs.md)
- [共享来源发布与独立轮次消费](adr/0006-shared-source-publications.md)
- [触发入口、轮次和交易批次](adr/0008-trigger-scoped-workflow-runs.md)
- [已有计划和未决原单的冲突裁决](adr/0009-preserve-existing-trade-plans.md)
- [按交易需求采集账户事实](adr/0010-demand-driven-account-collection.md)
- [只有交易命令保留请求身份](adr/0011-idempotency-only-for-trading-commands.md)
- [统一外部插件框架，能力类型由宿主定义](adr/0012-generic-plugin-framework.md)
- [按业务职责集中存储，共享显式短事务](adr/0013-centralized-storage-with-explicit-transactions.md)
- [以显式端口连接工作流，以出口归属结果](adr/0014-workflow-ports.md)
- [按成员进行三值判断与互斥分流](adr/0015-exclusive-item-routing.md)
- [按业务职责集中工作台 HTTP 接口](adr/0016-centralized-http-api.md)
- [条件分流可按出口独立匹配](adr/0017-independent-item-routing.md)
- [隔离实盘和模拟交易环境](adr/0019-isolate-live-and-simulated-trading.md)
- [在同一工作流轮次内按交易单元区分实盘和模拟](adr/0020-mixed-trading-units.md)
- [由实时行情驱动模拟撮合](adr/0021-real-time-simulated-matching.md)

安装、更新或开发外部插件时，参见[通用插件安装与开发指南](plugin-development.md)。
