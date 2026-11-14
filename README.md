# 轻量交易系统

单账户、本机管理核心。目前提供运行总览、股池配置与当天候选、系统状态、配置检查及可查询任务。来源、市场和 Windows 交易终端尚未验收，交易操作保持阻止。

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

优先级为 `TRADING_*` 环境变量 > 本机 TOML 文件 > 默认值。使用 `TRADING_CONFIG` 或 `--config` 指定文件，默认读取当前目录 `.trading.toml`。示例：

```toml
data_dir = 'C:\本机交易数据'
port = 8765
# terminal_path = 'C:\交易终端\xiadan.exe'
# source_token = '在本机填写凭据'
```

支持 `host`（只能 `127.0.0.1`）、`port`、`data_dir`、`static_dir`、`terminal_path`、`source_token`。对应变量如 `TRADING_PORT`、`TRADING_SOURCE_TOKEN`。凭据仅显示“是否配置”，不回传页面或错误；不要将本机配置提交到 Git。股池等业务配置只从数据库管理，不接受 TOML 业务字段。自动买入和自动卖出首次和重启后均关闭。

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

股池页面 `/pools` 可新增股池、独立选择五个已研究来源，显式保存来源、处理顺序、北京时间轮询安排与候选排序。保存整份配置产生版本及时间；任务接收时固定完整配置快照，修改只用于后续轮次。轮询安排现阶段仅保存，自动调度由后续能力实现。来源目录来自研究样本，实际可用性由请求结果确认。

人工拉取通过 `TaskService.submit(OperationRequest(action="pull_candidates", target_id=股池标识, request_id=稳定标识), trigger)`，与调度共用入口；人工可绕过轮询安排，不能绕过日历、北京时间自然日期与显式请求/返回日期校验。HTTPX 固定请求 `https://www.gushi.in/quant_api/v1/pools`，令牌仅从本机 `source_token` 使用，不回传 URL、响应错误原文或凭据。

每股池每天保存一个完整批次；重复请求可查询原任务，重复拉取保持批次标识。404 `no_data` 显示等待发布，不记为空股池；当日成功空响应才记为零候选。同日切换来源或候选身份变化保留原批次并显示原因。异常保留最近成功展示、标记过期。来源顺序与开盘涨幅升降序均稳定，同值保留来源顺序，缺失值显示“—”并解释阻止原因。

候选保留六位证券代码、来源顺序、日期、来源、获取时间及开盘字段有效性。来源单位、昨收参考价语义与市场映射仍待验收；数值排序为预览，不开放交易。页面不编辑凭据。

公共入口为 `Runtime.pools.save/list/get`、`GET /api/pools`、`GET /api/pools/{pool_id}` 与 `PUT /api/pools/{pool_id}`。离线测试可在 `create_app`、`open_runtime` 或 `Runtime` 注入 `pool_transport=httpx.MockTransport(...)` 和 `clock`；任务查询包含 `configuration_snapshot`、`requested_date` 和 `batch_id`。新增数据库修订 `0003_pools`，已有目录须停机后显式迁移。
