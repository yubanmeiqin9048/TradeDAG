# #41 股池配置与完整候选批次验证

工作树 `C:/Users/zhang/Downloads/trading/.worktrees/issue-41`，分支 `codex/issue-41`。
起点 `8281953`，包含已验证 #40；交付前快进合入 `951646d`，包含 #42 和 #46。
已执行 ancestry 检查，起点与最新集成均为本分支祖先。Terminal 扩展接口沿用集成后的合同和替身签名。

## 实现与下游接口

- 同一 `Application` 提供 `save_pool(pool_id, PoolConfiguration)`、`get_pool(pool_id)`、
  `submit(OperationRequest(..., action=OperationAction.PULL_CANDIDATES))`、`run_next()` 和 `get_progress()`。
  构造不启动工作；拉取动作不会筛选、预占或调用终端。
- `ConfigurationSnapshot.configuration` 保存显式类型的完整业务形状：name、source、processing_order、
  polling_enabled/start/end/interval_seconds、sort、factors、buying、selling。买入费用、分配、槽位、滑点以及
  卖出比例、交易日数、定时条件均独立字段。金额为 Decimal 元，比例口径沿原管理配置。
- `PoolService(source, factors)` 注入 `CandidateSource` 与 `FactorConfigurationValidator.validate()`；
  因子定义存在性及参数合法性由注入合同负责，重复标识和非有限参数由股池基础校验阻止。
  #43 接入真实 registry；本票不实现内置因子、买卖算法或管理 HTTP。
- `PoolSource(SourceConfiguration(token), clock, transport=...)` 保留现有五个来源和
  `https://www.gushi.in/quant_api/v1/pools` 协议。凭据只在实现配置，快照不携带秘密或客户端。
  HTTP 超时为 15 秒；HTTP 错误、压缩错误及异常不回显底层文本，httpx URL 日志隐藏查询参数。
- `Candidate` 保留证券、名称与从 1 开始的来源顺序。六位代码不转整数，明确交易所；
  来源声明和代码前缀映射均不证明普通股票身份，返回 `confirmed=False` 和待核验原因。
  API 开盘字段不作为标准行情或排序依据，后续排序使用统一行情。
- `PoolDay` 分离原完整 `batch` 与最近 `latest`。待发布、有效空、失败和冲突独立表达；
  同日相同结果复用原批次 ID 与获取时刻，来源、证券或顺序变化保留原批次并报冲突。
  买入经股池装配时只消费已发布且最近状态有效的批次，不重新出票。
- 核心在日历返回后、来源返回后重新核验当前北京自然日；非交易日不回退。
  查询仅返回当前自然日记录，任务保留接收时快照；来源请求期间不持有业务写事务。
- SQLite 数据库版本升为 2，新增 `pool_days` 唯一股池/日期键，配置、候选名称与动作采用显式 JSON 映射。
  日期记录与任务进度共同提交；FAILED 与两类 UNKNOWN 保持原子结果且不自动重跑。
  不接旧链、不导入已有旧格式，版本不符仍保留原目录并要求显式初始化新目录。

## 实际 TDD 与检查

使用已确认的核心入口、SQLite 公开合同和 HTTP 传输边界，按缓存 TDD 技能垂直推进。
实际 red 包括缺完整配置类型、缺新 Adapter、买入仍取得独立批次、日历调用跨日后仍拉取；
补齐实现后对应行为通过。全部数据均为隔离 SQLite 和离线替身。

主仓库绝对路径 `.venv/Scripts` 工具，在本工作树实际执行：

- `python -m pytest tests/modules/test_pools.py -q`：43 passed。
- 合入 `951646d` 后 `python -m pytest -q`：357 passed、44 subtests passed；1 条既存 Starlette/httpx 弃用警告。
- `ruff check contracts core pools storage app market terminal tests`：通过。
- `ruff format --check contracts core pools storage app market terminal tests`：76 文件通过。
- `ty check backend contracts core pools storage app market terminal tests --python C:/Users/zhang/Downloads/trading/.venv`：通过。
- `python -S -m unittest tests.core.test_workflow tests.core.test_replacements tests.contracts.test_memory_storage -q`：22 tests，OK；关闭 site-packages 验证核心仍不依赖实现包。
- `ruff check backend`：108 项既存错误；`ruff format --check backend`：43 文件既存失败、12 文件通过，未批修。
- `git diff --check`：通过。

未连接真实选股来源、行情、账户或窗口，离线通过不代表真实来源及市场身份验收。
GitHub issue 保持打开，后续装配和发行布局继续由对应票承接。
