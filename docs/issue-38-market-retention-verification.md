# #38 行情持久缓存与 BaoStock 每日额度补齐

## 基点、范围与依据

- 独立工作树：`C:\Users\zhang\Downloads\trading\.worktrees\spec-38-market-retention`；分支：`codex/spec-38-market-retention`。
- 固定基点：`751dc146b578b6660a8955032a90176ed667becf`；初始 HEAD 相同，`git merge-base --is-ancestor <基点> HEAD` 返回 0。交付前执行 `git merge --no-edit codex/spec-38`，返回 `Already up to date`，集成 tip 仍为该基点。
- 已读 AGENTS、共享 `spec-38.md`、`spec-17.md` 第 97/109 行、`decision-34.md` 第 68–74 行、`ticket-42.md` 和 `final-regression-gaps.md` 最后缓存/额度两行。共享 environment 明确 TDD 边界已经父规格确认；使用共享缓存的 TDD skill，按公开行情、SDK/transport 与 SQLite 存储入口验证。
- 只修改 `contracts/market.py`、market 内部、SQLite 及数据库版本常量、market/storage 测试和本记录。未修改 core、app、management、CLI 或 `contracts/common.py`；未关闭任何票、未 push，未访问实际账户或真实行情服务。

## 可交给主代理的注入接口

共享合同在 `contracts/market.py`：

```python
class MarketCacheReader(Protocol):
    def read_market_cache(self) -> MarketCacheRecords: ...

class MarketCacheWriter(Protocol):
    def put_calendar_cache(self, result: CalendarResult) -> None: ...
    def put_history_cache(self, result: HistoryResult) -> None: ...

class BaoStockQuota(Protocol):
    def consume_baostock_quota(self, day: date, *, requests: int = 1) -> bool: ...
```

`SQLiteStorage` 实现以上协议。主代理在 #52 的具体装配中使用：

```python
supplement = BaoStockAdapter.from_sdk(clock, quota=storage)
market = MarketService(
    primary,
    supplement,
    clock,
    phases,
    cache_reader=storage,
    cache_writer=storage,
)
```

正式 `from_sdk` 要求持久额度参数；直接 SDK 替身构造可使用 `BaoStockAdapter(sdk, clock, cleanup=None, *, quota=storage)`，未注入额度的离线替身仍受实例内每日五万次限制。所有跨模块输入输出均为 contracts 值，无 ORM/Session/Engine 泄漏。构造不登录、不联网、不启动线程；MarketService 在存储已经打开后读取纯合同缓存，存储必须在 SDK 在途工作退出后再关闭。

共享 context 已写 `market-retention-interface.md`，含上述接口及 full pytest 越界修正定位。

## 已实现的行为

- 独立 `market/cache.py` 保存行情内部状态，SQLite `market_cache` 保存日历请求结果、全局已观察日历日期与持续冲突、历史请求结果及跨需求字段冲突。行情写入使用独立短事务，可在未提交的业务事务存在时保存缓存，业务事务退出仍回滚原账本变化。
- 日历键包含消费市场及闭区间自然日需求；历史键包含完整证券身份、日期、窗口、不复权口径、所需字段、日历证明下界、显式 end 和实际截止日。payload 保留实际日期覆盖、停牌/缺口/失败、原源时间、获取时刻、来源版本、SDK 版本、精度和舍入。
- 服务与 SQLite 重建后，同北京日完整日历和完整历史无需重取来源。每日日历刷新失败时，仅在原证据年龄闭区间 `[0,24h]` 内回退；恰 24h 可用、24h 加一秒不可用，读取与失败回退均不刷新原时间。恢复记录的上次进程单调时钟值原样保留，但不与新进程单调起点比较；同进程新证据继续检查单调年龄，运行级墙钟异常暂停由 #51 负责。
- 日历已知冲突跨请求、消费市场及重建保留；来源重新返回原正常值不会删除冲突。历史字段冲突也跨需求和重建保留，其他证券及未受影响字段保持独立。显式 refresh 发布新冻结版本，不修改已交给消费方的旧合同值。
- `baostock_quota` 按北京时间自然日原子占用，每日官方五万次。登录、初始日历/历史请求、真实 SDK 后页请求在 SDK 调用前独立提交；失败不退还。`49999 → 失败请求占满 → SQLite/Adapter 重建仍拒绝 → UTC 16:00 北京跨日重置` 已覆盖。提交失败或回执不确定时不给 SDK 放行。
- BaoStock 0.9.4 真实 `ResultData` 恰 2000 行时，SDK 遇 None/EOF 会保留 error_code=0 并返回 False。适配器要求后页页码推进才接受完整终止；None、EOF、显式错误码及异常均返回来源失败，不能把前页当完整响应。页码推进的合法空尾页仍接受，分页失败也占持久额度。夹具仅替换 SDK transport；未迁回旧自研帧协议。
- 新表将 DB8 演进为 DB9；原任务、账本序列化字段未改。已只读核对 #51 分段配置的 IDENTITY_FIELDS，仍为顶层 format/configuration_version/database_version/instance_id；DB9 保留 configuration_version=1，允许追加分段表。公开存储测试证明带分段表的 DB9 可开、改回 DB8 仍拒且保文件。普通 open/init 严格检查身份、精确表集合、列、缓存键/payload/类别和额度日期/计数，拒绝 DB8、伪改版本及错配且保留原字节。没有隐式升级；显式 DB8→DB9 迁移留给 #54。

## TDD 与实际检查

已观察的 red → green：服务重建缓存注入 TypeError → 日历持久回退通过；历史重建得到空 bars → 原窗口复用通过；缺失持久 quota 方法 → 跨日额度通过；真实 2000 行 None/EOF 被误当成功 → 完整终止校验通过；非法缓存/额度记录普通 open 未拒绝 → 拒绝且保文件通过。后续用例覆盖持续冲突、原证据修订、独立事务和驱动层提交失败/不确定。

使用主项目 `.venv\Scripts\python.exe`、`ruff.exe`、`ty.exe`，ty 明确 `--python C:\Users\zhang\Downloads\trading\.venv`。最终根目标为 `contracts core pools factors market market_rules portfolio execution_rules terminal storage acceptance app tests`。

| 实际执行命令 | 结果 |
| --- | --- |
| `ruff check <根目标>` | 通过 |
| `ruff format --check <根目标>` | 通过，121 个文件格式正确 |
| `ty check --python <项目虚拟环境> <根目标>` | 通过 |
| `pytest tests/modules/market tests/modules/test_market_cache_storage.py tests/modules/test_sqlite_storage.py tests/modules/test_storage_initialization.py tests/modules/test_storage_schema_integration.py tests/contracts/test_sqlite_storage.py -q` | 120 passed，5 subtests passed |
| `pytest -q` | 733 passed，8 failed，44 subtests passed，1 个既存 Starlette/httpx 弃用 warning；见下节 |
| `ruff check backend` | 108 项既存基线问题，未修改旧代码 |
| `ruff format --check backend` | 43 个文件需格式化，12 个格式正确，未修改旧代码 |
| `ty check --python <项目虚拟环境> backend` | 通过 |
| 共享 `verify_architecture.py .` | 通过，80 个根 Python 模块，contracts/core 与模块导入方向符合规范 |
| clean-core `python -m unittest tests.core.test_replacements tests.core.test_workflow -q` | 16 tests，OK；该虚拟环境不含第三方实现依赖 |
| `git diff --check` | 通过 |

最初 clean-core 命令额外误列不存在的 `tests.core.test_lifecycle`，产生 ModuleNotFoundError；纠正为存在的替换与工作流边界后 16 项通过。没有把未运行的生命周期测试报成通过。

## 主代理需处理的越界测试与后续工作

Full pytest 的八个失败全部位于 `tests/core/test_buying.py::test_db8_has_matching_versions_and_old_formats_are_preserved_on_rejection`，第 580 行硬编码 `DATABASE_VERSION == 8`，第 582 行 SQL 身份期望 `(8,)`，第 585 行 TOML replace 也硬编码 8。DB9 新库行为符合本任务；该文件超出 sidecar 明确的 market/storage 测试写入范围，未编辑。主代理需将新库断言更新为 DB9、替换字符串使用 DATABASE_VERSION，保留旧版本拒绝参数，然后重跑 full pytest。这次 full pytest 不能描述为通过。

主代理还需接入上述 app 注入接口，#54 负责显式迁移。未运行在线行情覆盖、真实登录、实机交易或账户验收；离线测试不代表生产准入。

用户随后确认 #51 尚在最终检查、主 tip 稳定且允许先提交独立版本，注入由 #52 接收；本记录不等待 #51 或提前合其未提交变化。新增分段头字段用例后相关测试重跑 120 项通过；full pytest 是此前版本的实际结果，新增用例未在 full suite 重跑。
