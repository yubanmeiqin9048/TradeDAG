## HTTP 接口归属

新增 HTTP 路由放在 `api/` 对应业务文件，新路由组在 `api/application.py` 注册。业务、存储和共享契约不导入 HTTP 层。参见 [ADR-0016](docs/adr/0016-centralized-http-api.md)。

## 宿主测试约定

- 仅初始化、重开持久化、备份恢复、生命周期装配与宿主集成契约测试按需调用真实 `WorkbenchDatabase`、`open_workbench()` 或启动独立进程；非插件发现用例传入 `plugins=()`，临时测试库传入 `synchronous="OFF"`。
- 宿主集成测试推进模拟时钟后，通过 `scheduler_wake` 主动唤醒后台调度；断言精确时刻时固定轮次等待时钟（`advance_clock=False`），避免墙钟盲等与竞态。
- 同一入口的隔离探针与启动脚本检查共用一次进程启动及虚拟环境准备，各子进程和探针使用独立临时配置目录与数据目录（隔离 `USERPROFILE`/`LOCALAPPDATA` 与 `--data-dir`）。
- 前端不依赖 DOM 的纯逻辑测试在首行标注 `// @vitest-environment node`。

## 验证

- 修改宿主 Python 代码后，在项目虚拟环境中运行 `ruff check account app contracts execution_rules factors api market portfolio scheduler storage web/__init__.py main.py tests`、相同目标的 `ruff format --check` 和 `ty check`；工作树共用虚拟环境时为 ty 显式指定 `--python`。优先修正类型和接口，必要的检查豁免须说明具体原因。
- 修改插件加载框架或 `app.plugin_api` 时，查看[通用插件安装与开发指南](docs/plugin-development.md)，并在宿主根目录对本地插件运行 `python -m app.plugin_api check plugins/<id>`。
- 行为变更运行相关 `pytest` 测试；影响共享模型、成交规则、存储或任务生命周期时，运行完整测试 `pytest -q`。
- Web 修改运行 `npm --prefix web run check`、`npm --prefix web test`、`npm --prefix web run build`，提交 `web/static` 产物；Vite 清理范围只限 static。
- 启动或维护变更按当前需求与已确认规格核对 Windows 源码入口、Web 静态产物、新格式持久化/恢复和第三方许可证。实际检查与现场操作分别记录，阶段性交付产物不作为后续实现约束。
- 仅文档修改检查内容、链接和命令的一致性，无须运行产品测试。
- 交付时说明实际执行的检查及结果；未运行、失败或受环境限制的项目如实列明，不能将未执行的检查描述为通过。

## Agent skills

### Domain docs

This repo uses a single-context domain documentation layout. See `docs/agents/domain.md`.
