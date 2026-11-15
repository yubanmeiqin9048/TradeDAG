# #52 根管理、HTTP 与 CLI 验证

2026-11-16，工作树 `C:/Users/zhang/Downloads/trading/.worktrees/issue-52`，分支 `codex/issue-52`。起点 `3b6e154f30ae395d642202c9ca61d2776f5692ab` ancestry 已确认。先合行情 retention `e06ca4d`，再合最新集成 `f1784aec7ee77f246638e0ae93e5a7f1de3178dd`，最终 ancestry 检查返回 0。仅在独立工作树实施，Git 写命令使用每命令 `user.name=Codex/user.email=codex@openai.com`；未推送、未关闭票、未连接实际账户或行情。

## 实现

- 根 `management/api.py` 只持注入 `contracts.core.Core`；`schemas.py` 的 HTTP 请求及任务字段均有中文描述，`views.py` 转换原任务状态、参数、Decimal 金额、原时间、完整解释及嵌套空值。保留原 18 个 API 路径/20 个方法组合，任务 URL 使用 operation_id，防重使用 request_id。`pool_poll` 保留请求枚举兼容，但人工 HTTP 返回字段错误，不提供自动身份绕过。
- Core 新增只读 `get_management()`、`get_operation()`、证据登记和后票命令 seam。全局配置版本跨池递增，快照保留原保存时间及历史；预算/份额由 Portfolio 只读合同提供。管理不查数据库、不重新筛选、不重新分配预占。当前账户证据不存在或失效时现金为 null，本金/费用、lot/T+1、外部份额、原单/成交和核对审计分别展示。
- 无 target、股池 target 和原单 target 的 order_query 均查询全部未决原单。status_check 没有已确认查询范围时为 waiting 并明确尚未查询，不伪称已完成账户查询。订单撤单经原单合同及同一核心串行执行，受理不释放余量；重复请求不再撤单。
- 人工 BUY order_retry 仅接受明确 rejected/cancelled 且零成交原单，unknown/active/partial/filled 阻断；保留原 target，使用当前配置重算因子、数量和全部准入，再经普通发送路径。普通 buy 不自动重试。可靠终态仅清除绑定本原单的可能发送暂停；其他账户/证券暂停不解除。
- `running` 只表达本实例实际执行中的托管状态，放在核心内存集合。持久记录保留原发送/预占/查询事实；GET 与重复 POST 投影该集合，重建实例不能恢复为 running。没有为 running 增加提交，不改变故障注入对应的计划/可能发送/回执间隙，不重置绝对 Deadline 或防重身份。DB10 task payload 仍明确记录该字段，常规保存为 false。
- 公开元数据改变持久 payload，显式演进 DB9→DB10；完整配置 11 项、任务 20 项、请求 7 项严格校验。旧 DB9、伪改版本后截短配置/任务/请求均拒绝且保文件。未提供自动升级或旧格式默认兼容。最新审计修复中的 nullable bad fill.side、无效订单状态及恢复证据往返完整保留。
- app 最终装配传入 `BaoStockAdapter(..., quota=storage)`/`from_sdk(clock, quota=storage)` 与 `MarketService(..., cache_reader=storage, cache_writer=storage)`；没有修改行情 cache serializer。验收只读汇总依据实际装配 identity、独立记录、日期及账户；离线记录重开可查，四板块仍不开放。
- 根 `cli.py` 提供 `python -m cli init/migrate/serve/backup/restore`，保留 `--config/--backup` 并支持先选 `--data-dir`。init 不虚构账户或秘密，终端显式 `configured=false`、来源 token 为空；无终端/来源凭据仍可启动管理，绑定终端须完整账户和绝对路径。program.host/port 属于分段配置，CLI 可明确覆盖；host 仅 127.0.0.1，端口 1024–65535。中文帮助、错误与退出码经进程验证。serve 装配唯一 Runtime/Core；发行入口及 web 最终搬迁由 #55 负责。
- `management/web.py` 接收外层绝对静态根，五个原页面回退成功，API 404 不被吞。新增 `web/__init__.py` 资源锚点；CLI 在本票仍有旧静态构建目录定位，#55 须移除该 fallback。前端源码未修改。

## 后票明确接缝

### #53

`contracts/management.py`：`AutomationControl.settings/preview/change/save_settings/recover_time`，类型为 `AutomationSettings`、`AutomationPreview`、`AutomationChange`、`TimeRecoveryRequest`、`CommandResult`。`Application(..., automation=...)` 接收合同；Core 对外方法 `automation_settings/automation_preview/automation_change/save_automation_settings/recover_time` 已由 HTTP 消费。未接通时变更/时间恢复返回 pending，设置写入明确拒绝；产品文案没有工程票号。

`get_management()` 提供全局 configuration_version、按 processing_order/pool_id 排序的完整池快照、完整 tasks、预算/份额、授权和暂停。调度只向同一个 Core.submit/run_next 队列产生请求，#53 必须补稳定两池竞争、未来格点、授权代次、时间跳变/恢复等算法回归，不另建执行入口。运行层原 `Runtime(triggers=(Core, Clock) -> TriggerService)` 可接调度。

HTTP confirmed_phase 限定 `opening_auction/opening_gap/morning/lunch/afternoon/closing_auction/closed`，#53 仍须复核当前真实阶段和日期。未实现时间重锚或调度算法。

### #54

Core `catch_up(RecoveryCatchUp) -> ReconciliationAudit | CommandResult` 与 HTTP `/api/recovery/catch-up` 保留 confirmed_differences 原身份数组；当前 pending 不清恢复约束。`cli.Maintenance.run(command, directory, backup) -> str` 保留停机维护形状，未注入时明确失败非零退出，不冒充备份/迁移完成。#54 接入真实补核和维护实现、DB9→DB10 显式升级；升级必须补新增元数据并保留坏证据，不直接把 DB9 版本改为10。

## 实际检查

| 范围/命令 | 结果 |
| --- | --- |
| 根 `ruff check acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal management cli.py tests` | 通过 |
| 同根 `ruff format --check` | 通过，144 文件 |
| 同根 `ty check --python <主 .venv python.exe>` | 通过；合审计后 nullable side 的公开投影已修正 |
| `pytest tests/management -q` | 21 passed，9.53秒；之后仅 schema enum 兼容/格式调整，同范围复验通过 |
| 最终完整 `pytest -q` | 798 passed、44 subtests passed，99.66秒；包含新 test_trading_regressions 和审计修复；仅既存 Starlette 弃用警告 |
| 首轮完整回归 | 17 failed、753 passed、41 subtests passed；新增 running 提交扰动故障序号，已移除额外事务并保持原业务断言，未弱化原断言 |
| 删除 running 提交后的相关故障回归 | 35 passed、30 subtests passed |
| clean-core `python -m unittest tests.core.test_workflow tests.core.test_replacements -q` | 16 tests，OK，未安装具体实现依赖 |
| 外部 `verify_architecture.py .` | 通过，93 根模块，导入方向合规 |
| 外部 `verify_http_schema.py legacy-openapi.json issue-52-actual-openapi.json` | 原路径、嵌套字段、类型、必填及枚举通过；行为/nested响应由管理测试验证 |
| 主工作区 frontend `tsc --noEmit` | 通过；前端源码与本工作树一致，未修改 |
| 同 frontend `NODE_OPTIONS=--no-experimental-webstorage vitest run` | 6 files / 25 passed，6.15秒 |
| 独立工作树首次 frontend 检查 | 无本地 node_modules 导致类型目录缺失，Vite/esbuild 沙箱父目录读取拒绝；使用已授权主依赖提升权限复验通过 |
| `ruff check backend` | 108 条既存问题；未批量修改旧布局 |
| `ruff format --check backend` | 43 既存文件需格式化、12 文件通过 |
| `ty check backend --python ...` | 通过 |
| `git diff --check` | 通过 |

共享目录 `spec-38/issue-52-actual-openapi.json` 保存实际 OpenAPI，`issue-52-full-pytest.txt` 保存最终完整结果，`issue-52-backend-ruff.txt/issue-52-backend-format.txt` 保存旧布局结果。首轮临时输出已移到共享目录，不进入仓库。未执行真实来源、账户、Windows 实机验收或发行切换，离线测试不开放实际交易。
