# TradeDAG

TradeDAG 是个人单账户 A 股交易工作台。你可以用有向无环图编排多来源选股、具名股票池跟踪、通达信表达式与公式计算，以及买入、卖出和调仓策略。工作台以统一股票集合贯穿画布，将交易操作统一换算为本次目标仓位，跟踪原单，并按成交更新交易单元账本。

`Windows / Linux` · `Python 3.14+` · `FastAPI + React` · `Web 界面仅限本机访问`

[核心特性](#核心特性) · [架构概览](#架构概览) · [快速开始](#快速开始) · [插件机制](#插件机制) · [文档导航](#文档导航) · [本地开发](#本地开发)

---

> 提交委托前请注意：
>
> 工作台通过插件读取外部数据并向券商终端提交委托。
>
> - 本地库为空不代表账户没有资产。本地账本基于终端核对基准、已确认成交与原单预占推算，不把未知当作零。
> - 新建或复制的触发入口默认暂停且实盘、模拟提交许可均为关闭；已开启的提交许可持久保存，跨日、暂停恢复、重启及保存修改后继续生效，直到用户主动关闭。
> - 发送超时后，工作台不重发。收到撤单回显时仍保留预占。结果未知时，工作台继续按原单身份核对。

## 核心特性

- **轻量化工作流与具名股票池**：按触发、获取、处理、执行四类菜单搭建流程（共 15 类核心节点，含设置单元仓位 `position_limit`），支持从出口点击「＋」自动连接与配置、在线上插入节点、复制节点组、自动排版、撤销重做及自动暂存草稿。统一股票集合按市场和代码去重并保留来源、各单元持仓、在途委托与入池快照；具名股票池支持长期或北京时间当日有效并可跨图读写。单路筛选直接写条件，添加第二路时再选择按顺序匹配（互斥）或分别匹配（独立），支持连续次数/持续秒数确认与每次/首次/穿越放行；排序支持逐项排序（同值再比）与归一化加权评分两种方式，并保留内联取前 N 只（`top_n`）。触发入口支持手动、多时刻定时、交易日窗口间隔、股票池变化及委托事件，支持整图或局部试运行与会话隔离调试。
- **表达式、通达信公式库与集合统计**：节点表达式与公式库共用受支持的通达信子集，百分比与涨跌幅、收益率、仓位占比等比例指标统一按 `0..1` 比例口径（`0.2` 表示 20%）、金额按元，支持跨证券/指数引用、自动取历史末值与单股缺失回退。直接行情字段只提供价格/金额（元）、比例、自然日数与品种类型（不含股数字段）；通达信公式符号（`V/VOL`、`DYNAINFO(8)`、`CAPITAL`、`TOTALCAPITAL`）保持原生手数口径，持仓与委托字段保持股/份口径。计算节点可顺序定义多个命名字段并统计集合数量、条件占比、均值、极值与个体权重；支持单股、单份持仓与当前集合批量试算及引用核查。
- **统一目标仓位与混合交易单元**：买入、卖出和调仓共用统一交易节点并可原位切换，同轮可混选实盘与虚拟交易单元，委托限价支持对手盘口、同侧盘口（1–5 档）与基准值三种方式（可按元或按比例偏移并可选截断至涨跌停边界）；支持单元持久基准与单日临时总仓位上限、可选只读外部仓位建议接入、买入 4 模式（固定股数/固定金额/单元总资产比例/平分剩余预算，含按剩余名额留余）、买入上限递补、满持股数后给已有持仓加仓、买卖按显式优先级对称裁决、同来源未发计划替换及同单元同股在途串行撤单。每个入口独立管理启停与实盘/模拟持久提交许可，未授权环境仅预览。
- **运行追溯与明细保留**：在画布上可跟随最新轮次或固定某一轮，按证券代码或简称高亮全部经过路径并查看各单元的判断、名次、快照、计划、原单与成交，历史始终按原修订和冻结公式快照回放。正式轮次摘要、出口统计、统计分母及全部实盘/模拟交易依据（含已发未成交原单）永久保留，其余普通逐股中间明细统一默认保留 30 天并支持调整或永久保留。
- **历史回测与画布回放**：独立历史回测页面（`#/backtests`）与工作流画布回放共用同一增量步进核心，支持多工作流协同回测、配置预检、标准分钟级与精细分笔级双模撮合、基准对比与报告并排对比，严格按虚拟时点防穿越合成历史行情与除权除息复权，使用独立历史行情缓存库、来源响应归档库与回测库隔离正式交易事务。报告的“假设与数据质量警示”按源节点汇总异常根因，列出下游传播、节点阻断和股票池覆盖失败次数。点击证券样本旁的轮次按钮可定位源节点，保留逐股明细时还可查看证券路径。
- **多维交易分析总览默认首页**：打开工作台默认进入交易数据分析总览（`#/`），提供全站环境筛选（全部/实盘/模拟）、时间范围（近 7 天/近 30 天/近 90 天/全部）与交易单元/工作流/交易日下钻、全范围四项工作状态脉搏（运行中工作流、待确认计划、未完成委托、异常事项，点击直达对应业务页）、核心交易绩效 KPI 与今日盈亏、累计已实现收益与回撤曲线、多维行为分布与执行转化漏斗，以及分页当前持仓、历史买入归因、每笔平仓与多维归因排行；未连接终端或缺少有效行情时明确提示原因而不显示为零。
- **独立交易单元账本**：按持股名额、生效总仓位上限与可选单股仓位上限隔离多个交易单元，相同证券跨单元不合并；实盘区分本地推算决策口径与终端实测基准，支持外部人工成交归属与未分配资产核对；虚拟单元无需连接终端即可独立管理资金、实时五档与集合竞价撮合及周期盈亏。
- 终端接入、选股来源、行情来源和仓位建议由独立插件提供。未安装插件时也能启动工作台。
- 工作台只监听 `127.0.0.1`，前端资源均在本机加载。写请求须通过同源 `Origin` 校验。手动触发、查询或撤销原单、补录证据还需要 `Idempotency-Key`。界面不回显已保存的凭据。

## 架构概览

```text
                    +-----------------------------------------------------------------+
                    |          Web 工作台 (127.0.0.1:8765, web/src/{...})              |
                    |          app          |         shared         |    features     |
                    +---------------------------------+-------------------------------+
                                                      | HTTP (/api/workbench) + SSE
                    +---------------------------------v-------------------------------+
                    |               TradeDAG 核心宿主 (src/tradedag/)                 |
                    |  L4: http   runtime   cli                                       |
                    |  L3: trading   workflow   backtest                              |
                    |  L2: advice   formula   market   sources   watchlist            |
                    |  L1: platform   plugin_host                                     |
                    |  L0: kernel                                                     |
                    +---------------------------------+-------------------------------+
                                                      | tradedag-sdk (框架 v3)
              +--------------------+------------------+------------------+--------------------+
              |                    |                                     |                    |
    +---------v---------+ +--------v----------+                +---------v---------+ +--------v----------+
    | plugins/<id>/     | | plugins/<id>/     |                | plugins/<id>/     | | plugins/<id>/     |
    | terminal (v2)     | | sources (v3)      |                | market (v9)       | | advice (v1)       |
    +-------------------+ +-------------------+                +-------------------+ +-------------------+
```

<details>
<summary>目录结构说明</summary>

| 目录 / 文件 | 职责 |
| --- | --- |
| `packages/tradedag-sdk/` | 独立插件公开开发 SDK（`tradedag_sdk`），仅依赖 `packaging` 与标准库，提供框架 v3 契约与 `tradedag-plugin check` 离线检查命令 |
| `src/tradedag/cli.py` / `start-tradedag.cmd` / `start-tradedag.sh` | Windows / Linux 正式启动入口（`python -m tradedag` / `tradedag`）与自动重启脚本 |
| `src/tradedag/kernel/` | 共享交易内核原语、纯数值与撮合/费用/时段规则、本地 `XshgCalendar`、事务协议与共享错误类型 |
| `src/tradedag/platform/` | 数据目录锁、四库 `StorageCluster`（主库、历史行情缓存库、来源与仓位建议响应归档库、回测库）、显式短事务运行时、备份恢复、SSE `ChangeFeed` 与结构化日志 |
| `src/tradedag/plugin_host/` | 插件发现、ZIP/Git/开发者可编辑安装、联合依赖解析、热重载与 `CapabilitySlot` 运行态槽位编排 |
| `src/tradedag/advice/` | 仓位建议观测服务、范围校验与历史响应归档消费 |
| `src/tradedag/formula/` | 通达信公式解析、AST 校验、滚动/持仓试算引擎、内置公式与私有 `_sql.py` 存储 |
| `src/tradedag/market/` | 实时行情缓存、历史行情独立缓存、虚拟时点切片合成与模拟撮合行情更新检测 |
| `src/tradedag/sources/` | 选股策略目录、观测去重、共享发布等待、快照共享与私有 `_sql.py` 存储 |
| `src/tradedag/watchlist/` | 具名股票池状态管理、变更追踪与私有 `_sql.py` 存储 |
| `src/tradedag/trading/` | 统一交易核心域：纯内存 `LedgerState` 账本、CQRS `analytics` 只读估值归因、`planning`、`venues`（实盘终端/实时模拟/历史回测执行场所）、`execution`、`account` 与无环 `TradingCoordinator` |
| `src/tradedag/workflow/` | DAG 工作流编译、自包含 `FieldSpec` 字段注册表、15 类节点实现与统一增量 `WorkflowEngine`（`LiveRoundEnv` / `DryRunRoundEnv` / `BacktestRoundEnv`） |
| `src/tradedag/backtest/` | 离散事件回测时钟、标准/精细双模回测运行器、画布回放与独立回测库报告存储 |
| `src/tradedag/runtime/` | 无环宿主装配（`open_workbench`）、四类能力槽位接线与后台监督器 |
| `src/tradedag/http/` | FastAPI 应用壳（`app.py`）、业务路由组（`routes/`）、请求响应模型（`forms.py`）、`openapi.py` 合同导出与同源静态托管 |
| `web/` | React + TypeScript + TanStack Router + Tailwind CSS 前端源码（`web/src/{app,shared,features}`）；`web/static/`、`web/openapi.json` 与 `web/src/shared/api/schema.ts` 为构建产物，不纳入 Git 追踪 |
| `examples/` | 终端接入、选股来源、行情来源与仓位建议的最小离线插件开发示例（框架 v3） |
| `plugins/` | 本地调试外部插件目录（`.gitignore` 忽略，宿主不内置插件） |

</details>

## 快速开始

### 环境要求

- Windows 或 Linux，Python **3.14** 或更新版本
- 从源码仓库运行需安装 **Node.js 26+** 以构建 `web/static` 前端静态产物（`web/static`、`web/openapi.json` 与 `web/src/shared/api/schema.ts` 不纳入 Git 追踪；正式发布的 Wheel 安装包在构建时通过 `setup.py` 自动内嵌 `web/static`，安装 Wheel 后运行无需 Node.js）

### 安装与启动

Windows（源码根目录 PowerShell）：

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .\packages\tradedag-sdk -e .
npm --prefix web ci
npm --prefix web run build
.\start-tradedag.cmd
```

Linux（源码根目录终端）：

```bash
python3.14 -m venv .venv
./.venv/bin/python -m pip install -e ./packages/tradedag-sdk -e .
npm --prefix web ci
npm --prefix web run build
./start-tradedag.sh
```

启动后在浏览器打开 <http://127.0.0.1:8765>。也可以在已激活虚拟环境中直接运行 `python -m tradedag` 或 `tradedag` 命令启动。

- 默认数据目录为 `%USERPROFILE%\.config\tradedag`（Windows）或 `~/.config/tradedag`（Linux），可用 `--data-dir` 与 `--port` 指定自定义路径和本机回环端口：
  ```powershell
  .\start-tradedag.cmd --data-dir (Join-Path $PWD 'config') --port 8765
  ```
  ```bash
  ./start-tradedag.sh --data-dir "$PWD/config" --port 8765
  ```
- 退出请使用 `Ctrl+C`（Linux 也支持 `SIGTERM`）并等待进程正常结束，切勿手动删除目录同级的 `.workbench.lock` 锁文件。
- 完整的盘前配置、工作流编排、提交核对与并行人工交易说明见 **[使用指南](docs/user-guide.md)**。

### 运行日志

工作台将业务记录保存在 SQLite，另在数据目录的 `logs/` 下异步写入 UTF-8 JSON Lines 诊断日志。默认目录为 `%USERPROFILE%\.config\tradedag\logs`（Windows）或 `~/.config/tradedag/logs`（Linux），跟随 `--data-dir`。时间为北京时间，精确到毫秒。

- `tradedag.log` 记录 INFO 及以上事件，单文件 20 MiB。
- `error.log` 同步收录 ERROR 事件，单文件 10 MiB。两类文件各保留 10 份轮转备份。
- 启动前设置日志级别为 `DEBUG`（PowerShell：`$env:TRADEDAG_LOG_LEVEL = 'DEBUG'`；Linux：`TRADEDAG_LOG_LEVEL=DEBUG ./start-tradedag.sh`），可额外查看缓存复用等调试事件。

排查轮次时，在主日志及其轮转文件中按 `run_id` 查找事件，结合 `node_id` 查看输入数量、各出口交付数量和失败阶段。异常栈只保留最内层 32 帧的文件名、函数名和行号。

后台线程每批最多写入 128 条。普通日志不足一批时最多等待 10 毫秒聚合，收到 WARNING、ERROR 或关闭请求时结束等待。控制台将同一批内相同的警告或错误摘要合并显示，保留首次时间并用 `count` 标出总次数。文件仍逐条记录。

正常关闭会排空队列。队列满时优先保留错误并汇总丢弃数量到 `logs.dropped`。写盘失败会提示到标准错误，强制终止可能丢失尚在队列中的事件。

## 插件机制

TradeDAG 通过独立 SDK 包 [`tradedag-sdk`](packages/tradedag-sdk/)（模块 `tradedag_sdk`，框架主版本 **v3**）与标准 Python `entry_points` 统一发现并管理外部插件（支持本地源码目录 `plugins/<plugin_id>/` 可编辑调试）。本仓库不内置也不绑定任何外部接入实现；未安装任何插件时工作台仍可正常启动，对应能力如实显示为"未选择／不可用"。

| 能力 ID | 能力名称 | 接口主版本 | 选择策略 | 契约子包 |
| --- | --- | --- | --- | --- |
| `terminal` | 终端接入 | `2` | 单选 | `tradedag_sdk.terminal` |
| `sources` | 选股来源 | `3` | 多选 | `tradedag_sdk.sources` |
| `market` | 行情来源 | `9` | 单选 | `tradedag_sdk.market` |
| `advice` | 仓位建议 | `1` | 单选 | `tradedag_sdk.advice` |

外部插件均为标准 Python 包，通过根目录 `pyproject.toml` 声明身份、版本、依赖、入口点与能力，可通过工作台 **设置 → 插件管理** 界面从 ZIP、Git 或开发者本地源码安装、升级、回退与热重载，也可在独立插件仓库或宿主虚拟环境中直接执行离线契约检查：

```powershell
.\.venv\Scripts\python.exe -m tradedag_sdk check plugins\<plugin_id>
# 或使用 SDK 安装的控制台命令：
.\.venv\Scripts\tradedag-plugin.exe check plugins\<plugin_id>
```

```bash
./.venv/bin/python -m tradedag_sdk check "plugins/<plugin_id>"
# 或使用 SDK 安装的控制台命令：
./.venv/bin/tradedag-plugin check "plugins/<plugin_id>"
```

单个插件导入或启动失败仅隔离该插件自身，不阻塞宿主或其他插件；终端插件不可用时保留未决委托与预占。完整的安装、独立开发与能力接口规范见 **[通用插件安装与开发指南](docs/plugin-development.md)**，最小离线示例见 [终端接入](examples/terminal_plugins/demo/__init__.py)、[选股来源](examples/source_plugins/demo/__init__.py)、[行情来源](examples/market_plugins/demo/__init__.py) 与 [仓位建议](examples/advice_plugins/demo/__init__.py)。

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [使用指南](docs/user-guide.md) | 启动选项、数据目录与备份、从插件配置到原单核对的完整操作、账户采集与并行人工交易 |
| [通用插件安装与开发指南](docs/plugin-development.md) | `tradedag-sdk` v3 契约、独立开发与 CI、插件安装、离线检查、生命周期与四类能力接口 |
| [工作台接口使用](docs/api-contract.md) | `/api/workbench` 调用规范、端口与分流结果查询、幂等键策略、SSE 变更通知与公式约定 |
| [领域术语表](GLOSSARY.md) | 交易单元、固定计划、原单、预占、结果未知等核心概念定义 |
| [架构决策记录（ADR）](docs/adr/) | v3 模块化架构、终端解耦、事务边界、触发入口、通用插件框架与历史回测等关键决策 |

## 本地开发

后端 API 前缀为 `/api/workbench`，执行 `.\.venv\Scripts\python.exe -m tradedag.http.openapi`（Linux 为 `./.venv/bin/python -m tradedag.http.openapi`）可直接输出当前 OpenAPI JSON 合同。

### 安装开发依赖与运行检查

```powershell
# Windows：安装 SDK 与宿主开发依赖
.\.venv\Scripts\python.exe -m pip install -e .\packages\tradedag-sdk -e '.[dev]'

# 前端依赖、生成接口合同、类型检查、测试与构建（运行 pytest 前先构建 web/static）
npm --prefix web ci
npm --prefix web run contract
npm --prefix web run check
npm --prefix web test
npm --prefix web run build

# 后端静态检查与测试
.\.venv\Scripts\ruff.exe check packages/tradedag-sdk/src src tests examples
.\.venv\Scripts\ruff.exe format --check packages/tradedag-sdk/src src tests examples
.\.venv\Scripts\ty.exe check --python .\.venv\Scripts\python.exe packages/tradedag-sdk/src src tests examples
.\.venv\Scripts\python.exe -m pytest -q
```

```bash
# Linux：安装 SDK 与宿主开发依赖
./.venv/bin/python -m pip install -e ./packages/tradedag-sdk -e ".[dev]"

# 前端依赖、生成接口合同、类型检查、测试与构建（运行 pytest 前先构建 web/static）
npm --prefix web ci
npm --prefix web run contract
npm --prefix web run check
npm --prefix web test
npm --prefix web run build

# 后端静态检查与测试
./.venv/bin/ruff check packages/tradedag-sdk/src src tests examples
./.venv/bin/ruff format --check packages/tradedag-sdk/src src tests examples
./.venv/bin/ty check --python ./.venv/bin/python packages/tradedag-sdk/src src tests examples
./.venv/bin/python -m pytest -q
```

修改后端 HTTP 接口后，运行 `npm --prefix web run contract` 重新生成本地 `web/openapi.json` 与 `web/src/shared/api/schema.ts`；上述文件与 `web/static/` 均已由 `.gitignore` 忽略，切勿提交到 Git。

### 测试边界说明

- 工作台离线测试仅使用内存替身插件，CI 无需检出任何外部插件或安装外部驱动。
- [三条离线主线](tests/scenarios/test_trading_journeys.py)通过真实 HTTP API 驱动业务层与 SQLite，仅替换时钟与内存替身插件；[进程测试](tests/integration/test_process_startup.py)验证真实回环套接字、静态文件与启动入口。
- 离线验证不替代真实券商终端的窗口布局、历史查询、预提交或跨日撤单能力验证；外部插件的协议与驱动测试在各自仓库独立运行。
