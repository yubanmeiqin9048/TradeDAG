from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep
from typing import Any, Self
from uuid import uuid4
from weakref import WeakKeyDictionary

from fastapi.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    BookLevel,
    PluginDescriptor,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    Stamp,
    is_etf_security,
    is_ordinary_stock,
)
from tradedag_sdk.market import AuctionResult, AuctionSession
from tradedag_sdk.types import PositionKey, Side

from tests.support.scenes import BASE, OfflineMarketCapability, Scene
from tests.support.terminal_fake import offline_descriptor
from tradedag.formula.models import ConstantValue
from tradedag.kernel.rules import auction_at
from tradedag.kernel.tx import ReadTx, UnitOfWork
from tradedag.platform.db import resource_revision
from tradedag.runtime import open_workbench
from tradedag.trading import AccountService, WorkbenchLedger
from tradedag.trading.models import (
    AccountBaseline,
    AccountHolding,
    AccountReconciliation,
    AccountSnapshot,
    FeeRule,
    Fill,
    Order,
    Plan,
    ReconciliationCheck,
    ReconciliationChecks,
    TerminalOrderEvidence,
    UnitConfig,
)
from tradedag.workflow.models import Pricing, TradeRule

LEDGER_NOW = datetime(2026, 11, 23, 10, tzinfo=timezone(timedelta(hours=8)))
LEDGER_STOCK = Security("SH", "600000")
LEDGER_CONFIG = UnitConfig("长线", 2)
LEDGER_RULE = FeeRule(
    Decimal("0.00025"),
    Decimal(5),
    Decimal("0.00001"),
    Decimal("0.0005"),
    Decimal("0.00025"),
    Decimal(5),
)
MATCH_STOCK = Security("SZ", "000001")
MORNING_STOCK = Security("SZ", "000002")


def make_edge(edge_id: str, src: str, src_port: str, dst: str, dst_port: str, kind: str = "data") -> dict[str, Any]:
    return {
        "edge_id": edge_id,
        "source_node_id": src,
        "source_port_id": src_port,
        "target_node_id": dst,
        "target_port_id": dst_port,
        "kind": kind,
    }


def make_manual_trigger(node_id: str, name: str = "手动入口") -> dict[str, Any]:
    return {
        "node_id": node_id,
        "name": name,
        "x": 0,
        "y": 0,
        "enabled": True,
        "config": {"kind": "trigger", "name": name, "schedule": {"mode": "manual"}},
    }


def securities_node(*securities: Security) -> dict[str, object]:
    return {
        "kind": "securities",
        "securities": [{"market": sec.market, "code": sec.code} for sec in securities],
    }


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
            "opening_auction": False,
            "closing_auction": False,
            "pre_submit": False,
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
            "opening_auction": False,
            "closing_auction": False,
            "pre_submit": False,
        },
    }


def save_graph(
    scene: Scene,
    wid: str,
    rev: str,
    nodes: dict[str, Any],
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
            for idx, (src, dst) in enumerate(edges)
        ],
    }
    return scene.call("POST", f"workflows/{wid}/revisions", {"expected_revision_id": rev, "graph": payload})


class Evidence:
    def __init__(self, db: UnitOfWork) -> None:
        self.db = db
        self.snapshot = AccountSnapshot(
            "s1", LEDGER_NOW, Decimal(10000), (AccountHolding(LEDGER_STOCK, 300, 300),), Decimal(0), 0
        )

    @property
    def snapshot(self) -> AccountSnapshot:
        with self.db.read() as tx:
            revision = resource_revision(tx)
        identity = self._snapshot.account_snapshot_id.split(":revision=")[0]
        return replace(
            self._snapshot,
            resource_revision=revision,
            account_snapshot_id=f"{identity}:revision={revision}" if revision else identity,
        )

    @snapshot.setter
    def snapshot(self, value: AccountSnapshot) -> None:
        self._snapshot = value

    def account(self, deadline: datetime) -> AccountSnapshot:
        assert deadline > LEDGER_NOW
        return self.snapshot

    def query(self, order: Order, deadline: datetime) -> TerminalOrderEvidence:
        assert deadline > LEDGER_NOW
        fill = Fill("identified", order.order_id, "ext", LEDGER_NOW.date(), 100, Decimal(1000))
        return TerminalOrderEvidence(
            "ev",
            order.order_id,
            "ext",
            LEDGER_NOW,
            LEDGER_NOW.date(),
            "离线原单回报",
            "remainder_cancelled",
            100,
            200,
            (fill,),
        )

    def now(self) -> datetime:
        return LEDGER_NOW

    def monotonic(self) -> float:
        return 0.0

    def trading_day(self, day: date) -> str:
        return "open" if day.weekday() < 5 else "closed"

    def held_days(self, bought: date, as_of: date) -> int:
        return sum((bought + timedelta(days=i)).weekday() < 5 for i in range(1, (as_of - bought).days + 1))


class FixtureAccountOrchestrator:
    def __init__(
        self,
        account: AccountService,
        ledger: WorkbenchLedger,
        read_account: Callable[[datetime], AccountSnapshot],
    ) -> None:
        self.account = account
        self.ledger = ledger
        self.read_account = read_account

    def refresh_account(self) -> AccountReconciliation:
        now = self.ledger.clock.now()
        snapshot = self.read_account(now + timedelta(seconds=5))
        day = now.date()
        verified = ReconciliationCheck("verified", None)
        cash = verified if snapshot.available_cash is not None else ReconciliationCheck("failed", "现金证据不可用")
        checks = ReconciliationChecks(verified, verified, cash, verified, verified)
        result = AccountReconciliation(cash == verified, now, day, checks, snapshot)
        if not result.complete:
            return result
        with self.ledger.uow.write() as tx:
            self.account.save_reconciled_account(tx, snapshot)
            self.ledger.establish_external_baseline(tx, snapshot)
            self.account.save_account_baseline(
                tx,
                AccountBaseline(
                    snapshot.account_snapshot_id, snapshot.received_at, now, now, day, day, snapshot.resource_revision
                ),
            )
            self.account.save_reconciliation(tx, result)
        return result

    def require_allocation(self, tx: ReadTx, result: AccountReconciliation) -> None:
        if not result.complete:
            raise Rejected(Problem("read_failed", result.checks.cash.reason or "账户证据不可用"))
        assert result.snapshot is not None
        assert self.account.basis_matches(tx, result.snapshot.account_snapshot_id)

    def confirm_allocation(self, allocation_id: str):
        view = self.account.get_allocation(allocation_id)
        if view.status == "confirmed":
            return view
        result = self.refresh_account()
        with self.ledger.uow.write() as tx:
            view = self.account.get_allocation_in_tx(tx, allocation_id)
            if view.status == "confirmed":
                return view
            self.require_allocation(tx, result)
            assert result.snapshot is not None
            return self.account.commit_confirmed_allocation(tx, allocation_id, result.snapshot.account_snapshot_id)


_FIXTURE_ORCHESTRATORS: WeakKeyDictionary[AccountService, FixtureAccountOrchestrator] = WeakKeyDictionary()


def wire_fixture_reconciliation(
    account: AccountService,
    ledger: WorkbenchLedger,
    read_account: Callable[[datetime], AccountSnapshot],
) -> FixtureAccountOrchestrator:
    orchestrator = FixtureAccountOrchestrator(account, ledger, read_account)
    _FIXTURE_ORCHESTRATORS[account] = orchestrator
    return orchestrator


def reconcile_fixture(account: AccountService) -> AccountSnapshot:
    result = _FIXTURE_ORCHESTRATORS[account].refresh_account()
    assert result.snapshot is not None
    return result.snapshot


def confirm_allocation_fixture(account: AccountService, allocation_id: str):
    return _FIXTURE_ORCHESTRATORS[account].confirm_allocation(allocation_id)


def make_plan(
    uid: str, side: Side = "buy", *, shares: int = 300, fee: str = "6", stock: Security = LEDGER_STOCK
) -> Plan:
    return Plan(
        "p",
        "batch",
        ("intent",),
        "node",
        PositionKey(uid, stock),
        side,
        Decimal(10),
        shares,
        Decimal(fee),
        LEDGER_RULE,
        TradeRule(1, Pricing("value", value=ConstantValue(10.0, "yuan"))),
        (),
        LEDGER_NOW,
        LEDGER_NOW + timedelta(minutes=1),
        "authorized",
        None,
    )


class MatchingMarketCapability(OfflineMarketCapability):
    def __init__(self, scene: MatchingScene) -> None:
        super().__init__(scene.clock)
        self._scene = scene

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: Any = None,
    ) -> dict[Security, Quote | Problem]:
        del stop
        scene_ref = self._scene
        want_book = "book" in fields
        out: dict[Security, Quote | Problem] = {}
        for security in securities:
            scene_ref.quote_calls += 1
            if scene_ref.quote_override is not None:
                out[security] = scene_ref.quote_override(security, deadline)
                continue
            now = scene_ref.clock.now()
            day = now.astimezone(BEIJING).date()
            stamp = Stamp(
                uuid4().hex,
                now,
                scene_ref.source_time.get(security),
                day,
                "offline_market",
                sequence=scene_ref.sequence.get(security),
            )
            last = scene_ref.last_price.get(security, Decimal("10.00"))
            vol = scene_ref.volume_shares.get(security, Decimal(100000))
            out[security] = Quote(
                security=security,
                stamp=stamp,
                last=last,
                open=Decimal("10.00"),
                previous_close=Decimal("10.00"),
                change_rate=last / Decimal("10.00") - 1,
                bids=scene_ref.bids.get(security, (BookLevel(1, Decimal("9.99"), Decimal(1000)),)) if want_book else (),
                asks=scene_ref.asks.get(security, (BookLevel(1, Decimal("10.05"), Decimal(1000)),))
                if want_book
                else (),
                book_stamp=stamp if want_book else None,
                high=max(last, Decimal("10.00")),
                volume_shares=vol,
                amount=last * vol,
                low=min(last, Decimal("10.00")),
                problems=(),
                iopv=self.iopv.get(security),
            )
        return out

    def facts(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: Any = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        del deadline, stop
        scene_ref = self._scene
        financial = bool(set(fields) & {"circulating_shares", "total_shares"})
        want_st = "st" in fields
        want_suspended = "suspended" in fields
        want_limits = bool(set(fields) & {"upper_limit", "lower_limit"})
        out: dict[Security, SecurityFacts | Problem] = {}
        for security in securities:
            now = scene_ref.clock.now()
            stamp = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), "offline_market")
            etf = is_etf_security(security)
            stock = is_ordinary_stock(security)
            out[security] = SecurityFacts(
                security=replace(security, name="场内ETF" if etf else "平安银行"),
                stamp=stamp,
                ordinary_a_share=stock,
                st=False if want_st else None,
                suspended=scene_ref.suspended.get(security, False) if want_suspended else None,
                circulating_shares=Decimal(1_000_000) if financial and stock else None,
                total_shares=Decimal(2_000_000) if financial and stock else None,
                finance_stamp=stamp if financial and stock else None,
                exchange_traded_etf=etf,
                t_plus_zero=self.t_plus_zero.get(security, False if stock else None),
                upper_limit=scene_ref.upper_limit.get(security, Decimal("11.00")) if want_limits else None,
                lower_limit=scene_ref.lower_limit.get(security, Decimal("9.00")) if want_limits else None,
            )
        return out


class MatchingScene(Scene):
    def _create_market_capability(self) -> MatchingMarketCapability:
        return MatchingMarketCapability(self)

    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.auction_codes = ["000001"]
        self.bids: dict[Security, tuple[BookLevel, ...]] = {
            MATCH_STOCK: (BookLevel(1, Decimal("9.99"), Decimal(1000)),),
        }
        self.asks: dict[Security, tuple[BookLevel, ...]] = {
            MATCH_STOCK: (BookLevel(1, Decimal("10.05"), Decimal(1000)),),
        }
        self.last_price: dict[Security, Decimal] = {MATCH_STOCK: Decimal("10.00")}
        self.volume_shares: dict[Security, Decimal] = {MATCH_STOCK: Decimal(100000)}
        self.upper_limit: dict[Security, Decimal] = {MATCH_STOCK: Decimal("11.00")}
        self.lower_limit: dict[Security, Decimal] = {MATCH_STOCK: Decimal("9.00")}
        self.source_time: dict[Security, datetime | None] = {}
        self.sequence: dict[Security, int | None] = {}
        self.suspended: dict[Security, bool] = {}
        self.quote_override: Callable[[Security, datetime], Quote] | None = None
        self.quote_calls = 0

    @contextmanager
    def open(
        self,
        path: Path | None = None,
        *,
        change_feed: Any = None,
        plugin_available: bool = True,
    ) -> Generator[Self]:
        with super().open(path, change_feed=change_feed, plugin_available=plugin_available):
            yield self

    @contextmanager
    def open_sim(self, *, plugin_available: bool = False) -> Generator[Self]:
        with self.open(plugin_available=plugin_available):
            yield self

    def tick_market(
        self, security: Security = MATCH_STOCK, *, step_seconds: int = 1, expect_update: bool = True
    ) -> dict[str, Any] | None:
        self.clock.at += timedelta(seconds=step_seconds)
        target = self.clock.now()
        self.wake_scheduler()
        end = monotonic() + 5.0
        latest = None
        while monotonic() < end:
            status = next(item for item in self.call("GET", "status") if item["service"] == "scheduler")
            assert status["state"] != "failed", status
            if status["checked_at"] and datetime.fromisoformat(status["checked_at"]) == target:
                latest = self.call("GET", f"market/updates/{security.market}/{security.code}")
                if not expect_update:
                    return latest
                if latest and datetime.fromisoformat(latest["observed_at"]) == target:
                    stamp = latest["stamp"]
                    if self.quote_override is not None or (
                        stamp is not None
                        and datetime.fromisoformat(stamp["received_at"]) == target
                        and stamp["sequence"] == self.sequence.get(security)
                    ):
                        return latest
            self.wake_scheduler()
            sleep(0.01)
        raise AssertionError(f"等待行情调度完成超时: {target.isoformat()}，最后更新为 {latest}")


def create_sim_unit(
    scene: MatchingScene,
    name: str,
    initial_cash: str = "100000",
    *,
    max_holdings: int = 1,
    fee_rule: dict[str, str] | None = None,
) -> dict[str, Any]:
    unit = scene.call(
        "POST",
        "units",
        {
            "environment": "simulated",
            "name": name,
            "max_holdings": max_holdings,
            "initial_cash": initial_cash,
        },
    )
    if fee_rule is not None:
        unit = scene.call("PUT", f"units/{unit['unit_id']}/fee-rule", fee_rule)
    return unit


class AuctionMarketCapability(MatchingMarketCapability):
    def __init__(self, scene: AuctionScene) -> None:
        super().__init__(scene)
        self._auction_scene = scene

    def auction(
        self, security: Security, day: date, session: AuctionSession, deadline: datetime, *, stop: Any = None
    ) -> AuctionResult:
        scene_ref = self._auction_scene
        scene_ref.auction_calls.append((security, day, session))
        spec = scene_ref.auctions.get((security, session))
        if isinstance(spec, BaseException):
            raise spec
        if spec is not None and not isinstance(spec, tuple):
            return spec(security, day, session, deadline)
        now = scene_ref.clock.now()
        at = auction_at(day, session)
        stamp = Stamp(uuid4().hex, now, at, day, "offline_market")
        if spec is None:
            return AuctionResult(
                security,
                stamp,
                session,
                None,
                None,
                Problem("missing_input", "行情来源未返回最终竞价结果。", subject=security),
            )
        price, shares, problem = spec
        return AuctionResult(security, stamp, session, price, shares, problem)


class AuctionScene(MatchingScene):
    def _create_market_capability(self) -> AuctionMarketCapability:
        return AuctionMarketCapability(self)

    def __init__(self, path: Path, *, start: datetime | None = None) -> None:
        super().__init__(path)
        self.morning_codes = ["000001"]
        if start is not None:
            self.clock.at = start
        self.auctions: dict[
            tuple[Security, AuctionSession],
            tuple[Decimal | None, int | None, Problem | None]
            | Callable[[Security, date, AuctionSession, datetime], AuctionResult]
            | BaseException,
        ] = {}
        self.auction_calls: list[tuple[Security, date, AuctionSession]] = []

    @contextmanager
    def open_sim(self, *, plugin_available: bool = False):
        self.scheduler_wake.clear()
        injected: tuple[PluginDescriptor, ...] = (
            (offline_descriptor(self.plugin), self.sources_plugin, self.market_plugin)
            if plugin_available
            else (self.sources_plugin, self.market_plugin)
        )
        with (
            open_workbench(
                self.path,
                port=9001,
                clock=self.clock,
                plugins=injected,
                scheduler_wake=self.scheduler_wake,
                scheduler_interval=3600,
                synchronous="OFF",
            ) as app,
            TestClient(
                app, base_url=BASE + "/api/workbench/", client=("127.0.0.1", 1122), headers={"Origin": BASE}
            ) as http,
        ):
            self.http = http
            yield self

    def tick_at(
        self,
        target: datetime,
        *,
        security: Security = MORNING_STOCK,
        expect_update: bool = True,
    ) -> dict[str, Any] | None:
        self.clock.at = target
        self.wake_scheduler()
        end = monotonic() + 5.0
        while monotonic() < end:
            status = next(item for item in self.call("GET", "status") if item["service"] == "scheduler")
            assert status["state"] != "failed", status
            if status["checked_at"] and datetime.fromisoformat(status["checked_at"]) == target:
                latest = self.call("GET", f"market/updates/{security.market}/{security.code}")
                if not expect_update:
                    return latest
                if latest and datetime.fromisoformat(latest["observed_at"]) >= target:
                    return latest
            sleep(0.01)
        raise AssertionError(f"等待行情调度完成超时: {target.isoformat()}")

    def run_now(self, workflow_id: str, revision_id: str, entry: str = "entry") -> str:
        rid = self.run(workflow_id, revision_id, entry=entry, wait=False)
        self.wait_run(rid, advance_clock=False)
        return rid
