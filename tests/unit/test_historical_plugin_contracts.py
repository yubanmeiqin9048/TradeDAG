from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import (
    FRAMEWORK_VERSION,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
    Security,
)
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    ObservedMember,
    SourceObservation,
    SourceReadMode,
    SourcesCapability,
    SourceStrategy,
    StopSignal,
)

from tradedag.platform.db.cluster import Settings, WorkbenchDatabase
from tradedag.plugin_host import ManagedSourceReader, default_capability_registry
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.runtime.workbench import open_workbench
from tradedag.sources.models import EphemeralPublications, Strategy
from tradedag.sources.publication import SourcePublicationService
from tradedag.sources.service import MultiSourceService, SourcePluginEntry, SourcesRouter

BJ = timezone(timedelta(hours=8))


class _FixedClock:
    def __init__(self, now: datetime) -> None:
        self._now = now
        self._origin = now

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return (self._now - self._origin).total_seconds()


def test_sources_v3_contract_version_strategy_point_in_time_and_as_of_forwarding(tmp_path: Path) -> None:
    assert SOURCES_API_VERSION == 3
    spec = default_capability_registry().get(SOURCES_CAPABILITY_ID)
    assert spec is not None
    assert spec.api_version == 3

    pit_strategy = SourceStrategy("morning_star", "早盘之星")
    assert pit_strategy.point_in_time is True
    non_pit_strategy = SourceStrategy("all_a_shares", "全市场目录", point_in_time=False)
    assert non_pit_strategy.point_in_time is False

    contract_default = Strategy("p1", "morning_star", "早盘之星")
    assert contract_default.point_in_time is True
    contract_non_pit = Strategy("p1", "all_a_shares", "全市场目录", point_in_time=False)
    assert contract_non_pit.point_in_time is False

    recorded_calls: list[tuple[str, date, datetime, datetime, tuple[ObservedMember, ...], SourceReadMode]] = []

    class _V3Sources(SourcesCapability):
        def strategies(self) -> tuple[SourceStrategy, ...]:
            return (pit_strategy, non_pit_strategy)

        def read(
            self,
            strategy_id: str,
            trading_date: date,
            as_of: datetime,
            deadline: datetime,
            *,
            observed: tuple[ObservedMember, ...] = (),
            mode: SourceReadMode = "live",
            stop: StopSignal | None = None,
        ) -> SourceObservation:
            del stop
            recorded_calls.append((strategy_id, trading_date, as_of, deadline, observed, mode))
            return SourceObservation(
                status="complete",
                members=(Security("SH", "600000", "浦发银行"),),
                received_at=as_of,
                available_at=as_of,
            )

    now = datetime(2026, 6, 10, 9, 31, tzinfo=BJ)
    deadline = now + timedelta(seconds=30)
    clock = _FixedClock(now)
    managed = ManagedSourceReader(_V3Sources())
    service = SourcePublicationService(clock, managed, plugin_id="demo_src")
    multi = MultiSourceService(
        clock,
        (SourcePluginEntry("demo_src", "演示来源", managed),),
        existing_services={"demo_src": service},
    )
    router = SourcesRouter(multi)
    try:
        catalog = router.strategies()
        assert [(s.strategy_id, s.point_in_time) for s in catalog] == [
            ("morning_star", True),
            ("all_a_shares", False),
        ]
        res_live = router.candidates("demo_src", "morning_star", now.date(), deadline)
        assert res_live.status == "complete"
        assert recorded_calls[-1][2] == now
        assert recorded_calls[-1][5] == "live"

        ephemeral = EphemeralPublications()
        res_trial = router.candidates_ephemeral("demo_src", "all_a_shares", now.date(), deadline, ephemeral)
        assert res_trial.status == "complete"
        assert recorded_calls[-1][2] == now
        assert recorded_calls[-1][3] == deadline
        assert recorded_calls[-1][5] == "live"

        res_replay = router.candidates_at(
            "demo_src", "all_a_shares", date(2026, 6, 9), datetime(2026, 6, 9, 10, 0, tzinfo=BJ), deadline, ephemeral
        )
        assert res_replay.status == "complete"
        assert recorded_calls[-1][5] == "replay"
    finally:
        router.close()

    class _HttpSourcePlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: _V3Sources | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            self._cap = _V3Sources()

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == SOURCES_CAPABILITY_ID else None

        def close(self) -> None:
            self._cap = None

    descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="demo_src",
            name="演示来源",
            version="2.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
            package_name="tradedag-demo-src",
            entry_point="demo_src:Plugin",
        ),
        plugin_class=_HttpSourcePlugin,
    )
    data_dir = tmp_path / "workbench"
    init_db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(init_db)
    settings.update_multiple_selection(SOURCES_CAPABILITY_ID, lambda _: ("demo_src",))
    with open_workbench(data_dir, port=9001, clock=clock, plugins=(descriptor,), synchronous="OFF") as wb:
        client = TestClient(
            wb,
            base_url="http://127.0.0.1:9001",
            client=("127.0.0.1", 3222),
            headers={"Origin": "http://127.0.0.1:9001"},
        )
        resp = client.get("/api/workbench/strategies")
        assert resp.status_code == 200
        groups = resp.json()
        assert len(groups) == 1
        assert [(s["strategy_id"], s["point_in_time"]) for s in groups[0]["strategies"]] == [
            ("morning_star", True),
            ("all_a_shares", False),
        ]


def test_market_v9_historical_models_capability_managed_reader_and_service() -> None:
    from decimal import Decimal

    import tradedag_sdk as plugin_api
    from tradedag_sdk import Problem, Rejected, Stamp
    from tradedag_sdk import market as market_api
    from tradedag_sdk.data import History, InputSpec, Quote, SecurityFacts
    from tradedag_sdk.market import (
        MARKET_API_VERSION,
        MARKET_CAPABILITY_ID,
        CapitalChanges,
        CorporateAction,
        HistoricalDailyBar,
        HistoricalDailyBars,
        HistoricalDailyMoneyFlow,
        HistoricalDailyMoneyFlows,
        HistoricalIntraday,
        HistoricalMinuteBar,
        HistoricalMinuteKind,
        HistoricalOpeningAuction,
        HistoricalPriceLimits,
        HistoricalTradeKind,
        HistoricalTrades,
        HistoricalTradeSide,
        HistoricalTradeTick,
        HistoricalTradeTimePrecision,
        MarketCapability,
    )

    from tradedag.market.service import MarketRouter, MarketService
    from tradedag.plugin_host import ManagedMarketReader

    assert MARKET_API_VERSION == 9
    spec = default_capability_registry().get(MARKET_CAPABILITY_ID)
    assert spec is not None
    assert spec.api_version == 9
    assert set(MarketCapability.__abstractmethods__) == {
        "quotes",
        "facts",
        "histories",
        "intraday_bars",
        "daily_bars_range",
        "capital_changes",
    }
    assert "historical_trades" not in MarketCapability.__abstractmethods__
    assert "daily_money_flows" not in MarketCapability.__abstractmethods__
    assert "opening_auctions" not in MarketCapability.__abstractmethods__
    assert not hasattr(MarketCapability, "historical_day_facts")
    assert not hasattr(MarketCapability, "closing_limits")
    assert not hasattr(ManagedMarketReader, "historical_day_facts")
    assert not hasattr(ManagedMarketReader, "closing_limits")
    assert not hasattr(market_api, "HistoricalDayFacts")
    assert not hasattr(plugin_api, "HistoricalDayFacts")

    for symbol in (
        "HistoricalMinuteKind",
        "HistoricalMinuteBar",
        "HistoricalIntraday",
        "HistoricalTradeKind",
        "HistoricalTradeSide",
        "HistoricalTradeTick",
        "HistoricalTradeTimePrecision",
        "HistoricalTrades",
        "HistoricalDailyBar",
        "HistoricalDailyBars",
        "HistoricalDailyMoneyFlow",
        "HistoricalDailyMoneyFlows",
        "HistoricalOpeningAuction",
        "HistoricalPriceLimits",
        "CorporateAction",
        "CapitalChanges",
    ):
        assert hasattr(market_api, symbol), f"market_api missing {symbol}"
        assert hasattr(plugin_api, symbol), f"plugin_api missing {symbol}"

    sec = Security("SH", "600000")
    prev_day = date(2026, 6, 8)
    day = date(2026, 6, 9)
    now = datetime(2026, 6, 10, 10, 0, tzinfo=BJ)
    deadline = now + timedelta(seconds=30)
    raw_stamp = Stamp("raw-id", now, None, day, "raw-src")

    minute_kind: HistoricalMinuteKind = "ohlc"
    trade_side: HistoricalTradeSide = "buy"
    trade_kind: HistoricalTradeKind = "opening_match"
    minute_precision: HistoricalTradeTimePrecision = "minute"
    extra_intraday = HistoricalIntraday(
        security=sec,
        trading_date=prev_day,
        stamp=raw_stamp,
        series_kind=minute_kind,
        previous_close=Decimal("9.90"),
        open_price=Decimal("9.95"),
        bars=(),
    )
    assert extra_intraday.extra_days == ()
    intraday = HistoricalIntraday(
        security=sec,
        trading_date=day,
        stamp=raw_stamp,
        series_kind=minute_kind,
        previous_close=Decimal("10.00"),
        open_price=Decimal("10.10"),
        bars=(
            HistoricalMinuteBar(
                start=datetime(2026, 6, 9, 9, 30, tzinfo=BJ),
                end=datetime(2026, 6, 9, 9, 31, tzinfo=BJ),
                open=Decimal("10.10"),
                high=Decimal("10.20"),
                low=Decimal("10.05"),
                close=Decimal("10.15"),
                volume_shares=Decimal(12000),
                amount=Decimal("121500.00"),
            ),
        ),
        extra_days=(extra_intraday,),
    )
    assert intraday.extra_days == (extra_intraday,)
    daily = HistoricalDailyBars(
        security=sec,
        start_date=date(2026, 6, 1),
        end_date=day,
        stamp=raw_stamp,
        bars=(
            HistoricalDailyBar(
                trading_date=day,
                open=Decimal("10.10"),
                high=Decimal("10.30"),
                low=Decimal("10.00"),
                close=Decimal("10.25"),
                volume_shares=Decimal(100000),
                amount=Decimal("1015000.00"),
            ),
        ),
        delisted=False,
        exhausted_start=True,
    )
    assert daily.exhausted_start is True
    changes = CapitalChanges(
        security=sec,
        stamp=raw_stamp,
        actions=(
            CorporateAction(
                ex_date=date(2026, 6, 5),
                cash_dividend_per_10=Decimal("3.00"),
                bonus_shares_per_10=Decimal("2.00"),
            ),
        ),
    )
    trades = HistoricalTrades(
        security=sec,
        trading_date=day,
        stamp=raw_stamp,
        previous_close=Decimal("10.00"),
        ticks=(
            HistoricalTradeTick(
                index=1,
                timestamp=datetime(2026, 6, 9, 9, 25, tzinfo=BJ),
                price=Decimal("10.10"),
                shares=5000,
                side=trade_side,
                kind=trade_kind,
            ),
        ),
    )
    assert trades.timestamp_precision == "second"
    minute_trades = HistoricalTrades(
        security=sec,
        trading_date=day,
        stamp=raw_stamp,
        previous_close=Decimal("10.00"),
        ticks=trades.ticks,
        timestamp_precision=minute_precision,
    )
    assert minute_trades.timestamp_precision == "minute"
    money_flows = HistoricalDailyMoneyFlows(
        security=sec,
        start_date=date(2026, 6, 1),
        end_date=day,
        stamp=raw_stamp,
        flows=(HistoricalDailyMoneyFlow(trading_date=day, main_net_inflow=Decimal("500000.00")),),
        exhausted_start=True,
    )
    opening_auction = HistoricalOpeningAuction(
        security=sec,
        trading_date=day,
        stamp=raw_stamp,
        price=Decimal("10.10"),
        matched_shares=5000,
        unmatched_shares=200,
        unmatched_amount=Decimal("2020.00"),
    )

    class _BaseV9Market(MarketCapability):
        def quotes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, Quote | Problem]:
            raise NotImplementedError

        def facts(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, SecurityFacts | Problem]:
            raise NotImplementedError

        def histories(
            self,
            securities: tuple[Security, ...],
            spec: InputSpec,
            as_of: datetime,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, History | Problem]:
            raise NotImplementedError

        def intraday_bars(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            del trading_date, deadline, stop
            return {security: intraday for security in securities}

        def daily_bars_range(
            self,
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDailyBars | Problem]:
            del start_date, end_date, deadline, stop
            return {security: daily for security in securities}

        def capital_changes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, CapitalChanges | Problem]:
            del deadline, stop
            return {security: changes for security in securities}

    base_cap = _BaseV9Market()
    with pytest.raises(Rejected) as missing_trades:
        base_cap.historical_trades(sec, day, deadline)
    assert missing_trades.value.problem.code == "missing_input"
    assert base_cap.daily_money_flows((sec,), date(2026, 6, 1), day, deadline) == {}
    assert base_cap.opening_auctions((sec,), day, deadline) == {}
    assert base_cap.historical_price_limits((sec,), day, deadline) == {}

    clock = _FixedClock(now)
    unsupported = ManagedMarketReader("default", base_cap)
    service = MarketService(clock, unsupported, source="default")
    try:
        assert service.historical_price_limits_many((sec,), day, deadline) == {}
        assert service.observation is None
    finally:
        service.close()
        unsupported.drain()

    etf = Security("SH", "510300")
    other = Security("SZ", "000001")
    missing = Security("SZ", "000002")
    skipped = Security("SZ", "000003")
    limits = HistoricalPriceLimits(sec, day, raw_stamp, st=False)
    etf_limits = HistoricalPriceLimits(etf, day, raw_stamp, Decimal("3.123"), Decimal("2.555"))
    unrestricted = HistoricalPriceLimits(other, day, raw_stamp, unrestricted=True)
    problem = Problem("missing_input", "历史交易限制缺失。", subject=missing)
    batches: list[tuple[tuple[Security, ...], date, datetime]] = []

    class _FullV9Market(_BaseV9Market):
        def historical_trades(
            self,
            security: Security,
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> HistoricalTrades:
            del security, trading_date, deadline, stop
            return trades

        def daily_money_flows(
            self,
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDailyMoneyFlows | Problem]:
            del start_date, end_date, deadline, stop
            return {sec: money_flows} if sec in securities else {}

        def opening_auctions(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalOpeningAuction | Problem]:
            del trading_date, deadline, stop
            return {sec: opening_auction} if sec in securities else {}

        def historical_price_limits(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalPriceLimits | Problem]:
            assert managed.has_in_flight and stop is not None and not stop.is_set()
            batches.append((securities, trading_date, deadline))
            return {sec: limits, etf: etf_limits, other: unrestricted, missing: problem}

    managed = ManagedMarketReader("demo_mkt", _FullV9Market())
    got_managed_flows = managed.daily_money_flows((sec,), date(2026, 6, 1), day, deadline)
    assert got_managed_flows == {sec: money_flows}
    got_managed_auctions = managed.opening_auctions((sec,), day, deadline)
    assert got_managed_auctions == {sec: opening_auction}

    service = MarketService(clock, managed, source="demo_mkt")
    router = MarketRouter(service)
    try:
        got_intraday = router.intraday_bars(sec, day, deadline)
        assert got_intraday.stamp.source == "demo_mkt"
        assert got_intraday.series_kind == "ohlc"
        assert len(got_intraday.bars) == 1

        got_daily = router.daily_bars_range(sec, date(2026, 6, 1), day, deadline)
        assert got_daily.stamp.source == "demo_mkt"
        assert got_daily.exhausted_start is True
        assert len(got_daily.bars) == 1

        got_changes = router.capital_changes(sec, deadline)
        assert got_changes.stamp.source == "demo_mkt"
        assert got_changes.actions[0].cash_dividend_per_10 == Decimal("3.00")

        got_trades = router.historical_trades(sec, day, deadline)
        assert got_trades.stamp.source == "demo_mkt"
        assert got_trades.ticks[0].kind == "opening_match"

        batch = (sec, etf, other, missing, skipped)
        assert router.historical_price_limits_many((), day, deadline) == {}
        got_limits = router.historical_price_limits_many((replace(sec, name="当前名称"), *batch), day, deadline)
        assert batches == [(batch, day, deadline)]
        assert batches[0][0][0].name is None
        bound_stamp = replace(raw_stamp, source="demo_mkt")
        assert got_limits == {
            sec: replace(limits, stamp=bound_stamp),
            etf: replace(etf_limits, stamp=bound_stamp),
            other: replace(unrestricted, stamp=bound_stamp),
            missing: problem,
        }

        with pytest.raises(Rejected) as bad_range:
            router.daily_bars_range(sec, date(2026, 6, 10), date(2026, 6, 1), deadline)
        assert bad_range.value.problem.code == "invalid"
    finally:
        router.close()
        managed.drain()

    with pytest.raises(Rejected) as closed_err:
        managed.intraday_bars((sec,), day, deadline)
    assert closed_err.value.problem.code == "read_failed"
    with pytest.raises(Rejected) as closed_flows_err:
        managed.daily_money_flows((sec,), date(2026, 6, 1), day, deadline)
    assert closed_flows_err.value.problem.code == "read_failed"
    with pytest.raises(Rejected) as closed_auction_err:
        managed.opening_auctions((sec,), day, deadline)
    assert closed_auction_err.value.problem.code == "read_failed"
    with pytest.raises(Rejected) as closed_limits_err:
        managed.historical_price_limits((sec,), day, deadline)
    assert closed_limits_err.value.problem.code == "read_failed"


def _write_pkg_plugin(root: Path, plugin_id: str, capabilities: str, source: str) -> Path:
    plugin_dir = root / plugin_id
    pkg_mod = f"pkg_{plugin_id.replace('-', '_')}"
    pkg_dir = plugin_dir / pkg_mod
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "pyproject.toml").write_text(
        "\n".join(
            [
                "[project]",
                f'name = "tradedag-{plugin_id}"',
                'version = "2.0.0"',
                'requires-python = ">=3.14"',
                "",
                '[project.entry-points."tradedag.plugins"]',
                f'{plugin_id} = "{pkg_mod}:Plugin"',
                "",
                "[tool.tradedag]",
                f'plugin_id = "{plugin_id}"',
                f'name = "{plugin_id}"',
                f"framework_version = {FRAMEWORK_VERSION}",
                "",
                "[tool.tradedag.capabilities]",
                capabilities,
                "",
            ]
        ),
        encoding="utf-8",
    )
    (pkg_dir / "__init__.py").write_text(source, encoding="utf-8")
    return plugin_dir


def test_offline_check_rejects_old_versions_and_mismatched_capability_signatures(tmp_path: Path) -> None:
    import sys

    from tradedag_sdk import check_plugin

    old_src_marker = tmp_path / "old_src_imported.txt"
    old_src_dir = _write_pkg_plugin(
        tmp_path,
        "old_src",
        "sources = 1",
        f'from pathlib import Path\nPath({str(old_src_marker)!r}).write_text("imported", encoding="utf-8")\n',
    )
    ok_old_src, msg_old_src = check_plugin(old_src_dir)
    assert ok_old_src is False
    assert "不兼容" in msg_old_src
    assert not old_src_marker.exists()

    old_mkt_marker = tmp_path / "old_mkt_imported.txt"
    old_mkt_dir = _write_pkg_plugin(
        tmp_path,
        "old_mkt",
        "market = 8",
        f'from pathlib import Path\nPath({str(old_mkt_marker)!r}).write_text("imported", encoding="utf-8")\n',
    )
    ok_old_mkt, msg_old_mkt = check_plugin(old_mkt_dir)
    assert ok_old_mkt is False
    assert "不兼容" in msg_old_mkt
    assert not old_mkt_marker.exists()

    bad_src_sig_dir = _write_pkg_plugin(
        tmp_path,
        "bad_src_sig",
        "sources = 3",
        """from datetime import date, datetime
from tradedag_sdk import ConfigField, ConfigValue, Plugin, StopSignal
from tradedag_sdk.sources import ObservedMember, SourceObservation, SourcesCapability, SourceStrategy

class _OldV2Sources(SourcesCapability):
    def strategies(self) -> tuple[SourceStrategy, ...]:
        return (SourceStrategy("s1", "策略一"),)

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
        stop: StopSignal | None = None,
    ) -> SourceObservation:
        return SourceObservation("complete", available_at=as_of)

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return ()

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
    )
    ok_bad_src, msg_bad_src = check_plugin(bad_src_sig_dir)
    assert ok_bad_src is False
    assert "签名" in msg_bad_src
    assert not any(name.startswith("_plugin_bad_src_sig_") for name in sys.modules)

    abstract_mkt_dir = _write_pkg_plugin(
        tmp_path,
        "abstract_mkt",
        "market = 9",
        """from datetime import datetime
from tradedag_sdk import ConfigField, ConfigValue, History, InputSpec, Plugin, Problem, Quote, Security, SecurityFacts, StopSignal
from tradedag_sdk.market import MarketCapability

class _OldV5Market(MarketCapability):
    def quotes(self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None) -> dict[Security, Quote | Problem]:
        raise NotImplementedError

    def facts(self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None) -> dict[Security, SecurityFacts | Problem]:
        raise NotImplementedError

    def histories(self, securities: tuple[Security, ...], spec: InputSpec, as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None) -> dict[Security, History | Problem]:
        raise NotImplementedError

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return ()

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
    )
    ok_abs_mkt, msg_abs_mkt = check_plugin(abstract_mkt_dir)
    assert ok_abs_mkt is False
    assert "抽象方法" in msg_abs_mkt
    assert not any(name.startswith("_plugin_abstract_mkt_") for name in sys.modules)

    from tradedag_sdk.loading import PluginLoadError, load_plugin_descriptor

    with pytest.raises(PluginLoadError):
        load_plugin_descriptor(abstract_mkt_dir)

    term_only_dir = _write_pkg_plugin(
        tmp_path,
        "custom_term",
        "terminal = 2",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin
from tradedag_sdk.terminal import TerminalCapability

class _CustomTerminal(TerminalCapability):
    @property
    def account_id(self) -> str:
        return "DEMO"
    def account(self):
        raise NotImplementedError
    def activity(self):
        raise NotImplementedError
    def send(self):
        raise NotImplementedError
    def query(self):
        raise NotImplementedError
    def cancel(self):
        raise NotImplementedError

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return ()

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
    )
    ok_term, msg_term = check_plugin(term_only_dir)
    assert ok_term is True, msg_term

    bad_mkt_sig_dir = _write_pkg_plugin(
        tmp_path,
        "bad_mkt_sig",
        "market = 9",
        """from datetime import date, datetime
from tradedag_sdk import ConfigField, ConfigValue, History, InputSpec, Plugin, Problem, Quote, Security, SecurityFacts, StopSignal
from tradedag_sdk.market import CapitalChanges, HistoricalDailyBars, HistoricalIntraday, MarketCapability

class _BadSigMarket(MarketCapability):
    def quotes(self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None) -> dict[Security, Quote | Problem]:
        raise NotImplementedError

    def facts(self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None) -> dict[Security, SecurityFacts | Problem]:
        raise NotImplementedError

    def histories(self, securities: tuple[Security, ...], spec: InputSpec, as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None) -> dict[Security, History | Problem]:
        raise NotImplementedError

    def intraday_bars(self, securities: tuple[Security, ...], trading_date: date, deadline: datetime) -> dict[Security, HistoricalIntraday | Problem]:
        raise NotImplementedError

    def daily_bars_range(self, securities: tuple[Security, ...], start_date: date, end_date: date, deadline: datetime, *, stop: StopSignal | None = None) -> dict[Security, HistoricalDailyBars | Problem]:
        raise NotImplementedError

    def capital_changes(self, securities: tuple[Security, ...], deadline: datetime, *, stop: StopSignal | None = None) -> dict[Security, CapitalChanges | Problem]:
        raise NotImplementedError

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return ()

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
    )
    ok_bad_mkt, msg_bad_mkt = check_plugin(bad_mkt_sig_dir)
    assert ok_bad_mkt is False
    assert "签名" in msg_bad_mkt

    repo_root = Path(__file__).resolve().parents[2]
    ok_demo_src, msg_demo_src = check_plugin(repo_root / "examples" / "source_plugins" / "demo")
    assert ok_demo_src is True, msg_demo_src
    assert "sources:v3" in msg_demo_src

    ok_demo_mkt, msg_demo_mkt = check_plugin(repo_root / "examples" / "market_plugins" / "demo")
    assert ok_demo_mkt is True, msg_demo_mkt
    assert "market:v9" in msg_demo_mkt


def test_plugin_manager_rejects_runtime_capability_with_mismatched_v2_signature(tmp_path: Path) -> None:
    from tradedag.plugin_host import PluginManager

    class _LazyBadSourcesPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: object | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            def _strategies(_self: object) -> tuple[SourceStrategy, ...]:
                return (SourceStrategy("s1", "旧策略"),)

            def _legacy_read(
                _self: object,
                strategy_id: str,
                trading_date: date,
                deadline: datetime,
                *,
                observed: tuple[ObservedMember, ...] = (),
                stop: StopSignal | None = None,
            ) -> SourceObservation:
                del strategy_id, trading_date, deadline, observed, stop
                return SourceObservation("complete")

            legacy_cls = type(
                "_LegacyV1Sources",
                (SourcesCapability,),
                {"strategies": _strategies, "read": _legacy_read},
            )
            self._cap = legacy_cls()

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == SOURCES_CAPABILITY_ID else None

        def close(self) -> None:
            self._cap = None

    descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="lazy_bad_src",
            name="延迟旧签名来源",
            version="2.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
            package_name="tradedag-lazy-bad-src",
            entry_point="lazy_bad_src:Plugin",
        ),
        plugin_class=_LazyBadSourcesPlugin,
    )
    db = replace(WorkbenchDatabase.initialize(tmp_path / "wb", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.update_multiple_selection(SOURCES_CAPABILITY_ID, lambda _: ("lazy_bad_src",))
    clock = _FixedClock(datetime(2026, 6, 10, 10, 0, tzinfo=BJ))
    manager = PluginManager(settings, clock, plugins=(descriptor,))
    try:
        record = manager.record("lazy_bad_src")
        assert record is not None
        assert record.capabilities[SOURCES_CAPABILITY_ID].state == "incompatible"
        assert manager.multiple_capabilities(SOURCES_CAPABILITY_ID) == {}
    finally:
        manager.close()

    from tradedag_sdk.terminal import TERMINAL_API_VERSION, TERMINAL_CAPABILITY_ID, TerminalCapability

    def _noop_term(_self: object) -> object:
        raise NotImplementedError

    custom_term_cls = type(
        "_CustomRuntimeTerminal",
        (TerminalCapability,),
        {
            "account_id": property(lambda _self: "DEMO"),
            "account": _noop_term,
            "activity": _noop_term,
            "send": _noop_term,
            "query": _noop_term,
            "cancel": _noop_term,
        },
    )

    class _RuntimeTerminalPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: object | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            self._cap = custom_term_cls()

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == TERMINAL_CAPABILITY_ID else None

        def close(self) -> None:
            self._cap = None

    term_descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="runtime_term",
            name="终端运行时错误分类保持",
            version="2.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION},
            package_name="tradedag-runtime-term",
            entry_point="runtime_term:Plugin",
        ),
        plugin_class=_RuntimeTerminalPlugin,
    )
    settings.set_single_selection(TERMINAL_CAPABILITY_ID, "runtime_term")
    term_manager = PluginManager(settings, clock, plugins=(term_descriptor,))
    try:
        term_record = term_manager.record("runtime_term")
        assert term_record is not None
        assert term_record.capabilities[TERMINAL_CAPABILITY_ID].state == "available"
    finally:
        term_manager.close()


def test_open_workbench_wires_source_history_cache_across_reopen(tmp_path: Path) -> None:
    from tradedag.platform.db.cluster import SOURCE_HISTORY_DATABASE_NAME

    trading_day = date(2026, 6, 10)
    release_at = datetime(2026, 6, 10, 14, 30, tzinfo=BJ)
    live_now = datetime(2026, 6, 10, 14, 31, tzinfo=BJ)
    calls = 0
    allow_fetch = True

    class _CachedSources(SourcesCapability):
        def strategies(self) -> tuple[SourceStrategy, ...]:
            return (SourceStrategy("gold_230", "黄金两点半", point_in_time=True),)

        def read(
            self,
            strategy_id: str,
            trading_date: date,
            as_of: datetime,
            deadline: datetime,
            *,
            observed: tuple[ObservedMember, ...] = (),
            mode: SourceReadMode = "live",
            stop: StopSignal | None = None,
        ) -> SourceObservation:
            del strategy_id, trading_date, deadline, observed, mode, stop
            nonlocal calls
            assert allow_fetch, "重开后命中选股历史缓存时不得调用插件"
            calls += 1
            return SourceObservation(
                status="complete",
                members=(Security("SH", "600519", "贵州茅台"),),
                received_at=as_of,
                available_at=release_at,
            )

    class _CachedSourcePlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: _CachedSources | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            self._cap = _CachedSources()

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == SOURCES_CAPABILITY_ID else None

        def close(self) -> None:
            self._cap = None

    descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="cached_src",
            name="时点缓存来源",
            version="2.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
            package_name="tradedag-cached-src",
            entry_point="cached_src:Plugin",
        ),
        plugin_class=_CachedSourcePlugin,
    )
    data_dir = tmp_path / "workbench_source_cache"
    init_db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    Settings(init_db).update_multiple_selection(SOURCES_CAPABILITY_ID, lambda _: ("cached_src",))

    with open_workbench(
        data_dir, port=9002, clock=_FixedClock(live_now), plugins=(descriptor,), synchronous="OFF"
    ) as wb:
        live = wb.state.sources.candidates("cached_src", "gold_230", trading_day, live_now + timedelta(minutes=1))
        assert live.status == "complete"
        assert live.members == (Security("SH", "600519", "贵州茅台"),)
        assert calls == 1
        backup = wb.state.admin.backups.create()
        backup_dir = data_dir / "backups" / backup.backup_id
        assert not (backup_dir / SOURCE_HISTORY_DATABASE_NAME).exists()

    assert (data_dir / SOURCE_HISTORY_DATABASE_NAME).is_file()
    allow_fetch = False
    later_now = datetime(2026, 6, 20, 16, 0, tzinfo=BJ)
    with open_workbench(
        data_dir, port=9003, clock=_FixedClock(later_now), plugins=(descriptor,), synchronous="OFF"
    ) as wb:
        ephemeral = EphemeralPublications()
        deadline = later_now + timedelta(seconds=30)
        pending = wb.state.sources.candidates_at(
            "cached_src", "gold_230", trading_day, datetime(2026, 6, 10, 9, 30, tzinfo=BJ), deadline, ephemeral
        )
        assert pending.status == "pending"
        assert pending.next_check_at == release_at

        ready = wb.state.sources.candidates_at("cached_src", "gold_230", trading_day, release_at, deadline, ephemeral)
        assert ready.status == "complete"
        assert ready.members == (Security("SH", "600519", "贵州茅台"),)
        assert ready.received_at == release_at
        assert calls == 1
