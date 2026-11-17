# Windows 发行、停机切换与现场验收

当前入口 `trading` / `python -m cli`，数据库 DB12、配置身份版本 1。源码、wheel 和便携包共用同一入口，不保留旧 trading 包。以下构建和演练只在隔离目录完成；实际账户与旧交易进程的停机由现场操作人员执行。

最近的真实终端消息接口核验及用户补充的实盘历史成交截图见 [2026-11-16 现场记录](terminal-20261116.md)：模拟买入成交和两轮卖出撤单已确认；实盘页面已显示历史成交及分项费用，标准入口尚待接入完整导出、原委托日期和账户身份。

## 离线便携构建

构建机需 Node 26、已填充 npm 缓存，以及 Python >=3.12 的 build/setuptools/wheel。Wheelhouse 须含所有平台运行依赖及固定 eltdx 3.3.5、BaoStock 0.9.4。`PythonRuntime` 是含 python.exe 和 pip、可独立复制运行的完整 Python 目录；虚拟环境与缺 pip 的嵌入式目录不适用。目标目录须全新，不能嵌在 runtime 内。

```powershell
& .\scripts\build-portable.ps1 `
  -PythonRuntime 'C:\构建机\独立Python' `
  -BuildPython 'C:\构建机\工具环境\Scripts\python.exe' `
  -Wheelhouse 'C:\离线依赖\wheelhouse' `
  -NpmCache 'C:\离线依赖\npm-cache' `
  -OutputDirectory 'C:\发行\Lightweight Trading'
```

脚本先在 web 离线安装并构建，仅清 static；构建机用 `build --wheel --no-isolation` 生成项目 wheel，再从 wheelhouse 离线安装 wheel 到 app，避免对源码进行隐式隔离构建。复制 runtime、trading.cmd 与本说明，保留失败产物供排查；拒绝覆盖已有发行。`NpmCache` 可省略，此时用默认 npm 缓存。

从任意当前目录运行包内 `trading.cmd --help`、非法命令、含空格数据路径的 init/backup/migrate/restore。核对帮助退出0、非法参数退出2、已有现场 init退出1且字节不变、合法维护退出0；两入口行为一致。资源必须取自 app/web/static，生产机器不需要 Node。核对五页面、全部引用资产、API/不存在资产404和本机Host限制。源码及安装隔离验证事实见 [#55 验证记录](https://github.com/yubanmeiqin9048/trading/issues/55#issuecomment-6907797890)。

## 开发期旧现场的一次切换

1. 列出旧进程、旧自动调度、未决委托/撤单及真实账户历史证据。关闭旧自动买卖，停止接收新请求，等待在途操作；尚未关闭或证据不足时保留未知、预占和核对事项，不能认定已撤回。
2. 确认旧宿主进程和调度已退出，系统不会再发送旧动作。保存旧程序版本、配置与凭据的受保护副本、SQLite/WAL/SHM、验收记录和未决证据；核对备份可读。旧数据仍留在原路径。
3. 安装最终发行到独立程序目录。选择全新本机数据目录，执行 `trading.cmd init --data-dir 'C:\独立新现场'`；不要把旧库复制到新目录或运行旧链迁移。初始化遇旧现场须失败并给中文指引，原字节保持。
4. 在生成的分段 config.toml 填写经审核连接项，保留 format/version/instance身份；从管理 API 重新配置业务股池。新格式 init 与普通启动均不导入旧数据，新库不证明真实账户无原委托或持仓。
5. 确认旧执行器保持停止，启动唯一 `trading.cmd serve --data-dir ...`，仅监听127.0.0.1、单 worker。检查双自动关、未配置及未验收能力阻止交易；查询并详细处理真实外部未决和持仓归属，不自动接管原有持仓。
6. 分别取得下述独立验收证据后才明确核对并开启所需授权。证据不足继续暂停；回退须先完全停止新程序并保留新现场，不能让新旧执行器同时发送。

隔离演练使用假的旧字节和 DataDirectory 锁代替实际旧进程：证明持锁时新 init拒绝、释放后旧格式仍拒绝且字节不改、独立新目录初始化成功、重开双关；不启动真实行情或终端。新格式 backup/restore可演练现场保护，不能假称能恢复开发期旧备份。

## DB12 日常维护

停机、确认资源与目录锁释放后：

```powershell
& 'C:\发行\Lightweight Trading\trading.cmd' backup --data-dir 'C:\本机数据' --backup 'C:\本机备份\全新备份'
& 'C:\发行\Lightweight Trading\trading.cmd' migrate --data-dir 'C:\本机数据'
& 'C:\发行\Lightweight Trading\trading.cmd' restore --data-dir 'C:\本机数据' --backup 'C:\本机备份\完整备份'
```

普通启动仅接受 DB12。显式迁移只接受经过精确结构与记录合同校验的新格式 DB8–DB11；版本矩阵见 [#54 验证记录](https://github.com/yubanmeiqin9048/trading/issues/54#issuecomment-6907796926)。维护先私有备份，校验config与DB实例、版本、文件集合/size/hash，再替换；中断的 maintenance.json 保留并阻普通启动，勿手工删除以放行。坏备份不覆盖当前，损坏现场先保存原始 forensic字节。成功恢复后双自动关、账户暂停，保留任务、未知事实、审计、预占及行情缓存/额度。

备份后缺失成交需完整历史与原身份逐笔追补；同总量不代表无差异。补核成功后另行解除已证实范围暂停，clock/calendar按独立时间恢复接口核对。自动开关仍须当前范围预览和明确确认，历史格点不补跑。

## 独立现场证据

逐项记录实施版本、账户、证券/市场、日期覆盖、原始证据、复核人和结果：选股来源实际批次语义；eltdx/BaoStock 日期、开盘、五档/缺档、单位与独立除权样例；主板/创业板/科创板/北交所规则；Windows同账户查询/提交/撤单、合同原文及历史完整性；部分成交、超时、重启恢复；实际便携runtime和安装机器。来源成功与SDK声明不能替代独立验收，模拟/offline记录不开放生产能力。

eltdx上游 **ELTDX Non-Commercial Learning and Data Research License** 限制个人非商业学习研究，并禁止 production service、automated trading service 等用途；原文随发行保留。当前没有额外授权或真实现场验收通过声明。全部离线结果与现场待验项分别记录。
