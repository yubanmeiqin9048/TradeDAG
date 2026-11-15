# #44 实时与开盘验证

工作树 `.worktrees/issue-44`，分支 `codex/issue-44`，起点 `e3d4584`。
已执行 `git merge-base --is-ancestor e3d4584 HEAD`，返回零。

## 接口与范围

- `contracts.market.UnifiedMarket` 汇合最小核心视图、历史、日历、`quote` 与 `opening`；
  `MarketService` 使用原来的同一主源及补源，不增加独立来源选择链。
- `QuoteRequest` 声明字段、日期及零至五档需求；价格、盘口和状态逐响应保留证据与版本。
  `QuoteValue.usable` 与原值独立，`OrderBook.missing_bids/missing_asks` 表达实际缺档。
  明确零价零量表示无挂单；未返回不补零。数量从手转股，保留小数精度。
- `QuoteEvidence` 的日期、源时刻、阶段不能确认时保持空；默认 eltdx 没有已验逐股日期路径。
  `MomentResolver` 是适配器内部的已验解码注入边界，本票没有生产解码实现。
  `PhaseResolver` 由后续市场规则提供，只消费同阶段判断，不实现交易时段或价格规则。
- 三路年龄分别在闭区间 `[0,5]`；缓存重读保留原获取时间，并重新检查年龄、阶段和跨日。
  `refresh=True` 才显式获取新版本；在途、排队、深度、状态及补源复用同一个绝对 `Deadline`。
- `OpeningResult.percent` 为 `(open / preclose - 1) * 100`，仅同日实际开盘及有效昨收可用。
  固定开盘不套盘口五秒；新响应修订产生新版本，旧返回值保持不可变。
  已知跨源冲突持续，保留双方原值和证据。因子、排序及后续核验需关联 `version`。
- BaoStock 只补实际返回且合法的同日字段；开盘要求其正常交易记录，历史不能替代实时。
  候选报价没有回退入口。双源失败分别保留脱敏原因。
- `snapshot` 投影同一服务的实时结果与开盘结果，详细结果挂在 `quote_result/opening_result`。
  发送依赖的价格、盘口、状态保留各自证据；补充等待后再次检查实时年龄。

没有修改 core、config、pools、storage、terminal，没有实现 #45 规则或独立验收。
#42 历史与日历原有行为保留，仅让历史测试替身补齐统一主源的实时能力签名。

## 离线验证

已确认 seam 为统一行情消费者和 SDK 边界。实际红绿覆盖包括：缺实时合同、
双源失败遗漏主源原因；其余行为用例覆盖五档缺口、真实无挂单、非法盘口局部失败、
独立状态证据、三路年龄的零与五秒边界、未来时间、日期缺失、阶段变化、固定开盘、
同日补充、竞价未形成开盘、旧日补充拒绝、跨日、修订、持久冲突和总预算。

正式 eltdx 3.3.5 `QuoteSnapshot/QuoteRefreshRecord/QuoteRefreshPage/LegacyQuote/QuoteLevel`
经 `InMemoryTransport` 与真实 `TdxClient` API 验证，BaoStock 沿用 0.9.4 `ResultData` 夹具。
未真实登录、未访问行情服务器或交易账户；没有以夹具墙钟充当源日期或现场验收依据。

合并前实际检查：

- `ruff check contracts core market storage app tests`：通过。
- `ty check backend contracts core market storage app tests --python C:/Users/zhang/Downloads/trading/.venv`：通过。
- `python -m pytest tests/modules/market -q`：44 passed。
- `python -m pytest -q`：293 passed、44 subtests passed；1 条既存 Starlette 弃用警告。

## 最终集成与检查

实现提交 `05bf2ca8bd3a4cef24f865d28f638d15b29778c4` 后，已合入
`codex/spec-38` 最新 `951646ded3a2fd34ec9d8d1a7daf549ba16a3709`（含 #46），
合并提交 `02f9582e4c3983b98a768e3ee1291d06fdfad630`，无冲突。
`git merge-base --is-ancestor 951646d HEAD` 返回零。

合并后实际执行：

- `ruff check contracts core market storage app terminal tests`：通过。
- `ruff format --check contracts core market storage app terminal tests`：71 文件通过。
- `ty check backend contracts core market storage app terminal tests --python C:/Users/zhang/Downloads/trading/.venv`：通过。
- `python -m pytest -q`：336 passed、44 subtests passed；1 条相同既存弃用警告。
- `ruff check backend`：108 条既存错误。
- `ruff format --check backend`：43 文件既存失败、12 文件通过。
- `git diff --check`：通过。

最后补充最小 `snapshot` 的请求语义回归：每次调用显式取得新实时证据，防止首轮缓存过期后
后续核心永远读旧证据；`quote` 的显式缓存重读仍不刷新原获取时间。
最终再次运行相同根 ruff、format、ty 与完整 pytest：检查全部通过，
`337 passed / 44 subtests passed`，1 条相同弃用警告；`git diff --check` 通过。

提交收尾时集成更新至 `d8b52925d7f0d6a11d393fd0618ba39f7de89641`（含 #41），
已无冲突再次合入，合并提交 `c2689a3b4009fed1c2a2e8846f6bb91544d312c1`。
`git merge-base --is-ancestor codex/spec-38 HEAD` 返回零。合并后增加 `pools` 检查目标，
根 ruff、format（77 文件）、ty 全通过；完整 pytest 为 `380 passed / 44 subtests passed`，
1 条相同弃用警告；`git diff --check` 通过，工作树干净。

真实覆盖、逐股日期／源时刻推导、市场适用性及生产验收继续 pending；
离线结果不开放真实交易。未关闭 GitHub issue。
