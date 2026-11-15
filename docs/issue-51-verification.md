# #51 显式装配与生命周期验证

2026-11-16，工作树 `C:/Users/zhang/Downloads/trading/.worktrees/issue-51`，分支 `codex/issue-51`。起点与集成 `codex/spec-38` 均为 `751dc146b578b6660a8955032a90176ed667becf`，已检查 ancestry；完成前执行合并最新集成，结果 `Already up to date`。仅编辑本工作树，不关闭 issue、不推送、不切换现有入口。

## 实现及可供下票消费的接口

- `Runtime(directory, assemble=..., clock=..., triggers=...)` 构造不建库、不持锁、不启动线程、不连接外部。`start()` 依次校验分段配置、目录锁及秘密权限、维护标记/DB8身份和结构、装配模块、显式启动来源、恢复准备、开放唯一 `core`、启动 Core 后台及触发服务。部分构造取得资源后立即登记，失败逆序尝试所有资源；失败清理未完成继续托管。
- `load_configuration(directory)` 读取同一 `config.toml` 的身份头和 `[program]/[storage]/[pools]/[factors]/[market]/[market_rules]/[portfolio]/[execution_rules]/[terminal]/[acceptance]`。每段必须显式选择实现；模式是 `production` 或 `simulation`。拒绝未知字段、旧扁平项及 `TRADING_*` 别名，配置不能重定向已选目录，凭据与完整账户不进入公开视图/对象回显/错误。来源、行情、终端各自校验连接字段；本机因子路径须绝对。
- `assemble_modules(..., isolated=IsolatedTransports(...))` 是唯一具体选择位置。模拟必须明确注入 HTTP、eltdx SDK、BaoStock SDK、Windows 传输；生产拒绝这些隔离边界。正式 SDK 使用不创建 Engine 的单槽 SocketTransport，关闭 host probe/heartbeat；没有生产装配导入 `tests.fakes` 或 Scenario，没有通过具体类型识别模式。全部账户命令、撤单、查询来自同一个 XiadanTerminal。独立验收仍读取可靠记录；模拟/自我声明不能生产放行。缺少当日权威 RuleInputs 时明确返回缺口，不伪造原生证据。
- `Runtime.core` 是 #52 HTTP/CLI 与 #53 scheduler 共用的唯一 Core。`Runtime.status()` 提供脱敏生命周期、management_available、未完成资源及错误；`Runtime.close(Deadline(...)) -> bool` 到期假表示尚未安全关闭，后台继续持有所需存储、资源和锁，实际退出后自动逆序清理；重复 close 等待同一次收尾。`triggers` 接收 `(Core, Clock) -> TriggerService`，其 `start/close(deadline)` 已定义；未实现 scheduler 算法或 HTTP/CLI。
- Core 新增 `stop_accepting/interrupt_pending/wait_idle`。封新请求及发送共用 gate，不等待活动业务锁；尚未执行队列在等待在途之前可靠标为 blocked，保存失败保留队列继续重试。业务执行锁同时覆盖人工查询；仅 Core worker 退出不能代表所有使用者退出。排队开始即固定绝对 Deadline，通过标准库调用上下文传到筛选、日历、行情、来源 HTTP、买卖及终端，每阶段不重新加五秒；独立查询/撤单包括等待业务串行锁。放行之后再次检查当前配置、授权和日期，失效原计划不调用终端。
- Supervisor 登记非 daemon 后台及模块实际 close 回报；Xiadan 与行情底层超时工作仍持会话并继续占用。迟到证据按原委托/撤单/查询关联 `Core.save_late_evidence`，重新验证身份、日期或新鲜度，只保留核对事实、不续发。账户准入查询通过 `TerminalCall.request_id` 与 `account_query_ids(task)` 绑定可靠操作/计划身份；独立恢复查询迟到事实追加原恢复 observation。保存失败不丢内存证据，也不释放保护。
- #54 继续消费原身份头、维护标记和 RuntimeStorage/目录锁；本票未实现备份、恢复替换或迁移。#55 仍负责目录/CLI发行入口退出。缓存/每日额度由独立 market-retention worker 实现并由 #52/后合接装配；本票 Runtime 的显式 assembly 注入接口可承接其类型化依赖，没有实现缓存表，也不把 task 证据重开当 MarketService 缓存恢复验收。

## TDD 及离线验证

读完 ticket-51、spec-38、decision-35/36、assembly-checklist、lifecycle-scheduler-maintenance、environment、AGENTS/GLOSSARY 与相关合同；使用已确认公共配置/Core/Runtime/隔离进程 seam 及缓存 TDD 技能。先观察缺少 app.config、stop_accepting、排队预算、app.runtime 的红测试，再完成各切片。外部边界使用隔离 SDK、HTTP MockTransport、离线窗口文本及临时真实 SQLite；未访问实际账户、行情、窗口，也没有实际现场验收。

关键覆盖：构造无线程/锁/外呼；真实生产模块构造无 SDK Engine；显式模拟边界拒绝；来源故障仍开放管理并保留同终端独立只读查询观察；停止先/放行先 Event 屏障；放行后授权变化零发送；可控 clock 排队至末终端所有 expires_at 恒为 105；排队过期零发送；慢来源 close 到期保持锁/存储且 queued 先可靠中断；Core worker 已退出而 Xiadan 底层仍在途时 close=False；迟到原 action 保存重开且只一次命令；人工查询仍活时保锁；部分启动及清理失败逆序尝试其余资源且锁不早放；隔离进程可能发送记录后 `os._exit(23)`，重开保留不确定事实/预占并禁止自动补跑。

## 实际执行检查

| 命令/范围 | 实际结果 |
| --- | --- |
| 主 `.venv` 根 `ruff check acceptance app contracts core execution_rules factors market market_rules pools portfolio storage terminal tests` | 通过 |
| 同根范围 `ruff format --check` | 通过，127 文件 |
| 同根范围 `ty check --python <主 .venv python.exe>` | 通过 |
| 相关 Core/行情/终端/装配回归 | 307 passed、34 subtests passed；后续新增授权屏障并纳入最后完整回归 |
| 最终 barrier/process lifecycle、终端/行情资源、来源协议相关回归 | 110 passed，10.25 秒，其中 tests/app 24 项 |
| 完整 `pytest -q` | 最终 735 passed、44 subtests passed，92.66 秒；仅一条既存 Starlette 弃用警告。首轮 720 passed、14 failed、44 subtests passed，91.77 秒；14 项均为旧来源测试仍断言15秒，而 Core统一原预算为5秒，已仅更新该合同断言 |
| clean-core `python -m unittest tests.core.test_workflow tests.core.test_replacements -q` | 16 tests，OK；未安装实现依赖 |
| 外部 `verify_architecture.py .` | 通过，84 根模块及合同运行导入无环 |
| `ruff check backend` | 108 条既存问题；未批量修改旧布局 |
| `ruff format --check backend` | 43 个既存文件需要格式化、12 文件通过 |
| `ty check backend --python ...` | 通过 |
| `git diff --check` | 通过 |

普通离线测试只证明隔离装配及协议/生命周期行为，不开放真实交易。旧 backend 检查失败如实列明；最终旧目录退出及发行验收由 #55 完成。
