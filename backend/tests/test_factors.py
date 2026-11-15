from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from trading.config import Settings
from trading.deployment import initialize_database, open_runtime
from trading.factors import FactorConfiguration
from trading.market_data import CalendarSession

NOW = datetime(2026, 11, 13, 2, tzinfo=UTC)


class FactorMarket:
    def __init__(self) -> None:
        self.rows = [
            self.row("2026-11-10", "10", "10", "100", "100000"),
            self.row("2026-11-11", "12", "10", "200", "200000"),
            self.row("2026-11-12", "6.6", "6", "300", "300000"),
        ]

    @staticmethod
    def row(
        day: str, close: str, preclose: str, volume: str, amount: str
    ) -> dict[str, str]:
        return {
            "date": day,
            "code": "sh.600001",
            "open": close,
            "high": close,
            "low": close,
            "close": close,
            "preclose": preclose,
            "volume": volume,
            "amount": amount,
            "tradestatus": "1",
            "adjustflag": "3",
        }

    def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]:
        return [
            CalendarSession(
                start + timedelta(days=i), (start + timedelta(days=i)).weekday() < 5
            )
            for i in range((end - start).days + 1)
        ]

    def query_history(self, code: str, start: date, end: date) -> list[dict[str, str]]:
        return [
            row
            for row in self.rows
            if start.isoformat() <= row["date"] <= end.isoformat()
        ]

    def close(self) -> None:
        pass


def candidate() -> dict[str, object]:
    return {
        "stock_code": "600001",
        "stock_name": "离线样例",
        "trading_date": "2026-11-13",
        "source": "auction_long",
        "fetched_at": NOW.isoformat(),
        "open_rise": {
            "value": -2,
            "validity": "semantic_pending",
            "unit": "pending",
            "reference": "pending",
        },
    }


def test_screening_volume_ratio_uses_previous_n_days_excluding_yesterday(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    with open_runtime(
        settings, market_source=FactorMarket(), clock=lambda: NOW
    ) as runtime:
        result = runtime.screening.screen(
            [candidate()],
            [
                FactorConfiguration(
                    factor_id="volume_ratio",
                    enabled=True,
                    parameters={"period": 2, "threshold": 2},
                )
            ],
            date(2026, 11, 13),
        )
        assert result[0]["status"] == "passed"
        explanation = result[0]["factors"][0]
        assert Decimal(str(explanation["value"])) == 2
        assert explanation["input_dates"] == ["2026-11-10", "2026-11-11", "2026-11-12"]
        assert explanation["sources"] == ["BaoStock"]
        assert explanation["fetched_at"] == [NOW.isoformat()]
        assert explanation["condition"] and explanation["reason"]
        assert (
            cast(dict[str, Any], runtime.status()["market_data"]["acceptance"])[
                "available"
            ]
            is False
        )


def test_seven_factors_keep_signed_changes_and_adjust_each_day_before_aggregation(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    market = FactorMarket()
    market.rows[1].update(high="14", low="10", open="11")
    market.rows[2].update(high="7", low="6", open="6")
    configured = [
        ("volume_ratio", {"period": 2, "threshold": 2}, "2"),
        ("cumulative_change", {"period": 2, "threshold": 32}, "32.00"),
        ("yesterday_change", {"threshold": 10}, "10.0"),
        ("opening_change", {"threshold": -2}, "-2"),
        ("ma_deviation", {"period": 2, "lower": 4, "upper": 5}, None),
        ("average_amount", {"period": 2, "lower": 25, "upper": 25}, "250000"),
        ("range_amplitude", {"period": 2, "lower": 40, "upper": 40}, "40.0"),
    ]
    stock = candidate()
    stock["open_rise"] = {
        "value": -2,
        "validity": "valid",
        "unit": "%",
        "reference": "verified",
    }
    with open_runtime(settings, market_source=market, clock=lambda: NOW) as runtime:
        result = runtime.screening.screen(
            [stock],
            [
                FactorConfiguration(factor_id=key, enabled=True, parameters=parameters)
                for key, parameters, _ in configured
            ],
            date(2026, 11, 13),
        )[0]
        assert result["status"] == "passed"
        assert [item["factor_id"] for item in result["factors"]] == [
            key for key, _, _ in configured
        ]
        for explanation, (_, _, expected) in zip(
            result["factors"], configured, strict=True
        ):
            if expected is not None:
                assert Decimal(explanation["value"]) == Decimal(expected)
        assert float(result["factors"][4]["value"]) == pytest.approx(4.7619047619)


@pytest.mark.parametrize(
    "problem",
    ["missing", "suspended", "reference", "price", "zero_volume", "opening", "date"],
)
def test_screening_retains_all_explanations_and_rejection_precedes_uncomputable(
    tmp_path: Path, problem: str
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    market = FactorMarket()
    stock = candidate()
    if problem == "missing":
        market.rows.pop(0)
    elif problem == "suspended":
        market.rows[0]["tradestatus"] = "0"
    elif problem == "reference":
        market.rows[-1]["preclose"] = "0"
    elif problem == "price":
        market.rows[-1]["low"] = "0"
    elif problem == "zero_volume":
        market.rows[0]["volume"] = market.rows[1]["volume"] = "0"
    elif problem == "date":
        stock["trading_date"] = "2026-11-12"
    first = "opening_change" if problem in {"opening", "date"} else "volume_ratio"
    with open_runtime(settings, market_source=market, clock=lambda: NOW) as runtime:
        result = runtime.screening.screen(
            [stock],
            [
                FactorConfiguration(
                    factor_id=first,
                    enabled=True,
                    parameters={"threshold": -3}
                    if first == "opening_change"
                    else {"period": 2, "threshold": 2},
                ),
                FactorConfiguration(
                    factor_id="yesterday_change",
                    enabled=True,
                    parameters={"threshold": -1},
                ),
            ],
            date(2026, 11, 13),
        )[0]
        assert len(result["factors"]) == 2
        assert result["factors"][0]["status"] == "uncomputable"
        assert result["factors"][0]["reason"]
        if problem in {"zero_volume", "missing", "suspended", "opening"}:
            assert result["status"] == "rejected"
            assert result["factors"][1]["status"] == "rejected"
        else:
            assert result["status"] == "uncomputable"
        assert (
            runtime.screening.screen([stock], [], date(2026, 11, 13))[0]["status"]
            == "passed"
        )


@pytest.mark.parametrize(
    "factors",
    [
        [{"factor_id": "yesterday_change", "enabled": True, "parameters": {}}],
        [{"factor_id": "missing", "enabled": False, "parameters": {}}],
        [
            {
                "factor_id": "volume_ratio",
                "enabled": True,
                "parameters": {"period": 0, "threshold": 1},
            }
        ],
        [
            {
                "factor_id": "ma_deviation",
                "enabled": True,
                "parameters": {"period": 2, "lower": 2, "upper": 1},
            }
        ],
        [{"factor_id": "yesterday_change", "enabled": False, "parameters": {}}] * 2,
    ],
)
def test_pool_rejects_invalid_factor_configuration_without_activating_version(
    tmp_path: Path, factors: list[dict[str, object]]
) -> None:
    from pydantic import ValidationError
    from test_pools import configuration

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    with open_runtime(
        settings, market_source=FactorMarket(), clock=lambda: NOW
    ) as runtime:
        saved = runtime.pools.save("valid", configuration())
        with pytest.raises(ValidationError):
            runtime.pools.save("valid", configuration(factors=factors))
        assert runtime.pools.get("valid")["version"] == saved["version"]
        disabled = runtime.pools.save(
            "disabled",
            configuration(
                factors=[
                    {"factor_id": "volume_ratio", "enabled": False, "parameters": {}}
                ]
            ),
        )
        assert disabled["configuration"]["factors"][0]["parameters"] == {}


def test_trusted_local_factors_load_once_and_runtime_failures_are_per_stock(
    tmp_path: Path,
) -> None:
    from test_pools import configuration

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    directory = settings.data_dir / "factors"
    directory.mkdir()
    plugin = directory / "local.py"
    plugin.write_text(
        """from decimal import Decimal
from trading.factors import FactorDefinition, FactorValue, ThresholdParameters

def evaluate(inputs, parameters):
    if inputs.stock_code == "600001":
        raise RuntimeError("内部错误不向页面泄露")
    return FactorValue(Decimal("3"), "指标 ≤ 阈值", True, "本地因子通过。")

FACTOR = FactorDefinition(
    "local", "可信本地条件", ThresholdParameters,
    lambda parameters: 0, evaluate,
)
""",
        encoding="utf-8",
    )
    with open_runtime(
        settings, market_source=FactorMarket(), clock=lambda: NOW
    ) as runtime:
        runtime.pools.save(
            "local",
            configuration(
                factors=[
                    {
                        "factor_id": "local",
                        "enabled": True,
                        "parameters": {"threshold": 5},
                    }
                ]
            ),
        )
        plugin.write_text("raise RuntimeError('加载失败')", encoding="utf-8")
        second = {**candidate(), "stock_code": "600002"}
        results = runtime.screening.screen(
            [candidate(), second],
            [
                FactorConfiguration(
                    factor_id="local", enabled=True, parameters={"threshold": 5}
                )
            ],
            date(2026, 11, 13),
        )
        assert [item["status"] for item in results] == ["uncomputable", "passed"]
        assert results[0]["factors"][0]["reason"] == "因子计算异常，本股票不可计算。"
    with open_runtime(
        settings, market_source=FactorMarket(), clock=lambda: NOW
    ) as restarted:
        assert restarted.pools.get("local")["configuration_errors"]
        assert (
            restarted.pools.save("other", configuration())["configuration_errors"] == []
        )
        assert restarted.status()["factors"]["failures"]


def test_screening_task_persists_batch_explanations_and_configuration_snapshot(
    tmp_path: Path,
) -> None:
    import httpx
    from test_pools import configuration, response
    from trading.services import OperationRequest

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture-credential")
    initialize_database(settings)
    configured = configuration(
        factors=[
            {
                "factor_id": "yesterday_change",
                "enabled": True,
                "parameters": {"threshold": 10},
            }
        ]
    )
    with open_runtime(
        settings,
        market_source=FactorMarket(),
        clock=lambda: NOW,
        pool_transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json=response(
                    stocks=[{"stock_code": "600001", "stock_name": "离线样例"}]
                ),
            )
        ),
    ) as runtime:
        runtime.pools.save("auction", configured)
        runtime.tasks.submit(
            OperationRequest(
                request_id="pull", action="pull_candidates", target_id="auction"
            ),
            "manual",
        )
        runtime.tasks.wait()
        task = runtime.tasks.submit(
            OperationRequest(
                request_id="screen", action="screen_candidates", target_id="auction"
            ),
            "manual",
        )
        runtime.tasks.wait()
        completed = runtime.tasks.get(task.operation_id)
        assert completed is not None and completed.status == "completed"
        assert completed.configuration_snapshot == configured
        detail = runtime.pools.get("auction")
        assert detail["screening"]["results"][0]["status"] == "passed"
        assert detail["screening"]["batch_id"] == detail["batch"]["batch_id"]
        assert detail["screening"]["configuration_version"] == 2
        runtime.pools.save("auction", configuration())
        assert runtime.pools.get("auction")["screening"]["configuration_version"] == 2
    with open_runtime(
        settings, market_source=FactorMarket(), clock=lambda: NOW
    ) as restarted:
        assert (
            restarted.pools.get("auction")["screening"]["operation_id"]
            == task.operation_id
        )


def test_signed_changes_and_invalid_local_result_keep_later_factors(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    directory = settings.data_dir / "factors"
    directory.mkdir()
    (directory / "invalid.py").write_text(
        """from trading.factors import FactorDefinition, ThresholdParameters
FACTOR = FactorDefinition(
    "invalid", "非法返回样例", ThresholdParameters,
    lambda parameters: 0, lambda inputs, parameters: {"passed": True},
)
""",
        encoding="utf-8",
    )
    market = FactorMarket()
    market.rows[-1].update(close="5.4", open="5.4", high="5.4", low="5.4")
    with open_runtime(settings, market_source=market, clock=lambda: NOW) as runtime:
        result = runtime.screening.screen(
            [candidate()],
            [
                FactorConfiguration(
                    factor_id="invalid", enabled=True, parameters={"threshold": 0}
                ),
                FactorConfiguration(
                    factor_id="yesterday_change",
                    enabled=True,
                    parameters={"threshold": -5},
                ),
                FactorConfiguration(
                    factor_id="cumulative_change",
                    enabled=True,
                    parameters={"period": 1, "threshold": -11},
                ),
            ],
            date(2026, 11, 13),
        )[0]
        assert [item["status"] for item in result["factors"]] == [
            "uncomputable",
            "passed",
            "passed",
        ]
        assert Decimal(result["factors"][1]["value"]) == -10
        assert Decimal(result["factors"][2]["value"]) == -10
        assert result["status"] == "uncomputable"


def test_history_reference_change_must_match_published_pct_chg(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    market = FactorMarket()
    market.rows[-1]["pctChg"] = "-10.0000"
    with open_runtime(settings, market_source=market, clock=lambda: NOW) as runtime:
        result = runtime.screening.screen(
            [candidate()],
            [
                FactorConfiguration(
                    factor_id="yesterday_change",
                    enabled=True,
                    parameters={"threshold": 10},
                )
            ],
            date(2026, 11, 13),
        )[0]
        assert result["status"] == "uncomputable"


@pytest.mark.parametrize("callback", ["1 / 0", "-1", "'2'"])
def test_invalid_local_data_requirement_stays_local_and_task_finishes(
    tmp_path: Path, callback: str
) -> None:
    import httpx
    from test_pools import configuration, response
    from trading.services import OperationRequest

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture-credential")
    initialize_database(settings)
    directory = settings.data_dir / "factors"
    directory.mkdir()
    (directory / "invalid.py").write_text(
        f"""from trading.factors import FactorDefinition, ThresholdParameters
FACTOR = FactorDefinition(
    "invalid", "非法需求样例", ThresholdParameters,
    lambda parameters: {callback}, lambda inputs, parameters: None,
)
""",
        encoding="utf-8",
    )
    with open_runtime(
        settings,
        market_source=FactorMarket(),
        clock=lambda: NOW,
        pool_transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json=response(
                    stocks=[{"stock_code": "600001", "stock_name": "离线样例"}]
                ),
            )
        ),
    ) as runtime:
        runtime.pools.save(
            "auction",
            configuration(
                factors=[
                    {
                        "factor_id": "invalid",
                        "enabled": True,
                        "parameters": {"threshold": 1},
                    },
                    {
                        "factor_id": "yesterday_change",
                        "enabled": True,
                        "parameters": {"threshold": -1},
                    },
                ]
            ),
        )
        for action in ("pull_candidates", "screen_candidates"):
            task = runtime.tasks.submit(
                OperationRequest(request_id=action, action=action, target_id="auction"),
                "manual",
            )
            runtime.tasks.wait()
            completed = runtime.tasks.get(task.operation_id)
            assert completed is not None and completed.status == "completed"
        factors = runtime.pools.get("auction")["screening"]["results"][0]["factors"]
        assert [factor["status"] for factor in factors] == ["uncomputable", "rejected"]
        assert factors[1]["input_dates"] == ["2026-11-12"]
