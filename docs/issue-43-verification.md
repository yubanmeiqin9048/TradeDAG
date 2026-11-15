# #43 因子与完整筛选验证

工作树 `.worktrees/issue-43`，分支 `codex/issue-43`，基点 `d8b5292`。
已确认基点 ancestry，并快进合入最新集成 `d0d1376`（含 #44）；
`git merge-base --is-ancestor codex/spec-38 HEAD` 返回零。

## 实现与下游接口

- `FactorRegistry(directory=None)` 显式启动加载一次，提供只读 `definitions`、脱敏 `failures`，
  实现 #41 的 `FactorConfigurationValidator.validate()`。装配时注入
  `PoolService(source, registry)`；保存失败不激活版本，禁用项可无参数。
- 内置和可信本地共用 `contracts.factors.FactorDefinition`：标识、名称、
  `validate_parameters(mapping)`、`requirements(mapping) -> FactorRequirement`、
  `evaluate(FactorInputs, mapping) -> FactorValue`。本地文件导出 `FACTOR`；
  只在显式 registry 构造时读取，不热加载、不在线编辑、不承诺安全沙箱。
  该合同禁止因子联网、调用终端及修改外部状态；仅传只读数据和参数，不传客户端。
  单文件加载失败保留无关定义，重复标识的同名定义全部失效。
- `ScreeningService(registry, clock, calendar_start=..., timeout_seconds=...)` 实现已有
  `Screening.screen(context, batch, snapshot, market)`。下界及总预算显式配置；
  消费 #42 `HistoryRequest/HistoryResult` 和 #44 `UnifiedMarket.opening()`。
  历史最大窗口及字段并集每证券请求一次；单项只消费自己的后缀窗口，缺日、停牌不向前凑。
- 七项保留原公式和单位：量比及累计涨幅 `>=`，昨日/开盘涨幅 `<=`；
  均线偏离、日均金额、区间振幅均闭区间。金额指标为元，配置区间为万元。
  有效昨收、逐日 OHLC 调整和公布涨幅校验沿原业务断言；参数和指标均要求有限 Decimal。
- `OperationAction.SCREEN_CANDIDATES` 经同一 `Application.submit/run_next/get_progress` 执行，
  只消费当天已发布完整批次，返回前重验日期。没有批次时阻断；筛选动作不预占或发送。
  全候选、全启用项按配置顺序执行，不短路；淘汰优先，其次不可计算，否则通过。
  无启用项全部通过，单股票单项异常不影响后项及其他股票。
- `TaskProgress.screening.context` 保留 operation/request/pool/date/batch/configuration_version/snapshot_id。
  `FactorResult` 保留参数、指标、比较、原因、`input_dates`、原始 `history`、`calendar`、
  `history_issues` 及完整 `opening`。日线证据原生源时刻为空时保持为空。
  开盘项的 `opening_version` 属性返回 `opening.version`，供 #47 排序和发送前重算关联；
  本票不实现这些买入规则。不使用候选报价回退，不对固定开盘套实时五秒期限。
- SQLite 显式序列化上述字段及组成价格、证据、冲突观察值、SDK/获取版本。
  本票独立基线数据库版本为 3；与 #45 集成后的基线统一为 4，拒绝两种旧 DB3
  并保留原目录，不增加旧链兼容。集成验证见 `docs/issue-45-verification.md`。

## 实际验证

按缓存 TDD 技能和已确认的核心/SQLite seam 垂直推进；实际 red 包括缺模块、
开盘无统一输入、缺日证据未保存及无效价格仍让历史因子通过。
所有数据均为隔离 SQLite、可控时钟、统一行情及终端替身。

主仓库 `.venv/Scripts` 在本工作树执行：

- `python -m pytest tests/modules/test_factors.py -q`：52 passed。
- `ruff check contracts core factors pools storage app market terminal tests`：通过。
- `ruff format --check contracts core factors pools storage app market terminal tests`：84 文件通过。
- `ty check backend contracts core factors pools storage app market terminal tests --python C:/Users/zhang/Downloads/trading/.venv`：通过。
- `python -S -m unittest tests.core.test_workflow tests.core.test_replacements tests.contracts.test_memory_storage -q`：22 tests，OK。
- `ruff check backend --statistics`：108 条既存错误；`ruff format --check backend`：43 文件既存失败、12 文件通过，未批修。
- 完整 `python -m pytest -q`：432 passed、44 subtests passed；1 条既存 Starlette/httpx 弃用警告。
- `git diff --check`：通过。

未访问真实来源、行情服务器、账户或交易窗口；离线验证不表示生产验收通过。
没有修改 market 具体实现、管理 HTTP 或 #47 买卖规则；未关闭 GitHub issue。
