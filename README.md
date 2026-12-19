# TradeDAG

TradeDAG 是个人单账户 A 股交易工作台。你可以用有向无环图编排选股、通达信因子计算和买卖策略。工作台根据候选股票或持仓生成交易计划，跟踪原单，并按成交更新交易单元账本。

`Windows` · `Python 3.14+` · `FastAPI + React` · `Web 界面仅限本机访问`

[核心特性](#核心特性) · [架构概览](#架构概览) · [快速开始](#快速开始) · [插件机制](#插件机制) · [文档导航](#文档导航) · [本地开发](#本地开发)

---

> 提交委托前请注意：
>
> 工作台通过插件读取外部数据并向券商终端提交委托。
>
> - 本地库为空不代表账户没有资产。本地账本基于终端核对基准、已确认成交与原单预占推算，不把未知当作零。
> - 新建或复制的触发入口默认暂停且实盘、模拟提交许可均为关闭；工作台重启后所有入口自动关闭两类提交许可。
> - 发送超时后，工作台不重发。收到撤单回显时仍保留预占。结果未知时，工作台继续按原单身份核对。

## 核心特性

- 用端口连接来源、持仓、条件分流、集合运算、排序、截取和买卖节点。添加条件分流时须选择互斥匹配或独立匹配。独立匹配允许同一成员命中多路。各路条件组按三值逻辑短路求值。触发入口按北京时间在交易日指定时刻或指定时段内按固定间隔运行。保存前可预览修订影响，运行后可查看出口统计、成员路径和历史轮次快照。
- **通达信公式库**：支持自定义编辑、语法速查、多输出试算（不保存、不下单）与引用核查。`INBLOCK('HY.云服务')` 精确匹配当前行业全名。`COUNT(上榜,10)` 统计已收盘日线的上榜天数，最多回看 60 个交易日，榜单覆盖未知时不可计算。
- 买卖节点支持同轮同时覆盖实盘单元与虚拟交易单元，买入节点可多选多个单元沿同一候选顺序独立规划，持仓节点可混选并在分流、合并、排序与截取中保留各自原单元身份；每个触发入口独立管理实盘与模拟提交许可，未授权环境仍产出仅预览计划且不可提交。通过原单和成交证据可查到固定计划、交易批次和交易意图，再按节点结果追溯工作流修订和轮次。
- **总览默认首页**：打开工作台默认进入简洁总览，集中呈现真实证券账户四项资产指标（实盘总资产、可用资金、持仓市值、当日盈亏，严格排除虚拟单元，未连接或数值未知时明确提示而不显示为零）、全范围四项工作状态统计（运行中工作流、待确认计划、未完成委托、异常事项，点击直达对应业务页核对）、可按全部/实盘/模拟筛选的活跃交易单元表及最近成交列表。
- **独立交易单元账本**：按资金分配规则与持股名额隔离多个交易单元，相同证券跨单元不合并；实盘区分本地推算决策口径与终端实测基准，支持外部人工成交归属与未分配资产核对；虚拟单元无需连接终端即可独立管理资金、实时五档与集合竞价撮合及周期盈亏。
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
                                                | app.plugin_api (v1)
                       +------------------------+------------------------+
                       |                        |                        |
             +---------v---------+    +---------v---------+    +---------v---------+
             | plugins/<id>/     |    | plugins/<id>/     |    | plugins/<id>/     |
             | terminal (v1)     |    | sources (v1)      |    | market (v3)       |
             +-------------------+    +-------------------+    +-------------------+
```

<details>
<summary>目录结构说明</summary>

| 目录 / 文件 | 职责 |
| --- | --- |
| `main.py` / `start-tradedag.cmd` | Windows 正式启动入口与脚本 |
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

- Windows，Python **3.14** 或更新版本
- 仓库已内置 `web/static` 静态构建产物，日常运行**无需**安装 Node.js

### 安装与启动

在源码根目录的 PowerShell 中执行：

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\start-tradedag.cmd
```

启动后在浏览器打开 <http://127.0.0.1:8765>。

- 默认数据目录为 `%USERPROFILE%\.config\tradedag`，可用 `--data-dir` 与 `--port` 指定自定义路径和本机回环端口：
  ```powershell
  .\start-tradedag.cmd --data-dir (Join-Path $PWD 'config') --port 8765
  ```
- 退出请使用 `Ctrl+C` 并等待进程正常结束，切勿手动删除目录同级的 `.workbench.lock` 锁文件。
- 完整的盘前配置、工作流编排、提交核对与并行人工交易说明见 **[使用指南](docs/user-guide.md)**。

### 运行日志

工作台将业务记录保存在 SQLite，另在数据目录的 `logs/` 下异步写入 UTF-8 JSON Lines 诊断日志。默认目录为 `%USERPROFILE%\.config\tradedag\logs`，跟随 `--data-dir`。时间为北京时间，精确到毫秒。

- `tradedag.log` 记录 INFO 及以上事件，单文件 20 MiB。
- `error.log` 同步收录 ERROR 事件，单文件 10 MiB。两类文件各保留 10 份轮转备份。
- 在 PowerShell 中设置 `$env:TRADEDAG_LOG_LEVEL = 'DEBUG'` 后启动工作台，可额外查看缓存复用等调试事件。

排查轮次时，在主日志及其轮转文件中按 `run_id` 查找事件，结合 `node_id` 查看输入数量、各出口交付数量和失败阶段。异常栈只保留最内层 32 帧的文件名、函数名和行号。

后台线程每批最多写入 128 条。普通日志不足一批时最多等待 10 毫秒聚合，收到 WARNING、ERROR 或关闭请求时结束等待。控制台将同一批内相同的警告或错误摘要合并显示，保留首次时间并用 `count` 标出总次数。文件仍逐条记录。

正常关闭会排空队列。队列满时优先保留错误并汇总丢弃数量到 `logs.dropped`。写盘失败会提示到标准错误，强制终止可能丢失尚在队列中的事件。

## 插件机制

TradeDAG 通过 `app.plugin_api` 统一发现并管理 `plugins/<plugin_id>/` 目录下的外部插件。本仓库不内置也不绑定任何外部接入实现；未安装任何插件时工作台仍可正常启动，对应能力如实显示为"未选择／不可用"。

| 能力 ID | 能力名称 | 接口主版本 | 选择策略 | 契约子包 |
| --- | --- | --- | --- | --- |
| `terminal` | 终端接入 | `2` | 单选 | `app.plugin_api.terminal` |
| `sources` | 选股来源 | `1` | 多选 | `app.plugin_api.sources` |
| `market` | 行情来源 | `3` | 单选 | `app.plugin_api.market` |

安装外部插件源码到 `plugins/<plugin_id>/` 后，可在启动前执行离线契约检查：

```powershell
.\.venv\Scripts\python.exe -m pip install plugins\<plugin_id>
.\.venv\Scripts\python.exe -m app.plugin_api check plugins\<plugin_id>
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

后端 API 前缀为 `/api/workbench`，执行 `.\.venv\Scripts\python.exe -m api.application` 可直接输出当前 OpenAPI JSON 合同。

### 安装开发依赖与运行检查

```powershell
# 后端依赖、静态检查与测试
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
$targets = 'account app contracts diagnostics execution_rules factors api market portfolio scheduler sources storage web/__init__.py main.py tests'.Split(' ')
.\.venv\Scripts\ruff.exe check @targets
.\.venv\Scripts\ruff.exe format --check @targets
.\.venv\Scripts\ty.exe check --python .\.venv\Scripts\python.exe @targets
.\.venv\Scripts\python.exe -m pytest -q

# 前端依赖、类型检查、测试与构建（同步更新 web/static）
npm --prefix web ci
npm --prefix web run check
npm --prefix web test
npm --prefix web run build
```

修改后端 HTTP 接口后，运行 `npm --prefix web run contract` 同步刷新 `web/openapi.json` 与 `web/src/api/schema.ts`。

### 测试边界说明

- 工作台离线测试仅使用内存替身插件，CI 无需检出任何外部插件或安装外部驱动。
- [三条离线主线](tests/test_trading_journeys.py)通过真实 HTTP API 驱动业务层与 SQLite，仅替换时钟与内存替身插件；[Windows 进程测试](tests/test_windows_process.py)验证真实回环套接字、静态文件与启动入口。
- 离线验证不替代真实券商终端的窗口布局、历史查询、预提交或跨日撤单能力验证；外部插件的协议与驱动测试在各自仓库独立运行。
