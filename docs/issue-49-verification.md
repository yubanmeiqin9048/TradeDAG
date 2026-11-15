# #49 条件卖出、份额预占与本金核算验证

2026-11-16，工作树 `.worktrees/issue-49`，分支 `codex/issue-49`。起点及收尾集成 tip 为 `ace24ec82733bbf0a32717ec559fba930a33f4b5`，包含 #47/#48。`git merge-base --is-ancestor ace24ec HEAD` 成功，`git merge --no-edit codex/spec-38` 返回 Already up to date。直接提交，不关闭 issue。所有行情、账户、委托和窗口能力均为隔离替身。

## 实现范围

- `execution_rules/selling.py` 使用本池同证券全部剩余 lot 的不含费本金均价；止盈 `>=`、止损 `<= -threshold`、最长持有 `>=`。按市场日历从实际成交日之后计数，停牌不停止计数；最长持有及定时到期事实持久锁存。多条件只形成一份计划，任一 lot 到期后计划覆盖本池全部可卖 lot。
- `portfolio/service.py` 仅分配目标池 T+1 lot；账户可卖扣除全部池的同证券卖出预占，不借外部或其他池份额。连续竞价买一乘滑点后向下到分并夹原生边界；集合竞价使用独立显式昨收折扣，缺配置不回退。数量、全部账户零股、单笔上限与 tick 消费 #45 `RuleRequest/evaluate_trade`，不复制市场表。
- `core/selling.py` 使持仓卖出独立于候选轮询。计划、委托身份、固定 lot 分配、份额预占与进度原子保存；发送前重新取得完整五秒账户覆盖、报价、规则，核对条件、价格、份额、当前配置、授权及暂停，变化整单阻止。验收后重验规则版本、边界及阶段。整个 sell 请求共用一个绝对 deadline，逐 lot、报价、账户及终端不重置。
- 共用 #47 SendGate 与可靠可能发送事实；提交 FAILED/UNKNOWN 零发送，UNKNOWN 或停止后保留预占，重开及完整历史空查询不补发。完整查询观察保存在 `TaskProgress.queries`，核算与撤单复用 #48 `prepare_order`、`query`、`cancel`。
- 卖出成交按原有序分配消费 lot，本金与含费成本分别以 ROUND_HALF_EVEN 到分，卖完释放全部残值。真实卖出金额及费用改变现金；只释放对应买入本金，盈利不改变配置预算。拒绝/已撤余量释放预占但保留本池卖出暂停；人工 `sell_resume(request_id, order_id)` 只接收原拒绝/已撤余量单，再查条件、价格及剩余份额，核对与恢复分开。
- DB7 显式保存卖出计划、分配、预占、lot 到期锁存及结构化卖出暂停。旧 DB6 或 TOML/DB 混配拒绝打开，文件不变；没有旧库导入、覆盖或兼容迁移。#50 的并行 schema 由集成者统一。

## TDD 与公开 seam

已确认 seam 为公开 `Application` 接收、执行、进度、账本、查询、撤单与人工卖出恢复，配临时 SQLite 和模拟终端。实际观察过缺 SELL 入口、缺卖出核算、缺 sell_resume、无盘口竞价阻断、账户份额短缺未暂停及验收后规则变化未阻断的红测试，并逐切片转绿。

`tests/core/test_selling.py` 58 项包括原卖出业务及独立边界：两池归属、多条件一次动作、跨日均价 8960/900 且仅前日 400 股可卖；10.04 不触发、10.06 触发；900 股本金 8910 卖 200 后剩 6930、含费成本剩 6933.89、余预占 700；卖 100 后撤余量剩本金 7920，人工用 9.80 卖剩 800；定时停牌/竞价缺配置/六秒报价重开锁存；连续 0.01% 得 9.99、100% 夹至原生 9.00；竞价昨收 10 折扣 2% 得 9.80 且无需盘口。

覆盖四市场最低/最大量端点、仅全部账户零股例外、跨池可卖扣预占、价格/条件/可卖/配置/暂停变化、慢验收与跨日、统一 deadline、停止、预占/可能发送/回执提交 FAILED/UNKNOWN（含实际已提交）、未知重开/跨日空历史、撤单回显后追加成交、缺费/低于卖出限价/重复冲突整体回滚。没有测试旧内部类或通过查询 SQLite 表旁路验证业务。

## 实际检查

使用主工作区 `.venv/Scripts` 工具，在本工作树运行。ruff 指定本仓库 `pyproject.toml`，避免读取宿主的额外规则。

| 检查 | 结果 |
| --- | --- |
| `ruff check acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal tests --config pyproject.toml` | 通过 |
| 同范围 `ruff format --check ... --config pyproject.toml` | 通过，110 个文件 |
| 同范围 `ty check ... --python <主虚拟环境 python.exe>` | 通过 |
| `ruff check backend --config pyproject.toml` | 108 个既存问题，未修改 backend |
| `ruff format --check backend --config pyproject.toml` | 43 个既存文件需格式化，未批修 |
| `ty check backend --python ...` | 通过 |
| `pytest tests/core/test_selling.py -q` | 58 passed |
| 买入/卖出/查询联合切片回归 | 134 passed（随后追加统一 deadline 用例） |
| `pytest -q` | 最终 659 passed、44 subtests passed，一条既存 Starlette 弃用警告 |
| clean-core `python -m unittest tests.core.test_workflow tests.core.test_replacements -q` | 16 tests，OK |
| `verify_architecture.py .` | 75 个根模块依赖方向通过 |
| `git diff --check` | 通过 |

完整首轮为 643 passed、44 subtests passed、5 failed，失败均为 DB6 硬编码断言；同步 DB7 并补 DB6 混配拒绝后最终完整重跑通过。迁入夹具中的第二池配置和重开断言插入位置错误已修正，不将早期失败描述为通过。

## #50 交接

- 合同：`SellPlan`、`LotAllocation`、`HoldingAge`、`SellingCapacity`、`SellItem` 位于 `contracts/execution_rules.py`；`SellReservation`、`Ledger.sell_reservations`、`HoldingLot.duration_due/timed_due`、`TradingPause.sell_only/order_id` 位于 `contracts/portfolio.py`。`OrderProgress.plan` 为 `BuyPlan | SellPlan`，卖单 `side=Side.SELL`。
- 单一核算入口仍为 `Portfolio.account_fill(ledger, plan, order_id, fill)`，同时支持买卖；核心统一去重后调用，不由恢复流程重新造 lot。`reserve_sell` 固定原分配；部分成交后 `SellReservation.allocations` 为有序剩余分配。
- 共享夹具为 `tests/core/test_selling.py` 的 `SellingScenario`、`selling_scenario(tmp_path, selling)`、`run_sell(app, request_id, pool_id)`、`publish_sell(...)`；可直接使用新格式合同和临时 SQLite 验证恢复，不需要真实账户或旧 ORM。
- #50 自有的人工/外部归属、可信基线、审计、备份恢复及通用解除暂停未在本票实现。合并顺序按 #49 后 #50，#50 合入后统一 DB 版本与映射，再跑完整回归。暂停字段 `order_id` 使可靠终态只解除本单可能发送约束，其他证券/账户暂停保留。
