# Windows 便携目标和实机待验收

便携目标包括完整 Python（>=3.12、含 pip/标准库/Tcl 等终端适配所需组件）、项目运行依赖、后端迁移资源与已构建 React 前端。运行时不需要 Node；构建机需要 npm。使用可信官方 Python 完整目录和锁定的 Windows 对应架构 wheelhouse，在 PowerShell 执行：

```powershell
.\scripts\build-portable.ps1 -PythonRuntime 'C:\构建环境\Python' -Wheelhouse 'C:\构建环境\wheels' -OutputDirectory 'C:\发布\轻量交易'
```

构建目录必须不存在；脚本不会覆盖旧包。构建会检查 npm 安装、前端 build 和离线 pip 安装退出状态。wheelhouse 需包含 pyproject.toml 全部运行依赖以及构建 setuptools>=77；这是一项 Windows 后续实机目标，当前没有 Windows 包或实机通过证据。完整运行环境可重分发许可及文件完整性由构建者核对；不以 Linux 测试替代。

发布目录使用 `trading.cmd init` 显式初始化新数据目录，`trading.cmd serve` 启动管理核心。数据目录使用 `%LOCALAPPDATA%\LightweightTrading` 或已确认的 `TRADING_DATA_DIR`，与程序目录分离。升级流程为停机 → `trading.cmd backup` → 替换程序目录 → `trading.cmd migrate` → `trading.cmd serve`；按 CLI `--help` 核对实际参数。恢复使用 `trading.cmd restore --backup <备份目录>`，自动买卖关闭并先完成账户及逐笔归属补核。

以下各项在 `/api/acceptance` 的 terminal/portable 或 terminal/xiadan 清单分别待验收，真实证据通过 `/api/acceptance/evidence` 记录核验时间、版本、引用和中文说明。当前全部 pending，实际 XiadanTerminal 适配能力仍关闭；保存离线记录不能打开真实门禁。

- 中文、空格路径及数据目录读写权限；运行目录不可写场景。
- Python/依赖/前端完全打包后的本机启动；无全局 Python 和 Node 时运行。
- 端口占用、重复启动同一数据目录、浏览器刷新和退出有限等待；卡住终端时旧进程仍持目录锁。
- 升级前一致备份、迁移失败保留现场、旧备份恢复后逐笔补核，恢复不开自动开关。
- xiadan.exe 四类完整新鲜查询（账户资金、持仓、委托、成交）及历史覆盖；合同号与原委托日/实际成交日可靠关联。
- 各板块买入/卖出、受理/拒绝、部分成交/全部成交、撤单与成交交错及最终余量证据。
- 09:15/09:20/09:25/09:30/11:30/13:00/14:57/15:00 现行端点；09:25间隙、午休的缓存、拒绝或延后受理及独立报价定价证据。
- 发送前/可能发送后/查询中断和重启；未知结果保留预占，不自动重发，人工核对后明确范围恢复。

沪深主板、创业板、科创板和北交所分别记录身份、行情、规则和终端证据。股池开盘字段单位/参考价，BaoStock 日期覆盖刷新及历史停牌、独立现金分红/送转/配股样例、北交所覆盖，TDX 源时刻/盘口/边界/停牌与授权均独立待在线验收。xmtdx 仅参考，未复制或改写其源码。
