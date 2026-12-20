# 通用插件安装与开发指南

工作台通过 [`app.plugin_api`](../app/plugin_api/) 加载源码插件。框架主版本为 1，宿主注册了以下能力：

| 能力 ID | 中文名称 | 接口主版本 | 选择策略 | 对应子包 |
| --- | --- | --- | --- | --- |
| `terminal` | 终端接入 | `2` | 单选 | `app.plugin_api.terminal` |
| `sources` | 选股来源 | `1` | 多选 | `app.plugin_api.sources` |
| `market` | 行情来源 | `3` | 单选 | `app.plugin_api.market` |

外部插件均作为独立仓库维护，安装时放入工作台忽略的 `plugins/<plugin_id>/` 目录中。本仓库不内置也不绑定任何外部接入实现；未安装任何插件时工作台仍可启动，对应能力显示为"未选择/不可用"。架构边界见 [ADR-0012](adr/0012-generic-plugin-framework.md)。

## 安装、更新与离线检查

1. 停止工作台。确认受信任的插件源码位于 `plugins/<plugin_id>/`（目录名必须与插件声明的 `plugin_id` 一致）。加载会在工作台同一进程内执行插件代码，备份和其他非插件目录应放在 `plugins/` 之外。
2. 在工作台源码根目录使用宿主虚拟环境安装插件所需依赖（如有），并运行离线契约检查工具：

   ```powershell
   .\.venv\Scripts\python.exe -m pip install plugins\<plugin_id>
   .\.venv\Scripts\python.exe -m app.plugin_api check plugins\<plugin_id>
   # 可选配置文件为扁平 JSON 对象（字段键到值），不带 plugin_id 外层。
   .\.venv\Scripts\python.exe -m app.plugin_api check plugins\<plugin_id> --config C:\本机配置\<plugin_id>.json
   ```

   ```bash
   ./.venv/bin/python -m pip install "plugins/<plugin_id>"
   ./.venv/bin/python -m app.plugin_api check "plugins/<plugin_id>"
   ./.venv/bin/python -m app.plugin_api check "plugins/<plugin_id>" --config "/path/to/<plugin_id>.json"
   ```

3. 启动工作台，在左侧导航底部打开 **设置 → 插件与终端**（`#/plugins`）：
   - 按插件编辑一份跨能力共享的配置表单（保存时立即调用插件校验；`secret` 敏感项保存后仅显示"已设置/未设置"，留空或未提交保留原值，清空须显式操作）；
   - 按能力选择策略为 `terminal`（单选）、`sources`（多选）、`market`（单选）选用插件。
4. 插件代码、能力选择或插件配置的变化均在 **重启工作台后生效**（不支持热重载）。交易终端在人工登录后，可在 **设置 → 插件与终端** 的"交易终端运行"区单击 **连接／重新连接**，无需再次重启。

在独立仓库切换或更新版本前先停止工作台并保留回退版本；使用交付目录时，先移出旧目录再放入完整新目录。框架主版本或某项能力接口主版本变化时需同步升级对应插件。

### 离线检查工具说明

`python -m app.plugin_api check <dir> [--config x.json]` 不调用 `start()`，也不连接外部系统或窗口。它会检查：

- `<dir>/__init__.py` 导出的 `Plugin` 是 `app.plugin_api.Plugin` 的非抽象子类；
- `plugin_id` 为非空字符串且与 `<dir>` 目录名一致；
- `framework_version` 与宿主框架主版本匹配；
- `capabilities` 中声明的能力标识与接口主版本是否兼容；
- `config_fields()` 字段定义是否合法；
- 提供 `--config` 时，调用宿主基础类型校验与插件的 `validate_config()`。

检查失败时只输出固定的脱敏诊断信息，不在终端输出中回显配置值或敏感凭据。

## 插件容器与生命周期

插件只能从 `app.plugin_api` 及其子包（`app.plugin_api.terminal`、`app.plugin_api.sources`、`app.plugin_api.market`）导入契约与公共数据模型（含重新导出的 `Security`、`Problem`、`Rejected`、`contracts.data` 模型等），不得导入宿主内部业务、存储或管理模块。可从对应能力的最小离线示例起步：[终端接入](../examples/terminal_plugins/demo/__init__.py)、[选股来源](../examples/source_plugins/demo/__init__.py)、[行情来源](../examples/market_plugins/demo/__init__.py)。

### 导入插件与加载依赖

- 宿主启动发现时会导入 `plugins/` 下的所有插件目录。插件模块顶层不得连接网络、读写外部状态、拉起窗口或执行耗时初始化。
- GUI 自动化驱动、推理引擎、外部行情 SDK 或网络客户端等重型第三方依赖，必须在 `start()` 内按需导入，避免拖慢宿主发现流程或因未选用插件缺少依赖而产生无关报错。
- 单个插件导入失败或声明错误只隔离该插件本身，不影响宿主或其他插件；面向用户的失败原因均脱敏处理，并在插件页面展示插件声明的 `dependencies` 作为安装提示。

### 类声明与配置契约

`plugins/<plugin_id>/__init__.py` 导出 `Plugin` 类（继承 `app.plugin_api.Plugin`），声明以下类属性与类方法：

- `plugin_id: ClassVar[str]`：稳定唯一标识，必须与源码目录名完全一致；
- `name: ClassVar[str]`：界面展示名称；
- `version: ClassVar[str]`：插件自身版本（仅展示，不参与来源发布进度摘要）；
- `framework_version: ClassVar[int]`：显式声明已验证兼容的框架主版本（当前为 `1`），不盲目引用变动常量跳过适配；
- `capabilities: ClassVar[dict[str, int]]`：声明提供的能力及各自接口主版本，例如 `{"terminal": 2}` 或同时声明多种能力；
- `dependencies: ClassVar[tuple[str, ...]] = ()`：可选，用于向用户提示需自行安装的第三方依赖包；
- `config_fields(cls) -> tuple[ConfigField, ...]`：声明本插件的全部配置字段。支持 `text`、`path`、`integer`、`boolean`、`choice`、`secret` 六种控件类型；其中 `secret` 字段不得设置非空 `default`；
- `validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]`：在宿主完成类型、必填、默认值与未知字段校验后，执行插件专属校验并返回归一化后的配置字典。不得连接外部服务，也不得在异常消息中回显配置值或凭据。

保存配置时立即执行校验；被选用的插件在宿主启动时会重新复核配置，不通过则标记为 `invalid_config`。

### 生命周期与资源清理

选中插件的任一能力后，宿主只创建一个实例。该插件的所有能力共用这个实例：

1. **构造 `__init__(self, config: dict[str, ConfigValue], context: PluginContext)`**：仅保存已校验的配置与最小上下文 `context`（仅暴露 `context.clock`，包含带时区的墙钟 `now()` 和单调时钟 `monotonic()`）。不得在此阶段申请连接、启动线程或连接外部系统。
2. **启动 `start(self) -> None`**：按需导入重型第三方依赖、申请连接或句柄并准备能力对象。
3. **提供能力 `capability(self, capability_id: str) -> object | None`**：按宿主请求的能力 ID 返回对应能力对象，交给宿主受管包装接入业务层。声明了某能力却返回 `None` 或不满足能力接口时，该能力被标为不兼容。
4. **有序关闭**：工作台退出时依次执行：业务层停止接收新工作 → 各类能力受管包装排空全部在途调用 → 对每个已构造插件实例仅调用 **一次** `close()`。
   - 若第 2 步 `start()` 或第 3 步取能力对象中途失败，宿主仍会调用 `close()` 释放失败前已申请的资源；
   - 同进程插件只能协作停止，关闭失败的实例仍由插件管理器持有并标为 `close_failed`，不会被误当成已释放。

### 结构化日志

框架 v1 新增可选导出 `from app.plugin_api import logger`。所有插件共用宿主管理的同一实例。兼容早期 v1 宿主时可在导入时处理 `ImportError`，跳过诊断调用。日志线程、轮转和排空由宿主管理。

使用 `logger.debug/info/warning/error` 记录固定事件名，在异常处理块中调用 `logger.exception("reader.failed", plugin_id="demo", strategy_id=strategy_id)` 记录异常类型和脱敏栈。使用 `with logger.bind(plugin_id="demo"):` 设置局部上下文，向自有线程池提交任务时传入 `logger.wrap(action)` 以继承当次调用的诊断字段。

事件名和身份字段仅允许 1 至 128 个字母、数字、下划线、点或短横线。插件可使用 `plugin_id`、`strategy_id`、`operation`、`status`、`error_code` 以及非负整数 `input_total`、`output_total`、`duration_ms`、`http_status`、`attempt`。白名单外的字段会被忽略。禁止在事件名或诊断字段中拼接凭据、账户、配置值、外部请求响应或原始异常文本。

## 能力接口契约

证券简称直接随证券传入 `Security(market, code, name)` 或 `TerminalSecurity(market, code, name)`，未知时为 `None`。证券身份仅由市场和六位代码决定；改名不影响去重、归属或原单核验。使用此契约的插件需要同步更新宿主，框架与各能力的主版本不变。

### 终端接入能力（`terminal` v2）

- 能力标识：`TERMINAL_CAPABILITY_ID = "terminal"`，接口主版本：`2`（单选）。
- 插件通过 `Plugin.capability("terminal")` 返回 `app.plugin_api.terminal.TerminalCapability` 子类实例。插件管理器提供受管排空包装，宿主在构造 `WorkbenchTerminal` 时由 `TerminalSession` 管理总期限、发送点闸门与迟到回报缓存。插件资源由 `Plugin.close()` 释放，用户的交易终端程序继续运行。
- 插件与终端页面及状态栏使用同一份终端能力汇总。终端运行区同时显示本次启动生效的插件和会话就绪状态，连接前检查是否有待重启生效的选择或配置。
- 交易职责与数据保留遵循 [ADR-0001](adr/0001-extract-terminal-access.md)，按需采集策略遵循 [ADR-0010](adr/0010-demand-driven-account-collection.md)。

#### 发送许可时序与事务边界

工作台承担插件发现、声明式配置表单、调用期限、迟到回报及关闭排空；需要串行访问底层窗口或连接的插件须在内部自行维护串行锁。插件在 `send` 和 `cancel` 中必须通过 `gate.dispatch(action, verify_identity=verify)` 同步提交原生下单或撤单命令，且禁止内部重试发送：

1. **前置提交**：下单的原单记录与资金/持仓预占在调用插件前已在数据库事务中提交；准备输入在申请许可前完成。
2. **只读复核与退事务**：进入 `gate.dispatch` 后，宿主先在只读数据库事务中复核暂停状态、提交授权及账户阻断，随后 **退出数据库事务**，避免终端卡顿阻塞数据库写入。
3. **身份核验与二次复核**：退出事务后，宿主调用 `verify_identity` 核验实际发送目标的账户身份（不符时抛出 `Rejected(Problem("blocked", ...))`），再次复核许可后同步执行 `action` 将原生命令送入终端队列。
4. **并发交错语义**：接受最终发送许可复核通过后至原生发送落入终端队列期间与并发暂停、撤销授权或重连的交错；这些并发操作成功不表示原单未发送或已撤销，已获准发送的原单继续按既有预占与原单身份核对。
5. **回显、超时与关闭排空**：等待回显在许可返回后进行；发送结果未知时返回 `status="unknown"`，只核对原单不补发。单次调用逻辑超时后，迟到回报由宿主按 `request_id` 登记，关闭阶段必须排空并等待在途调用结束。宿主期限、发送闸门与迟到回报规则见[会话测试](../tests/test_terminal_session.py)。

#### 事实精度与核对要求

- 持仓、委托、成交通过各自的 `security.name` 返回终端提供的简称。
- 只读方法（`account`、`activity`、`query` 与可选 `reconciliation`）统一接收 `(..., deadline: datetime, *, stop: StopSignal | None = None)`，错误语义统一使用 `Rejected(Problem(...))`（账户身份失配为 `blocked`、超时为 `timeout`、短时故障为 `read_failed`、能力不支持为 `unsupported`）。
- 原单身份使用 `ExternalOrderRef`（账户、原委托日与保留前导零的合同号）；未知事实使用 `None`，合法空表或零值表示已核实；资金转入只有日期时不补造午夜。
- 当前宿主按 [ADR-0010](adr/0010-demand-driven-account-collection.md) 统一通过 `reconciliation` 执行首次基准、重连、定时、主动刷新、按需资源复核与异常恢复；基类提供默认实现依次调用 `activity()` 与 `account()`，需要复用同一表格读取的终端插件可覆盖 `reconciliation()`，现金、持仓或冻结部分失败时保留其他已核验事实。
- 原单跟踪通过 `activity` 读取委托和成交；仅当证据完整覆盖请求日期区间时才声明完整。连续历史无法证实时，可在 `ActivityEvidence.current` 返回独立核验的当日活动，宿主仅将其用于精确匹配的当日原单；发现外部成交或证据矛盾时宿主直接发起一次完整 `reconciliation`。

### 选股来源能力（`sources` v1）

- 能力标识：`SOURCES_CAPABILITY_ID = "sources"`，接口主版本：`1`（多选）。
- 插件通过 `Plugin.capability("sources")` 返回 `app.plugin_api.sources.SourcesCapability` 子类实例，只需实现两个方法：
  - `strategies() -> tuple[SourceStrategy, ...]`：返回本插件支持的策略目录（常量/内存目录，不发起网络请求）；宿主统一附加 `plugin_id` 并在工作流与接口中按插件分组展示。
  - `read(strategy_id, trading_date, deadline, *, observed=(), stop=None) -> SourceObservation`：按策略、交易日与截止时刻执行一次外部观测读取。
- `SourceObservation.members` 中每个 `Security` 直接携带名称。增量观测按市场和代码合并，更新非空名称不计作新增证券。
- `SourceObservation.status` 必须明确区分三种情形，不得把等待或失败合并成空名单：
  - `"complete"`：本次观测已构成完整发布（允许 `members=()` 表达合法空名单）；
  - `"pending"`：发布尚未完整，给出建议下次检查时刻 `next_check_at` 与可选来源截止 `cutoff`；
  - `"failed"`：读取失败，保留脱敏后的 `problem` 并给出建议重试时刻 `next_check_at`。
- 宿主选股来源服务负责共享在途读取、观测去重合并、快照持久化（按 `plugin_id + 配置摘要 + 交易日 + 策略` 区分，其中 `secret` 只取单向摘要且不包含插件 `version`）、来源截止后迟到响应隔离与 `pending` 不交付部分名单（见 [ADR-0006](adr/0006-shared-source-publications.md)）。插件只需表达外部协议与分批窗口完整性规则，并在网络等待前检查 `stop.is_set()`。

### 行情来源能力（`market` v3）

- 能力标识：`MARKET_CAPABILITY_ID = "market"`，接口主版本：`3`（单选）。
- `quote` 的 `bids` 和 `asks` 分别按买一至买五、卖一至卖五返回 `BookLevel(rank, price, shares)`。保留原始档次、正价和非负整数股数。缺失档位省略，无法核实价量时通过 `Quote.problems` 说明原因。盘口使用独立的 `book_stamp`，`received_at` 是接收时刻，`source_time` 是可验证的带时区市场更新时间，`sequence` 是当日递增市场序号。后两者均未知时填写 `identity_problem`，宿主将连续相同五档视为同一更新。
- `auction(security, day, session, deadline, *, stop)` 按交易日和场次（`open` 开盘、`close` 收盘）返回 `app.plugin_api.market.AuctionResult(security, stamp, session, price, shares, problem)`。只采信最终成交价和实际成交股数，已核实的零股填 0，缺失字段填 `None` 并附 `Problem`。默认实现用 `missing_input` 拒绝未支持的场次。
- `GET /api/workbench/market/updates/{market}/{code}` 返回最近一次待撮合行情判断（`new`、`duplicate` 或 `unavailable`）、更新标识、盘口或竞价依据和缺失原因。查询只读，尚无记录时返回 `null`。
- 插件通过 `Plugin.capability("market")` 返回 `app.plugin_api.market.MarketCapability` 子类实例，实现 `limit_events`、`quote`、`quote_many`、`facts`、`facts_many`、`history` 读取方法。
- 插件自行决定分批上限、分页、涨跌停推算、内部串行与重试策略，并在等待/分页前检查协作停止信号 `stop.is_set()`。
- 返回的 `contracts.data` 标准模型必须严格遵守以下业务口径：
  - 证券身份与请求完全一致；`SecurityFacts.security.name` 表示当日行情名称，未知时不能沿用请求中的旧名。价格单位为 **元**，数量单位为 **股**；
  - 缺失字段用 `None` 或 `Problem` 表达，不补零；
  - `limit_events` 只交付截至 `as_of` 已收盘的逐日事件；`complete_days` 仅含能证明全名单完整的日期。未声明完整的日期只能采信明确返回的事件。
  - 可选 `closing_limits(security, days, sessions, as_of, deadline, *, stop)` 补充单只证券的收盘封板状态。`days` 只含未覆盖日期，`sessions` 为原窗口及之前五个交易日（升序）。返回 `LimitEvents` 或 `None`。每个补算的 `sealed` / `unsealed` 对应 `stamp.limit_basis` 中一条 `app.plugin_api.market.LimitBasis`，包括证券、交易日、前一交易日、有效参考价、涨幅限制百分数、涨停价、收盘价和权益调整标志。依据不足时省略该日，不能补造开板次数、封单额或声明全市场覆盖。公共故障按原契约拒绝。
  - 可选 `dragon_board(day, as_of, deadline, *, stop)` 返回 `app.plugin_api.market.DragonBoard`。`members` 为指定交易日去重后的沪深名单；未公布或覆盖无法确认返回 `None`，日期错位或公共读取失败须拒绝。宿主按日缓存有效名单。`flow_stamp` 独立记录当日资金流采集依据。
  - 报价、盘口、K 线与辅助事实各自保留采集依据（接收时点、来源时点、交易日），上游无来源时点时不补造；`Stamp.source` 记录提供数据的 `plugin_id`；
  - `quote_many` / `facts_many` 批量读取时，单个成员缺失逐项返回 `Problem`，公共读取失败整体抛出 `Rejected`；`history` 根数不足时抛出 `Rejected(Problem("history_short", ...))`。
- 宿主行情服务统一负责缓存、5 秒报价新鲜度判断、总截止检查、调用方超时后的在途计数与关闭排空，以及 `cached_name`；交易日历（`trading_day`、`held_days`）固定由宿主本地 `XshgCalendar` 提供，不属于 `market` 插件能力。

## 独立插件测试与验证

宿主离线测试全部使用内存替身插件，不依赖真实插件仓库、外部网络或交易窗口。各独立插件仓库在工作台根目录使用宿主虚拟环境运行各自的协议与驱动测试，具体命令以各插件 README 为准，例如：

```powershell
.\.venv\Scripts\python.exe -m pytest -c plugins\<plugin_id>\pyproject.toml plugins\<plugin_id>\tests -q
```

```bash
./.venv/bin/python -m pytest -c "plugins/<plugin_id>/pyproject.toml" "plugins/<plugin_id>/tests" -q
```

离线检查与单元测试通过不等于完成真实外部服务或券商终端现场验收；现场验收结果另行记录。
