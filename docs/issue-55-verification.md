# #55 发行、旧路径退出与隔离切换验证

工作树 `C:/Users/zhang/Downloads/trading/.worktrees/issue-55`，分支 `codex/issue-55`。开始时 clean，HEAD 与集成 tip 均为 `1e8d612b1a9db3a58362173e24fe877c22a028d0`，指定基点 ancestry通过。提交前实际执行 `git merge codex/spec-38`，结果 Already up to date，最新集成 ancestry仍通过。DB12不变。

消费 AGENTS、ticket55、spec38/spec17、decision36/37、release-handoff-notes、final-regression-gaps、final-acceptance-additions、environment及 #53/#54 验证。按用户指定 implement-spec 原技能、缓存 TDD/tests/mocking 与 writing-for-agents实施，沿用已确认公共 CLI、Core、HTTP、SQLite、SDK/传输和进程测试边界。

## 实现与保留边界

- 显式发现15个根职责/资源包及子包、cli模块；安装入口 `trading = cli:main`，源码 `python -m cli`。依赖固定 eltdx3.3.5/BaoStock0.9.4，Python>=3.12和local-trading发行名保持。
- Web全部源码/tooling从frontend原样迁入web，静态资源在web/static。27个源码/原测试/配置文件与基点逐一内容比较一致（忽略Git工作树LF/CRLF转换）；仅package.json与vite.config.ts改变工具命令/输出。Vite只清static，src与源码index保留，开发/api代理保留。Node26测试标志同时传入Vitest worker，UI没有重设计。
- CLI资源只取web安装锚点，移除backend fallback。wheel收静态index/assets、storage.sqlite新格式迁移及许可证，排除tests/docs/node_modules/前端源码；删除backend/frontend旧源目录和旧trading入口，未保留转发类壳。清理前确认旧源目录没有数据库或config.toml，未删除用户数据。
- 便携脚本从web构建，用构建机已装build/setuptools/wheel先离线buildwheel，再pip从wheelhouse安装该wheel及依赖到app；不对本地源码触发隔离构建。复制可独立运行的Python，拒虚拟环境/已有输出和嵌入runtime的输出。trading.cmd保留%*，保存真实Python退出码，空格路径可用。
- 新增Linux/Windows最小根Python/Web/wheel CI；AGENTS、README、PRODUCT与部署文档同步当前命令、五页面、分段配置、双源、typed本地因子、DB12维护与单次切换。测试配置夹具原固定Windows路径改为按当前平台生成绝对路径，支持CI Linux加载合同。
- eltdx许可证原文件SHA256为 `d0f1591e1a3dabd56cf1c10f7a40d13d249f408e2c4160c0054d28d5da82fc79`，与主工作区SDK LICENSE原件完全一致。文件名含eltdx，保留原名 **ELTDX Non-Commercial Learning and Data Research License** 及全文；README/部署说明明确非商业学习研究及禁止production service/automated trading service等限制，未用旧rustdx MIT替代。

## 旧192用例业务断言核对

旧基线125个测试函数展开192用例，不能以删目录或新用例总数证明保留。按共享缺项逐个消费新公共断言，当前新tests基线690，#55补3个发行/配置边界用例，总693。原内部类、旧revision、旧TRADING别名、自研SDK帧和候选开盘优先口径按#38明确退出，其余业务保留如下。

| 旧业务测试范围 | 当前公开回归位置与具体观察 |
| --- | --- |
| API、tasks | tests/management/test_api.py、test_cli.py、test_database_version.py：五页面、本机Origin/Host/client、202原任务、重复/冲突、字段位置、版本/快照、超时查询、实际嵌套金额/证据、无终端可管理且秘密不暴露。test_api中的offline记录写入后SQLite重开仍可查，四市场和status能力全false。 |
| 股池、因子 | tests/modules/test_pools.py、test_factors.py、tests/core/test_buying.py：完整/空/待发布/失败/冲突、跨日、原序、只读统一输入、七因子公式与三态不短路、参数/加载/异常及原快照。开盘因子和排序改为统一行情同版本，取消候选自动回退。 |
| 买入、卖出 | tests/core/test_buying.py、test_selling.py、test_trading_regressions.py：预算/固定数量/费用/槽位/T+1/零股/竞价/单单规则。补齐非零过户费5.04、首次坏报价再均分900股、超单笔上限整计划阻断、3%>2%稳定排序与前日槽位、active sell占槽终态释放。test_automation.py双池6000现金竞争，即使b先接收仍a先4000预占，b不缩400股。 |
| orders、外部成交与恢复 | tests/core/test_reconciliation.py、test_recovery.py、test_external_reconciliation.py、test_selling_recovery.py、test_trading_regressions.py：unknown跨池/跨日重开、取消累计100股但缺逐笔保9000预占、坏side/重复fill/不完整history原子拒绝及坏审计持久、精确原委托身份、实际费用、独立resume。test_catch_up.py实际CLI restore后完整追补只核算一次，已反映外部身份不二加，仅清fully proven证券，先卖不能借后买。 |
| 自动化、日历/时钟 | tests/core/test_automation.py、tests/modules/test_scheduler.py、tests/management/test_api.py、tests/app/test_process_lifecycle.py：预览真实作用范围/代次、off→on旧任务零发送/预占、manual不能伪造pool_poll、未来格点/迟到边界/跨日/重启不补跑、卖出与跟踪独立、持久clock/calendar暂停与分范围显式恢复。#53已解决共享表对应缺项。 |
| 行情、BaoStock、实时quotes | tests/modules/market/test_calendar.py、test_history.py、test_realtime.py、test_retention.py、test_sdk_fixtures.py、test_quota.py、test_resources.py：双源补缺/冲突、原获取时间、服务及SQLite重建缓存、24h边界、三路5秒、五档/真实无挂单、单位/日期；真实ResultData恰2000行后的None/EOF/error/raise拒部分成功，失败占满49999→50000持久，重建拒绝且上海跨日重置，压缩/超时/清理脱敏。 |
| 终端、xiadan | tests/modules/test_terminal.py、test_terminal_win32.py及app生命周期：同会话串行、原文合同/前导零、空表/错误表/费用缺失、查询完整性、超时仍在途锁与迟到证据、关闭期限不假称成功。只用离线窗口/传输替身。 |
| config、deployment | tests/app/test_configuration.py、test_data_directory.py、test_maintenance.py、test_maintenance_versions.py、test_runtime.py、tests/modules/test_storage_initialization.py、tests/management/test_release.py：先选目录/禁止文件重定向/平台默认目录、新分段非法项与秘密脱敏、init不覆盖、错版本/不可写/独占、私有备份/forensic/guard与中断、DB12精确矩阵、恢复双关/暂停。旧别名优先级与旧迁移链按已决不兼容取消。 |

上表定位公共业务断言，#53/#54、交易回归及行情保留sidecar的历史细节分别见对应docs；其历史“缺项/未开始#55”不作为当前失败声明。当前未找到仍需迁入的共享final-regression-gaps业务遗漏。

## TDD与实际检查

新资源定位test先红：CLI返回backend/trading/static而非web/static；移除fallback后绿。目录选择/文件不能重定向/默认平台位置通过公共CLI及配置加载补回旧业务边界。首次Web工具运行暴露worker未继承Node标志，修正forks.execArgv后25项全绿；未改UI预期。

使用主`.venv/Scripts/python.exe`、ruff.exe、ty.exe，Python3.14.10 Windows；设置PYTHONUTF8=1/PYTHONIOENCODING=utf-8。根目标为acceptance/app/contracts/core/execution_rules/factors/management/market/market_rules/pools/portfolio/scheduler/storage/terminal/web/__init__.py/cli.py/tests，ty显式指定主Python。

| 实际执行 | 最终结果 |
| --- | --- |
| root ruff check、ruff format --check、ty check | 全部通过；format162个文件。 |
| full pytest -q | 最终693 passed、44 subtests passed、94.71秒；1既有Starlette/httpx弃用提示。测试夹具跨平台修正后75个相关用例及提交前完整复验均通过。 |
| Web check/test/build | 类型检查通过；6文件25用例通过；Vite构建1597模块，输出index及CSS/JS两资产。 |
| build --wheel --no-isolation | 成功；开发及便携构建均离线完成，固定SDK和许可证元数据齐全。 |
| 独立verify_wheel.py | 根包/cli/static/migrations完整，禁止目录零误收，固定SDK/Python/entrypoint通过；新增原eltdx许可证名和内容检查通过。 |
| 独立verify_architecture.py --final | 104个根模块通过，共享合同运行导入无环，旧包装退出。 |
| 独立verify_http_schema.py legacy→actual | API路径、嵌套请求字段/类型/必填/枚举保持；行为由pytest补充。 |
| 无实现依赖clean-core unittest | 22 tests OK；无八项实现依赖。 |
| 仓库外clean-core verify_complete_core.py | 20 passed/0 failed；逐一替换候选/因子/行情/终端，完整买卖核算、T+1、unknown跨日重开、空/缺历史及提交失败/未知组合；额外pytest/Pydantic/uvicorn等也不可导入。 |
| 仓库外clean-installed-runtime离线安装+verify_install.py | 所有根包与cli来自site-packages、旧trading不可导入；五页面/全部资产、API及资产404/Host403，两入口help0/invalid2、init/backup/migrate/restore0、空格路径/拒覆盖1、恢复双关且有账户暂停与来源通过。 |
| 独立便携build-portable.ps1及verify_issue55_portable.py | 从独立Python314目录复制runtime，项目wheel及运行依赖离线安装；含空格包路径从仓库外运行真实trading.cmd，参数与0/1/2退出码、维护往返/目录锁/拒覆盖、五页面资产/API404/Host通过。重复build已有目标按预期拒绝。 |
| 隔离单次切换 | fake旧目录持锁拒init，释放后旧格式仍拒且DB/config字节保留；独立新目录显式init/备份/迁移/恢复，双自动关且待核对。未装配Runtime、真实SDK或账户。 |
| git diff --check及文档/迁入核对 | 通过；本地链接、真实命令与新路径一致，27个Web原内容一致。 |

独立外部工具及必要构建日志在共享spec-38上下文，未作为产品导入，也不把整段全量日志提交到repo。wheel与便携目录留在忽略/仓库外验收路径；静态产物随源码提交。

## 环境失败与现场待验

初次默认npm缓存缺yallist包，即使提升仍缺；改用已准备的主`.windows-validation/npm-cache`后完全离线成功。Vite/esbuild沙箱父目录读取拒绝，按环境规则提升后测试/构建通过。提升构建产物在沙箱内读取受限，独立验收同样提升读取。初次便携验证器batch引号错误已修正，真实脚本参数和退出码验证通过。首轮新测试format差异已格式化后重验。没有把这些初次失败报告为通过。

未运行GitHub CI远端任务，未在Linux或Python3.12机器实际执行；兼容声明/CI配置保留，当前实测为Windows Python3.14.10。真实来源日期/覆盖/独立除权、逐市场规则、Windows实际查询/委托/撤单/恢复及便携机器现场均未验收。离线证据不开放production；未停用户进程、未操作真实账户或服务，未删除旧用户数据。源码旧路径退出与隔离演练完成，现场执行按[部署指南](deployment/windows-acceptance.md)。不push、不关票、不创建PR；fresh merger集成及两轴review由主代理安排。
