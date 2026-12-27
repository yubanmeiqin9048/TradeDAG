## HTTP 接口归属

新增 HTTP 路由放在 `src/tradedag/http/routes/` 对应业务文件，在 `src/tradedag/http/routes/__init__.py` 汇总并由 `src/tradedag/http/app.py` 挂载注册。内核、平台、业务领域、插件宿主与 `tradedag-sdk` 均不反向导入 `tradedag.http`、FastAPI 或 Starlette。参见 [ADR-0016](docs/adr/0016-centralized-http-api.md) 与 [ADR-0036](docs/adr/0036-v3-modular-architecture.md)。

## 宿主测试约定

- 仅初始化、重开持久化、备份恢复、生命周期装配与宿主集成契约测试按需调用真实 `WorkbenchDatabase`、`open_workbench()` 或启动独立进程；非插件发现用例传入 `plugins=()`，临时测试库传入 `synchronous="OFF"`。
- 宿主集成测试推进模拟时钟后，通过 `scheduler_wake` 主动唤醒后台调度；断言精确时刻时固定轮次等待时钟（`advance_clock=False`），避免墙钟盲等与竞态。
- 异步测试等待断言所需的业务结果。请求返回、轮次 `running`、首条事件或集合非空不代表目标操作已完成。备份前按目标键确认写入已提交；轮询使用单调时钟总截止、每次新开短读事务，超时报出最后状态。验证“未发生”前先同步相关后台任务。
- 前端标签和占位符可能先于数据渲染。用 `findByText` 等待目标值，或在 `waitFor` 内重新查询并断言标签对应的值，不在找到标签后立即同步断言异步内容。
- 后台线程可能在两次断言之间再次读取替身。切换多字段输入时避免暴露有效的中间态，优先一次替换完整响应；保持目标输入直到验证结束或消费者停止。
- 排查偶发失败时，先单跑用例（pytest `-n 0`、Vitest `--no-file-parallelism`），控制替身响应顺序复现，再用默认并行配置回归。不要用固定延时、失败重跑或关闭并行代替同步。
- 同一入口的隔离探针与启动脚本检查共用一次进程启动及虚拟环境准备，各子进程和探针使用独立临时配置目录与数据目录（隔离 `HOME`/`USERPROFILE`/`LOCALAPPDATA` 与 `--data-dir`）。
- 前端不依赖 DOM 的纯逻辑测试在首行标注 `// @vitest-environment node`。

## 验证

- 验证前在宿主虚拟环境中运行 `ruff --version` 和 `ty --version`，与 `pyproject.toml` 的 `dev` 依赖锁定版本核对。不一致时先运行 `python -m pip install -e ./packages/tradedag-sdk -e ".[dev]"` 同步，再执行检查。若本地 Python 与 `.github/workflows/checks.yml` 不同，对相同检查目标另跑 `ty check --python-version <CI 的 Python 主次版本>`（如 `3.14`）；这不能替代在对应解释器上运行测试。
- 修改宿主或 SDK 的 Python 代码后，在项目虚拟环境中运行 `ruff check packages/tradedag-sdk/src src tests examples`、相同目标的 `ruff format --check` 和 `ty check`；工作树共用虚拟环境时为 ty 显式指定 `--python`。优先修正类型和接口，必要的检查豁免须说明具体原因。
- 修改插件加载框架（`src/tradedag/plugin_host/`）或公开 SDK（`packages/tradedag-sdk/`）时，查看[通用插件安装与开发指南](docs/plugin-development.md)，并在宿主根目录对本地插件运行 `python -m tradedag_sdk check plugins/<id>`（或 `tradedag-plugin check plugins/<id>`）。
- 行为变更运行相关 `pytest` 测试；影响共享模型、成交规则、存储或任务生命周期时，运行完整测试 `pytest -q`。
- `web/static`、`web/openapi.json` 和 `web/src/shared/api/schema.ts` 为构建生成产物并已由 `.gitignore` 忽略，**切勿提交到 Git**。修改后端 HTTP 接口或前端代码后，在本地运行 `npm --prefix web run contract`、`npm --prefix web run check`、`npm --prefix web test` 与 `npm --prefix web run build`；运行涉及静态资源托管或进程启动的 `pytest` 用例前，确保已在本地构建 `web/static`。Vite 清理范围只限 `web/static`。
- 启动或维护变更按当前需求与已确认规格核对 Windows / Linux 源码入口（`python -m tradedag`、`start-tradedag.cmd`、`start-tradedag.sh`）、Web 静态产物、新格式持久化/恢复和第三方许可证。实际检查与现场操作分别记录，阶段性交付产物不作为后续实现约束。
- 仅文档修改检查内容、链接和命令的一致性，无须运行产品测试。
- 交付时说明实际执行的检查及结果；未运行、失败或受环境限制的项目如实列明，不能将未执行的检查描述为通过。

## Agent skills

### Domain docs

This repo uses a single-context domain documentation layout. See `docs/agents/domain.md`.
