from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from trading.config import Settings
from trading.deployment import initialize_database, open_runtime
from trading.market_data import CalendarSession
from trading.services import OperationRequest


class TradingCalendar:
    def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]:
        return [
            CalendarSession(start + timedelta(days=i), True)
            for i in range((end - start).days + 1)
        ]

    def query_history(self, code: str, start: date, end: date) -> list[dict[str, str]]:
        return []

    def close(self) -> None:
        pass


def configuration(**changes: object) -> dict[str, object]:
    return {
        "name": "竞价股池",
        "source": "auction_long",
        "processing_order": 1,
        "polling_enabled": True,
        "polling_start": "09:20",
        "polling_end": "09:30",
        "polling_interval_seconds": 30,
        "sort": "source",
        **changes,
    }


def response(
    day: str = "2026-11-13", stocks: list[dict[str, object]] | None = None
) -> dict[str, Any]:
    stocks = (
        stocks
        if stocks is not None
        else [
            {
                "stock_code": "002425",
                "stock_name": "凯撒文化",
                "open_price": 3.67,
                "open_rise": 1.94,
            }
        ]
    )
    return {
        "ok": True,
        "data": {
            "trading_date": day,
            "is_today": True,
            "strategy": {"key": "auction_long", "name": "竞价多头策略"},
            "stock_count": len(stocks),
            "stock_list": stocks,
        },
    }


def test_user_saves_configuration_and_pulls_one_persisted_daily_batch(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data", source_token="secret-token")
    initialize_database(settings)
    requests: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=response())

    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: datetime(2026, 11, 13, 2, tzinfo=UTC),
        pool_transport=httpx.MockTransport(transport),
    ) as runtime:
        saved = runtime.pools.save("auction", configuration())
        assert saved["version"] == 2
        request = OperationRequest(
            request_id="pull-1", action="pull_candidates", target_id="auction"
        )
        accepted = runtime.tasks.submit(request, "manual")
        runtime.tasks.wait()
        progress = runtime.tasks.get(accepted.operation_id)
        assert progress is not None and progress.status == "completed"
        detail = runtime.pools.get("auction")
        assert detail["batch"]["trading_date"] == "2026-11-13"
        assert detail["batch"]["candidates"][0]["stock_code"] == "002425"
        assert (
            detail["batch"]["candidates"][0]["open_price"]["validity"]
            == "semantic_pending"
        )
        assert requests[0].url.params["date"] == "2026-11-13"
        assert requests[0].url.params["strategy"] == "auction_long"
        assert requests[0].url.host == "www.gushi.in"
        assert (
            runtime.tasks.submit(request, "scheduler").operation_id
            == accepted.operation_id
        )
        batch_id = detail["batch"]["batch_id"]
        repeated = runtime.tasks.submit(
            OperationRequest(
                request_id="pull-2", action="pull_candidates", target_id="auction"
            ),
            "scheduler",
        )
        runtime.tasks.wait()
        repeated_progress = runtime.tasks.get(repeated.operation_id)
        assert repeated_progress is not None and repeated_progress.batch_id == batch_id
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: datetime(2026, 11, 13, 2, tzinfo=UTC),
        pool_transport=httpx.MockTransport(transport),
    ) as restarted:
        assert restarted.pools.get("auction")["batch"]["batch_id"] == batch_id
        restored = restarted.tasks.get(accepted.operation_id)
        assert restored is not None
        assert restored.configuration_snapshot == configuration()


def test_source_failures_keep_candidates_stale_and_no_data_is_waiting(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data", source_token="fixture-credential")
    initialize_database(settings)
    replies = [
        httpx.Response(404, json={"ok": False, "error": {"code": "no_data"}}),
        httpx.Response(200, json=response()),
        httpx.Response(200, json=response("2026-11-12")),
    ]
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: datetime(2026, 11, 13, 2, tzinfo=UTC),
        pool_transport=httpx.MockTransport(lambda _: replies.pop(0)),
    ) as runtime:
        runtime.pools.save("auction", configuration())
        for index, expected in enumerate(["waiting", "completed", "blocked"]):
            task = runtime.tasks.submit(
                OperationRequest(
                    request_id=f"pull-{index}",
                    action="pull_candidates",
                    target_id="auction",
                ),
                "manual",
            )
            runtime.tasks.wait()
            progress = runtime.tasks.get(task.operation_id)
            assert progress is not None and progress.status == expected
            detail = runtime.pools.get("auction")
            if index == 0:
                assert detail["batch"] is None
                assert progress.error_code == "waiting_publication"
            elif index == 2:
                assert detail["stale"] is True
                assert detail["batch"]["candidates"][0]["stock_code"] == "002425"
                assert progress.error_code == "date_mismatch"


def test_round_keeps_original_snapshot_when_configuration_changes(
    tmp_path: Path,
) -> None:
    from threading import Event

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture-credential")
    initialize_database(settings)
    started, release = Event(), Event()

    def transport(_: httpx.Request) -> httpx.Response:
        started.set()
        assert release.wait(5)
        return httpx.Response(200, json=response())

    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: datetime(2026, 11, 13, 2, tzinfo=UTC),
        pool_transport=httpx.MockTransport(transport),
    ) as runtime:
        runtime.pools.save("auction", configuration())
        task = runtime.tasks.submit(
            OperationRequest(
                request_id="original-round",
                action="pull_candidates",
                target_id="auction",
            ),
            "manual",
        )
        try:
            assert started.wait(5)
            saved = runtime.pools.save("auction", configuration(sort="open_rise_desc"))
            assert saved["version"] == 3
        finally:
            release.set()
        runtime.tasks.wait()
        progress = runtime.tasks.get(task.operation_id)
        assert progress is not None and progress.configuration_version == 2
        assert progress.status == "completed"
        assert progress.configuration_snapshot == configuration()
        next_task = runtime.tasks.submit(
            OperationRequest(
                request_id="next-round", action="pull_candidates", target_id="auction"
            ),
            "manual",
        )
        runtime.tasks.wait()
        next_progress = runtime.tasks.get(next_task.operation_id)
        assert next_progress is not None and next_progress.configuration_version == 3


def test_source_sorting_is_stable_and_missing_values_are_blocked_not_zero(
    tmp_path: Path,
) -> None:
    stocks: list[dict[str, object]] = [
        {"stock_code": "002425", "stock_name": "甲", "open_rise": 2, "open_price": 3},
        {"stock_code": "600001", "stock_name": "乙", "open_rise": -1, "open_price": 5},
        {"stock_code": "600002", "stock_name": "丙", "open_rise": 2, "open_price": 5},
        {"stock_code": "600003", "stock_name": "丁"},
    ]
    settings = Settings(data_dir=tmp_path / "data", source_token="fixture-credential")
    initialize_database(settings)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: datetime(2026, 11, 13, 2, tzinfo=UTC),
        pool_transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=response(stocks=stocks))
        ),
    ) as runtime:
        runtime.pools.save("auction", configuration(sort="open_rise_asc"))
        task = runtime.tasks.submit(
            OperationRequest(
                request_id="sort-round", action="pull_candidates", target_id="auction"
            ),
            "manual",
        )
        runtime.tasks.wait()
        completed = runtime.tasks.get(task.operation_id)
        assert completed is not None and completed.status == "completed"
        ascending = runtime.pools.get("auction")["batch"]["candidates"]
        assert [item["stock_code"] for item in ascending] == [
            "600001",
            "002425",
            "600002",
            "600003",
        ]
        assert ascending[-1]["open_rise"]["value"] is None
        assert ascending[-1]["sort_block_reason"]
        runtime.pools.save("auction", configuration(sort="open_rise_desc"))
        descending = runtime.pools.get("auction")["batch"]["candidates"]
        assert [item["stock_code"] for item in descending] == [
            "002425",
            "600002",
            "600001",
            "600003",
        ]
        runtime.pools.save("auction", configuration(sort="source"))
        assert [
            item["source_order"]
            for item in runtime.pools.get("auction")["batch"]["candidates"]
        ] == [1, 2, 3, 4]


def test_manual_pull_cannot_cross_beijing_date_or_use_non_trading_day(
    tmp_path: Path,
) -> None:
    from threading import Event

    started, release = Event(), Event()
    current = [datetime(2026, 11, 13, 15, 59, tzinfo=UTC)]

    class DelayedCalendar(TradingCalendar):
        def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]:
            if start != end:
                started.set()
                assert release.wait(5)
            return super().query_trade_dates(start, end)

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture-credential")
    initialize_database(settings)
    with open_runtime(
        settings,
        market_source=DelayedCalendar(),
        clock=lambda: current[0],
        pool_transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=response())
        ),
    ) as runtime:
        assert started.wait(5)
        runtime.pools.save("auction", configuration())
        task = runtime.tasks.submit(
            OperationRequest(
                request_id="cross-date", action="pull_candidates", target_id="auction"
            ),
            "manual",
        )
        current[0] = datetime(2026, 11, 13, 16, 1, tzinfo=UTC)
        release.set()
        runtime.tasks.wait()
        progress = runtime.tasks.get(task.operation_id)
        assert progress is not None and progress.error_code == "date_mismatch"
        assert runtime.pools.get("auction")["batch"] is None


@pytest.mark.parametrize(
    "case",
    [
        "count",
        "identity",
        "duplicate",
        "ok",
        "timeout",
        "gzip",
        "invalid_gzip",
        "empty",
        "http_error",
    ],
)
def test_source_transport_validation_compression_timeout_and_redaction(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    import gzip
    import json
    import logging

    caplog.set_level(logging.DEBUG)
    payload = response()
    if case == "count":
        payload["data"]["stock_count"] = 4
    if case == "identity":
        payload["data"]["strategy"]["key"] = "morning_star"
    if case == "duplicate":
        payload["data"]["stock_list"] *= 2
        payload["data"]["stock_count"] = 2
    if case == "ok":
        payload["ok"] = False
    if case == "empty":
        payload = response(stocks=[])

    def transport(request: httpx.Request) -> httpx.Response:
        if case == "timeout":
            raise httpx.ReadTimeout("unsafe key=fixture-credential", request=request)
        if case == "http_error":
            return httpx.Response(
                401, json={"ok": False, "error": {"message": str(request.url)}}
            )
        if case in {"gzip", "invalid_gzip"}:
            content = (
                gzip.compress(json.dumps(payload).encode())
                if case == "gzip"
                else b"invalid"
            )
            return httpx.Response(
                200, content=content, headers={"Content-Encoding": "gzip"}
            )
        return httpx.Response(200, json=payload)

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture-credential")
    initialize_database(settings)
    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: datetime(2026, 11, 13, 2, tzinfo=UTC),
        pool_transport=httpx.MockTransport(transport),
    ) as runtime:
        runtime.pools.save("auction", configuration())
        task = runtime.tasks.submit(
            OperationRequest(
                request_id="transport-round",
                action="pull_candidates",
                target_id="auction",
            ),
            "manual",
        )
        runtime.tasks.wait()
        result = runtime.tasks.get(task.operation_id)
        assert result is not None
        assert result.status == (
            "completed" if case in {"gzip", "empty"} else "blocked"
        )
        if case == "timeout":
            assert result.error_code == "timeout"
        detail = runtime.pools.get("auction")
        if case == "empty":
            assert detail["batch"]["candidates"] == []
        assert (
            "fixture-credential"
            not in result.model_dump_json() + json.dumps(detail) + caplog.text
        )


def test_result_arriving_after_beijing_midnight_cannot_create_yesterday_batch(
    tmp_path: Path,
) -> None:
    current = [datetime(2026, 11, 13, 15, 59, tzinfo=UTC)]
    settings = Settings(data_dir=tmp_path / "data", source_token="fixture-credential")
    initialize_database(settings)

    def transport(_: httpx.Request) -> httpx.Response:
        current[0] = datetime(2026, 11, 13, 16, 1, tzinfo=UTC)
        return httpx.Response(200, json=response())

    with open_runtime(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: current[0],
        pool_transport=httpx.MockTransport(transport),
    ) as runtime:
        runtime.pools.save("auction", configuration())
        task = runtime.tasks.submit(
            OperationRequest(
                request_id="late-response",
                action="pull_candidates",
                target_id="auction",
            ),
            "manual",
        )
        runtime.tasks.wait()
        result = runtime.tasks.get(task.operation_id)
        assert result is not None and result.error_code == "date_mismatch"
        assert runtime.pools.get("auction")["batch"] is None
