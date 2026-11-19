# 轻量交易系统

个人单账户、本机 A 股管理核心，提供运行总览、股池、持仓、委托与成交、系统状态和设置。当前启动、选股和切换行为见规格 [#74](https://github.com/yubanmeiqin9048/trading/issues/74)。

共享合同位于 `contracts`，核心只依赖合同和标准库；`app` 显式装配一个核心、队列和账户会话，Web 管理与调度共用核心。Windows 源码由 `start-trading.cmd` 启动，调试使用同一 `main.py`。运行使用仓库自带的 Web 静态产物，无需 Node。

## 安装与启动

仅支持 Windows，要求 Python >=3.12。首次从源码运行时，在项目根目录用 PowerShell 准备项目虚拟环境，再启动：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\start-trading.cmd
```

启动脚本检查已有虚拟环境和运行依赖，缺少依赖时退出。浏览器访问 <http://127.0.0.1:8765> 或本机配置中的端口。默认目录为 `%LOCALAPPDATA%\LightweightTrading`；独立验证使用 `.\start-trading.cmd --data-dir 'C:\本机数据\独立目录'`。同一数据目录由操作系统锁独占，首次只初始化空目录。首次、重启和恢复后自动买卖关闭，未配置终端仍可查看管理页面。已有现场切换前先按[停机切换指南](docs/deployment/windows-acceptance.md)保全和核对。

## 本机配置与业务配置

数据目录须位于本机磁盘并与程序目录分离。部署配置从该目录的 `config.toml` 读取；监听地址只允许 `127.0.0.1`，端口范围 1024–65535，默认 8765。修改后重启，设置页可核对本次生效配置。

初始化生成格式、DB14、配置版本和实例身份；保留文件顶层身份字段。其余字段按职责分段，下面是连接配置部分，直接编辑初始化文件对应段落：

```toml
[program]
mode = "production"
operation_timeout_seconds = 5
host = "127.0.0.1"
port = 8765
[storage]
implementation = "sqlite"
[pools]
implementation = "gushi"
token = ""
timeout_seconds = 5
[factors]
implementation = "builtin_local"
# directory = 'C:\可信因子目录'
[market]
implementation = "eltdx_baostock"
# 不指定 host/port 时使用 eltdx 内置服务器列表；指定时须同时填写。
# host = "经验证的行情服务器地址"
# port = 7709
[market_rules]
implementation = "ordinary_a"
[portfolio]
implementation = "ledger"
[execution_rules]
implementation = "ordinary_a"
[terminal]
implementation = "xiadan"
configured = false
timeout_seconds = 5
# account_id = "在本机填写"
# path = 'C:\交易终端\xiadan.exe'
```

真实终端配置需明确 `configured = true`、账户及绝对路径；这不代表窗口已连接或本次操作校验通过。可信因子目录也须绝对路径。`simulation` 用于显式离线装配，模拟证据不能开放生产能力。未知字段和非法组合拒绝加载；凭据只保存在受当前用户权限保护的本机文件中，不进入业务快照或公开输出。

设置页可编辑 gushi.in API Key、来源与终端超时、行情主机/端口、终端账户与路径、因子目录、运行模式、操作超时和监听端口。保存只替换本机 `config.toml` 对应字段并保留其他配置与注释，页面不返回已保存的 Key 或终端账户；保存后须退出并重新启动程序生效。终端未启用时保存会清除账户与路径。

股池保存当前配置，任务固定接收时的快照。同池各组合可独立轮询，共用股池预算、槽位和持仓；自动买入按组合确认，自动卖出按股池确认。设置页管理卖出检查间隔和原单跟踪，默认 5 秒、启用跟踪。轮询只安排北京时间未来格点，持仓卖出与原单查询独立，不补跑错过刻度。关闭自动开关不会自动撤单。

## 候选、统一行情与因子

选股来源保持 `gushi` 协议。原始批次按交易日、股池和外部策略隔离，同一批次可用于多个方案，每次主动运行留有独立结果。待发布、成功空批次、失败和同日冲突分别表示；来源顺序保留。开盘排序与因子使用统一行情的同一版本指标，候选附带开盘字段不自动回退。

SDK 基准固定为 **eltdx 3.3.5** 和 **BaoStock 0.9.4**。eltdx 主供、BaoStock 补充缺失历史字段或完整日线；重叠可比数据真实冲突保留双方证据并阻止相关消费，历史不能冒充实时盘口。价格与金额单位元、数量股、涨幅百分数。实时源时刻、获取墙钟和单调时钟年龄均须在 [0,5] 秒；日历按共用上交所 A 股日期依据声明实际覆盖，完整缓存最多回退 24 小时，重读保留原获取时间。历史截至昨日，停牌、缺日、上市不足不凑窗口。BaoStock 连接串行，失败尝试与分页请求计入持久化的北京时间每日 50000 次额度。

行情默认使用 eltdx 内置服务器列表，首次请求才连接，不在启动时测速。已有配置中的 `host`/`port` 仍会覆盖默认列表；`127.0.0.1:7709` 仅适用于本机确有行情服务的场景，使用内置列表时删除这两个字段并重启。双源、分页和排队共用本次总截止时间；BaoStock 的连接、发送和每次接收也受该截止限制，主源耗尽预算后不会重新为补源分配时间。

七项因子为 `volume_ratio`、`cumulative_change`、`yesterday_change`、`opening_change`、`ma_deviation`、`average_amount`、`range_amplitude`。因子只计算单股数值；选股方案决定阈值、评分、同分顺序、截取及后置剔除。当前表单方案按保存的条件依次筛选，已淘汰项可跳过后续步骤，仍可能改变入选或顺序的未决数据阻断整轮。成交额条件以万元填写，指标单位元。调整后的价格形态和累计变化不表示实际持有收益。

配置的本地因子目录下，每个可信 Python 文件可公开一个 `FACTOR: FactorDefinition` 或 `PLAN: SelectionPlan`。因子用 `FactorRequirement` 声明所需行情，从只读 `FactorInputs` 和 Decimal 参数计算 `FactorValue(value, basis)`，或返回 `FactorUnavailable(reason)`。选股方案声明标识、版本、规则和 `select(run)`；通过 `run.measure(candidate, step, factor_id, parameters)` 取得带证据的单股数值，计算参数只传指标需要的字段。方案返回 `SelectionDecision(ordered, audit, blocked_reason)`，审计按来源顺序覆盖原批次并保留已取的证据，阻断时不得交付买入候选。同一方案可被多个股池引用。文件只在启动时加载，修改规则应更新版本并重新保存配置；只安装审核过的代码。接口见 [选股合同](contracts/factors.py)。

股池页「开始本轮筛选」只生成有序买入候选与逐股审计；多组合股池须选择已保存的轮询组合，停用自动轮询的组合仍可手动筛选，显式空组合不可运行。「买入检查」单独执行。相同请求标识查询原任务，主动重跑产生新的运行；任务进度可查原方案版本、规则和审核结果。保存当前股池配置需要带编辑时的 `If-Match` 修订号，新建使用 `0`；冲突后刷新当前配置。

## 核对、维护与单次切换

受理与成交分开，可靠逐笔才更新账本；本金、费用和预占分别核算。可能发送、未知、部分成交以及跨日查无记录均不能盲目重发。查询、撤单与发送同账户串行；停止封住后续放行，期限耗尽但外部调用尚在途时保留资源和目录锁，明确显示未关闭。

系统状态与委托页提供只读账户查询，普通「刷新」只读取已保存记录。页面区分未配置、未查询、忙碌、查询失败、部分证据缺失和观测过期；超过五秒不等于终端断线。最近成功时间保留供诊断，过期余额不作为当前可用资金。独立验收记录、来源自报证券确认标志和旧证券板块查询范围不再是查询前置条件；发送、撤单及账本核对仍逐次校验。

在设置页创建经校验的备份；恢复须选择备份并明确确认。应用停止接收交易工作、完成收尾并关闭存储后才替换文件；恢复成功后需重新启动。Web 无法启动时保留现场，按停机切换指南处理。

启动在数据目录锁内将通过校验的新格式 DB8、DB9、DB10、两种 DB11（仅调度扩展或仅恢复扩展）、DB12 及 DB13 升级至 DB14。先将停机副本保存在 `maintenance-*/before-migrate`，校验备份后暂存转换，再校验安装后的记录，最后恢复交易核心。缺件、身份不符、维护中断及其他版本阻断启动并保留原现场；不会导入旧 backend 的 0001–0010 链或原地降级。备份包含 `config.toml`、`trading.sqlite3`、`manifest.json`，校验版本、实例、大小、SHA256 和记录合同；秘密不进入清单。

旧池按可验证的外部策略 ID 转换。无启用因子且按来源排序的可等价规则保留各池独立配置与轮询；开盘排序或筛选条件等不能保证等价时，股池页保留旧值供对照，待明确保存策略、方案和轮询组合后运行。持仓、预占及原任务证据保留，旧自动买卖授权关闭。

恢复关闭双自动并保留账户暂停，需完整历史和逐笔追补，总持仓相同不足以通过。公开 `Core.catch_up`、`reconcile_external`、`resume` 分别对应详细补核、日常外部成交核对和独立解除指定暂停；时间异常另需 `recover_time`。HTTP 路径保持 `/api/recovery/catch-up`、`/api/orders/reconcile-external`、`/api/recovery/resume`。解除暂停不会开启自动开关或重放旧任务。

首次切换须停止旧进程和调度、核对旧在途事实并验证停机备份，再用新源码入口升级工作副本。先观察候选和顺序，对照通过后才逐范围重开自动。回退依据切换后是否可能发单或撤单，见 [Windows 验收与停机切换](docs/deployment/windows-acceptance.md)。

## 开发与验证

```sh
python -m pip install -e '.[dev]'
ruff check app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py main.py tests
ruff format --check app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py main.py tests
ty check app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py main.py tests
python -m pytest -q
npm --prefix web ci
npm --prefix web run check
npm --prefix web test
npm --prefix web run build
```

工作树共享工具时为 ty 指定 `--python`。Web 写请求校验精确 Origin、Host 和本机客户端。Vite 仅清理 `web/static`；提交前端修改时提交产物。Windows CI 执行 Python 检查和测试以及 Web 检查、测试与构建。

## 许可证与验收边界

源码保留 [eltdx 原许可证](third_party/eltdx-3.3.5-LICENSE.txt)：**ELTDX Non-Commercial Learning and Data Research License**。上游仅允许个人学习、数据接口与格式研究及非商业用途，明确禁止 production service、automated trading service、商业活动和获利再发行等用途；本项目没有声明获得其他授权，旧 rustdx MIT 不能替代该许可。部署用途须符合原文与适用第三方协议。

本仓库离线验证覆盖启动、合同、故障恢复和源码资源。来源实际日期及开盘语义、逐市场规则、真实 Windows 查询、委托、撤单和恢复须分别现场验证；程序按终端当前能力与市场规则逐次校验。
