# 轻量交易系统

单账户、本机管理核心。提供运行总览、股池、持仓、委托与成交、系统状态五个入口，以及配置检查、可查询任务和独立自动买卖开关。来源、市场和 Windows 交易终端尚未验收，交易操作保持阻止。

## 启动

要求 Python >=3.12。仓库包含已构建前端，运行时无需 Node。

```sh
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
export TRADING_DATA_DIR=/本地磁盘/独立数据目录
.venv/bin/python -m trading init
.venv/bin/python -m trading serve
```

Windows 使用 `.venv\Scripts\python.exe`、`.venv\Scripts\pip.exe`，并以 PowerShell `$env:TRADING_DATA_DIR = 'C:\本机交易数据'` 设置环境变量。浏览器打开 <http://127.0.0.1:8765>。核心只监听该地址、只使用一个 worker；禁止通过其他 Uvicorn 命令或多 worker 启动。数据目录必须与程序目录分离且位于本地磁盘，不使用网络映射目录。

`init` 只用于新目录，不覆盖已有数据库；普通启动绝不自动迁移。同一数据目录只能运行一个核心。升级先停止核心并备份，再执行 `python -m trading migrate`；有版本变化时先创建迁移前备份。不支持自动降级。

## 部署配置

优先级为 `TRADING_*` 环境变量 > 本机 TOML 文件 > 默认值。先使用 `TRADING_DATA_DIR` 选择数据目录；Linux 默认为 `${XDG_DATA_HOME:-~/.local/share}/lightweight-trading`，Windows 适配目标为 `%LOCALAPPDATA%/LightweightTrading`。随后读取该目录中的 `config.toml`；TOML 不允许重定向数据目录。使用 `TRADING_CONFIG` 或 `--config` 可显式选择其他本机配置文件，备份记录并恢复实际配置路径。示例：

```toml
config_version = 1
port = 8765
# terminal_path = 'C:\交易终端\xiadan.exe'
# source_token = '在本机填写凭据'
```

支持 `host`（只能 `127.0.0.1`）、`port`、`static_dir`、`terminal_path`、`source_token`。对应变量如 `TRADING_PORT`、`TRADING_SOURCE_TOKEN`。凭据仅显示“是否配置”，不回传页面或错误；不要将本机配置提交到 Git。股池等业务配置只从数据库管理，不接受 TOML 业务字段。自动买入和自动卖出首次和重启后均关闭。

所有操作 API 要求 `Host: 127.0.0.1:<端口>`、本机客户端和精确 `Origin: http://127.0.0.1:<端口>`，浏览器自动提供 Origin。只开放管理 UI 与同源调用。

## 开发与验证

```sh
.venv/bin/ruff check backend
.venv/bin/ruff format --check backend
.venv/bin/ty check backend
.venv/bin/python -m pytest -q
npm --prefix frontend ci
npm --prefix frontend test
npm --prefix frontend run build
```

前端构建输出到 `backend/trading/static/` 并随 Python 包发布。修改前端后须重新构建并提交产物。开发可以执行 `npm --prefix frontend run dev` 查看 UI；受同源保护限制，实际操作联调应构建后由后端提供。Node 26 测试关闭实验性 Web Storage 以兼容 jsdom；Windows 运行测试可先设置 `$env:NODE_OPTIONS='--no-experimental-webstorage'` 后执行 `npx vitest run`。

离线测试不能替代来源在线验收、各市场准入或 Windows 实机验收。

## 扩展入口

- `backend/trading/services.py`：`OperationRequest`、`TaskProgress`、`TaskService.submit(request, trigger)`，人工与调度共用。稳定 `request_id` 重复请求返回原进度，不同操作复用标识报冲突。
- `backend/trading/api.py`：`create_app(settings)`；`GET /api/overview`、`GET /api/status`、`POST /api/operations`、`GET /api/operations/{operation_id}`。
- `backend/trading/deployment.py`：显式初始化/迁移、进程锁、`open_runtime`。Alembic 修订位于包内 `migrations/versions`。
- 任务先持久化 queued 再交给串行后台执行器；重启后未结束任务标为 interrupted，等待核对，不自动重发。任务 completed 仅表示该操作完成，不能作为委托受理或成交证据。

## 日历与历史数据

BaoStock 0.9.4 提供项目共用交易日历与不复权日线。核心在启动后通过串行后台执行器刷新日历；每日首次使用重新刷新所需日期。请求具有 15 秒总截止时间，登录、首次请求、翻页及失败尝试均计入持久化的每日 50000 次额度。系统状态页面展示实际缓存覆盖、最近成功时间、缺日、过期、来源失败和独立的来源验收状态。

日期采用 Asia/Shanghai。非交易日不会回退最近交易日下单；历史窗口截至昨日，停牌占位行、缺日和无效数据使相关因子不可计算。价格与 preclose 单位元，成交量股、成交额元；同一历史输入只使用 BaoStock 数据。日历缓存完整且距成功获取不超过 24 小时时，可在普通来源失败后继续使用；日期冲突保留暂停，需核对。BaoStock 声明的日历合同为上交所，项目共用作 A 股日期依据不代表供应商承诺三所独立覆盖。

公共入口为 `Runtime.calendar`、`Runtime.history`，分别提供 `current_trading_date`、`previous_trading_date`、`history_window`、`holding_days` 和 `window`、`for_dates`。离线测试可在 `create_app`、`open_runtime` 或 `Runtime` 显式注入 `market_source` 与 `clock`，适配器可注入 `BaoStockTransport`。真实来源覆盖、独立现金分红/送转/配股样例及北交所历史数据仍待验收，离线服务通过不会开放依赖这些能力的交易。

## 股池与候选

股池页面 `/pools` 可新增股池、独立选择五个已研究来源，显式保存来源、处理顺序、北京时间轮询安排与候选排序。保存整份配置产生版本及时间；任务接收时固定完整配置快照，修改只用于后续轮次。自动调度按已保存的轮询安排处理当天未来刻度，拉取、筛选后仅在明确开启自动买入且全部准入通过时检查买入；不补跑错过的旧刻度。持仓卖出检查独立于股池轮询及自动买入，已有委托独立跟踪。来源目录来自研究样本，实际可用性由请求结果确认。

人工拉取通过 `TaskService.submit(OperationRequest(action="pull_candidates", target_id=股池标识, request_id=稳定标识), trigger)`，与调度共用入口；人工可绕过轮询安排，不能绕过日历、北京时间自然日期与显式请求/返回日期校验。HTTPX 固定请求 `https://www.gushi.in/quant_api/v1/pools`，令牌仅从本机 `source_token` 使用，不回传 URL、响应错误原文或凭据。

每股池每天保存一个完整批次；重复请求可查询原任务，重复拉取保持批次标识。404 `no_data` 显示等待发布，不记为空股池；当日成功空响应才记为零候选。同日切换来源或候选身份变化保留原批次并显示原因。异常保留最近成功展示、标记过期。来源顺序与开盘涨幅升降序均稳定，同值保留来源顺序，缺失值显示“—”并解释阻止原因。

候选保留六位证券代码、来源顺序、日期、来源、获取时间及开盘字段有效性。来源单位、昨收参考价语义与市场映射仍待验收；数值排序为预览，不开放交易。页面不编辑凭据。

公共入口为 `Runtime.pools.save/list/get`、`GET /api/pools`、`GET /api/pools/{pool_id}` 与 `PUT /api/pools/{pool_id}`。离线测试可在 `create_app`、`open_runtime` 或 `Runtime` 注入 `pool_transport=httpx.MockTransport(...)` 和 `clock`；任务查询包含 `configuration_snapshot`、`requested_date` 和 `batch_id`。新增数据库修订 `0003_pools`，已有目录须停机后显式迁移。

## 因子筛选与可信本地扩展

股池配置中的 `factors` 按列表顺序声明 `factor_id`、`enabled`、`parameters`，没有参数默认值。七项内置标识为 `volume_ratio`、`cumulative_change`、`yesterday_change`、`opening_change`、`ma_deviation`、`average_amount`、`range_amplitude`；目录及参数 schema 由 `GET /api/pools` 的 `factors` 提供。成交额上下限配置单位万元，指标存储单位元。全部启用项按 AND 组合且不短路：有淘汰项则总体淘汰；否则存在不可计算项则总体不可计算；其余通过。无启用项不额外过滤，交易准入仍独立校验。

筛选通过 `TaskService.submit(OperationRequest(action="screen_candidates", target_id=股池标识, request_id=稳定标识), trigger)` 执行，人工与调度共用。它使用当天有效候选批次及请求时固定的股池配置，`Runtime.pools.get` 和 API 返回 `screening`，包含操作、批次、日期、配置版本/快照和逐股票逐因子解释。`Runtime.screening.screen(candidates, factors, trading_date)` 是只筛选的业务入口，不负责排序、预算、卖出或交易。新增数据库修订 `0004_factors`，已有目录须停机备份后显式迁移。

历史累计变化使用逐日 `close/preclose` 连乘。调整序列用 `a_d=preclose_d/close_(d-1)`，同日价格乘以后续日至昨日的系数积，再求均线或高低极值；该变化不是实际持有收益。来源正常返回的 `pctChg` 在公布精度内与 `close/preclose` 核对。开盘字段仍语义待验收时不可计算；固定开盘指标不使用实时盘口的五秒期限。离线算例仅证明算法，来源、市场与终端的真实准入保持关闭。

可信因子放在所选数据目录的 `factors/*.py`，仅在核心启动时读取，不热加载。每个文件公开一个 `FACTOR: trading.factors.FactorDefinition`，提供唯一标识、中文名称、严格的 Pydantic 参数模型、`required_history(parameters) -> int`（截至昨日所需交易日数，零表示不需历史）、`evaluate(inputs, parameters) -> FactorValue`，以及可选 `needs_opening=True`。`FactorInputs` 提供证券代码、本次交易日、只读日线元组和已校验开盘涨幅；参数是只读映射，结果声明有限 Decimal 指标、中文条件、布尔通过和中文原因。不得自行请求数据、修改输入/外部状态或调用交易终端。

加载失败或重复标识阻止引用配置；运行异常或非法返回只使相关股票该项不可计算，继续其他项和股票。管理页面没有代码上传、编辑或执行入口。同进程加载按可信代码处理，不提供安全沙箱或卡死恢复保证；仅安装自己审核过的代码，修改后重启核心。


## 中断核对与停机备份恢复

重启关闭自动买卖，串行读取旧动作并查询资金、持仓、委托及成交；明确未发送的旧动作结束并释放预占，可能发送者保留未知与预占，不补发。已受理委托继续跟踪，跨日空查询不视为终态。委托页面可逐单填写合同、原委托日、真实成交编号、实际成交日、累计金额及费用和股池份额；通过核对后仍须另行恢复指定暂停范围，自动买卖继续关闭。

关闭核心停止接收任务和后续发送，最多等待两秒；外部调用尚未返回时，管理生命周期可以退出，但宿主进程仍活着时继续保留数据目录锁和依赖资源，直至后台工作线程真实结束。不强杀终端、不自动撤单。进程结束后，下次启动仍依据持久化的可能发送证据核对。

```sh
.venv/bin/python -m trading backup
.venv/bin/python -m trading migrate
.venv/bin/python -m trading restore --backup /独立数据目录/backups/backup-完整目录名
```

以上入口均须核心已停止并取得同一目录锁；占用时拒绝。备份包含 SQLite 一致快照、本机配置原文、程序/数据库/配置版本、时间、大小及 SHA-256 清单，环境变量凭据不写入备份。本机配置及备份可能含凭据，使用仅当前用户可读写的文件权限保存。

迁移先完整备份再设置维护记录并显式升级；失败或中断保留现场及备份并禁止普通启动。恢复先校验哈希、数据库完整性和兼容版本，替换前保留当前一致副本；当前数据已损坏时保留原始现场副本。恢复失败留下维护记录，不换空库；不支持反向迁移。

旧备份恢复后全账户暂停。委托页面展示备份后缺失的委托、成交及股池归属差异；必须核对完整历史覆盖和逐笔证据，账户总持仓一致不足以解除暂停。缺少历史覆盖、损坏现场无法可靠重建或发现无法关联归属的交易时继续暂停，先补齐终端及人工证据。生产终端查询与历史覆盖尚待 Windows 实机验收，因此生产恢复不会凭离线测试自动开放交易。

公开恢复入口：`OrderService.reconcile(ManualReconciliationRequest)`、`resume(ResumeRequest)`、`catch_up(RecoveryCatchupRequest)`；API 为 `POST /api/orders/reconcile`、`POST /api/recovery/resume`、`POST /api/recovery/catch-up`。所有核对及恢复请求使用稳定标识并保留成功/失败审计，重复同一请求返回原记录。

日常外部手工交易核对入口为委托页面的“日常外部成交核对”、`OrderService.reconcile_external(ExternalReconciliationRequest)` 及 `POST /api/orders/reconcile-external`。须确认证券、初始历史边界至本次北京时间日期的完整覆盖，以及每笔原委托日、实际成交日、合同、成交编号、真实买卖方向、数量、金额、费用和账户外部归属。终端必须独立证明方向，缺证据时继续暂停。核对只调整已证实外部份额，不接管股池 lot；通过后仍须单独恢复暂停，自动开关保持原状态。

首次可靠账户快照同时保存可信历史覆盖与已反映成交集合，避免同日旧成交重复计入。已有数据目录或首次快照缺少该证据时，不用后来的总量或历史覆盖替换旧基线，日常核对保守阻止并说明原因；旧备份继续沿原逐笔补核入口处理。数据库修订为 `0010_external_reconciliation`，已有目录须按上面的停机、备份、显式迁移流程升级。
