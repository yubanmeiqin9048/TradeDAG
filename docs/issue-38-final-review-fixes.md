# #38 最终审查统一修复与验证

工作树 `C:/Users/zhang/Downloads/trading/.worktrees/spec-38-review-fixes`，分支 `codex/spec-38-review-fixes`。起点干净，HEAD、指定 base 与 `codex/spec-38` 均为 `f94a6e066f841cb6d1e2a26596c1bdb3b747cb8d`，祖先检查通过；提交前实际执行 `git merge codex/spec-38`，结果 Already up to date。

完整读取共享 final-review-standards、final-review-spec、final-ci-failure、TDD/tests/mocking、spec38/spec17、decision30–37，以及 source `docs/issue-55-verification.md`。沿用已确认公共核心、Runtime、SQLite/CLI 维护和外部传输边界；无其他 agent 分包、真实账户、来源网络或业务服务操作。

## 逐项红绿与最小修复

| 原发现 | 实际红灯 | 最终行为与公共回归 |
| --- | --- | --- |
| Standards：日历依赖中文原因文案 | 新 `CalendarDayStatus` 合同用例先因合同缺失 ImportError 失败 | 共享标准库枚举稳定表达冲突，核心、行情缓存与 SQLite 按 typed 状态读取；展示文案可替换。冲突经普通正常刷新、SQLite 重开和核心恢复仍产生 calendar 暂停。仅存储读取兼容旧中文冲突记录；旧序列化不增加无意义字段以保持历史嵌套记录的精确往返，新文案冲突追加可选 `day_status`。 |
| Spec Critical：外部未决未参与准入 | 新库零持仓、外部 accepted 买单实际产生 1 次模拟发送，零发送断言失败 | 买入读取四类完整新鲜账户证据；外部委托、未知状态、未核验成交及账实差异进入原有恢复观察、证券未决和账本暂停，同事务可靠保存。普通空查询及重开不能删除旧证据；跨日按原边界请求历史，独立 resume 不能绕过外部未决原单。缺 orders/fills 完整性时全账户阻断。 |
| Spec：全账户持仓禁买 | A 池 900 股经真实成交核算、账实一致且无暂停后，B 池仍只有原来 1 次发送，预期 2 次失败 | 同池已有持仓继续防重；其他池正常已归属且账户数量一致的份额可独立买入。跨池预占、unknown/未核对事实与未归属账户数量继续阻断；短事务按本池持仓及账户与全部归属数量一致性复核。 |
| Spec：单次异常结束唯一 worker | SQLite 驱动一次提交失败后，运行对象仍 running，后续 status 查询保持 queued，断言失败 | Runtime 每轮隔离任务异常并记录脱敏状态，继续唯一 worker 和迟到证据轮询；已出队失败任务不重新入队、不重发。迟到保存失败保留原证据继续重试；关闭/资源/目录锁规则沿用原实现。 |
| CI：Linux Windows 专用 API 类型诊断 | 主 venv `ty --python-platform linux --python-version 3.12` 实际复现 ctypes.WinDLL missing-attribute | send 在直接使用 WinDLL 前显式平台守卫；win32con 与既有 pywin32 模块同样延迟动态导入。完整根目标保留，无全局诊断忽略。Windows 与 Linux/3.12 类型模式最终均通过。 |

DB12 不升级。既有 DB8、9、10、两类11、12 的精确维护矩阵和 forensic 拒绝测试全部保留；追加 DB9、10、两类11、12 原始无 typed 字段日历冲突的实际 backup→migrate→restore→重开回归。DB8 本身无行情缓存表，由既有精确矩阵覆盖迁移后建表。旧 JSON 仅在读取边界解释旧文案，不把文案继续作为模块协作机器合同。

相关业务新回归位于 `tests/core/test_final_review.py`、`tests/app/test_runtime.py`、`tests/app/test_maintenance_versions.py`，其余原防重、未知跨池、事务失败及生命周期测试在完整套件验证。

## 实际验证结果

使用主 `.venv/Scripts/python.exe`、ruff.exe、ty.exe；Windows CPython3.14.10，`PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`。根目标为 `acceptance app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py cli.py tests`，ty 显式 `--python` 主 venv。

| 检查 | 真实结果 |
| --- | --- |
| root ruff check | 通过 |
| root ruff format --check | 163 文件已格式化，通过 |
| root ty check | 通过 |
| 同根目标 ty `--python-platform linux --python-version 3.12` | 通过；仅类型平台表达验证，不能当实际 Linux 运行 |
| full `pytest -q` | 708 passed，44 subtests passed，98.03 秒；1 项既有 Starlette/httpx 弃用提示 |
| 最后序列化兼容调整后的定向复验 | final_review + maintenance_versions + market retention：45 passed，11.59 秒；根检查全部再次通过 |
| `verify_architecture.py WORKTREE --final` | 104 个根模块通过，共享合同与核心依赖方向通过 |
| clean-core 显式 unittest workflow/replacements/memory_storage | 22 tests，OK |
| 仓库外 clean-core `verify_complete_core.py WORKTREE` | 20 passed / 0 failed，八项实现依赖及额外 pytest/Pydantic 等不可导入 |

首轮相关 105 项中，新增账户证据提交改变了原故障注入时序，4 项失败；空且账实一致查询不额外提交、存储失败向外传播后原 7 项提交故障回归通过。首轮 full 为 703 passed / 5 failed：新增维护夹具错误使用小写交易所，纠正为合同 `SZ` 后 5 项通过。首次外部 clean-core 为 9 passed / 11 failed：一致重复逐笔被外部终态校验重复累加；精确一致重复去重后 20/20。初次 ty 的两处替身参数名不符已修正。上述初次失败均未作为通过证据。

完整 pytest 后仅对日历序列化加了兼容性条件：旧正常及旧文案冲突继续原 JSON 形状，新文案 typed 冲突保留可选字段；该最终调整由上述 45 项与根检查实际复验，未再次重复 full。无 Web 变更，不重复已完成的 Web25/check/build。

未构建 wheel、未安装、未运行 portable、未执行实际 Linux/Windows GitHub CI；按主代理安排交 freshmerger 运行最终发行和 CI。未 push、开 PR、关票、改全局 Git 身份或用户进程。

## 2026-11-16：Spec 复核与 Python 3.12 CI 收集修复

继续同一工作树，先合并最新 `codex/spec-38` 至 `edbde3f1943866091eccf201be1baa41b08c1524`。本轮范围仅为 `final-review-spec-recheck.md` 两处关联缺陷及 CI 43798885652 的 Python 3.12 收集失败。

| 缺陷 | 实际红灯 | 最小修复与绿灯 |
| --- | --- | --- |
| 同账户／日期／合同引用直接视为系统原单，漏过身份矛盾 | 公共用例以系统已拒绝原单和独立股池复现 security、side、quantity、limit_price 四种冲突；原实现继续发送，零新增发送断言失败。首轮夹具被已有批次规则拦截，改为独立股池后确认缺陷红灯 | 系统引用命中后继续核对计划证券、方向、原数量及限价；任务 order_evidence 作为额外基线核对累计回退与终态变化。此轮尚未覆盖任务无 order_evidence 时的历史观察冲突，见下节追加修复。四种身份用例均通过，普通空查询及 SQLite 重开后仍保留原证据和零新增发送。 |
| 账户观察未携带系统任务，accepted 单被锁存为外部未决 | 公共 accepted→query_account 用例两个参数分支均在“系统证券不应进入外部未决”断言失败 | recovery、workflow、selling 的账户观察入口传入对应系统任务快照，共用上述完整身份判断。成交核算后显式 resume 成功；跨日缺历史时原单仍 accepted／review_required，预占保留、resume 失败且不重发。两分支均通过。 |
| Python 3.12 `threading.Lock` 为工厂，`Lock \| None` 在导入时求值失败 | 实际 Linux CI pytest 收集 13 errors，同源于 `market/adapters/resource.py:19`；本机将 `threading.Lock` 替换为 `_thread.allocate_lock` 后复现注解 TypeError | 构造参数改用标准库 `_thread.LockType \| None`，同样工厂语义下导入及注解读取通过。扫描相关根目录未发现其他 `Lock`／`RLock` 联合类型同类用法。CI 矩阵设 `fail-fast: false`，保留全部检查目标与双平台。 |

本轮实际执行：六个新增公共参数用例先红后绿（最终 6 passed）；完整 `pytest -q` 为 **714 passed、44 subtests passed，103.57 秒**，只有既有 Starlette/httpx 弃用提示。全部根目标 `ruff check`、`ruff format --check`（163 文件）、显式主 venv 的 `ty check` 及同目标 `ty --python-platform linux --python-version 3.12` 均通过，`git diff --check` 通过。

本轮运行环境仍为 Windows CPython 3.14，工厂语义复现与 Linux/3.12 类型检查不等于实际 Python 3.12／Linux 执行。实际双平台 CI、最终 wheel／安装／portable 由 freshmerger 验证；本 worker 未重复发行、Web、架构或 clean-core 验证，未新增范围、schema 或依赖。

## 2026-11-16：同引用历史观察冲突追加修复

同一工作树先 fast-forward 合并 `codex/spec-38` 至 `9eb6b9fb97cdfceb05d238e420a691918823196c`，起点 clean。按 `final-review-spec-last.md` 仅修任务尚无 order_evidence 时，早前查询终态或累计值被后续同引用观察洗掉的缺口。

实际红灯：新增公共参数用例经过 query_account 保存两次同引用证据、reconcile、空查询、SQLite 重开及完整历史恢复，取消→拒绝、累计股数回退、累计金额回退三分支均错误返回 resume passed。补充同次查询 accepted 与 partial 两条同引用记录时，首版顺序链仍未标记未决，单项断言实际失败。

最小修复在 `unresolved_order_securities` 中按原观察顺序逐次处理查询集合，再处理本次结果；同次重复引用仅允许完全一致。可靠查询的同引用证据保留累计股数／金额单调与终态不变约束，缺历史的跨日记录不推进基线，空查询不重置；原计划精确身份校验和任务 order_evidence 额外基线保留。冲突进入现有未决锁存，原始两条观察继续保存，后续正常证据、空查询及重开不能清除风险，无 schema 或依赖变动。

四个公共参数分支最终全部通过：query_account 即标记未决，reconcile 后完整历史 resume 仍失败，重开保留两条原证据，独立股池零新增发送。相关 `final_review + recovery + buying` 为 **74 passed，14.05 秒**；根 ruff、格式（163 文件）、显式主 venv ty 及 Linux／Python 3.12 类型模式均通过。

本轮最终完整 `pytest -q` 为 **718 passed、44 subtests passed，102.29 秒**，仅有既有 Starlette/httpx 弃用提示。上述 full 与根检查覆盖最终产品 patch；随后仅更新本记录。既有主线双平台绿灯属于 `9eb6b9f`，本次新增行为仍需下一轮实际 CI；本 worker 未执行发行、安装或 portable。
