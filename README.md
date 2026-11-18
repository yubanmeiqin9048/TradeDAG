# 轻量交易系统

个人单账户、本机 A 股管理核心，提供运行总览、股池、持仓、委托与成交、系统状态五个页面。规格 [#38](https://github.com/yubanmeiqin9048/trading/issues/38) 和决议 #36/#37 规定当前框架；#17 中未被改写的买卖、预算、因子与恢复业务继续有效。

共享合同位于 `contracts`，核心只依赖合同和标准库；各能力直接在根目录分包，`app` 显式装配一个核心、队列和账户会话，管理、CLI、调度共用入口。源码入口为 `python -m cli`，安装命令为 `trading`。生产运行无需 Node。

## 安装与启动

仅支持 Windows，要求 Python >=3.12。以下命令在 PowerShell 中运行，`python` 为所用环境的 `python.exe`；源码开发可先创建 `.venv` 并安装 `.[dev]`。wheel 内含已构建的 `web/static` 页面与资产。

```powershell
python -m pip install 'C:\发行目录\local_trading-0.1.0-py3-none-any.whl'
trading init --data-dir 'C:\本机数据\独立新目录'
trading serve --data-dir 'C:\本机数据\独立新目录'
```

浏览器访问 <http://127.0.0.1:8765>。`serve` 是单进程、单 worker 入口。数据目录须位于本机磁盘并与程序目录分离；同一目录由操作系统锁独占。`init` 只接受空现场，不覆盖已有数据；首次、重启和恢复后自动买卖关闭，未配置终端仍可查看管理页面。

## 本机配置与业务配置

先由 `--data-dir` 选目录；只给 `--config` 时选其父目录，该文件必须名为 `config.toml`。两者同时给出须指向同一目录，TOML 不能重定向现场。默认目录为 `%LOCALAPPDATA%\LightweightTrading`。`--host`、`--port` 覆盖配置中同名监听项，其次使用文件，缺省为 `127.0.0.1:8765`；仅允许该本机地址及 1024–65535 端口。旧 `TRADING_*` 环境别名和扁平 TOML 已取消。

初始化生成格式、DB13、配置版本和实例身份；保留文件顶层身份字段。其余字段按职责分段，下面是连接配置部分，直接编辑初始化文件对应段落：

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
[acceptance]
implementation = "records"
```

真实终端配置需明确 `configured = true`、账户及绝对路径；这不替代现场准入。可信因子目录也须绝对路径。`simulation` 用于显式离线装配，模拟证据不能开放生产能力。未知字段和非法组合拒绝加载；凭据只保存在受当前用户权限保护的本机文件中，不进入业务快照或公开输出。

预算、槽位、买卖规则、因子、处理顺序和轮询安排由股池 API 保存到 SQLite，完整配置原子产生新版本；任务固定接收时的快照。调度卖出间隔与原单跟踪由 `GET/PUT /api/automation/settings` 管理，默认 5 秒、启用跟踪，保存在数据库。自动买卖分别通过当前范围预览与确认开启。轮询只安排北京时间未来格点，持仓卖出与原单查询独立，不补跑错过刻度。关闭自动开关不会自动撤单。

## 候选、统一行情与因子

选股来源保持 `gushi` 协议；一个股池每天一个完整候选批次。待发布、成功空批次、失败和同日冲突分别表示；来源顺序保留，候选不能直接当委托。开盘排序与因子使用统一行情的同一版本指标，候选附带开盘字段不自动回退。

SDK 基准固定为 **eltdx 3.3.5** 和 **BaoStock 0.9.4**。eltdx 主供、BaoStock 补充缺失历史字段或完整日线；重叠可比数据真实冲突保留双方证据并阻止相关消费，历史不能冒充实时盘口。价格与金额单位元、数量股、涨幅百分数。实时源时刻、获取墙钟和单调时钟年龄均须在 [0,5] 秒；日历按共用上交所 A 股日期依据声明实际覆盖，完整缓存最多回退 24 小时，重读保留原获取时间。历史截至昨日，停牌、缺日、上市不足不凑窗口。BaoStock 连接串行，失败尝试与分页请求计入持久化的北京时间每日 50000 次额度。

行情默认使用 eltdx 内置服务器列表，首次请求才连接，不在启动时测速。已有配置中的 `host`/`port` 仍会覆盖默认列表；`127.0.0.1:7709` 仅适用于本机确有行情服务的场景，使用内置列表时删除这两个字段并重启。双源、分页和排队共用本次总截止时间；BaoStock 的连接、发送和每次接收也受该截止限制，主源耗尽预算后不会重新为补源分配时间。

七项因子为 `volume_ratio`、`cumulative_change`、`yesterday_change`、`opening_change`、`ma_deviation`、`average_amount`、`range_amplitude`。因子只计算单股数值；选股方案决定阈值、评分、同分顺序、截取及后置剔除。当前表单方案按保存的条件依次筛选，已淘汰项可跳过后续步骤，仍可能改变入选或顺序的未决数据阻断整轮。成交额条件以万元填写，指标单位元。调整后的价格形态和累计变化不表示实际持有收益。

配置的本地因子目录下，每个可信 Python 文件可公开一个 `FACTOR: FactorDefinition` 或 `PLAN: SelectionPlan`。因子用 `FactorRequirement` 声明所需行情，从只读 `FactorInputs` 和 Decimal 参数计算 `FactorValue(value, basis)`，或返回 `FactorUnavailable(reason)`。选股方案声明标识、版本、规则和 `select(run)`；通过 `run.measure(candidate, step, factor_id, parameters)` 取得带证据的单股数值，计算参数只传指标需要的字段。方案返回 `SelectionDecision(ordered, audit, blocked_reason)`，审计按来源顺序覆盖原批次并保留已取的证据，阻断时不得交付买入候选。同一方案可被多个股池引用。文件只在启动时加载，修改规则应更新版本并重新保存配置；只安装审核过的代码。接口见 [选股合同](contracts/factors.py)。

股池页「拉取并筛选」只生成有序买入候选与逐股审计。「买入检查」单独执行。相同请求标识查询原任务，主动重跑产生新的运行；任务进度可查原方案版本、规则和审核结果。保存当前股池配置需要带编辑时的 `If-Match` 修订号，新建使用 `0`；冲突后刷新当前配置。

## 核对、维护与单次切换

受理与成交分开，可靠逐笔才更新账本；本金、费用和预占分别核算。可能发送、未知、部分成交以及跨日查无记录均不能盲目重发。查询、撤单与发送同账户串行；停止封住后续放行，期限耗尽但外部调用尚在途时保留资源和目录锁，明确显示未关闭。

```sh
trading backup --data-dir /本机数据 --backup /本机备份/新备份目录
trading migrate --data-dir /本机数据
trading restore --data-dir /本机数据 --backup /本机备份/完整备份目录
```

启动在数据目录锁内将通过校验的新格式 DB8、DB9、DB10、两种 DB11（仅调度扩展或仅恢复扩展）及 DB12 升级至 DB13。先将停机副本保存在 `maintenance-*/before-migrate`，校验备份后暂存转换，再校验安装后的记录，最后恢复交易核心。缺件、身份不符、维护中断及其他版本阻断启动，保留原现场；旧 backend 的 0001–0010 链不导入，也不原地降级。三个停机维护入口使用同一目录锁。备份包含 config.toml、trading.sqlite3、manifest.json，校验版本、实例、大小、SHA256 和记录合同；秘密不进入清单。

旧池按可验证的外部策略 ID 转换。无启用因子且按来源排序的可等价规则保留各池独立配置与轮询；开盘排序或筛选条件等不能保证等价时，股池页保留旧值供对照，待明确保存策略、方案和轮询组合后运行。持仓、预占及原任务证据保留，旧自动买卖授权关闭。

恢复关闭双自动并保留账户暂停，需完整历史和逐笔追补，总持仓相同不足以通过。公开 `Core.catch_up`、`reconcile_external`、`resume` 分别对应详细补核、日常外部成交核对和独立解除指定暂停；时间异常另需 `recover_time`。HTTP 路径保持 `/api/recovery/catch-up`、`/api/orders/reconcile-external`、`/api/recovery/resume`。解除暂停不会开启自动开关或重放旧任务。

首次切换须停止旧进程和调度、核对旧在途事实、保留旧程序/配置/数据副本，再用独立新目录显式初始化。移除旧源码目录不删除用户现场，新库不表示外部账户没有未决。具体停机、离线便携构建与独立现场验收步骤见 [部署指南](docs/deployment/windows-acceptance.md)。

## 开发与验证

```sh
python -m pip install -e '.[dev]'
ruff check acceptance app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py cli.py tests
ruff format --check acceptance app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py cli.py tests
ty check acceptance app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py cli.py tests
python -m pytest -q
npm --prefix web ci
npm --prefix web run check
npm --prefix web test
npm --prefix web run build
python -m build --wheel --no-isolation
```

工作树共享工具时为 ty 指定 `--python`。Web 开发命令 `npm --prefix web run dev` 保留 `/api` 到本机后端代理，正式操作联调用同源构建页；写请求校验精确 Origin、Host 和本机客户端。Vite 仅清理 `web/static`；提交前端修改时提交产物。Node 26 的 Web Storage 标志同时传给 Vitest worker。CI 检查 Windows 根 Python 与 Web，完整发行的仓库外安装、无实现依赖核心及隔离便携演练记录见 [#55 验证](https://github.com/yubanmeiqin9048/trading/issues/55#issuecomment-6907797890)。

## 许可证与验收边界

发行包保留 [eltdx 原许可证](third_party/eltdx-3.3.5-LICENSE.txt)：**ELTDX Non-Commercial Learning and Data Research License**。上游仅允许个人学习、数据接口与格式研究及非商业用途，明确禁止 production service、automated trading service、商业活动和获利再发行等用途；本项目没有声明获得其他授权，旧 rustdx MIT 不能替代该许可。部署用途须符合原文与适用第三方协议。

本仓库离线验证只证明合同、故障恢复、资源和安装行为。来源实际日期/开盘语义、逐市场规则、真实 Windows 查询/委托/撤单/恢复及便携包现场验收各自记录；未通过能力保持关闭，不自动接管真实账户或启动实际交易服务。
