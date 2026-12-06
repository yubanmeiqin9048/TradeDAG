# 本机 A 股交易工作台

Windows 单账户工作台。按[工作台规格 #116](https://github.com/yubanmeiqin9048/trading/issues/116)，从外部策略候选或交易单元持仓出发，保存工作流、观察轮次和公式快照，再核对固定计划、原单、逐笔成交和预占。**空本地库不代表空账户；新图没有提交授权。**

## 安装与启动

Windows、Python 3.12 或更新版本。在源码根目录的 PowerShell 中运行：

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\start-trading.cmd
```

只启动工作台不需要终端插件。需要接入交易终端时，先按[插件安装指南](docs/terminal-plugin-development.md#安装与更新)准备本机插件和依赖，再启动工作台。

在浏览器中打开 <http://127.0.0.1:8765>。默认数据目录是 `%USERPROFILE%\.config\tradingworkbench`。启动脚本固定使用源码根目录的 `.venv`。如果程序目录被 Windows 标为低完整性，项目虚拟环境无法写入用户数据目录，可用其他位置虚拟环境的 `python.exe main.py` 按同一入口启动。

可用 `--data-dir` 指定本机数据目录，用 `--port` 选择未占用的回环监听端口。已有 `web/static` 产物，无需启动 Node。调试或使用其他虚拟环境时，可用其 `python.exe main.py` 进入同一正式入口。退出使用 `Ctrl+C`，等待进程结束。不要删除目录同级的 `.目录名.workbench.lock`，锁随进程退出释放。

首次从空目录启动时会创建配对的 `workbench.json` 和 `workbench.sqlite3`，重启时继续使用这一对文件。已有数据可用 `--data-dir` 指定原目录，例如 PowerShell 命令 `.\start-trading.cmd --data-dir (Join-Path $PWD 'config')`。入口工作流使用新的数据库格式。打开旧整图数据库或其备份会报格式错误并保留原文件。需要试用新版时，用 `--data-dir` 指向另一个空目录。恢复当前格式的备份时，选择独立的空目录；完成后可用同一启动命令指定该目录。

## 从设置到核对

1. **设置**：gushi 填不内嵌凭据的 HTTPS API 根地址，令牌单独设置；eltdx 不用凭据，可填写 `主机:端口`，也可清空地址并保存以恢复 SDK 默认主机。终端表单由已发现插件声明；xiadan 填本机 `.exe` 绝对路径和完整资金账号，用于核验原账户，不采集登录密码。保存配置、安装或升级插件后重启。人工启动并登录终端，再点击“连接／重新连接”；可先开工作台再登录终端，无需再次重启。连接成功继续核对未决原单，不补发未知操作。配置和备份包含必要连接信息，gushi 令牌不回显。状态页刷新仅显示最近证据，终端连接按钮才主动核验账户。
2. **交易单元**：读取真实账户证据后，先设账户费用规则（未设不当作零），再创建单元、选择名额和资金分配规则。现金与持仓批次从未分配资产预览并确认归属。相同证券的不同单元不合并，不把其他单元的现金或可卖量当作本单元的资产。
3. **公式与工作流**：公式库初始化时从 `factors/samples.py` 写入 5 个基础筛选、13 个行情技术、2 个形态信号、3 个持仓条件公式，共 23 份可编辑定义。因子规则全部使用通达信公式，已有库打开时不自动重写定义。试算不保存、不下单。在画布中添加触发入口，用启动连线连接来源或持仓，再以数据连线连接集合、过滤、排序、截取和买卖节点。汇合所需的全部输入须由同一入口覆盖。保存时核对受影响入口；活动轮次保留接纳时的修订和公式快照。
4. **运行**：新入口默认暂停，恢复后可立即运行，也可设置交易日指定时刻或窗口内固定间隔。按北京时间对齐每个窗口的起点，忙时跳过，错过的触发不补跑。各入口分别设置最长轮次、实时结果和计划有效期，默认依次为 300、60、60 秒。入口总览查看下一次触发和当前轮次，选择历史轮次可查看当时的画布和结果。
5. **提交与计划**：每个入口独立决定是否允许新轮提交。顶栏可一次允许或禁止当前所有入口，不另设整图授权。新建或复制的入口默认禁止提交。禁止提交不会停止计算，但会使该范围内未发送的计划失效；重新允许只对新轮生效。暂停入口还会中断该入口的活动轮次。交易节点仍可选择人工确认或自动提交；待确认计划不预占资源，发送前重新核验。遇到重复或反向意图，可从跳过原因查看已有计划或未决原单。
6. **执行与账本**：人工确认针对一张有效的固定计划，也可取消单张未发送计划。已生成原单时，按原单身份核对或申请撤单。发送超时后继续核对，撤单回显和缺失成交明细均保留相应预占。重启后旧轮中断、未发送计划失效，所有入口恢复为禁止提交，可按整图或单入口重新允许。

## 交易终端插件

当前工作区的 `xiadan` 插件在 `terminals/xiadan/` 独立 Git 仓库中维护，工作台直接从该目录加载。主仓库不跟踪 `terminals/`；仅检出主仓库也能启动工作台，但需要另行放入插件才能使用终端功能。安装、更新和验证见[终端插件安装与开发指南](docs/terminal-plugin-development.md)。

工作台启动时发现并校验源码插件，只为选中的插件建立一个会话。插件与工作台同进程运行，串行调用、超时、迟到回报与关闭等待由工作台负责。插件缺失、加载失败或接口不兼容时，仅限制终端功能，保留未决委托和预占。插件的具体操作和限制以 `terminals/xiadan/README.md` 为准。

## API 与开发

正式路径前缀 `/api/workbench`。接入步骤和决策索引见[接口使用说明](docs/workbench-contract.md)；`python -m management.workbench_api` 输出当前 OpenAPI 合同。终端配置和重连接口为 `GET/PUT /terminal`、`POST /terminal/connect`。写操作需同源 `Origin`；交易命令（确认/取消计划、查询/撤销原单、补录证据）和手动触发另需非空 `Idempotency-Key`，失败直接返回 `Problem`。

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

## 账户采集与并行人工交易

启动、重连和交易日北京时间 09:00 完整核对账户，同日已经成功的启动或重连核对可满足每日要求。页面、工作流计算和计划预览读取保存结果。账户推算资源由核对基准、已确认成交和预占推算，实测快照保留终端采集时间。主动刷新和确认资产归属都会完整核对账户。

发单或撤单后约 2 秒开始核对原单，后续每轮结束后间隔 2 秒。账户内多笔原单共享委托和成交读取。人工交易请使用手机或另一个客户端，确认的人工成交按归属规则入账，可在未分配资产页查看分摊和规则计算费用。[按交易需求采集账户事实](docs/adr/0010-demand-driven-account-collection.md) · [外部人工成交归属](docs/adr/0003-external-manual-trade-attribution.md)

宿主在账户活动证据完整覆盖中断区间且核对成功后恢复相关新委托。`xiadan` 已通过真实券商终端的历史委托、历史成交和资金明细只读验收。宿主与插件需配套使用 API v7。验收范围及实测耗时见[账户取证与适配验收](docs/validation/2026-12-05-xiadan-account-evidence.md)。
