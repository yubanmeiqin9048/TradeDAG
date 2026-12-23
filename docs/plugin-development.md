# 通用插件安装与开发指南

工作台通过 [`app.plugin_api`](../app/plugin_api/) 加载符合 **框架 v2** 的源码插件。框架主版本为 `2`，静态清单 `plugin.toml` 是插件身份、语义化版本、框架主版本、Python 版本要求、依赖与能力的唯一声明来源。宿主当前注册了以下能力：

| 能力 ID | 中文名称 | 接口主版本 | 选择策略 | 对应子包 |
| --- | --- | --- | --- | --- |
| `terminal` | 终端接入 | `2` | 单选 | `app.plugin_api.terminal` |
| `sources` | 选股来源 | `1` | 多选 | `app.plugin_api.sources` |
| `market` | 行情来源 | `3` | 单选 | `app.plugin_api.market` |

外部插件均作为独立仓库维护，安装时由工作台统一登记到共享安装目录 `plugins/<plugin_id>/`（仓库已忽略该目录）。本仓库不内置也不绑定任何外部接入实现；未安装任何插件时工作台仍可启动，对应能力显示为“未选择/不可用”。架构边界见 [ADR-0012](adr/0012-generic-plugin-framework.md) 与 [ADR-0032](adr/0032-plugin-hot-reload.md)。

## 静态清单 `plugin.toml`（唯一声明来源）

每个插件目录根下必须提供 UTF-8 编码的 `plugin.toml`，宿主在导入任何 Python 代码之前先读取并严格校验该文件。框架 v2 已移除仅靠 Python 类属性声明元数据的 v1 加载路径；缺少 `plugin.toml` 的目录会被直接拒绝。

```toml
plugin_id = "demo"
name = "示例插件"
version = "1.0.0"
framework_version = 2
requires_python = ">=3.14"
dependencies = [
    "example-sdk>=1.0,<2",
    "platform-only-pkg>=0.6,<0.7; sys_platform == 'win32'",
]

[capabilities]
market = 3
```

字段约束（拒绝未定义的顶层键）：

| 字段 | 必填 | 类型与规则 |
| --- | --- | --- |
| `plugin_id` | 是 | 非空字符串，匹配 `^[A-Za-z0-9][A-Za-z0-9_-]*$`，与所在目录名完全一致 |
| `name` | 是 | 非空展示名称字符串 |
| `version` | 是 | 严格语义化版本（SemVer 2.0.0，如 `1.0.0`、`2.1.0-rc.1+build.7`） |
| `framework_version` | 是 | 非布尔正整数，必须等于当前宿主框架主版本 `2` |
| `requires_python` | 是 | 有效的 PEP 440 版本约束（如 `">=3.14"`、`">=3.14,<3.15"`），导入前与当前运行解释器核对 |
| `[capabilities]` | 是 | 非空表，键为能力 ID，值为非布尔正整数接口主版本 |
| `dependencies` | 否 | PEP 508 依赖字符串数组（默认 `[]`），允许包含 `; sys_platform == 'win32'` 等环境标记 |

## 安装、共享存储与数据目录隔离

安装记录与插件源码目录由工作台共享（位于 `plugins/<plugin_id>/` 与 `plugins/.registry.json`）；插件配置、敏感凭据、能力选用、工作流和交易数据按各数据目录独立保存（`workbench.json` 与 `workbench.sqlite3`）。切换数据目录或恢复备份时按 `plugin_id` 关联已安装插件，若对应插件未安装则保留引用并显示为 `not_found`（未发现／不可用）。

### 从本地源码目录安装

1. 在宿主虚拟环境中安装插件所需依赖（如有），并先运行离线契约检查工具核验目录：

   ```powershell
   .\.venv\Scripts\python.exe -m app.plugin_api check C:\路径\<plugin_id>
   # 可选配置文件为扁平 JSON 对象（字段键到值），不带 plugin_id 外层。
   .\.venv\Scripts\python.exe -m app.plugin_api check C:\路径\<plugin_id> --config C:\本机配置\<plugin_id>.json
   ```

   ```bash
   ./.venv/bin/python -m app.plugin_api check "/path/to/<plugin_id>"
   ./.venv/bin/python -m app.plugin_api check "/path/to/<plugin_id>" --config "/path/to/<plugin_id>.json"
   ```

2. 打开 **设置 → 插件与终端**（`#/plugins`），在“安装本地插件”区域填写本机源码目录路径（目录名须与 `plugin.toml` 的 `plugin_id` 一致）：
   - 点击 **预览检查**（`POST /api/workbench/plugins/install/local/preview`）：先校验清单、框架主版本、Python 要求、能力版本和重复安装状态，不复制文件、不调用 `start()`。
   - 点击 **确认安装**（`POST /api/workbench/plugins/install/local`）：在暂存目录完成核验后复制到工作台共享目录 `plugins/<plugin_id>/`（保留原源码目录不变），登记为 **未选用**（`unselected`），不会自动接管任何能力。
   - 若工作台已存在相同 `plugin_id`，安装请求将返回冲突（HTTP `409`）并引导使用同 ID 升级流程，原有版本、配置、选用与工作流引用保持不变。
3. 首次安装完成后，即可提前编辑并保存插件共享配置；敏感项（`secret`）保存后仅显示“已设置／未设置”，留空或未提交保留原值，显式清空会立即移除已保存凭据并阻止后续调用继续使用旧值。
4. 在对应能力（`terminal` 单选、`sources` 多选、`market` 单选）中显式选用该插件。保存配置、启用、停用与能力切换均立即以整个插件为单位原子生效；普通应用失败会恢复原配置与运行实例，缺少必需凭据的已选插件会进入 `pending_config`（待配置），补全保存后自动恢复。交易终端在人工登录后，可在终端运行区单击 **连接／重新连接**。

也可以直接将完整的插件目录放入 `plugins/<plugin_id>/` 后启动工作台，发现阶段使用与离线检查及本地安装完全一致的 v2 清单与导出校验。

## 热重载、隔离与生命周期

- **整体切换与回滚**：同一插件的全部已选能力共享一个配置与运行实例，保存配置或切换能力时先构建、启动并接入候选实例的所有已选能力，全部通过后再原子切换运行态代理并持久化；验证、启动或能力接入失败时清理候选实例并保留原配置与旧实例，其他插件继续正常服务。并发或重复提交会串行化处理，避免重复启动或旧写入覆盖新状态。
- **敏感项清空优先**：显式清空敏感项（`DELETE /api/workbench/plugins/{plugin_id}/secrets/{field_key}`）立即持久化删除并撤销旧实例后续调用权限，优先于失败回退与旧轮次复用；日志与响应严格脱敏，不回显凭据值。若缺少必需凭据，已选插件保持选中并进入 `pending_config`，补全保存后自动恢复。
- **轮次固定与独立缓存**：正式工作流轮次、试运行与试算在开始时固定行情与选股来源实例，旧轮次继续沿用原实例和缓存，新轮次立即使用新实例；新行情实例独立建立行情与历史 K 线缓存，宿主本地 `XshgCalendar` 在未选用或切换期间保持可用。
- **来源摘要隔离**：`sources` 观测进度、共享在途读取与来源快照按 `plugin_id`、由 `"v2:"` 域分隔符 + 插件版本 + 重载代次 + 排序字段与敏感项单向 SHA-256 摘要组成的 `context`、交易日及策略隔离。同版本同配置继续共享进度与快照，改变插件版本或配置将启动独立进度，历史快照保持可追溯且不会充当新版结果。
- **排空与延迟释放**：旧实例在全部固定轮次与在途读取结束后才执行排空并调用一次 `close()`；迟到读取或旧实例关闭失败不会污染新实例或阻塞其他业务。临时模块前缀仅在关联实例全部退役关闭且不再被引用时清理。

### 离线检查工具说明

`python -m app.plugin_api check <dir> [--config x.json]` 不调用 `start()`，也不连接外部系统或窗口。它会依次检查：

1. `<dir>/plugin.toml` 存在、为合法 TOML、无未知顶层键且必填项完整；
2. `plugin_id` 格式合法且与 `<dir>` 目录名一致；
3. `version` 为有效 SemVer 2.0.0；
4. `framework_version == 2` 且 `requires_python` 兼容当前运行 Python；
5. `capabilities` 中全部能力标识均已注册且接口主版本与宿主匹配；
6. `dependencies` 每项均为合法 PEP 508 规范（含可选环境标记）；
7. `<dir>/__init__.py` 导出的 `Plugin` 是 `app.plugin_api.Plugin` 的非抽象子类，且 `config_fields()` 返回合法字段定义；
8. 提供 `--config` 时，调用宿主基础类型校验与插件的 `validate_config()`。

检查失败时只输出固定的脱敏诊断信息，不在终端输出中回显配置值、底层异常文本或敏感凭据。

## 插件容器与生命周期

插件只能从 `app.plugin_api` 及其子包（`app.plugin_api.terminal`、`app.plugin_api.sources`、`app.plugin_api.market`）导入契约与公共数据模型（含重新导出的 `Security`、`Problem`、`Rejected`、`contracts.data` 模型等），不得导入宿主内部业务、存储或管理模块。可从对应能力的最小离线示例起步：

- 终端接入：[plugin.toml](../examples/terminal_plugins/demo/plugin.toml) / [__init__.py](../examples/terminal_plugins/demo/__init__.py)
- 选股来源：[plugin.toml](../examples/source_plugins/demo/plugin.toml) / [__init__.py](../examples/source_plugins/demo/__init__.py)
- 行情来源：[plugin.toml](../examples/market_plugins/demo/plugin.toml) / [__init__.py](../examples/market_plugins/demo/__init__.py)

### 导入插件与加载依赖

- 宿主先解析校验 `plugin.toml`，仅在清单兼容时才导入 `__init__.py`。插件模块顶层不得连接网络、读写外部状态、拉起窗口或执行耗时初始化。
- GUI 自动化驱动、推理引擎、外部行情 SDK 或网络客户端等重型第三方依赖，必须在 `start()` 内按需导入，避免拖慢宿主发现流程或因未选用插件缺少依赖而产生无关报错。
- 单个插件清单错误、不兼容或导入失败只隔离该插件本身，不影响宿主或其他插件；面向用户的失败原因均脱敏处理，并在插件页面展示 `plugin.toml` 中声明的 `dependencies` 作为安装提示。

### Python `Plugin` 类接口

`plugins/<plugin_id>/__init__.py` 导出 `Plugin` 类（继承 `app.plugin_api.Plugin`）。静态元数据均在 `plugin.toml` 中声明，Python 类仅实现运行期配置、生命周期与能力接口：

- `config_fields(cls) -> tuple[ConfigField, ...]`：声明本插件的全部配置字段。支持 `text`、`path`、`integer`、`boolean`、`choice`、`secret` 六种控件类型；其中 `secret` 字段不得设置非空 `default`；
- `validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]`：在宿主完成类型、必填、默认值与未知字段校验后，执行插件专属校验并返回归一化后的配置字典。不得连接外部服务，也不得在异常消息中回显配置值或凭据；
- `__init__(self, config: dict[str, ConfigValue], context: PluginContext)`：仅保存已校验的配置与最小上下文 `context`（仅暴露 `context.clock`，包含带时区的墙钟 `now()` 和单调时钟 `monotonic()`）；
- `start(self) -> None`：按需导入重型第三方依赖、申请连接或句柄并准备能力对象；
- `capability(self, capability_id: str) -> object | None`：按宿主请求的能力 ID 返回对应能力对象；声明了某能力却返回 `None` 或不满足能力接口时，该能力被标为不兼容；
- `close(self) -> None`：释放插件持有的全部外部资源。

选中插件的任一能力后，宿主只创建一个实例，该插件的所有能力共用同一配置与实例。退出或启动中途失败时，宿主排空全部能力包装后对已构造实例仅调用一次 `close()`；关闭失败的实例仍由插件管理器持有并标为 `close_failed`。

### 结构化日志

`from app.plugin_api import logger` 暴露宿主管理的统一日志实例。日志线程、轮转和排空由宿主管理。

使用 `logger.debug/info/warning/error` 记录固定事件名，在异常处理块中调用 `logger.exception("reader.failed", plugin_id="demo", strategy_id=strategy_id)` 记录异常类型和脱敏栈。使用 `with logger.bind(plugin_id="demo"):` 设置局部上下文，向自有线程池提交任务时传入 `logger.wrap(action)` 以继承当次调用的诊断字段。

事件名和身份字段仅允许 1 至 128 个字母、数字、下划线、点或短横线。插件可使用 `plugin_id`、`strategy_id`、`operation`、`status`、`error_code` 以及非负整数 `input_total`、`output_total`、`duration_ms`、`http_status`、`attempt`。白名单外的字段会被忽略。禁止在事件名或诊断字段中拼接凭据、账户、配置值、外部请求响应或原始异常文本。

## 能力接口契约

证券简称直接随证券传入 `Security(market, code, name)` 或 `TerminalSecurity(market, code, name)`，未知时为 `None`。证券身份仅由市场和六位代码决定；改名不影响去重、归属或原单核验。

### 终端接入能力（`terminal` v2）

- 能力标识：`TERMINAL_CAPABILITY_ID = "terminal"`，接口主版本：`2`（单选）。
- 插件通过 `Plugin.capability("terminal")` 返回 `app.plugin_api.terminal.TerminalCapability` 子类实例。插件管理器提供受管排空包装，宿主在构造 `WorkbenchTerminal` 时由 `TerminalSession` 管理总期限、发送点闸门与跨会话共享的迟到回报缓存。
- 交易职责与数据保留遵循 [ADR-0001](adr/0001-extract-terminal-access.md)，按需采集策略遵循 [ADR-0010](adr/0010-demand-driven-account-collection.md)。
- 在 `send` 和 `cancel` 中必须通过 `gate.dispatch(action, verify_identity=verify)` 同步提交原生下单或撤单命令，且禁止内部重试发送。宿主期限、发送闸门与迟到回报规则见[会话测试](../tests/test_terminal_session.py)。
- 只读方法（`account`、`activity`、`query` 与可选 `reconciliation`）统一接收 `(..., deadline: datetime, *, stop: StopSignal | None = None)`，错误语义统一使用 `Rejected(Problem(...))`。

#### 终端热切换、重连与原单核对

- **暂停与在途交易保护**：修改终端配置或切换涉及 `terminal` 的插件（包括同时提供 `sources` 或 `market` 的多能力插件）时，宿主先暂停接收新的终端调用，并在内部期限内等待原生调用结束；若仍有未完成的原生下单或撤单调用，整次切换会被拒绝（返回 `409`），保留原有配置、旧实例及该插件全部能力并恢复接单。显式清空必需凭据仍立即撤销旧实例使用权限，不等待在途交易调用。
- **事实、预占与迟到回报保留**：切换不改变已保存的原单身份、委托与成交账本、资金/持仓预占、工作流交易许可及计划期限。超时前已跨发送点的迟到下单/撤单回报存入宿主共享缓存，在切换后的同账户会话上仍按原请求键至多关联一次，禁止自动补发结果未知的委托。
- **按原连接状态恢复与核验**：切换前已连接时自动尝试重连，切换前离线或已被拒绝时保持离线等待用户发起连接。连接或重连后重置账户绑定与核对代次，分别在 `GET /api/workbench/plugins`、`GET /status`、`POST /api/workbench/terminal/connect` 与插件页展示 `人工登录`、`账户身份` 与 `完整核对` 三项结果及下一步恢复操作：
  - 未登录或终端不可用：显示登录失败并阻止新委托，提示检查登录后重试；绝不将终端不可用视为空账户。
  - 账户身份不符：`POST /api/workbench/terminal/connect` 返回 `409`，拒绝连接、停止自动重试并阻止新委托，提示核验登录账户后重连。
  - 身份已通过但完整核对失败：返回 `200` 且 `service_state` 为 `"limited"`、`orders_blocked` 为 `true`，阻止新委托并提供重新核对操作；同账户恢复后继续跟踪已有未决原单。

### 选股来源能力（`sources` v1）

- 能力标识：`SOURCES_CAPABILITY_ID = "sources"`，接口主版本：`1`（多选）。
- 插件通过 `Plugin.capability("sources")` 返回 `app.plugin_api.sources.SourcesCapability` 子类实例，实现 `strategies()` 与 `read(strategy_id, trading_date, deadline, *, observed=(), stop=None)`。
- `SourceObservation.status` 明确区分 `"complete"`（允许合法空名单）、`"pending"` 与 `"failed"`。共享在途读取与快照持久化遵循 [ADR-0006](adr/0006-shared-source-publications.md)。

### 行情来源能力（`market` v3）

- 能力标识：`MARKET_CAPABILITY_ID = "market"`，接口主版本：`3`（单选）。
- 插件通过 `Plugin.capability("market")` 返回 `app.plugin_api.market.MarketCapability` 子类实例，实现 `quote`、`quote_many`、`facts`、`facts_many`、`history` 及可选的 `auction`、`dragon_board`、`limit_events`、`closing_limits`。
- 价格单位为 **元**，数量单位为 **股**，缺失字段用 `None` 或 `Problem` 表达，不补零。交易日历（`trading_day`、`held_days`）固定由宿主本地 `XshgCalendar` 提供。

## 独立插件测试与验证

宿主离线测试全部使用 `PluginDescriptor(PluginManifest(...), PluginClass)` 内存替身，不依赖真实插件仓库、外部网络或交易窗口。各独立插件仓库在工作台根目录使用宿主虚拟环境运行各自的协议与驱动测试：

```powershell
.\.venv\Scripts\python.exe -m pytest -c plugins\<plugin_id>\pyproject.toml plugins\<plugin_id>\tests -q
```

```bash
./.venv/bin/python -m pytest -c "plugins/<plugin_id>/pyproject.toml" "plugins/<plugin_id>/tests" -q
```

离线检查与单元测试通过不等于完成真实外部服务或券商终端现场验收；现场验收结果另行记录。
