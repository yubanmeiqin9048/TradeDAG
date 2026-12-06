# 终端插件安装与开发

工作台通过宿主的 [`app.terminal_api`](../app/terminal_api/) 加载源码插件，当前接口主版本为 **7**。本工作区使用 `terminals/xiadan/` 中的 `xiadan`。该目录本身是独立 Git 仓库，既是插件开发目录，也是工作台加载的目录。主仓库忽略 `terminals/`，因此只检出主仓库不会取得插件。`xiadan` 的依赖、驱动行为、测试和现场验收状态以 `terminals/xiadan/README.md` 为准。

## 安装与更新

1. 停止工作台。确认受信任的插件源码位于 `terminals/<plugin_id>/`；已有 `terminals/xiadan/` 时直接使用。新工作区需另行放入插件源码或检出其独立仓库。加载会在工作台进程内执行插件代码，备份和其他非插件目录应放在 `terminals/` 之外。
2. 在工作台源码根目录使用宿主虚拟环境安装插件依赖（如有）并检查声明。以 `xiadan` 为例：

   ```powershell
   .\.venv\Scripts\python.exe -m pip install terminals\xiadan
   .\.venv\Scripts\python.exe -m app.terminal_api terminals\xiadan
   # 可选配置 JSON 只含字段和值，不带 plugin_id 外层。
   .\.venv\Scripts\python.exe -m app.terminal_api terminals\xiadan --config C:\本机配置\xiadan.json
   ```

3. 启动工作台，在终端设置中选择插件、填写并保存字段。代码、选择或配置变化均要重启；在终端人工登录后，单击“连接／重新连接”。重新连接核验原账户并继续核对原单，不补发结果未知的操作。

在独立仓库中切换或更新版本前先停止工作台并保留回退版本；使用交付目录时，先将旧目录移出加载目录，再放入完整的新目录。接口主版本变化时要同步更新宿主和插件源码。无法加载时，先看设置页提供的脱敏原因，再运行声明检查。该命令不创建会话、不操作终端，只检查 4 项：导出的 `Plugin` 是 `TerminalPlugin` 子类、不是抽象类（实现全部终端能力）、`plugin_id` 与目录名一致、`api_version` 与宿主接口主版本匹配；提供 `--config` 时再校验配置值。方法签名和字段声明错误在首次调用或保存配置时表现为受限状态；检查通过不代表真实终端已验收。

## 实现与验证

从[最小离线示例](../examples/terminal_plugins/demo/__init__.py)开始，实现[插件契约](../app/terminal_api/plugin.py)。示例不具备真实交易能力。

1. 用稳定的 `plugin_id` 命名目录，由 `__init__.py` 导出 `Plugin` 类。显式声明已验证兼容的接口主版本，不引用宿主常量自动跟随升级。插件版本在插件仓库独立维护。
2. 声明配置字段与校验规则。构造和配置校验不连接终端；账户读取时才连接已登录终端。配置不保存登录密码，错误和日志不回显配置值。
3. 用 `context.before_send(dispatch, verify_identity=verify)` 同步提交下单或撤单的原生命令。`verify` 核验实际持有命令控件的交易窗口。下单的原单及预占已提前提交，宿主在只读事务内完成发送许可复核并在退出事务后调用 `verify`、二次复核及 `dispatch`，不持数据库锁等待外部窗口响应。最终发送许可复查通过后，并发暂停、撤销授权或重连不保证阻止本次发送；这些操作成功不表示原单未发送或已撤销，原单及预占继续按既定流程核对。准备输入和等待回显分别在许可之前及返回之后进行。发送结果未知时只核对原单。宿主串行、期限和关闭规则见 [ADR-0002](adr/0002-host-owned-terminal-plugins.md) 和[会话测试](../tests/test_terminal_session.py)。
4. 在插件仓库使用原生传输替身核对账户、原单身份、事实转换及不完整读取。账户活动测试应覆盖请求区间、跨日同合同号、原委托日与成交日不同、已知截断和合法空表；仅在证据覆盖请求区间时才能声明完整。完整核对通过 `reconciliation` 复用当日委托表，窗口查询与原单冻结使用同一份数据。现金、持仓或冻结读取失败时保留其他已核验事实。账户身份失配时抛出 `AccountIdentityError`。外部转入仅提交可核实的资金流水证据。交易职责和数据保留见 [ADR-0001](adr/0001-extract-terminal-access.md)。
5. `resources` 在同一串行槽取得活动与固定计划所需的现金或证券证据，并复用当日委托表核验冻结。未请求或读取失败的字段为空，真实零值或合法空表仍表示已核实。即使复制整张持仓表，卖出也只依赖目标证券的数量和冻结。

6. 原单跟踪通过 `activity` 读取委托和成交。连续历史无法证实时，可在 `ActivityEvidence.current` 返回独立核验的当日活动。宿主仅将该字段用于精确匹配的当日原单。依赖委托表核验资产冻结的插件应在 `ActivityEvidence.freezes` 返回已读数据，并实现 `reconciliation_from_activity`。发现异常时，该方法在串行槽内复用活动证据，补读资产及可核实的资金流水。

7. `CashTransferEvidence.occurred_at` 保留流水实际时间精度：有带时区时间时返回 `datetime`，仅有日期时返回 `date`，不得编造午夜时间。转入身份须跨查询范围和重启保持稳定。日精度转入与同日人工买入无法确定顺序时，宿主保留核对限制，避免改变现金归属。

工作台测试使用离线插件或终端事实替身，不要求安装真实插件。`xiadan` 测试随独立仓库维护，使用宿主的虚拟环境；在工作台根目录可单独运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -c terminals\xiadan\pyproject.toml terminals\xiadan\tests -q
```

窗口协议、历史完整性口径、Ruff 和类型检查命令见插件 README。离线测试不会连接真实终端；真实券商终端验收另行记录。
