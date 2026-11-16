# #54 停机维护与 #53 集成验证

2026-11-16，工作树 `C:/Users/zhang/Downloads/trading/.worktrees/issue-54`，分支 `codex/issue-54`。原基点 `65d0c03824b5e67d10b74d3116ce75a3cad643b6` ancestry 已确认。本次合入指定 main `9b2039dbd11fbdea0dad22f9878b9307dae59319`（包含 #53 `7e624b705bb162aef170fb46c91d25c7588822ac`），统一 **DB12**。独立 #54 提交为 `c7a207cbe5a70d8d3a7cc759308687b39f5ef805`、`ed2a8a64ea329da094640be8f649c2cd31f8a1bb`。

已读取工作树 AGENTS 与共享 ticket54/spec38/spec17/decision35/36/37、lifecycle-scheduler-maintenance-notes 维护部分、selling-recovery-notes、final-regression-gaps、issue-52-typed-seams、scheduler-maintenance-write-scopes、environment、TDD/tests/mocking 和 #53 验证及调度持久合同。沿用已确认的公共 CLI、SQLite、Core、clock/SDK/进程 seam；版本、恢复代次和列合同缺口均先复现失败再实现。

## 实际实现与集成

- 根 CLI backup/restore/migrate 实际构造 `app.maintenance.MaintenanceService`，不装配 Runtime 或 SDK；维护与运行同用 DataDirectory 操作系统锁。
- 初始化、普通存储打开与 Runtime 均拒绝 maintenance.json，不自动清除。初始化及维护持久保存精确 DB/config 实例、版本、size/SHA256 配对，fsync 后跨文件替换，最终核验才移除 guard。中断后不能通过普通 open/init 绕过。
- 仅接受 local-trading-backup-v2，精确文件集合为 config.toml、trading.sqlite3、manifest.json。验证版本、实例、哈希、大小、集合、SQLite 完整性及逐记录合同；不导入 backend/Alembic 链或旧备份。两种 DB11 从配对数据库精确结构和 recovery payload 共同确认，单一标签或重算 hash 不能掩盖混合格式。
- 秘密配置只受文件权限保护，不进 manifest 或输出；Windows 当前用户专属 DACL/POSIX 私有模式覆盖副本、staging、forensic。权限及一致预备份先于现场替换。损坏当前可恢复已验证备份，但先保留 DB/WAL/SHM/config/guard 原始私有字节和明确不可恢复的 forensic 清单。坏备份不覆盖当前，guard 继续阻交易。
- 恢复保留任务、未决/受理/部分成交/撤单、fills、lot、本金、实际 fees、预占、账户暂停、坏审计、cache/quota。关闭自动买卖，新增恢复来源和账户暂停；双侧及股池授权代次取备份与可读现场较高值，绝不降低。
- 调度表实际名为 **scheduler**。保留备份 settings、已有 clock/calendar 暂停、双方 admissions/audits，epoch 取较高值；同请求身份内容冲突拒绝替换并保留 guard。不重放未来队列，不改 #53 时间算法。
- Core.catch_up 准确返回 ReconciliationAudit，Application.catch_up 实际进入同一串行 RecoveryService。完整新鲜账户与历史、精确差异确认、原单引用、可靠逐笔共同校验；System200股统一核算一次，外部已反映身份不二加，总量相同仍需完整详细历史，only-proven 清证券差异，actual fill day 先卖不能借同日/以后买入。成功仍须独立 resume，失败/未知提交审计可靠持久防重。
- 保留 #53 prepare_recovery 推进授权代次的语义；catch_up/account resume 不解除 clock/calendar 暂停，普通 resume 无时间旁路。权威时间恢复只解除请求时间范围、推进 epoch，**不改变自动开关或授权代次**。

## 精确版本矩阵

本机 TOML 身份版本始终 configuration_version=1；下表配置项数指 SQLite snapshot payload。所有版本先逐 record 检查完整嵌套合同并重编码比对，再允许保护副本、转换与替换；普通打开仅接受 DB12，不隐式迁移。

| 来源 | 精确表集合 | 配置/request/task | recovery 与 scheduler | 实际转换到 DB12 |
| --- | --- | --- | --- | --- |
| DB8 | 公共七表 | 9/6/15项 | 原恢复；无 scheduler | 建 cache/quota，再转换元数据、恢复v2，建立默认 scheduler |
| DB9 | 公共七表+cache/quota | 9/6/15项 | 原恢复；无 scheduler | 配置加 saved_at=None/history=[]；request 加 target_id=None；task 加 created_at/updated_at/error_code=None、running=False、account_snapshot=None；再转换恢复并建 scheduler |
| DB10 | 公共七表+cache/quota | 11/7/20项 | 原恢复；无 scheduler | 转换恢复v2，建立默认 scheduler |
| #53 DB11 | 公共七表+cache/quota+scheduler | 11/7/20项 | 原恢复，无 recovery_version；完整 scheduler | 转换恢复v2，保留 scheduler settings/pauses/epoch/admissions/audits |
| #54 DB11 | 公共七表+cache/quota | 11/7/20项 | recovery_version=2；无 scheduler | 保留恢复v2，建立默认 scheduler |
| DB12 | 公共七表+cache/quota+scheduler | 11/7/20项 | recovery_version=2；完整 scheduler | 只核验，不重标旧格式 |

公共七表及精确列如下。列类型、NOT NULL、无默认值和主键位置均固定校验；tasks 四个独立唯一键必须齐全。额外表/列拒绝，不从当前 ORM Base 减表推断历史格式。

| 表 | 列、类型与键 |
| --- | --- |
| database_identity | id INTEGER NOT NULL PK；format_id VARCHAR、database_version INTEGER、configuration_version INTEGER、instance_id VARCHAR 均 NOT NULL |
| configurations | pool_id VARCHAR NOT NULL PK；payload TEXT NOT NULL |
| tasks | sequence INTEGER NOT NULL PK；request_id/operation_id VARCHAR NOT NULL 且分别 UNIQUE；plan_id/order_id VARCHAR 可空且分别 UNIQUE；payload TEXT NOT NULL |
| ledger、recovery、scheduler | id INTEGER NOT NULL PK；payload TEXT NOT NULL；各仅一条 id=1 |
| pool_days | pool_id/trading_date VARCHAR NOT NULL 复合 PK；payload TEXT NOT NULL |
| acceptance_evidence | evidence_id VARCHAR NOT NULL PK；payload TEXT NOT NULL |
| market_cache | kind/cache_key VARCHAR NOT NULL 复合 PK；payload TEXT NOT NULL |
| baostock_quota | day VARCHAR NOT NULL PK；requests INTEGER NOT NULL，范围 [0,50000] |

各版本配置/task 嵌套 snapshot、历史 revisions、筛选/计划/查询/撤单/成交结构逐条反序列化后重编码比对。账本为七项固定记录，pool_days/acceptance/cache/quota 逐条验证。旧坏成交方向 None 和 raw 无效状态只作为原失败证据保留，不补为有效交易。

原 recovery 精确键：account_id/authorization/boundary/quantities/system_fills/external_fills/unresolved_stocks/observations/audits/sources/query_scopes；v2 增 recovery_version=2。旧 source8项、difference4项；真实转换增 source account_id/preserved_id、difference order_id/reference/original_task。scheduler 精确键：settings/epoch/pauses/admissions/audits，#53 DB11 与 DB12 使用同一完整合同逐条验证。授权代次严格为非负整数，布尔不能冒充整数。

DB11 同时有 scheduler 和恢复v2、两项都缺失、DB10 混入任一新合同、DB12 缺任一合同均拒绝；重算manifest hash的伪版本备份仍拒绝。缺scheduler历史格式只建保守默认事实，不虚构历史任务或时间审计。

## 实际检查

使用主工作区 .venv/Scripts 工具；ty 显式 --python C:/Users/zhang/Downloads/trading/.venv/Scripts/python.exe。根目标 contracts/core/pools/factors/market/market_rules/portfolio/execution_rules/terminal/storage/acceptance/app/management/**scheduler**/cli.py/tests。

| 检查 | 最终实际结果 |
| --- | --- |
| 完整 pytest -q | 882 passed、44 subtests passed，1既有Starlette/httpx弃用提示，142.69秒，退出0 |
| 维护/矩阵/补核/自动化/schema/调度相关 pytest | 96 passed，1既有提示，22.82秒，退出0 |
| 根 ruff check/format/ty | 最终全部通过，format160 files，均退出0 |
| verify_architecture.py | 最终104根模块通过，退出0；不使用发行 --final |
| clean-core unittest workflow/memory_storage/replacements | 最终22 tests OK，退出0 |
| 仓库外 clean-core verify_complete_core.py | 最终20 passed/0 failed，退出0；无八项实现依赖及pytest/Pydantic/uvicorn等第三方依赖 |
| 实际 OpenAPI 与 #52/#53 actual 递归比较 | 完全一致，18 API路径/20方法组合，嵌套字段、必填、类型和枚举一致，退出0 |
| AGENTS ruff check backend | 108既有错误，退出1，未改旧源码 |
| AGENTS ruff format --check backend | 43既有文件待格式化/12已格式化，退出1 |
| AGENTS ty check backend --python ... | 通过，退出0 |

最终证据 docs/issue-54-checks/integration-*。此前独立 #54 fullpytest831/44 subtests、合 #53 首轮879/44 subtests均通过；最终882/44已覆盖最后列合同修改，根检查/架构/clean22/20随后重跑通过。git diff --check通过，交付为包含指定main的干净merge提交。

隔离进程测试覆盖 CLI backup→修改→restore→重开、OSlock拒第二维护、init写config前强退、restore换DB后换config前强退、原guard私有保留、继续恢复重开。组合覆盖六类有效矩阵往返、伪标签/坏嵌套/列类型/主键/防重键拒绝、重算hash坏备份拒绝、较高代次与旧scheduler事实保留、分叉审计拒绝；Core组合覆盖 restore→catch_up→独立resume→分范围权威时间恢复→重开。

## 交付边界

按用户要求止于 #53/#54，**#55 未开始**，无发行准备或旧目录清理。本票无 push、关Issue、真实账户/实机来源/终端请求或交易。全部使用隔离 SQLite、可控时钟、SDK/terminal/HTTP替代和子进程；production 独立验收和保守准入保持有效。
