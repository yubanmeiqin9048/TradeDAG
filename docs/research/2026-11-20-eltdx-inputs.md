# eltdx 单行情源与辅助事实的数据能力矩阵

调查日期：2026-11-20。对应研究 [eltdx 单行情源与辅助事实的数据能力调查](https://github.com/yubanmeiqin9048/trading/issues/102)，决策背景为 [单行情源、公式因子与工作流工作台重构决策地图](https://github.com/yubanmeiqin9048/trading/issues/101)。本报告只供规划裁决，不制定最终数据契约。

## 结论

eltdx 3.3.5 已有当前沪深北股票清单、报价与五档、日线与分钟线、服务端复权、权息以及竞价正式撮合等入口；单行情源的主要障碍是业务事实的证明能力和历史覆盖，而非缺少所有读取入口。尤其不能用接收日期证明逐股行情日期、用非零开盘字段证明开盘已形成、用上一根收盘证明有效昨收、用指数缺日证明休市。依据见下表及固定版本源码链接。

首版范围可以围绕已验证可取得的输入继续讨论；逐股日期与新鲜度、开盘形成、历史有效昨收、完整交易日历、历史停牌与 ST、普通 A 股主档和全市场资源预算仍须明确取舍。不能将这些缺口填成默认正常、零值或其他来源的价格。

## 证据边界与版本

- **本机核验**：只读主仓库 `.venv/Lib/site-packages/eltdx` 与安装元数据，版本为 **3.3.5**；仓库固定依赖为 `eltdx==3.3.5`，本研究基线为 `5562fbef280433ac2ed6ef2ca8fe8f050bc8134a`。[项目依赖][P0]
- **上游源码事实**：通过 `gh api` 读取第一方仓库，`v3.3.5` 标签指向提交 **`af471f1adf38757f6aa0188968db8110eb23f6ad`**。本机 `api/codes.py`、`workday.py`、`api/bars.py`、`models/quote.py`、`helpers/core.py` 与该提交对应文件在归一化换行后逐字节一致；以下上游引用固定到该提交，不将主分支后续变化当作本机能力。[版本标签][S0]
- **文档事实**：本机随包的 K 线、竞价数据、最新停牌列表、本地复权系数四份文档也与该提交逐字节一致。文档中的“真实采样／实测”属于**上游记录**，不是本次实测，不保证本机服务器、全部股票或未来时段相同。
- **源码推论**：表中明确标记为“推论”的内容，是依据读取与解析逻辑得出的规划影响；未做真实行情验证。
- **未验证**：没有创建 SDK 行情客户端、连接行情主站、调用行情接口、运行真实交易或读取凭据；没有测吞吐、延迟、主站切换、盘前／盘中／收盘状态或全市场完整率。网页与 GitHub 源码读取不属于行情现场验收。

已读取本工作树 `AGENTS.md`、`GLOSSARY.md`、`docs/agents/domain.md` 与 `docs/agents/issue-tracker.md`。有效昨收、开盘价、本次交易日、持有交易日数沿用当前术语；新执行模型不在本票裁决。[术语基线][P1]

## 决策用数据能力矩阵

“已接入”仅描述上述基线，不代表新版本必须保留旧模型。下表的 SDK 能力均为静态源码／文档事实；“现场未知”不能读成“服务器一定没有”。

| 输入／范围 | SDK 3.3.5 已实现 | 项目当前接入 | 缺口、限制与供决策含义 |
| --- | --- | --- | --- |
| 当前股票清单 | `helpers.latest_stock_list(market=None)` → `codes.latest_stock_list` → 沪深北 `0x044d` 代码表，过滤 `category == "a_share"`；返回代码、名称、精度、板块及分类理由。[CodeApi][S1] | 候选来源仍为 gushi；未见 eltdx 清单接为候选来源。[现候选适配][P2] | 是**当前快照**，无历史上市／退市成员序列；服务器是否完整提供三市场未现场验证。清单只提供候选股票，不表示可交易。[清单文档][D1] |
| 沪深北普通 A 股识别 | 原生分类按前缀：沪 `600/601/603/605/688/689`；深 `000/001/002/003/004/30`；北 `92`。板块也由前缀派生。[原生分类][S2] | 现 gushi 适配还接受北交所 `43/83/87/92` 前缀。[现代码识别][P2] | SDK 分类不是交易所证券主档认证。不能直接承诺“全部普通 A 股”或历史旧代码连续性；`689` 等是否符合本项目“普通股票”范围、旧代码如何识别，须范围票裁决。指数、ETF、B 股不会通过 `a_share` 过滤；未匹配前缀为 `unknown`。[原生分类][S2] |
| 当前价格与一档 | `quotes.get_snapshots`／`0x054c` 有最新、前收、开高低、量额及一档；`QuoteSnapshot` 不带交易日期。[报价模型][S3] | `EltdxAdapter._snapshot` 已逐股校验身份，映射价格、量额；零价格转为空值。[现适配][P3] | 有字段不等于同一本次交易日、新鲜且可用于执行。前收字段的业务语义见后文，接收时间不能代替来源时间。 |
| 五档盘口与刷新 | `get_depth` → `refresh`／`0x0547`，以及订阅入口；模型有五档与 `update_time_raw`。[报价 API][S4] | 深度大于一档时另发读取；失败保留已完成快照／档位并报问题。[现适配][P3] | 快照、深度、状态是不同响应，不能默认为原子同刻；跨响应是否允许组合、最大时差需后续契约决定。 |
| 逐股交易日期与时刻 | 快照 `time_raw`、旧报价 `server_time_raw`、刷新 `update_time_raw` 均保留原值；报价模型没有日期、已解释时区或交易阶段字段。[模型][S3] [原生解析][S5] | 默认 `moments=None`；`SourceMoment` 的日期／时刻为空、`opening_formed=False`；默认装配没有生产日期解析器。[证据入口][P3] [默认模型][P4] [装配][P5] | **源码推论**：本次日期、新鲜度和开盘已形成目前不能从这些原始时刻自动得到。握手公共日期与本机北京时间均不足以单独证明停牌股／未更新股逐股日期。原值编码、跨日行为与可接受证明路径仍需现场验证。 |
| 开盘形成与竞价 | `trades.opening_match_today/history` 找正式 09:25 撮合；`helpers.auction_data` 汇总过程、正式撮合、前收与开盘涨幅。过程快照和实际成交有不同 `event_kind`。[竞价聚合][S6] [成交模型][S7] | 当前仅映射快照 `open_price`，未接正式撮合或竞价聚合，默认不赋予开盘已形成。[现适配][P3] | 非零 `open_price`、竞价拟合价格与正式撮合是不同证据；无 09:25 撮合不证明当天永不形成开盘。无撮合后首笔成交、复牌、盘前残留和不同市场的判断路径未现场验证，须另定验收。 |
| 日／分钟 K 线 | `bars.get` 支持分钟、日、周、月、季、年及自动分页；分钟默认时间戳为 bar **开始**，可 `bar_time="end"` 平移至右端点。[BarApi][S8] [周期文档][D2] | 只接 `period="day", adjust="none"`；每页 800，项目最多循环 200 次，按日期范围筛取。[现历史读取][P3] | 分钟线未接。SDK 有周期入口不等于保证任何日期的历史都可取；时间戳口径需要随数据明确，不能默认为右端点。 |
| 盘中未完成 bar | `KlineBar/KlineSeries` 无 `is_closed`、版本号或“最终值”标志；日线原始日期被解码器配成 `15:00:00+08:00`。[K 线模型][S9] [时间解码][S10] | 当前历史适配未加入独立的 bar 完成证据。[现历史读取][P3] | **源码推论**：日线显示 15:00 不是来源已经收盘的证明；分钟右端点只是平移，不证明 bar 完成。是否纳入当日／当前周期、晚到修订与最终确认条件须由公式／数据契约决定。 |
| 价格、成交量与成交额单位 | A 股 `volume_lots = volume_wire_value / 100`，`amount` 是 compact-float 解码值；报价 `total_hand`、盘口 `volume` 为手。价格使用已解码展示值，`*_raw` 不是可直接使用的量额。[K 线解析][S11] [字段文档][D2] [快照字段][D3] | 日线 `volume_lots × 100`、快照 `total_hand × 100`、盘口数量 `×100` 转股；金额直接映射。[现适配][P3] | 普通 A 股手转股应保留小数，避免先转整数丢失数量；不能将债券等其他证券的每手数量套入普通股路径。金额元口径可与 SDK 竞价 `trade_amount_yuan = price × volume × 100` 对照；不是本次真实样本核验。[成交金额模型][S7] |
| 服务端复权 | `bars.get(adjust=none/qfq/hfq/fixed_qfq/fixed_hfq, anchor_date=...)` 请求参数明确；价格由 `0x052d` 服务端返回。[复权文档][D2] | 当前只接不复权。[现历史读取][P3] | 服务端复权价格仍满足 eltdx 单行情源约束；具体默认复权、锚点及历史重算策略未裁决。不能将已复权序列与不复权报价直接混用为相同口径。 |
| 权息与本地复权 | `capital_changes`／`0x000f` 返回标签 1..15 事件；`adjustment_factors` 对标签 1 计算逐事件日 `scale + offset`，不是单一乘数。[权息文档][D4] [系数文档][D5] | 未接入权息／复权系数。[现适配][P3] | 事件资料的完整性、特殊调整和服务端结果一致性未现场核验；默认包含上市前事件会影响累计基准，文档要求重建完整序列时给 `start_date`。缺权息不能默认为没有除权。 |
| 当日有效昨收参考价 | 快照 `pre_close_price`；竞价文档明确普通日为上一日收盘、除权除息日为调整后参考价。[竞价语义][D6] | 当前映射快照 `PRECLOSE`，但默认日期未验。[现适配][P3] | 可作为 eltdx 的**候选有效昨收输入**，仍需同证券、同交易日、有效数值和日期证据；不能只凭字段名称保证现场可用。 |
| 历史有效昨收参考价 | `auction_data(date=...)` 从历史成交页 `price_base_raw_f32` 提取参考价；不是从上一根日线搬值。[竞价聚合][S6] | 现 eltdx 历史适配无历史 `PRECLOSE`；旧系统另由 BaoStock 补，不能据此推导新版本仍用该价格。[现适配][P3] [旧补充适配][P6] | 历史逐日获取可能涉及分页成交读取，覆盖、空页和成本未知。`last_close_price_milli` 仅是本页前一根收盘，首根为 `None`，绝不可替代。[解析器][S11] |
| 当前停牌 | `codes.latest_suspended` 每批 80 查旧报价 `0x053e`，以状态位 `0x20` 选停牌代码；helper 再读股票清单返回证券记录。[停牌实现][S1] [helper][S12] | 已读取单股旧报价位并反向映射 `TRADING`，无默认已验日期。[现适配][P3] | 仅当前扫描，无历史停牌日期表；实现对缺失返回记录没有逐股完整性证明，扫描结果为空不能直接认定全市场都正常。临停／复牌与状态位时效仍需现场验证。 |
| 当前／历史 ST | `latest_st` 对当前代码表名称做大写、去空格后的前缀匹配 `ST/*ST/SST/S*ST`。[ST 实现][S1] | eltdx 适配未接 ST；旧历史补充读 `isST`。[旧补充适配][P6] | 当前名称规则不是历史 ST 状态表；不能把今天名称回填历史，也不能将缺名称当非 ST。随包文档说“包含”，源码实际用 `startswith`，规划应以该版本源码为准。[ST 文档][D7] |
| 交易日历 | `workdays` 绑定客户端时取上证指数全部日线的日期集合；不绑定客户端则按周一至周五判断。[WorkdayService][S13] | 当前 eltdx 日历只生成有指数记录日期的 `True` 存在证明，不为缺日生成休市。[现日历][P3] | 无按证券所属交易所维护的完整自然日日历，也无可靠未来日期覆盖。缺指数记录可能是缺数据／未更新，不能等同休市；无绑定的星期逻辑不能当交易所日历。 |
| 股本等辅助事实 | 代码表含名称／板块／精度；`corporate.finance_batch` 提供财务基础信息，`capital_changes` 提供带日期事件。[证券模型][S14] [财务文档][D8] [权息文档][D4] | 当前 eltdx 适配只接报价、日线和状态。[现适配][P3] | 不能据“有财务／股本字段”承诺完整历史时点主档。公式兼容子集如需要股本、财务、板块等，应逐项声明资料日期、更新与缺失语义，不在本票扩展函数范围。 |

### 开盘与历史参考价的两个日期陷阱

1. `helpers.auction_data()` 的当前 `trading_date` 来自握手 `server_date_1/server_date_2` 的最大值；历史 `trading_date` 来自调用参数规范化。这个顶层日期不是每条底层报价分别携带的日期。不能把聚合对象“有日期”直接视为每个组合输入均已验日期。[聚合日期][S6] [握手日期选择][S15]
2. 历史 `price_base_raw_f32` 路径确实存在，但 SDK 也有另一种推导：`daily_price_limits` 以不复权日线的上一收盘加当日标签 1 权息事件计算 `pre_close`，标记 `pre_close_source`。这是推导路径，不能与历史主站参考价混为一谈；特殊事件、缺失事件与舍入误差是否可接受仍待裁决。[本地推导][S16]

## 批量与连接资源矩阵

下表只给可复核的机制和规划量级，不给现场吞吐承诺。`N` 为证券数，`B` 为所需 bar 数，均不是写死的全市场数量。

| 场景 | 已实现机制与边界 | 对规划的影响 |
| --- | --- | --- |
| 代码表 | 每市场最多 1600 条／页，`all()` 直到空页；三市场依次扫描。[代码 API][S1] [常量][S17] | 请求量约为三市场各自页数之和，另需终止空页。不是一个原子全市场快照；需记录采集范围和未完成部分。 |
| 快照 | `get_snapshots` 原样提交输入；`full_quotes` 和内部快照扫描选择每批 80。80 是封装批次，不能误写成该原生快照协议的硬性上限。[报价 API][S4] [完整行情 helper][S12] | 常规扫描可按约 `ceil(N/80)` 个逻辑快照批次估算，完整行情另需深度；不能假定一次请求包含所有股票。 |
| 缺记录重试 | 快照批次恢复预算为初次请求之外最多 32 次；默认 `on_missing="raise"`，可选 `skip` 并警告。[批次恢复][S18] | 请求数可能高于逻辑批次数；跳过必须保留缺失证券，不能把返回子集当全量成功。 |
| 五档／订阅 | 刷新每次最多 100 只；订阅按 100 分组，每组独占连接，默认 7 秒续期。连接池不够时激活前失败。[原生限制][S17] [订阅实现][S19] | 订阅 N 只至少需要 `ceil(N/100)` 个被占用的连接；不能把默认单连接配置理解为全市场推送能力。轮询刷新与订阅是不同资源方案。 |
| K 线 | 单次一只证券、每页最多 800；单股分页串行；批量 API 用线程对单股请求并发，worker 不超过传输池容量。默认自动分页最多 200 页，到上限仍非空会报错；原生 `start` 是 `u16`。[BarApi][S8] [原生请求][S20] | 一批 N 只、B 根至少约 `N × ceil(B/800)` 个数据页，自动取尽还可能有终止页；200×800 不是服务端历史覆盖承诺，`u16` 偏移也限制可寻址范围。 |
| 历史深度 | 上游某股票／主站样本：1m 23520 根、5m 23904 根，其他主站有不同保留窗口；样本日线 8468 根。[上游深度记录][D2] | 仅是上游样本，不是所有股票、市场、主站的保证；不可据此承诺“任意多年分钟回测”或全历史齐全。有效窗口需读取结果验证。 |
| 权息 | 默认每批 75、可调 1..200，超大响应可能只返回前缀，SDK 会补拉；批次按池 Slot 并发。[权息批量][D4] | 全市场权息不能只按一次逻辑批次估算请求数；需要预算、覆盖核对与缓存更新口径。 |
| 竞价／历史有效昨收 | 当前聚合可能组合握手、竞价序列、正式撮合和快照；历史聚合调用 `all_history`，成交每页最多 1800、默认最多 100 页；竞价序列可使用专用传输池。[聚合][S6] [成交分页][S21] [竞价传输][S22] | 历史逐日参考价不等于廉价单字段请求；不应在未知覆盖与资源消耗前承诺全市场高频重算。专用池也要计入连接总数。 |
| 默认连接与隐含读取 | 默认 1 主站×1 连接；客户端准备主机排名可能探测网络；首次报价可能为精度读取对应市场完整代码表。[连接配置][S23] [客户端][S24] [精度读取][S25] | 冷启动不只是一次报价。默认客户端构造不能当纯离线读取。本研究没有实例化；后续资源票应分开计算启动、预热、扫描、订阅和关闭成本。 |
| 项目当前资源 | 装配使用单个 `SocketTransport`；行情适配共享 `SerialResource`。等待超时后在途线程继续持锁，不立即释放实际工作。[装配][P5] [串行资源][P7] | 当前吞吐边界与 SDK 可选连接池不同。不能只改调用方并发数就认为已经提高吞吐；取消等待不表示网络工作已取消。 |

## 其他来源仅补辅助事实：能补什么、覆盖到哪里

没有调查或建议其他价格来源回退。下表只针对日历、停复牌和历史 ST 等非价格事实；是否采用及更新时间均交后续决策。

| 辅助来源 | 已核实能力／覆盖 | 本次限制与可用结论 |
| --- | --- | --- |
| 交易所公告／日历 | 已浏览上交所 2026 年全年休市公告和深交所 2026 年中秋／国庆休市通知，均明确休市与恢复开市日期，并区分周末；这是各自市场的第一方事实。[上交所公告][A1] [深交所通知][A2] | 可用于构造有依据的交易所日历；仍需指定年度、市场、补充公告及更新时间。不能据沪深同年部分日期相同就承诺北交所全部日期相同；本次未核得北交所完整官方日历，不假设覆盖。 |
| 交易所停复牌披露 | 已浏览上交所停复牌栏目及股票和可转债入口，确认存在该第一方披露入口。[上交所停复牌][A3] | 本次文本抓取只得到页面框架，未取得明细、历史保留范围、稳定机器接口或全量分页证明。只能确认调查入口，不能承诺已有可自动补齐的历史服务；深、北及盘中临停覆盖未核验。 |
| BaoStock 0.9.4 交易日历 | 本机 `baostock/metadata/stock_metadata.py:15-40` 定义 `query_trade_dates(start_date,end_date)`，返回 `calendar_date/is_trading_day`；接口没有市场参数。项目已调用并校验逐自然日 0/1。[项目日历读取][P6] [发行页][A4] | 存在显式休市字段，优于用指数缺日推断；但源码接口本身不能证明多交易所覆盖、未来年份、历史完整性或更新时效。当前项目注记为上交所共用口径，也不能自动升级成沪深北权威日历。 |
| BaoStock 历史停牌／ST | 第一方发行页展示日线字段 `tradestatus/isST`；官网搜索结果明确 `tradestatus` 为 1 正常／0 停牌，日线支持 `isST`。项目现已解析两字段，且明确拒绝未确认的北交所日线支持。[发行说明][A4] [官网字段页][A5] [项目历史解析][P6] | 可调查为**历史按日状态**补充，不是实时停牌服务。官网正文抓取受限，只拿到框架／搜索摘要；本次未核清 earliest/latest、更新时间及北交所官方承诺，不使用二手文章补证。若后续选用，应只消费日期、身份与辅助状态，不带回其价格、涨跌幅或有效昨收。 |

## 供下一步人机决策的明确边界

以下为**研究推论与待裁决项**，不是新增产品需求或已决定的数据合同：

1. **来源范围**：是否首版纳入沪深北、哪些普通股票板块／证券类型；SDK 当前前缀分类够不够，是否需要交易所主档校验；gushi 旧代码与 eltdx 当前代码不自动等同。证据：清单／分类矩阵。
2. **日期与开盘**：日期未证、时刻未解释、未形成正式开盘时，下游哪些计算／执行不可用；是否先限定历史或收盘后场景，或安排独立现场验证。不能让接收时刻偷偷承担这个证明。证据：报价、聚合日期和 bar 完成矩阵。
3. **有效昨收与复权**：是否接受历史成交页参考价的覆盖和成本；如考虑权息推导，须单独定义可接受事件、精度和缺失条件。上一根 K 收盘不作为隐式替代。服务端复权、锚点、盘中 bar 参与方式分别裁决。证据：历史参考价及权息矩阵。
4. **辅助事实**：日历、当前／历史停牌、ST 的权威来源、覆盖年份、市场、更新时间和未知状态；尤其不能用空列表宣告全部正常，或以缺 bar 宣告休市／停牌。证据：状态、日历和辅助来源矩阵。
5. **资源**：先给节点计算的股票数、周期、历史长度、运行频率，再定批次、缓存、连接池、订阅或轮询与总预算；本次没有依据承诺实时全市场扫描。证据：资源矩阵。

## 已完成的检查与剩余未知

已通过 `gh issue view` 读取 [eltdx 单行情源与辅助事实的数据能力调查](https://github.com/yubanmeiqin9048/trading/issues/102) 与 [单行情源、公式因子与工作流工作台重构决策地图](https://github.com/yubanmeiqin9048/trading/issues/101)，通过 `gh api` 核实上游固定标签与源码，完成 5 个源码文件、4 份文档的本机／上游内容比对；阅读项目实际装配、行情与候选适配，核对报告中的调用入口与证据区别。未依赖既有调查结论替代引用。

剩余未知集中为：三市场完整率与证券类型主档、逐股时刻编码及跨日／停牌行为、正式开盘证据在无竞价成交时的覆盖、当日／分钟 bar 的最终确认、历史成交参考价保留窗口及除权特殊情况、各辅助事实的实际时效／覆盖，以及指定运行负载下的吞吐与资源消耗。本次只做文档研究，未运行产品测试或行情测试；这些未知均未被写成通过。

本分支只新增本报告。票据 resolution、关闭与地图追加由主代理统一完成；本研究不编辑票据、地图、GLOSSARY 或产品代码。

## 固定版本与第一方引用

以下链接对应已读取的源码／文档；本机 SDK 路径均相对于 `C:/Users/zhang/Downloads/trading/.venv/Lib/site-packages/`。报告中的本机代码引用是安装包事实，不代表在线服务承诺。

[S0]: https://github.com/electkismet/eltdx/tree/v3.3.5
[S1]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/codes.py#L12-L139
[S2]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/commands/security.rs#L253-L348
[S3]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/models/quote.py
[S4]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/quotes.py
[S5]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/commands/quotes.rs#L550-L608
[S6]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/helpers/core.py#L842-L907
[S7]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/models/trade.py#L9-L118
[S8]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/bars.py
[S9]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/models/kline.py
[S10]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/unit.rs#L603-L640
[S11]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/commands/klines.rs#L161-L235
[S12]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/helpers/core.py#L375-L401
[S13]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/workday.py
[S14]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/models/security.py
[S15]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/helpers/core.py#L963-L975
[S16]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/helpers/core.py#L1220-L1268
[S17]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/limits.rs#L10-L21
[S18]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/_batch.py
[S19]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/subscription.py
[S20]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/commands/klines.rs#L19-L93
[S21]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/trades.py
[S22]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/auctions.py
[S23]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/transport/_config.py#L7-L15
[S24]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/client.py#L262-L277
[S25]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/client.py#L362-L413
[D1]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/helpers/最新股票列表.md
[D2]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-K线周期线.md
[D3]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-批量快照.md
[D4]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-股本变迁GBBQ.md
[D5]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-本地复权系数.md
[D6]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/helpers/竞价数据.md
[D7]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/helpers/最新ST列表.md
[D8]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-财务基础信息.md
[P0]: https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/pyproject.toml#L9-L20
[P1]: https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/GLOSSARY.md
[P2]: https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/pools/adapters/pool_source.py#L75-L98
[P3]: https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/market/adapters/eltdx.py
[P4]: https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/market/adapters/base.py#L71-L89
[P5]: https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/app/assembly.py#L105-L132
[P6]: https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/market/adapters/baostock.py#L198-L297
[P7]: https://github.com/yubanmeiqin9048/trading/blob/5562fbef280433ac2ed6ef2ca8fe8f050bc8134a/market/adapters/resource.py
[A1]: https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml
[A2]: https://www.szse.cn/disclosure/notice/general/t20260917_622911.html
[A3]: https://www.sse.com.cn/disclosure/dealinstruc/suspension/stock/
[A4]: https://pypi.org/project/baostock/0.9.4/
[A5]: https://www.baostock.com/mainContent?file=stockKData.md
