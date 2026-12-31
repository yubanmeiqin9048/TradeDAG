from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

from fastapi.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
    Bar,
    BookLevel,
    Clock,
    ConfigField,
    ConfigValue,
    History,
    InputSpec,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Quote,
    Security,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID, MarketCapability, StopSignal

from tests.support.scenes import BASE, Scene
from tradedag.formula.models import ConstantValue, Reference
from tradedag.kernel.tx import ReadTx
from tradedag.kernel.types import PositionKey
from tradedag.platform.db.schema import resource_revision
from tradedag.trading.models import FeeRule, Fill, Plan
from tradedag.workflow.models import Pricing, TradeRule


class ReferencesView:
    saved: tuple[Reference, ...] = ()

    def references(self, tx: ReadTx, formula_id: str) -> tuple[Reference, ...]:
        assert resource_revision(tx) >= 0
        return tuple(r for r in self.saved if r.use.formula_id == formula_id)


def buy_node(
    unit_ids: list[str], *, confirmation: str = "manual", priority: int = 1, price: str = "10", shares: int = 10000
) -> dict[str, Any]:
    return {
        "kind": "trade",
        "action": "buy",
        "unit_scope": "fixed",
        "unit_ids": unit_ids,
        "sizing": {"mode": "fixed_shares", "value": {"kind": "constant", "value": shares, "unit": "shares"}},
        "rule": {
            "priority": priority,
            "pricing": {"mode": "value", "value": {"kind": "constant", "value": float(price), "unit": "yuan"}},
            "confirmation": confirmation,
        },
    }


def sell_node(*, confirmation: str = "manual", priority: int = 1, price: str = "10") -> dict[str, Any]:
    return {
        "kind": "trade",
        "action": "sell",
        "unit_scope": "inherit",
        "unit_ids": [],
        "sizing": {"mode": "all", "value": None},
        "rule": {
            "priority": priority,
            "pricing": {"mode": "value", "value": {"kind": "constant", "value": float(price), "unit": "yuan"}},
            "confirmation": confirmation,
        },
    }


def _sim_unit(scene: Scene, name: str, initial_cash: str = "20000", max_holdings: int = 2) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        scene.call(
            "POST",
            "units",
            {
                "environment": "simulated",
                "name": name,
                "max_holdings": max_holdings,
                "initial_cash": initial_cash,
            },
        ),
    )


def _save_graph(
    scene: Scene,
    wid: str,
    rev: str,
    nodes: dict[str, dict[str, Any]],
    edges: list[tuple[str, str]],
    entries: dict[str, list[str]],
) -> dict[str, Any]:
    triggers = {eid: {"kind": "trigger", "name": eid, "schedule": {"mode": "manual"}} for eid in entries}
    all_nodes = {**triggers, **nodes}
    payload = {
        "nodes": [{"node_id": nid, "x": 0, "y": 0, "enabled": True, "config": cfg} for nid, cfg in all_nodes.items()],
        "edges": [
            {
                "edge_id": f"{eid}-{root}",
                "source_node_id": eid,
                "source_port_id": "start",
                "target_node_id": root,
                "target_port_id": "start",
                "kind": "start",
            }
            for eid, roots in entries.items()
            for root in roots
        ]
        + [
            {
                "edge_id": f"{src}-{dst}-{idx}",
                "source_node_id": src,
                "source_port_id": "out",
                "target_node_id": dst,
                "target_port_id": "in",
                "kind": "data",
            }
            for idx, (src, dst) in enumerate(edges, 1)
        ],
    }
    return cast(
        dict[str, Any],
        scene.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": payload}),
    )


def _seed_sim_holding(
    scene: Scene,
    unit: dict[str, Any],
    code: str,
    shares: int,
    price: Decimal,
    bought: date,
) -> None:
    ledger = cast(Any, scene.http.app).state.ledger
    sec = Security("SZ" if code.startswith(("0", "3")) else "SH", code)
    fee_rule = FeeRule(
        Decimal(unit["fee_rule"]["commission_rate"]),
        Decimal(unit["fee_rule"]["minimum_commission"]),
        Decimal(unit["fee_rule"]["transfer_fee_rate"]),
        Decimal(unit["fee_rule"]["stamp_tax_rate"]),
        Decimal(unit["fee_rule"]["etf_commission_rate"]),
        Decimal(unit["fee_rule"]["etf_minimum_commission"]),
    )
    amount = price * shares
    fee = ledger.cumulative_fee(fee_rule, "buy", amount, sec)
    p = Plan(
        plan_id=uuid4().hex,
        batch_id=uuid4().hex,
        intent_ids=(uuid4().hex,),
        main_node_id="seed",
        position=PositionKey(unit["unit_id"], sec),
        side="buy",
        limit_price=price,
        shares=shares,
        estimated_fee=fee,
        fee_rule=fee_rule,
        rule=TradeRule(1, Pricing("value", value=ConstantValue(float(price), "yuan"))),
        input_ids=(),
        generated_at=datetime.combine(bought, datetime.min.time(), BEIJING),
        deadline=datetime.combine(bought, datetime.max.time(), BEIJING),
        status="submitted",
        reason=None,
        cycle_id=unit["cycle_id"],
        environment="simulated",
    )
    oid = uuid4().hex
    fill = Fill(uuid4().hex, oid, "", bought, shares, amount)
    with ledger.uow.write() as tx:
        ledger.reserve(tx, oid, p, None)
        ledger.apply_fill(tx, p, fill, 0, Decimal(0))


def node(node_id: str, config: dict[str, Any]) -> dict[str, Any]:
    if config["kind"] == "trigger":
        config = {
            "schedule": {"mode": "manual"},
            "run_seconds": 300,
            "result_seconds": 60,
            "plan_seconds": 60,
            **config,
        }
    return {"node_id": node_id, "config": config, "x": 0, "y": 0, "enabled": True, "name": ""}


def edge(
    a: str,
    b: str,
    kind: str,
    source_port: str | None = None,
    target_port: str | None = None,
    edge_id: str | None = None,
) -> dict[str, Any]:
    sp = source_port or ("start" if kind == "start" else "out")
    tp = target_port or ("start" if kind == "start" else "in")
    default_id = f"{a}:{sp}-{b}:{tp}" if (source_port is not None or target_port is not None) else f"{a}-{b}"
    return {
        "edge_id": edge_id or default_id,
        "source_node_id": a,
        "source_port_id": sp,
        "target_node_id": b,
        "target_port_id": tp,
        "kind": kind,
    }


def _manual_trigger(node_id: str, name: str = "手动入口") -> dict[str, Any]:
    return {
        "node_id": node_id,
        "name": name,
        "x": 0.0,
        "y": 0.0,
        "enabled": True,
        "config": {
            "kind": "trigger",
            "name": name,
            "schedule": {"mode": "manual"},
            "run_seconds": 300,
            "result_seconds": 120,
            "plan_seconds": 300,
        },
    }


def _edge(eid: str, src: str, sp: str, dst: str, dp: str, kind: str = "data") -> dict[str, Any]:
    return {
        "edge_id": eid,
        "source_node_id": src,
        "source_port_id": sp,
        "target_node_id": dst,
        "target_port_id": dp,
        "kind": kind,
    }


def _make_market_capability(
    clock: Clock,
    *,
    price: Decimal,
    raw_source: str = "raw",
    on_quote: Any = None,
) -> MarketCapability:
    class _Capability(MarketCapability):
        def quotes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, Quote | Problem]:
            want_book = "book" in fields
            out: dict[Security, Quote | Problem] = {}
            for security in securities:
                if on_quote is not None:
                    on_quote(security, deadline, stop)
                now = clock.now()
                evidence = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), raw_source)
                out[security] = Quote(
                    security=security,
                    stamp=evidence,
                    last=price,
                    open=price,
                    previous_close=Decimal("10.00"),
                    change_rate=price / Decimal("10.00") - 1,
                    bids=(BookLevel(1, price, Decimal(1000)),) if want_book else (),
                    asks=(BookLevel(1, price, Decimal(1000)),) if want_book else (),
                    book_stamp=evidence if want_book else None,
                    high=price,
                    volume_shares=Decimal(100000),
                    amount=price * Decimal(100000),
                    low=price,
                    problems=(),
                )
            return out

        def facts(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, SecurityFacts | Problem]:
            del deadline, stop
            financial = bool(set(fields) & {"circulating_shares", "total_shares"})
            want_st = "st" in fields
            want_suspended = "suspended" in fields
            want_limits = bool(set(fields) & {"upper_limit", "lower_limit"})
            out: dict[Security, SecurityFacts | Problem] = {}
            for security in securities:
                now = clock.now()
                evidence = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), raw_source)
                out[security] = SecurityFacts(
                    security=replace(security, name="平安银行"),
                    stamp=evidence,
                    ordinary_a_share=True,
                    st=False if want_st else None,
                    suspended=False if want_suspended else None,
                    circulating_shares=Decimal(1000000) if financial else None,
                    total_shares=Decimal(2000000) if financial else None,
                    finance_stamp=evidence if financial else None,
                    upper_limit=(Decimal("11.00") if price <= Decimal("11.00") else Decimal("14.00"))
                    if want_limits
                    else None,
                    lower_limit=Decimal("9.00") if want_limits else None,
                )
            return out

        def histories(
            self,
            securities: tuple[Security, ...],
            spec: InputSpec,
            as_of: datetime,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, History | Problem]:
            del deadline, stop
            out: dict[Security, History | Problem] = {}
            for security in securities:
                now = clock.now()
                evidence = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), raw_source)
                bars = tuple(
                    Bar(
                        start=(as_of - timedelta(days=offset)).replace(hour=9, minute=30),
                        end=(as_of - timedelta(days=offset)).replace(hour=15, minute=0),
                        complete=True,
                        open=price,
                        high=price,
                        low=price,
                        close=price,
                        volume_shares=Decimal(10000),
                        amount=price * Decimal(10000),
                    )
                    for offset in range(spec.window, 0, -1)
                )
                out[security] = History(security=security, spec=spec, stamp=evidence, bars=bars)
            return out

        def intraday_bars(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

        def daily_bars_range(
            self,
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

        def capital_changes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

    return _Capability()


def _make_market_plugin(
    pid: str,
    *,
    price: Decimal,
    fail_start_secret: str | None = None,
    reader: MarketCapability | None = None,
) -> PluginDescriptor:
    class _MarketPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: MarketCapability | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            if fail_start_secret is not None:
                raise RuntimeError(f"failed with {fail_start_secret}")
            self._cap = reader or _make_market_capability(self.context.clock, price=price, raw_source=f"raw_{pid}")

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == MARKET_CAPABILITY_ID else None

        def close(self) -> None:
            self._cap = None

    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id=pid,
            name=f"行情替身 {pid}",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
        ),
        plugin_class=_MarketPlugin,
    )


def _http_client(app: Any) -> TestClient:
    return TestClient(app, base_url=BASE + "/api/workbench/", client=("127.0.0.1", 1122), headers={"Origin": BASE})


def _call(http: TestClient, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    headers = {"Idempotency-Key": uuid4().hex}
    response = (
        http.request(method, path, headers=headers, json=body)
        if body is not None
        else http.request(method, path, headers=headers)
    )
    assert response.is_success, (method, path, response.text)
    return response.json()


def _trial_payload(expression: str, subject: dict[str, Any], *, output_name: str = "结果") -> dict[str, Any]:
    from tradedag.formula.validation import inspect_expression

    req = inspect_expression(expression)
    inputs = (
        None
        if req.mode == "none"
        else {
            "period": "day",
            "adjustment": "none",
            "include_in_progress": False,
            "window": 120 if req.uses_recursive_window else None,
        }
    )
    target: dict[str, Any] = (
        {"mode": "holding", "positions": [subject]}
        if "unit_id" in subject
        else {"mode": "security", "securities": [subject]}
    )
    return {
        **target,
        "definition": {
            "formula_id": "trial_tmp",
            "name": "试算",
            "text": f"{output_name}:{expression};",
            "parameters": [],
            "outputs": [{"name": output_name, "kind": "number"}],
        },
        "use": {
            "formula_id": "trial_tmp",
            "outputs": [output_name],
            "parameters": {},
            "inputs": inputs,
        },
    }
