# #117 新生命周期隔离验证记录

日期：2026-11-20。工作树 `spec-116-ticket-117`，实现前干净，先快进到 `abc7c28`，交付前再次快进合入集成 `bd6db21`（含远端 master）。没有操作真实服务、账户、旧数据目录或停机切换。

## 环境与命令

Windows，共享根虚拟环境 `C:\Users\zhang\Downloads\trading\.venv`；Python 3.14.10，FastAPI 0.163.0，Pydantic 2.14.3，Uvicorn 0.54.0，pytest 9.2.0，Ruff 0.17.5，ty 0.0.104；Node 26.13.1，npm 11.20.0，Vite 6.4.6，Vitest 3.2.7。

运行目录为本票工作树。以下检查实际执行并通过：

| 检查 | 结果 |
| --- | --- |
| 根 `.venv\Scripts\ruff.exe check app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py main.py tests` | All checks passed |
| 同目标 `ruff format --check` | 179 files already formatted |
| 根 `.venv\Scripts\ty.exe check --python C:\Users\zhang\Downloads\trading\.venv\Scripts\python.exe` | All checks passed |
| 根 `.venv\Scripts\python.exe -X utf8 -m pytest -q --basetemp <隔离目录>/pytest-117-full-a --tb=short` | 806 passed、42 subtests passed，143.76 秒 |
| `npm --prefix web run check` | 通过 |
| `npm --prefix web test` | 12 个文件、65 项测试通过，8.01 秒 |
| `npm --prefix web run build` | TypeScript 与 Vite 生产构建通过，构建 1.56 秒；提交 `web/static` |
| `git diff --check` | 通过 |

隔离临时目录位于共享授权的 `C:\Users\zhang\.codex\visualizations\2026\11\20\01a1f8c9-6c98-7612-bbba-c34e04623ad1\spec-116-context` 下，每轮使用全新目录；测试和 ty 使用提升后的执行环境。默认系统 pytest 临时目录有 ACL 拒绝访问，沙箱内 TestClient 曾阻塞；这些运行不计作通过，已终止后改用独立目录和允许的执行环境。完整测试只有既有 Starlette/httpx TestClient 弃用警告。

## 行为证据

TDD 逐条先观察红灯，再最小实现：管理 API 新建/重开、请求去重与命名修订冲突、本机访问与脱敏、资源实际退出前持锁、新备份身份及恢复、Windows 实际入口、新工作台交互、管理请求排空。补充验证旧输入原件不变、新目录身份/缺件拒绝、真实 SQLite 提交前失败与提交后回执丢失。

管理 API 使用真实 `WorkflowService` 与新 SQLite，前端请求边界替身验证创建/命名/重载和未配置状态。Windows 子进程实际运行新 `main.py`、本机 HTTP 和提交的静态产物，并验证第二进程被目录锁拒绝、正常关闭后数据库可重开；Windows 脚本检查/参数转发也在完整测试内通过。

删除了已经退出的旧正式入口专属测试（旧入口创建/升级/恢复旧 Core）；相应行为由新入口测试和旧输入拒绝用例替代。其余旧模块测试暂保留，等待后续票逐块退出。新启动只生成新库身份、工作流与修订表，不建旧初始股池、不跑旧迁移、不导入旧 Python 业务文件。

`BLE001` 仅在外部资源 `status`/`close` 边界作带中文原因的两处豁免：捕获未知 SDK 异常并脱敏，或保持目录锁而不把退出异常误判为资源已关闭。未使用类型检查豁免。

## 交付边界

本票完成独立新生命周期、身份合同、短事务与工作流创建/命名最小切片。公式、图运行、调度、交易单元账本、下单核对、连接凭据管理、完整维护 API 和未来新 schema 升级由后续票接齐；当前无真实服务装配，不可接管交易现场。来源、行情、终端及账户状态明确未配置/未知。

新基线的公开存储备份/恢复通过；只恢复全新目录，不提供旧备份迁移。保留并核对 `third_party/eltdx-3.3.5-LICENSE.txt` 和打包规则，未声明获得额外用途授权。旧模块依赖仍在依赖清单中待后续退出，正式入口不导入旧生产者。

真实 gushi/eltdx/xiadan、券商预提交/历史查询、真实账户和停机切换：均未验证、未执行。未做完整三条交易主线性能/内存测试，这些属于后续集成验收；本票记录的耗时仅为上述自动化检查。
