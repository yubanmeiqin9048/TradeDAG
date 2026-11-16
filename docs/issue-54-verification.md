# #54 新格式停机维护与恢复补核验证

2026-11-16，独立工作树 `C:/Users/zhang/Downloads/trading/.worktrees/issue-54`，分支 `codex/issue-54`。起点 `65d0c03824b5e67d10b74d3116ce75a3cad643b6` ancestry 已确认，读取本工作树 AGENTS 及共享 ticket54/spec38/spec17/decision35/36/37、维护/恢复研究、回归缺口、typed seams、写入范围与 TDD/tests/mocking。只运行隔离 SQLite、可控时钟、模拟 SDK 和子进程；没有操作真实账户、联网行情、推送或关闭 Issue。

## 实际实现

- 根 CLI 的 `backup/restore/migrate` 默认构造 `app.maintenance.MaintenanceService`，不装配 Runtime 或 SDK；与运行同用 DataDirectory 操作系统目录锁。
- 初始化、普通存储打开及 Runtime 均拒绝 `maintenance.json`，不自动删除。初始化在 DB/config 间持久保存实例、版本及精确 size/SHA256 配对清单并 fsync；恢复 staging 完成后先 fsync，再持久清单，逐文件替换，最终精确核验后才移除 guard。
- 仅接受 `local-trading-backup-v2`；固定文件集合为 `config.toml`、`trading.sqlite3` 和 manifest。版本、实例、完整性、文件大小/哈希及 payload 均校验；manifest 不含秘密配置字段。副本、staging、forensic 与秘密配置使用当前用户私有权限。
- 恢复前保存一致副本；当前损坏时保存 DB/WAL/SHM/config/guard 原始字节与明确不可恢复的 forensic 清单。权限和保护副本失败禁止替换。坏备份不覆盖当前字节并保留 guard。恢复保留未决/受理/部分成交、撤单、lot、本金、实际费、预占、暂停、坏证据审计、行情缓存和 quota，自动买卖关闭，新增恢复来源及账户暂停。
- `Application.catch_up` 实际进入同一串行 RecoveryService：完整新鲜账户与历史、精确确认差异、已核验逐笔不得缺失/改写、原单统一核算、外部身份幂等、同日先验证卖出再计买入；总量一样仍须完整逐笔。只清除有证据证明的证券差异。成功仍须独立 resume；同 ID 成功/失败审计均持久防重，提交失败/不确定按可靠读取审计判断。

## #54 独立版本矩阵

本独立阶段当前为 DB11（recovery_version=2），配置版本仍 1。表列矩阵固定写在 `storage/sqlite/migrations/upgrade.py`，不从当前 ORM Base 推导历史结构。普通 open 不迁移，迁移只在副本 staging 进行，旧 backend/Alembic/备份格式不导入。

| 来源 | 精确结构/记录 | 实际转换 |
| --- | --- | --- |
| DB8 | 七表：identity/configurations/tasks/ledger/recovery/pool_days/acceptance；配置9项、request6项、task15项；恢复无 recovery_version | 新建 market_cache 和 baostock_quota，再按下两行转换 |
| DB9 | 上述加两张缓存/配额表，配置9/request6/task15；原恢复结构 | 当前及任务嵌套配置增加 saved_at=None/history=[]；request 增 target=None；task 增 created/updated/error=None、running=False、account=None |
| DB10 | 九表；配置11/request7/task20；原恢复结构 | 增 recovery_version=2、来源账户/私有现场标识、精确差异原单引用与可靠任务 |
| #54 DB11 | 九表；配置11/request7/task20；recovery_version=2 | 当前版本，只校验，不重标旧标签 |

所有版本先逐 record 校验嵌套合同并重编码比对，再允许备份及变更；多余表、错标签、坏配置/任务嵌套在 mutation 前拒绝。旧坏方向 None 和 raw 无效状态保留为失败证据，不能反序列化成有效交易。

按最新协调安排，#54 先以独立 DB11 干净提交交付 freshmerger；#53 随后合最新集成统一 DB12，并明确区分 #53 DB11（scheduler 表、原恢复）和本票 DB11（无 scheduler、恢复v2），拒绝交叉伪标签。这是 #53 后续合并工作，本报告不声称 DB12 已实现或验证。

## 实际检查记录

工具均来自主项目 `.venv/Scripts`；worktree 没有独立 `.venv`，ty 用 `--python C:/Users/zhang/Downloads/trading/.venv/Scripts/python.exe`。根目标为 contracts/core/pools/factors/market/market_rules/portfolio/execution_rules/terminal/storage/acceptance/app/management/cli.py/tests。

| 检查 | 实际结果 |
| --- | --- |
| 根 ruff check | 通过，退出0 |
| 根 ruff format --check | 150 files，退出0 |
| 根 ty check | 通过，退出0 |
| 最终完整 `pytest -q` | 831 passed、44 subtests、1 既有 FastAPI/httpx 弃用提示，128.89秒，退出0；覆盖全部最后小改 |
| 最终相关维护/补核/HTTP/CLI | 50 passed、1既有提示，退出0；包含小改后恢复原guard保留断言 |
| `verify_architecture.py <worktree>` | 97根模块，导入方向与合同图通过，退出0；本阶段保留 backend，不使用 --final 冒充最终发行 |
| clean-core `python -B -m unittest tests.core.test_workflow tests.contracts.test_memory_storage tests.core.test_replacements -q` | 22 tests，OK，退出0 |
| 仓库外 clean-core `verify_complete_core.py <worktree>` | 20 passed/0 failed，八项实现依赖及 pytest/Pydantic/uvicorn 等均缺失，退出0 |
| AGENTS 旧 `ruff check backend` | 108 既有错误，退出1；未改旧文件 |
| AGENTS 旧 `ruff format --check backend` | 43 既有文件未格式化，12已格式化，退出1 |
| AGENTS 旧 `ty check backend` | 通过，退出0 |

完整输出保存在 `docs/issue-54-checks/`。维护公共 CLI/SQLite/Core 测试覆盖实际 backup→修改→restore→重开、错误清单七类、坏当前 forensic 原字节、真实 Windows DACL、权限先于秘密复制、进程持锁拒绝第二维护、init 写 config 前强退、restore 换 DB 后换 config 前强退与显式继续、DB8/9/10 转换与伪标签/坏嵌套拒绝、DB9 任务与坏审计迁移、200股部分成交只核一次、外部已反映身份不二加、only-proven 清差异、实际 fill day 先卖不能借后买、失败/不明提交的持久审计。

## 发行与验证边界

#55 未开始，按用户指令完成 #53/#54 后停，明确继续才可进行发行工作。本票不修改发行配置或旧目录。未做真实终端、真实行情、外部服务验收，production 所有既有独立验收和保守准入仍有效。

## 独立交付

实现提交 `c7a207cbe5a70d8d3a7cc759308687b39f5ef805` 后，补充保留原中断 guard 的私有字节副本、优先沿用可靠恢复来源账户身份，以及共享 Core.catch_up 返回 ReconciliationAudit 的准确合同；恢复相关50项、根ruff/format/ty、架构97模块、clean22与完整Core20组合均重新执行通过。最终完整pytest为831 passed/44 subtests，退出0。最新集成仍为指定基点 `65d0c03`，本票不等待/实现 #53 算法，不操作 #55；freshmerger先集成本票，再由 #53 统一DB12并完整回归。
