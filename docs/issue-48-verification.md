# #48 查询、成交核算与撤单验证

2026-11-16，工作树 `.worktrees/issue-48`，分支 `codex/issue-48`。起点及收尾核对的集成 tip 均为 `ec1a30b`，包含 #47；`git merge-base --is-ancestor ec1a30b HEAD` 成功，`git merge --no-edit codex/spec-38` 返回 Already up to date。直接提交本票，不关闭 issue。所有账户、行情、窗口及发送均使用隔离替身。

## 实现与事务

- `Application.query/reconcile` 通过同一注入 Terminal 查询。当前请求使用今天，旧单原日放在独立历史范围；当前资金、持仓、委托、成交四类各自校验适用日期、时区、非未来、年龄和跨度五秒闭区间。
- `OrderProgress.state` 独立表达 pending/submitting/accepted/partial/filled/cancelled_remaining/rejected/unknown；任务阶段及撤单动作状态不代替原单事实。精确关联账户、原委托日、原文合同号，并核对证券、方向、原数量及限价；没有合同号不猜测。
- 先完成整次相关原单与成交证据校验，再核算。成交身份为账户、实际成交日及成交编号；同次和跨次一致重复幂等，冲突拒绝；原引用保留。数量、金额、实际费用、限价和累计/明细一致性均核验；缺费不按零处理。
- 成交去重、现金、份额、lot、本金、含费成本、预占、原单事实及查询观察共同提交。提交失败或无法确认保留原子性，另行可靠保存本次原始观察、账户/证券暂停；UNKNOWN 可能已经提交，不反向撤销可靠事实。
- `Application.cancel(request_id, order_id, action_id)` 使用独立 CancelAction，先可靠保存身份、可能发送时间及暂停，再经共用 SendGate 调用同一 Terminal。总截止预算包括验收与准备；FAILED/UNKNOWN 预提交零调用。停止先于放行、预调用退出及回执保存失败保留 unknown 与预占。
- 查询和撤单分别验证完整 acceptance；撤单绑定本次规则结果及规则验收，模拟模式显式注入。撤单 ECHO/ACCEPTED 不释放余量；后续成交继续核算，可靠原单终态且累计与明细一致才释放剩余预占。
- DB6 显式 JSON 保存完整 QueryResult（account、positions、四类 coverage、history、OrderEvidence.status/cancelled_quantity）、查询请求/观察、原单事实、撤单动作及 LateEvidence。DB5 和更早版本或 TOML/DB 身份不匹配拒绝打开并保留原文件，不做兼容迁移。

## TDD 与实际验证

沿用已确认的公共核心入口与临时 SQLite seam。先观察“缺少原单 state/查询持久记录”的红测试，转绿后再观察“缺少 cancel 入口”的红测试并完成撤单切片。

`tests/core/test_reconciliation.py` 40 项覆盖：完整证据重开、同次重复成交、后单缺费整批回滚、跨日当前/历史独立、四类覆盖逐项失败、撤单提交前/回执提交 FAILED/UNKNOWN（含实际已提交）、停止同步屏障、回显后追加成交并撤余量、可靠拒绝/已撤、独立验收拒绝、外部 query/cancel 调用期间独立 SQLite 写事务，以及迟到 query/cancel 证据重开。

使用主工作区 `.venv/Scripts` 工具：

| 检查 | 实际结果 |
| --- | --- |
| 根 `ruff check acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal tests` | 通过 |
| 同范围 `ruff format --check` | 通过，106 文件 |
| 同范围 `ty check --python <主虚拟环境 python.exe>` | 通过 |
| `ruff check backend` | 108 条既存问题，与基线一致，未修改 backend |
| `ruff format --check backend` | 43 个既存文件需格式化 |
| `ty check backend --python ...` | 通过 |
| `pytest -q` | 最终 598 passed、44 subtests passed；一条既存 Starlette 弃用警告。首轮 597 passed，新增独立验收/无写事务用例后完整复验通过 |
| clean-core `python -m unittest tests.core.test_workflow tests.core.test_replacements -q` | 16 tests，OK，无实现依赖 |
| `verify_architecture.py .` | 通过，72 根模块 |
| `git diff --check` | 通过 |

clean-core 最初执行全目录 unittest discovery，会导入 `test_buying` 和 `test_reconciliation` 的 pytest/SQLite 夹具；该环境没有 pytest，出现两项导入错误。改用上述明确的纯标准库 suites 后通过，不将最初 discovery 描述为通过。旧回滚测试同步为“业务账本不变且风险观察/暂停可靠留下”；旧任务重开比较同步包含追加查询历史，DB 版本断言同步 DB6。

## 后续边界

- #49 继续复用 `OrderProgress.side`、原引用、统一成交去重与核对准备接口；`prepare_order` 校验同时支持买卖限价，具体卖出计划、lot 分配及核算由 #49 扩展现有 Portfolio seam。
- #50 读取完整查询观察、原单/撤单事实、已核算 fills/lots/principal 和持久暂停；本票仅对完整持仓少于股池份额记录风险，未实现完整 observed/expected/external 基线、人工或外部归属核对及恢复。
- #51 调用 `save_late_evidence(request_id, LateEvidence)` 可靠保存托管结果；本入口幂等保存原始证据及暂停，不自动推进核算或发送。终端 drain/关闭托管及 app 生命周期仍由 #51 接入。
- 未执行真实账户、行情或 Windows 验收；上述离线通过不授予生产准入。
