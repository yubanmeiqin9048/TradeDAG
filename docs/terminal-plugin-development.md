# 开发终端源码插件

插件只服务本工作台。作者在独立仓库维护 `插件身份/__init__.py`，显式导出继承 `app.terminal_api.plugin.TerminalPlugin` 的 `Plugin` 类。可复制[最小示例](../examples/terminal_plugins/demo/__init__.py)起步；示例没有真实账户或交易能力，不能用于交易。

## 作者实现的部分

- `plugin_id` 与目录名一致，使用小写字母开头的小写字母、数字和下划线；`name` 是显示名称，`version` 是插件独立版本（例如 `3.0.0`）。`api_version = 3` 显式声明已适配的接口主版本，不从宿主常量自动跟随，升级接口时必须检查兼容性再修改声明。
- `fields` 是 `ConfigField` 元组，支持 text/path/integer/boolean/choice，`default=None` 表示没有默认值。宿主补默认值并校验类型、必填及未知字段；`validate` 可补终端专属校验，不连接终端，也不把配置值写进异常或日志。配置不是密码保险箱，不采集登录密码。
- 构造函数接收 `config, clock`，只初始化资源引用；`account_id` 返回完整核验账户。`account(context)` 首次连接人工登录的终端并读取账户，再次调用可重连。不能启动终端、自动登录或把读取失败当成空账户。
- `send(request, context)`、`query(reference, context)`、`cancel(request, reference, context)` 返回[标准事实](../app/terminal_api/plugin.py)；成交数量是股、金额是元。核验账户、原委托日、合同号以及原单价量方向；回显仅是线索，不能当成受理或成交，未知结果不能补发。
- 实际下单或撤单前，驱动必须调用一次 `context.before_send()`，然后立即执行原生发送。不能在准备输入时提前标记；它会核对停止信号、总期限及关闭状态，过期或重复申请会抛异常。普通读取/准备阶段可使用 `check()` 与 `remaining()`。不能捕获许可异常后继续发送。
- `close()` 只释放资源，不退出用户终端。宿主先等待仍在运行的原生调用；驱动无需复制线程、锁、Future、迟到回报缓存或关闭等待逻辑。

## 检查与安装

在工作台源码根目录使用工作台虚拟环境，目录可以位于任意独立插件仓库：

```powershell
.\.venv\Scripts\python.exe -m app.terminal_api ..\trading-terminal\xiadan
# 可选：检查配置值 JSON（只含字段和值，不带 plugin_id 外层）。
.\.venv\Scripts\python.exe -m app.terminal_api ..\trading-terminal\xiadan --config C:\本机配置\xiadan.json
```

此入口和启动发现使用同一套校验，检查导出、身份、版本、完整方法签名及配置声明，不创建会话或触碰终端。通过不代表真实驱动语义正确。插件仓库应使用原生传输替身测试身份核验、原单匹配和事实转换，可通过 `ManagedSession(Plugin(config, clock), clock)` 复用宿主调用管理。公共执行行为由工作台的[会话测试](../tests/test_terminal_session.py)覆盖。

有额外依赖时使用插件仓库自己的依赖文件安装到共享环境，然后复制整个目录到 `terminals/<plugin_id>/`。主仓库忽略 `terminals/`，不建立子模块、不锁定插件 Git 提交。插件作者无需制作 wheel、entry point、改中央注册表或改前端页面。独立仓库可以自行使用 Git 标签发布版本。

首次复制后重启工作台，在设置页选择插件、填写字段并保存；配置变化重启生效，再连接已登录终端。更新代码时先停止工作台，把旧目录移到加载目录之外，再复制新的完整目录；不支持热重载。额外依赖共享环境，不提供隔离或自动安装。

工作台保留原来的 xiadan 身份、路径和资金账号配置，账户指纹算法及本地业务数据不变。缺失、不兼容或加载失败会显示插件目录和脱敏原因，不影响工作流编辑；已有未知委托与预占继续保留。插件只负责外部事实，本地资产归属、成交去重、预占及计划生命周期由工作台维护。

## 账户活动接口（主版本 3）

`activity(start_date, end_date, context)` 返回 `ActivityEvidence`，覆盖首尾日期在内的连续区间。账户、原委托日、成交日、原合同号、成交编号及带时区 `occurred_at` 必须来自可验证的原始记录。分页未完成、日期缺失或超出历史能力必须抛错或 `complete=False`，不能返回伪完整空集。宿主共享整表用于本地原单及人工成交归属。

`account` 的现金读取单独失败时，`available_cash` 与 `frozen_cash` 同时为 `None`，持仓及逐单冻结仍须完整。身份不符抛 `AccountIdentityError`，不能当成可重试读数抖动。`OrderFreeze.quantity` 必须包含外部人工卖单的剩余冻结股数，以区分冻结的成熟持仓与当日买入。全部原生调用继续使用公共串行槽及同一期限。

当前 xiadan 只提供已适配的当日整表，跨日请求明确失败；宿主离线历史恢复测试不代表真实终端历史页已实现。升级时必须同时更新宿主和运行插件目录，旧主版本不会加载。
