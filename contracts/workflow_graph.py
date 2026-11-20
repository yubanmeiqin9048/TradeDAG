"""
工作流整图合同；节点身份、坐标与配置独立，坐标不表达执行顺序。
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class GraphModel(BaseModel):
    """
    图配置拒绝未声明字段和非有限数，保存时整体替换。
    """

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False, str_strip_whitespace=True)


class Position(GraphModel):
    """
    画布坐标，单位为画布像素，不决定执行优先级。
    """

    x: float = Field(description="横坐标")
    y: float = Field(description="纵坐标")


class SourceConfig(GraphModel):
    """
    一个来源节点明确选择一个 gushi 外部策略。
    """

    strategy_id: str = Field(min_length=1, description="gushi 外部策略身份")


class TakeConfig(GraphModel):
    """
    按当前顺序截取，不重排、不递补。
    """

    count: int = Field(gt=0, strict=True, description="保留前 N 项，N 为正整数")


class HoldingsConfig(GraphModel):
    """
    按交易单元读取持仓，不受候选名单限制。
    """

    unit_ids: list[UUID] = Field(min_length=1, description="一个或多个交易单元身份")


class FormulaUse(GraphModel):
    """
    引用当前公式定义，实际参数与输入规范随图修订保存。
    """

    formula_id: UUID = Field(description="公式稳定身份，不含发布版本")
    output: str = Field(min_length=1, description="明确选择的命名输出")
    parameters: dict[str, float] = Field(description="显式实际参数；无参数时为空对象")
    period: Literal["day", "1m", "5m", "15m", "30m", "60m"] = Field(default="day", description="历史周期")
    adjustment: Literal["none", "forward", "backward"] = Field(default="none", description="历史复权口径")
    include_current: bool = Field(default=False, description="是否包含进行中 K 线")
    window: int = Field(default=500, gt=0, strict=True, description="显式历史窗口根数 W")


class ConditionBase(GraphModel):
    """
    阈值按未展示舍入值比较，多个条件全部满足才保留。
    """

    operator: Literal["eq", "ne", "gt", "gte", "lt", "lte"] = Field(description="比较运算，gte/lte 包含等号")
    value: float = Field(description="比较阈值，使用因子输出或排序结果的单位")


class FormulaCondition(ConditionBase):
    """
    对明确公式输出进行阈值筛选。
    """

    kind: Literal["formula"] = Field(description="公式值条件")
    formula: FormulaUse = Field(description="公式、参数与输入规范")


class RankingCondition(ConditionBase):
    """
    显式引用上游排序结果；集合汇合后必须重新排序。
    """

    kind: Literal["score", "rank"] = Field(description="综合分或原排序名次条件")
    sort_node_id: UUID = Field(description="所属上游排序节点身份")


class FilterConfig(GraphModel):
    """
    保留全部条件满足的成员及其原顺序。
    """

    conditions: list[Annotated[FormulaCondition | RankingCondition, Field(discriminator="kind")]] = Field(
        min_length=1, description="全部须满足的筛选条件"
    )


class SortTerm(GraphModel):
    """
    排序项方向明确；加权模式零权重项不触发计算。
    """

    formula: FormulaUse = Field(description="所选公式输出")
    direction: Literal["ascending", "descending"] = Field(description="升序越小越好，降序越大越好")
    weight: float = Field(default=1, ge=0, description="加权模式的非负有限权重")


class SortConfig(GraphModel):
    """
    单因子、多条件依次比较或集合内归一化加权排序。
    """

    mode: Literal["single", "lexicographic", "weighted"] = Field(description="排序方式")
    terms: list[SortTerm] = Field(min_length=1, description="按优先顺序保存的排序项")


class SetConfig(GraphModel):
    """
    显式同类型集合汇合，差集排除所有非主输入。
    """

    operation: Literal["union", "intersection", "difference"] = Field(description="并、交或差集")
    primary_input: UUID | None = Field(default=None, description="差集必须指定的主上游节点")


class BookPrice(GraphModel):
    """
    选择一个盘口档位作为限价，不扫单、不换档。
    """

    mode: Literal["book"] = Field(description="盘口限价")
    level: Literal["bid1", "bid2", "bid3", "bid4", "bid5", "ask1", "ask2", "ask3", "ask4", "ask5"] = Field(
        description="指定买卖盘口档位"
    )


class FixedPrice(GraphModel):
    """
    明确元每股限价，执行时另验市场规则。
    """

    mode: Literal["fixed"] = Field(description="明确数值限价")
    value: float = Field(gt=0, description="委托限价，元每股")


class ReferencePrice(GraphModel):
    """
    实际参考量乘以一加百分比偏移，不估值回退。
    """

    mode: Literal["reference"] = Field(description="参考量限价")
    reference: Literal["previous_close", "open", "upper_limit", "lower_limit"] = Field(
        description="有效昨收、实际开盘或适用涨跌停价"
    )
    offset_percent: float = Field(gt=-100, description="有符号百分数，1 表示加 1%")


class TradeConfig(GraphModel):
    """
    交易意图配置，节点在图中终止；真实授权另行管理。
    """

    price: Annotated[BookPrice | FixedPrice | ReferencePrice, Field(discriminator="mode")] = Field(
        description="限价依据"
    )
    priority: int = Field(default=0, ge=0, strict=True, description="执行优先级，较小值优先，与画布位置无关")
    confirmation: Literal["manual", "automatic"] = Field(
        default="manual", description="人工确认或自动提交，均须有提交授权"
    )
    opening_auction: bool = Field(default=False, description="显式允许开盘集合竞价")
    closing_auction: bool = Field(default=False, description="显式允许收盘集合竞价")
    presubmit: bool = Field(default=False, description="显式允许 09:25 至 09:30 预提交")


class BuyConfig(TradeConfig):
    """
    买入明确选择唯一交易单元。
    """

    unit_id: UUID = Field(description="买入资金与持仓归属的交易单元")


class NodeBase(GraphModel):
    """
    节点稳定身份在编辑与修订间保持不变。
    """

    node_id: UUID = Field(description="稳定节点身份")
    position: Position = Field(description="画布位置")
    enabled: bool = Field(default=True, description="禁用时阻断依赖路径，不透传")


class SourceNode(NodeBase):
    """
    无输入的候选来源。
    """

    kind: Literal["source"] = Field(description="来源节点")
    config: SourceConfig = Field(description="来源配置")


class TakeNode(NodeBase):
    """
    保持输入集合类型的截取节点。
    """

    kind: Literal["take"] = Field(description="截取节点")
    config: TakeConfig = Field(description="截取配置")


class HoldingsNode(NodeBase):
    """
    无输入的持仓读取节点。
    """

    kind: Literal["holdings"] = Field(description="持仓读取节点")
    config: HoldingsConfig = Field(description="交易单元选择")


class FilterNode(NodeBase):
    """
    单输入筛选节点。
    """

    kind: Literal["filter"] = Field(description="筛选节点")
    config: FilterConfig = Field(description="筛选条件")


class SortNode(NodeBase):
    """
    单输入排序节点。
    """

    kind: Literal["sort"] = Field(description="排序节点")
    config: SortConfig = Field(description="排序方式与因子项")


class SetNode(NodeBase):
    """
    多输入同类型集合节点。
    """

    kind: Literal["set"] = Field(description="集合运算节点")
    config: SetConfig = Field(description="集合操作与主输入")


class BuyNode(NodeBase):
    """
    候选集合的买入终点。
    """

    kind: Literal["buy"] = Field(description="买入节点")
    config: BuyConfig = Field(description="交易单元与买入意图配置")


class SellNode(NodeBase):
    """
    持仓集合的卖出终点，沿用原单元。
    """

    kind: Literal["sell"] = Field(description="卖出节点")
    config: TradeConfig = Field(description="卖出意图配置")


WorkflowNode = Annotated[
    SourceNode | HoldingsNode | FilterNode | SetNode | SortNode | TakeNode | BuyNode | SellNode,
    Field(discriminator="kind"),
]


class WorkflowEdge(GraphModel):
    """
    有向数据依赖；交易单元关联不属于连线。
    """

    edge_id: UUID = Field(description="稳定连线身份")
    source: UUID = Field(description="上游节点身份")
    target: UUID = Field(description="下游节点身份")


class WorkflowGraph(GraphModel):
    """
    一次保存的完整图；新建工作流允许从空草稿开始。
    """

    nodes: list[WorkflowNode] = Field(default_factory=list, description="完整节点集合")
    edges: list[WorkflowEdge] = Field(default_factory=list, description="完整有向连线集合")

    def referenced_unit_ids(self) -> set[UUID]:
        """
        返回整图显式引用的交易单元，含禁用节点；不查询或假定单元存在。
        保存、复制、归档和恢复的调用方应在同一事务维护引用保护。
        """
        result: set[UUID] = set()
        for node in self.nodes:
            if node.kind == "holdings":
                result.update(node.config.unit_ids)
            elif node.kind == "buy":
                result.add(node.config.unit_id)
        return result


class GraphIssue(GraphModel):
    """
    图校验错误定位，路径使用稳定节点或连线身份。
    """

    field: str = Field(description="出错字段路径")
    message: str = Field(description="中文错误说明")
    node_id: UUID | None = Field(default=None, description="相关节点身份")
    edge_id: UUID | None = Field(default=None, description="相关连线身份")


class GraphInvalid(ValueError):
    """
    整图存在错误，全部拒绝且不保存局部配置。
    """

    def __init__(self, issues: list[GraphIssue]) -> None:
        super().__init__("整图校验失败，请修正标出的节点、连线或字段。")
        self.issues = issues
