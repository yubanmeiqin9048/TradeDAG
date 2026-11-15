# #38 交易业务断言迁入

基线：`3b6e154f30ae395d642202c9ca61d2776f5692ab`。sidecar 分支为
`codex/spec-38-trading-regressions`，通过 `git merge-base --is-ancestor` 确认基线 ancestry。
完成前 fast-forward 合入最新 integration `50ffef0380893cc0d8dc1c0b187d753ff69a0ff2`，
再次确认其 ancestry；使用当前 DB9，没有固化旧 schema 版本。
仅新增本说明与 `tests/core/test_trading_regressions.py`，不修改产品代码或既有测试。

依据共享 `final-regression-gaps.md` 最后 #39–#50 清单、#17/#38 规格及卖出／恢复业务笔记，
测试经 `Application.submit/run_next/query/query_account/reconcile_external` 观察真实
BuyingService、SellingService、PortfolioService 和临时 SQLite 的行为。
行情、候选、筛选、时间、账户和终端均为可控离线替身；复用既有公开场景夹具。
外部核对用例的系统买入由公开 Core 发送与查询产生，不手工写入任务或数据库列。

## 已迁入断言

| 用例 | 保留的业务结果 |
| --- | --- |
| 非零过户费 | 佣金率 0.0003、最低佣金 5 元、过户费率 0.00001；每项本金 4000 元、费用 5.04 元。两项本金预占 8000 元、费用 10.08 元、池剩余本金 2000 元；账户可用 30000 元、未预占 21989.92 元。受理不算成交，重开与同请求不重发。 |
| 首次坏报价 | 首只候选在固定分配前排除，另一只 allocation=10000 元、quantity=900 股；区别于计划固定后报价失效而保持 400 股的既有用例。 |
| unknown 跨池 | pool-1 同证券可能发送后超时，状态 unknown、本金预占 9000 元、跨池证券暂停。SQLite 重开后 pool-2 同证券阻断，累计仅一次模拟发送。 |
| 取消缺逐笔 | 原 900 股订单显示 cancelled，累计 100 股／1000 元、取消 800 股，但 fills 为空；公开查询拒绝核算，原受理状态及 9000 元本金预占保留，持仓／成交／现金不变，原始观察与暂停持久化。 |
| 单笔上限 | 创业板 300001，预算 4000000 元、账户可用 5000000 元、价格 10 元；扣费后数量超过单笔上限，整份计划阻断，零预占／零模拟发送，不拆单。 |
| 卖出槽位 | 本池唯一槽位在 900 股卖单 active 时仍占 1，另一证券买入因槽位满阻断；完整成交后占 0。重开后新证券可买 900 股，另一池本金 8910 元保持。 |
| 开盘排序与前日持仓 | 3% 排在 2% 前，两项 2% 保来源顺序且指标统一为 opening-1。前日持仓本金 4000 元占一槽，3 槽仅余两槽；实际发送 000003、000001 各 400 股，000002 阻断，剩余本金 3000 元。 |
| 外部真实证据不足 | 人工声明仍为 BUY；分别注入终端真实 side=None、终端重复同 fill、history.complete=false。预期均失败且不修改系统现金／持仓／lot／逐笔／归属，保留真实坏证据、失败审计与证券暂停，重开仍可查。 |

金额与槽位从 Core 返回的账本合同汇总，期望值取独立业务算例；不调用内部容量计算作为断言。
没有 xfail、skip 或按实现输出计算的预期值。

## outstanding-gaps

### 已复现产品缺陷：终端成交缺方向无法保存失败审计

复现用例：
`test_unproven_terminal_external_fills_fail_atomically_and_keep_the_original_evidence[missing_terminal_side]`。

具体夹具：

1. 2026-11-16、账户 offline-account，先通过 `query_account` 确认完整同日空历史可信边界。
2. 通过公开 `submit/run_next` 买入 000001 共 900 股；真实逐笔本金 8910 元、费用 5 元，经 `query` 完成核算。
3. 人工外部声明 BUY 100 股／1000 元／费用 5 元、成交号 unproven-external；终端实际返回同一逐笔，但 `side=None`，账户总量 1000 股、可卖 100 股，历史仍完整。
4. 调用 `reconcile_external`，预期 failed 审计，账本不变、expected=900、external=0、observed=1000，证券 unresolved／暂停及真实坏证据持久化。

实际：`core/reconciliation.py::validate_external_fill` 正确抛出 ContractViolation。
错误处理 `core/recovery.py::RecoveryService._risk` 保存原始 observation 时，经
`storage/sqlite/recovery_records.py::dump_recovery` → `storage/sqlite/records.py::_query` → `_fill`
直接访问 `value.side.value`，抛出 `AttributeError: 'NoneType' object has no attribute 'value'`。
失败审计与风险暂停事务未提交。此为真实坏证据保留路径的产品缺陷，不是成功核算逻辑错误。
本 sidecar 按授权保留失败断言并报告主代理；产品修复需同时考虑真实原始证据的编码／重开读取，不能替终端补 BUY。

### 两池配置顺序竞争未迁入

用户限定“仅若公开测试已有支持再必要新增”。当前公开 Core 用例未支持配置顺序的双池队列竞争，
`Application.run_next` 按提交顺序推进；故不新增未授权的产品修复或把先提交 a 改写为该业务已验收。
仍待最终 owner 验证：账户现金 6000 元，a/b 各预算 5000 元，b 先入队仍应 a 先预占 4000 元，
b 保原 400 股计划、因现金不足阻断，不缩量。

买单 order_retry 属 #52，quota/cache 属行情 retention sidecar，均不在本文件重复实现。

## 验证事实

检查使用主项目 `.venv/Scripts` 下的工具，工作目录为本 sidecar；根包范围为
`acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal tests`。

| 实际执行 | 结果 |
| --- | --- |
| 新文件 `pytest tests/core/test_trading_regressions.py -q --tb=short` | 初次、DB9 后合和最后类型修正后均 **9 passed / 1 failed**；唯一失败为上列缺方向产品缺陷。 |
| 相关 `pytest tests/core/test_trading_regressions.py tests/core/test_buying.py tests/core/test_selling.py tests/core/test_reconciliation.py tests/core/test_external_reconciliation.py -q --tb=short` | DB9 后合 **168 passed / 1 failed**，19.61 秒；同一缺方向失败，其余既有与新回归通过。 |
| 根包 `ruff check` | 通过。 |
| 根包 `ruff format --check` | 通过，133 文件。 |
| 根包 `ty check --python <主 .venv python.exe>` | 最终通过。首轮新增测试有 3 处 BuyPlan/SellPlan 联合类型诊断，已用明确 BuyPlan 断言收窄后复查。 |
| `ruff check backend` | 108 条既存问题；未修改旧文件。 |
| `ruff format --check backend` | 43 个既存文件需格式化、12 文件通过；未批量格式化。 |
| `ty check backend --python <主 .venv python.exe>` | 通过。 |
| 共享 `verify_architecture.py .` | 通过，86 个根模块，合同运行导入无环。 |
| `git diff --check` | 通过。 |

本次仅测试和说明迁入，按用户要求未运行 full pytest；留给主代理最终集成统一执行。
没有产品修复、网络请求、推送、关票或实际交易。
