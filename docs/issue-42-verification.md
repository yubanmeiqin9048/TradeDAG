# #42 历史与日历验证

工作树 `C:/Users/zhang/Downloads/trading/.worktrees/issue-42`，分支 `codex/issue-42`。
基于 #39 集成 `f804734edddfcc975b2ffa512816c15ec75adb7e`；已执行
`git merge-base --is-ancestor f804734 HEAD`。结束前执行
`git merge --no-edit codex/spec-38` 首次结果 `Already up to date`。
#42 实现提交 `ddae5725c6d5e119c8e3c9a52c1b7bb850086e32` 后再次检查，集成已更新至
`82819531322bbf21efdc53635c307dffe3347e26`（含 #40）；已无冲突合入，
合并提交为 `5f02e9116c74c444d5709ec3d3e62b5f45f8b840`，并通过集成 ancestry 检查。

## 范围与接口

只增加 `market/`、历史/日历标准库合同及 `tests/modules/market/`。
本票未编辑 core、storage、terminal、旧 backend 或发行入口，未实现实时 #44、市场规则 #45。
最终分支中的 storage/app 改动来自最新集成 #40，未在本票重写。

- 消费方通过 `HistoricalMarket.history(HistoryRequest, Deadline)` 和
  `calendar(CalendarRequest, Deadline)` 获取不可变结果；价格金额为元、数量为股、涨幅为百分数。
- `HistoryRequest.calendar_start` 是日历证明下界；截止日为当前北京昨日、计算日期昨日和显式 end 的最早日。
  日历未确认时不拼交易窗口；缺日、停牌、上市历史不足不向前凑。
- eltdx 3.3.5 主供不复权日线，BaoStock 0.9.4 按证券日期补参考价、状态、字段及整日。
  未使用 `last_close_price_milli`；历史成交基准入口的真实覆盖未确认，本票使用 BaoStock preclose。
- `FieldEvidence` 保留来源、原生日期、原获取墙钟/单调钟、获取版本及 SDK 版本。
  无日内时刻及无精度/舍入声明时保持空，不以获取时刻伪造源时刻或放宽容差。
  冲突字段无选定值，保留双源原值及证据；非法记录先整条弃用，补充结果独立校验。
- 日历明示上交所来源共用 A 股口径及实际逐日覆盖；指数仅证明存在日期。
  每日刷新、最长二十四小时缓存，刷新失败保留问题及尚有效的原证据；日期冲突持续。
- 日历刷新不改历史原获取时间；显式 refresh 发布新获取版本，已返回的只读输入不变。
- `Deadline.expires_at` 为共享单调时钟上的绝对截止点；#46 的 float 可从同一值派生。
  主源、分页、补源、串行排队与关闭共用预算。完成的前页可保留，后页失败有问题记录；迟到数据不续入本次结果。
- SDK 调用超时后仍持资源锁；BaoStock 多实例共享会话锁。
  `close(deadline)` 只有实际关闭完成才返回 True，可重复等待；False 时不能释放装配层的必要资源。
  BaoStock `start` 显式登录；`from_sdk` 只绑定 SDK，构造不登录。eltdx client 由装配注入并关闭主机探测。

## 实际 TDD 与离线夹具

已确认 seam 为历史/日历合同消费方和 SDK 边界。实际失败后修正的场景包括：
缺合同、日历刷新连带改写历史获取时刻、重叠缓存漏掉已知日期/字段冲突、
未知日历日期被跳过凑窗口、后页失败丢弃已完成前页、日期修订抹去原相反证据。

`tests/modules/market/` 实际 22 项通过，覆盖双源字段/整日补充、主失败/双失败、
非法记录独立替代、量额/参考价/百分数、精度声明、局部冲突、停牌缺日、
日历空行/覆盖外/指数存在、每日刷新/缓存过期、同日与跨请求冲突、
历史不可变缓存/新版本、分页总预算、超时仍在途、共享 BaoStock 会话及重复关闭。

正式 SDK 夹具实际通过：eltdx 3.3.5 `KlineBar/KlineSeries` 经 `InMemoryTransport`
和真实 `TdxClient` API；BaoStock 0.9.4 `ResultData.setFields/setData/next/get_row_data`。
仅内存响应，不构造真实 transport、不 SDK 登录、不访问行情服务或交易账户。
压缩解码仍由 SDK 负责，本票未修改该传输协议；未宣称真实压缩传输或服务覆盖已验收。

## 最终检查

工具取自主工作区 `.venv/Scripts`，在 #42 工作树执行：

- `ruff check contracts core market tests`：通过。
- `ruff format --check contracts core market tests`：43 文件通过。
- `ty check backend contracts core market tests --python C:/Users/zhang/Downloads/trading/.venv`：通过。
- `python -m pytest tests/modules/market -q`：22 passed。
- 最终 `python -m pytest -q`：233 passed、36 subtests passed，1 条既存 Starlette 弃用警告。
- `ruff check backend`：108 条既存错误，未批量修改。
- `ruff format --check backend`：43 文件既存失败、12 文件通过，未批量修改。
- `git diff --check`：通过。

合入 #40 后另执行 `ruff check contracts core market storage app tests`、
`ruff format --check contracts core market storage app tests`（61 文件）及
`ty check backend contracts core market storage app tests --python C:/Users/zhang/Downloads/trading/.venv`，均通过。
合并后完整 `python -m pytest -q`：271 passed、44 subtests passed，1 条相同既存弃用警告。

真实来源历史覆盖、除权/远历史参考价、跨市场日历适用性、日期推导以及生产资源现场验收均未执行。
离线结果不开放真实交易。发行依赖及新根布局由 #55 承接；本票没有改变 pyproject 的旧打包选择。
未关闭 GitHub issue。
