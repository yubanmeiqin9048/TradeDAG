# 通用插件安装与开发指南

工作台通过独立公开 SDK 包 [`tradedag-sdk`](../packages/tradedag-sdk/src/tradedag_sdk/)（模块 `tradedag_sdk`）与标准 Python 包机制（`pyproject.toml` + `entry_points`）发现并加载符合 **框架 v3** 的插件。框架主版本为 `3`，根目录 `pyproject.toml` 是插件包身份、版本、Python 要求、依赖、入口点与能力的唯一声明来源。宿主当前注册了以下能力：

| 能力 ID | 中文名称 | 接口主版本 | 选择策略 | 对应子包 |
| --- | --- | --- | --- | --- |
| `terminal` | 终端接入 | `2` | 单选 | `tradedag_sdk.terminal` |
| `sources` | 选股来源 | `3` | 多选 | `tradedag_sdk.sources` |
| `market` | 行情来源 | `9` | 单选 | `tradedag_sdk.market` |
| `advice` | 仓位建议 | `1` | 单选 | `tradedag_sdk.advice` |

外部插件均作为标准 Python 包独立维护，工作台通过 `importlib.metadata.entry_points(group="tradedag.plugins")` 自动发现当前虚拟环境中已安装的插件包，不要求固定目录名，也不读写任何 `.git` 目录。本仓库不内置也不绑定任何外部接入实现；未安装任何插件时工作台仍可启动，对应能力显示为“未选择/不可用”。架构边界见 [ADR-0012](adr/0012-generic-plugin-framework.md)、[ADR-0032](adr/0032-plugin-hot-reload.md) 与 [ADR-0036](adr/0036-v3-modular-architecture.md)。

## 静态清单 `pyproject.toml`（唯一声明来源）

每个插件包根目录必须提供 UTF-8 编码的 `pyproject.toml`，宿主在导入任何 Python 代码之前先静态读取并校验 `[project]`、`[project.entry-points."tradedag.plugins"]` 与 `[tool.tradedag]`。

```toml
[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "tradedag-demo"
version = "1.0.0"
requires-python = ">=3.14"
dependencies = [
    "example-sdk>=1.0,<2",
    "platform-only-pkg>=0.6,<0.7; sys_platform == 'win32'",
]

[project.urls]
Repository = "https://github.com/owner/tradedag-demo.git"  # 可选：用于自动绑定上游更新源

[project.entry-points."tradedag.plugins"]
demo = "tradedag_demo:Plugin"

[project.optional-dependencies]
dev = [
    "pytest>=8.3",
    "ruff>=0.11",
    "ty>=0.0.1",
    "tradedag-sdk @ git+https://github.com/owner/TradeDAG.git@master#subdirectory=packages/tradedag-sdk",
]

[tool.tradedag]
plugin_id = "demo"
name = "示例插件"
framework_version = 3

[tool.tradedag.capabilities]
market = 9
```

字段约束（`[tool.tradedag]` 拒绝未定义的键）：

| 字段 | 必填 | 类型与规则 |
| --- | --- | --- |
| `[project].name` | 是 | 标准 PEP 508 Python 发行版包名（如 `tradedag-demo`） |
| `[project].version` | 是 | 有效 PEP 440 / SemVer 版本号（如 `1.0.0`） |
| `[project].requires-python` | 是 | 有效 PEP 440 版本约束（如 `">=3.14"`），导入前与当前运行解释器核对 |
| `[project].dependencies` | 否 | PEP 508 运行依赖字符串数组（默认 `[]`），允许包含 `; sys_platform == 'win32'` 等环境标记 |
| `[project.urls].Repository` | 否 | 可选上游 Git 仓库地址；用于自动检查新版本标签与升级预填 |
| `[project.entry-points."tradedag.plugins"]` | 是 | 唯一入口点，键必须等于 `plugin_id`，值为 `module.path:AttrName` |
| `[tool.tradedag].plugin_id` | 是 | 非空字符串，匹配 `^[A-Za-z0-9][A-Za-z0-9_-]*$`（不要求与目录名一致） |
| `[tool.tradedag].name` | 是 | 非空展示名称字符串 |
| `[tool.tradedag].framework_version` | 是 | 非布尔正整数，必须等于当前宿主框架主版本 `3` |
| `[tool.tradedag.capabilities]` | 是 | 非空表，键为能力 ID，值为非布尔正整数接口主版本 |

### 独立开发、依赖声明与独立 CI

`tradedag-sdk` 是完全独立于宿主内部代码的轻量化包，仅依赖 `packaging` 与 Python 标准库（不引入 `pydantic`、FastAPI 或任何宿主模块）。独立维护插件仓库时请遵守以下依赖约定：

- **不要将 `tradedag-sdk` 以 Git URL 形式写入运行期 `[project].dependencies`**：正式运行环境中宿主已提供匹配版本的 `tradedag-sdk`。若多个独立插件各自在运行期 `dependencies` 中固定不同的 Git URL 或分支引用，在共享虚拟环境中安装时会触发直接 URL 冲突。
- **将 `tradedag-sdk` 声明在 `[project.optional-dependencies].dev`**：独立仓库与 CI 环境无需检出宿主仓库，也不得在 `pyproject.toml`、测试或脚本中使用 `../..` 指向宿主目录。安装开发依赖后即可直接运行离线契约检查与单元测试：

```bash
python -m pip install -e ".[dev]"
python -m tradedag_sdk check .
# 或使用控制台入口：
tradedag-plugin check .
python -m pytest -q
```

如果启用了 Ruff 日志规则，可在插件 `pyproject.toml` 的 `[tool.ruff.lint]` 中添加 `logger-objects = ["tradedag_sdk.logger"]`。

## 安装、升级、回退、卸载与发现

插件发现完全依托当前虚拟环境的标准 `entry_points(group="tradedag.plugins")` 与 PEP 610 `direct_url.json`；工作台仅在独立状态目录保存开发者开关、上游更新检查缓存、单步回退快照与待重启队列，不再与插件源码目录混用。插件配置、敏感凭据、能力选用、工作流和交易数据仍按各数据目录独立保存（`workbench.json` 与 `workbench.sqlite3`）。切换数据目录或恢复备份时按 `plugin_id` 关联已安装插件，若对应插件未安装则保留引用并显示为 `not_found`（未发现／不可用）。

### 安装来源（ZIP / Git 与开发者本地源码）

普通安装与升级支持 **ZIP 上传** 与 **Git 仓库** 两种标准分发来源，共用同一套暂存校验、`pyproject.toml` 静态兼容性检查、联合依赖检查与标准 `pip` 安装/升级流程；本地源码目录仅在开发者模式下以标准可编辑方式（`pip install -e`）直连调试，不提供重复的本地复制安装入口：

1. **ZIP 上传**（`source_kind = "zip"`）：支持根层或单一顶层目录包含 `pyproject.toml` 的压缩包；自动拒绝路径越界（zip-slip）、绝对路径、符号链接、加密条目、缺失 `pyproject.toml` 与超限压缩包。
2. **Git 仓库**（`source_kind = "git"`）：支持指定分支或标签，登记脱敏仓库地址、引用与完整提交 SHA；工作台可自动检查绑定了上游仓库地址插件的版本标签（`POST /api/workbench/plugins/updates/check`），升级始终由用户手动发起。
3. **本地源码**（仅开发者模式，`editable`）：开启开发者模式后在安装弹窗中提供 **本地源码** 切页，支持预览检查（`POST /api/workbench/plugins/developer/preview`）与标准可编辑链接（`POST /api/workbench/plugins/developer/load`，底层执行 `pip install --no-deps -e`），只写入虚拟环境链接，不复制、不修改也不删除本地源码目录。离线检查命令如下：

   ```powershell
   .\.venv\Scripts\python.exe -m tradedag_sdk check C:\路径\tradedag-demo
   # 或使用 tradedag-plugin 控制台命令；可选配置文件为扁平 JSON 对象（字段键到值），不带 plugin_id 外层。
   .\.venv\Scripts\tradedag-plugin.exe check C:\路径\tradedag-demo --config C:\本机配置\demo.json
   ```

   ```bash
   ./.venv/bin/python -m tradedag_sdk check "/path/to/tradedag-demo"
   ./.venv/bin/tradedag-plugin check "/path/to/tradedag-demo" --config "/path/to/demo.json"
   ```

4. 打开 **设置 → 插件管理**（`#/plugins`），点击顶部 **安装插件**，选择来源并执行：
   - **预览检查**（`POST /api/workbench/plugins/install/preview`）：校验 `pyproject.toml` 清单、框架主版本、Python 要求、能力版本、联合依赖冲突、待重启依赖及重复安装状态，不修改虚拟环境、不调用 `start()`；选择 ZIP 后自动触发预览检查。
   - **确认安装**（`POST /api/workbench/plugins/install`）：登记为 **未选用**（`unselected`），不会自动接管任何能力。
   - 若环境中已存在相同 `plugin_id`，安装请求返回冲突（HTTP `409`）并引导转为同 ID 升级流程，原有版本、配置、选用与工作流引用保持不变。

### 共享虚拟环境依赖与重启交接

- 安装与升级前联合解析宿主 `pyproject.toml` 与全部已安装插件的 PEP 508 依赖约束（按当前平台计算环境标记）。
- 发现冲突时立即拒绝变更并返回冲突双方来源与版本要求；已满足的依赖直接复用；缺少的依赖自动补齐，安装失败时回滚本次变更以保护现有环境。
- 若更新需要替换当前进程已加载的第三方发行版模块，工作台不会就地篡改运行中模块，而是保留当前版本运行并将安装包暂存到待重启队列（响应 `status = "restart_required"`）。用户确认时机后点击 **重启并完成升级**（`POST /api/workbench/plugins/restart`），进程在关闭监听端口并释放数据目录锁后退出并返回专用重启退出码 `75`；`start-tradedag.cmd` / `start-tradedag.sh` 自动按原 `--data-dir` 与 `--port` 重新拉起工作台，并在导入任何插件代码前完成依赖替换与插件切换。

### 升级、自动恢复、手动回退与卸载

- **同 ID 升级**（`POST /api/workbench/plugins/{plugin_id}/upgrade`）：校验候选包 `plugin_id` 一致性、已有配置及已选能力（含终端在途原生交易保护）。升级或重启后启动核验失败时自动恢复原可用版本；升级成功后保留上一可用版本快照供 **单步手动回退**（`POST /api/workbench/plugins/{plugin_id}/rollback`）。
- **回退与重装凭据保护**：版本回退与卸载保留配置后的重装均沿用当前数据目录的凭据状态，绝不恢复用户已显式清空的敏感项。
- **卸载**（`DELETE /api/workbench/plugins/{plugin_id}?delete_config=false`）：停用该插件的全部能力、解除登记并移除工作台托管的安装文件与回退快照；默认保留当前数据目录配置（可通过 `delete_config=true` 显式删除）；始终保留工作流引用，调用已卸载或不可用来源时明确报错，不会与合法空名单混淆，也不会静默改用其他插件。

### 开发者模式

开发者模式是工作台级开关（`PUT /api/workbench/plugins/developer-mode`）。开启后：

- 界面展示插件源码路径，并在安装弹窗开放 **本地源码** 切页，支持预览检查（`POST /api/workbench/plugins/developer/preview`）与 **链接本地源码**（`POST /api/workbench/plugins/developer/load`），通过标准可编辑安装（`pip install -e`）直接关联原目录而不复制文件。
- 开放 **手动重载**（`POST /api/workbench/plugins/{plugin_id}/reload`）：即使版本号未变，也会绕过 `.pyc` 字节码缓存重新读取 `pyproject.toml`、源码与资源文件，并以递增的重载代次切换运行实例，避免旧缓存掩盖修改。
- 卸载可编辑源码包仅移除项目虚拟环境中的链接，绝不删除或修改开发者本地源码目录。

## 热重载、隔离与生命周期

- **整体切换与回滚**：宿主通过 `CapabilitySlot` 与 `CapabilitySlotCoordinator` 统一编排全部能力的代次租约与原子切换。同一插件的全部已选能力共享一个配置与运行实例，保存配置或切换能力时先构建、启动并接入候选实例的所有已选能力，全部通过后再原子切换运行态代理并持久化；验证、启动或能力接入失败时清理候选实例并保留原配置与旧实例，其他插件继续正常服务。并发或重复提交会串行化处理，避免重复启动或旧写入覆盖新状态。
- **敏感项清空优先**：显式清空敏感项（`DELETE /api/workbench/plugins/{plugin_id}/secrets/{field_key}`）立即持久化删除并撤销旧实例后续调用权限，优先于失败回退与旧轮次复用；日志与响应严格脱敏，不回显凭据值。若缺少必需凭据，已选插件保持选中并进入 `pending_config`，补全保存后自动恢复。
- **轮次固定与独立缓存**：正式工作流轮次、试运行与试算在开始时固定行情、选股来源与仓位建议来源实例，旧轮次继续沿用原实例和缓存，新轮次立即使用新实例；新行情实例独立建立行情与历史 K 线缓存，宿主本地 `XshgCalendar` 在未选用或切换期间保持可用。
- **来源响应归档**：`point_in_time=True` 的选股策略按 `(plugin_id, strategy_id, trading_date)`、仓位建议来源按 `(plugin_id, trading_date)` 将已确认完整响应统一归档在独立库 `source_history_cache.sqlite3`（不随工作台备份导出、不绑定插件版本或配置摘要），正式运行、试运行与历史回测/画布回放共用同一请求-响应通道按 `as_of` 与 `available_at` 回答；当日未完成观测进度与 `point_in_time=False` 当日快照亦存放在该独立库中，不占用交易主库。
- **排空与延迟释放**：旧实例在全部固定轮次与在途读取结束后才执行排空并调用一次 `close()`；迟到读取或旧实例关闭失败不会污染新实例或阻塞其他业务。临时模块前缀仅在关联实例全部退役关闭且不再被引用时清理。

### 离线检查工具说明

`tradedag-sdk` 仅依赖 `packaging` 与 Python 标准库（不引入 `pydantic`、FastAPI 或任何宿主代码），离线契约检查可在独立插件环境直接执行。

`python -m tradedag_sdk check <dir> [--config x.json]`（或等价命令 `tradedag-plugin check <dir> [--config x.json]`）不调用 `start()`，也不连接外部系统或窗口。它会依次检查：

1. `<dir>/pyproject.toml` 存在、为合法 TOML，包含 `[project]`、`[project.entry-points."tradedag.plugins"]` 与 `[tool.tradedag]`（无未知插件键）且必填项完整；
2. `plugin_id` 格式合法且与 `tradedag.plugins` 入口点键名一致；
3. `[project].version` 为有效版本号，`[project].name` 为合法 Python 包名；
4. `framework_version == 3` 且 `[project].requires-python` 兼容当前运行 Python；
5. `[tool.tradedag.capabilities]` 中全部能力标识均已注册且接口主版本与宿主匹配；
6. `[project].dependencies` 每项均为合法 PEP 508 规范（含可选环境标记）；
7. 入口点导出的 `Plugin` 是 `tradedag_sdk.Plugin` 的非抽象子类，且 `config_fields()` 返回合法字段定义；
8. 已导入的能力子类（`TerminalCapability`、`SourcesCapability`、`MarketCapability`、`AdviceCapability`）须非抽象且方法签名与当前版本契约兼容；
9. 提供 `--config` 时，调用基础类型校验与插件的 `validate_config()`。

检查失败时只输出固定的脱敏诊断信息，不在终端输出中回显配置值、底层异常文本或敏感凭据。

## 插件容器与生命周期

插件只能从 `tradedag_sdk` 及其子包（`tradedag_sdk.terminal`、`tradedag_sdk.sources`、`tradedag_sdk.market`、`tradedag_sdk.advice`）导入契约、日志与公共数据模型（含 `Security`、`Problem`、`Rejected`、`Quote`、`History` 等），不得导入任何宿主内部包（`tradedag.*`）。可从对应能力的最小离线示例起步：

- 终端接入：[pyproject.toml](../examples/terminal_plugins/demo/pyproject.toml) / [__init__.py](../examples/terminal_plugins/demo/__init__.py)
- 选股来源：[pyproject.toml](../examples/source_plugins/demo/pyproject.toml) / [__init__.py](../examples/source_plugins/demo/__init__.py)
- 行情来源：[pyproject.toml](../examples/market_plugins/demo/pyproject.toml) / [__init__.py](../examples/market_plugins/demo/__init__.py)
- 仓位建议：[pyproject.toml](../examples/advice_plugins/demo/pyproject.toml) / [__init__.py](../examples/advice_plugins/demo/__init__.py)

### 导入插件与加载依赖

- 宿主先解析校验 `pyproject.toml`，仅在清单兼容时才导入入口点模块。插件模块顶层不得连接网络、读写外部状态、拉起窗口或执行耗时初始化。
- GUI 自动化驱动、推理引擎、外部行情 SDK 或网络客户端等重型第三方依赖，必须在 `start()` 内按需导入，避免拖慢宿主发现流程或因未选用插件缺少依赖而产生无关报错。
- 单个插件清单错误、不兼容或导入失败只隔离该插件本身，不影响宿主或其他插件；面向用户的失败原因均脱敏处理，并在插件页面展示 `pyproject.toml` 中声明的 `dependencies`。

### Python `Plugin` 类接口

插件包通过 `[project.entry-points."tradedag.plugins"]` 导出 `Plugin` 类（继承 `tradedag_sdk.Plugin`）。静态元数据均在 `pyproject.toml` 中声明，Python 类仅实现运行期配置、生命周期与能力接口：

- `config_fields(cls) -> tuple[ConfigField, ...]`：声明本插件的全部配置字段。支持 `text`、`path`、`integer`、`boolean`、`choice`、`secret` 六种控件类型；其中 `secret` 字段不得设置非空 `default`；
- `validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]`：在宿主完成类型、必填、默认值与未知字段校验后，执行插件专属校验并返回归一化后的配置字典。不得连接外部服务，也不得在异常消息中回显配置值或凭据；
- `__init__(self, config: dict[str, ConfigValue], context: PluginContext)`：仅保存已校验的配置与最小上下文 `context`（仅暴露 `context.clock`，包含带时区的墙钟 `now()` 和单调时钟 `monotonic()`）；
- `start(self) -> None`：按需导入重型第三方依赖、申请连接或句柄并准备能力对象；
- `capability(self, capability_id: str) -> object | None`：按宿主请求的能力 ID 返回对应能力对象；声明了某能力却返回 `None` 或不满足能力接口时，该能力被标为不兼容；
- `close(self) -> None`：释放插件持有的全部外部资源。

选中插件的任一能力后，宿主只创建一个实例，该插件的所有能力共用同一配置与实例。退出或启动中途失败时，宿主排空全部能力包装后对已构造实例仅调用一次 `close()`；关闭失败的实例仍由插件管理器持有并标为 `close_failed`。

### 结构化日志

`from tradedag_sdk import logger`（即 `tradedag_sdk.logger`）暴露统一的结构化日志实例；在独立插件测试中自动落回轻量无副作用实现，在宿主进程中由宿主统一管理日志线程、轮转和排空。

使用 `logger.debug/info/warning/error` 记录固定事件名，在异常处理块中调用 `logger.exception("reader.failed", plugin_id="demo", strategy_id=strategy_id)` 记录异常类型和脱敏栈。使用 `with logger.bind(plugin_id="demo"):` 设置局部上下文，向自有线程池提交任务时传入 `logger.wrap(action)` 以继承当次调用的诊断字段。

事件名和身份字段仅允许 1 至 128 个字母、数字、下划线、点或短横线。插件可使用 `plugin_id`、`strategy_id`、`operation`、`status`、`error_code` 以及非负整数 `input_total`、`output_total`、`duration_ms`、`http_status`、`attempt`。白名单外的字段会被忽略。禁止在事件名或诊断字段中拼接凭据、账户、配置值、外部请求响应或原始异常文本。

## 能力接口契约

证券简称直接随证券传入 `Security(market, code, name)` 或 `TerminalSecurity(market, code, name)`，未知时为 `None`。证券身份仅由市场和六位代码决定；改名不影响去重、归属或原单核验。

### 终端接入能力（`terminal` v2）

- 能力标识：`TERMINAL_CAPABILITY_ID = "terminal"`，接口主版本：`2`（单选）。
- 插件通过 `Plugin.capability("terminal")` 返回 `tradedag_sdk.terminal.TerminalCapability` 子类实例。插件宿主提供受管排空包装，宿主在构造 `WorkbenchTerminal` 时由 `TerminalSession` 管理总期限、发送点闸门、不可变 `TerminalDispatchHooks` 许可复查与跨会话共享的迟到回报缓存。
- 交易职责与数据保留遵循 [ADR-0001](adr/0001-extract-terminal-access.md)，按需采集策略遵循 [ADR-0010](adr/0010-demand-driven-account-collection.md)。
- 在 `send` 和 `cancel` 中必须通过 `gate.dispatch(action, verify_identity=verify)` 同步提交原生下单或撤单命令，且禁止内部重试发送。宿主期限、发送闸门与迟到回报规则见[会话测试](../tests/unit/test_terminal_session.py)。
- 只读方法（`account`、`activity`、`query` 与可选 `reconciliation`）统一接收 `(..., deadline: datetime, *, stop: StopSignal | None = None)`，错误语义统一使用 `Rejected(Problem(...))`。

#### 终端热切换、重连与原单核对

- **暂停与在途交易保护**：修改终端配置或切换涉及 `terminal` 的插件（包括同时提供 `sources`、`market` 或 `advice` 的多能力插件）时，宿主先暂停接收新的终端调用，并在内部期限内等待原生调用结束；若仍有未完成的原生下单或撤单调用，整次切换会被拒绝（返回 `409`），保留原有配置、旧实例及该插件全部能力并恢复接单。显式清空必需凭据仍立即撤销旧实例使用权限，不等待在途交易调用。
- **事实、预占与迟到回报保留**：切换不改变已保存的原单身份、委托与成交账本、资金/持仓预占、工作流交易许可及计划期限。超时前已跨发送点的迟到下单/撤单回报存入宿主共享缓存，在切换后的同账户会话上仍按原请求键至多关联一次，禁止自动补发结果未知的委托。
- **按原连接状态恢复与核验**：切换前已连接时自动尝试重连，切换前离线或已被拒绝时保持离线等待用户发起连接。连接或重连后重置账户绑定与核对代次，分别在 `GET /api/workbench/plugins`、`GET /status`、`POST /api/workbench/terminal/connect` 与插件页展示 `人工登录`、`账户身份` 与 `完整核对` 三项结果及下一步恢复操作：
  - 未登录或终端不可用：显示登录失败并阻止新委托，提示检查登录后重试；绝不将终端不可用视为空账户。
  - 账户身份不符：`POST /api/workbench/terminal/connect` 返回 `409`，拒绝连接、停止自动重试并阻止新委托，提示核验登录账户后重连。
  - 身份已通过但完整核对失败：返回 `200` 且 `service_state` 为 `"limited"`、`orders_blocked` 为 `true`，阻止新委托并提供重新核对操作；同账户恢复后继续跟踪已有未决原单。

### 选股来源能力（`sources` v3）

- 能力标识：`SOURCES_CAPABILITY_ID = "sources"`，接口主版本：`3`（多选）。
- 插件通过 `Plugin.capability("sources")` 返回 `tradedag_sdk.sources.SourcesCapability` 子类实例，实现 `strategies()` 与 `read(strategy_id, trading_date, as_of, deadline, *, observed=(), mode="live", stop=None)`。
- `mode: SourceReadMode` 统一区分 `"live"`（实时与试运行）与 `"replay"`（历史回测与画布回放，含同日回放，分批来源在 `"replay"` 下按发布完成时刻门控）；插件保持无状态、不访问本地存储或数据库。
- `SourceStrategy` 包含 `point_in_time: bool = True` 属性，标记策略是否支持按 `trading_date` 与 `as_of` 还原历史当日候选；仅提供当前最新证券目录或板块成分的策略须显式声明 `point_in_time = False`。
- `read()` 显式接收业务评估时点 `as_of`（带时区北京时间，与真实网络墙钟截止 `deadline` 解耦）；插件须依据 `as_of` 判断当日发布窗口、截止时刻 `cutoff` 与建议下次检查时刻 `next_check_at`。`SourceObservation.status` 明确区分 `"complete"`（允许合法空名单，并须通过 `available_at` 显式声明当日可见起始时刻）、`"pending"` 与 `"failed"`（含上游缺少该历史交易日数据的情形）。宿主在独立响应库 `source_history_cache.sqlite3` 中统一归档已确认的 `point_in_time=True` 完整响应，正式运行、试运行与回测共用同一 `as_of` 请求-响应通道。参见 [ADR-0006](adr/0006-shared-source-publications.md)、[ADR-0032](adr/0032-plugin-hot-reload.md) 与 [ADR-0035](adr/0035-historical-market-and-source-contracts.md)。

### 行情来源能力（`market` v9）

- 能力标识：`MARKET_CAPABILITY_ID = "market"`，接口主版本：`9`（单选）。
- 插件通过 `Plugin.capability("market")` 返回 `tradedag_sdk.market.MarketCapability` 子类实例，实现 6 个必需的纯批量原语方法：`quotes`、`facts`、`histories`、`intraday_bars`、`daily_bars_range`、`capital_changes`，以及可选的 `auction`、`dragon_board`、`limit_events`、`historical_trades`、`daily_money_flows`、`opening_auctions`、`historical_price_limits`。
- 6 个必需原语均为纯批量接口，单个成员缺失、根数不足或单只读取失败以返回字典中的成员级 `Problem` 表达，公共超时、传输断连或非法区间等整体故障抛出 `Rejected`：
  - `quotes(securities, deadline, *, fields, stop=None)`：批量读取实时报价（`Quote`）；当 `fields` 包含 `"book"` 时同步读取五档盘口（保留独立 `book_stamp`，参考指数跳过盘口），否则不读取盘口。开盘价统一由 `open` 表达（不再提供 `auction_price`）；涨跌幅字段 `change_rate` 统一采用 `0..1` 比例口径（`last / previous_close - 1`，如 `Decimal("0.05")` 表示 `5%`）；支持按需请求 `"iopv"`（场内 ETF 实时参考净值，精确至 `0.0001` 元）、`"auction_amount"`（当日 09:25 开盘集合竞价成交额，单位元）、`"auction_unmatched_amount"`（当日 09:25 开盘集合竞价末点未匹配净额，单位元，买余为正、卖余为负，未匹配量为 0 时为 `Decimal(0)`，指数或缺价格时为 `None`）与 `"auction_unmatched_ratio"`（同一竞价末点未匹配净量与已匹配量之比，比例口径，`-0.03` 表示 `-3%`，已匹配量为零或指数不适用时为 `None`）。实时报价不再承载当日涨跌停价。
  - `facts(securities, deadline, *, fields, stop=None)`：统一批量读取辅助事实，支持 `name`、`ordinary_a_share`、`exchange_traded_etf`、`t_plus_zero`、`st`、`suspended`、`upper_limit`、`lower_limit`、`circulating_shares`、`total_shares`、`listing_date`、`industry`、`blocks`；仅 `"suspended"` 在 `fields` 中时查询停牌位，仅 `"st"` 在 `fields` 中时填充风险警示状态，仅 `"upper_limit"` 或 `"lower_limit"` 在 `fields` 中时读取当日涨跌停价（无涨跌幅限制或参考指数为 `None`，字段级软失败记录在 `SecurityFacts.problems` 中，宿主按交易日缓存且不缓存失败字段）；未知字段保持 `None`。
  - `histories(securities, spec, as_of, deadline, *, stop=None)`：按相同窗口与截止时刻批量读取升序实际 K 线，单只根数不足返回成员级 `Problem("history_short", ...)`。
  - `intraday_bars(securities, trading_date, deadline, *, stop=None)`：批量读取单日升序 1 分钟历史分时或 K 线序列（`HistoricalIntraday`，区分 `ohlc` 与 `tick_series` 并在停牌日返回空序列）；若同一上游分页顺带取回相邻完整历史交易日，可通过 `HistoricalIntraday.extra_days` 无损附带返回，供宿主剥离 `extra_days=()` 后拆日落库缓存。
  - `daily_bars_range(securities, start_date, end_date, deadline, *, stop=None)`：批量读取 `[start_date, end_date]` 区间不复权历史日线（`HistoricalDailyBars`）；插件可无损返回宽于请求区间的实际覆盖 `[start_date, end_date]`（含同一分页顺带取回的相邻已收盘交易日），并在上游触及该证券最早可用历史时置 `exhausted_start=True`。
  - `capital_changes(securities, deadline, *, stop=None)`：批量读取除权除息与股本变动记录（`CapitalChanges`）。
- 封板推算依据 `LimitBasis.ratio` 统一使用 `0..1` 比例口径的 `Decimal`（如 `Decimal("0.10")` 表示 `10%`）；收盘封板状态补算由宿主基于已缓存的历史日线、除权除息与辅助事实统一完成。依据中的 `method` 标明原始限价、制度推算、静态近似、无限制或排除依据。仅凭收盘价低于最高价排除封板时记录 `high`，未用到的 `previous_date`、`reference`、`ratio` 与 `upper_limit` 可为空。详见 [ADR-0039](adr/0039-historical-price-limits-and-diagnostics.md)。可选原语包括：
  - `historical_trades(security, trading_date, deadline, *, stop=None)`：返回单日历史分笔成交明细（`HistoricalTrades`，通过 `timestamp_precision` 区分秒级精确时间 `"second"` 与分钟桶起点加升序 `index` 的 `"minute"`，缺失或不支持时抛出标准 `Rejected(Problem("missing_input", ...))`）；
  - `daily_money_flows(securities, start_date, end_date, deadline, *, stop=None)`：批量读取 `[start_date, end_date]` 区间按交易日升序排列的日度主力资金净流入序列（`HistoricalDailyMoneyFlows` 与 `HistoricalDailyMoneyFlow`，单位元，支持无损返回宽于请求区间的覆盖范围及 `exhausted_start` 标记，不支持时默认返回空字典）；
  - `opening_auctions(securities, trading_date, deadline, *, stop=None)`：批量读取指定历史交易日 `09:25` 开盘集合竞价快照（`HistoricalOpeningAuction`，包含价格 `price`（元）、已匹配股数 `matched_shares`（股/份）、未匹配净股数 `unmatched_shares`（股/份）及带符号未匹配净额 `unmatched_amount`（元，买余为正、卖余为负），停牌、指数或不可用时保持 `None`，不支持时默认返回空字典）。
  - `historical_price_limits(securities, trading_date, deadline, *, stop=None)` 按证券批量返回 `HistoricalPriceLimits` 或成员级 `Problem`，公共故障抛出 `Rejected`。仅提供目标交易日交易开始前已知的原始记录，证券身份、`trading_date` 和 `stamp.trading_date` 必须与请求一致。禁止使用当日成交、收盘封板结果（含 `stamp.limit_basis`）、当前名称或快照、按规则推算的价格填充历史记录。
    - `upper_limit`、`lower_limit` 为不复权元价，须为符合最小报价单位的有限正数，下限不得高于上限。`st` 表示当日风险警示状态。仅有部分事实时，未知字段保留 `None`。确认当日无涨跌幅限制时设 `unrestricted=True` 且上下限均为空，单凭缺失价格无法确认无限制。
    - 无原始数据的插件可继承默认实现，返回 `{}`。覆写此方法后 `supports_historical_price_limits` 自动为真，宿主仅对已实现的来源发起读取，沿用 `market` v9。
  历史缓存与 `as_of` 时点合成边界见 [ADR-0035](adr/0035-historical-market-and-source-contracts.md)。
- 覆盖沪深普通 A 股、场内 ETF 及参考指数；价格单位为 **元**（普通股票 `0.01` 元步长、场内 ETF `0.001` 元步长），数量单位为 **股**（场内 ETF 为 **份**），比例类字段（如 `Quote.change_rate`、`Quote.auction_unmatched_ratio`、`LimitBasis.ratio`）统一采用 `0..1` 比例口径，缺失字段用 `None` 或 `Problem` 表达，不补零。交易日历（`trading_day`、`held_days`）固定由宿主本地 `XshgCalendar` 提供。

### 仓位建议能力（`advice` v1）

- 能力标识：`ADVICE_CAPABILITY_ID = "advice"`，接口主版本：`1`（单选）。
- 插件通过 `Plugin.capability("advice")` 返回 `tradedag_sdk.advice.AdviceCapability` 子类实例，实现 `read(trading_date, as_of, deadline, *, mode="live", stop=None)` 并可选重写 `point_in_time: bool = True` 属性（仅提供当前最新建议、无法按历史日期还原时须声明 `point_in_time = False`）。
- `mode: AdviceReadMode` 统一区分 `"live"`（实时与试运行）与 `"replay"`（历史回测与画布回放）；插件保持无状态、不访问本地存储或数据库。
- `read()` 显式接收业务评估时点 `as_of`（带时区北京时间，与真实墙钟截止 `deadline` 解耦），返回 `PositionAdviceObservation(status, position_pct, received_at, available_at, next_check_at, cutoff, problem)`：`status` 明确区分 `"complete"`（`position_pct` 须为 `[0, 1]` 闭区间有限 `Decimal`，如 `Decimal("0.6")` 表示六成仓位；`available_at` 须为带时区时间且按北京时间解释的日期不晚于 `trading_date`）、`"pending"`（由宿主按 `next_check_at` 推进重试）与 `"failed"`（记录脱敏 `problem`）。
- 宿主通过受管边界统一执行范围校验、异常脱敏与排空撤销，并在独立响应库 `source_history_cache.sqlite3` 中归档 `point_in_time=True` 的完整响应与当日观测进度；工作流以只读字段 `外部建议仓位`（`advice.position_pct`）消费，插件不直接修改交易单元配置。参见 [ADR-0037](adr/0037-unit-position-limits-and-sizing.md)。

## 独立插件测试与验证

宿主离线测试全部使用 `PluginDescriptor(PluginManifest(...), PluginClass)` 内存替身，不依赖真实插件仓库、外部网络或交易窗口。

独立插件仓库在自身目录即可完成全套离线契约检查与单元测试（无需宿主仓库）：

```bash
python -m pip install -e ".[dev]"
python -m tradedag_sdk check .
ruff check .
ruff format --check .
ty check
python -m pytest -q
```

在工作台本地开发环境中以 `plugins/<plugin_id>/` 联调时，也可在宿主根目录直接用宿主虚拟环境运行插件检查与测试：

```powershell
.\.venv\Scripts\python.exe -m tradedag_sdk check plugins\<plugin_id>
.\.venv\Scripts\python.exe -m pytest -c plugins\<plugin_id>\pyproject.toml plugins\<plugin_id>\tests -q
```

```bash
./.venv/bin/python -m tradedag_sdk check "plugins/<plugin_id>"
./.venv/bin/python -m pytest -c "plugins/<plugin_id>/pyproject.toml" "plugins/<plugin_id>/tests" -q
```

离线检查与单元测试通过不等于完成真实外部服务或券商终端现场验收；现场验收结果另行记录。
