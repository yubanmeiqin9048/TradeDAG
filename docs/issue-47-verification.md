# #47 完整批次买入与可靠发送验证

2026-11-16，在 `codex/issue-47`、基线 `85adadfaa37772ff09495d66a9f5b752a49b9cdd` 上实施。完成前核对 `codex/spec-38` 仍为该提交，且在本工作树 ancestry 内。全部外部能力使用隔离替身，不连接真实行情、账户、窗口或委托，不关闭 issue。

## 实现范围

- `execution_rules/buying.py` 消费完整筛选批次，先完成全股资格和稳定排序，再固定金额；逐股返回计划或跳过解释。现金均分按完整合格批次，槽位按配置预算除以槽位数；数量扣费后按市场步长向下取整，最低量及单笔上限包含端点。失败后不缩量、不重分、不借其他股池预算。
- `portfolio/service.py` 将持续买入本金与含费成本分开；账户现金扣除全股池预占，全账户持仓和未决证券防重。实际成交生成含真实成交日、执行身份和本金的不可变 lot，余量本金和费用分别保留。
- `core/workflow.py` 保存完整 `buy_items` 和逐单 `OrderProgress`；完整批次、计划、预占、委托身份及进度共同提交。发送前重算因子、复核完整开盘版本，并重新取得账户资金及持仓覆盖、quote、原生或独立 `RuleInputs`、`RuleRequest/evaluate_trade` 和 `AcceptanceRequest/evaluate`。
- `core/input_market.py` 让一轮因子与排序共用完整 `OpeningResult`，发送重验另起输入轮；未确认开盘不回退候选附价，同值稳定保留来源顺序。
- `core/send_gate.py` 与共享 lifecycle 合同提供停止和发送放行的同一同步机制。短事务复核当前日期、批次、配置、授权代次、暂停、证据年龄和预占，可靠保存可能发送时间及暂停后才调用终端。FAILED/UNKNOWN 零调用；回执保存失败保留旧事实和预占，不继续第二单。
- 人工一次请求与自动触发以不可变 `OperationTrigger` 区分，自动关闭时人工仍完成所有交易检查；模拟与生产以 `ExecutionMode` 显式注入，生产不能使用旧 `Acceptance.check` 或模拟证据放行。
- 共享合同字段使用显式 JSON 映射，当前数据库版本由 DB4 升至 DB5；TOML 和数据库 identity 共用版本常量，旧 DB4 及版本不匹配明确拒绝打开并保持原文件逐字节不变。
- 存储和内存替身共用不可变执行事实校验，已保存的逐单 identity、计划、可能发送事实及发送证据不可抹除。

## TDD 与业务验证

测试 seam 沿用已确认的公开 core 入口，配临时 SQLite、可控时钟和模拟终端。先观察红测试，再实现最小切片；整批发送、全账户持仓、后续候选继续、慢验收过期、逐单核算和事实不可抹除均实际观察过失败并转绿。

`tests/core/test_buying.py` 共 33 个参数化用例，独立数值包括：10000 元预算两股各分配 5000 元，固定 400 股、单份预占 4005 元；同样 2015 元在主板/创业板为 200 股，在科创板/北交所为 201 股；科创板低于最低量不把分配重给另一股；滑点 0.01% 向上得到 10.01 元、20% 夹至原生上界 11 元；两单实际本金分别 3960 元、含费成本 3962 元，现金 2076 元。

覆盖准备及可能发送提交 FAILED/UNKNOWN（包含实际已提交但回执未知）、停止先于放行、回执保存失败、SQLite 重开零补发、完整开盘修订、模拟证据生产阻断、最新现金不足、市场数量边界、持续本金/槽位、跨池现金预占、逐单成交去重/lot 和 DB5 格式拒绝。原核心替换测试及 SQLite 外部调用期间独立写事务测试继续通过。

## 实际检查结果

使用主工作区 `.venv/Scripts` 中的工具，在本工作树执行：

| 检查 | 结果 |
| --- | --- |
| `ruff check acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal tests` | 通过 |
| `ruff format --check acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal tests` | 通过，105 个文件格式正确 |
| `ty check acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal tests --python <主工作区虚拟环境 python.exe>` | 通过 |
| `ruff check backend` | 失败，108 个既存问题，与基线一致；未修改 backend |
| `ruff format --check backend` | 失败，43 个既存文件，与基线一致 |
| `ty check backend --python <主工作区虚拟环境 python.exe>` | 通过 |
| `pytest -q` | 最终 557 passed、44 subtests passed；一条既存 Starlette 弃用警告 |
| `git diff --check` | 通过 |
| 上下文 `verify_architecture.py .` | 通过，72 个根模块的合同／核心／实现依赖方向符合约定 |

完整测试首轮因旧 flush 故障夹具复制了另一任务的逐单事实而失败；调整夹具让其继续检验数据库唯一约束回滚后，最终完整重跑通过。未将首轮失败描述为通过。

## 后续接口

- #48 从 `TaskProgress.orders`、`OrderProgress.possibly_sent_at/send_evidence`、`Reservation.principal/fee` 和现有精确外部引用承接完整查询、撤单状态与持久证据。此票只把已有买入核算扩至全部订单，不实现完整 query/cancel 生命周期。
- #49 消费 `Holding.principal` 与 `HoldingLot.filled_on/principal/cost`，继续扩展卖出份额分配和实际成交核算；不从汇总持仓反推成交日。
- #51 复用 `contracts/lifecycle.py` 与同步 `SynchronizedSendGate`，承接完整在途托管和程序生命周期。本票不新增 app 运行模块，可能发送事实与暂停仍须通过后续可靠核对处理。
- `RuleInputProvider` 是本票最小证据注入合同，生产原生或独立证据 provider 的真实接管留给显式装配和实际验收。
