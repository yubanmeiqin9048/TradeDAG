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

- **轻量化工作流与具名股票池**：按触发、获取、处理、执行四类菜单搭建流程，支持从出口点击「＋」自动连接与配置、在线上插入节点、复制节点组、自动排版、撤销重做及自动暂存草稿。统一股票集合按市场和代码去重并保留来源、各单元持仓、在途委托与入池快照；具名股票池支持长期或北京时间当日有效并可跨图读写。单路筛选直接写条件，添加第二路时再选择按顺序匹配（互斥）或分别匹配（独立），支持连续次数/持续秒数确认与每次/首次/穿越放行；计算与筛选节点均支持 `stocks` 集合处理与 `control` 纯控制流择时模式。触发入口支持手动、多时刻定时、交易日窗口间隔、股票池变化、委托事件及单元风控变化事件，支持整图或局部试运行与会话隔离调试。
- **表达式、通达信公式库与集合统计**：节点表达式与公式库共用受支持的通达信子集，百分比统一按比例口径（`0.2` 表示 20%）、金额按元，支持跨证券/指数引用、自动取历史末值与单股缺失回退。内置 10 项全市场广度指标（`market_breadth`）及单元风控/事件字段，计算节点可顺序定义多个命名字段并统计集合数量、条件占比、均值、极值与个体权重；支持单股、单份持仓与当前集合批量试算及引用核查。
- **统一目标仓位、单元控仓与混合交易单元**：买入、卖出和调仓共用统一交易节点并可原位切换，同轮可混选实盘与虚拟交易单元。买入支持固定股数、固定金额、总资产比例与本批等额 4 种模式，卖出支持全卖/固定股数/固定金额/持仓比例/可卖比例，调仓支持目标股数/市值/仓位与本批等权（`equal_weight_batch`），支持买入上限递补、满持股数后给已有持仓加仓、买卖按显式优先级对称裁决、同来源未发计划替换及同单元同股在途串行撤单。通过「单元控仓」（`unit_risk`）节点按入口写入允许买卖 / 只减不增 / 暂停委托与总仓位上限约束，收紧时自动失效未发买入计划并可由 `unit_risk_event` 事件触发显式降仓或撤单。每个入口独立管理启停与实盘/模拟持久提交许可，未授权环境仅预览。
- **运行追溯与明细保留**：在画布上可跟随最新轮次或固定某一轮，按证券代码或简称高亮全部经过路径并查看各单元的判断、名次、快照、计划、原单与成交，历史始终按原修订和冻结公式快照回放。正式轮次摘要、出口统计、统计分母及全部实盘/模拟交易依据（含已发未成交原单）永久保留，其余普通逐股中间明细统一默认保留 30 天并支持调整或永久保留。
- **总览默认首页**：打开工作台默认进入简洁总览，集中呈现真实证券账户四项资产指标（实盘总资产、可用资金、持仓市值、当日盈亏，严格排除虚拟单元，未连接或数值未知时明确提示而不显示为零）、全范围四项工作状态统计（运行中工作流、待确认计划、未完成委托、异常事项，点击直达对应业务页核对）、可按全部/实盘/模拟筛选的活跃交易单元表及最近成交列表。
- **独立交易单元账本与风控**：按持股名额、永久总仓位上限、日初默认交易模式/上限与可选单股仓位上限隔离多个交易单元，支持当日人工覆盖锁定及多入口风控约束取最严合成，并实时计算可加仓预算；相同证券跨单元不合并。实盘区分本地推算决策口径与终端实测基准，支持外部人工成交归属与未分配资产核对；虚拟单元无需连接终端即可独立管理资金、实时五档与集合竞价撮合及周期盈亏。
- 终端接入、选股来源和行情来源由独立插件提供。未安装插件时也能启动工作台。
- 工作台只监听 `127.0.0.1`，前端资源均在本机加载。写请求须通过同源 `Origin` 校验。手动触发、查询或撤销原单、补录证据还需要 `Idempotency-Key`。界面不回显已保存的凭据。

## 架构概览

```text
                    +-------------------------------------------------------+
                    |              Web 工作台 (127.0.0.1:8765)              |
                    |  总览  |  盘中执行  |  策略编排  |  账户账本  |  设置 |
                    +---------------------------+---------------------------+
                                                | HTTP (/api/workbench) + SSE
                    +---------------------------v---------------------------+
                    |               TradeDAG 核心宿主 (Python)              |
                    |  api          scheduler   execution_rules   factors   |
                    |  portfolio    account     market   sources  storage   |
                    +---------------------------+---------------------------+
                                                | app.plugin_api (v2)
                       +------------------------+------------------------+
                       |                        |                        |
             +---------v---------+    +---------v---------+    +---------v---------+
             | plugins/<id>/     |    | plugins/<id>/     |    | plugins/<id>/     |
             | terminal (v2)     |    | sources (v1)      |    | market (v4)       |
             +-------------------+    +-------------------+    +-------------------+
```

<details>
<summary>目录结构说明</summary>

| 目录 / 文件 | 职责 |
| --- | --- |
| `main.py` / `start-tradedag.cmd` / `start-tradedag.sh` | Windows / Linux 正式启动入口与脚本 |
| `app/` | 宿主生命周期装配、通用插件加载框架与 `app.plugin_api` 公开契约 |
| `contracts/` | 宿主跨模块共享的业务接口、领域模型、数值与错误定义 |
| `diagnostics/` | 结构化日志入口、上下文传递、脱敏、异步写入与轮转 |
| `factors/` | 通达信公式解析、试算引擎与内置公式定义 |
| `scheduler/` | DAG 工作流编译、触发入口调度与轮次执行 |
| `execution_rules/` | 交易意图、批次、固定计划、原单状态机与冲突裁决 |
| `portfolio/` | 交易单元、持股名额、费率规则与持仓批次账本 |
| `account/` | 账户核对、双口径资源推算与外部人工成交归属 |
| `market/` | 行情读取与缓存、历史窗口、交易日历及模拟撮合行情更新判断 |
| `sources/` | 选股策略目录、来源观测去重、发布等待及完整快照共享 |
| `storage/` | SQLite + JSON 配对存储、显式短事务与本机备份恢复 |
| `api/` | FastAPI 路由、请求校验、OpenAPI 导出与 SSE 变更通知 |
| `web/` | React + TypeScript + TanStack Router + Tailwind CSS 前端源码与 `web/static` 产物 |
| `plugins/` | 本地安装的外部插件目录（`.gitignore` 忽略，宿主不内置插件） |

</details>

## 快速开始

### 环境要求

- Windows 或 Linux，Python **3.14** 或更新版本
- 仓库已内置 `web/static` 静态构建产物，日常运行**无需**安装 Node.js

### 安装与启动

Windows（源码根目录 PowerShell）：

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\start-tradedag.cmd
```

Linux（源码根目录终端）：

```bash
python3.14 -m venv .venv
./.venv/bin/python -m pip install -e .
./start-tradedag.sh
```

启动后在浏览器打开 <http://127.0.0.1:8765>。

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

TradeDAG 通过 `app.plugin_api` 统一发现并管理 `plugins/<plugin_id>/` 目录下的外部插件。本仓库不内置也不绑定任何外部接入实现；未安装任何插件时工作台仍可正常启动，对应能力如实显示为"未选择／不可用"。

| 能力 ID | 能力名称 | 接口主版本 | 选择策略 | 契约子包 |
| --- | --- | --- | --- | --- |
| `terminal` | 终端接入 | `2` | 单选 | `app.plugin_api.terminal` |
| `sources` | 选股来源 | `1` | 多选 | `app.plugin_api.sources` |
| `market` | 行情来源 | `4` | 单选 | `app.plugin_api.market` |

外部插件均为标准 Python 包，通过根目录 `pyproject.toml` 声明身份、版本、依赖、入口点与能力，可通过工作台 **设置 → 插件管理** 界面从 ZIP、Git 或本地目录安装、升级、回退与热重载，也可通过 `pip install -e` 链接本地源码并执行离线契约检查：

```powershell
.\.venv\Scripts\python.exe -m app.plugin_api check plugins\<plugin_id>
```

```bash
./.venv/bin/python -m app.plugin_api check "plugins/<plugin_id>"
```

单个插件导入或启动失败仅隔离该插件自身，不阻塞宿主或其他插件；终端插件不可用时保留未决委托与预占。完整的安装、生命周期与能力接口规范见 **[通用插件安装与开发指南](docs/plugin-development.md)**，最小离线示例见 [终端接入](examples/terminal_plugins/demo/__init__.py)、[选股来源](examples/source_plugins/demo/__init__.py) 与 [行情来源](examples/market_plugins/demo/__init__.py)。

## 文档导航

| 文档 | 内容 |
| --- | --- |
| [使用指南](docs/user-guide.md) | 启动选项、数据目录与备份、从插件配置到原单核对的完整操作、账户采集与并行人工交易 |
| [通用插件安装与开发指南](docs/plugin-development.md) | 插件安装、离线检查、生命周期、发送许可事务边界与三类能力契约 |
| [工作台接口使用](docs/api-contract.md) | `/api/workbench` 调用规范、端口与分流结果查询、幂等键策略、SSE 变更通知与公式约定 |
| [领域术语表](GLOSSARY.md) | 交易单元、固定计划、原单、预占、结果未知等核心概念定义 |
| [架构决策记录（ADR）](docs/adr/) | 终端解耦、事务边界、触发入口、按需采集、通用插件框架与集中存储等关键决策 |

## 本地开发

后端 API 前缀为 `/api/workbench`，执行 `.\.venv\Scripts\python.exe -m api.application`（Linux 为 `./.venv/bin/python -m api.application`）可直接输出当前 OpenAPI JSON 合同。

### 安装开发依赖与运行检查

```powershell
# Windows：后端依赖、静态检查与测试
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
$targets = 'account app contracts diagnostics execution_rules factors api market portfolio scheduler sources storage web/__init__.py main.py tests'.Split(' ')
.\.venv\Scripts\ruff.exe check @targets
.\.venv\Scripts\ruff.exe format --check @targets
.\.venv\Scripts\ty.exe check --python .\.venv\Scripts\python.exe @targets
.\.venv\Scripts\python.exe -m pytest -q
```

```bash
# Linux：后端依赖、静态检查与测试
./.venv/bin/python -m pip install -e '.[dev]'
targets=(account app contracts diagnostics execution_rules factors api market portfolio scheduler sources storage web/__init__.py main.py tests)
./.venv/bin/ruff check "${targets[@]}"
./.venv/bin/ruff format --check "${targets[@]}"
./.venv/bin/ty check --python ./.venv/bin/python "${targets[@]}"
./.venv/bin/python -m pytest -q

# 前端依赖、类型检查、测试与构建（同步更新 web/static）
npm --prefix web ci
npm --prefix web run check
npm --prefix web test
npm --prefix web run build
```

修改后端 HTTP 接口后，运行 `npm --prefix web run contract` 同步刷新 `web/openapi.json` 与 `web/src/api/schema.ts`。

### 测试边界说明

- 工作台离线测试仅使用内存替身插件，CI 无需检出任何外部插件或安装外部驱动。
- [三条离线主线](tests/test_trading_journeys.py)通过真实 HTTP API 驱动业务层与 SQLite，仅替换时钟与内存替身插件；[进程测试](tests/test_windows_process.py)验证真实回环套接字、静态文件与启动入口。
- 离线验证不替代真实券商终端的窗口布局、历史查询、预提交或跨日撤单能力验证；外部插件的协议与驱动测试在各自仓库独立运行。
