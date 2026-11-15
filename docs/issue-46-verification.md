# #46 统一 xiadan 终端验证

## 基线与边界

- 工作树 `.worktrees/issue-46`，分支 `codex/issue-46`，起点 `f804734`，包含 #39 与用户原 master 两条提交；结束前合入集成 `8281953`（#40）和 `e3d4584`（#42）。
- seam 为共享 `Terminal` 合同，使用离线命令、表格、窗口控件及同步屏障夹具；不连接真实窗口、账户或外部服务，不执行真实发送。
- 新实现位于根 `terminal/`；不依赖旧 `trading.*`、buying 账户模型、ORM 或本地 pending 单。旧 backend 由整体迁移票统一退出，本票未增加转发壳。
- `TerminalCall.deadline` 是调用方同一单调时钟的绝对秒数，可直接传入 `contracts.common.Deadline.expires_at`，不得重新建立分段预算。

## TDD 记录

| 合同行为 | 首次失败 | 实现后结果 |
| --- | --- | --- |
| 四类账户及历史覆盖 | 缺少共享覆盖模型和新终端 | 当前四类分别声明日期、起止和完整性；历史不可用独立声明 |
| 查询失败及身份变化 | 缺少 account 入口，账户切换仍返回完整 | 同一会话读取、逐段身份核验，不借旧数据补齐 |
| 发送证据 | 缺少命令层 | 回显、独立受理/拒绝、未知和确定未发送分别返回，不重发 |
| 串行与关闭 | 发送等待一直阻塞，缺少 close | 屏障下返回超时仍占会话，后续等待到期不执行；关闭不假报成功 |
| 精确撤单 | 数量、价格、方向、证券变化仍发送 | 同一会话读原单并逐项核对后才生成原文合同号撤单 |
| 脱敏 | 外部 QueryError 原文泄漏 | 查询和命令失败仅返回固定中文说明 |
| 迟到证据与能力 | 撤单超时丢失引用，初始能力虚报可用 | 保留原撤单引用和迟到动作身份；能力支持与新鲜运行状态分别表达 |

补充验证覆盖代码/合同号/成交编号前导零、整数股数及 Decimal 元价格、缺手续费保留 None、合法空表、错误表头与行、重复身份、市场与方向、原委托日及成交日、五秒闭区间、跨日与无时区时间、停止先于发送、发送后超时、close 重复与清理失败。Win32 保留消息切页、目标页核验、WM_CHAR 写入核对和直接复制，不调用抢焦点的 select 或上下文菜单。

## 实际检查

命令均使用主仓库 `C:\Users\zhang\Downloads\trading\.venv\Scripts` 下工具，工作目录为本票工作树。ty 显式传主虚拟环境 `--python`，因为工作树没有自己的 `.venv`。

- 新实现、修改合同、替身及终端测试：`ruff check`、`ruff format --check` 通过。
- `ty check terminal contracts core tests --python C:\Users\zhang\Downloads\trading\.venv\Scripts\python.exe` 通过。合入 #40 后同步其三处终端测试包装签名，无 storage 实现改动。
- 合入 #40 后完整 `pytest -q`：292 passed，44 subtests passed；合入 #42 后完整复验：314 passed，44 subtests passed，1 条既有 Starlette/httpx 弃用警告。
- 最终签名同步后的终端及 SQLite 消费者回归：59 passed，其中终端离线用例 43 项。
- 无实现依赖 `clean-core` 环境：`python -m unittest discover -s tests/core -q`，16 tests，OK。
- 按 AGENTS 执行 `ruff check backend`：108 条既有问题；`ruff format --check backend`：43 文件需格式化，均与记录基线一致，未批修。`ty check backend --python ...` 通过。
- `git diff --check` 通过。

## 后续接入与实机限制

- 当前协议不提供历史范围，不能据当前空表推断旧单未发、释放预占或重发。跨日撤单因 `cancel -h` 不能携带原日而确定拒绝发送。
- 真实 Win32 当前只接受明确完整账户、交易日期以及完整表列证据；未知券商布局、缺市场/日期/累计金额等返回不完整，不能用本地模型补写。窗口布局和真实来源覆盖须单独验收。
- Windows 命令文本只产回显线索，不自动宣称可靠受理或拒绝；独立事实通过结构化边界表达。本票没有授予真实交易准入。
- 装配/托管票须传入同一截止时间与停止信号，保存 `drain_late_evidence()`，在 `close().closed` 为假时保留所需资源。构造不启动工作；本票未提前接入 core 订单核算或 app 生命周期。
- GitHub issue 保持打开，由主集成流程处理。
