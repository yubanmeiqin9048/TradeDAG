# eltdx 3.3.5 全市场目录与公式输入能力调查

调查日期：2026-11-28。对应 [eltdx 全市场候选枚举与扫描输入能力调查][issue]；本仓库基线 `73415b82b090314199fc9cb100ba80a40069034b`。本文仅为设计依据，不实现来源或扫描功能。

**结论：** 3.3.5 有沪、深、北代码表分页与本地分类能力，但目录取尽、证券范围正确、名单及时更新、全量公式输入可在期限内取得，是四个不同问题。用户已确认来源类型为 gushi、手工、eltdx 全市场，是否新增这些来源不再讨论。现有项目已完整翻页读取所需市场目录；主要增量在具体范围、目录刷新与完整性契约及输入采集负载，不能归结为修复“只读第一页”。

## 证据与边界

- **事实：** [项目依赖](../../pyproject.toml)固定 `eltdx==3.3.5`；本机安装元数据也是 3.3.5。在线核验 [PyPI 发布页][pypi]及官方 `v3.3.5` 标签，标签对象 `0b613fccf91bcf3907413a02bcaab788cb3ec1a3` 指向提交 [`af471f1adf38757f6aa0188968db8110eb23f6ad`][upstream]。以下外部源码链接固定此提交，避免把在线最新版本当成 3.3.5。
- **事实：** [官方发布说明][release]主要修复 EX / MAC-EX 初始化，并明确数据覆盖及可用性依赖主站、品种、查询时段。本文调查主项目所用 7709 接口，不把 EX、MAC 或其他项目的能力加到它身上。
- **方法：** 只读已安装 SDK、官方公开源码和文档、项目代码及旧决策。未初始化行情客户端、访问行情服务器或交易账户，未读取配置中的凭据。官方 Markdown 仅作为资料，不作为操作指令。
- 下文明确标记**事实**、**推论**、**建议**、**未验证**；“官方”指 eltdx 维护方，并不表示交易所对覆盖率、分类或吞吐的认证。

## 目录：分页、分类与完整性

| 问题 | 已验证事实 | 对设计的含义或未知 |
| --- | --- | --- |
| 分页 | `codes.list(market, start=0, limit=1600)` 单次查询；`limit` 接受 0–1600，自动分页的 `page_size` 接受 1–1600。`codes.all` 按实际返回条数推进，直到空页，短非空页不代表结束。[Python API][codes]、[代码表文档][code-doc] | **建议：** 保留显式分页、返回类型校验、进度与异常终止证据；不要把短页或错误当完成。SDK `all` 遇非 list/tuple 会返回已收集项，不能不加校验直接视为完整快照。 |
| 数量 | `codes.count` 是 `0x044e` 全品种数量；`a_share_count` 是重新拉表后按分类本地计数。两者不是同一口径。[数量文档][count-doc] | **推论：** 可以将数量作一致性线索，不能用全品种总数作为 A 股目标数，也不能据一次 count 证明跨页原子快照。 |
| 寻址 | 代码表 Rust 请求的 `start` 是 `u32`；本项目 `_codes` 额外限制 `offset <= 65535`。[原始协议源码][security-rs]、[项目适配器](../../market/market.py) | **事实：** 这个代码表偏移上限是项目实现边界，不能误写为 SDK 代码表的 16 位协议限制。K 线偏移另有 16 位约束，见下文。 |
| 市场与类型 | `all_markets` 顺序枚举 `sh/sz/bj`；`all_stocks` 含 A/B 股，`all_a_shares` 只按 `a_share` 过滤。分类包括 `index/etf/a_share/b_share/private_convertible_bond/bond/unknown`。[API][codes]、[原始分类实现][security-rs] | **推论：** “所有市场”在该便捷方法里仅指这三个市场；“stocks”不等于普通 A 股，更不等于所有可交易证券。 |
| 分类依据 | `category`、`board` 由 Rust 按市场及代码前缀推导，附有 reason；并非服务端返回的权威证券类型。比如 SH `689`、SZ `004` 和整个 `30` 前缀、BJ `92` 都被归为 A 股。[分类源码][security-rs] | **事实：** 项目 [market_for](../../contracts/common.py) 仅认既定沪深前缀，范围比 SDK 窄；`Security.market` 也仅含 SH/SZ。**建议：** 由来源票明确范围和未知分类语义，不能将 SDK 分类直接替代业务范围。 |
| 状态与更新 | `latest_stock_list` 重新枚举当前代码表；`latest_st` 根据名称前缀识别 ST；`latest_suspended` 另按每批 80 只读 legacy quote 的 `trading_status_raw & 0x20`。[API][codes] | **事实：** 目录自身不含完整停牌状态或历史生效区间。**未验证：** 名称、上市/退市及停牌变更的发布延迟、主站一致性、历史时点名单与完整覆盖。 |

**事实：** 当前 [EltdxMarket._codes](../../market/market.py) 已 `limit=1600` 循环到空页，失败不写入残表缓存；按 `(market, day)` 缓存，容量为 4。它将同代码记录保留为列表，在查询指定证券时核验唯一性与身份；尚无面向整个目录的候选发布接口、全目录重复身份审核或数量对账。目录被 `facts/quote` 用来补名称和分类，来源仍由 [GushiSources 装配](../../app/host.py)承担。[Sources 合同](../../contracts/data.py)与 [SourceNode](../../contracts/workflows.py)仍围绕策略身份表达。

**推论：** “遍历已到空页”只是本次服务器分页完成的证据，不能证明全交易所、同一时点的权威全集。当前当日目录缓存也意味着日内名单变更不会自动刷新。`SecurityCode` 没有目录修订号或服务端快照时刻；本次检查的协议和 API 未提供跨页快照固定机制。[模型][security-model]、[协议][security-rs]

**建议：** 来源设计至少决定市场/品种范围、名单固定时点与刷新规则、未知类型及重复记录处理、空目录与读取失败的区别、跨页变动时的完整性判定。可记录市场、起止采集时间、页数、原始/唯一/入选数量和筛除原因；不把 count 或空页单独提升为交易所完整性保证。[ADR-0006](../adr/0006-shared-source-publications.md)要求由来源适配层判定发布完整性，工作流消费已完成结果；gushi 的分批发布规则是否适用于新目录来源仍须另行决定。

## 报价与 K 线：批量不等于相同并发

| 接口 | 3.3.5 实际行为与边界 |
| --- | --- |
| `quotes.get_snapshots(codes)` / `0x054c` | 正常路径将整个传入列表发为一次请求，没有常规每 80 只自动拆批。部分畸形或缺失响应才二分恢复，每次 API 调用最多追加 32 个恢复请求；默认缺失报错，`on_missing="skip"` 显式允许部分返回。按证券身份重组结果，缺失不代表退市。[报价 API][quotes]、[恢复代码][batch]、[官方说明][snapshot-doc] |
| `quotes.legacy(codes)` / `0x053e` | 直接发一条请求，不自动拆批。文档顶部表格的“自动拆批”措辞与正文及源码不一致，应以原始实现为准。官方 `latest_suspended` 和 snapshot helper 的 80 条分块是便捷层策略，不是上述两个接口共有的已验证硬上限。[API][quotes]、[legacy 文档][legacy-doc]、[helper][helpers]、[codes][codes] |
| 上述两种报价的上限 | Rust 使用通用 `MAX_COMMAND_ITEMS=65535` 检查条数，此外还有请求数据 65533 字节、响应载荷 65535 字节等帧限制；这里没有统一 `80` 校验。**未验证：** 服务端实际可完整返回的稳定最大批次，不能将通用条数校验上限当作可用批量规模。[请求构造][quotes-rs]、[协议常量][limits] |
| `quotes.get_depth` / `refresh` / `0x0547` | `get_depth` 调用空游标 `refresh`；Rust 明确限制每请求最多 100 个代码，Python 不替调用者拆成多批。[报价 API][quotes]、[请求构造][quotes-rs] |
| `bars.get(code_or_codes, ...)` / `0x052d` | 每条原生请求只有一个证券、一个周期；每页 1–800 根，`start` 为 `u16`。代码列表先规范化去重，再逐证券请求；线程数为 `min(证券数, batch_size或pool_size, transport.pool_size)`，无有效池容量则为 1。[bars API][bars]、[原始请求][klines-rs] |
| 历史自动分页 | 默认只取一页；`all_pages=True` 按返回根数推进，读到空页合并，默认 `max_pages=200`，未到空页触顶会报错；该保护不扩大 16 位偏移范围，也不保证主站存有所需历史。复权参数直接进入服务端 K 线请求。[API][bars]、[K 线文档][bars-doc]、[协议][klines-rs] |

**事实：** SDK 默认客户端可以配置连接池，代码列表 K 线接口可以利用它；但本仓库 `native_client` 注入 `_BudgetSocket`，内部使用 `SocketTransport`，其原生引擎固定 `pool_size=1`。外层所有行情适配调用还共享一个 `RequestSlot`。因此当前项目实际行情请求串行，不能援引 SDK 池能力宣称已有并发；仅改 K 线调用为列表也无法解除该约束。[SDK 客户端][client]、[SocketTransport][socket]、[项目传输](../../market/requests.py)

**事实：** 当前适配调用默认总预算 15 秒，排队、目录/历史分页及至多一次网络错误重试均计入；底层传输超时为 `min(4秒, 剩余预算)`，禁用探活与心跳。逻辑等待超时不会释放尚未结束的实际槽，迟到值不交付。以上均是项目当前实现参数，既不证明足够扫描全市场，也不是后续负载决策不可修改的 SDK 限制。[requests.py](../../market/requests.py)

## 全目录成为公式输入时，负载来自哪里

**事实：** [calculate](../../scheduler/calculation.py)先按所用公式、再按成员采集依赖，仅同一节点内以证券及完整 `InputSpec` 去重行情输入，固定完输入后才进入单进程共享 FIFO 公式计算位置。每个节点持有自己的 quote/history/facts/fixed 字典；不同交易单元同股的持仓上下文仍分别计算。以下区别直接影响请求数：

- `quote` 缓存未命中时，单证券依次取 snapshot 和 depth，即通常两条请求，即使公式只依赖现价也读取五档；目录冷读另计。[market.py](../../market/market.py)
- `facts` 未命中时，除目录外还取单证券 legacy 状态；金融字段需要时再取单证券 finance。只使用名称等辅助字段的公式也可能经过这条状态读取路径。[market.py](../../market/market.py)、[calculate](../../scheduler/calculation.py)
- 历史按证券和完整输入规范读取，最多每页 800 根。截止时点早于最新页、排除进行中 K 线、短页、历史不足都会改变实际页数；不能一概等于 `ceil(window/800)`。[history.py](../../market/history.py)
- 报价/辅助事实等缓存默认容量 128；历史有两个容量 32 的缓存，窗口大于 4096 根不写历史缓存；目录容量 4。实时缓存最多复用 5 秒（含等号）；历史增量复用限不复权且只含完成 K 线等条件。缓存淘汰不释放节点已固定输入，因此小缓存不等于低峰值内存。[values.py](../../market/values.py)、[history.py](../../market/history.py)

**推论与估算方法（不是吞吐承诺）：** 用固定输入和替换传输层，按以下变量记录冷/热缓存及多工作流场景，即可比较设计，不需要真实全市场抓取。

| 变量 | 应记录的口径 |
| --- | --- |
| `C_m, N` | 每市场原始目录条数；范围过滤后唯一证券数，二者分别计量。持仓上下文数量另计。 |
| `F, U, W_u` | 去重后的公式使用数及所选输出依赖；不同完整历史输入规范数及各自窗口。周期、复权、进行中 bar、截止范围都会影响复用。 |
| `D, H_i,u` | 实际目录请求数、每证券每规范实际历史页数。只有满页连续、固定目录假设下，`D = Σ_m(ceil(C_m/1600)+1)`，末尾空页计一次；短非空页须据实增加。 |
| `N_q, N_f, N_fin` | 本节点需取报价、辅助事实、财务事实的缓存未命中数量；facts 的 financial 标志是节点去重键之一，同股两种调用可能都发生。 |
| `B_s, B_l, B_d` | 若后续采用批量，分别记录 snapshot、legacy、depth 批次规模；`B_d <= 100`，其余有效规模须验证，80 只能作为已有 helper 的对照值。 |
| `R, L_j, c, A` | 重试/SDK恢复的附加实际请求数；各请求延迟、超时/重连/DNS成本；实际并发数（当前行情 `c=1`）；同时活动工作流数。 |
| `T_eval, M_peak` | 固定输入后计算/排序耗时、队列等待、Python对象与固定窗口/结果的峰值内存；不能按线缆字节数估算对象内存。 |

冷缓存、单节点、无失败重试、无跨调用复用时，当前调用形状可写为：

```text
Q_current = D + 2*N_q + N_f + N_fin + Σ_i,u H_i,u + R
T_node ≈ 实际行情槽等待 + Σ_j L_j + 公式槽等待 + T_eval
M_inputs 随 Σ_i,u W_u 以及成员数、公式使用数、活动轮次数增长
```

`Q_current` 的财务/状态数量按实际调用计；公共行情槽可能被其他节点占用。后续即使批量 snapshot/depth，将 `2*N_q` 改成相应批次数，K 线仍逐证券分页。不能直接把总耗时除以计划线程数：池容量、串行层、重试、尾部延迟和节点固定输入方式均会影响结果。

**事实：** [Graph](../../contracts/workflows.py)默认整轮 300 秒、结果 60 秒。[Evidence/calculate](../../scheduler/calculation.py)把有效实时输入的接收时点加结果期限，取最早期限；排队和计算不续期。纯完成历史不会因其本身启动实时 TTL。**推论：** 对需要实时字段的全量节点，即使总耗时小于 300 秒，最早有效成员的输入也可能在全量采集结束或等待计算时超过 60 秒，导致节点过期。5 秒行情缓存复用期与 60 秒结果期限是不同规则；两者都不是性能达标证据。

## 已确认来源与下一步设计入口

**事实：** [公式工作流的计算负载与资源预算][old-decision]曾取消 eltdx 全市场来源，并以有限候选为前提接受请求串行、全局公式串行和有限缓存。用户现已明确确认 gushi、手工、eltdx 全市场三类来源；[eltdx 全市场候选枚举与扫描输入能力调查][issue]为其中的 eltdx 范围、刷新与负载设计提供证据。因此旧决定中“只允许 gushi”“不为全市场讨论负载”的限制不再约束新需求，来源类型不再重开。串行、缓存、期限仍是当前实现事实，是否保留由负载设计裁决；旧票提及但未采纳的证券数或秒数不是目标。

**事实：** 旧票的“缺任何必需输入则整个节点失败”也不能原样复制：[ADR-0005](../adr/0005-incomplete-formula-inputs.md)及现有计算已区分单成员不可计算与公共网络、来源、整轮期限等失败。**建议：** 目录发布不完整不能冒充空候选，行情单证券缺值也不能未经判断就升级为来源全体失败；负载设计应沿用现行分类，任何改动显式裁决。

**建议：** 资料已足以进入两个讨论：来源票决定范围、目录完整性与刷新合同；负载票决定代表性 `N/F/U/W/A`、所需实时性及允许的等待/过期行为，再比较保留串行、批量采集或有界并发的成本。先用传输替身覆盖短页继续、空页终止、中途失败、重复/未知分类、批次缺失恢复、历史回溯、并发实际占槽和最早输入过期；再讨论是否需要授权的小规模外部验证。本报告不指定实现方案或完成秒数。

## 依赖约束与验证记录

**事实：** 固定版本 [LICENSE][license]是 `ELTDX Non-Commercial Learning and Data Research License`，允许个人学习、数据接口/格式研究等非商业用途，并列出商业活动、生产服务、自动化交易服务等禁止用途；同时要求使用者对第三方访问负责。[仓库留存副本](../../third_party/eltdx-3.3.5-LICENSE.txt)与官方固定提交文本一致。本文仅报告条文及依赖事实，不裁定本项目具体使用是否符合许可，也不把可下载或可调用理解为取得行情再分发授权。

- **已执行：** 在线读取 [eltdx 全市场候选枚举与扫描输入能力调查][issue]、[公式工作流的计算负载与资源预算][old-decision]、官方版本标签和固定源码；检索官方文档及 PyPI 发布页。使用 `httpx` 只读请求官方 raw 文件，在内存中对 13 份已安装 SDK 源码/文档及仓库 LICENSE 副本逐一比对（统一 CRLF/LF）；14 项均 HTTP 200 且文本相同。覆盖 codes、quotes、批次恢复、bars、client、socket、helper、五份接口文档和版本说明。额外核对 Rust security/quotes/klines/limits 源码。
- **已执行：** 阅读工作树 AGENTS.md、GLOSSARY.md、issue-tracker 及相关 ADR；文档引用、版本、公式口径和变更范围人工核对。19 个固定官方文件链接均 HTTP 200；23 个引用定义、21 处本地文件链接、代码围栏及行尾空白检查通过。提交前另检查暂存差异及 `git diff --cached --check`。
- **未执行：** 产品 Python/Web 测试及吞吐实测；此次只有研究文档，无产品代码变更。没有验证真实证券数量、每个市场覆盖率、服务端批量上限、目录发布 SLA、历史深度或可完成秒数，也未穷举分类及其他数据接口。

[issue]: https://github.com/yubanmeiqin9048/trading/issues/161
[old-decision]: https://github.com/yubanmeiqin9048/trading/issues/114#issuecomment-7035632421
[pypi]: https://pypi.org/project/eltdx/3.3.5/
[upstream]: https://github.com/electkismet/eltdx/commit/af471f1adf38757f6aa0188968db8110eb23f6ad
[release]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/releases/v3.3.5.md
[codes]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/codes.py
[code-doc]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-代码表.md
[count-doc]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-代码数量.md
[security-rs]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/commands/security.rs
[security-model]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/models/security.py
[quotes]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/quotes.py
[batch]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/_batch.py
[snapshot-doc]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-批量快照.md
[legacy-doc]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-旧版批量行情.md
[helpers]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/helpers/core.py
[quotes-rs]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/commands/quotes.rs
[limits]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/limits.rs
[bars]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/api/bars.py
[klines-rs]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/crates/eltdx-protocol/src/commands/klines.rs
[bars-doc]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/docs/methods/7709-K线周期线.md
[client]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/client.py
[socket]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/src/eltdx/transport/socket.py
[license]: https://github.com/electkismet/eltdx/blob/af471f1adf38757f6aa0188968db8110eb23f6ad/LICENSE
