"""
P06 同轮收拢、固定计划、可靠发送及结构化原单核对的输入输出，不定义撮合行为。
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Protocol

from pydantic import ConfigDict, Field, with_config

from .common import PositionKey, Problem, Security, Side
from .ledger import AccountBaseline, AccountResourceIssue, FeeRule, TradingEnvironment
from .runtime import ReadTx, WriteTx
from .workflows import PricingSourceKind, TradeAction, TradeRule, TradeSizing


@dataclass(frozen=True)
class Intent:
    """
    同轮成功路径的有序交易意图；保留原操作、数量表达、源节点、原结果与最早期限。
    """

    intent_id: str
    result_id: str
    node_id: str
    sequence: int
    position: PositionKey
    action: Annotated[TradeAction, Field(description="交易节点原始操作：buy（买入）、sell（卖出）、rebalance（调仓）")]
    sizing: Annotated[TradeSizing, Field(description="交易节点原始数量表达")]
    rule: TradeRule
    deadline: datetime
    environment: Annotated[TradingEnvironment, Field(description="意图所属交易环境：实盘或模拟")] = "live"
    deadline_reason: Annotated[str | None, Field(description="意图继承截止时间的来源说明")] = None
    resolved_base_price: Annotated[
        Decimal | None,
        Field(description="字段或公式定价在工作流节点求值得到的基础价格（元，偏移前）；盘口或行情基础定价为空"),
    ] = None
    pricing_input_ids: Annotated[
        tuple[str, ...],
        Field(description="字段或公式定价求值使用的行情与输入依据身份"),
    ] = ()
    pricing_realtime: Annotated[
        bool | None,
        Field(description="字段或公式定价是否依赖实时行情；False 表示已固定的上游字段或静态口径"),
    ] = None
    pricing_observed_at: Annotated[
        datetime | None,
        Field(description="字段或公式实时定价依据的采集时点；已固定上游字段为空"),
    ] = None
    pricing_error: Annotated[
        str | None,
        Field(description="字段或公式定价求值失败原因；为空表示无错误"),
    ] = None
    sizing_value: Annotated[
        Decimal | None,
        Field(description="节点阶段求值固定的数量、金额或比例实值；直接规划常量时可为空"),
    ] = None
    min_delta_value: Annotated[
        Decimal | None,
        Field(description="调仓最小调整差额阈值的求值实值"),
    ] = None
    batch_size: Annotated[
        int | None,
        Field(description="同节点同单元本批有效输入证券数，供本批等权等批级分配使用"),
    ] = None
    max_buy_count: Annotated[
        int | None,
        Field(description="买入节点配置的本次最多买入证券数上限；为空表示不限"),
    ] = None
    sizing_problem: Annotated[
        str | None,
        Field(description="节点阶段求值交易数量或阈值失败时的原因说明"),
    ] = None


@dataclass(frozen=True)
class Batch:
    """
    一图一轮的全部成功交易路径，在收拢完成后一次进入账户规划。
    plan_seconds 从计划生成时起算，不能延长意图传入的绝对截止时点。
    """

    batch_id: str
    workflow_id: str
    run_id: str
    intents: tuple[Intent, ...]
    plan_seconds: int = 60


@dataclass(frozen=True)
class PlanningDecision:
    """
    同轮规划对单条交易意图的裁决记录；被阻挡或冲突时固定裁决所见的计划、原单或来源意图身份。
    """

    intent_id: str
    reason: str
    blocking_plan_id: str | None = None
    blocking_order_id: str | None = None
    conflicting_intent_ids: tuple[str, ...] = ()
    conflicting_node_ids: tuple[str, ...] = ()


class PlanningStore(Protocol):
    """
    交易规划器所需的批次、计划、未决原单与规划裁决存储协议。
    """

    def save_batch(self, tx: WriteTx, batch: Batch) -> None: ...
    def get_batch(self, tx: ReadTx, batch_id: str) -> Batch: ...
    def save_plan(self, tx: WriteTx, plan: Plan) -> None: ...
    def get_plan(self, tx: ReadTx, plan_id: str) -> Plan: ...
    def list_plans(
        self,
        tx: ReadTx,
        *,
        batch_id: str | None = None,
        status: PlanStatus | None = None,
        unit_id: str | None = None,
        environment: TradingEnvironment | None = None,
    ) -> tuple[Plan, ...]: ...
    def list_unsent_plans(self, tx: ReadTx) -> tuple[Plan, ...]: ...
    def list_unreconciled_orders(self, tx: ReadTx) -> tuple[Order, ...]: ...
    def find_order_by_plan(self, tx: ReadTx, plan_id: str) -> Order | None: ...
    def save_order(self, tx: WriteTx, order: Order) -> None: ...
    def insert_decisions(self, tx: WriteTx, batch_id: str, decisions: Sequence[PlanningDecision]) -> None: ...


@dataclass(frozen=True)
class PlanningSkip:
    """
    本批一项命中意图未生成计划的原因。阻挡或冲突来源身份固定到裁决时的计划、原单或同批意图。
    """

    intent_id: Annotated[str, Field(description="本交易批次内被跳过的意图身份")]
    reason: Annotated[str, Field(description="未生成计划的原因")]
    blocking_plan_id: Annotated[str | None, Field(description="阻挡本意图的未发送计划身份")]
    blocking_order_id: Annotated[str | None, Field(description="阻挡本意图的未决原单身份")]
    conflicting_intent_ids: Annotated[
        tuple[str, ...], Field(description="同批冲突或更高优先级裁决中涉及的来源意图身份列表")
    ] = ()
    conflicting_node_ids: Annotated[
        tuple[str, ...], Field(description="同批冲突或更高优先级裁决中涉及的来源交易节点身份列表")
    ] = ()


@dataclass(frozen=True)
class PlanResources:
    """
    同一查询时点的计划金额与可用资源，账户数据标明证据时间。
    """

    plan_amount: Annotated[Decimal, Field(description="固定限价乘计划股数，单位元，未含费用")]
    unit_available_cash: Annotated[Decimal, Field(description="归属现金扣除本单元在途买单预占，单位元")]
    unit_sellable_shares: Annotated[int, Field(description="本单元该证券当前可卖股数")]
    remaining_holding_quota: Annotated[int, Field(description="本单元剩余可用持股名额")]
    account_baseline: Annotated[AccountBaseline | None, Field(description="本地推算使用的账户核对基准")]
    account_resource_issues: Annotated[
        tuple[AccountResourceIssue, ...], Field(description="与本计划有关的推算证据异常")
    ]
    account_available_cash: Annotated[
        Decimal | None, Field(description="账户扣除在途预占后的可用现金，单位元，证据不足时为空")
    ]
    account_sellable_shares: Annotated[
        int | None, Field(description="账户扣除在途预占后该证券可卖股数，证据不足时为空")
    ]
    environment: Annotated[TradingEnvironment, Field(description="计划所属交易环境：实盘或模拟")] = "live"


@dataclass(frozen=True)
class Plan:
    """
    确认对象为固定计划，不接受确认时改价、缩量或改主节点。
    """

    plan_id: str
    batch_id: str
    intent_ids: tuple[str, ...]
    main_node_id: str
    position: PositionKey
    side: Side
    limit_price: Decimal
    shares: int
    estimated_fee: Decimal
    fee_rule: FeeRule
    rule: TradeRule
    input_ids: tuple[str, ...]
    generated_at: Annotated[datetime, Field(description="固定计划采用本地交易单元账本与行情事实生成的时间")]
    deadline: datetime
    status: PlanStatus
    reason: str | None
    cycle_id: Annotated[str | None, Field(description="固定计划所属模拟周期，实盘为空")] = None
    environment: Annotated[TradingEnvironment, Field(description="固定计划所属交易环境：实盘或模拟")] = "live"
    deadline_reason: Annotated[str | None, Field(description="固定计划生效截止时间的来源说明")] = None
    action: Annotated[TradeAction, Field(description="主来源原始交易操作：buy、sell 或 rebalance")] = "buy"
    current_shares: Annotated[int, Field(description="规划时本单元该证券当前持仓股数")] = 0
    target_shares: Annotated[int, Field(description="规划时换算得到的目标持仓股数")] = 0
    delta_shares: Annotated[int, Field(description="目标与当前持仓之差（正为买入，负为卖出）")] = 0
    source_node_ids: Annotated[tuple[str, ...], Field(description="合并归入本计划的全部来源交易节点标识")] = ()
    source_actions: Annotated[
        tuple[TradeAction, ...], Field(description="与 intent_ids 一一对应的原始交易操作列表")
    ] = ()
    pricing_source_kind: Annotated[
        PricingSourceKind,
        Field(
            description="限价依据性质：realtime（依赖实时盘口或实时行情）或 frozen（固定价、当日静态参考价或已固定上游字段）"
        ),
    ] = "realtime"
    pricing_observed_at: Annotated[
        datetime | None,
        Field(description="实时定价依据的采集时点；frozen 定价为空"),
    ] = None
    replaced_by_plan_id: Annotated[
        str | None,
        Field(description="被同来源新目标替换后的替代计划身份；未被替换时为空"),
    ] = None
    replaces_plan_id: Annotated[
        str | None,
        Field(description="本计划所替换的同来源旧计划身份；非替换计划时为空"),
    ] = None
    planned_budget: Annotated[
        Decimal | None, Field(description="规划阶段为本笔分配的含费预算（元）；按金额、资金比例或等权缩减时记录")
    ] = None
    shortage_note: Annotated[
        str | None, Field(description="尽量执行时因资金、单股上限、可卖量或等权同比例缩减而调减股数的说明")
    ] = None
    same_day_sellable: Annotated[
        bool, Field(description="买单成交形成的持仓批次是否支持当日卖出（仅确认支持 T+0 的场内 ETF 为真）")
    ] = False


type PlanStatus = Literal["preview", "pending", "authorized", "invalid", "submitted"]
type OrderReconciliation = Literal["tracking", "needs_evidence", "reconciled"]


@dataclass(frozen=True)
class OrderActions:
    """
    委托当前允许的用户操作资格（不含瞬时分钟级禁撤窗）；前后端共用单一判定来源。
    """

    can_cancel: Annotated[bool, Field(description="委托自身状态与当日有效资格是否允许申请撤单")] = False
    cancel_blocked_reason: Annotated[str | None, Field(description="不可撤单时的中文原因说明")] = None
    can_query: Annotated[bool, Field(description="是否支持向实盘终端主动查询原单状态")] = False
    can_add_evidence: Annotated[bool, Field(description="是否支持人工补录实盘核对证据")] = False
    is_unknown: Annotated[bool, Field(description="是否处于发送结果未知（跟踪中且 possibly_sent）状态")] = False


@dataclass(frozen=True)
class Order:
    """
    本地原单身份在发送前固定；发送认知、受理、终结和撤单分别表达。
    """

    order_id: str
    plan_id: str
    external_order_id: str | None
    send_state: Literal["not_sent", "possibly_sent", "terminal_received"]
    acceptance: Literal["unknown", "accepted", "rejected"]
    termination: Literal["unknown", "open", "filled", "remainder_cancelled", "rejected", "not_sent"]
    cancel_state: Literal["none", "requested", "unknown", "confirmed", "rejected"]
    filled_shares: int
    filled_amount: Decimal
    calculated_fee: Decimal
    reconciliation: OrderReconciliation
    environment: Annotated[TradingEnvironment, Field(description="委托所属交易环境：实盘或模拟")] = "live"
    effective_at: Annotated[datetime | None, Field(description="模拟委托本地提交生效时间；实盘为空")] = None
    remaining_shares: Annotated[
        int | None,
        Field(description="原单剩余未成交股数；已终结为零，终结状态未知时为空"),
    ] = None
    waiting_reason: Annotated[
        str | None, Field(description="模拟委托尚未终结时的等待或未成交原因；已终结或实盘为空")
    ] = None
    actions: Annotated[OrderActions, Field(description="当前原单可执行的操作资格（不含瞬时分钟级禁撤窗）")] = field(
        default_factory=OrderActions
    )


@dataclass(frozen=True)
class SimulatedMatchLevel:
    """
    连续竞价单档撮合明细：记录对手盘档位序号、成交价、可见股数、本单前可用股数、成交股数、成交金额与关联成交身份。
    """

    rank: Annotated[int, Field(description="对手盘档位序号（1 至 5）")]
    price: Annotated[Decimal, Field(description="该档实际成交价格（元/股）")]
    visible_shares: Annotated[int, Field(description="本次行情该档可见股数")]
    available_shares: Annotated[int, Field(description="本单撮合前所属单元在该档尚余可用股数")]
    filled_shares: Annotated[int, Field(description="本单在该档成交股数")]
    amount: Annotated[Decimal, Field(description="本单在该档成交金额（元）")]
    fill_id: Annotated[str, Field(description="对应已入账成交的稳定本地身份")]


@dataclass(frozen=True)
class SimulatedMatch:
    """
    模拟委托的一次撮合依据记录；保留生效与行情时间、逐档价量或竞价依据、费用差额、剩余数量与等待原因，不伪造券商证据。
    """

    match_id: Annotated[str, Field(description="本次撮合依据记录的稳定身份")]
    order_id: Annotated[str, Field(description="所属模拟原单身份")]
    mode: Annotated[
        Literal["continuous", "open_auction", "close_auction"], Field(description="撮合类型：连续竞价或开收盘集合竞价")
    ]
    outcome: Annotated[Literal["filled", "partial", "waiting", "skipped"], Field(description="本次撮合结果")]
    update_id: Annotated[str | None, Field(description="所依据的市场行情更新稳定身份；行情不可用时为空")]
    effective_at: Annotated[datetime, Field(description="模拟委托生效时间")]
    observed_at: Annotated[datetime, Field(description="宿主判定该次行情更新的时间")]
    quote_received_at: Annotated[datetime | None, Field(description="所依据行情盘口或竞价的采集时间")]
    quote_source_time: Annotated[datetime | None, Field(description="所依据行情的可靠市场更新时间，缺失时为空")]
    quote_sequence: Annotated[int | None, Field(description="所依据行情的可靠当日递增序号，缺失时为空")]
    levels: Annotated[tuple[SimulatedMatchLevel, ...], Field(description="本次连续竞价逐档成交明细")]
    auction_price: Annotated[Decimal | None, Field(description="集合竞价最终成交价（元/股）；连续竞价为空")] = None
    auction_shares: Annotated[int | None, Field(description="集合竞价最终总成交股数；连续竞价为空")] = None
    filled_shares: Annotated[int, Field(description="本次行情为本单新增的成交股数")] = 0
    filled_amount: Annotated[Decimal, Field(description="本次行情为本单新增的成交金额（元）")] = Decimal(0)
    fee_delta: Annotated[Decimal, Field(description="本次成交分摊的累计费用差额（元）")] = Decimal(0)
    cumulative_filled_shares: Annotated[int, Field(description="本次撮合后原单累计成交股数")] = 0
    remaining_shares: Annotated[int, Field(description="本次撮合后原单剩余未成交股数")] = 0
    waiting_reason: Annotated[str | None, Field(description="未全部成交或跳过时的等待原因；全部成交后为空")] = None


@dataclass(frozen=True)
class OrderSummary:
    """
    原单按核对状态与发送结果未知项聚合的计数摘要，避免前端为渲染标签角标并发发起多次分页查询。
    """

    total: Annotated[int, Field(description="全部原单总数")]
    tracking: Annotated[int, Field(description="跟踪中原单数量")]
    needs_evidence: Annotated[int, Field(description="需补证据原单数量")]
    reconciled: Annotated[int, Field(description="已核对原单数量")]
    possibly_sent: Annotated[int, Field(description="跟踪中且发送结果未知的原单数量")]
    refreshed_at: Annotated[datetime, Field(description="摘要统计时间")]


@dataclass(frozen=True)
class PlanCancellationConflict(Problem):
    """
    拒绝取消计划时的状态。已有原单时附上事务内读到的原单，以便按原身份继续核对。
    """

    order: Annotated[Order | None, Field(description="已经取得发送资格的原单及当前核对进度")] = None


@dataclass(frozen=True)
class Fill:
    """
    成交证据的 fill_id 是凭证上的券商成交编号原文，保留前导零。
    """

    fill_id: Annotated[str, Field(description="券商成交编号原文，保留前导零")]
    order_id: str
    external_order_id: str
    trading_date: date
    shares: int
    amount: Decimal
    occurred_at: Annotated[datetime | None, Field(description="终端记录的实际成交发生时刻；旧证据或模拟成交可为空")] = (
        field(default=None, kw_only=True)
    )


@dataclass(frozen=True)
class BookedFill(Fill):
    """
    已入账成交：fill_id 为稳定本地复合身份；broker_fill_id 保留原始券商编号。
    """

    fill_id: Annotated[str, Field(description="已入账成交的稳定本地身份")]
    broker_fill_id: Annotated[str, Field(description="券商凭证上的成交编号原文")]


@dataclass(frozen=True)
class FillRecord:
    """
    面向全局成交记录与总览最近成交的已入账成交视图；合并成交明细、原单、计划、批次与账本费用，不混入实盘外部人工成交。
    """

    fill_id: Annotated[str, Field(description="已入账成交的稳定本地身份")]
    broker_fill_id: Annotated[str, Field(description="券商凭证成交编号原文；模拟成交留空")]
    order_id: Annotated[str, Field(description="所属本地原单身份")]
    plan_id: Annotated[str, Field(description="所属固定计划身份")]
    batch_id: Annotated[str, Field(description="所属交易批次身份")]
    workflow_id: Annotated[str, Field(description="所属交易工作流身份")]
    run_id: Annotated[str, Field(description="所属工作流轮次身份")]
    main_node_id: Annotated[str, Field(description="生成该计划的主买卖节点身份")]
    cycle_id: Annotated[str | None, Field(description="所属模拟周期身份；实盘为空")]
    environment: Annotated[TradingEnvironment, Field(description="成交所属交易环境：实盘或模拟")]
    position: Annotated[PositionKey, Field(description="成交归属的交易单元与证券")]
    side: Annotated[Side, Field(description="买卖方向")]
    trading_date: Annotated[date, Field(description="成交北京交易日")]
    filled_at: Annotated[
        datetime | None, Field(description="成交事实发生时刻；旧实盘证据缺少该时刻时回退到首次观察时间")
    ]
    shares: Annotated[int, Field(description="本次成交股数")]
    price: Annotated[Decimal, Field(description="本次成交均价（元/股），按成交金额除以股数计算")]
    amount: Annotated[Decimal, Field(description="本次成交金额（元）")]
    fee: Annotated[Decimal, Field(description="本次成交分摊的累计费用增量（元）")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class OrderEvidence:
    """
    一次可追查的原单证据。只有已证实的状态/成交可用于释放或记账，不接受费用补证。
    """

    evidence_id: str
    order_id: str
    external_order_id: str | None
    observed_at: datetime
    trading_date: date
    source_reference: str
    fact: Literal["not_sent", "terminal_received", "accepted", "rejected", "filled", "remainder_cancelled", "unknown"]
    cumulative_shares: int | None
    cancelled_shares: int | None
    fills: tuple[Fill, ...]
    cumulative_amount: Annotated[
        Decimal | None, Field(description="与累计股数对应的券商累计成交金额（元）；未知留空")
    ] = None
    resource_rejected: Annotated[bool, Field(description="终端已证实按资金或数量不足拒单")] = False

    def reported_cumulative_point(self) -> tuple[int, Decimal] | None:
        if self.cumulative_shares is None or self.cumulative_amount is None:
            return None
        return self.cumulative_shares, self.cumulative_amount


@dataclass(frozen=True)
class OrderFillNotification:
    """
    原单逐笔成交落盘后的生命周期通知，供事件驱动入口按稳定成交身份去重入队。
    """

    order_id: str
    plan: Plan
    workflow_id: str
    node_ids: tuple[str, ...]
    fill: BookedFill
    is_first_fill: bool
    cumulative_filled_shares: int
    cumulative_filled_amount: Decimal
    event_time: datetime
    duplicate: bool = False


@dataclass(frozen=True)
class OrderTerminalNotification:
    """
    原单核清进入终结态后的生命周期通知，供事件驱动入口按稳定原单身份去重入队。
    """

    order: Order
    plan: Plan
    workflow_id: str
    node_ids: tuple[str, ...]
    event_time: datetime
    duplicate: bool = False


type OrderLifecycleNotification = OrderFillNotification | OrderTerminalNotification


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class OpenOrderSnapshot:
    """
    未终结在途委托的结构化只读快照；合并原单进度、固定计划、所属工作流与提交时刻，供交易事实与在途撤单共用。
    """

    order_id: Annotated[str, Field(description="本地原单稳定身份")]
    plan_id: Annotated[str, Field(description="对应固定计划身份")]
    workflow_id: Annotated[str, Field(description="来源工作流身份")]
    source_node_id: Annotated[str, Field(description="来源交易节点身份")]
    unit_id: Annotated[str, Field(description="所属交易单元身份")]
    environment: Annotated[TradingEnvironment, Field(description="委托所属交易环境")]
    cycle_id: Annotated[str | None, Field(description="模拟周期身份；实盘为空")]
    security: Annotated[Security, Field(description="委托证券")]
    side: Annotated[Side, Field(description="买卖方向")]
    order_price: Annotated[Decimal, Field(description="委托限价（元/股）")]
    order_shares: Annotated[int, Field(description="申报股数")]
    filled_shares: Annotated[int, Field(description="已成交股数")]
    remaining_shares: Annotated[int, Field(description="当前未成交余量股数")]
    submitted_at: Annotated[datetime, Field(description="委托提交或本地生效时刻")]
    status: Annotated[str, Field(description="委托当前状态摘要")]
    reconciliation: Annotated[
        Literal["tracking", "needs_evidence", "reconciled"], Field(description="原单证据核对进度")
    ]
    termination: Annotated[
        Literal["unknown", "open", "filled", "remainder_cancelled", "rejected", "not_sent"],
        Field(description="原单终结状态；remainder_cancelled 表示已成交部分保留且余量已撤销"),
    ]
    cancel_state: Annotated[
        Literal["none", "requested", "unknown", "confirmed", "rejected"],
        Field(description="最近撤单请求状态；确认撤单仅释放未成交余量"),
    ]


@dataclass(frozen=True)
class FunnelPlanRow:
    """
    执行漏斗与滑点分析所需的精简固定计划及关联原单记录，避免全表反序列化。
    """

    plan_id: str
    batch_id: str
    workflow_id: str
    unit_id: str
    cycle_id: str | None
    side: Side
    status: PlanStatus
    reason: str | None
    replaced_by_plan_id: str | None
    confirmation: Literal["manual", "auto"]
    limit_price: Decimal
    shares: int
    generated_at: datetime
    order_id: str | None
    order_termination: str | None
    order_reconciliation: str | None
    order_filled_shares: int
    order_filled_amount: Decimal


@dataclass(frozen=True)
class ExecutionFunnelRaw:
    """
    执行转化漏斗与滑点统计的原始聚合数据集。
    """

    intent_count: int
    skipped_intent_count: int
    skip_reason_counts: tuple[tuple[str, int], ...]
    plans: tuple[FunnelPlanRow, ...]


@dataclass(frozen=True)
class RunTradeEvidence:
    """
    指定工作流轮次在执行域中的只读交易证据聚合：供运行追溯回放与保留策略保护使用。
    """

    plans: tuple[Plan, ...] = ()
    skips: tuple[tuple[Intent, PlanningSkip], ...] = ()
    orders: tuple[tuple[Plan, Order], ...] = ()
    fills: tuple[tuple[Plan, BookedFill], ...] = ()
    protected_securities: frozenset[tuple[str, str]] = frozenset()


class Execution(Protocol):
    """
    P04 将已收拢批次交 P06；暂停/关闭授权在工作流控制事务内按环境使未发计划失效，同时支持查询在途委托、成交事实及发起撤单。
    """

    def plan_batch(self, batch: Batch) -> tuple[Plan, ...]: ...
    def invalidate_unsent(
        self,
        tx: WriteTx,
        workflow_id: str,
        reason: str,
        *,
        run_ids: frozenset[str] | None = None,
        environment: TradingEnvironment | None = None,
    ) -> None: ...
    def open_orders_in_tx(
        self,
        tx: ReadTx,
        *,
        unit_ids: tuple[str, ...] = (),
        workflow_id: str | None = None,
        side: Side | None = None,
        active_cycles: Mapping[str, str | None] | None = None,
    ) -> tuple[OpenOrderSnapshot, ...]: ...
    def trade_fills_in_tx(
        self,
        tx: ReadTx,
        *,
        unit_id: str,
        environment: TradingEnvironment | None = None,
        cycle_id: str | None = None,
    ) -> tuple[FillRecord, ...]: ...
    def cancel_order(self, order_id: str, key: str) -> Order: ...


class TradingTerminal(Protocol):
    """
    注入的终端边界；调用有期限，结果未知时仅核对。下单内部只在发送许可事务中同步提交原生命令。
    """

    def send(self, order_id: str, plan: Plan, deadline: datetime) -> OrderEvidence: ...
    def query(self, order: Order, deadline: datetime) -> OrderEvidence: ...
    def cancel(self, order: Order, deadline: datetime) -> OrderEvidence: ...
