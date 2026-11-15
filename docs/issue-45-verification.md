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
  新表位于唯一 ORM 定义文件 `models.py`，本票独立基线从 DB2 改为 DB3；与 #43
  集成后的基线统一为 DB4，两种旧 DB3 都保留现场并明确拒绝，不自动迁移。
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

## 与 #43 集成后的 DB4 验证

本次以集成 `ee8b864e6e951dbb92662cc3bc1c293ee135130a`（#43）为第一父提交，
执行 `git merge --no-ff --no-commit 20bfbcf8fb545b0c88ecbe0f0e4d20101cd6f4fa`。
合并前主目录 clean，Git 无文本冲突；两票各自从 DB2 升至 DB3，却分别改变筛选记录
与新增验收表，故显式将组合基线提升为 DB4，不能因版本号相同而接受旧现场。

- `storage.config.DATABASE_VERSION` 为 4；初始化 TOML、数据库 identity 与打开校验
  均使用同一常量，配置格式版本继续为 1。
- 唯一新基线脚本 `storage/sqlite/migrations/v0001.py` 按当前 ORM 定义建立六张业务表，
  同时包含完整筛选记录及 `acceptance_evidence`；脚本编号不表示数据库版本。
  只有显式空目录初始化调用该脚本，普通打开不建表、不迁移。
- `tests/modules/test_storage_schema_integration.py` 使用隔离夹具重建两票 DB3 的差异：
  #43 有完整筛选证据但无验收表；#45 有验收表但因子记录仍为旧七字段。
  两者在 TOML／identity 为 `(3,3)`、`(4,3)`、`(3,4)` 以及仅改标签的 `(4,4)` 时
  均明确拒绝并给出中文保留现场及重新初始化指引，文件集合和字节内容保持不变。
- 同一 DB4 库保存历史、日历、固定开盘与独立验收证据，关闭重开后合同值完全一致；
  已提交的类型化验收结果仍可查询，普通打开和关闭不改写文件。

2026-11-16 在主目录项目虚拟环境执行：

- 新测试在升级常量前实际出现 `assert 3 == 4`，升级后相关存储／因子回归
  `python -m pytest tests/modules/test_storage_schema_integration.py tests/modules/test_storage_initialization.py tests/modules/test_acceptance_storage.py tests/modules/test_factors.py tests/modules/test_sqlite_storage.py tests/contracts/test_sqlite_storage.py -q`：98 passed、5 subtests passed。
- 全部现存根职责包和测试
  `ruff check contracts core factors pools storage app market terminal acceptance market_rules tests`：通过。
- 同范围 `ruff format --check`：97 files already formatted。
- `ty check backend contracts core factors pools storage app market terminal acceptance market_rules tests`：通过。
- 完整 `python -m pytest -q`：524 passed、44 subtests passed，耗时 65.67 秒；
  1 条既存 Starlette/httpx 弃用警告。
- `ruff check backend --statistics`：108 条既存错误；`ruff format --check backend`：
  43 文件既存失败、12 文件通过；没有批量修改旧文件或新增检查豁免。
- `.windows-validation/spec-38/clean-core/Scripts/python.exe -S -m unittest tests.core.test_workflow tests.core.test_replacements tests.contracts.test_memory_storage -q`：22 tests，OK。
  此环境确认没有 SQLAlchemy、Alembic、FastAPI、APScheduler、httpx、BaoStock、eltdx、pywinauto；
  共享合同、核心、市场规则与验收服务导入通过。
- 外部只读 `spec-38/verify_architecture.py`（按规范检查初始化副作用，允许普通定义导入）：
  65 个根 Python 模块通过，未为审计移动算法文件。
- `git diff --check` 与 `git diff --cached --check`：通过。

本次没有扩展 #47 workflow、真实发送、管理入口或其他业务，没有关闭 issue、推送或清理工作树。
已有两类 DB3 必须保留并使用新的空目录初始化，不能改版本标签后继续用。
所有验收通过记录仍是测试夹具，不代表真实来源、市场规则或 Windows 现场已验收。
