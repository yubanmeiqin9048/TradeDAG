# 移除 BaoStock 后的最小辅助事实来源调查

调查日期：2026-11-20。供[单行情源的数据有效性与辅助事实契约][decision]裁决，对应研究[移除 BaoStock 后的最小辅助事实来源调查][issue]。范围为沪深 A 股普通股票（含科创板、创业板）；价格、盘口、K 线、复权和有效昨收参考价仅来自 eltdx。本文仅核对公开规则、公告、接口文档和源码，未接入行情主站、生产数据接口或交易账户。

## 结论摘要

最简可用组合是：**eltdx 3.3.5 继续承担全部价格类数据，并提供当前代码表、当前停牌信号、当前名称派生 ST 和财务 `ipo_date`；沪深交易所年度休市公告承担日历派生；交易所风险警示板及停复牌公告承担当前状态的官方辅助核对。** 这套组合能支持当前筛选所需的基础辅助事实，但不能承诺全市场历史逐日停复牌/ST 状态、未来年度日历已发布前的覆盖，或把交易所公开网页当成稳定机器 API。

历史状态没有在 eltdx 或沪深交易所公开入口中核实到低成本、全市场、逐股逐日接口，首版可明确不支持。若未来确需批量历史状态，最小聚合候选是 Tushare Pro 的 `suspend_d` 与 `stock_st`，但它是聚合服务，不应当被描述成交易所直供，也不能在本调查中证明其完整率。

## 能力矩阵

| 事实 | 来源和已核实能力 | 覆盖、刷新、完整率和未知 |
| --- | --- | --- |
| 交易日历 | 上交所 [2025 年][sh25]、[2026 年][sh26]休市安排；深交所 [2025 年][sz25]、[2026 年][sz26]休市安排。eltdx `WorkdayService` 绑定客户端时取 `sh000001` 日 K 线日期集合，不绑定时只按周一至周五判断。[eltdx 日历源码][el-calendar] | 年度公告覆盖所列年度的节假日和恢复开市日期，通常在前一年 12 月发布；2027 年公告尚未核实。年度公告可能被临时通知修订，2020 年疫情期间已有延长休市公告。[sh-extra] 沪深同日安排不能替代各自公告。eltdx 日历是已有指数记录集合，缺记录不能解释成休市，也不提供可靠未来日期。完整率无法由接口说明证明。 |
| 当前停牌 | eltdx `codes.latest_suspended(market)` 扫描当前代码表，读取旧报价 `0x053e`，以 `trading_status_raw & 0x20` 返回停牌代码。[eltdx 代码源码][el-codes] 上交所[股票和可转债停复牌入口][sh-suspend]、深交所[停复牌入口][sz-suspend]发布官方事件公告；上交所规则明确停牌、复牌应公告。[sh-rules-halt] | eltdx 是请求时的当前状态信号，未核到服务端更新时间承诺；接口对空结果、缺回包和临时停牌的完整覆盖未知。交易所网页是官方公告入口，事件以公告中的证券、日期和时刻为准，但网页检索和历史保留的完整性、机器接口和延迟未知。 |
| 当前 ST | eltdx `latest_st` 从当前代码表简称匹配 `ST`、`*ST`、`SST`、`S*ST` 前缀。[eltdx 代码源码][el-codes] 上交所[风险警示板][sh-risk]、深交所[风险警示板][sz-risk]说明风险警示股票和退市整理股票是不同概念；深交所规则还明确风险警示简称冠以 `ST`。[sz-risk-guide] | 名称派生可作为当前筛选信号；接口没有历史日期参数、简称生效时间或明确刷新 SLA。风险警示板整体不能直接等同 ST。公告可出现停牌一天后次日实施/撤销，例如沪市 688053 公告。[sh-event] 当前名称不能回填历史，空名称不能证明非 ST。 |
| 历史停复牌/ST | eltdx 当前接口没有日期参数；交易所公开入口是停复牌及风险警示公告，能证明特定证券的正向事件，例如深交所撤销 ST 并安排停复牌公告。[sz-event] | 未核到官方公开的全市场逐股逐日状态矩阵、统一历史 API、最早可回查日或完整率证明。首版明确不支持历史状态回放；查不到公告、缺 bar 或空名单均不作正常状态推断。 |
| 证券主档 | eltdx 代码表有证券代码、名称、市场和 `category`，分类器将沪市 `600/601/603/605/688/689` 归为 A 股；`finance_batch` 有 `ipo_date` 与 `updated_date`。[eltdx 分类源码][el-class] [财务模型][el-finance] 上交所[股票与存托凭证目录][sh-master]、深交所[股票列表][sz-master]是官方当前目录；上市公告确认证券代码、板块和上市交易日。[sh-ipo] [sz-ipo] | 能提供当前代码表和上市日期候选，但分类不能单独等同“普通 A 股”：上交所公告确认 689009 是科创板存托凭证。[sh-cdr] 目录的刷新时点、历史快照、批量字段完整率和 `finance_batch` 的覆盖率未核实。首版应按代码表实际字段和项目范围排除基金、ETF、可转债、B 股、存托凭证；缺失资料保持未知。 |
| 交易所盘前结构化资料 | 上交所 IS124 的 `cpxx0201MMDD.txt` 在开市前发布，含停牌产品、不含未发行上市产品，字段包括证券代码、类别/子类别、上市日期和状态；盘中停牌另有公告文件。[sh-spec] 深交所证券信息 `securities.xml` 在开市前发布，一券一条，包含 `SecurityID`、`ListDate`、`SecurityType`、`SecurityStatus`；状态码包含停牌和 ST。[sz-spec] | 这是最接近权威机器输入的官方规范，覆盖逐交易日盘前产品基础状态；未核个人可持续取得生产文件的公开渠道、历史回溯、文件保留和到达时延，不能把规范自动当成已接入 API。它可作为未来适配方向，不是首版必需来源。 |

## 最小聚合候选（仅为历史需求）

Tushare Pro 官方文档说明：`suspend_d` 自 2000-01-03 起、按日期或代码查询、返回 S/R 和日内停牌时段、更新时间“不定期”、单次最多 5000 行且需要积分。[ts-halt] `stock_st` 按交易日返回历史每天 ST 列表，数据自 2000-01-01、每天上午 9:20 更新、单次最多 1000 行，早期历史无法补齐。[ts-st] 这些口径足以证明它们是可用候选接口，却不能证明全市场完整率、修订时延或与交易所原始文件一致。

Tushare 自己的说明称其从公开渠道采集并建立存储和数据治理；单表原始来源与对账规则未核实。[ts-service] 其公开 Python 客户端只把接口名、参数、字段 POST 到服务端并整理响应，客户端不拥有原始数据。[ts-client] 因此若选用，职责应是“聚合客户端调用和缓存”，数据所属方写为 Tushare 聚合服务；不得将其用于价格、盘口、K 线、复权或有效昨收。

## 给数据契约的最小决策输入

- 日历：按沪深各自年度休市公告派生已发布年度，并保留后续临时公告修订；未来年度在公告发布前保持未知。
- 当前状态：eltdx 当前代码表、停牌位和名称派生 ST 作为最小运行输入；交易所风险警示板及停复牌公告作为官方事实来源。缺数据不自动改写为正常。
- 历史状态：首版明确不支持全市场逐日停复牌/ST 回放。只有明确的交易所公告事件可用于个案说明。
- 主档：eltdx 代码表和 `finance_batch.ipo_date` 作为候选输入，交易所目录/上市公告补充证券类型语义；689 存托凭证反例说明不能只靠代码前缀。首版范围仍按项目定义排除存托凭证等非普通 A 股。
- 明确不支持：用工作日替代交易所日历；用缺 bar、空名单或空名称证明休市、正常或非 ST；用当前名称回填历史；用任何辅助来源补价格类数据。

[decision]: https://github.com/yubanmeiqin9048/trading/issues/106
[issue]: https://github.com/yubanmeiqin9048/trading/issues/111
[sh25]: https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20241223_10767110.shtml
[sh26]: https://www.sse.com.cn/disclosure/announcement/general/c/c_20251222_10802507.shtml
[sz25]: https://www.szse.cn/disclosure/notice/t20241223_611283.html
[sz26]: https://www.szse.cn/disclosure/notice/t20251222_618087.html
[sh-extra]: https://www.sse.com.cn/disclosure/announcement/general/c/c_20200127_4991582.shtml
[el-calendar]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/workday.py
[el-codes]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/codes.py
[el-class]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/commands/security.rs#L253-L348
[el-finance]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-%E8%B4%A2%E5%8A%A1%E5%9F%BA%E7%A1%80%E4%BF%A1%E6%81%AF.md
[sh-suspend]: https://www.sse.com.cn/disclosure/dealinstruc/suspension/stock/
[sz-suspend]: https://www.szse.cn/disclosure/notice/temp/index.html
[sh-rules-halt]: https://www.sse.com.cn/lawandrules/sselawsrules2025/trade/universal/c/10816492/files/704204728fe74fff89de4f16efda4791.docx
[sh-risk]: https://www.sse.com.cn/disclosure/listedinfo/riskplate
[sz-risk]: https://www.szse.cn/disclosure/listed/warn/index.html
[sz-risk-guide]: https://www.szse.cn/lawrules/service/member/t20260630_621404.html
[sh-event]: https://star.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-11-10/688053_20261110_88BY.pdf
[sz-event]: https://disc.static.szse.cn/download/disc/disk03/finalpage/2026-05-20/12450d89-55c4-48a3-a21a-07aaab9f2290.PDF
[sh-master]: https://www.sse.com.cn/assortment/stock/list/share
[sz-master]: https://www.szse.cn/market/product/stock/list/index.html
[sh-ipo]: https://www.sse.com.cn/disclosure/announcement/listing/ipo/c/c_20260204_10808364.shtml
[sz-ipo]: https://disc.static.szse.cn/download/disc/disk03/finalpage/2026-08-06/972ca6ff-309a-474f-89f0-6f862aec5745.PDF
[sh-cdr]: https://www.sse.com.cn/disclosure/announcement/listing/c/c_20201027_5242851.shtml
[sh-spec]: https://www.sse.com.cn/services/tradingtech/data/c/10832592/files/98a374cfa623415181710783a1718c28.pdf
[sz-spec]: https://www.szse.cn/marketServices/technicalservice/interface/P020250314749557875886.pdf
[ts-halt]: https://tushare.pro/document/2?doc_id=214
[ts-st]: https://tushare.pro/document/2?doc_id=397
[ts-service]: https://tushare.pro/document/2?doc_id=14
[ts-client]: https://github.com/waditu/tushare/blob/ecae7f7a111ccbd527a720488fc5aee9ca451135/tushare/pro/client.py

## 补充：无需自行维护年度表的日历候选（2026-11-20）

**研究背景已更新：用户已否决在本程序内人工维护年度日历；本文前述年度公告派生方案仅保留原调查事实，不作为当前建议。** BaoStock 已退出本次选型；不新增人工验收或逐股日期证明门禁。本节只提供日历裁决输入，不替用户选择。Tushare 一行整合主线程同日核查的官方文档，本补充未重复查询或调用其接口；exchange_calendars 仅核查第一方发布、源码与测试，未安装包或连接行情账户。

| 候选与版本／来源 | 覆盖 | 凭据 | 成本 | 未来日期 | 适用折衷 |
| --- | --- | --- | --- | --- | --- |
| exchange_calendars **4.13.3**，PyPI 2026-11-14 发布，GitHub 提交 `b4410e88c20c41b73527f063a49cb41a1112ffd0`。[ec-pypi] [ec-release] | XSHG 源码及测试的构造边界为 **1990-12-03～2026-12-31（含）**；没有内置 XSHE/SZSE 日历或别名，只有 `SSE → XSHG`。[ec-xshg] [ec-tests] [ec-registry] | 本地计算，无 token 或账户。源码使用包内节假日表。[ec-xshg] [ec-precomputed] | Apache-2.0 开源包，无接口订阅费；仍需跟随上游版本更新。[ec-project] [ec-readme] | **包含 2026 年 19 个工作日休市日期，不含 2027 年**；当前版本不能生成 2027 日历。[ec-xshg] [ec-precomputed] | 可讨论仅在已覆盖日期，以 XSHG 统一沪深的项目简化，**须用户裁决**；这不表示包提供了独立深市事实，也不证明历史沪深安排始终一致。 |
| Tushare Pro `trade_cal`，官方在线文档（主线程 2026-11-20 核查，无固定文档版本）。[ts-calendar] | 可分别传 `exchange=SSE/SZSE`、`start_date/end_date`；返回 `exchange/cal_date/is_open/pretrade_date`。最早日期和完整率未确认。[ts-calendar] | 注册并取得 token；支持 HTTP 直接调用，可沿用项目 httpx，无需新增 SDK。[ts-access] | **需 2000 积分**；不承诺免费，具体取得积分的费用和权限政策以当时规则为准。[ts-calendar] [ts-permissions] | 文档未承诺未来年份覆盖范围或更新 SLA；不能据此宣称已支持 2027。[ts-calendar] | 能分别表达沪深交易所，代价是外部服务、凭据和积分权限；实际年份覆盖仍待选型后确认。 |

### exchange_calendars 的边界、依赖与维护

- **历史覆盖需区分代码边界与文字说明。** XSHG 明确重写 `bound_min() = 1990-12-03`，测试也断言该下界；休市表从 1991 年开始，父类依表中最大年份得出 `bound_max() = 2026-12-31`。同文件类 docstring 却仍写“1999–2026”，因此本节报告的是源码／测试的允许构造范围，不能把它当作交易所认证的历史完整率。默认实例也不会自动展开全部历史：起点是“当前日期前 20 年”和下界的较晚者，终点是“当前日期后 1 年”和上界的较早者；历史需求应明确传入范围。[ec-xshg] [ec-precomputed] [ec-tests] [ec-core]
- **越界不是休市。** 显式构造范围早于下界或晚于上界，含 `end="2027-12-31"`，抛 `ValueError`；`is_session`／`sessions_in_range` 使用默认解析时，日期超出该实例的首末交易日会抛 `DateOutOfBounds`（`ValueError` 子类），不会返回“非交易日”。范围内的周末／节假日才由 `is_session` 返回 `False`；这里的查询边界是实例首末交易日，可能比类的允许构造边界更窄。未自行注册别名时，`get_calendar("XSHE")`／`get_calendar("SZSE")` 会抛 `InvalidCalendarName`。[ec-core] [ec-helpers] [ec-errors] [ec-registry]
- **Python 声明兼容，依赖不算轻。** 4.13.3 要求 Python `>=3.10,<4`，明确列出 3.12／3.13／3.14，符合项目当前 `>=3.12` 的已列版本范围。运行时直接依赖是 `numpy>=1.26.4`、`pandas>=1.5.0`、`pyluach>=2.3.0`、`toolz>=1.0.0`、`tzdata>=2025.2`、`korean_lunar_calendar>=0.3.1`；相对本报告分支的项目显式依赖表，会引入五个当前未显式列出的非 tzdata 包，已有 tzdata 的最低要求从 2025.1 提高至 2025.2。这是元数据核对，未安装或验证 Windows 运行。另有上游 `[tool.uv]` 的 `pandas<3.1` 约束，但 PyPI `Requires-Dist` 未包含该上限，不能把上游开发环境约束当成所有安装器都会执行的包依赖。[ec-project] [ec-pypi]
- **更新责任转移给上游社区，并未消失。** README 明说全部日历由用户贡献维护；XSHG 是包内硬编码休市表，没有运行时自动获取下一年公告的机制。2026 表由上游[2026年XSHG休市表更新][ec-update] 在 2026-01-07 合并，4.12 发布说明列出该更新；目前 4.13.3 仍止于 2026。使用方需要升级到包含新年度／临时修订的发行版；第一方资料未给 XSHG 的固定年度更新日或 SLA。无需本项目逐年录表，不等于现在已有 2027 覆盖。[ec-readme] [ec-xshg] [ec-update] [ec-release]

[ec-pypi]: https://pypi.org/pypi/exchange-calendars/4.13.3/json
[ec-release]: https://github.com/gerrymanoim/exchange_calendars/releases
[ec-xshg]: https://github.com/gerrymanoim/exchange_calendars/blob/b4410e88c20c41b73527f063a49cb41a1112ffd0/exchange_calendars/exchange_calendar_xshg.py
[ec-precomputed]: https://github.com/gerrymanoim/exchange_calendars/blob/b4410e88c20c41b73527f063a49cb41a1112ffd0/exchange_calendars/precomputed_exchange_calendar.py
[ec-tests]: https://github.com/gerrymanoim/exchange_calendars/blob/b4410e88c20c41b73527f063a49cb41a1112ffd0/tests/test_xshg_calendar.py
[ec-registry]: https://github.com/gerrymanoim/exchange_calendars/blob/b4410e88c20c41b73527f063a49cb41a1112ffd0/exchange_calendars/calendar_utils.py
[ec-core]: https://github.com/gerrymanoim/exchange_calendars/blob/b4410e88c20c41b73527f063a49cb41a1112ffd0/exchange_calendars/exchange_calendar.py
[ec-helpers]: https://github.com/gerrymanoim/exchange_calendars/blob/b4410e88c20c41b73527f063a49cb41a1112ffd0/exchange_calendars/calendar_helpers.py
[ec-errors]: https://github.com/gerrymanoim/exchange_calendars/blob/b4410e88c20c41b73527f063a49cb41a1112ffd0/exchange_calendars/errors.py
[ec-project]: https://github.com/gerrymanoim/exchange_calendars/blob/b4410e88c20c41b73527f063a49cb41a1112ffd0/pyproject.toml
[ec-readme]: https://github.com/gerrymanoim/exchange_calendars/blob/b4410e88c20c41b73527f063a49cb41a1112ffd0/README.md
[ec-update]: https://github.com/gerrymanoim/exchange_calendars/pull/524
[ts-calendar]: https://tushare.pro/document/2?doc_id=26
[ts-access]: https://tushare.pro/document/1?doc_id=40
[ts-permissions]: https://tushare.pro/document/1?doc_id=290
