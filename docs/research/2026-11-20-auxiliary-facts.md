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
