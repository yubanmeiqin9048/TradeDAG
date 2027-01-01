---
status: accepted
---

# TradeDAG v3 零包袱模块化架构

随着工作流、实时模拟撮合、历史回测与插件热重载陆续落盘，原有的 14 个顶层平铺包逐渐出现四类结构性摩擦：插件契约仍寄生在宿主 `app.plugin_api` 中导致独立插件测试被迫依赖宿主路径；集中式 `storage/` 与旧装配层引入了跨模块双向回调与可变属性回填；正式运行、试运行与历史回测三套工作流执行逻辑大段复制；前端编译产物（`web/static/`、`web/openapi.json`、`web/src/api/schema.ts`）纳入 Git 追踪造成评审噪音与合同漂移。

TradeDAG v3 以零历史包袱方式一次性重塑前后端与插件 SDK 边界，不保留旧顶层包别名或运行时兼容壳，确保依赖方向、存储归属与前后端契约均为单一事实来源。

## 1. 插件公开 SDK 物理分离（`packages/tradedag-sdk`）

原宿主内嵌的 `app.plugin_api` 物理抽离为独立 Python 发行包 `packages/tradedag-sdk`（导入包名 `tradedag_sdk`，控制台命令 `tradedag-plugin` 与 `python -m tradedag_sdk check`），框架主版本升级至 `FRAMEWORK_VERSION = 3`（当前三类能力主版本为 `terminal` v2、`sources` v3、`market` v6）：

- `tradedag-sdk` 仅依赖 `packaging` 与 Python 标准库，不引入 `pydantic`、FastAPI 或任何宿主内部模块。
- 插件包在 `[project.optional-dependencies].dev` 声明 `tradedag-sdk`，不在运行期 `[project].dependencies` 中硬编码 Git URL，从而避免多插件共享宿主虚拟环境时的直接 URL 冲突，同时支持每个外部插件在各自仓库零宿主路径独立完成 `tradedag_sdk check .`、`ruff`、`ty` 与 `pytest`。
- 宿主仅通过 `tradedag_sdk` 公共协议对接插件；插件严禁导入 `tradedag.*`。

## 2. 宿主 `src/tradedag/` 5 层单向依赖 DAG

核心宿主收束为标准 `src` 布局 `src/tradedag/`，按严格单向 5 层 DAG 组织，禁止任何跨层逆向导入或循环依赖：

| 层级 | 包 | 职责 |
| --- | --- | --- |
| L0 内核 | `tradedag.kernel` | 共享交易原语、纯数值/撮合/费用/时段规则（`rules.py`）、本地 `XshgCalendar`、事务协议（`ReadTx`/`WriteTx`/`UnitOfWork`）与错误类型，无外部 I/O |
| L1 平台与插件宿主 | `tradedag.platform`、`tradedag.plugin_host` | 数据目录锁、`StorageCluster`、事务运行时、备份恢复、`ChangeFeed`、结构化日志；插件发现/安装/依赖解析、热重载与 `CapabilitySlot` 槽位编排 |
| L2 基础能力域 | `tradedag.formula`、`tradedag.market`、`tradedag.sources`、`tradedag.watchlist` | 通达信公式解析与试算、实时/历史行情缓存与虚拟时点合成、选股策略发布共享、具名股票池 |
| L3 核心业务编排域 | `tradedag.trading`、`tradedag.workflow`、`tradedag.backtest` | 统一交易核心域、工作流编译与统一增量执行引擎、离散事件历史回测与画布回放 |
| L4 运行装配与接口壳 | `tradedag.runtime`、`tradedag.http`、`tradedag.cli` | 无环宿主装配（`open_workbench`）与 `WorkerSupervisor`、FastAPI 路由与 OpenAPI 导出、命令行引导（`python -m tradedag` / `tradedag`） |

## 3. 纵向私有 `_sql.py` 与三库 `StorageCluster`

取代 [ADR-0013](0013-centralized-storage-with-explicit-transactions.md) 的集中式 `storage/` 大包，SQL 读写与表定义改为随业务域纵向内聚：

- 每个需要持久化的业务域（`formula`、`market`、`sources`、`watchlist`、`trading/{ledger,execution,account}`、`workflow`、`backtest`）拥有私有 `_sql.py` 并导出显式 `SchemaComponent`（表、索引、资源版本触发器与变更主题触发器），由 `tradedag.runtime.schemas` 统一汇聚登记，初始化与格式校验共用同一声明。
- 继续严格保留 [ADR-0004](0004-atomic-trading-state.md) 的显式受限短事务语义（`ReadTx`/`WriteTx`）、触发器推进资源版本与提交后发布变更主题的机制。
- `tradedag.platform.db.StorageCluster` 统一管理同一数据目录下三座独立物理 SQLite 数据库与本机配置的生命周期及逆序关闭：主业务库 `workbench.sqlite3`（与 `workbench.json` 以 `store_id` 配对）、历史行情缓存库 `market_history_cache.sqlite3`、历史回测库 `backtest-v5.sqlite3`。

## 4. 统一交易域（`tradedag.trading`）

原分散的 `portfolio`、`execution_rules` 与 `account` 整合为内聚的 `tradedag.trading` 域，建立清晰的读写分离与场所接缝：

- **纯内存 `LedgerState` + CQRS `analytics`**：账本核心持仓批次、FIFO 核算、预占与周期结算抽离为纯内存状态机 `LedgerState`（不依赖 SQLite 即可单测），由 `WorkbenchLedger` 在短事务中完成持久化投影；总览绩效、收益曲线、平仓与买入归因查询抽离为只读 `analytics`（含 `OverviewSnapshotCache`），与写路径事务完全解耦。
- **`ExecutionVenue` 接缝与不可变 `TerminalDispatchHooks`**：统一抽象实盘终端（`venues/terminal.py`）、实时模拟撮合（`venues/sim_realtime.py`）与历史回测撮合（`venues/sim_historical.py`）的下单、查询与撤单契约；发送前许可复查与发送点回调通过不可变 `TerminalDispatchHooks` 按次传入，彻底消除旧装配层对终端对象的可变属性回填。
- **单向 `TradingCoordinator`**：作为交易域唯一最外层编排器，在事务与采集锁外统一编排 `prepare_tx -> external_io -> apply_evidence_tx` 三阶段流程及跨账本/执行短事务命令（单元归档、删除、模拟周期重置），彻底消除下层服务之间的回调环。

## 5. 自包含 `FieldSpec` 注册表与统一增量 `WorkflowEngine`

- `tradedag.workflow.fields` 以自包含 `FieldSpec` 注册表统一声明行情、持仓、单元、事件、排序与计算字段的元数据、依赖与求值逻辑，并直接驱动 `/api/workbench/field-catalog` 运行时合同，消除前后端字段定义分叉。
- `tradedag.workflow.engine.WorkflowEngine` 作为唯一增量 DAG 步进器，通过 `RoundEnvironment` 协议抽象运行环境，由 `LiveRoundEnv`、`DryRunRoundEnv` 与 `BacktestRoundEnv` 分别承载正式运行、会话隔离试运行与历史回测，消除三套执行环境间节点求值、上游阻断传播、条件门控与交易批次收拢的三重复制。

## 6. 基于 `CapabilitySlot` 的插件运行态管理

`tradedag.plugin_host.slots` 引入统一的 `CapabilitySlot`、`SingleCapabilitySlot`、`MultiCapabilitySlot` 与 `CapabilitySlotCoordinator`，配合 `SlotResourceHooks`（排空、在途查询、凭据即时撤销）与 `TradeSwitchGuard`（终端在途原生下单/撤单保护），取代原分散的各能力代理与切换胶水，统一管理三类能力的代次租约、原子热切换与延迟释放。

## 7. 特征切片前端与 14 节点 `NODE_REGISTRY`

- 前端源码（`web/src/`）重构为 `app/`（应用壳、路由与全局提供者）、`shared/`（生成式 API 类型与请求客户端、通用组件、基础 UI 与工具）及按业务域切片的 `features/`（`overview`、`trading-desk`、`workflow-list`、`workflow-editor`、`watchlists`、`formulas`、`units-account`、`backtests`、`plugins-system`）。
- 工作流编辑器以声明式 14 节点 `NODE_REGISTRY`（`web/src/features/workflow-editor/nodes/registry.ts`）集中注册全部 14 类核心节点（`trigger`、`source`、`watchlist`、`watchlist_write`、`positions`、`open_orders`、`securities`、`compute`、`route`、`sort`、`take`、`set`、`trade`、`cancel`）的视觉、端口与配置编辑器，消除分散的 `switch` 分支。

## 8. 构建产物退出 Git 追踪

- `web/static/`、`web/openapi.json` 与 `web/src/shared/api/schema.ts` 移出 Git 版本控制并纳入 `.gitignore`。
- CI 在执行 `pytest` 之前统一安装前端依赖、从 `python -m tradedag.http.openapi` 重新生成合同（`npm --prefix web run contract`）、执行 TypeScript 类型检查与 Vitest 单测并构建 `web/static`。
- 非可编辑打包通过 `setup.py` 的 `build_py` 钩子按需自动构建并将 `web/static` 随 Wheel 发布，不影响日常 `pip install -e` 源码开发。

## 与既有 ADR 的关系

本决策在保留既有核心业务语义（原单原子阶段、双口径账本、混合交易单元、三值分流与双模历史回测等）的前提下，演进并部分替代以下架构决策中的模块组织与实现边界：

- [ADR-0012](0012-generic-plugin-framework.md) 与 [ADR-0032](0032-plugin-hot-reload.md)：插件契约独立为 `packages/tradedag-sdk`（框架 v3），运行态热切换统一由 `CapabilitySlot` 编排。
- [ADR-0013](0013-centralized-storage-with-explicit-transactions.md)：由集中式 `storage/` 转为各业务域私有 `_sql.py` 搭配三库 `StorageCluster`，保留显式短事务与触发器语义。
- [ADR-0016](0016-centralized-http-api.md)：HTTP 路由与合同导出迁入 `src/tradedag/http/`，继续保持单向隔离边界。
- [ADR-0034](0034-historical-backtesting.md)：历史回测接入统一增量 `WorkflowEngine`（`BacktestRoundEnv`）与 `StorageCluster` 管理的独立回测库。
