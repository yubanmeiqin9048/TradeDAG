from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime

from tradedag_sdk.data import Stamp
from tradedag_sdk.types import Problem, Rejected, Security

from tradedag.market.models import MarketData
from tradedag.sources.models import SourceResult
from tradedag.trading.models import OpenOrderSnapshot, OrderEventFacts, Position
from tradedag.watchlist.models import WatchlistMember

from ..collections import order_key
from ..models import (
    ComputedValue,
    Member,
    MemberHolding,
    MemberOpenOrder,
    SecuritiesNode,
    SourceNode,
    WatchlistEventFacts,
)
from .common import Evidence, NodeExecution, PortDelivery, identity


def evaluate_event_trigger(
    *,
    node_id: str,
    event_id: str | None,
    watchlist_event: WatchlistEventFacts | None,
    order_event: OrderEventFacts | None,
    read_order_positions: Sequence[Position],
    market: MarketData,
    evidence: Evidence,
    now: datetime,
    day: date,
    result_seconds: int,
) -> NodeExecution:
    """
    将事件入口触发载荷（股票池变更或委托成交/终结事件）转换为标准有序成员集合并输出到 out 端口。
    """
    members: list[Member] = []
    if watchlist_event is not None:
        evidence.add(
            Stamp(
                event_id or identity(),
                watchlist_event.event_time,
                None,
                day,
                f"watchlist_event:{watchlist_event.watchlist_id}",
            )
        )
        for wm in watchlist_event.members:
            computed = tuple(
                ComputedValue(
                    source_node_id=sf.source_node_id or "",
                    source_node_name=sf.source_node_name or watchlist_event.watchlist_name,
                    name=sf.name,
                    value=sf.value,
                    unit=sf.unit,
                    computed_at=sf.computed_at or wm.entered_at,
                    problem=sf.problem,
                )
                for sf in wm.snapshot_fields
            )
            members.append(
                Member(
                    wm.security,
                    wm.source_ids,
                    {},
                    (),
                    wm.entry_score,
                    wm.entry_rank,
                    None,
                    None,
                    computed_fields=computed,
                    watchlist_snapshot=wm,
                ).with_name(wm.security.name or market.cached_name(wm.security))
            )
    elif order_event is not None:
        evidence.add(
            Stamp(
                event_id or identity(),
                order_event.event_time,
                None,
                day,
                f"order_event:{order_event.order_id}",
            )
        )
        evidence.add(Stamp(identity(), now, None, day, "ledger.positions"), result_seconds)
        held = next(
            (
                p
                for p in read_order_positions
                if p.position.security.market == order_event.security.market
                and p.position.security.code == order_event.security.code
            ),
            None,
        )
        holdings: tuple[MemberHolding, ...] = ()
        shares = 0
        if held is not None and held.shares > 0:
            holdings = (MemberHolding(order_event.unit_id, held.shares, held.sellable_shares, held.cost_price),)
            shares = held.shares
        members.append(
            Member(
                order_event.security,
                (),
                {},
                (),
                None,
                None,
                None,
                shares,
                holdings=holdings,
                unit_ids=(order_event.unit_id,),
                order_event=order_event,
            ).with_name(order_event.security.name or market.cached_name(order_event.security))
        )
    else:
        raise Rejected(Problem("invalid", "事件入口缺少触发事件载荷", node_id=node_id))

    ordered = tuple(members)
    return NodeExecution(
        "succeeded",
        (PortDelivery("out", ordered), PortDelivery("start", ())),
        total=len(ordered),
        skipped_total=0,
    )


def evaluate_securities(
    config: SecuritiesNode,
    *,
    market: MarketData,
    evidence: Evidence,
    now: datetime,
    day: date,
) -> tuple[Member, ...]:
    """
    构造手动指定证券节点的规范有序成员集合并补充已知简称。
    """
    evidence.add(Stamp(identity(), now, None, day, "workflow.securities"))
    return tuple(
        Member(sec, (), {}, (), None, None, None, None).with_name(sec.name or market.cached_name(sec))
        for sec in sorted(config.securities, key=order_key)
    )


def evaluate_watchlist(
    watchlist_id: str,
    members: Sequence[WatchlistMember],
    *,
    market: MarketData,
    evidence: Evidence,
    now: datetime,
    day: date,
) -> tuple[Member, ...]:
    """
    将股票池当前有效成员列表转换为携带冻结入池快照的节点输出成员。
    """
    evidence.add(Stamp(identity(), now, None, day, f"watchlist:{watchlist_id}"))
    return tuple(
        Member(
            wm.security,
            wm.source_ids,
            {},
            (),
            None,
            None,
            None,
            None,
            watchlist_snapshot=wm,
        ).with_name(wm.security.name or market.cached_name(wm.security))
        for wm in members
    )


def evaluate_source(
    config: SourceNode,
    data: SourceResult,
    *,
    market: MarketData,
    evidence: Evidence,
    day: date,
    source_snapshots: dict[str, frozenset[Security]],
) -> tuple[Member, ...]:
    """
    将已就绪选股来源快照去重排序为成员集合，并登记来源快照以供下游集合运算统计命中数。
    """
    assert data.snapshot_id is not None
    evidence.add(Stamp(data.snapshot_id, data.received_at, None, day, data.plugin_id))
    source_ref = f"{data.plugin_id}/{config.strategy_id}"
    unique_members = tuple(sorted(set(data.members), key=order_key))
    source_snapshots[source_ref] = frozenset(unique_members)
    return tuple(
        Member(sec, (source_ref,), {}, (), None, None, None, None, strategy_hit_count=1).with_name(
            sec.name or market.cached_name(sec)
        )
        for sec in unique_members
    )


def evaluate_positions(
    positions: Sequence[Position],
    *,
    market: MarketData,
    evidence: Evidence,
    now: datetime,
    day: date,
    result_seconds: int,
) -> tuple[Member, ...]:
    """
    按市场和代码汇聚所选交易单元的持仓并保留各单元归属及含费成本明细。
    """
    evidence.add(Stamp(identity(), now, None, day, "ledger.positions"), result_seconds)
    by_sec: dict[Security, list[MemberHolding]] = {}
    names: dict[Security, str | None] = {}
    for p in sorted(positions, key=lambda item: order_key(item.position)):
        sec = Security(p.position.security.market, p.position.security.code)
        by_sec.setdefault(sec, []).append(MemberHolding(p.position.unit_id, p.shares, p.sellable_shares, p.cost_price))
        if sec not in names or (not names[sec] and p.position.security.name):
            names[sec] = p.position.security.name
    return tuple(
        Member(
            replace(sec, name=names.get(sec)),
            (),
            {},
            (),
            None,
            None,
            None,
            sum(h.shares for h in holdings),
            holdings=tuple(holdings),
            unit_ids=tuple(h.unit_id for h in holdings),
        ).with_name(names.get(sec) or market.cached_name(sec))
        for sec, holdings in sorted(by_sec.items(), key=lambda pair: order_key(pair[0]))
    )


def evaluate_open_orders(
    orders: Sequence[OpenOrderSnapshot],
    *,
    market: MarketData,
    evidence: Evidence,
    now: datetime,
    day: date,
    result_seconds: int,
) -> tuple[Member, ...]:
    """
    按市场和代码汇聚当前未终结在途委托并保留各原单限价、进度与等待秒数。
    """
    evidence.add(Stamp(identity(), now, None, day, "execution.open_orders"), result_seconds)
    by_sec_orders: dict[Security, list[MemberOpenOrder]] = {}
    order_names: dict[Security, str | None] = {}
    for o in orders:
        sec = Security(o.security.market, o.security.code)
        by_sec_orders.setdefault(sec, []).append(
            MemberOpenOrder(
                order_id=o.order_id,
                plan_id=o.plan_id,
                workflow_id=o.workflow_id,
                source_node_id=o.source_node_id,
                unit_id=o.unit_id,
                environment=o.environment,
                side=o.side,
                order_price=o.order_price,
                order_shares=o.order_shares,
                filled_shares=o.filled_shares,
                remaining_shares=o.remaining_shares,
                status=o.status,
                submitted_at=o.submitted_at,
                wait_seconds=max(0.0, (now - o.submitted_at).total_seconds()),
            )
        )
        if sec not in order_names or (not order_names[sec] and o.security.name):
            order_names[sec] = o.security.name
    return tuple(
        Member(
            replace(sec, name=order_names.get(sec)),
            (),
            {},
            (),
            None,
            None,
            None,
            None,
            unit_ids=tuple(sorted({item.unit_id for item in sec_orders})),
            open_orders=tuple(sec_orders),
        ).with_name(order_names.get(sec) or market.cached_name(sec))
        for sec, sec_orders in sorted(by_sec_orders.items(), key=lambda pair: order_key(pair[0]))
    )


__all__ = [
    "evaluate_event_trigger",
    "evaluate_open_orders",
    "evaluate_positions",
    "evaluate_securities",
    "evaluate_source",
    "evaluate_watchlist",
]
