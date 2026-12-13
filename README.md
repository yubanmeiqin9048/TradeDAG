# TradeDAG

以有向无环图（DAG）编排选股、通达信因子计算与买卖策略，在外部选股来源与券商终端之间提供可追溯的计划、原单与交易单元账本管理。

`Windows` · `Python 3.12+` · `FastAPI + React` · `100% 本机回环离线运行`

[核心特性](#核心特性) · [架构概览](#架构概览) · [快速开始](#快速开始) · [插件机制](#插件机制) · [文档导航](#文档导航) · [本地开发](#本地开发)

---

> **定位与安全边界**
>
> TradeDAG 既不是行情软件，也不是券商下单终端，而是位于外部选股来源与券商终端之间的**可追溯执行台**。
>
> - **空本地库不代表空账户**：本地账本基于终端核对基准、已确认成交与原单预占推算，不把未知当作零。
> - **默认保守授权**：新建或复制的触发入口默认暂停且禁止提交；工作台重启后所有入口自动恢复禁止提交。
> - **未知即未知**：发送超时不重发，撤单回显不释放预占，结果未知（`commit_unknown`）按原单身份持续核对。

## 核心特性

- **DAG 策略编排与调度**：以触发入口驱动外部选股来源、持仓、条件分流（多路逐项互斥与三值短路）、集合运算、排序、截取与买卖节点；支持显式端口连线、交易日指定时刻或窗口内固定间隔调度（北京时间对齐）、修订影响预览、出口统计下钻与成员路径追溯及历史轮次快照回放。
- **通达信公式库**：内置 23 份基础筛选、行情技术、形态信号与持仓条件公式，支持自定义编辑、语法速查、多输出试算（不保存、不下单）与引用核查。
- **全链路可追溯执行**：每笔交易保持稳定身份链（`工作流 → 修订 → 轮次 → 节点结果 → 意图 → 批次 → 固定计划 → 原单 → 成交／证据`），支持节点级人工确认或自动提交。
- **独立交易单元账本**：按资金分配规则与持股名额隔离多个交易单元，相同证券跨单元不合并；区分本地推算决策口径与终端实测基准，支持外部人工成交归属与未分配资产核对。
- **统一源码目录插件框架**：终端接入（`terminal`）、选股来源（`sources`）与行情来源（`market`）全部解耦为独立源码插件，单插件异常隔离，零插件亦可启动工作台。
- **本机优先与防误操作**：仅监听 `127.0.0.1`，所有前端资源自托管、零外网依赖；写操作强制校验同源 `Origin`，交易命令强制 `Idempotency-Key` 幂等，插件敏感凭据只写不读。

## 架构概览

```text
                    +-------------------------------------------------------+
                    |              Web 工作台 (127.0.0.1:8765)              |
                    |     盘中执行  |  策略编排  |  账户账本  |  设置       |
                    +---------------------------+---------------------------+
                                                | HTTP (/api/workbench) + SSE
                    +---------------------------v---------------------------+
                    |               TradeDAG 核心宿主 (Python)              |
                    |  api          scheduler   execution_rules   factors   |
                    |  portfolio    account     market            storage   |
                    +---------------------------+---------------------------+
                                                | app.plugin_api (v1)
                       +------------------------+------------------------+
                       |                        |                        |
             +---------v---------+    +---------v---------+    +---------v---------+
             | plugins/<id>/     |    | plugins/<id>/     |    | plugins/<id>/     |
             | terminal (v1)     |    | sources (v1)      |    | market (v1)       |
             +-------------------+    +-------------------+    +-------------------+
```

<details>
<summary>目录结构说明</summary>

| 目录 / 文件 | 职责 |
| --- | --- |
| `main.py` / `start-tradedag.cmd` | Windows 正式启动入口与脚本 |
| `app/` | 宿主生命周期装配、通用插件加载框架与 `app.plugin_api` 公开契约 |
| `contracts/` | 跨模块共享领域模型、数值与错误定义 |
| `factors/` | 通达信公式解析、试算引擎与 23 份内置公式定义 |
| `scheduler/` | DAG 工作流编译、触发入口调度与轮次执行 |
| `execution_rules/` | 交易意图、批次、固定计划、原单状态机与冲突裁决 |
| `portfolio/` | 交易单元、持股名额、费率规则与持仓批次账本 |
| `account/` | 账户核对、双口径资源推算与外部人工成交归属 |
| `market/` | 行情与选股来源共享观测服务 |
| `storage/` | SQLite + JSON 配对存储、显式短事务与本机备份恢复 |
| `api/` | FastAPI 路由、请求校验、OpenAPI 导出与 SSE 变更通知 |
| `web/` | React + TypeScript + Tailwind CSS 前端源码与 `web/static` 产物 |
| `plugins/` | 本地安装的外部插件目录（`.gitignore` 忽略，宿主零内置依赖） |

</details>

## 快速开始

### 环境要求

- Windows，Python **3.12** 或更新版本
- 仓库已内置 `web/static` 静态构建产物，日常运行**无需**安装 Node.js

### 安装与启动

在源码根目录的 PowerShell 中执行：

```powershell
py -3 -m venv .venv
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

## 插件机制

TradeDAG 通过 `app.plugin_api` 统一发现并管理 `plugins/<plugin_id>/` 目录下的外部插件。本仓库不内置也不绑定任何外部接入实现；未安装任何插件时工作台仍可正常启动，对应能力如实显示为“未选择／不可用”。

| 能力 ID | 能力名称 | 接口主版本 | 选择策略 | 契约子包 |
| --- | --- | --- | --- | --- |
| `terminal` | 终端接入 | `1` | 单选 | `app.plugin_api.terminal` |
| `sources` | 选股来源 | `1` | 多选 | `app.plugin_api.sources` |
| `market` | 行情来源 | `1` | 单选 | `app.plugin_api.market` |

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
| [条件分流规格与验收场景](docs/conditional-routing.md) | 逐项互斥条件分流、三值短路、不可计算隔离、替代判断与运行追溯规格 |
| [领域术语表](GLOSSARY.md) | 交易单元、固定计划、原单、预占、结果未知等核心概念定义 |
| [架构决策记录（ADR）](docs/adr/) | 终端解耦、事务边界、触发入口、按需采集、通用插件框架与集中存储等关键决策 |

## 本地开发

后端 API 前缀为 `/api/workbench`，执行 `.\.venv\Scripts\python.exe -m api.application` 可直接输出当前 OpenAPI JSON 合同。

### 安装开发依赖与运行检查

```powershell
# 后端依赖、静态检查与测试
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
$targets = 'account app contracts execution_rules factors api market portfolio scheduler storage web/__init__.py main.py tests'.Split(' ')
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
