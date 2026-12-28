from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
    ConfigField,
    ConfigValue,
    HistoricalMinuteBar,
    HistoricalMinuteKind,
    Plugin,
    PluginDescriptor,
    PluginManifest,
    Security,
)
from tradedag_sdk.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID, MarketCapability, StopSignal
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    ObservedMember,
    SourceObservation,
    SourceReadMode,
    SourcesCapability,
    SourceStrategy,
)

from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS


class BenchClock:
    def __init__(self, current: datetime) -> None:
        self.at = current

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.at.timestamp()


def build_minute_bars(
    day: date,
    *,
    default_price: Decimal = Decimal("10.00"),
    default_volume: Decimal | None = Decimal(10000),
    overrides: Mapping[time, tuple[Decimal, Decimal, Decimal, Decimal, Decimal | None]] | None = None,
    series_kind: HistoricalMinuteKind = "ohlc",
) -> tuple[HistoricalMinuteBar, ...]:
    del series_kind
    override_map = dict(overrides) if overrides is not None else {}
    bars: list[HistoricalMinuteBar] = []
    for session_start in (time(9, 30), time(13, 0)):
        base_dt = datetime.combine(day, session_start, BEIJING)
        for offset in range(120):
            start = base_dt + timedelta(minutes=offset)
            end = start + timedelta(minutes=1)
            spec = override_map.get(end.time())
            if spec is not None:
                o_px, h_px, l_px, c_px, vol = spec
            else:
                o_px = h_px = l_px = c_px = default_price
                vol = default_volume
            amt = (c_px * vol).quantize(Decimal("0.01")) if vol is not None else None
            bars.append(
                HistoricalMinuteBar(
                    start=start,
                    end=end,
                    open=o_px,
                    high=h_px,
                    low=l_px,
                    close=c_px,
                    volume_shares=vol,
                    amount=amt,
                )
            )
    return tuple(bars)


class MemoryBacktestSourcesCap(SourcesCapability):
    def __init__(self, default_security: Security) -> None:
        self.catalog: tuple[SourceStrategy, ...] = (SourceStrategy("morning_pick", "早盘候选", point_in_time=True),)
        self.members_by_strategy: dict[str, tuple[Security, ...]] = {"morning_pick": (default_security,)}

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return self.catalog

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
        del trading_date, deadline, observed, mode, stop
        as_of_bj = as_of.astimezone(BEIJING)
        return SourceObservation(
            "complete",
            members=self.members_by_strategy.get(strategy_id, ()),
            received_at=as_of_bj,
            available_at=as_of_bj,
            replace=True,
        )


def setup_memory_backtest_plugins(
    path: Path,
    market_cap: MarketCapability,
    sources_cap: SourcesCapability,
    *,
    market_plugin_id: str = "mem_market",
    sources_plugin_id: str = "mem_sources",
) -> tuple[PluginDescriptor, ...]:
    class _MarketPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return market_cap if capability_id == MARKET_CAPABILITY_ID else None

        def close(self) -> None:
            return None

    class _SourcesPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return sources_cap if capability_id == SOURCES_CAPABILITY_ID else None

        def close(self) -> None:
            return None

    plugins: tuple[PluginDescriptor, ...] = (
        PluginDescriptor(
            manifest=PluginManifest(
                plugin_id=market_plugin_id,
                name="内存历史行情",
                version="1.0.0",
                framework_version=FRAMEWORK_VERSION,
                requires_python=">=3.14",
                capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
            ),
            plugin_class=_MarketPlugin,
        ),
        PluginDescriptor(
            manifest=PluginManifest(
                plugin_id=sources_plugin_id,
                name="内存历史选股",
                version="1.0.0",
                framework_version=FRAMEWORK_VERSION,
                requires_python=">=3.14",
                capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
            ),
            plugin_class=_SourcesPlugin,
        ),
    )
    settings = Settings(
        replace(WorkbenchDatabase.initialize(path, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.save_plugin_config(market_plugin_id, {})
    settings.set_single_selection(MARKET_CAPABILITY_ID, market_plugin_id)
    settings.save_plugin_config(sources_plugin_id, {})
    settings.set_multiple_selection(SOURCES_CAPABILITY_ID, (sources_plugin_id,))
    return plugins
