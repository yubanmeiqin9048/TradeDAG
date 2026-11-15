# #45 规则与独立验收验证

工作树 `.worktrees/issue-45`，分支 `codex/issue-45`，起点与集成 tip 均为
`d0d13766fc643de3cd97a9976c36d65a7fc6c2f4`（含 #44）。
`git merge-base --is-ancestor d0d1376 HEAD` 返回零。收尾显式执行
`git merge codex/spec-38` 并再次检查最新 tip 的祖先关系。

## 实现与交接接口

- `MarketRulesService.phase` 实现 `contracts.market.PhaseResolver`，统一行情可直接注入同一实例。
  北京时间阶段保留旧左闭右开时段、集合竞价禁撤端点、午休及开盘间隙语义。
- `TradeRules.evaluate_trade(RuleRequest)` 消费标准 `QuoteResult` 与 `RuleInputs`，
  分别返回 `data_valid`、`inputs_sufficient`、`applicable`、阶段、价格边界和数量约束。
  三路行情年龄闭区间 `[0,5]`；价格正数、有限、分档，边界含端点。
  四板块数量及账户全部零股卖出例外沿用旧行为，不进行预算、滑点计算或拆单。
- 同日边界、IPO 与权息分别要求绑定证券/日期的原生或独立依据。
  未知事件不能变成无事件，SDK helper 不能自证规则权威；本票不猜测涨跌停比例。
- `IndependentAcceptance.evaluate(AcceptanceRequest)` 绑定实际实现身份、精确版本、能力、
  交易所/板块、日期闭区间、账户、规则版本与日期推导路径，逐项输出支持、当前可用和验收结论。
  规则结果保留实际消费的来源/SDK 版本/推导路径，不能用另一份已验范围替换。
  查询、提交、撤单、恢复各自要求独立证据；查询和恢复不依赖无关行情，撤单不要求盘口。
- 验收记录保留 `evidence_id/scope/key/item/result/verification/version/reference/notes/verified_at`
  供后续 management 显式转换，补充类型化实现、能力、适用范围、独立来源和核验者。
  离线、模拟、Adapter 自我声明、未来记录、版本或范围不匹配均不能开放生产。
  后续失败记录撤销同范围先前通过。
- `contracts.storage.AcceptanceReader/AcceptanceStorage/AcceptanceTransaction` 提供独立类型化入口。
  `SQLiteStorage.acceptance_records/acceptance_transaction` 复用短事务提交可靠性，
  `acceptance_records.py` 独立固定映射，不修改通用 `records.py`。
  新表位于唯一 ORM 定义文件 `models.py`，新库版本从 2 改为 3；并行 #43 合并时须协调版本。
  重开检查映射与主键身份，重复一致幂等、不同内容冲突、未提交回滚，提交失败/不确定不报告成功。
- 现有最小 `MarketRules.evaluate(MarketSnapshot)` 与 `Acceptance.check(...)` 缺少完整输入时明确阻断。
  #47 应使用完整合同关联动作、计划和实际终端能力，在核心强制检查发送前顺序；
  本票没有修改 workflow、买入实现、行情具体实现、因子、HTTP 或程序装配。

## 实际执行

使用主工作区项目虚拟环境，所有数据与 SDK 响应均为隔离夹具。
TDD 红绿依次覆盖缺规则模块、缺完整规则入口、缺验收模块与缺存储入口。

- `ruff check contracts core market market_rules acceptance storage app terminal pools tests`：通过。
- `ruff format --check contracts core market market_rules acceptance storage app terminal pools tests`：89 文件通过。
- `ty check backend contracts core market market_rules acceptance storage app terminal pools tests --python C:/Users/zhang/Downloads/trading/.venv`：通过。
- `python -m pytest -q`：463 passed、44 subtests passed；1 条既存 Starlette 弃用警告。
- 最后整理导入后再次运行三个新增测试文件：83 passed。
- `clean-core/Scripts/python.exe -S` 导入 contracts、规则与验收服务：通过，不加载第三方依赖。
- `ruff check backend`：108 条既存错误；`ruff format --check backend`：43 文件既存失败、12 文件通过。
- `git diff --check`：通过。

没有真实联网、窗口操作或账户操作。测试中的类型化现场通过记录仅是准入分支夹具，
不代表真实来源、市场或 Windows 验收通过；实际证据仍须独立采集和复核。
没有关闭 GitHub issue。
