# 交易工作流工作台

按 [实施规格 #116](https://github.com/yubanmeiqin9048/trading/issues/116) 从独立新目录建立的新生命周期。当前 #117 阶段支持工作流新建、命名、分页查询和重开持久化；工作流默认暂停、提交授权关闭。公式、图运行、交易单元与真实执行由后续票接齐，本阶段不能用于接管交易现场。

正式 `main.py`、Windows 源码脚本、管理 API 和 Web 静态托管共用新生命周期，不装配旧 Core 或旧后台生产者。仓库内旧业务模块暂供后续逐块替换，不是新入口的兼容模式。

## 安装与启动

仅支持 Windows，Python 版本以 `pyproject.toml` 为准（>=3.12）。从项目目录准备运行环境：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\start-trading.cmd --data-dir 'C:\本机数据\全新工作台目录'
```

浏览器打开 <http://127.0.0.1:8765>。源码脚本调用同一 `main.py`，使用随仓库提交的 `web/static`，运行时不需要 Node。默认数据目录为 `%LOCALAPPDATA%\TradingWorkbench`，与旧默认目录分开。数据目录必须在本机、位于程序目录之外；只有空目录可初始化，同一目录由操作系统锁独占。

## 新格式与当前操作

首次生成 `workbench.json` 和 `workbench.sqlite3`，格式身份 `trading-workbench`、schema 1，实例 UUID 必须匹配。配置只保存身份及监听地址、端口；修改端口后重启。默认监听 `127.0.0.1:8765`，端口限 1024–65535。

工作台可以创建、选取和重命名工作流，显示保存修订、暂停和提交授权状态；列表显示总数和北京时间更新时间。重命名需要读取时的修订，冲突时重新选择列表中的最新记录。设置与状态页明确显示 gushi、eltdx 和 xiadan 未配置；空本地库不表示真实账户为空。当前阶段没有连接凭据输入、运行或提交按钮，也不会构造真实连接。

管理资源为 `POST/GET /api/workflows`、`GET/PATCH /api/workflows/{workflow_id}` 和 `GET /api/status`。新建带 UUID `request_id`，相同请求重试不重复创建；命名带 `expected_revision`。写请求须携带与监听地址完全一致的 Origin；Host 和客户端也只接受本机地址。接口字段、状态和错误由后端校验。

新入口拒绝旧 `config.toml`、`trading.sqlite3`、旧备份及 Python 业务文件，不升级、删除或覆盖旧现场。只接受当前新基线；未来新 schema 升级须在对应实施票显式加入，不能借用旧迁移链。

新存储提供 `WorkbenchStore.backup_to` 与 `restore_to` 的公开维护合同：一致 SQLite 副本、新格式清单、实例身份及 SHA256 校验，恢复只允许全新目标目录。当前没有用户维护 API 或现场恢复入口；后续交付票将接齐。参见 [架构与接线](docs/architecture/workbench.md) 和 [Windows 验收边界](docs/deployment/windows-acceptance.md)。

## 开发与验证

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
.\.venv\Scripts\ruff.exe check app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py main.py tests
.\.venv\Scripts\ruff.exe format --check app contracts core execution_rules factors management market market_rules pools portfolio scheduler storage terminal web/__init__.py main.py tests
.\.venv\Scripts\ty.exe check --python .\.venv\Scripts\python.exe
.\.venv\Scripts\python.exe -m pytest -q
npm --prefix web ci
npm --prefix web run check
npm --prefix web test
npm --prefix web run build
```

工作树共享根虚拟环境时，ty 显式指定根目录的 `python.exe`。Windows 临时目录受 ACL 限制时，为 pytest 选择独立且全新的 `--basetemp`。前端构建只清理 `web/static`，前端修改须提交构建产物。

## 第三方许可与现场边界

保留 [eltdx 3.3.5 原许可证](third_party/eltdx-3.3.5-LICENSE.txt) 及 `pyproject.toml` 打包规则；原文包含非商业学习研究和 production service / automated trading service 用途限制。本阶段未改变该许可或声明新授权。

离线测试不验证真实 gushi/eltdx/xiadan、券商能力或账户起点。本阶段未执行部署、停机切换或真实账户操作；隔离记录见 [#117 验证记录](docs/deployment/workbench-117-validation.md)。
