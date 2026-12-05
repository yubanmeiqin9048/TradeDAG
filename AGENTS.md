## 编码约定

- Python 版本以 `pyproject.toml` 的 `requires-python` 为准，新增语法和依赖须兼容声明的版本；非特殊情况只声明依赖包名，不锁定版本范围。
- 使用四空格缩进。局部修改沿用文件已有的引号、换行和排版风格。
- 文件、函数、变量使用 `snake_case`，类使用 `PascalCase`，常量使用 `UPPER_SNAKE_CASE`；名称体现业务含义。
- 新增或修改的公共函数、跨模块接口补充参数和返回值类型；容器使用 `list[T]`、`dict[K, V]` 等内置泛型。
- 导入按标准库、第三方库、项目模块分组；不使用通配符导入。
- 路径操作使用 `pathlib.Path`，文本读写显式使用 UTF-8，字符串插值优先使用 f-string。
- 项目自行发起的 HTTP(S) 请求统一使用 `httpx2`，集中在行情或来源适配模块；`urllib.parse` 可继续用于纯 URL 解析和编码。

## 中文注释与文档字符串

- 新增或修改的注释、docstring、CLI 帮助和面向用户的错误说明使用中文；标识符、产品名、协议名和工具指令保留原文。
- 有实质内容的新模块说明职责；公共类和公共函数说明调用契约。简单且含义明确的私有辅助函数无需机械补注释。
- docstring 使用三双引号，起止引号各占一行；需要参数、返回值或异常说明时，统一使用 `:param name:`、`:return:`、`:raises ExceptionType:`。
- 优先解释业务原因、百分比口径、金额与数量单位、日期范围、阈值是否包含等号、空值和失败语义。
- 数据结构的非显然字段说明含义和单位，已有类型注解不再机械复述。对外 Pydantic 字段使用 `Field(description="中文说明")`，让说明进入 JSON Schema / OpenAPI。
- 普通注释放在相关代码上方。实现变化时同步修改失效注释；延期事项说明原因与后续处理条件，不保留无上下文的 TODO 或注释掉的旧代码。

## 测试编写规范

- 单元测试直接验证纯逻辑方法；需要插件或运行态实例时，仅设置被测方法所需最小状态，并在存储、网络、终端、时钟等 I/O 边界注入内存替身（如 `tests/memory_uow.py` 的 `MemoryUnitOfWork`、`httpx2.MockTransport`）。
- 仅初始化、重开持久化、备份恢复、生命周期装配与宿主集成契约测试按需调用真实 `WorkbenchDatabase`、`open_workbench()` 或启动独立进程；非插件发现用例传入 `terminal_plugins=()`，临时测试库传入 `synchronous="OFF"`。
- 宿主集成测试推进模拟时钟后，通过 `scheduler_wake` 主动唤醒后台调度；断言精确时刻时固定轮次等待时钟（`advance_clock=False`），避免墙钟盲等与竞态。
- 同一入口的隔离探针与启动脚本检查共用一次进程启动及虚拟环境准备，各子进程和探针使用独立临时配置目录与数据目录（隔离 `USERPROFILE`/`LOCALAPPDATA` 与 `--data-dir`）。
- 新增测试须兼容 `pytest-xdist` 并行执行（使用独立临时目录和动态端口，不共享可变全局状态）；前端不依赖 DOM 的纯逻辑测试在首行标注 `// @vitest-environment node`。

## 验证

- 修改宿主 Python 代码后，在项目虚拟环境中运行 `ruff check app contracts execution_rules factors management market portfolio scheduler storage web/__init__.py main.py tests`、相同目标的 `ruff format --check` 和 `ty check`；工作树共用虚拟环境时为 ty 显式指定 `--python`。优先修正类型和接口，必要的检查豁免须说明具体原因。
- 修改终端插件、插件加载或 `app.terminal_api` 时，查看[插件安装与开发指南](docs/terminal-plugin-development.md)。`xiadan` 实现和协议测试由 `terminals/xiadan/` 独立仓库维护，在宿主虚拟环境中按插件 README 运行检查。
- 行为变更运行相关 `pytest` 测试；缺陷修复优先补充能复现问题的用例。影响共享模型、成交规则、存储或任务生命周期时，运行完整测试 `pytest -q`。
- 网络请求测试替换传输层，验证响应校验、超时、压缩及错误脱敏；普通测试不依赖真实外部服务或凭据。
- Web 修改运行 `npm --prefix web run check`、`npm --prefix web test`、`npm --prefix web run build`，提交 `web/static` 产物；Vite 清理范围只限 static。
- 启动或维护变更按当前需求与已确认规格核对 Windows 源码入口、Web 静态产物、新格式持久化/恢复和第三方许可证。实际检查与现场操作分别记录，阶段性交付产物不作为后续实现约束。
- 仅文档修改检查内容、链接和命令的一致性，无须运行产品测试。
- 交付时说明实际执行的检查及结果；未运行、失败或受环境限制的项目如实列明，不能将未执行的检查描述为通过。

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues. See `docs/agents/issue-tracker.md`.

### Triage labels

Triage uses the default label vocabulary. See `docs/agents/triage-labels.md`.

### Domain docs

This repo uses a single-context domain documentation layout. See `docs/agents/domain.md`.
