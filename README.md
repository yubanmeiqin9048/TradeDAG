# 本机 A 股交易工作台

Windows 单账户工作台。按[工作台规格 #116](https://github.com/yubanmeiqin9048/trading/issues/116)，从外部策略候选或交易单元持仓出发，保存工作流、观察轮次和公式快照，再核对固定计划、原单、逐笔成交和预占。**空本地库不代表空账户；新图没有提交授权。**

## 安装与启动

Windows、Python 3.12 或更新版本。在源码根目录的 PowerShell 中运行：

```powershell
py -3 -m venv "$env:LOCALAPPDATA\tradingworkbench-venv"
& "$env:LOCALAPPDATA\tradingworkbench-venv\Scripts\python.exe" -m pip install -e .
.\start-trading.cmd
```

只启动工作台不需要终端插件。需要接入交易终端时，先按[插件安装指南](docs/terminal-plugin-development.md#安装与更新)准备本机插件和依赖，再启动工作台。

在浏览器中打开 <http://127.0.0.1:8765>。默认数据目录是 `%USERPROFILE%\.config\tradingworkbench`。启动脚本优先使用上面创建的用户虚拟环境，也支持现有的项目 `.venv`。如果程序目录被 Windows 标为低完整性，请使用用户虚拟环境，以便 Python 写入用户数据目录。

可用 `--data-dir` 指定本机数据目录，用 `--port` 选择未占用的回环监听端口。已有 `web/static` 产物，无需启动 Node。调试或使用其他虚拟环境时，可用其 `python.exe main.py` 进入同一正式入口。退出使用 `Ctrl+C`，等待进程结束。不要删除目录同级的 `.目录名.workbench.lock`，锁随进程退出释放。

首次从空目录启动时会创建配对的 `workbench.json` 和 `workbench.sqlite3`，重启时继续使用这一对文件。已有数据可用 `--data-dir` 指定原目录，例如 PowerShell 命令 `.\start-trading.cmd --data-dir (Join-Path $PWD 'config')`。已有工作台的原 xiadan 路径和核验账号可转换为插件配置；数据库版本 1 或 2 原子升级至 3，保留单元归属、账本、预占、账户绑定和原单关联。旧版本保存的筛选条件与公式引用不再兼容当前格式，相关修订和历史结果需要重建。更早的旧系统配置、数据库及 Python 选股代码仍不做兼容迁移。

## 从设置到核对

1. **设置**：gushi 填不内嵌凭据的 HTTPS API 根地址，令牌单独设置；eltdx 使用 SDK 默认主机或显式 `主机:端口`，不用凭据。终端表单由已发现插件声明；xiadan 填本机 `.exe` 绝对路径和完整资金账号，用于核验原账户，不采集登录密码。保存配置、安装或升级插件后重启。人工启动并登录终端，再点击“连接／重新连接”；可先开工作台再登录终端，无需再次重启。连接成功继续核对未决原单，不补发未知操作。配置和备份包含必要连接信息，gushi 令牌不回显。状态页刷新仅显示最近证据，终端连接按钮才主动核验账户。
2. **交易单元**：读取真实账户证据后，先设账户费用规则（未设不当作零），再创建单元、选择名额和资金分配规则。现金与持仓批次从未分配资产预览并确认归属。相同证券的不同单元不合并，不把其他单元的现金或可卖量当作本单元的资产。
3. **公式与工作流**：公式库初始化时从 `factors/samples.py` 写入 5 个基础筛选、13 个行情技术、2 个形态信号、3 个持仓条件公式，共 23 份可编辑定义。因子规则全部使用通达信公式，已有库打开时不自动重写定义。试算不保存、不下单。工作流以来源或持仓节点起步，显式连接集合、过滤、排序、截取与买卖节点。整图校验后保存；遇修订冲突应重新载入，不覆盖他人更改。
4. **运行**：分开核对运行/暂停、单图提交授权、节点人工/自动确认。用已保存的修订触发轮次，查看节点完整成员和历史公式快照。人工确认只针对一张未过期的固定计划；不允许在确认请求中改价、数量或费用。凭据已配或工作流运行成功均不表示券商已受理。
5. **执行与账本**：沿批次、计划、原单、逐笔成交和核对证据查看稳定身份。发送超时不重发，撤单回显不释放余量，缺成交明细需保留预占。重启关闭全部图的提交授权，中断旧轮、使未发计划失效，不补跑错过的格点；未决原单仍按原身份核对。

## 交易终端插件

当前工作区的 `xiadan` 插件在 `terminals/xiadan/` 独立 Git 仓库中维护，工作台直接从该目录加载。主仓库不跟踪 `terminals/`；仅检出主仓库也能启动工作台，但需要另行放入插件才能使用终端功能。安装、更新和验证见[终端插件安装与开发指南](docs/terminal-plugin-development.md)。

工作台启动时发现并校验源码插件，只为选中的插件建立一个会话。插件与工作台同进程运行，串行调用、超时、迟到回报与关闭等待由工作台负责。插件缺失、加载失败或接口不兼容时，仅限制终端功能，保留未决委托和预占。插件的具体操作和限制以 `terminals/xiadan/README.md` 为准。

## API 与开发

正式路径前缀 `/api/workbench`。接入步骤和决策索引见[接口使用说明](docs/workbench-contract.md)；`python -m management.workbench_api` 输出当前 OpenAPI 合同。终端配置和重连接口为 `GET/PUT /terminal`、`POST /terminal/connect`。写操作需同源 `Origin` 和非空 `Idempotency-Key`，失败直接返回 `Problem`。

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
$targets = 'app contracts execution_rules factors management market portfolio scheduler storage web/__init__.py main.py tests'.Split(' ')
.\.venv\Scripts\ruff.exe check @targets
.\.venv\Scripts\ruff.exe format --check @targets
.\.venv\Scripts\ty.exe check --python .\.venv\Scripts\python.exe @targets
.\.venv\Scripts\python.exe -m pytest -q
npm --prefix web ci
npm --prefix web run check
npm --prefix web test
npm --prefix web run build
```

独立插件仓库另行运行驱动测试、Ruff 和类型检查，参见该仓库 README。工作台的离线测试只使用标准终端事实替身，CI 无需检出插件仓库或安装窗口驱动。

[三条离线主线](tests/test_workbench_journeys.py)通过 API 驱动真实业务和 SQLite，只替换时钟、原生传输和终端事实。[Windows 进程测试](tests/test_workbench_process.py)使用真实套接字和静态文件。离线验证不等于证明真实券商的窗口布局、历史查询、预提交或跨日撤单能力。

## 许可证与用途边界

- [eltdx 3.3.5 原文](third_party/eltdx-3.3.5-LICENSE.txt)：仅允许个人学习、数据接口与格式研究等非商业用途；禁止商业活动、production service、automated trading service、数据转售等。**本项目未声称获得额外授权，离线测试通过不授予生产部署或自动交易用途许可。**
- [exchange-calendars 4.13.3 原文](third_party/exchange-calendars-4.13.3-LICENSE.txt)：Apache License 2.0；本机 XSHG 日历超出数据覆盖时为未知，不按周几推断。
- 行情数据权利、gushi 服务条款、券商终端协议与所需授权各自独立。在用途、来源与账户证据未核实前，不连接正式现场。

## 账户采集与并行人工交易

账户快照最多复用 5 秒，页面读取保存结果并显示过期状态，可主动刷新。运行工作流或存在未决原单时，全账户委托及成交由统一任务采集；人工请使用手机或另一个客户端。人工成交按[归属决策](docs/adr/0003-external-manual-trade-attribution.md)自动归属，未分配资产页可查看分摊及规则计算费用。

宿主只有在账户活动证据完整覆盖中断区间且核对成功后，才恢复相关新委托；不能仅凭余额解除限制。当前 `xiadan` 已实现历史区间查询，但真实券商终端尚未完成本次改动的现场验收。
