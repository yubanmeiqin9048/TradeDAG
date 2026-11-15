# #50 恢复、人工及外部核对验证

2026-11-16，工作树 `.worktrees/issue-50`，分支 `codex/issue-50`，基于集成 `ace24ec`（#48）。起点和收尾 `git merge-base --is-ancestor ace24ec HEAD` 通过；收尾集成分支与 #49 tip 均仍为 `ace24ec`。按用户追加指令，不等待 #49，直接提交本票，不关闭 issue。

## 范围与合同

- `Application.prepare_recovery` 显式调用，构造不恢复、不查询、不启动；双侧自动授权独立关闭并保留确认股池/配置版本，旧 queued 中断且不补跑。只清确认未发送动作的买入预占，可能发送、受理、部分成交、未决撤单、原引用和已知费用保留并暂停；孤立无法确认预占暂停全账户。
- 人工核对请求保留原 HTTP 字段，管理后续转换为标准库 dataclass。`reconcile_manual` 使用真实当前查询优先，人工只补足目标原单；不改写终端历史覆盖，不覆盖已知成交、终态、原引用或其他归属。另存 `reconciled_reference` 补丢失合同号，原发送回执不改写。
- 人工逐笔及普通查询共用 #48 `prepare_order`、完整身份碰撞校验与 `Portfolio.account_fill`；成交、lot、本金、费用、预占、任务和审计共事务。失败原单核算回滚，风险观察和暂停另可靠提交。UNKNOWN 只在可靠重新读取同 payload 原审计后返回原结果；重新读取失败即报存储不可用。
- `query_account` 使用同一终端与独立查询验收，外部调用不持有写事务。首次可靠账户观察固定 history_start、可信性、已反映真实成交；后来完整查询不能升级不可信边界。新证券在边界后 initial/expected/external 从 0 开始，直到真实逐笔证明。
- 账户 observed/expected/external 三个股数分别保存，unresolved 只经完整证据核对清除。净数量回归不能抹早前差异。外部只接收 account_external，不创建 pool lot、不改股池预算；按实际 fill_date 升序，每日先验证 sells 不超过此前余额，再加当日 buys-sells。
- 外部声明必须与终端真实方向、原日/合同、成交日/编号、证券、数量、金额和实际费用一致，完整历史覆盖原边界至今日；所有已核验/已反映身份仍须一致。核对成功仍暂停，`resume` 单独检查范围、新鲜当前/完整历史、未决原单、未归属逐笔、residual、全账户暂停与未完恢复。
- DB6 演进为本票 DB7，新增独立 recovery 表，显式 JSON 保存授权、边界、数量、查询观察、完整 audit payload、可信恢复来源及差异身份；原有 query/late 证据不丢。旧版本及标签相同而表结构不同均拒绝打开并保留文件。

## TDD 与实际检查

使用已确认公开 Core/Storage seam、临时 SQLite 和外部替身。依次观察缺少 prepare_recovery、query_account、reconcile_manual 的红测试，再完成各切片；没有真实账户、窗口或联网。

`tests/core/test_recovery.py` 与 `test_external_reconciliation.py` 共 40 项：unknown/accepted/partial/cancel 重开→跨日完整 current/history 空表保事实；确认未发预占清理；原 HTTP typed 核对与成功/失败 audit 防重；人工费用/数量/归属/终端状态冲突；丢失引用补核与后续真实 fill 去重；SQLite FAILED/UNKNOWN 提交；UNKNOWN 重新读取失败不确认成功；原外部500+外买100=600、股池900/本金8910；反映old200不重加；先卖600后买700（同日/三天后）失败；初次缺历史不升级；新证券 baseline0；净量相同不清差异；局部恢复不能绕全账户/可信恢复未完成。

| 实际命令 | 结果 |
| --- | --- |
| 主 `.venv` 根 `ruff check acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal tests` | 通过 |
| 同范围 `ruff format --check` | 通过，111 文件 |
| 同范围 `ty check --python <主虚拟环境 python.exe>` | 通过 |
| `ruff check backend` | 108 条既存问题；输出保存上下文 `issue-50-backend-ruff.txt` |
| `ruff format --check backend` | 43 个既存文件需格式化；未批修，输出保存上下文 `issue-50-backend-format.txt` |
| `ty check backend --python ...` | 通过 |
| `pytest tests/core/test_recovery.py tests/core/test_external_reconciliation.py -q` | 40 passed |
| `pytest -q` | 最终追加引用归属约束后完整复验 639 passed、44 subtests passed；一条既存 Starlette 弃用警告，80.64 秒 |
| clean-core `python -m unittest tests.core.test_workflow tests.core.test_replacements -q` | 16 tests，OK，无实现依赖 |
| `verify_architecture.py .` | 通过，75 根模块 |
| `git diff --check` | 通过 |

首轮完整检查 615 passed/5 failed，均为旧 DB6 版本断言。收紧自动观察后相关检查发现首次失败查询把未校验成交固定为 reflected 的问题；已改为只固定通过逐笔身份校验的证据，失败观察保留不可信边界与风险，修复后根检查及完整回归通过。上述失败轮次不描述为通过。

## 后合钩子

- #49 主写卖出规则、份额预占和 lot 消费。未并行修改 `portfolio/service.py` 及其卖出方法。本票核对继续通过通用 portfolio seam，后合需同步联合计划、独立卖出预占可靠终态释放，以及 `prepare_recovery` 对其确认未发/可能发送状态的处理，不能另造恢复卖出账本。
- #49 与本票各自 DB7 schema 不同，主 merger 统一 DB8，并同步 schema/version 断言；不能仅统一标签而漏恢复/卖出字段。`OrderProgress.reconciled_reference` 加在现有字段末尾，merge serializers 必须保留该字段和 #49 追加字段。
- #49 合入后复验共享跨成交日买入 lot、有序卖出分配、部分卖出真实费用、撤余量/人工终态、跨日空历史、resume 未决/范围约束；按用户收尾指令本票不等待未提交的 #49 实现。
- #53 使用 `RecoveryState.authorization.buy/sell` 独立代次及确认范围；开启流程/调度授权仍由 #53 接入，不能只改旧单股池 snapshot。
- #54 只预留 `RecoverySource/RecoveryDifference/RecoveryCatchUp` 类型化新格式可信来源与差异合同，未实施文件备份、旧格式兼容或完整 catch-up 算法。#51 app runtime/线程生命周期未展开。未执行真实来源、账户或 Windows 验收。
