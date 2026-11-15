# #40 SQLite 新基线验证

独立工作树 `C:/Users/zhang/Downloads/trading/.worktrees/issue-40`，分支 `codex/issue-40`。
开始时 HEAD 与 `codex/spec-38` 均为 `f804734edddfcc975b2ffa512816c15ec75adb7e`，
已确认包含 #39。交付前执行 `merge --no-edit codex/spec-38`，结果为 Already up to date。

## 实现与边界

- `SQLiteStorage` 实现现有 `Storage` / `Transaction` 合同。任务、配置、计划、执行身份、预占、账本及成交证据在同一 SQLite 事务保存。
- 唯一 ORM 实体在 `storage/sqlite/models.py`；仓储对外只返回标准库合同值。`records.py` 是版本一字段的显式 JSON 映射，不动态发现类型或序列化插件。
- COMMITTED 只在实际 COMMIT 返回后报告；仍在事务且回滚确认成功时为 FAILED；连接失效、提交后回执丢失或无法确认回滚为 UNKNOWN。不重试发送、不推进业务状态或释放预占。
- `DataDirectory` 使用操作系统文件锁，构造不操作目录，显式 acquire 后独占；保留锁文件，关闭文件或进程退出释放锁。
- `initialize` 只接受空目录，创建新 `config.toml`、`trading.sqlite3` 及独立版本一基线。配置和数据库同时记录格式、配置版本、数据库版本与实例身份。`open` 检查组合、表结构、完整性及固定记录格式；旧格式、未知版本、损坏记录和不匹配组合保留并拒绝，提供中文重新初始化指引。
- 没有改动核心、行情或终端实现，没有增加 CLI 或第二条真实发送路径；备份恢复的完整能力由 #54 承接。

## 实际 red → green

父规格已确认存储与核心入口 seam，使用缓存 tdd 技能。按行为切片执行，实际观察到以下失败后实现并复验：

| 切片 | 实际 red | green 后的可观察行为 |
| --- | --- | --- |
| SQLite 闭环重开 | 缺少 app / SQLite 存储入口，无法收集 | 关闭重开保留任务、原快照和预占；成交现金 8998 元、成本 1002 元；重复请求和成交只产生一次动作及入账 |
| 实际 COMMIT 不确定性 | 驱动断连后读取事务状态抛异常 | 驱动提交前断连、提交后回执丢失均返回 UNKNOWN，持久结果全有或全无 |
| 操作身份唯一性 | 内存与 SQLite 均允许同操作身份进入其他请求 | 两种实现复用合同，拒绝跨请求复用和替换原操作身份 |
| 未知记录格式 | 版本匹配但配置／账本为未知结构仍能打开 | 打开时拒绝，原文件不变并给出中文初始化指引 |

其他验收通过公共存储与核心入口观察：退出及显式回滚、任务顺序、暂存不可见、配置激活不改旧快照、真实唯一约束 flush 失败共同回滚；准备／可能发送／回执保存各间隙的 FAILED 与两类 UNKNOWN；成交去重、任务状态、份额及预占共同提交；跨日重开无外部记录保留预占；候选、行情、账户、发送和查询期间独立 SQLite 写连接均可提交；同进程及子进程目录独占、子进程异常退出后释放。

驱动故障仅在测试中替换 `sqlite3.dbapi2.connect`，实际执行 SQLite COMMIT 或关闭驱动连接后抛错；产品无故障注入开关。修改的内存替身继续复用相同断言。

## 实际检查

工具均取自主仓库绝对路径 `C:/Users/zhang/Downloads/trading/.venv/Scripts`：

- `ruff check contracts core storage app tests`：通过。
- `ruff format --check contracts core storage app tests`：48 文件通过。
- `ty check backend contracts core storage app tests --python C:/Users/zhang/Downloads/trading/.venv`：通过。
- `python -m pytest tests/contracts tests/modules tests/app -q`：41 passed，10 subtests passed。
- `python -m pytest -q`：249 passed，44 subtests passed；1 条旧 FastAPI/Starlette TestClient 弃用警告。
- `python -S -m unittest tests.core.test_workflow tests.core.test_replacements tests.contracts.test_memory_storage -q`：22 测试通过，关闭 site-packages，核心不依赖 SQLite/ORM。
- `ruff check backend`：108 项既存错误，未修改旧文件。
- `ruff format --check backend`：43 文件既存不合格，12 文件通过，未修改旧文件。
- `git diff --check`：通过。

均使用隔离临时目录和离线能力；未读取真实现场、登录来源或发送真实委托，未操作 GitHub 状态。

## 后续装配约定

- `DataDirectory(path).acquire()` → `SQLiteStorage.initialize(path, snapshot, ledger)` 或 `SQLiteStorage.open(path)`。首次初始化是显式操作，打开缺失数据库不会隐式新建。
- 装配必须先持有目录锁，在所有工作实际退出后先 `storage.close()`，再 `directory.close()`；超时在途时保留二者。存储不承担运行器的授权复位或旧队列恢复策略。
- 新配置根字段 `format`、`configuration_version`、`database_version`、`instance_id` 必须由后续 TOML 总表保留；新实现配置可按模块增加分段。
- 当前记录仅承载 #39 已有合同。后续行情／终端合同新增持久字段时，在存储内部显式扩展字段映射并按新格式版本演进，不能默默丢弃新证据；不接旧迁移链。
- #55 发行切换须包含根 storage/app 包及 `storage.sqlite.migrations`，沿父票统一更改包发现与检查入口；本票未提前更改旧打包目标。
