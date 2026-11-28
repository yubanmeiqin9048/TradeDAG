# 条件路由、空结果与汇合：官方语义调查

研究日期：2026-11-28。对应 [成熟工作流的条件分支、跳过与汇合语义调查](https://github.com/yubanmeiqin9048/trading/issues/160)。这是设计输入，不是已接受的产品决定；只借鉴语义，不建议引入这些引擎，不讨论循环或交易动作重试。

## 结论与本项目基线

**推论：**值得借鉴的是三件相互独立的事：对成员作分类、选择本轮执行路径、判断汇合是否具备完整输入。它们不能统一解释为“条件为真就传数据”。尤其不能用没有收到消息、成功空集或计算失败代替“路径明确未选”。

**仓库事实**（基线 `73415b82b090314199fc9cb100ba80a40069034b`）：

- [Edge 与 NodeResult](../../contracts/workflows.py) 只有节点之间的依赖，没有结果端口；[运行器](../../scheduler/runner.py) 的单输入节点读取同一个父节点集合，扇出本身不作选择。[图校验](../../scheduler/graph.py) 只允许集合运算节点有多个同类型输入，禁止循环，买卖节点为终点。
- 运行器等待所有父节点离开 `waiting/running`，随后要求每个父节点均为 `succeeded/partial`，否则当前节点 `blocked`。`disabled` 不是可消费的未选分支；当前没有路由意义的 `skipped` 节点状态。`skipped_total` 表示不可计算成员数，不能挪作未选路径计数。
- [ADR-0005](../adr/0005-incomplete-formula-inputs.md)：部分成员不可计算仍交付其他有效结果并携带原因；非空输入全部不可计算阻断依赖；正常空输入和全部确定未通过可成功为空。[集合实现](../../scheduler/collections.py) 保留未知归属，差集的减数未知不能当作不存在。
- [ADR-0004](../adr/0004-atomic-workbench-state.md) 固定轮次修订与公式依据；[ADR-0006](../adr/0006-shared-source-publications.md) 允许完整来源快照合法为空，来源待发布与发布失败不能改写为普通空集。这些边界也应约束后续路由设计。

## 官方语义对照（事实）

“整组”在本文指一次候选集合或持仓集合；Airflow 的 TaskGroup 是任务组织概念，不等于本项目的集合。

| 维度 | n8n | Node-RED | Apache Airflow |
| --- | --- | --- | --- |
| 判断单位与结果出口 | If V2 对输入 item 逐个判断，返回 true/false 两个 item 数组；Switch V3 也逐 item 路由。整个集合若作为一个 item 的字段，才可能一次决定整组去向；这是数据封装的推论，不是自动组级分支。[N1]、[N4]、[N5] | Switch 对每个 message 判断并送往输出。数组可放在一个 message 中；Split 才把数组拆成带 `msg.parts` 的序列。整条消息与逐成员消息不是同一粒度。[R1]、[R2] | Branch 选择下游 task/task group 的 ID，控制任务是否执行，不直接切分集合。逐成员执行另用 dynamic task mapping；官方示例在 mapped task group 内按每个输入分支。[A1]、[A2]、[A3] |
| 单路、多路与默认出口 | Switch 可选首个命中或所有命中；Expression 返回一个出口索引。未命中默认丢弃，也可到额外出口或出口 0。[N1] | 默认检查所有规则，发往所有命中出口；可遇首个命中即停。`Otherwise` 只在此前规则均未命中时匹配，宜放最后；不配置它且全不命中，就没有下游消息。[R1]、[R3] | 返回一个 ID、多个 ID 或 `None`；默认路径由分支函数自己返回，`None` 表示不选择任何下游。错误 ID 抛异常，不能理解为未命中。[A1]、[A3]、[A5] |
| 未选、空与跳过 | If 的未命中端口可以是空数组；这份节点返回值本身没有 Airflow 式任务跳过终态。`Always Output Data` 产生一个空 item，和零个 item 不同；`Execute Once` 只处理首 item，不能当作对全组归约。[N4]、[N6] | 不匹配的出口不发消息；Switch 不为该出口发送“已跳过”记录。`payload=[]` 仍可是一条消息，不等于根本没有消息。序列模式的空出口也不会自动发完成标记。[R2]、[R3] | 未选的直接下游被标为 `skipped`，后继是否跳过由依赖规则决定。零长度 mapping 不生成实例，映射任务标为 `SKIPPED`；这是空映射的规定，不是任意任务返回空列表都跳过。[A1]、[A2]、[A5] |
| 错误与 false/未命中 | 通用设置区分停止、继续和错误输出。但所查 If V2 在 `continueOnFail()` 分支把出错 item 放入 false；Switch V3 则尝试把错误信息送到出口 0。必须审查具体节点，不能假定错误总有独立出口。[N4]、[N5]、[N6] | Switch 求值错误调用错误报告，不走 `Otherwise`；Catch 可处理向运行时报告的错误，只有日志的错误不一定可捕获。[R3]、[R5] | 分支决策异常与显式不选分开；非法返回类型/ID 抛 `AirflowException`，`None` 才是合法的全不选。失败不能通过“允许跳过”自动变成成功。[A5]、[A4] |
| 汇合等待 | Merge Append 等所有连接输入执行；Choose Branch 虽只输出选定输入，仍等两个输入的数据。它是数据合并/选择，不是“谁被选中就只等谁”的通用控制汇合。[N2] | Join 按序列身份、位置、总数重组；手工模式可按数量、超时或 `msg.complete` 发出，`msg.reset` 丢弃部分结果。等待的是消息协议，不是 DAG 上游任务状态。[R2]、[R4] | 默认 `all_success` 会受分支跳过影响；`none_failed_min_one_success` 允许跳过、拒绝失败且要求至少一个成功。固定普通 DAG 中须等其余上游成功/跳过才满足；`one_success` 不等所有上游，`all_done` 也不要求成功。[A1]、[A4] |

### 必须保留的版本与拓扑限定

- **事实：**n8n 文档中的“Merge 反向促使 If 两侧执行”是 v0 legacy 执行顺序的旧行为；1.0 起的新执行顺序已移除，不能作为当前分支安全性的依据。[N3]
- **事实：**Node-RED Switch 默认保留原 `msg.parts`；启用 recreate message sequences 才在收齐输入序列后，为各出口重建序列 ID、索引和总数。[R3]、[R6] **推论：**把 3 条消息分成 1 条和 2 条后，若两边各自 Join 却仍等原总数 3，会无法自然收齐；超时放出的是已收到部分，不是完整性证明。
- **事实：**Airflow 会保护“同时直接连到 Branch、又位于已选路径下游”的汇合节点，避免仅因未直接返回它的 ID 就跳过；不能把未选传播实现成无差别遍历整棵子图。[A1]、[A5]

## 场景一：逐成员分类，含一个不可计算成员

输入为同轮完整候选集合 `{甲, 乙, 丙}`；已固定的条件结果为甲 true、乙 false、丙不可计算。两条分支分别处理确定通过、确定未通过的成员，最后需要核对这一轮所有分类结果。

| 模型 | 结果与陷阱 |
| --- | --- |
| 本项目现状（事实） | 一根线扇出到两个筛选节点时，两边都拿到同一集合；筛选结果不是 true/false 双端口。可以用显式集合运算表达已知集合关系，但依 ADR-0005，不能通过“原集合减通过集合”把丙解释成确定 false；只输入不可计算成员的节点会阻断依赖。 |
| n8n 借鉴（事实＋推论） | If 的逐 item 两端口适合表达甲/乙分类；但直接借用其继续失败路径可能把丙送往 false，与 ADR-0005 冲突。三者状态应先由业务合同区分。[N4] |
| Node-RED 借鉴（事实＋推论） | Split/Switch/Join 展示了成员身份与分组完成信息的必要性；分流后要更新数量。只有成员数据、没有组完成信号时，无法仅凭沉默区分“零匹配”和“尚未到齐”。[R2]、[R3]、[R4]、[R6] |
| Airflow 借鉴（事实＋推论） | mapping 把成员变成任务实例，粒度不同；借鉴显式完成/跳过信息即可，没必要把每只证券变成一个调度任务。[A2] |

**建议作为后续验收例：**甲可继续 true 路径，乙可继续 false 路径，丙保留不可计算原因及未知归属，不进入任一“确定满足”的交易输入。若合法空输入，则分类成功但两端均无有效成员；若非空输入全部不可计算，则依 ADR-0005 阻断，不能伪造两端成功空集。未匹配出口和不可计算证据如何展示，仍需设计决定。

## 场景二：对整组只选一条处理路径，再汇合

完整集合 `S` 经一次组级条件判断，选择路径 A 或 B；本轮选 A。A 处理后可能得到合法空集，B 不应执行。此处是待设计场景，不表示本项目已经支持组级条件。

| 模型 | 结果与陷阱 |
| --- | --- |
| 本项目现状（事实） | 扇出会同时运行 A/B；手动禁用 B 后，汇合因 B 为 `disabled` 而 `blocked`。把 B 强行当空集参与交集会清空 A，参与差集也可能改变业务含义；这是集合运算，不是路径选择。 |
| n8n（事实＋推论） | 一个 item 携带 S 可以整条路由；Merge Choose Branch 的“选择”发生在等待两个输入之后，不能直接等同于本场景需要的汇合规则。[N2]、[N4] |
| Node-RED（事实＋推论） | 一个 message 携带 S 可以整体分流；若 Join 固定等 A/B 两条消息而 B 永不发送，需额外完成协议才能结束等待，不能靠假定 B 很快到达。[R1]、[R4] |
| Airflow（事实＋推论） | B 显式 skipped；A 成功后 `none_failed_min_one_success` 的汇合可以执行。A 返回空集合仍可是一项成功任务；若改为零长度 mapping，产生的 SKIPPED 又会改变汇合判定。若多选 A/B，`one_success` 会过早汇合，不能证明本轮结果齐全。[A1]、[A2]、[A4] |

**建议作为讨论起点：**为本轮保存“选了哪些出口”与未选原因；汇合等待所有已选路径到达可消费终态，未选路径显式结束等待。已选路径失败仍阻断；已选路径成功为空可消费；全不选应有明确的无适用路径结果，不能仅凭 `total=0` 决定。集合并/交/差仍按数据语义执行，不自动把未选路径折算为空操作数。分支决策也应归属轮次及修订，不随之后编辑改变（对 ADR-0004 的推论）。

## 借鉴范围与留给用户的取舍

| 建议借鉴 | 不宜直接照搬 | 尚需用户选择 |
| --- | --- | --- |
| n8n 的命名结果端口、首命中/多命中与独立未命中出口。[N1] | 静默丢弃、放宽类型或把条件错误当 false；均不能取代 ADR-0005。[N1]、[N4] | 已确认同时讨论逐成员分类与整组条件；两者的节点、端口如何分别表达？默认单路还是多路？未命中是可审计的丢弃还是独立出口？ |
| Node-RED 的组身份和明确的完成数量/信号。[R2]、[R4] | 用超时收集部分数据冒充完整集合；也不必照搬消息缓冲系统。 | 逐成员多路命中后是否继续用现有证券/持仓身份去重？结果端口怎样保留不可计算原因？ |
| Airflow 将路径选择和汇合触发分离，并区分 skipped/failed。[A1]、[A4] | 全量 trigger-rule 配置面、每成员任务实例、`one_success` 提前放行、空 mapping 一律 skipped。[A1]、[A2] | 是否新增独立的控制汇合？全不选时下游也未选，还是运行一个显式无结果处理节点？ |

**建议：**先确定上述三组语义，再讨论 Edge 的端口引用、结果持久化与展示合同。资料已足以解锁该讨论；没有必要为此增加第四个引擎。

## 验证、版本与未验证范围

- 已在线读取官方文档和三个项目的官方源码；源码引用固定到访问时取得的默认分支提交：n8n `bea275d72a3f5647ba947e7123f094ca661de91c`、Node-RED `cb41af94cd1e0bece24280e49b846ec5d6e85e47`、Airflow `d900cf21c2ca8bbba5da9b061d3fb12475d6f115`。这些是源码快照，不等于已发布版本号。
- n8n 文档为滚动版本，源码检查 If V2、Switch V3；Node-RED 文档无统一版本标号。Airflow 本次打开的 stable 页面标示 3.4.0；搜索索引仍出现 3.3.2，本文采用实际打开页面及固定源码，不据搜索摘要认定发布状态。
- 已核对工作树 AGENTS.md、GLOSSARY.md、issue-tracker、相关 ADR 与当前合同/运行器；仅新增本文件。交付检查为 Markdown 引用、相对路径和 Git 差异检查；按仓库约定不运行产品测试。
- 未部署或运行三个引擎；表格和场景为文档/源码核验及明确标出的推演。n8n 零数据在不同中间节点、Merge 连线和执行版本下的调度细节未作实验，不能从 Merge 文档推出所有拓扑都相同。映射任务的复杂汇合、故障恢复、性能、循环和交易动作重试均不在范围内。
- 未访问真实行情、交易账户或凭据，未调用 eltdx；无产品实现、无依赖选型决定。

## 第一方来源

以下链接均于 2026-11-28 在线读取；固定源码用于复核，滚动文档未来可能变化。

- n8n：[Switch 文档][N1]、[Merge 文档][N2]、[If 文档][N3]、[If V2 源码][N4]、[Switch V3 源码][N5]、[节点设置][N6]。
- Node-RED：[Switch 指南][R1]、[消息与序列][R2]、[Switch 源码][R3]、[Join 帮助][R4]、[错误处理][R5]、[Switch 序列选项][R6]。
- Airflow：[DAG 控制流][A1]、[任务映射][A2]、[Branch 源码][A3]、[TriggerRuleDep 源码][A4]、[SkipMixin 源码][A5]。

[N1]: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.switch/ "n8n Switch：匹配与默认出口"
[N2]: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.merge/ "n8n Merge：Append 与 Choose Branch"
[N3]: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.if/ "n8n If：旧执行顺序限定"
[N4]: https://github.com/n8n-io/n8n/blob/bea275d72a3f5647ba947e7123f094ca661de91c/packages/nodes-base/nodes/If/V2/IfV2.node.ts "n8n IfV2.execute 源码"
[N5]: https://github.com/n8n-io/n8n/blob/bea275d72a3f5647ba947e7123f094ca661de91c/packages/nodes-base/nodes/Switch/V3/SwitchV3.node.ts "n8n SwitchV3.execute 源码"
[N6]: https://docs.n8n.io/workflows/components/nodes/ "n8n 节点设置"
[R1]: https://nodered.org/docs/user-guide/nodes "Node-RED Switch 官方指南"
[R2]: https://nodered.org/docs/user-guide/messages "Node-RED 消息与序列"
[R3]: https://github.com/node-red/node-red/blob/cb41af94cd1e0bece24280e49b846ec5d6e85e47/packages/node_modules/@node-red/nodes/core/function/10-switch.js "Node-RED Switch 实现"
[R4]: https://github.com/node-red/node-red/blob/cb41af94cd1e0bece24280e49b846ec5d6e85e47/packages/node_modules/@node-red/nodes/locales/en-US/sequence/17-split.html "Node-RED Join 内置帮助"
[R5]: https://nodered.org/docs/user-guide/handling-errors "Node-RED 错误处理"
[R6]: https://github.com/node-red/node-red/blob/cb41af94cd1e0bece24280e49b846ec5d6e85e47/packages/node_modules/@node-red/nodes/locales/en-US/function/10-switch.html "Node-RED Switch 序列选项帮助"
[A1]: https://airflow.apache.org/docs/apache-airflow/stable/core-concepts/dags.html "Airflow Branching 与 Trigger Rules"
[A2]: https://airflow.apache.org/docs/apache-airflow/stable/authoring-and-scheduling/dynamic-task-mapping.html "Airflow 映射、过滤与零长度输入"
[A3]: https://github.com/apache/airflow/blob/d900cf21c2ca8bbba5da9b061d3fb12475d6f115/providers/standard/src/airflow/providers/standard/operators/branch.py "Airflow BranchMixIn 与 BaseBranchOperator"
[A4]: https://github.com/apache/airflow/blob/d900cf21c2ca8bbba5da9b061d3fb12475d6f115/airflow-core/src/airflow/ti_deps/deps/trigger_rule_dep.py "Airflow TriggerRuleDep 实现"
[A5]: https://github.com/apache/airflow/blob/d900cf21c2ca8bbba5da9b061d3fb12475d6f115/providers/standard/src/airflow/providers/standard/utils/skipmixin.py "Airflow SkipMixin.skip_all_except 实现"
