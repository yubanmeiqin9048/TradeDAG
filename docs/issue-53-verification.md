# #53 自动调度、授权及时间恢复验证

本票工作树为 `.worktrees/issue-53`，分支 `codex/issue-53`，基点 `65d0c03824b5e67d10b74d3116ce75a3cad643b6`。开始时已确认基点为 HEAD 祖先、工作区干净，并读取 AGENTS、ticket53、spec38/spec17、decision35/36、共享生命周期/回归缺口/写入范围及已确认 TDD 资料。未启动实际账户、连接真实行情或执行发行切换。

## 最终行为

- `scheduler/service.py` 只消费共享 `schedule_view()` 和 `submit_triggers()`；APScheduler 保存内存未来格点，不读取 ORM 或实现数据库，不持有业务执行队列。Runtime 默认装配同一个 Core 的调度，构造零工作，恢复后启动，停止和关闭由统一运行托管负责，后台及收尾非 daemon。
- Core 整轮可靠接收调度请求，再公布到唯一队列；人工、HTTP 与调度共用原 request 防重。待执行任务按 `(processing_order, pool_id)` 稳定执行，原绝对 Deadline 包含排队与外部调用。两池账户现金 6000、各预算 5000 时，即使 b 先接收，a 先预占本金 4000；b 保留 400 股固定计划，现金不足时不缩量、整批不发布预占。
- 股池轮询为北京窗口 `[start,end)`，严格未来格点，允许迟到 `[0,1)` 秒；一秒及以后、跨北京日、重启、配置变化和失败恢复均不补旧轮次。同 processing_order 按 pool_id。自动买入关闭时轮询仍可取得完整批次并筛选；自动卖出与已有原单查询独立，polling disabled 不停止持仓卖出，auto sell off 不停止查询，order_tracking off 才停止自动查询。
- 使用既有 `RecoveryState.authorization` 的双侧独立开关/代次。预览绑定完整配置、全部适用股池/版本、持仓、暂停、全局配置变化、该侧代次与频率；开启需匹配 token 与完整确认范围，关闭无需预览。相同变更请求返回原结果，不重复授权。首次双关，重启分别推进代次并关闭；off/on 屏障中的旧任务零发送、零预占。客户端 manual 或 automatic 字符串均不能提交 `pool_poll`，必须通过不对 HTTP 暴露的可信调度合同。
- `core/time_safety.py` 检测墙钟相对单调钟偏差绝对值 `>30` 秒或单调钟回退，持久 clock 暂停；恰 30 秒不触发。校回仍阻买卖及撤单，查询可独立继续。已知日历冲突形成独立 calendar 暂停，普通刷新回原值不解除。
- 时间恢复核验非空依据、当前北京自然日、当前实际阶段及全部缓存覆盖。clock 恢复不解除 calendar 冲突；calendar 恢复直接重取全部覆盖，不能用旧缓存填补核对缺口，所有来源及重叠覆盖一致后才原子保存。外部返回后再次核验日期/阶段，原获取时间仍须在 `[0,24h]`。成功只解请求 scope 并推进时间 epoch，重锚未来计划且旧任务失效；**不改变自动开关**。失败、成功及重复请求均有可靠审计，账户/证券/恢复暂停不被删除。
- #52 的 settings/preview/change/save_settings/recover_time 已由实际 Core 实现接通；production `app/assembly.py` 实际注入完整日历恢复能力。生产 preview 使用当前能力及实际装配版本/账户的独立现场验收，pending/offline/simulated 记录不能开放生产，发送路径继续逐项核验。

## 持久格式与后票接口

本票显式建立 **DB11 调度结构**：DB10 的全部表及原配置 11 项/请求 7 项/任务 20 项格式保持，增加 `scheduler(id,payload)` 单行，初始化写入 `SchedulerState`。独立 serializer 为 `storage/sqlite/scheduler_records.py`，设置、时间暂停、epoch、原调度接收身份和不可变授权/恢复审计分别保存。普通 open 严格校验表列、版本、实例配对与 payload，不自动迁移；缺 scheduler 的 DB10 即使伪标 DB11 也拒绝且保留原字节。原 nullable 坏成交方向/订单状态、请求目标、原 Deadline、完整批次和未决事实继续由原 serializer 保存。

#54 并行 DB11 增加恢复 payload v2、可信来源及差异结构，两票不是同一 schema。后合应统一 **DB12** 并明确支持矩阵：DB8/9 为原早期新框架格式，DB10 为 #52 元数据格式，DB11 明确区分实际调度表/恢复 v2 结构并校验，最终 DB12 同时包含调度状态与恢复 v2；不得把两个不同结构静默当作同一标签。旧 backend/Alembic 现场仍不导入。本票不实现备份、catch-up 或恢复来源算法。

后票需要保留的共享接口：

- `Transaction.get_scheduler()/put_scheduler(SchedulerState)` 与现有恢复/账本同事务；`SchedulerState.admissions/audits` 只追加，epoch 不回退。
- `Core.schedule_view()/submit_triggers(tuple[ScheduledTrigger,...])`；恢复/stop 不建立第二执行器。
- `AutomaticAuthorization/SideAuthorization` 仍归 `contracts/recovery.py`；restore 应复用双侧关闭/代次事实，不复制开关算法。
- `CalendarRecovery.reconcile_calendars()` 是显式日历恢复能力，普通 UnifiedMarket 查询不获得恢复权限；装配注入实际 MarketService。`MarketCacheWriter.reconcile_calendar_cache()` 仅接受完整显式核对，一次提交全部日期。
- `ManagementState.time_pauses` 只提供现有 pause JSON 形状，HTTP 路径/模型未新增字段。前端无修改。#55 发行与清理旧目录按用户新指令尚未开始。

## 实际检查

检查使用主工作区 `.venv/Scripts` 的 Python/ruff/ty，独立 worktree 显式指定 `ty --python`，因为本 worktree 没有自己的 `.venv`。已确认 TDD seam 为公共 Core、共享调度、HTTP、真实隔离 SQLite、clock/SDK/传输与进程边界；没有增加内部实现 mock controller。

| 检查 | 实际结果 |
| --- | --- |
| 新自动化/调度/进程相关 `pytest` | 22 passed，7.14 秒；此后增加两个 DB10 拒绝参数用例 |
| 最终产品完整 `pytest -q` | 819 passed、44 subtests passed，123.68 秒；仅既存 Starlette 弃用警告 |
| 后增 DB10 缺表/伪版本及全部存储集成 `pytest tests/modules/test_storage_schema_integration.py -q` | 15 passed，2.91 秒；仅测试变化，无产品变化 |
| 根 `ruff check acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal management scheduler cli.py tests` | 通过 |
| 同根 `ruff format --check` | 通过，153 文件 |
| 同根 `ty check --python <主 .venv python.exe>` | 通过 |
| 架构 `verify_architecture.py` | 100 个根 Python 模块通过，合同/核心只依赖标准库与无环共享合同 |
| clean-core `unittest tests.core.test_workflow tests.core.test_replacements tests.contracts.test_memory_storage -q` | 22 tests，OK；无具体实现依赖 |
| 外部 clean-core `verify_complete_core.py <本 worktree>` | 20 passed / 0 failed；实际买卖、lot 核算、未知单跨日恢复、替换与提交故障组合 |
| actual OpenAPI 与 #52 实际模型递归比较 | 原路径及嵌套字段、类型、必填和枚举保持；HTTP 行为由测试验证 |
| `ruff check backend` | 基线 108 错误，未批量改旧源码 |
| `ruff format --check backend` | 基线 43 文件待格式化、12 已格式化 |
| `ty check backend --python ...` | 通过 |
| `git diff --check` | 通过 |

共享目录保存 `issue-53-full-pytest.txt`、`issue-53-complete-core.txt`、`issue-53-actual-openapi.json`、`issue-53-backend-ruff.txt` 与 `issue-53-backend-format.txt`。此前首轮完整回归 815 passed；补进程、关闭屏障和边界后重新全量得到上表结果。前端源码及 API shape 未变，本票未运行前端构建或安装发行验收，不将它们报告为通过。未执行实机来源/终端验收、push、关票或实盘操作。
