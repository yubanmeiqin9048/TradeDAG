# 工作台模块合同

适用于 [#116](https://github.com/yubanmeiqin9048/trading/issues/116) 的新格式。下表的实现目录是各票的独占落点（含本线仓储），**不是**要求先建空包。稳定类型在 `contracts` 相应子模块中导入；不以旧模块的同名对象代替。若须变更字段、类型、路由或事务职责，先协调生产方和全部消费方，同步修改共享定义、替身和合同测试。

| 线 | 独占实现路径 | 共享定义及消费方 |
| --- | --- | --- |
| P02 数据 | `market/` | `contracts/data.py`：`Sources.strategies/candidates`、`MarketData.quote/history/facts/trading_day/held_days`，P03/P04/P05/P06 消费。来源管理发布进度与完整快照；`ready` 才交付完整名单（允许为空），`pending` 返回截止、下次检查时间和可重试错误，终止失败抛 `Rejected`。不把证券资料作为候选入口。 |
| P03 公式 | `factors/` | `contracts/formulas.py`：`Formulas.validate_use/snapshot/dependencies/evaluate`。实现定义/预设/快照及试算；用 P04 的 `References.references(tx, formula_id)` 检查当前保存图的全部引用。试算在事务外采集依赖，再交纯计算。 |
| P04 工作流 | `scheduler/` | `contracts/workflows.py` 的 `Graph/Revision/Run/NodeResult/Member/WorkflowGate` 和 `contracts/runtime.py` 的 `WorkflowControl`。提供 `References`、`WorkflowGate` 两个独立读视图；调用 P02/P03/P05，收拢后交 P06。管理图、历史、触发防重和生命周期。 |
| P05 账本 | `portfolio/` | `contracts/ledger.py`：`AccountSnapshot/Lot/Reservation/FeeRule/Ledger`；持仓上下文用 `formulas.PositionContext`。P04 读指定单元持仓，P06 读名额、费用和占用，写预占与账本。账户证据用 `execution.TradingTerminal.account`。 |
| P06 执行 | `execution_rules/` | `contracts/execution.py`：`Intent/Batch/Plan/Order/Fill/OrderEvidence/Execution/TradingTerminal`。P04 调 `plan_batch`、`invalidate_unsent`；P06 拥有原单、对外适配、成交去重和核对，不能独立提交 P05 的变化。 |
| P07 工作台 | `web/`（含静态产物） | [管理合同](../management/workbench_api.py) 的 `OPERATIONS` 与 `openapi_contract()`；按 `operationId`、请求/响应 schema、状态码与分页字段建请求替身，不依赖后端业务实现。 |
| P08 集成 | `app/`、`management/`、`storage/` 的正式入口和维护；其余旧入口由 P08 统一退出 | [装配函数](../app/workbench.py) `assemble(uow, clock, sources, market, terminal, factory)`；[工厂及事务协议](../contracts/runtime.py)。各线 HTTP 处理器在本线独占目录的 `api.py`，P08 安装路由；表的创建函数由业务线提供，集成方在同一新库组织初始化。 |

## 输入与身份

- `contracts/common.py`：`Security(market, code)`（`SH`/`SZ`、六位字符串含前导零），`PositionKey(unit_id, security)`，结构化拒绝 `Rejected(Problem(...))`。业务 ID 为不可解析的不透明字符串；新轮/复制资源用新身份，命令重试不是新资源。客户端不以列表下标、名称、时间戳或券商代码推测本地身份。
- 追溯键：`Workflow.workflow_id → Revision.revision_id → Run(trigger_id, run_id) → NodeResult(result_id, node_id) → Intent.intent_id → Batch.batch_id → Plan.plan_id → Order.order_id → Fill.fill_id / OrderEvidence.evidence_id`。每个箭头由子资源中保存的外键或来源列表表达。`FormulaSnapshot(snapshot_id, run_id, definition, use)` 保存完整内容；`Member.outputs` 以快照身份、输出名称两层键保存数值，`rank` 为所属排序节点从 1 开始的原名次。单元持仓/批次/预占分别用 `PositionKey`、`lot_id`、`reservation_id`，均不能以证券代码代替单元归属。
- 公式引用统一使用 `FormulaUse.outputs` 保存非空且不重复的输出名；`evaluate` 和试算结果统一返回输出名到数值的映射。一次引用共享参数、输入及中间计算。`FormulaCondition.comparisons` 按输出名分别设置比较符、阈值或闭区间，名称须与所选输出完全一致；其 `combine` 只组合本条件内输出，`FilterNode.combine` 组合条件。`ScalarCondition` 对排序得分或名次使用一条比较规则。每个排序项须且只能选一个输出。
- `datetime` 均带偏移，接口 ISO 8601；日程 `time` 为北京时间。`Stamp.received_at` 是成功接收时点，`source_time=None` 不补造。时钟固定为 `contracts.common.Clock.now/monotonic`：绝对业务截止向下传递；适配器以剩余预算约束排队、实际传输与重试。盘口/实时缓存等于 5 秒仍有效，来源等待截止不含等号。传输与时钟均由外部传入，不在导入或构造时探测服务。
- 原始传输注入：gushi 以 `transport=` 接受 `httpx.BaseTransport`（测试用 `httpx.MockTransport`）；eltdx 以 `client=` 接受配置好的 SDK 客户端（测试替换其原生端点），不将 SDK 编码暴露给业务。终端从宿主 `app.terminal_api.plugin.TerminalPlugin` 接入，`ManagedSession` 统一执行管理；`open_workbench(terminal_plugins=...)` 可注入离线适配类，`terminal_directory=` 可指定发现目录。xiadan 原生窗口替身在独立插件中以 `control=` 注入。业务线测试可直接替换 `Sources/MarketData/TradingTerminal`。P02 各服务实际在途最多一项，逻辑超时不释放仍在运行的原始调用。
- `app/terminal_plugins.py` 启动时从 `terminals/<plugin_id>/__init__.py` 的 `Plugin` 类发现插件并检查接口主版本 3、独立插件版本及完整能力；有限配置类型为 text/path/integer/boolean/choice，宿主负责类型校验、默认值、保存和通用配置页面。实际插件目录由 Git 忽略，源码与版本在独立仓库维护。配置保存后重启生效，`POST /terminal/connect` 使用当前会话核验账户并继续查询未决原单，不热替换插件、不启动或登录终端。
- `execution_rules/terminal.py` 保留本库账户指纹、原单关联和内部模型转换，使用宿主 `app.terminal_api` 接口主版本 3，不依赖窗口驱动。外部 `OrderRequest` 只包含账户、日期、证券、方向、限价和数量；`TerminalCall.request_id` 为迟到回报关联用的不透明值。插件不接收业务计划、访问数据库或负责成交入账。已有账户指纹及 `ex_origin` 沿用，旧连接设置仅转换为插件配置。
- 金额元，价格元/股，订单、成交和资产数量为整股；盘口/K 线量按股保留精度。参考价百分比偏移按 0.01 元四舍五入后再校验涨跌停边界；固定价仍须本身落在合法价位。`Decimal` 对外响应为十进制字符串；公式数值为双精度，公式量由股除以 100 得手，合同中的百分数及公式持仓收益率 `5` 表示 5%；公式 `DYNAINFO(14)` 使用通达信比例口径，`0.05` 表示 5%。费率 `0.001` 表示千一。未读/未知不是零，不足证据不释放。

公式即时行情使用 `DYNAINFO(N)`，支持 `3` 有效昨收、`4` 当日实际开盘、`5` 当日最高价、`6` 当日最低价、`7` 当前最新价、`8` 当日成交量（手）、`10` 当日成交额（元）、`14` 涨幅比例、`26` 当日涨停价；编码须为固定整数或本次参数。最高/最低价与最新价、量额均按实时输入检查有效期，最低价缺失不回退至历史 K 线。与历史 K 线组合时先用 `CONST` 固定历史末值，不将即时快照广播成历史。`CAPITAL/TOTALCAPITAL` 是当前流通/总股本（手），作为本次窗口常量参与计算。`Dependencies.fact_fields` 只声明所选输出的名称或股本依赖，`FormulaInputs.facts` 固定输入并参与同轮缓存键；`MarketData.facts(financial=True)` 按需读取股本并保留独立时间戳。公式及默认参数统一内置于 `factors/samples.py`，由 `initialize_tables` 在初始化事务中写入，打开已有库不覆盖定义、预设或历史快照。

`SUM(X,N)` 累加含当前根的最近 N 个值，N 为非负整数，可用本次参数或逐根序列；N=0 时从所选历史窗口内 X 的首个有效值累计。`BARSCOUNT(X)` 返回窗口内 X 的首个有效值至当前根的周期数，首个有效值之前的计算预热返回 0；`SUM(X,0)` 可跳过首值之前的预热，两者均不跳过缺失行情或运算错误。`SUM(X,BARSCOUNT(X))` 可用于累计有效序列。累计、序列周期及有效周期计数均要求交付完整配置窗口，计数不代表上市以来的总周期数，扩大窗口会改变结果。

`BETWEEN(A,B,C)` 判断 A 是否位于 B、C 构成的闭区间，包含两端，B/C 顺序不限；返回 0/1。`LONGCROSS(A,B,N)` 在此前连续 N 根 A 严格小于当时的 B 且当前根 A 严格大于 B 时返回 1，否则为 0；N 必须为正的固定整数或本次参数，输入需覆盖前 N 根及当前根的全部计算前置窗口。缺失行情和计算失败保持不可计算，不能视为条件不成立。

这是[通达信原生写法](https://help.tdx.com.cn/gspt/docs/markdown/redword/functionlist.html)的受支持子集：缺失行情仍报告不可计算，不采用客户端 `DYNAINFO(4)` 开盘前补零或 `DYNAINFO(7)` 无现价时回退昨收的规则；`DYNAINFO(14)` 使用实际最新价相对有效昨收的变化，不另取早盘竞价匹配价。旧公式文本须将 `当前最新价`、`当日实际开盘价`、`有效昨收` 分别改为 `DYNAINFO(7)`、`DYNAINFO(4)`、`DYNAINFO(3)`，将 `当日涨跌幅` 改为 `(DYNAINFO(14)*100)` 以保持旧阈值单位和运算顺序。四个中文名称不再是内置字段，已存定义和历史快照不会自动改写。

人工凭证 `OrderEvidence.fills[].fill_id` 填原始券商成交编号，不填本地身份；`order_fills` 返回 `BookedFill.fill_id`（与账本批次相连）及 `broker_fill_id`。同库已核验账户、同原单同日的重复成交只入账一次。券商累计金额可核实时填 `cumulative_amount`（元），未知留空；不可用限价乘数量代填。

`Batch.plan_seconds` 默认 60 秒，从生成计划时起算，与该计划各意图的绝对 `deadline` 取最早；排队、确认或重试不重置期限。

`Ledger.units/positions/reservations` 的空单元筛选表示账户内全部记录。`Ledger.available_cash/available_shares` 使用传入快照及同事务内全账户活动预占，返回本次还能用于新原单的元/股，不代替单元现金、名额和批次限制。只有 `AccountSnapshot.order_freezes` 中已匹配本地原单的冻结证据才可抵扣重复占用，至多抵扣该原单剩余预占；总额或数量矛盾须拒绝。默认空元组表示没有已匹配证据，不以汇总冻结猜测原单。

## 不可计算成员与集合消费

- 筛选、排序逐成员隔离缺字段、历史/预热不足、除零及非有限结果；只有定位到成员的输入缺失/过期可隔离。网络/来源读取失败、公共日历等无成员身份的依赖失败、配置错误和整轮/输入期限仍阻断相关节点，不按错误比例猜测系统是否正常。
- `Quote.problems` 随行情快照保留字段读取失败，缓存复用不会丢失。公式仅检查所选输出依赖的字段：涨停来源读取失败使 `DYNAINFO(26)` 报告 `read_failed`，不影响只读取最新价的 `DYNAINFO(7)`；正常缺少涨停价仍按成员不可计算处理。
- 完成本次全部成员处理后统一交付。有效成员继续筛选、排序、截取和交易；不补零、不缩窗、不使用旧结果。排序仅在可计算成员中按原权重重新归一化和编号，截取不让不可计算成员占名额。
- 成员在计算中变为不可计算后，其本节点输入不再限制其余成员的有效期限；继承期限、可计算成员输入期限及排队期间的原期限继续生效，不重置计时。
- 节点 `partial` 表示已完成但含不可计算成员；`total` 是有效输出，`rejected_total` 是确定未通过，`skipped_total` 是不可计算。非空输入全部不可计算为 `not_computable` 并阻断依赖，不伪装成功空集。正常空输入及全部确定不通过仍是成功空集。
- 不可计算成员保留原 `Member.problem`，沿依赖路径传递但不生成买卖意图。并集任一分支确定包含即可保留；交集任一分支确定不包含即可排除；差集的减数未知不能视为不存在。尚不能确定归属的成员继续记录为不可计算，避免差集重新选入。独立成功分支仍可规划。
- `CONST(X)` 取本次窗口末值并作为窗口常量；无效末值仍不可计算，不回溯更早有效值。移除项目扩展 `LAST_VALUE`，已有公式须自行改为 `CONST`，不改写已保存定义、旧修订或历史快照；当前快照仍不能作为历史序列输入。
- 本节修订 #106/#107/#108/#116 中单成员失败必须整节点失败及 `LAST_VALUE` 的旧条款；来源完整性与公共失败的阻断规则保留。

## 来源发布与本轮消费

- 来源节点只选择 `strategy_id`。P02 为 `auction_alpha` 和 `auction_long` 管理北京时间 `[09:27,09:30)` 发布时段、10 秒轮询、两组首次观测和 5 秒单次请求超时；其他策略一次合法响应即可完成。发布中按证券身份累积，重复响应、已有证券更新和空响应不增加批数；不检查开盘价。
- 来源进度与完成快照保存在同一新库 `source_publications` 中，供同日同来源、策略及规则的多图和重启后新轮使用；连接和凭据仅参与摘要。已有新格式库幂等添加此表，备份恢复随 SQLite 携带记录。新来源节点不再保存等待截止和轮询字段，旧修订原文不改写。
- 有效完整快照直接交付，部分进度继续获取。发布截止后的迟到响应不并入进度；未完成的旧轮失败，不自动改做发布后读取。发布后新获取没有完整快照时重新读取，合法空名单也完成。空响应、待发布、校验或网络错误按来源间隔重试，并保留有效进度和明确原因。
- P04 按 `SourceResult.deadline/next_check_at` 等待，有效截止取来源与整轮的较早者。完成时将 `snapshot_id` 写入本轮 `Stamp.input_id`，保留原始观测时点并重新生成本轮结果、公式计算和交易批次；来源等待截止不缩短已完成下游的整轮期限。一个消费者暂停或超时不清空共享进度、不释放实际在途槽、不取消其他消费者所需结果。
- 采集由需求发起，不增加常驻采集服务；来源完整性与公式、交易就绪分别判断。详见 [P02 来源契约](https://github.com/yubanmeiqin9048/trading/issues/146)及 [#108 工作流边界](https://github.com/yubanmeiqin9048/trading/issues/108#issuecomment-7094615500)。

## 同一工作单元的边界

`storage.workbench.WorkbenchDatabase.initialize(path)` 只接受空目录；`open(path)` 验证重开，并在身份配对后原子升级本工作台版本 1 至 2；新增账户采集、归属表和资源版本触发器，不能互作初始化回退。备份验证用 `upgrade=False`，不改写源备份。`workbench.json` 的 `format/store_id` 和 `workbench.sqlite3` 的 `application_id/user_version/workbench_identity.store_id` 必须配对。`storage.workbench_backups.Backups` 负责新格式一致副本、校验与隔离恢复；正式宿主 `app.host.open_workbench` 先独占目录，再经 `ProductionFactory` 装配。不执行旧迁移，不删除部分初始化文件，不根据空库判断账户为空。

| 谁开启短事务 | 在同一 `tx` 内完成 | 必须在事务外 |
| --- | --- | --- |
| P03 定义保存 / P04 整图保存 | `uow.write()` 在读取前取得写权限；来源目录在事务外读取；存储事务仍重验回执及预期修订。前者 `References.references` + 校验 + 更新，后者检查 `expected_revision_id` + `Formulas.validate_use` + 整图新修订。冲突不写。 | 解析可预计算，但不能用事务外引用或版本检查代替事务内重验。 |
| P04 接纳触发 / 控制 | 同触发身份去重、轮次/修订和 `Formulas.snapshot` 一致固定。暂停、关授权或归档与 `Execution.invalidate_unsent(tx, ...)` 同写；不使可能已发原单失效。 | 发布等待、行情和公式队列均消耗原期限，不持写锁。 |
| P06 单账户规划 / 发送 | 串行规划；固定计划待确认不预占。实际发送前，在写事务重验 `WorkflowGate.require_submission`、期限和最新资源；同写稳定原单、`Ledger.reserve`、可能已发认知，**提交成功后**才调用 `TradingTerminal.send`。 | 行情、时段及账户证据先采集。提交结果不明先按稳定身份重开核对，不盲重试；终端超时不重发。 |
| P06 接受成交或终结证据 | 同写成交唯一身份、累计原单进度、`Ledger.apply_fill`（含累计规则费用差额、单元现金/份额、批次及预占）。重复成交不再次调用记账。仅充分证据支持时 `Ledger.release_remainder`。任一步失败整笔回滚。 | 原单查询/撤单/补充证据获取；撤单请求、过期、收盘或日终均不等于终结。 |
| P05 资产归属 | 按预览身份去重，用新取得账户事实和事务内最新资产/占用重验后一起归属。 | 预览/确认所需终端快照，不持事务等待。 |

只允许最外层以 `with uow.write() as tx:` 提交。参与方不得调用 `commit/rollback/executescript`、另开连接或把连接交到其他线程。`uow.read()` 供短的一致快照；其他线的表只能经该线接口访问。生产实现不安装测试替身。

## HTTP 合同的使用

在项目虚拟环境中执行 `python -m management.workbench_api` 可输出完整 OpenAPI 3.1 JSON，不启动 HTTP 服务、不创建目录、不连接终端。路径前缀 `/api/workbench`；表单及视图见 [`workbench_forms.py`](../management/workbench_forms.py)。`tags` 指明实现方。静态动作路径优先于同级参数路径注册（例如 `/formulas/trial`）。

- 列表 `offset` 从 0 开始、`limit` 默认 50；返回 `Page(items,total,refreshed_at)`。轮次列表最新在前；节点成员按完整已保存结果顺序分页。状态、空集及错误不由页长度推断。筛选节点 `total` 只计通过者；`rejected_total` 及 `rejected_members` 分页保存未通过成员的输出、条件与原排名，`skipped_total` 及 `skipped_members` 分页保存不可计算成员与原因；三类分页独立，不将后两类成员作为有效输出或买卖意图。
- 每个非 GET 操作带 `Idempotency-Key`。业务命令按操作和目标限定身份，重试同一键和相同内容返回原资源，不重分配/记账/发送；同键不同内容返回 409。查询型试算/校验可重算，不能产生轮次或交易。重复确认即使换键也不创建第二张原单。`PUT /formulas/{formula_id}` 创建或更新当前定义，路径身份必须与正文相符，导入文本走同一校验；无发布/升级动作。
- 200 返回操作对应资源；404 身份不存在，409 修订、状态、授权、占用等业务冲突，422 不合法字段/证据，503 读取失败或提交未知。错误正文直接是 `Problem`，不是带 `detail` 的框架默认结构。修订冲突带预期/当前身份；引用/计算错误带位置。服务端负责这些拒绝；隐藏按钮不是授权验证。
- 凭据只经专用更新/清除动作；成功和错误均不回显秘密。批量确认、费用补证、全市场候选、旧格式恢复均无入口。新维护动作只操作新格式隔离副本。正式 Windows 入口 `start-trading.cmd` 和 `main.py` 只安装上述新路由，恢复副本不切换运行目录。

## 账户共享证据与外部成交

`WorkbenchTerminal.account` 合并在途采集，保留真实采集时点，5 秒以内（含等号）、同日且资源版本一致才复用。`AccountSnapshot` 两个现金金额可以同时为空，此时有效持仓仍可用于卖出。`AccountHolding.frozen_sell_shares` 包括人工卖单冻结的成熟份额，不能计为当日买入。成交、释放、明确拒单、重连与跨日使相关旧证据失效。

宿主装配 `AccountCollection` 协调 P06 原单和 P05 归属：统一活动表按原始身份分发，本地成交先入账；人工成交、稳定分摊、去重证据和连续覆盖水位在同一写事务提交。核对成功同时重算 P05 的单元差异；回滚时阻断全部受影响证券及现金。未知无合同号原单不得猜配人工成交。重启、重连和跨日须完成实际遗漏区间及未决原单核对，缺完整历史不推进覆盖。原单及分类版本在写事务复验。详见 [归属决策](adr/0004-external-manual-trade-attribution.md)。

页面 `GET /account`、`GET /account/unassigned` 仅读保存结果，`POST /account/refresh` 主动采集；`GET /account/external-trades` 分页返回固定归属与规则计算费用。现金差额不阻断证据明确的卖出。尚未发送的已确认计划在暂时读取失败时保持 authorized，原期限内按采集节奏重试；价格、数量、确认和截止不变，可能发送后的原单只核对不重发。
