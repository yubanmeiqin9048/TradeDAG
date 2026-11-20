# #120 公式库验收记录

日期：2026-11-20。工作树：`C:\Users\zhang\Downloads\trading\.worktrees\spec-116-ticket-120`，分支 `codex/spec-116-ticket-120`。开始确认干净并快进 #117，收口前再次快进 `codex/spec-116` 至 `16f2699462493f1063bea17b96bbc1a413f43c08`。

## 已执行检查

- Python 3.14.10，共享解释器 `C:\Users\zhang\Downloads\trading\.venv\Scripts\python.exe`；Node v26.13.1、npm 11.20.0、Vitest 3.2.7、Vite 6.4.6。
- `ruff check app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py main.py tests`：通过。
- 相同目标的 `ruff format --check`：187 个文件通过。
- `ty check --python C:\Users\zhang\Downloads\trading\.venv\Scripts\python.exe`：通过。
- 公式专项 `pytest tests/management/test_formulas.py tests/factors/test_formula.py tests/contracts/test_formula_storage.py -q`：38 个用例通过。
- 完整 `pytest -q --basetemp C:\Users\zhang\Downloads\trading\.windows-validation\spec116-ticket120-full-final`：844 passed，42 subtests passed，135.22 秒。包含真实 Windows 源码入口的隔离启动、HTTP/静态资源、目录独占及重开测试。仅有既有 Starlette TestClient/httpx 弃用警告。
- `npm --prefix web run check`：通过。
- `npm --prefix web test`：13 个文件、68 个测试通过；公式库新增 3 个交互用例。
- `npm --prefix web run build`：通过，构建只清理 `web/static`，生成 `index-BLg8rNGy.css`、`index-CzgWbZ_c.js` 及入口 HTML。
- `git diff --check`：通过。公式模块没有 `eval`/`exec` 调用；未增加依赖，既有 eltdx 第三方许可证保持不变。

## TDD 与失败后果

读取 tdd skill 及 tests.md、mocking.md，使用父规格已确认的公开边界。每个实现切片先观察红灯：缺失公式 API；非法保存/循环未拒绝；逻辑/末尾表达式及数值失败；参数与输出声明；预设/归档/草稿试算；前端组件及导入/预设交互；请求结构层诊断。各切片实现后转绿。

管理 API 测试使用真实 `WorkbenchRuntime`、公式业务/解释器和隔离 SQLite。验证当前定义重开、非法保存保留旧定义、严格参数和输出类型、预设复制、归档恢复、依赖闭包、行列错误与除零/溢出/非法信号。SQLite 驱动边界模拟提交前失败和提交后回执丢失，重开后按原 UUID 查询。公开仓储测试验证同库短事务回滚、幂等初始化及新格式备份恢复保留工作流/公式/预设。

pytest/ty 使用提升权限以访问共享解释器和独立临时目录。Web 依赖由本工作树目录联接复用现有 root `web/node_modules`，未安装或改依赖；初次沙箱运行因 realpath EPERM 失败，提升权限后全部通过，该失败为环境限制。首次缺失组件的红灯在权限问题解决后单独重现。

## 边界

只实现 #120 当前定义、显式参数/输出、常量解释器、复制式预设及最小界面。所有函数和行情/持仓输入当前明确拒绝；#121/#122 承接窗口/递推函数和四组最终样例。工作流公式节点引用兼容、实际引用查询及并发原子校验由 #124 接通；当前未接通公式节点，引用列表为空。

公式表由独立仓储在已识别的新格式单库中初始化，保持全局 schema 1，未使用旧迁移链。现有 Windows 入口和新生命周期接线一致，不使用旧 Core；未进行真实来源/行情/终端/账户验证、部署或切换。未在本机另外运行 Python 3.12；集成基线的 Windows/Python3.12 CI 结果由协调者提供，不记为本票新增代码已通过。
