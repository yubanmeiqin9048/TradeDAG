# 新工作台结构与接线

#117 先打通独立生命周期和工作流的创建、命名与列表。图、公式、账本和执行的业务实现不在本票中。

| 职责 | 所有权与接线 |
| --- | --- |
| 工作流运行 | `core/workflows.py:WorkflowService` 当前拥有工作流/修订。后续加入触发、轮次、节点结果与授权，不委托旧 Core。 |
| 公式服务 | `core/formulas.py:FormulaService` 拥有当前公式、复制式参数预设和常量试算，见[公式合同](formulas.md)；公式节点引用检查由接入票补齐。 |
| 交易单元账本 | 后续独立模块拥有归属、现金、持仓批次、预占和费用。 |
| 执行与核对 | 后续独立模块拥有交易批次、固定计划、原单、成交及证据。 |

`contracts/workbench.py` 固定 UUID 身份链：工作流/整数修订 → 触发/轮次 → 节点结果 → 批次/计划 → 原单/成交；公式和交易单元独立。计划关联交易单元与贡献节点，持仓身份由后续账本模块以单元＋证券表达。身份类不是空业务表或完整状态机的替代实现。

`storage/workbench.py:WorkbenchStore.transaction()` 返回 `WorkbenchUnitOfWork`，公开 `connection` 供各职责的独立仓储使用；同一工作单元只在显式 `commit()` 时提交，其他退出全部回滚。业务服务决定写入和提交，API 不直接写表。跨执行/账本原子更新、公式引用检查与工作流保存必须使用同一短事务。网络、SDK、终端及等待必须放在事务之外。提交结果未知须按原身份重查，不能自动重新发业务动作。

schema 1 基础包含实例身份、工作流当前状态和历史修订三张表；公式服务在独立仓储初始化公式和预设表。全局 schema 升级由集成统一安排，升级只属于新基线，不调用旧 SQLite migration 链。配置为 `workbench.json`，库为 `workbench.sqlite3`，旧文件或身份不匹配均拒绝。备份使用 SQLite backup API，不复制运行中的数据库文件；恢复只允许新目录。

`app/workbench.py:WorkbenchRuntime` 装配真实新服务与存储，接收可控 `Clock` 和 `ExternalServices`。后者分别承载来源、行情、终端生命周期，业务适配合同由相应票在独立模块扩展；`status()` 只读本地状态，`close(deadline)` 仅在资源实际退出时成功。关闭先拒绝新管理请求，已接纳请求/外部资源退出前保留库和目录锁。状态失败仅输出固定文案，禁止传播 SDK/凭据异常文本。

`management/workbench.py:create_app(runtime)` 注册 `/api/workflows` 和 `/api/status`，FastAPI lifespan 启停同一运行装配，`main.py` 和 Windows 脚本共用此入口。后续票可在 `management/<业务名>.py` 定义独立路由注册函数，由集成者在本处统一接线。

`web/src/main.tsx` 渲染 `Workbench.tsx`，后续页面放独立组件，由集成者添加工作台导航。Vite 产物只写 `web/static`。旧 `App.tsx` 与旧业务模块暂留供后续退出，生产 bundle 不引用旧应用；不为旧 URL 保留别名。

主要测试入口是管理 API＋真实新服务＋隔离 SQLite；公开存储合同补充提交前失败/回执丢失、回滚、备份恢复测试，资源和时钟在既定外部边界注入。Windows 子进程验证真实入口、本机 HTTP、静态产物、独占和重开。
