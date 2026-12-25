from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from app.plugin_api.terminal import TerminalSecurity
from tests.test_trading_journeys import Scene

EXPECTED_SH_ETF_PREFIXES = (
    "510",
    "511",
    "512",
    "513",
    "515",
    "516",
    "517",
    "518",
    "520",
    "526",
    "530",
    "551",
    "560",
    "561",
    "562",
    "563",
    "581",
    "588",
    "589",
)
EXPECTED_SZ_ETF_PREFIXES = ("158", "159")


def test_etf_security_rules_and_plugin_api_exports() -> None:
    from app import plugin_api
    from contracts import common

    required_symbols = (
        "SH_ETF_PREFIXES",
        "SH_ETF_REQUIRED_SUFFIX",
        "SZ_ETF_PREFIXES",
        "SecurityIdentity",
        "stock_market_for",
        "etf_market_for",
        "market_for",
        "is_ordinary_stock",
        "is_etf_security",
        "is_index_security",
        "is_market_reference",
        "price_tick",
    )
    for name in required_symbols:
        assert hasattr(common, name), f"contracts.common 缺少 {name}"
        assert name in plugin_api.__all__, f"app.plugin_api.__all__ 缺少 {name}"
        assert getattr(plugin_api, name) is getattr(common, name)

    assert common.SH_ETF_PREFIXES == EXPECTED_SH_ETF_PREFIXES
    assert common.SH_ETF_REQUIRED_SUFFIX == "0"
    assert common.SZ_ETF_PREFIXES == EXPECTED_SZ_ETF_PREFIXES

    for prefix in EXPECTED_SH_ETF_PREFIXES:
        sec_code = f"{prefix}000"
        assert common.etf_market_for(sec_code) == "SH"
        assert common.stock_market_for(sec_code) is None
        assert common.market_for(sec_code) == "SH"
        sec = common.Security("SH", sec_code)
        assert common.is_etf_security(sec) is True
        assert common.is_ordinary_stock(sec) is False
        assert common.is_index_security(sec) is False
        assert common.is_market_reference(sec) is True
        assert common.price_tick(sec) == Decimal("0.001")

        for bad_suffix in ("1", "2", "3", "4", "9"):
            bad_code = f"{prefix}00{bad_suffix}"
            assert common.etf_market_for(bad_code) is None
            assert common.market_for(bad_code) is None
            bad_sec = common.Security("SH", bad_code)
            assert common.is_etf_security(bad_sec) is False
            assert common.is_market_reference(bad_sec) is False
            assert common.price_tick(bad_sec) == Decimal("0.01")

    for sz_code in ("158001", "158999", "159001", "159915", "159990"):
        assert common.etf_market_for(sz_code) == "SZ"
        assert common.stock_market_for(sz_code) is None
        assert common.market_for(sz_code) == "SZ"
        sec = common.Security("SZ", sz_code)
        assert common.is_etf_security(sec) is True
        assert common.is_ordinary_stock(sec) is False
        assert common.is_market_reference(sec) is True
        assert common.price_tick(sec) == Decimal("0.001")

    stock = common.Security("SH", "600519")
    assert common.stock_market_for("600519") == "SH"
    assert common.etf_market_for("600519") is None
    assert common.is_ordinary_stock(stock) is True
    assert common.is_etf_security(stock) is False
    assert common.is_market_reference(stock) is True
    assert common.price_tick(stock) == Decimal("0.01")

    star_stock = common.Security("SH", "688001")
    assert common.is_ordinary_stock(star_stock) is True
    assert common.price_tick(star_stock) == Decimal("0.01")

    hs300 = common.Security("SH", "000300")
    assert common.is_index_security(hs300) is True
    assert common.is_etf_security(hs300) is False
    assert common.is_ordinary_stock(hs300) is False
    assert common.is_market_reference(hs300) is True
    assert common.price_tick(hs300) == Decimal("0.01")

    assert common.is_etf_security(common.Security("SZ", "510300")) is False
    assert common.is_etf_security(common.Security("SH", "159915")) is False
    assert common.is_market_reference(common.Security("SZ", "510300")) is False

    term_etf = TerminalSecurity("SH", "510300", "沪深300ETF")
    term_bj = TerminalSecurity("BJ", "430047", "诺思兰德")
    assert common.is_etf_security(term_etf) is True
    assert common.price_tick(term_etf) == Decimal("0.001")
    assert common.is_etf_security(term_bj) is False
    assert common.is_ordinary_stock(term_bj) is False
    assert common.is_market_reference(term_bj) is False
    assert common.price_tick(term_bj) == Decimal("0.01")


@pytest.mark.parametrize(
    "code",
    [
        "430047",
        "830799",
        "870204",
        "920001",
        "160105",
        "161005",
        "501000",
        "502000",
        "508000",
        "180101",
        "110001",
        "113001",
        "123001",
        "127001",
        "128001",
        "500001",
        "200001",
        "900901",
        "689009",
        "510301",
        "588002",
        "51030",
        "5103000",
        "５１０３００",
    ],
)
def test_out_of_scope_codes_rejected(code: str) -> None:
    from contracts import common

    assert common.stock_market_for(code) is None
    assert common.etf_market_for(code) is None
    assert common.market_for(code) is None


def test_field_catalog_http_exports_etf_security_rules(tmp_path: Path) -> None:
    with Scene(tmp_path).open() as s:
        catalog = s.call("GET", "field-catalog")
        rules = catalog["security_rules"]
        assert tuple(rules["sh_etf_prefixes"]) == EXPECTED_SH_ETF_PREFIXES
        assert rules["sh_etf_suffix"] == "0"
        assert tuple(rules["sz_etf_prefixes"]) == EXPECTED_SZ_ETF_PREFIXES


def test_market_v4_contract_models_and_cli_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from datetime import date, datetime

    from app.plugin_api.__main__ import main as cli_main
    from app.plugin_api.market import MARKET_API_VERSION
    from contracts.common import BEIJING, Security
    from contracts.data import Quote, SecurityFacts, Stamp

    assert MARKET_API_VERSION == 4

    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    stamp = Stamp("s1", now, now, date(2026, 11, 20), "test")
    etf = Security("SH", "510300", "沪深300ETF")
    default_quote = Quote(
        security=etf,
        stamp=stamp,
        last=Decimal("3.815"),
        open=Decimal("3.800"),
        previous_close=Decimal("3.790"),
        change_pct=Decimal("0.66"),
        upper_limit=Decimal("4.169"),
        lower_limit=Decimal("3.411"),
        bids=(),
        asks=(),
        book_stamp=None,
        high=Decimal("3.820"),
        volume_shares=Decimal(100000),
        amount=Decimal("381500.00"),
        low=Decimal("3.795"),
        problems=(),
    )
    assert default_quote.iopv is None
    iopv_quote = Quote(
        security=etf,
        stamp=stamp,
        last=Decimal("3.815"),
        open=Decimal("3.800"),
        previous_close=Decimal("3.790"),
        change_pct=Decimal("0.66"),
        upper_limit=Decimal("4.169"),
        lower_limit=Decimal("3.411"),
        bids=(),
        asks=(),
        book_stamp=None,
        high=Decimal("3.820"),
        volume_shares=Decimal(100000),
        amount=Decimal("381500.00"),
        low=Decimal("3.795"),
        problems=(),
        iopv=Decimal("3.8125"),
    )
    assert iopv_quote.iopv == Decimal("3.8125")

    default_facts = SecurityFacts(etf, stamp, False, False, False)
    assert default_facts.exchange_traded_etf is None
    assert default_facts.t_plus_zero is None
    etf_facts = SecurityFacts(etf, stamp, False, False, False, exchange_traded_etf=True, t_plus_zero=True)
    assert etf_facts.ordinary_a_share is False
    assert etf_facts.exchange_traded_etf is True
    assert etf_facts.t_plus_zero is True

    demo_dir = Path(__file__).resolve().parents[1] / "examples" / "market_plugins" / "demo"
    assert cli_main(["check", str(demo_dir)]) == 0
    assert "market:v4" in capsys.readouterr().out

    v3_dir = tmp_path / "old_market_v3"
    pkg_dir = v3_dir / "old_market_v3"
    pkg_dir.mkdir(parents=True)
    (v3_dir / "pyproject.toml").write_text(
        """[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "tradedag-old-market-v3"
version = "1.0.0"
requires-python = ">=3.14"
dependencies = []

[project.entry-points."tradedag.plugins"]
old_market = "old_market_v3:Plugin"

[tool.tradedag]
plugin_id = "old_market"
name = "旧版行情"
framework_version = 2

[tool.tradedag.capabilities]
market = 3
""",
        encoding="utf-8",
    )
    (pkg_dir / "__init__.py").write_text(
        """from app.plugin_api import ConfigField, ConfigValue, Plugin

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
        encoding="utf-8",
    )
    assert cli_main(["check", str(v3_dir)]) == 1


def test_market_service_accepts_etfs_and_merges_iopv_and_etf_facts() -> None:
    from dataclasses import replace
    from datetime import date, datetime, timedelta
    from uuid import uuid4

    from app.plugin_api.market import MarketCapability, StopSignal
    from contracts.common import BEIJING, Problem, Rejected, Security
    from contracts.data import AuctionResult, AuctionSession, Bar, History, InputSpec, Quote, SecurityFacts, Stamp
    from market.service import MarketService

    class _Clock:
        def __init__(self, at: datetime) -> None:
            self.at = at
            self._mono = 0.0

        def now(self) -> datetime:
            return self.at

        def monotonic(self) -> float:
            return self._mono

        def advance(self, seconds: float) -> None:
            self.at += timedelta(seconds=seconds)
            self._mono += seconds

    class _V4Reader(MarketCapability):
        def __init__(self, clock: _Clock) -> None:
            self._clock = clock
            self.calls: list[tuple[str, object]] = []
            self.iopv_value: Decimal | None = Decimal("3.8125")
            self.iopv_problem: Problem | None = None
            self.live_facts_name: str | None = None

        def _stamp(self) -> Stamp:
            now = self._clock.now()
            return Stamp(uuid4().hex, now, now, now.astimezone(BEIJING).date(), "v4")

        def auction(
            self,
            security: Security,
            day: date,
            session: AuctionSession,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> AuctionResult:
            del deadline, stop
            self.calls.append(("auction", (security, session)))
            return AuctionResult(security, self._stamp(), session, Decimal("3.815"), 1000)

        def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
            del deadline, stop
            self.calls.append(("quote", security))
            st = self._stamp()
            return Quote(
                security=security,
                stamp=st,
                last=Decimal("3.816"),
                open=Decimal("3.800"),
                previous_close=Decimal("3.790"),
                change_pct=Decimal("0.69"),
                upper_limit=Decimal("4.169"),
                lower_limit=Decimal("3.411"),
                bids=(),
                asks=(),
                book_stamp=st,
                high=Decimal("3.820"),
                volume_shares=Decimal(100000),
                amount=Decimal("381600.00"),
                low=Decimal("3.795"),
                problems=(),
            )

        def quote_many(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, Quote | Problem]:
            del deadline, stop
            self.calls.append(("quote_many", (securities, fields)))
            wanted = set(fields)
            out: dict[Security, Quote | Problem] = {}
            for sec in securities:
                st = self._stamp()
                problems: list[Problem] = []
                iopv_val = None
                if "iopv" in wanted:
                    if self.iopv_problem is not None:
                        problems.append(self.iopv_problem)
                    else:
                        iopv_val = self.iopv_value
                out[sec] = Quote(
                    security=sec,
                    stamp=st,
                    last=Decimal("3.815") if "last" in wanted else None,
                    open=Decimal("3.800") if "last" in wanted else None,
                    previous_close=Decimal("3.790") if "last" in wanted else None,
                    change_pct=Decimal("0.66") if "last" in wanted else None,
                    upper_limit=Decimal("4.169") if "last" in wanted else None,
                    lower_limit=Decimal("3.411") if "last" in wanted else None,
                    bids=(),
                    asks=(),
                    book_stamp=None,
                    high=Decimal("3.820") if "last" in wanted else None,
                    volume_shares=Decimal(100000) if "last" in wanted else None,
                    amount=Decimal("381500.00") if "last" in wanted else None,
                    low=Decimal("3.795") if "last" in wanted else None,
                    problems=tuple(problems),
                    iopv=iopv_val,
                )
            return out

        def facts(
            self,
            security: Security,
            deadline: datetime,
            *,
            financial: bool = False,
            stop: StopSignal | None = None,
        ) -> SecurityFacts:
            del deadline, stop
            self.calls.append(("facts", (security, financial)))
            st = self._stamp()
            return SecurityFacts(
                security=replace(security, name=self.live_facts_name),
                stamp=st,
                ordinary_a_share=False,
                st=False,
                suspended=False,
                exchange_traded_etf=True,
                t_plus_zero=True,
            )

        def facts_many(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, SecurityFacts | Problem]:
            del deadline, stop
            self.calls.append(("facts_many", (securities, fields)))
            wanted = set(fields)
            out: dict[Security, SecurityFacts | Problem] = {}
            for sec in securities:
                st = self._stamp()
                out[sec] = SecurityFacts(
                    security=replace(sec, name="沪深300ETF" if "name" in wanted else None),
                    stamp=st,
                    ordinary_a_share=False if wanted & {"name", "exchange_traded_etf"} else None,
                    st=None,
                    suspended=None,
                    exchange_traded_etf=True if wanted & {"name", "exchange_traded_etf"} else None,
                    t_plus_zero=True if "t_plus_zero" in wanted else None,
                )
            return out

        def history(
            self,
            security: Security,
            spec: InputSpec,
            as_of: datetime,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> History:
            del deadline, stop
            self.calls.append(("history", (security, spec)))
            st = self._stamp()
            bar = Bar(
                start=as_of - timedelta(days=1),
                end=as_of,
                complete=True,
                open=Decimal("3.800"),
                high=Decimal("3.820"),
                low=Decimal("3.790"),
                close=Decimal("3.815"),
                volume_shares=Decimal(100000),
                amount=Decimal("381500.00"),
            )
            return History(security, spec, st, (bar,))

    start = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    end = start + timedelta(minutes=5)
    clock = _Clock(start)
    reader = _V4Reader(clock)
    service = MarketService(clock, reader, source="v4_test")

    for bad in (Security("SH", "510301"), Security("SH", "508000"), Security("SZ", "160105")):
        with pytest.raises(Rejected) as err:
            service.quote(bad, end)
        assert err.value.problem.code == "unsupported"
    assert reader.calls == []

    sh_etf = Security("SH", "510300")
    sz_etf = Security("SZ", "158001")
    auc = service.auction(sh_etf, start.date(), "open", end)
    assert auc.price == Decimal("3.815")
    hist = service.history(sz_etf, InputSpec("day", "none", False, 1), start, end)
    assert hist.bars[0].close == Decimal("3.815")

    reader.calls.clear()
    q_last = service.quote_many((sh_etf,), end, fields=("last",))[sh_etf]
    assert isinstance(q_last, Quote) and q_last.last == Decimal("3.815") and q_last.iopv is None
    q_iopv = service.quote_many((sh_etf,), end, fields=("iopv",))[sh_etf]
    assert isinstance(q_iopv, Quote) and q_iopv.iopv == Decimal("3.8125")
    q_both = service.quote_many((sh_etf,), end, fields=("last", "iopv"))[sh_etf]
    assert isinstance(q_both, Quote)
    assert q_both.last == Decimal("3.815")
    assert q_both.iopv == Decimal("3.8125")
    assert len(reader.calls) == 2

    service.quote(sh_etf, end)
    reader.calls.clear()
    q_after_book = service.quote_many((sh_etf,), end, fields=("last", "iopv"))[sh_etf]
    assert isinstance(q_after_book, Quote)
    assert q_after_book.last == Decimal("3.816")
    assert q_after_book.iopv == Decimal("3.8125")
    assert reader.calls == []

    clock.advance(6)
    end2 = clock.now() + timedelta(minutes=5)
    reader.iopv_value = None
    reader.iopv_problem = Problem("read_failed", "IOPV 暂不可用", field="iopv", subject=sh_etf)
    q_prob = service.quote_many((sh_etf,), end2, fields=("iopv",))[sh_etf]
    assert isinstance(q_prob, Quote) and any(p.field == "iopv" for p in q_prob.problems)
    service.quote_many((sh_etf,), end2, fields=("last",))
    reader.calls.clear()
    q_merged_prob = service.quote_many((sh_etf,), end2, fields=("last", "iopv"))[sh_etf]
    assert isinstance(q_merged_prob, Quote)
    assert q_merged_prob.last == Decimal("3.815")
    assert any(p.field == "iopv" for p in q_merged_prob.problems)
    assert reader.calls == []

    reader.calls.clear()
    live_f = service.facts(sh_etf, end2)
    assert live_f.exchange_traded_etf is True
    assert live_f.t_plus_zero is True
    cached_etf_f = service.facts_many((sh_etf,), end2, fields=("exchange_traded_etf", "t_plus_zero"))[sh_etf]
    assert isinstance(cached_etf_f, SecurityFacts)
    assert cached_etf_f.exchange_traded_etf is True
    assert cached_etf_f.t_plus_zero is True
    assert len(reader.calls) == 1

    named_f = service.facts_many((sz_etf,), end2, fields=("name",))[sz_etf]
    assert isinstance(named_f, SecurityFacts) and named_f.security.name == "沪深300ETF"
    merged_f = service.facts_many((sz_etf,), end2, fields=("name", "exchange_traded_etf", "t_plus_zero"))[sz_etf]
    assert isinstance(merged_f, SecurityFacts)
    assert merged_f.security.name == "沪深300ETF"
    assert merged_f.exchange_traded_etf is True
    assert merged_f.t_plus_zero is True

    service.close()


def test_source_publication_accepts_etf_and_mixed_lists_and_rejects_out_of_scope() -> None:
    from datetime import date, datetime, timedelta

    from app.plugin_api.sources import ObservedMember, SourceObservation, SourceStrategy
    from contracts.common import BEIJING, Security
    from sources.publication import SourcePublicationService
    from tests.memory_uow import MemoryUnitOfWork

    class _Clock:
        def __init__(self, at: datetime) -> None:
            self.at = at
            self._mono = 0.0

        def now(self) -> datetime:
            return self.at

        def monotonic(self) -> float:
            return self._mono

    class _Reader:
        def __init__(self, members: tuple[Security, ...]) -> None:
            self._members = members

        def strategies(self) -> tuple[SourceStrategy, ...]:
            return (SourceStrategy("mixed", "混合候选"),)

        def read(
            self,
            strategy_id: str,
            trading_date: date,
            deadline: datetime,
            *,
            observed: tuple[ObservedMember, ...] = (),
        ) -> SourceObservation:
            del strategy_id, trading_date, deadline, observed
            return SourceObservation(
                "complete",
                members=self._members,
                received_at=clock.now(),
                cutoff=None,
                replace=True,
            )

    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    deadline = now + timedelta(seconds=30)
    clock = _Clock(now)

    mixed_members = (
        Security("SH", "600519", "贵州茅台"),
        Security("SH", "510300", "沪深300ETF"),
        Security("SH", "588000", "科创50ETF"),
        Security("SZ", "158001", "深市158ETF"),
        Security("SZ", "159915", "创业板ETF"),
    )
    uow = MemoryUnitOfWork()
    svc = SourcePublicationService(clock, uow, _Reader(mixed_members), plugin_id="demo_src", context="ctx-mixed")
    try:
        result = svc.candidates("demo_src", "mixed", now.date(), deadline)
        assert result.status == "ready"
        assert set(result.members) == set(mixed_members)
    finally:
        svc.close()
        uow.close()

    for bad_member in (Security("SH", "510301", "申赎代码"), Security("SH", "508000", "公募REIT")):
        bad_uow = MemoryUnitOfWork()
        bad_svc = SourcePublicationService(
            clock, bad_uow, _Reader((bad_member,)), plugin_id="demo_src", context=f"ctx-bad-{bad_member.code}"
        )
        try:
            bad_res = bad_svc.candidates("demo_src", "mixed", now.date(), deadline)
            assert bad_res.status == "pending"
            assert bad_res.problem is not None
            assert bad_res.problem.code == "invalid"
        finally:
            bad_svc.close()
            bad_uow.close()


def test_http_watchlists_securities_node_reference_security_and_formula_trial_for_etfs(tmp_path: Path) -> None:
    from contracts.common import Security

    with Scene(tmp_path).open() as s:
        etf_facts = s.market_capability.facts(Security("SH", "510300"), s.clock.now())
        assert etf_facts.ordinary_a_share is False
        assert etf_facts.exchange_traded_etf is True
        stock_facts = s.market_capability.facts(Security("SH", "600519"), s.clock.now())
        assert stock_facts.ordinary_a_share is True
        assert stock_facts.exchange_traded_etf is False

        wl = s.call("POST", "watchlists", {"name": "股基混排池", "lifetime": "permanent"})
        wid_wl = wl["watchlist_id"]

        added = s.call(
            "POST",
            f"watchlists/{wid_wl}/members",
            {
                "securities": [
                    {"market": "SH", "code": "600519"},
                    {"market": "SH", "code": "510300"},
                    {"market": "SZ", "code": "159915"},
                    {"market": "SZ", "code": "158001"},
                ]
            },
        )
        assert {m["security"]["code"] for m in added["watchlist"]["members"]} == {
            "600519",
            "510300",
            "159915",
            "158001",
        }

        bad_wl_res = s.http.post(
            f"watchlists/{wid_wl}/members",
            json={"securities": [{"market": "SH", "code": "510301"}]},
        )
        assert bad_wl_res.status_code == 422
        assert "沪深普通 A 股或场内 ETF" in bad_wl_res.json()["message"]

        wf = s.call("POST", "workflows", {"name": "ETF 混排入池与基准参考"})
        wf_id = wf["workflow_id"]

        bad_graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "secs",
                    "name": "",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [{"market": "SH", "code": "510301"}],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "secs",
                    "target_port_id": "start",
                }
            ],
        }
        inspected_bad = s.call("POST", f"workflows/{wf_id}/inspect", bad_graph)
        assert inspected_bad["valid"] is False
        assert any("沪深普通 A 股或场内 ETF" in issue["message"] for issue in inspected_bad["issues"])

        wl_wf = s.call("POST", "watchlists", {"name": "工作流写入混排池", "lifetime": "permanent"})
        good_graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "secs",
                    "name": "",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "securities",
                        "securities": [
                            {"market": "SH", "code": "600519"},
                            {"market": "SH", "code": "510300"},
                            {"market": "SZ", "code": "159915"},
                        ],
                    },
                },
                {
                    "node_id": "rt",
                    "name": "",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": False,
                        "show_incomputable": False,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "r1",
                                "name": "基准存在最新价",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "market",
                                                "field": "last",
                                                "unit_scope": "current",
                                                "security": {"market": "SH", "code": "510300"},
                                            },
                                            "comparison": {
                                                "operator": "gt",
                                                "threshold": {"kind": "constant", "value": 0, "unit": "yuan"},
                                            },
                                        }
                                    ],
                                },
                            }
                        ],
                    },
                },
                {
                    "node_id": "wr",
                    "name": "",
                    "x": 480,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "watchlist_write",
                        "watchlist_id": wl_wf["watchlist_id"],
                        "operation": "replace",
                        "update_existing": True,
                        "capture_fields": [],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "secs",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "data",
                    "source_node_id": "secs",
                    "source_port_id": "out",
                    "target_node_id": "rt",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e3",
                    "kind": "data",
                    "source_node_id": "rt",
                    "source_port_id": "r1",
                    "target_node_id": "wr",
                    "target_port_id": "in",
                },
            ],
        }
        inspected_good = s.call("POST", f"workflows/{wf_id}/inspect", good_graph)
        assert inspected_good["valid"] is True, inspected_good

        saved = s.call(
            "POST",
            f"workflows/{wf_id}/revisions",
            {"expected_revision_id": wf["revision_id"], "graph": good_graph},
        )
        assert saved["revision_id"]
        s.call("POST", f"workflows/{wf_id}/resume")
        s.call("POST", f"workflows/{wf_id}/entries/trg/resume")
        s.run(wf_id, saved["revision_id"], entry="trg")
        wl_detail = s.call("GET", f"watchlists/{wl_wf['watchlist_id']}")
        assert {m["security"]["code"] for m in wl_detail["members"]} == {"600519", "510300", "159915"}

        formula_def = {
            "formula_id": "trial-etf-close",
            "name": "收盘价试算",
            "text": "价:C;",
            "parameters": [],
            "outputs": [{"name": "价", "kind": "number"}],
            "archived": False,
        }
        use_payload = {
            "formula_id": "trial-etf-close",
            "outputs": ["价"],
            "parameters": {},
            "inputs": {"period": "day", "adjustment": "none", "include_in_progress": False, "window": 5},
        }
        single_etf_trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "security",
                "security": {"market": "SH", "code": "510300"},
                "definition": formula_def,
                "use": use_payload,
            },
        )
        assert single_etf_trial["succeeded"] == 1
        assert single_etf_trial["items"][0]["status"] == "ok"

        mixed_trial = s.call(
            "POST",
            "formulas/trial-batch",
            {
                "mode": "collection",
                "securities": [
                    {"market": "SH", "code": "600519"},
                    {"market": "SH", "code": "510300"},
                    {"market": "SZ", "code": "158001"},
                    {"market": "SH", "code": "000300"},
                ],
                "definition": formula_def,
                "use": use_payload,
            },
        )
        assert mixed_trial["succeeded"] == 4
        assert {item["subject"]["code"] for item in mixed_trial["items"]} == {"600519", "510300", "158001", "000300"}

        bad_single_trial = s.http.post(
            "formulas/trial-batch",
            json={
                "mode": "security",
                "security": {"market": "SH", "code": "510301"},
                "definition": formula_def,
                "use": use_payload,
            },
        )
        assert bad_single_trial.status_code == 422
        assert bad_single_trial.json()["code"] == "unsupported"

        bad_collection_trial = s.http.post(
            "formulas/trial-batch",
            json={
                "mode": "collection",
                "securities": [{"market": "SH", "code": "510300"}, {"market": "SH", "code": "508000"}],
                "definition": formula_def,
                "use": use_payload,
            },
        )
        assert bad_collection_trial.status_code == 422
        assert bad_collection_trial.json()["code"] == "unsupported"
