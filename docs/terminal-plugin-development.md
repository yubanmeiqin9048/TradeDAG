# 开发终端源码插件

从[最小离线示例](../examples/terminal_plugins/demo/__init__.py)复制一个目录到独立插件仓库，替换示例操作并实现[插件接口](../app/terminal_api/plugin.py)。示例不具备真实交易能力。源码交付和宿主职责见 [ADR-0002](adr/0002-host-owned-terminal-plugins.md)。

## 编写与验证

1. 以稳定插件身份命名目录，由 `__init__.py` 导出 `Plugin` 类。接口主版本使用已核对兼容性的显式值；不要引用宿主常量自动跟随升级。插件自身版本由插件仓库维护。
2. 声明配置字段并完成终端专属校验。构造与配置校验只处理本地配置，连接动作放在账户读取中，以便用户先启动工作台、后启动并人工登录终端。配置不用于保存登录密码，异常和日志不回显配置值。
3. 在下单或撤单的实际原生发送点调用 `context.before_send()`，随后立即发送；准备输入时不要提前申请许可。此位置只能由具体驱动判断，原因见 [ADR-0002](adr/0002-host-owned-terminal-plugins.md)。
4. 在插件仓库用原生传输替身测试账户核验、原单匹配、事实转换及不完整读取。可用 `ManagedSession(Plugin(config, clock), clock)` 接入宿主管理；公共串行、期限与关闭行为见[会话测试](../tests/test_terminal_session.py)。

在工作台源码根目录使用工作台虚拟环境检查插件目录：

```powershell
.\.venv\Scripts\python.exe -m app.terminal_api ..\trading-terminal\xiadan
# 可选配置 JSON 只含字段和值，不带 plugin_id 外层。
.\.venv\Scripts\python.exe -m app.terminal_api ..\trading-terminal\xiadan --config C:\本机配置\xiadan.json
```

声明检查不创建会话或操作终端，不能替代驱动行为测试。账户活动测试应覆盖原委托日与成交日不同、跨日同合同号、分页未完、截断和合法空表；只有完整覆盖请求区间的证据才能推进恢复。现金读取失败与身份或持仓读取失败分别测试，避免将有效卖出证据一并丢弃。

## 安装与更新

有额外依赖时，先按插件仓库的依赖文件安装到工作台 Python 环境，再复制整个插件目录到 `terminals/<plugin_id>/`。源码和驱动测试留在独立仓库，运行副本不纳入主仓库版本控制。

首次安装后重启工作台，在设置页选择插件、填写字段并保存；配置变化重启生效，然后连接已登录终端。人工交易使用手机或另一个客户端，避免与自动化同时操作同一个窗口。

更新时先停止工作台，把旧插件目录移到加载目录之外留作回退，再复制新的完整目录并重启。接口主版本变化时同时更新宿主和运行副本；不要将新旧文件叠加，也不要在运行中替换。

无法加载时先检查设置页报告的目录和脱敏原因，再运行上面的声明检查。重新连接应核验原账户并继续核对已有原单；已有数据与未决委托的处理依据见 [ADR-0001](adr/0001-extract-terminal-access.md)。

xiadan 的历史补采、表格完整性和现场验收分别由 [#156](https://github.com/yubanmeiqin9048/trading/issues/156)、[#157](https://github.com/yubanmeiqin9048/trading/issues/157)、[#158](https://github.com/yubanmeiqin9048/trading/issues/158) 跟踪。
