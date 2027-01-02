# 工作台接口使用

接入客户端或修改跨模块接口时，以[共享内核](../src/tradedag/kernel/)、[HTTP 合同导出](../src/tradedag/http/openapi.py)和[请求与响应模型](../src/tradedag/http/forms.py)为准。字段、签名和路由直接从这些定义读取；修改接口时同步检查生产方、消费方、替身及合同测试。

## 取得 HTTP 合同

在项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -m tradedag.http.openapi
```

```bash
./.venv/bin/python -m tradedag.http.openapi
```

命令向标准输出提供 OpenAPI JSON，不启动服务或连接终端。客户端按 `operationId` 和请求、响应 schema 接入；联调步骤与开发检查见 [README](../README.md#本地开发)。

更新 Web 合同时执行 `npm --prefix web run contract`，该命令先从同一套真实路由重新导出 `web/openapi.json`，再生成 `web/src/shared/api/schema.ts`（两者均为本地构建产物并已由 `.gitignore` 忽略，不提交入库）。默认使用项目 `.venv` 中的 Python；共用其他虚拟环境时可通过 `WORKBENCH_PYTHON` 指定解释器绝对路径。

## 调用与恢复

- 证券对象统一包含 `market`、六位字符串 `code` 和可空的 `name`，例如 `{"market":"SZ","code":"002164","name":"宁波东力"}`。名称由数据来源提供，不参与证券身份、持仓归属、交易核对或去重。计划和成交读取 `position.security`，账户持仓和总览成交读取 `security`，工作流成员与追溯读取 `subject` 或 `subject.security`。历史记录使用保存时的证券，读取时不查外部行情。归属申请只需提供市场和代码，预览以账户记录为准。
- 写请求携带同源 `Origin`。只有需要按命令收据去重的原单命令和手动触发必须携带非空 `Idempotency-Key`：`POST /orders/{order_id}/query`、`POST /orders/{order_id}/cancel`、`POST /orders/{order_id}/evidence`、`POST /workflows/{workflow_id}/entries/{entry_id}/runs` 与 `POST /workflows/{workflow_id}/replay/{session_id}/save-report`。因响应丢失重试这些命令时，沿用原键和原内容。确认与取消固定计划（`POST /plans/{plan_id}/confirm`、`POST /plans/{plan_id}/cancel`）按 `plan_id` 天然幂等，其余写请求同样不读取该头、直接写入：结果未知时先重新读取核对，再决定是否重发；新建类请求重发可能产生重复资源，按资源 id 的 `PUT`（公式定义）和按预览 id 的确认分配天然幂等。取舍见 [ADR-0011](adr/0011-idempotency-only-for-trading-commands.md)。收到修订冲突后先重新读取资源，再决定新的修改。
- 编辑整图时，静态业务字段、完整公式语言目录（函数/内置字段/关键字/序列函数/编号及 12 项 `DYNAINFO` / `FINANCE` 补全片段 `snippets`）、SSE 变更主题、代码规则与参考指数、交易/分流静态规则、15 类节点目录（`node_types`，含端口契约与 `default_config`）及模式切换模板（`node_templates`）统一通过单一入口 `GET /api/workbench/field-catalog` 运行时下发（数据端口统一传递股票集合 `stocks`）。15 类核心节点包括 `trigger`（支持 `manual` / 多时刻 `daily` / `interval` / `watchlist_event` / `order_event`）、`source`、`watchlist`、`positions`、`open_orders`、`securities`、`route`、`compute`（`fields` 顺序定义命名 `ComputedField` 单字段项）、`sort`（`method: "lexicographic" | "weighted"` 逐项排序／归一化加权评分，并保留可选内联截取 `top_n: int | None`）、`take`、`set`（差集以 `minuend` / `subtrahend` 区分角色）、`watchlist_write`、`position_limit`（设置单元仓位，`start` 与 `in` 二选一互斥，无输出端口）、`trade`（`buy` / `sell` / `rebalance` 原位切换）与 `cancel`。其中委托归属范围 `OrderScope` 在 `OrderEventSchedule`、`OpenOrdersNode`、`CancelNode` 及事件样本查询中统一为 `"current_workflow" | "units"`；`advice` 字段分类暴露只读字段 `position_pct`（`外部建议仓位`，比例口径 `0..1`，不支持指定固定单元或参考证券），`unit` 字段分类提供 `position_limit_pct`（`单元总仓位上限`，免行情）、`position_ratio`（`单元当前总仓位`）与 `open_budget`（`单元可增持预算`，元，上限为 `0%` 或 `100%` 时免拉持仓估值）。
- 草稿自动暂存与恢复由 `GET/PUT/DELETE /workflows/{workflow_id}/draft` 提供，携带单调递增 `draft_version` 防止迟到写入覆盖或复活已放弃草稿。草稿全量检查调用 `POST /workflows/{workflow_id}/inspect`（单次返回全量校验问题 `issues` 与静态规则警告 `warnings`，供编辑器即时定位与提示），保存修订时可传 `draft_version` 仅清理对应版本草稿；`POST /workflows/{workflow_id}/fields` 返回目标节点当前可用的可搜索字段，`POST /formulas/validate` 校验公式草稿并返回后端 AST 推导的 `input_requirement`，`POST /formulas/trial-batch`（`BatchTrialRequest`，按 `securities` / `positions` 列表传参）统一提供单股、单份持仓与集合批量试算。内置公式通过 `Definition.builtin = true` 标识并由后端拒绝修改或归档（不提供独立参数预设接口）。
- 试运行由 `POST /workflows/{workflow_id}/dry-run`、`POST /workflows/{workflow_id}/dry-run/reset` 与 `GET /workflows/{workflow_id}/entries/{entry_id}/event-samples` 提供：支持整图、单入口、全部入口独立预览及运行到选定节点，连续调试状态隔离在编辑器会话内，不改变正式股票池、条件历史、来源进度、计划或账本。
- 具名股票池由 `/watchlists` 及其 `/members` 接口提供，支持 `permanent` 与北京时间 `trading_day` 两种有效期；事件入口排队、去重、过期与防循环记录由 `GET /workflows/{workflow_id}/entries/{entry_id}/events` 查询。
- 历史轮次追溯与保留策略：
  - `GET /runs/{run_id}/trace?query=...` 按证券代码或简称在冻结原修订与公式快照上检索跨分支路径、各节点计数、集合统计分母及分单元计划/跳过/原单/成交，返回 `detail_state`（`available` / `pruned` / `empty`）；应保留的原修订或公式快照缺失或损坏时返回 HTTP `503`（`code: "read_failed"`）。
  - `GET/PUT /settings/retention` 读取或更新工作台统一的 `detail_retention_days`（默认 `30`，传 `null` 表示永久保留）；清理仅针对超过期限且不受保护的普通逐股中间明细，永久保护轮次摘要、出口统计、统计分母、原修订、公式快照及全部实盘/模拟交易依据（含已发未成交原单）与活动轮次。
- `POST /workflows/{workflow_id}/pause` 与 `/resume` 批量设置当前全部触发入口的暂停状态，不存在独立的工作流第二层暂停位；`Workflow.run_state`（`"running" | "partial" | "paused"`）、`running_entries` 与 `paused` 均按入口汇总。`PUT /workflows/{workflow_id}/authorization` 按请求体 `{ "environment": "live" | "simulated", "authorized": true | false }` 批量设置当前全部触发入口对应交易环境的提交许可，`PUT /workflows/{workflow_id}/entries/{entry_id}/authorization` 只设置指定入口的指定环境。`Workflow.live_authorized` 与 `Workflow.simulated_authorized` 分别汇总是否有入口且全部允许对应环境提交，不参与判断；新轮只取发起入口的两类许可。新建与复制入口默认暂停且两项许可关闭；已有入口的实盘与模拟许可持久保存，跨日、暂停恢复、重启、修改工作流/公式/单元或交易参数均沿用，直到主动关闭。单个环境关闭提交许可时，该环境仍执行上游并生成 `status: "preview"` 的预览计划（不进入待确认队列，不可确认或自动提交），`position_limit` 节点亦记为 `outcome: "preview"` 不落盘；撤销许可仅使对应环境的未发送计划失效，不影响另一环境；重新允许不恢复旧轮或旧计划。`DailySchedule` 使用 `times: string[]` 支持同一交易日多个北京时间时刻（重复时刻按精确到秒仅触发一次），调度时刻独立于交易时段且自动窗口结束不截断已接纳轮次；`NodeResult.deadline_reason` 与 `Plan.deadline_reason` 标明生效截止来源。
- 交易单元总仓位上限、仓位建议读数、`position_limit` 节点与买入 4 模式：
  - 创建与编辑交易单元（`UnitConfig`）支持 `base_position_limit_pct`（持久基准总仓位比例上限，`[0, 1]`，默认 `1` 表示 `100%` 满仓，`0` 表示仅允许卖出）。`Unit` 同时返回 `daily_position_limit_pct` 与 `daily_limit_date`（单日临时覆盖；读投影按北京时间当日惰性过期，保留当日及未来目标日；复制单元、模拟周期重置与历史回测均不继承现实当天的单日临时覆盖；回测 `BacktestUnitOverride` / `BacktestUnitConfig` 支持覆写 `base_position_limit_pct`）。
  - `PUT /api/workbench/units/{unit_id}/daily-position-limit`（请求体 `SetDailyPositionLimit`：`{ "position_limit_pct": ... }`）按交易日历解析目标北京交易日（开市日 `15:00` 前作用于当日，盘后或休市自动指向下一开市交易日）并写入单日临时覆盖，返回最新 `Unit`；`DELETE /api/workbench/units/{unit_id}/daily-position-limit` 清除单日临时覆盖并返回最新 `Unit`。
  - `GET /api/workbench/advice/today` 只读返回 `TodayPositionAdvice`（含 `status: AdviceCapabilityStatus`、`trading_date`、`read_status: "unselected" | "unavailable" | "complete" | "pending" | "failed"`、`position_pct`、`snapshot_id`、`available_at`、`received_at`、`next_check_at`、`cutoff` 与脱敏 `problem`；未选插件或未就绪时返回结构化状态而非 500）。`GET /api/workbench/status` 返回的 `ServiceStatus.service` 包含 `"sources" | "market" | "advice" | "terminal" | "calendar" | "scheduler" | "reconciliation"`。
  - 第 15 类节点 `PositionLimitNode`（`kind: "position_limit"`）配置 `unit_scope`（`"fixed" | "inherit"`，仅 `in` 路径允许 `"inherit"`）、`unit_ids`、`duration`（`"today" | "persistent"`）、`operation`（`"set" | "lower_only"`）与 `value`（运行时求值须有限且落于 `[0, 1]`）；端口 `start` 与 `in` 二选一互斥，`in` 路径禁止未经替代判断的 `不可计算` 出口直连且有效成员为空时跳过写入。该节点无需人工确认，受发起入口对应交易环境的提交许可控制，并在同轮全部 `trade` 节点求值与批次交接之前生效，结果记录于 `NodeResult.position_limit_actions`（含变更前后生效上限与 `outcome: "applied" | "unchanged" | "preview"`）；读取 `advice.position_pct` 处于 `pending` 时复用引擎等待挂起机制。
  - 交易节点（`TradeNode`，`kind: "trade"`，`action: "buy" | "sell" | "rebalance"`）买入数量模式收敛为 4 类：`fixed_shares`（固定股数）、`fixed_amount`（固定金额）、`total_assets_pct`（单元总资产比例）与 `equal_budget`（平分剩余预算，默认比例 `1.0`，支持可选 `reserve_for_remaining_quota` 按剩余持股名额留余且仅用于新开仓）；`total_assets_pct` 及调仓 `target_weight_pct` / `equal_weight_batch` 均默认开启 `scale_with_position_limit = true`（随单元当前生效总仓位上限等比缩放）。委托限价（`Pricing`）收敛为 3 种模式：`counterparty`（对手盘口 1–5 档）、`same_side`（同侧盘口 1–5 档）与 `value`（统一 `ValueSpec` 基准值，涵盖常量固定价、直接 `market.*` 价格字段、内联表达式或公式输出），配合 `offset_mode: "none" | "amount" | "ratio"`（其中 `"ratio"` 为 `0..1` 比例偏移，如 `0.02` 表示 `+2%`）与可选 `clamp_to_limits`。主动增持统一以 `剩余可增持预算`（`open_budget`）为共享资金池，在规划与提交前（事务外预取估值、写事务内原子复核）双重硬校验生效总仓位上限与单股最大仓位，超限返回 `code: "blocked"` 并置固定计划 `invalid`；卖出永不拦截。
- 统一交易节点 `TradeNode` 在 `unit_scope = "fixed"` 时使用 `unit_ids: string[]`（非空、去重、非空白）选择任意组合的实盘与虚拟交易单元，或在 `unit_scope = "inherit"` 时沿用上游成员携带的单元归属；同一候选序列会为每个目标单元分别生成意图并在同一 `Batch` 内规划；`PositionsNode` 混选实盘与虚拟单元时保留逐单元持仓身份。`Intent`、`Plan`、`PlanResources` 与 `Order` 均显式携带 `environment: "live" | "simulated"`。实盘单元共享真实账户约束，虚拟单元按单元独立校验现金、持仓、已有计划与未决原单冲突，不同虚拟单元之间及虚拟与实盘之间允许反向交易。模拟计划的确认、自动提交、查询与撤单均在本地完成，不调用真实终端插件。模拟委托提交成功即生效（`effective_at`），遵守北京时间交易日历与节点时段设置（09:15–09:20 可报可撤、09:20–09:25 可报禁撤、09:25 处理开盘集合竞价、09:25–09:30 允许的预提交等待开市、09:30–11:30 与 13:00–14:57 连续竞价、11:30–13:00 午休停撮留单、14:57–15:00 收盘集合竞价禁撤、15:00 先处理收盘集合竞价再终结当日剩余模拟委托并释放冻结资源；禁撤时段立即拒绝且不排队）。连续竞价仅消费生效后的新有效五档对手盘，集合竞价按 `(security, trading_day, session)` 唯一识别且同场至多撮合一次（买入限价不低于、卖出限价不高于可靠最终成交价时按最终价成交，各虚拟单元独立享有全额场次量且同单元合计不超量，缺失可靠价量或迟到时跳过不补算）；按原单累计成交金额补扣费用差额（最低佣金每单仅计一次，零成交零费用）；通过 `GET /orders/{order_id}/matches` 查询生效与行情时间、各档成交价量、竞价依据、中断/跳过原因、费用差额与剩余数量，不伪造实盘 `TerminalOrderEvidence`。重启恢复时，同日保留账本、模拟委托、预占及水线并仅接受恢复后的新有效行情（停机跨过竞价直接记跳过且不补算），跨交易日先终结前日模拟余单并释放预占；实盘原单与账户核对基准始终独立按真实终端终结证据处理。
- 总览交易数据分析看板与实盘/模拟记录筛选及全范围统计（全部比例类字段统一采用 `0..1` 比例口径，例如 `0.05` 表示 `+5%`、`0.12` 表示 `12%`）：
  - `GET /overview` 返回轻量级 `WorkbenchOverview` 只读交易分析快照（支持可选参数 `environment: "live" | "simulated"`、`range: "7d" | "30d" | "90d" | "all"`（默认 `all`）、`unit_id`、`workflow_id` 与 `trading_date`），在单次短只读事务读取账本、执行与工作流快照后配合非阻断批量现价估值返回，绝不触发外部终端访问：
    - `counts`（`OverviewCounts`）提供全范围无截断工作脉搏计数：运行中工作流（`running_workflows`，未归档且未暂停）、待确认计划（`pending_plans`，先落盘到期计划）、未完成委托（`open_orders`，`tracking + needs_evidence`）与异常事项（`anomalies`，结果未知原单 + 需补证据原单 + 当日失败与超时轮次），与各目标业务页对应筛选范围严格一致。
    - `summary`（`OverviewPerformanceSummary`）汇总选定环境与时间范围内的核心绩效：已实现净收益（`realized_pnl`，扣买卖费且排除资金调整）、当前活跃持仓浮盈亏（`unrealized_pnl` / `unrealized_return`，缺行情时为空并附 `valuation_reason`）、综合总收益（`total_pnl` / `total_return`）、今日盈亏（`today_realized_pnl` / `today_holding_pnl` / `today_pnl`）、资金仓位结构（`total_cash` / `reserved_cash` / `total_equity` / `position_ratio` / `quota_utilization` / `top3_concentration`）、累计费用与费用效率（`fee_drag_ratio` / `fee_turnover_bps` / `min_commission_ratio`）、买入/平仓/总交易笔数、平仓胜率（`trade_win_rate`）、每笔平均收益与收益率（`avg_trade_pnl` / `avg_trade_return`）、利润因子（`profit_factor`）、单笔盈亏比（`profit_loss_ratio`）、均盈/均亏、最大单笔盈亏、累计已实现曲线最大回撤（`max_drawdown_amount` / `max_drawdown`）与平均持有天数。
    - `equity_curve`（`OverviewDailyPnl[]`）按交易日升序提供每日已实现盈亏、累计收益曲线（`cumulative_pnl` / `cumulative_return`）、峰值回撤（`drawdown_amount` / `drawdown_ratio`）、买卖笔数、成交额与费用序列。
    - `distributions`（`OverviewDistributions`）汇总收益率区间、持有交易日、买入时段、星期与月度分布；`execution_funnel`（`OverviewExecutionFunnel`）提供从交易意图到计划、原单与成交的转化漏斗、成交率（`fill_rate`）与滑点统计；`filters`（`OverviewFilterOptions`）与 `detail_totals`（`OverviewDetailTotals`）分别下发当前可用下钻筛选项与各分页明细视图完整条数。
  - 总览大表明细通过 4 个独立服务端分页端点按需查询（不内联在 `WorkbenchOverview` 中）：
    - `GET /overview/positions` 返回 `Page[OverviewOpenPosition]`（合并活跃持仓实时估值、今日盈亏、涨跌幅 `change_rate`、仓位占比 `position_weight` 与浮动收益率 `unrealized_return`）；
    - `GET /overview/buys` 返回 `Page[OverviewBuyPerformance]`（历史买入批次状态 `open` / `partial` / `closed`、已落袋收益、剩余持仓浮盈亏与综合收益率 `return_rate`）；
    - `GET /overview/closed-trades` 返回 `Page[OverviewClosedTrade]`（每笔卖出平仓 FIFO 成本、卖出净额、费用、净盈亏与收益率 `return_rate`，纯本地账本查询）；
    - `GET /overview/attributions` 返回 `Page[OverviewAttributionRow]`（按 `dimension: "unit" | "workflow" | "node" | "security" | "board"` 聚合买卖笔数、胜率 `win_rate`、平均收益率 `avg_return` 与收益归因排行）。
- 历史回测与画布回放接口统一遵循 `0..1` 比例口径（涵盖 `BacktestTaskProgress.progress`、`BacktestDailySnapshot.daily_return`、`BacktestEquityPoint.drawdown` / `daily_return`、`BacktestMetrics` 全部收益率／胜率／回撤指标、`BacktestHoldingSummary.return_rate` 与 `BacktestUnitSummary.total_return`）：
  - 回测与画布回放中，`filled_at` 和 `run.event_time` 记录事实时刻，`run.started_at` 记录入口实际启动时刻。精细模式在连续竞价整分钟或盘中截止时派发成交事件，截止时刻计入成交。事件排队后会再次核对触发窗口。
  - 新回测的撤单结果 `outcome` 为 `confirmed` 或 `rejected`。禁撤时段返回 `rejected`、`cancelled_shares = 0` 及拒绝原因。读取旧报告时仍可能看到 `deferred_after_auction` 和 `already_requested`。
  - `POST /backtests/preview`（`BacktestPreviewRequest`）与 `POST /backtests`（`CreateBacktestRequest`）统一通过必填非空 `workflows: BacktestWorkflowSelection[]`（每项含 `workflow_id` 与可选 `revision_id`）指定 1..N 张已保存工作流，并通过 `approximations: HistoricalApproximations` 显式声明历史近似开关；
  - `GET /backtests`、`GET /backtests/{report_id}`、`POST /backtests/compare` 及报告下的 `/orders`、`/fills`、`/cancels`、`/dividends`、`/positions`、`/runs`、`/decisions` 端点提供报告查询、基准切换、组合与单元并排对比与逐轮节点追溯；`POST /workflows/{workflow_id}/replay` 及其子端点提供画布临时回放与一键转存正式报告。
  - `POST /backtests/compare` 接受 `targets` 或 `report_ids`，两者选一。`targets` 按列顺序指定 2 至 5 个不同的 `{report_id, scope_id}`，可来自同一份或不同的已完成报告。`scope_id` 默认为 `portfolio`，单元使用 `unit_id`。`report_ids` 仅比较组合。全期与共同完整区间分别按对比对象返回 `execution_by_target`，`report_quality` 按报告标识返回全报告统计，`common_period.outside_periods` 分列共同区间前后的日期、原单数和成交笔数。响应 `reports` 各列的 `comparison_id` 是净值、回撤、指标、配置及成交差异映射的键，组合使用报告标识，单元使用 `报告标识:单元标识`。
  - 报告详情的组合与单元均返回 `analysis` 和 `risk`。前者包括卖出原单与成交绩效（含全样本与盈亏分组的平均持有交易日数 `avg_holding_days` / `avg_win_holding_days` / `avg_loss_holding_days`）、FIFO 匹配批次分布、按品种的费用和按主节点、方向、提交时段的执行与已实现扣费盈亏统计（`nodes` 含 `node_name` 与 `realized`）。后者包括月度与年度收益、完整月份胜率、最差完整月、回撤区间、最差日、年化波动率与下行波动率（`downside_volatility`），以及 60 日（`rolling`）与 20 日（`rolling_short`）双窗口滚动收益、波动率与窗口夏普比率（`sharpe_ratio`）；`metrics` 同时返回 `sortino_ratio`（目标收益率 0% 的全样本下行偏差年化索提诺比率）并纳入并排对比指标表。报告末日未收盘时，详情返回 `intraday_cutoff` 标识估值截止时刻。`equity_curve` 每日含 `cash_flow` 与 `exposure`，详情的 `benchmark_carried_days` 记录所选基准沿用前值的日期。
  - 组合与单元的 `analysis.position_cycles` 按单元和证券划分已清仓和持有中周期，每条周期附带开仓与清仓来源轮次及主交易节点标识（`open_run_id` / `open_node_id` / `close_run_id` / `close_node_id`）。`execution_by_security`、`execution_by_asset` 使用原单成交统计，`impediments` 按仍有余量的原单的末次受阻原因排名。委托行的 `impediments` 保存首次、末次受阻记录及次数。`exposure.restricted_stocks` 和 `restricted_etfs` 分列股数和份数。报告的 `assumptions.source_coverage` 按来源与策略统计每次读取，含缓存命中和重试。
  - `GET /backtests/{report_id}/decisions` 必传 `category`。`planning` 查询规划跳过意图，`limits` 查询仓位调整、到期恢复和总仓位拦截，`changes` 只查调整与恢复，`blocked` 只查总仓位拦截。支持 `workflow_id`、`entry_id`、`reason`、`unit_id` 精确筛选及 `offset`、`limit` 分页。每条的 `source` 为来源轮次，单日到期恢复的生效日为下一交易日。
  - `GET /backtests/{report_id}/attribution` 可选 `unit_id`、`start_date`、`end_date`，省略时使用全组合全期。区间含首尾交易日。返回期初资产、区间盈亏、`by_unit` / `by_security` / `by_asset` 三种净贡献汇总、盈亏证券只数（`positive_security_count` / `negative_security_count`）、剔除最高一只及前三只盈利证券后的集中度检验盈亏与收益率（`ex_top_one_pnl` / `ex_top_one_return` / `ex_top_three_pnl` / `ex_top_three_return`），以及按开仓与平仓节点汇总的已实现盈亏排行 `by_node`（`BacktestNodeContribution`）。每行 `contribution` 以选定视角的期初总资产为分母。
  - 报告下的委托、成交、撤单、分红、持仓账本支持 `start_date`、`end_date` 和 `symbol`（如 `SH.600000`）组合筛选。成交行返回 `realized_pnl`、`cost_removed` 及 `matches`。轮次列表可传 `run_id` 定位来源。`POST /backtests/compare` 通过 `common_period` 提供共同完整区间曲线、重算指标及 `fill_comparisons`，缺少共同完整区间时为空。仅比较组合时按各报告共有的单元、交易日、证券和方向匹配成交；选入单元时各列分别按所选范围汇总，再按交易日、证券和方向匹配，对照项的 `unit_id` 为空。`fill_comparisons` 同时返回完全一致与存在差异的成交（`differences` 为空表示各视角完全一致，含 `presence` 表示仅部分视角有成交）；成交汇总分别返回原单数 `order_count` 和成交笔数 `fill_count`，仅这两项中的一项或两项有差异时 `split_only` 为真。
  - `GET /units`、`GET /positions`、`GET /lots`、`GET /reservations`、`GET /plans`、`GET /orders`、`GET /orders/summary`、`GET /fills` 与 `GET /pending` 均支持可选参数 `environment: "live" | "simulated"`（省略表示全部），列表的 `Page.total` 与摘要计数均按完整筛选范围返回，不受当前页条数或首屏切片上限截断。
  - `GET /plans`、`GET /orders`、`GET /orders/summary` 与 `GET /fills` 均支持按 `cycle_id` 筛选历史或当前模拟周期记录；`GET /orders` 另支持 `open_only=true` 筛选未终结原单。
  - `GET /fills` 按成交入账倒序分页返回工作台已入账成交 `Page[FillRecord]`（含 `environment`、`position`、`side`、`price`、`shares`、`amount`、`fee`、`filled_at` 及 `order_id` / `plan_id` / `batch_id` / `workflow_id` / `run_id` / `main_node_id` / `cycle_id` 全链路溯源；缺失成交时刻时 `filled_at` 为空不造假），严格排除实盘外部人工成交（`GET /account/external-trades` 独立展示）。
  - `GET /pending` 返回 `PendingOverview`（含 `counts: PendingCounts`），`failed_runs` / `timed_out_runs` 与对应计数统一按北京时间当日返回；其中 `active_unit_cash` 在筛选 `simulated` 时仅统计未归档虚拟单元，筛选 `live` 或全部时仅统计未归档实盘单元，不混算实盘与虚拟资金。全部原单接口（`GET /orders`、`GET /orders/{order_id}`、`GET /pending` 及确认/查询/撤单/补录回执）均附带后端统一计算的 `actions: OrderActions`（撤单、查询、补录证据、结果未知资格）与精确 `remaining_shares`。
  - 实盘专属边界：终端账户核对（`POST /account/refresh`）、外部人工成交（`GET /account/external-trades`）与原单补录证据（`POST /orders/{order_id}/evidence`）仅适用于实盘，对模拟委托提交实盘证据一律以 `blocked` 拒绝；无终端插件时仍可查询模拟记录并撤销允许撤单的模拟余单，且零终端调用。
- 最终发送许可复查通过后，并发暂停、撤销授权或重连不保证阻止本次发送。这些操作成功不表示原单未发送或已撤销；原单及预占继续按既定流程核对，处理时沿用原单身份。终端发送闸门与热切换边界见[通用插件安装与开发指南](plugin-development.md#终端接入能力terminal-v2)与 [ADR-0012](adr/0012-generic-plugin-framework.md)。
- 保存修订（包括调整节点目标单元）保留已有入口的暂停状态与实盘、模拟两类提交许可。新建或复制入口默认暂停且两类提交许可均为关闭。删除入口会中断其活动轮次并使未发送计划失效。暂停入口作用于该入口的全部环境；暂停、计划过期或撤销提交许可均不终结已提交的原单。手动启动时提交预期修订，遇忙可按响应中的当前轮次查看进度。同一键重发已接纳的手动触发返回该轮次的当前状态（`run_id` 不变）；被拒绝的触发不记录，换键或同键重发都会重新判断。历史结果按轮次保存的入口和原修订解释。
- 单张计划取消与发送按同一身份裁决。收到已生成原单的响应时，按返回的原单身份查询核对状态或申请撤单。刷新或重试时沿用原计划、原单及命令身份。
- 展示节点结果时，每个节点在单轮内至多计算一次并原子发布全部输出端口（含零命中与未连接出口）。`GET /runs/{run_id}/results` 返回包含 `input_total` 与 `ports: PortResult[]` 的节点结果；按端口查询使用 `GET /runs/{run_id}/nodes/{node_id}/ports/{port_id}`、`GET /runs/{run_id}/nodes/{node_id}/ports/{port_id}/members` 与 `GET /runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members`。`Member` 与 `MemberTraceHop` 统一通过 `computed_fields` 承载计算节点结果（不设单独的公式输出字典）。反查单个成员在整轮中的实际经过节点、连线、各跳实测值、三值条件求值树（`matched` / `not_matched` / `not_computable` / `not_evaluated`）、命中出口与停止原因使用 `GET /runs/{run_id}/member-trace`（按原修订与冻结快照回放，不读取新行情）。不能用当前分页长度判断整节点是否成功，也不能把不可计算显示成条件不满足。买卖节点的计算结果只代表交易意图；批次交接受阻看 `submission_problem`，有批次时按意图身份关联固定计划。计划已生成原单不等于终端已受理或已成交。
- `GET /account` 返回最近保存的终端实测快照，`GET /account/reconciliation` 返回最近一轮核对的实测与检查结果，`GET /account/resources` 返回按基准、已确认成交及原单预占推算的账户可用资源。推算基准标明原始实测、核对时间和连续活动范围。推算采用本地费用规则，现金或个别证券无有效证据时对应数量为空，真实零值仍为零。普通读取只访问本地数据，主动刷新使用 `POST /account/refresh`。
- 备份列表只读取当前页清单，单项异常随条目返回；可列出不代表内容校验通过。进入页面、创建备份或手动刷新时重读列表，校验结果与时间只在本次页面内展示。创建、显式校验及隔离恢复均完整检查备份内容。每次创建都生成新快照。隔离恢复校验备份后在目标同级暂存，再整体移到目标空目录；目标已存在且非空时返回 `busy`。恢复结果未知时，先检查目标目录：已恢复成功则重发会因目标非空被拒绝。

## 条件分流

`RouteNode.match_mode` 必填，仅允许 `exclusive` 和 `independent`。`exclusive` 遇首个命中或不可计算即停止。`independent` 逐路判断，允许重复条件，取消跨规则遮蔽提示。每个命中出口分别保存成员，`member-trace` 可返回同一节点的多条 `hops`。按 `port_id` 区分实际去向，`matched_port_id` 表示该条分流记录的出口。独立匹配的 `stop_reason` 为空，`evaluations` 按原修订顺序保留所有规则的判断和原因。

独立匹配下，普通出口的 `skipped-members` 只包含本路归属未知的成员。没有命中且仍有未知时，`other` 也保留未知。`incomputable` 对每个有不可计算规则的输入只交付一次。节点 `total` 对普通和兜底出口的确定成员去重，与 `skipped_total` 可能重叠。出口占比用各自的 `total` 除以节点 `input_total`，空输入不计算比例。

## 实时变化通知

同源客户端可在 `GET /api/workbench/events` 打开一条 SSE 连接。`change` 事件的 `data` 是 JSON 数组，例如 `["orders", "plans"]`，覆盖 `plans`、`orders`、`runs`、`watchlists`、`backtests` 等主题。`plans` 表示固定计划变化（含后台到期与替换），`orders` 表示原单、成交或核对证据变化，`runs` 表示轮次、节点结果、调度记录或交易批次变化，`watchlists` 表示股票池成员变化。通知只在事务提交后发送，可合并，不包含交易内容，不保证重放。客户端收到通知后按主题调用现有查询。首次连接或重连时重新读取所有已订阅查询，连接不可用时回退到轮询。通知不会触发终端查询，成交发现仍依赖后台核对。

## 公式与字段口径约定

- **直接行情字段与通达信公式语言边界**：
  - **直接行情字段（`FieldRefValue` 的 `market.*` 命名空间）**：仅提供价格/金额（元）、比例（`0..1`）、上市自然日数（`listing_days`）与品种类型（`security_type`）四类单位，**不含任何股数字段**，亦不携带历史 K 线字段或 K 线口径配置（`FieldRefValue` 不含 `input_spec`）。具体覆盖 `last`、`open`（开盘价）、`high`、`low`、`previous_close`、`change_rate`（`0..1` 比例）、`amount`、`upper_limit`、`lower_limit`、`auction_amount`（竞价成交额，元）、`auction_unmatched_amount`（竞价未匹配额，元）、`auction_unmatched_ratio`（竞价未匹配比，`0..1` 比例）、`main_net_inflow`、`iopv`、`premium_rate`、`security_type` 与 `listing_days`。
  - **通达信公式语言符号**：历史 K 线与股本相关符号保持通达信原生 **手（100 股/份）** 口径，包括 `V` / `VOL`、`DYNAINFO(8)`、`CAPITAL` 与 `TOTALCAPITAL`；金额类（`AMOUNT`、`DYNAINFO(10)`、`DYNAINFO(15)`、`竞价未匹配额`、`当日主力净流入`、`收盘封单额`）单位为 **元**；比例类（`DYNAINFO(14)`、`竞价未匹配比`、`折溢价率`、`持仓收益率`）统一采用 `0..1` 比例口径（支持直接以百分数字面量如 `5%`、`-3%` 书写并由解析器换算为小数比例）。
  - **账户持仓、成交与在途委托字段（`position.*`、`trade.*`、`open_order.*`）**：数量类字段保持 **股/份**（shares）口径，金额为元，比例为 `0..1`。
- **窗口边界与缺失回退**：即时快照与历史指标混算时，自动按所选周期、复权与进行中 K 线口径取对应历史末值；末值无效时不回填旧值，即时快照不扩成历史序列。支持指定参考证券或指数，支持显式配置单股字段缺失替代值（不掩盖公共数据源故障）。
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
- [表达式、公式库与集合统计](adr/0029-workflow-expressions.md)
- [画布交互、草稿与试运行](adr/0030-workflow-canvas.md)
- [运行追溯与明细保留策略](adr/0031-workflow-run-history.md)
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
- [在共享环境中管理插件安装与热重载](adr/0032-plugin-hot-reload.md)
- [支持场内 ETF 交易与净值估值](adr/0033-exchange-traded-etfs.md)
- [隔离历史回测环境并提供标准与精细双模回测撮合](adr/0034-historical-backtesting.md)
- [扩展历史时点插件契约并在宿主独立缓存与合成回测行情](adr/0035-historical-market-and-source-contracts.md)
- [TradeDAG v3 零包袱模块化架构](adr/0036-v3-modular-architecture.md)
- [单元总仓位上限、仓位建议能力与买入数量模式收敛](adr/0037-unit-position-limits-and-sizing.md)

安装、更新或开发外部插件时，参见[通用插件安装与开发指南](plugin-development.md)。
