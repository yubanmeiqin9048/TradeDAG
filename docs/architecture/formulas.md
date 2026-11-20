# 当前公式库与常量试算

#120 接通 `WorkbenchRuntime.formulas`、独立 `FormulaService`、新库公式仓储、管理 API 和公式库界面。计算不访问行情、账户或终端，不执行 Python，不使用 `eval`。后续历史窗口和递推函数分别由 #121/#122 接入。

公式只有 UUID 稳定身份和单份当前定义。`PUT /api/formulas/{formula_id}` 完整校验后替换定义；无效保存保留旧定义。新建由调用方生成 UUID，重试复用此身份，相同当前定义重试返回原保存结果。没有公式发布版本、历史版本选择或升级入口。

## 文本与参数

支持中文标识符、`{注释}`、`变量:=表达式`、`输出:表达式`、分号、末尾单表达式、括号、正负号、四则运算、`= <> < <= > >=` 与 `AND OR NOT`。语句间必须分号，最后分号可省略；注释不嵌套。变量名区分大小写，逻辑词忽略大小写。优先级从高到低为一元正负号/NOT、乘除、加减、比较、AND、OR；同级二元运算从左向右。小数和科学记数法使用双精度。

参数显式声明 `name/type/default/minimum/maximum`；`type` 为 `integer` 或 `number`，上下界包含等号，所有值须有限。整数类型不接受小数、布尔值或文本。输出显式声明 `name/kind`；`kind` 为 `number` 或 `signal`。末尾单表达式使用唯一声明的输出名，不将最后一个中间变量猜作输出。多输出每次试算必须明确选择一个。

整份公式先检查语法、所有名称、重复声明、输出对应关系和循环依赖；允许无环前向依赖。通过后只对所选输出的依赖闭包求值，未选合法输出的除零不影响选定输出。比较/逻辑返回 0/1，有限非零为真，信号最终结果严格是 0 或 1。AND/OR 两侧都须有效，不用逻辑短路掩盖数值错误。除零、溢出、非法信号、复杂度过高各有明确诊断。

本阶段所有函数调用、行情和持仓输入均拒绝；不静默删除绘图或其他不支持语法。保留的最终函数集合为 REF、MA、EMA、SMA、HHV、LLV、SUM、COUNT、CROSS、IF、ABS、MIN、MAX、LAST_VALUE，没有扩大白名单。四组样例由后续票在函数可用后按最终原文接入。

## 管理资源

| 操作 | 接口 |
| --- | --- |
| 分页/归档筛选 | `GET /api/formulas?offset=0&limit=50&archived=false` |
| 当前定义读取/保存 | `GET/PUT /api/formulas/{formula_id}` |
| 归档/恢复 | `PATCH /api/formulas/{formula_id}`，正文 `{"archived":true}` |
| 草稿整份校验 | `POST /api/formulas/validate`，正文为定义 |
| 草稿试算 | `POST /api/formulas/trial`，正文为 definition、output、parameters |
| 已保存定义试算 | `POST /api/formulas/{formula_id}/trial`，正文为 output、parameters |
| 预设列表/保存 | `GET /api/formulas/{formula_id}/presets`；`PUT /api/formulas/{formula_id}/presets/{name}` |
| 应用预设 | `GET /api/formulas/{formula_id}/presets/{name}/parameters`，返回独立参数副本 |
| 引用位置 | `GET /api/formulas/{formula_id}/references` |

试算返回选定输出、类型、未舍入值和完整实际参数；省略实际参数时补声明默认值。预设必须包含每个参数，不隐式补默认值。定义改变后预设可能失效，应用时重新校验并明确拒绝，不悄悄改参数。归档只改变列表可选状态，仍保留定义、预设和稳定身份。

错误为 HTTP 422，包含 `diagnostic.code/message/line/column/field/output`。行列从 1 开始按字符计数；声明问题尽量指向文本引用处，无引用及请求结构错误指向第 1 行第 1 列，并提供声明字段路径。错误不回显原始请求值。公式库显示行列与原因，数值、信号和错误分别呈现；文件导入仅接受可读 UTF-8，文本上限 20000 字符。

当前没有接通工作流公式节点，因此引用查询返回空列表。#124 负责读取实际已保存引用、破坏性修改拒绝、同一短事务内的公式/工作流并发校验及轮次快照；本票不提前实现这些功能。

## 新库与集成

`storage/formulas.py:initialize_formulas()` 在已通过新格式身份校验的库中，以一个短事务幂等创建 `formulas` 和 `formula_presets`。不修改全局 schema 1，不调用旧迁移链；以后全局 schema 升级由集成者统一安排。`FormulaRepository` 使用工作单元公开的连接，业务服务不直接写 SQL，预设外键关联公式身份。SQLite 原生备份包含这两张表。

公共接线仅增加 Runtime 的公式服务创建/清理、管理路由注册及公式请求诊断分流、Workbench 导航/挂载。后续并行票合并保留各自接入，统一重建 `web/static`。正式入口仍为 `main.py`/`start-trading.cmd`，不调用旧 Core。没有新增依赖或改变第三方许可证。
