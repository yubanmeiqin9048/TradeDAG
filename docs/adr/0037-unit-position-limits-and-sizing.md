---
status: accepted
---

# 单元总仓位上限、仓位建议能力与买入数量模式收敛

随着交易单元数量增加及跨工作流共享同一交易单元的场景普及，仅靠最大持股数与单股最大仓位无法对单个交易单元施加统一的总仓位上限约束，也无法在不侵入策略筛选逻辑的前提下，按外部市场择时建议或工作流风控信号动态收紧仓位。同时，[ADR-0026](0026-trade-sizing-and-pricing.md) 确立的六种买入数量模式存在明显语义重叠（`available_cash_pct`、`equal_batch`、`remaining_quota` 均直接基于可用现金而非受仓位上限约束的资金池），在引入单元总仓位上限后会导致口径分裂。

本决策以零历史包袱方式一次性确立单元级总仓位风控容器、独立仓位建议插件能力、工作流 `设置单元仓位` 动作节点与收敛后的买入数量模型，不保留已废除买入模式的别名或运行时兼容壳，数据库主库格式升级至 `SCHEMA_VERSION = 25`。

## 1. 交易单元保持纯静态风控容器

交易单元继续作为独立于工作流的纯资产与静态风控容器，不内置动态策略规则，也不直接绑定外部仓位建议插件：

- **两层静态上限**：
  - **基准总仓位上限**（`UnitConfig.base_position_limit_pct`）：持久配置，取值 `[0, 1]` 闭区间有限小数，默认 `1`（`100%` 满仓）；
  - **单日临时仓位上限**（`Unit.daily_position_limit_pct` 与 `Unit.daily_limit_date` 成对存储）：绑定单个北京交易日的临时覆盖，仅在对应交易日覆盖基准上限。
- **生效口径与 `0%` 语义**：单元在判定交易日 `on_date` 的**生效总仓位上限**为 `daily_limit_date == on_date ? daily_position_limit_pct : base_position_limit_pct`。总仓位上限仅约束主动增持（买入与调仓买入），永不拦截卖出，也不因价格波动超限而触发自动减仓。`0%` 等价于“只卖不买”，可直接免行情拦截主动增持；`100%` 同样可免拉全持仓估值行情。
- **手动设置目标日与惰性过期**：人工设置单日临时仓位上限时，若当前为开市交易日且北京时间早于 `15:00:00` 则绑定当日；盘后（`>= 15:00:00`）或休市日自动从次日起向后 30 个自然日内查找首个开市交易日（无法确定时拒绝）。读投影按北京时间当日执行惰性过期：早于今日的历史覆盖视为过期清空，等于或晚于今日的覆盖保留（从而支持盘后预约下一交易日且无需跨日后台任务）。
- **隔离边界**：复制交易单元（`copy_unit`）仅带入持久基准配置，不带入单日临时覆盖；虚拟交易单元重置模拟周期清空单日临时覆盖；历史回测的回测单元默认继承原单元的持久基准（支持 `BacktestUnitOverride` 按单元覆写 `base_position_limit_pct`），绝不带入现实当天的单日临时覆盖。

## 2. 新增 `tradedag_sdk.advice` 仓位建议能力（v1 单选）

将外部市场级仓位建议作为独立于 `sources` 与 `market` 的第四类插件能力接入宿主，保持来源与消费解耦：

- **无状态 SDK 契约**：在 `tradedag_sdk.advice` 注册能力 `advice`（`ADVICE_CAPABILITY_ID = "advice"`，`ADVICE_API_VERSION = 1`，单选），由 `Plugin.capability("advice")` 返回 `AdviceCapability` 实例。能力声明 `point_in_time: bool = True` 属性，并实现无状态的 `read(trading_date, as_of, deadline, *, mode="live"|"replay", stop=None) -> PositionAdviceObservation`，明确返回三态 `status`（`"complete"` / `"pending"` / `"failed"`）、`position_pct`、`received_at`、`available_at`、`next_check_at`、`cutoff` 与脱敏 `problem`。
- **受管边界与响应归档**：宿主在 L1 通过 `ManagedAdviceReader` 与 `SingleCapabilitySlot` / `AdviceRouter` 管理代次热切换、排空撤销、异常脱敏及边界校验（`complete` 时强制校验 `0 <= position_pct <= 1` 且 `available_at` 按北京时间解释的日期不晚于 `trading_date`）。L2 的 `AdviceService` 复用独立缓存库 `source_history_cache.sqlite3`（缓存格式升级至 v2，新增 `advice_snapshots` 与 `advice_progress` 表）归档 `point_in_time=True` 的完整响应与当日观测进度；正式运行、试运行与历史回测共用同一 `as_of >= available_at` 防穿越通道，`point_in_time=False` 在回测中默认拒绝，仅在显式开启历史近似时放行。
- **只读数据暴露**：宿主不让仓位建议插件直接改写交易单元配置，而是在工作流中将其暴露为只读字段 `外部建议仓位`（`advice.position_pct`，比例口径 `0..1`，单轮缓存，不支持指定固定单元或参考证券），由用户通过工作流显式决定如何使用。

## 3. 新增第 15 类节点 `设置单元仓位`（`PositionLimitNode`）

在工作流执行类节点中新增 `position_limit`（`设置单元仓位`），作为工作流主动调整交易单元总仓位上限的唯一受控入口：

- **互斥输入端口**：声明 `start`（启动）与 `in`（触发集合）两个输入端口、无输出端口；静态校验强制 `start` 与 `in` 二选一互斥。`in` 路径禁止未经替代判断的 `不可计算` 出口直连，支持 `unit_scope = "fixed" | "inherit"`（`start` 路径仅允许 `"fixed"`）与上游集合统计；若 `in` 路径上游有效成员为空，则跳过写入并记成功。
- **操作语义矩阵**：支持 `duration`（`today` 仅当日 / `persistent` 持久修改基准）与 `operation`（`set` 设为目标值 / `lower_only` 仅在目标低于当前生效上限时下调）的二维正交组合——其中持久 `set` 同步清空当日覆盖（避免旧临时覆盖遮蔽新基准），持久 `lower_only` 在下调基准的同时若当日临时覆盖高于目标则同步压低当日覆盖，且均不误清未来目标交易日的预约覆盖；目标比例 `value` 支持常量、可用字段（含 `外部建议仓位` 与新增单元字段 `单元总仓位上限`、`单元当前总仓位`、`单元可增持预算`）、表达式与公式输出，运行时校验有限且落于 `[0, 1]`。
- **免人工确认与许可隔离**：调整总仓位上限属于账户风控边界变更而非外部报单，**无需人工确认**；但仍受发起触发入口对应交易环境（实盘/模拟）的**交易许可**控制——许可开启时在短写事务内落盘生效（记录 `applied` 或 `unchanged`），许可关闭与试运行均记为 `preview`（试运行仅更新会话内临时单元状态供同轮及连续试运行观测），历史回测直接作用于沙箱账本。
- **同轮因果顺序与等待挂起**：统一增量工作流引擎保证同一轮内全部 `设置单元仓位` 节点（及其上游依赖）在任何 `TradeNode` 求值与交易批次交接之前完成并结算，确保同轮买入/调仓立即可见最新仓位上限；节点（或其他消费 `外部建议仓位` 的节点）读到 `pending` 时复用引擎等待挂起与重试机制。

## 4. 交易节点数量模式收敛与双重硬风控闸门

为消除买入模式与总仓位上限之间的语义冲突，统一引入单一资金池并收敛买入模式：

- **统一资金池（剩余可增持预算）**：定义纯函数 `compute_open_budget(available_cash, total_assets, effective_limit_pct)`：上限为 `0%` 时返回 `0`（免行情）；上限为 `100%` 时返回 `max(0, available_cash)`（免行情）；上限在 `(0%, 100%)` 之间时须保留至少 `(1 - effective_limit_pct) * total_assets` 的现金底线，即 `min(cash, max(0, cash - floor_cash))`（缺少持仓估值时返回不可计算）。同一交易批次内各单元的全部买入与调仓增持共享该资金池。
- **买入 4 正交模式**：彻底废除 `available_cash_pct`、`equal_batch` 与 `remaining_quota`，收敛为四个正交模式：
  1. `fixed_shares`：固定股数；
  2. `fixed_amount`：固定金额（买入预算）；
  3. `total_assets_pct`：单元总资产比例；
  4. `equal_budget`：平分剩余预算（默认按本批可买股票数平分 `剩余可增持预算` 的指定比例；提供可选开关 `reserve_for_remaining_quota`，开启后按剩余持股名额平分且仅用于新开仓）。
- **比例模式默认缩放**：`TradeSizing` 新增 `scale_with_position_limit: bool = True`，作用于买入 `total_assets_pct` 与调仓 `target_weight_pct` / `equal_weight_batch`。默认开启时，策略配置的目标比例自动乘以当前生效总仓位上限等比缩放；显式关闭时按原比例计算，但仍受总仓位硬上限约束。
- **规划与提交前双重硬拦截**：规划阶段（`Planner`）以 `open_budget` 约束所有主动增持并输出明确受限原因；实盘与模拟计划在提交委托前（`ExecutionService`），在写事务外预取持仓估值并在写事务内原子复核当前生效总仓位上限与单股最大仓位，超限则以 `blocked` 拒绝并置固定计划为 `invalid`，既不阻塞数据库写锁，也不触发 [ADR-0010](0010-demand-driven-account-collection.md) 的账户资源核对重试循环；卖出永不拦截。

## 备选方案与取舍

- **保留旧买入模式或运行时兼容映射**：曾考虑将 `available_cash_pct`、`equal_batch`、`remaining_quota` 在读取草稿/修订时静默映射为新模式。放弃原因：旧模式以“可用现金”而非“剩余可增持预算”为基准，静默换算会改变用户原有预期金额并长期背负前后端双份模型复杂度；本版本按零包袱原则直接收敛。
- **在交易单元配置中直接绑定仓位建议插件**：曾考虑允许交易单元勾选“自动跟随仓位建议”。放弃原因：会导致单元配置隐式随外部行情/网络变化漂移，破坏交易单元静态容器边界，并难以在工作流轮次追溯与历史回测中表达多规则组合（如仅下调、叠加自研择时公式或分单元差异化系数）。通过只读字段 + `设置单元仓位` 节点组合可完全覆盖上述需求且因果可追溯。

## 与既有 ADR 的关系

- 演进并部分替代 [ADR-0026](0026-trade-sizing-and-pricing.md) 中的买入数量模式与资金池规则（卖出、调仓基础语义、优先级裁决与限价定价保持不变）。
- 扩展 [ADR-0012](0012-generic-plugin-framework.md)、[ADR-0035](0035-historical-market-and-source-contracts.md) 与 [ADR-0036](0036-v3-modular-architecture.md)，新增第 4 类插件能力 `advice`（v1）与第 15 类工作流核心节点 `position_limit`。
- 继续遵守 [ADR-0004](0004-atomic-trading-state.md) 的显式短事务原则与 [ADR-0010](0010-demand-driven-account-collection.md) 的按需账户采集边界。
