# eltdx 与 BaoStock 的统一行情字段研究

研究日期：2026-11-15。对应 [研究票 #33](https://github.com/yubanmeiqin9048/trading/issues/33)，归属 [地图 #29](https://github.com/yubanmeiqin9048/trading/issues/29)。本票只提供事实依据；用户已确定直接使用 eltdx、BaoStock 补不足，选股来源保持独立。跨源补充触发条件、字段冲突取舍、失败时交易行为由后续接口决策票确定。

## 结论与证据等级

eltdx 3.3.5 已有沪深北代码、实时价量、一档及五档盘口、当前停牌、未复权和复权 K 线、原始权息、本地复权系数、本地涨跌停计算，以及有限于历史成交明细可用性的历史有效昨收参考价入口。不能把它描述成“只有实时价格”。其主要合同风险是：快照没有逐证券源日期，五档 helper 可成功降级为一档，历史 K 线的上一收盘字段不是有效昨收，日历依赖已返回指数日线，本地涨跌停的输入缺失可能被隐藏。[E1][E2][E3][E4][E5][E6]

BaoStock 有明确文档语义的补充项为不复权日线 `preclose`、历史 `tradestatus` / `isST`、日历的显式自然日记录，以及自身算法的历史复权因子；不能补实时盘口、源日内时刻、当前停牌确认或普通股票原生涨跌停价。沪深文档不能外推为北交所保证。[B1][B2][B3]

下文使用：**D**＝官方文档声明；**S**＝固定正式版源码证据；**V**＝本次离线检查已执行；**U**＝尚未进行真实行情服务实测。D/S 证明接口存在及程序如何处理，不证明服务器实际覆盖、及时性或交易所规则完备。

## 固定版本与来源

| 来源 | 本次固定对象 | 可复核位置 |
| --- | --- | --- |
| eltdx | PyPI 3.3.5；GitHub v3.3.5，发布于 2026-11-06，非预发布；annotated tag 解引用至 `af471f1adf38757f6aa0188968db8110eb23f6ad` | [版本元数据](https://pypi.org/pypi/eltdx/3.3.5/json)、[正式 release](https://github.com/electkismet/eltdx/releases/tag/v3.3.5)、[固定 commit](https://github.com/electkismet/eltdx/tree/af471f1adf38757f6aa0188968db8110eb23f6ad) |
| eltdx 源码包 | `eltdx-3.3.5.tar.gz`，SHA256 `e3abc37d22326fd65a212016d6fa279b38969bc1361cf3b4407db0a609dd1a74` | [固定源码包][E0] |
| eltdx Windows wheel | `eltdx-3.3.5-cp310-abi3-win_amd64.whl`，SHA256 `78e73a22fd6a369e2945f42406687e2b7a43b0bb651f039d79b5193554fe3d57` | [固定 wheel][E12] |
| BaoStock | PyPI 0.9.4（项目亦固定此版），源码包 SHA256 `54dd26ec53100da02dcd47a21fc487ed5b2e12a4124af7961143d8ca0bc682e9` | [版本元数据](https://pypi.org/pypi/baostock/0.9.4/json)、[固定源码包][B0] |
| BaoStock 文档 | 2026-11-15 官方站实际加载的 `pythonAPI.md`、`stockKData.md`、`home.md` | [API][B1]、[历史行情][B2]、[平台说明][B3]；官方站无可验证的文档版本标签，不能声称这些网页固定于 SDK 发布日 |

所有 eltdx 源码及其随包文档链接均固定到 commit，避免混入 main 的未来修改。源码包中 `helpers/core.py`、`workday.py`、Rust `commands/klines.rs` 已逐字节核对与该 commit 相同。两个源码包和 Windows wheel 均已按 PyPI 元数据校验 SHA256（V）。

BaoStock 网页是前端应用壳，直接 GET 页面不是正文；本次按站内加载方式向 `/helpdocs/api/markdown/<文件名>` POST `{}` 读取公开文档。正文 UTF-8 原始字节 SHA256：`pythonAPI.md`＝`97319e66902b87a32f45716a8d01145d826c3415243323abab6f9a7322dee1a2`；`stockKData.md`＝`2cdd9a72c54b18e5c7152ddce008d4e0af3e9cba53a5cd69577fc7c3e759ffd0`；`home.md`＝`650853bc35ac9d3a4f51a3944b2a57bbce5262a8cb520b178879d5f463d275f5`。这些摘要标识本次读取内容，不能替代官方历史归档。SDK 源码引用 `[B0]:包内相对路径` 时均指上述固定源码包。

## 实时字段与方法映射

| 统一字段含义 | eltdx 3.3.5 方法、原字段 | 已有证据与边界 | BaoStock 补充能力 |
| --- | --- | --- | --- |
| 证券身份 | `codes.latest_stock_list(market=None)`；`SecurityCode`；快照 `exchange/market_id/code/full_code` | D/S：`sh/sz/bj`，`market_id=1/0/2`，六位代码保留前导零，`full_code` 如 `sz000001`；无前缀输入会推断市场，合同应保留明确身份。[E1][E7] | D：`sh.600000`、`sz.000001`；需转换点号。`query_stock_basic` 的 status 是上市状态，不是停牌状态；北交所支持未获文档保证。[B1] |
| 最新、有效昨收、今开、日高低 | `quotes.get_snapshots(codes)`，`last_price/pre_close_price/open_price/high_price/low_price` | D/S：0x054c 当前行情。`pre_close_price` 文档说明为当日涨跌幅参考价，除权日可不同于上一根未复权收盘。[E1][E8] | 历史日线的 `close/preclose/open/high/low`，不能充当盘中快照。[B2] |
| 涨跌额、涨跌幅 | `QuoteSnapshot.change/change_pct` | S：本地 `last-preclose`、`change/preclose*100`；分母 0 时 `change_pct=None`，单位百分数，非小数比率。[E1] | 日线 `pctChg`，相同百分数口径但不同数据时点。[B2] |
| 成交量额、现手 | `total_hand/current_hand/amount/open_amount_yuan` | D/S：手、手、元、元；盘口 `QuoteLevel.volume` 亦为手，A 股普通股票换股数需乘 100。不可把 compact-float `amount_raw` 当元，或把 `volume_raw` 当股数。[E1][E2] | 日线 `volume` 直接为股，`amount` 为元；历史日累计，不是现手。[B2] |
| 盘口 | `get_snapshots` 一档；`quotes.get_depth` / `refresh` 返回 `QuoteRefreshPage.records`；`helpers.full_quotes` 合并 | D/S：0x054c＋0x0547；`full_quotes` 按 80 只拆批，仅两侧都至少 5 档才合并。捕获深度请求全部普通异常或无匹配记录时原样返回一档，方法名及调用成功均不保证五档完整。[E2][E3] | 没有官方五档补充合同。[B1][B2] |
| 旧五档和当前停牌 | `quotes.legacy(codes)` → `LegacyQuote`；`codes.latest_suspended` / `helpers.latest_suspended` | D/S：0x053e `trading_status_raw & 0x20`；codes helper 返回代码，helpers 版本返回证券行。是当前状态扫描，无历史日期参数。空结果不能独自证明每只证券均已取得正常状态；源码允许空响应并跳过。[E7][E9] | 日线 `tradestatus`（1 正常、0 停牌），闭市后历史资料，不替代盘中状态。[B1][B2] |
| 源日期 | 快照模型无日期；`session.handshake()` 有 `server_datetime/server_date_1/server_date_2`，`heartbeat()` 有 `server_date` | S：会话/主站日期是另一响应，且可为 None。不能声称是逐证券快照的原生日期；停牌旧快照、跨午夜、不同连接/主站的对齐仍 U。[E1][E10] | 日线 `date` 是原生行情日期，但不能为 eltdx 当前快照背书。[B2] |
| 源日内时刻 | 快照 `time_raw`；legacy `server_time_raw`；0x0547 `update_time_raw` | D/S：前两者只保留原始整数，未提供统一解码器。0x0547 文档明确为服务端日内时间/续期游标，如 `102851`；次日可回落，不能当 Unix 时间戳。其格式、时区、停牌陈旧值仍需实测。[E1][E9][E11] | 日线无 time；分钟历史 `time=YYYYMMDDHHMMSSsss` 是区间行情时间，不是实时快照时间。[B2] |
| 原生涨跌停价 | `limits.special(start_index)` / `scan_special(max_rows=10000)` → `SpecialLimitRecord.limit_up_price/limit_down_price` | D/S：0x0452 特殊品种表，普通股票不一定在表；无逐行源日期，扫描到 max_rows 可停止，不能据“未出现”推断无价格限制。[E13] | 日线字段表没有原生涨跌停价。[B2] |
| 计算涨跌停价 | `helpers.daily_price_limits(codes, trade_date=...)` | D/S：指定 T 日的本地计算，详见下节；不能标成主站原生返回。[E3][E4] | 可提供历史 preclose/isST 作资料补充，不能直接补出完整交易所价格限制规则。[B2] |

`full_quotes` 的合并只替换盘口及开盘金额，价格、量额、`time_raw` 仍来自基础快照，不保留深度的 `update_time_raw`；所以返回的五档与价格不是已证明同一时刻的原子快照（S）。两侧五档存在也不代表每档一定有非零挂单；零价零量、封板单边无单应保留区别，不能以补零伪造完整盘口。[E3]

## 日线、有效昨收、权息与价格限制

### 不复权日线与历史参考价

| 能力 | 精确入口和字段 | 语义及缺口 |
| --- | --- | --- |
| eltdx 未复权日线 | `bars.get(code, period="day", adjust="none", all_pages=True)` → `KlineSeries.bars`；`time/open/high/low/close/volume_lots/amount` | D/S：每页最多 800；默认只一页。all_pages 只在空页结束，短页继续，默认 max_pages=200，超过抛 RuntimeError；主站可用最早日期不是保证的全市场上市日。[E5] |
| eltdx `last_close_price_milli` | `KlineBar` 的可空字段 | S：Rust 解码器使用**本响应页上一条 close**，第一页首条为 None；它是价格差分累加器上下文，非服务端逐日有效昨收。跨页拼接后该特征仍存在。绝不能拿它冒充除权日 preclose。[E6] |
| eltdx 历史原生参考价入口 | `trades.history(code,T)` / `all_history(code,T)` → `TradePage.price_base_raw_f32`；`helpers.auction_data(code,date=T,include_series=False,include_snapshot=False,include_quote=True)` → `pre_close_price` | D/S：0x0fc6 历史成交页的价格基准；auction helper 将非零基准 round 到 3 位，零或缺失转 None。官方竞价文档明确它为历史有效前收盘参考价。为取一个参考价，当前 helper 仍调用 all_history 全量翻页。主站历史明细留存、停牌日/远历史/除权样本完整性 U，不能声称没有此能力，也不能承诺它覆盖完整日线区间。[E8][E14][E3] |
| BaoStock 未复权日线 | `query_history_k_data_plus(code,fields,start_date,end_date,frequency="d",adjustflag="3")` | D/S：显式传起止日期及 fields。推荐研究字段集合为 `date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus,pctChg,isST`。原值多为字符串，空串保留为缺失；正常错误码也可能零行。[B1][B2] |
| BaoStock 历史有效昨收 | 上行的 `preclose` | D：除权日为交易所计算公布的参考价，首发日为发行价；不是上一根实际 close。与日线 date 同行，符合本项目“有效昨收参考价”概念。该服务实际精度、特殊证券和日期覆盖 U。[B2] |
| BaoStock 历史停牌 | 同行 `tradestatus` | D：日线含停牌证券，停牌 OHLC 为前一交易日收盘价、volume/amount=0、turn 为空；价格未变化/成交量为零不能自行替代状态字段。[B2] |

eltdx 日线 `volume_lots` 为手；Rust 对普通股票将解码后的 `volume_wire_value / 100`，所以可能有小数手，转股数不可先截断。金额 `amount` 为元；raw 字段是编码值。`KlineBar.time` 日线展示为 `15:00+08:00`，这是日线日期标签，不能当最后成交精确时刻。分钟周期默认开始时刻、`bar_time="end"` 可移到右端点；本研究不把该规则外推为 BaoStock 分钟对齐合同。[E5][E6]

### 权息及复权算法

eltdx `corporate.capital_changes(code_or_codes)` 是 0x000f 原始权息；批量默认 75（允许 1..200），分块并发；返回前缀不符或非空请求零块会报错，并不静默跳过缺块。标签 1 的 `c1_value/c2_value/c3_value/c4_value` 为每十股现金 D、配股价 P、每十股送转 S、每十股配股 R。`corporate.adjustment_factors(code, anchor_date=None, start_date=None)` 在本地复合得到 `qfq_scale/qfq_offset/hfq_scale/hfq_offset`，并非单纯乘法因子。公式为 `m=(10+S+R)/10`，`c=(D-R*P)/10`，单次前复权 `(raw-c)/m`。须保留 offset、事件日期及锚定边界；不传 start_date 可能计入上市前事件。直接 `bars.get(adjust="qfq"/"hfq")` 是服务端复权 K 线，不能宣称与本地仿射结果完全相同。[E15][E16]

BaoStock `query_adjust_factor(code,start_date,end_date)` 返回 `code/dividOperateDate/foreAdjustFactor/backAdjustFactor/adjustFactor`，按除权事件日而非逐日；`query_dividend_data(code,year,yearType="report"/"operate")` 返回登记、除权、派息日期及每股税前现金、送股、转增等。官方明确采用涨跌幅复权法，与通达信算法不同；不能将该乘法因子直接替换 eltdx 的 scale+offset，也不能把分红预案当已生效事件。BaoStock 的空因子集可能确实无事件；默认起日 2015-01-01 会漏掉更早事件。跨源计算结果一致性 U。[B1][B2][B0]（包内 `baostock/security/history.py`）

### eltdx 每日涨跌停 helper 的实际执行语义

1. 必填 `trade_date`，调用 `workdays.is_workday(T)` 校验；加载证券表、财务 IPO 日期、最近 800 根未复权日 K，取严格早于 T 的最近 bar；不自动往更早历史翻页。停牌可向前找最近有 bar 日，不会用实时快照兜底。[E3]
2. 如有 T 日标签 1 权息，按服务器顺序将上述 close 换算参考价；输出 `pre_close_trade_date/pre_close_source`（`kline_unadjusted` 或加 `+capital_changes`）。无 close → `missing_pre_close`；事件值无效亦可令参考价缺失。[E3]
3. 3.3.5 当前规则函数为主板 10%、创业板/科创板 20%、北交所 30%；主板 ST 标签也是 10%。IPO 前五个已加载交易日统一标 `no_price_limit`；限价以 `round(preclose*(1±ratio/100)+1e-9,2)` 计算。[E3][E4]
4. **隐藏不完整性**：财务请求异常被忽略且结果缓存，缺 IPO 日期默认为不在新股阶段；权息请求异常转换空事件 map，随后仍可得到 `kline_unadjusted` 和 `normal`。这些结果不能证明“当天确无权息”或“规则输入齐备”。K 线请求异常则映射为缺参考价，而不是向上传原异常。[E3]
5. 源码规则函数不按 trade_date 回放历史规则、IPO 前五日逻辑也未按市场分开。文档提到 2026-07-06 起主板 ST 10%，但 ratio 函数没有该日期分支。故“指定历史 T 日可调用”不等于“所有历史/上市/特殊交易日规则已验证”；本票不认定其规则为交易所权威，也不自行修正产品规则。[E3][E4]

BaoStock 能补历史参考价、isST 和日状态，不能消除上述价格限制规则完备性边界。是否采用某个参考价、是否交叉核对、遇到无法确认时何种业务处理，仍留给 #34 等决策票。

## 交易日历与“本次交易日”

| 入口 | 实际来源与覆盖 | 当前日期判断边界 |
| --- | --- | --- |
| `client.workdays.refresh()` | S：`bars.get("sh000001",period="day",kind="index",all_pages=True)`，取去重日线日期；缓存 `_days/_day_set`，非交易所发布的未来安排。[E17] | `is_workday(T)` 是集合成员判断；未来、早于留存起点、当日尚无日线、缓存未刷新都可能 False。API 不区分“休市”和“覆盖外”，next 到边界返回 None。不能用 False 无条件确认自然日休市。 |
| `WorkdayService(client=None)` | S：退为周一至周五。[E17] | 不处理节假日，不满足证券所属交易所日历合同。已绑定 client 被回收抛 ReferenceError，不悄悄降级。 |
| `bs.query_trade_dates(start_date=T,end_date=T)` 或明确范围 | D/S：`calendar_date/is_trading_day`，0 休市、1 交易；每个自然日含周末节假日；官方声明上交所 1990 至当年，超范围无记录。[B1][B0]（包内 `baostock/metadata/stock_metadata.py`） | 可补覆盖内显式日历记录；同年当前日理论在声明范围，但真实当前年发布完整度 U。空行不是 0，不能保证下一年、深交所/北交所独立日历。接口没有 market 参数。 |

本项目“本次交易日”必须仍以**当前北京时间自然日期**验证；`previous_workday()` 得到的最近历史日期或主站握手日期不自动替代今天。适配时需记录已查询区间、实际覆盖和日历归属，这由上述数据边界推导，并非本票决定所有交易所共用哪套日历。持有交易日数按市场日历计数，不能用个股实际成交 bar 数代替，停牌不停止计数。[E17][B1]

BaoStock 平台说明：股票日/周/月从 1990-12-19 至今，分钟范围写作“近 5 年：2020-01-03 至今”（文字有滚动/固定起日歧义，不能当逐证券保证）；日 K 17:30、因子 18:00、分钟 K 20:00 入库。`query_all_stock(day=T)` 同日 K 更新，当天未更新可 `error_code="0"` 且空集。日线文档的 end_date 默认“最近交易日”与 0.9.4 源码默认本机自然日不同，应显式传参，不能靠默认值保证数据截至日。[B1][B2][B3][B0]（包内 `baostock/security/history.py`）

## 异常、成功空值与资源生命周期

| 范围 | 已证据行为（D/S） | 对统一字段合同的含义 |
| --- | --- | --- |
| eltdx 传输 | `ResponseTimeoutError/ConnectionClosedError/PoolBusyError/PushOverflowError/TransportCloseTimeoutError/ProtocolError`；原生错误映射到公共异常。架构声明单次请求统一绝对 deadline，覆盖队列/连接/握手/发送/响应，最多一次安全重试；首次自定义 hostname DNS 为公开 timeout 之外的例外。[E18][E19] | SDK 内部重试不等于 BaoStock 跨源补充；push 溢出会丢旧帧并在下次读取报一次错，不可把订阅回调当无损数据流。 |
| 快照批量 | `get_snapshots(...,on_missing="raise")` 默认 `MissingCodesError`；`skip` 返回部分并发 `MissingCodesWarning`。有界二分恢复最多追加 32 次；垃圾单条仍 ProtocolError。full_quotes 不暴露 skip 参数。[E20][E3] | 缺代码不是退市；按 full_code 对齐，成功列表长度不应假定等于输入。 |
| 五档/状态/参考价 | 上述深度吞错、一档成功、状态扫描空响应、参考价 None、权息/财务吞错、价格限制 normal 均有源码路径。[E3][E7] | 错误、无记录、字段缺失、陈旧和真实零值不能合并成同一种成功值。 |
| BaoStock 查询/遍历 | 0.9.4 返回 `ResultData`，先查 error_code，再 next/get_row_data；参数日期无效的部分路径直接 None。空数据可成功；`next()` 在翻页收到 None/空文本时返回 False，未必改写此前成功码；遍历后仍需检查状态/覆盖。`get_data()` 使用已被新 pandas 移除的 `DataFrame.append` 合并后续页。[B0]（包内 `baostock/security/history.py`）[B0]（包内 `baostock/data/resultset.py`） | 不可把“循环结束”自动解释为所有页已完整读完；0.9.4 的分页 DataFrame 路径有现代 pandas 兼容风险，逐行迭代是现成替代入口，具体适配方案不在此实现。 |
| BaoStock 网络 | SDK `socketutil` 用全局 context socket；直接 socket.connect，未设置 timeout，send（非 sendall），recv 等压缩终止符、zlib 解压；异常打印并隐式 None，EOF 没有独立退出分支。[B0]（包内 `baostock/util/socketutil.py`） | 官方 SDK 没有本票所需的有界耗时保证；网络故障不总表现为清晰异常，不能据有错误码就承诺超时或分页完整性。 |
| eltdx 生命周期 | `with TdxClient(...)` 进入 connect、退出 close；构造默认可探测主机，首次业务请求也可懒启连接。close 关闭基础 transport、money_flow、auction 专用资源；原生 engine 有后台线程/runtime，关闭硬门 1 秒，无法证明清理完成会抛 CloseTimeout，不能再正常 reopen。[E18][E21] | 即使只读行情也需明确关闭；不要把构造当纯离线动作或靠 GC 回收工作线程。本次离线检查没有构造真实网络 transport。订阅断线需调用方重建，on_error 只接错误。[E11] |
| BaoStock 生命周期 | `login()` 设置全局 user_id/socket，`logout()` 发退出消息；正常路径关闭 socket，但响应为空的早退路径不关闭。没有每个实例隔离的会话或上下文管理器。[B0]（包内 `baostock/login/loginout.py`） | 请求、分页、退出共享同一 socket；不能推断可无锁并发多会话；异常路径释放及有界关闭仍需适配与验证。 |

## Python 与 Windows x64 验证

项目 requires-python 为 >=3.12。eltdx 元数据 requires-python >=3.10，正式 `cp310-abi3-win_amd64` wheel 覆盖 Windows x64 CPython 3.10+ ABI，发布文档明确列到 3.14；没有纯 Python 7709 fallback，缺匹配 wheel 时需 Rust 工具链构建。ABI 不符立即 ImportError。不能把 >=3.12 等同所有未来解释器、PyPy、free-threaded build 均已验证。[E12][E18][E22]

本次在项目 `.venv` 的 **CPython 3.14.10 / AMD64**，将已校验 wheel 解压到忽略的研究临时目录，再仅临时添加 sys.path：`import eltdx` 及 `load_native()` ABI 校验通过（V），没有安装/改动项目依赖。使用该 wheel 执行同版源码包中 `tests/test_client.py` 与 `tests/test_a_share_helpers.py`，筛选 `full_quotes or workday_service or daily_price_limit`：**5 passed，128 deselected**；覆盖五档合并、日历两种来源、当日权息换算。它们使用内存/fake transport，不访问行情服务器；未将上游未运行的测试写作通过。

BaoStock 0.9.4 提供 `py3-none-any` wheel、依赖 pandas>=0.18.0、无 requires-python 声明和原生扩展。这只能证明分发形态，不能保证现代 pandas/Python 所有路径兼容；上述 append 是具体源码边界。本次未登录 BaoStock、未请求实际行情，更没有连接交易终端或委托。

仅文档交付不运行产品 ruff、ty、pytest；这些检查也未被声称通过。文档单独提交，产品代码、GLOSSARY 与用户 frontend 改动均不纳入提交。

## 待实测清单与后续决策边界

| 待实测项（全部 U） | 需要验证的可观察结果 |
| --- | --- |
| 源日期/时刻 | 开盘前、交易中、停牌、收盘、休市和跨日，逐证券 raw 时刻如何变化；握手/心跳日期能否与本批快照对应；0x054c 原始值是否可可靠解码，及跨连接一致性。 |
| 五档 | 两侧实际长度、零档、深度超时/空响应、逐证券缺失、0x054c 与 0x0547 采样先后；保留深度更新时间的可行性。 |
| 参考价/历史 | 除息、送配、配股、长期停牌恢复、首次上市样本；0x0fc6 最早可用日期、空页基准；BaoStock preclose 的日期和精度、与当日原生快照比对。 |
| 日历 | 当前日盘前/盘后指数日线覆盖、refresh 后覆盖、当年节假日显式记录、跨年新日历；沪深北归属不能凭相关性推定。 |
| 限价 | 历史 ST 规则变更、新股不同市场、特殊限制表空缺、财务/权息吞错后的 normal、舍入边界。 |
| 运行资源 | Windows 上启动/关闭/取消/超时、推送溢出、断线重建、主站 failover；BaoStock EOF/压缩损坏/分页中断/登出早退及现代 pandas 路径。 |

这些项目是实现验收边界，不是本研究的阻塞事项，也不是已决定的补充政策。#34 可据此明确统一输出中如何表达来源、原生或派生、源日期与本地采集时间、覆盖区间、盘口完整性、缺失和错误；本票不替它决定接口形状、跨源合并优先级、缓存时效或交易准入。选股来源没有被任何行情方法替换。

## 来源索引

[E0]: https://files.pythonhosted.org/packages/64/df/95a2386d40520894ba4dcad381ff79abadd0b11fc79c5cca9204eb62ea5e/eltdx-3.3.5.tar.gz
[E1]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/models/quote.py
[E2]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-批量快照.md
[E3]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/helpers/core.py
[E4]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/helpers/每日涨跌停价.md
[E5]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/bars.py
[E6]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/commands/klines.rs
[E7]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/codes.py
[E8]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/helpers/竞价数据.md
[E9]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-旧版批量行情.md
[E10]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/models/session.py
[E11]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-增量刷新推送队列.md
[E12]: https://files.pythonhosted.org/packages/67/fc/5becadd33a7df7df184fc4c877a7a8001added0074941549052fe38e19fc/eltdx-3.3.5-cp310-abi3-win_amd64.whl
[E13]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-特殊品种涨跌停限制.md
[E14]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/trades.py
[E15]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/corporate.py
[E16]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-本地复权系数.md
[E17]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/workday.py
[E18]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/ARCHITECTURE.md
[E19]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/transport/native.py
[E20]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/_batch.py
[E21]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/client.py
[E22]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/pyproject.toml
[B0]: https://files.pythonhosted.org/packages/66/61/8ad575eb83d4b22852a922e669bc13c9723675343e885b0040ab11a6a321/baostock-0.9.4.tar.gz
[B1]: https://www.baostock.com/mainContent?file=pythonAPI.md
[B2]: https://www.baostock.com/mainContent?file=stockKData.md
[B3]: https://www.baostock.com/mainContent?file=home.md
