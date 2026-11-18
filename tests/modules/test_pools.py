"""
经统一核心和隔离 SQLite 验证股池配置与完整候选批次。
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from contracts.configuration import (
    BuyingConfiguration,
    FactorConfiguration,
    PoolConfiguration,
    SelectionIdentity,
    SellingConfiguration,
    TimedSell,
)
from contracts.core import OperationAction, OperationRequest, TaskProgress, TaskStatus
from contracts.errors import ContractViolation, RequestConflict, StorageUnavailable
from contracts.lifecycle import ExecutionMode
from contracts.pools import BatchStatus, CandidateSource
from contracts.storage import CommitOutcome
from core.application import Application
from core.workflow import Workflow
from pools.adapters.pool_source import PoolSource, SourceConfiguration
from pools.service import PoolService
from storage.sqlite.repositories import SQLiteStorage
from tests.fakes.scenario import FixedMarket, Scenario
from tests.fakes.sqlite import CommitFaults


class FactorValidator:
    """
    注入的因子定义合同替身，仅承认样例标识和显式阈值。
    """

    @staticmethod
    def selection_identity(configuration: PoolConfiguration | None) -> SelectionIdentity:
        """
        返回本测试使用的表单方案身份。
        """
        from factors.configured_plan import identity

        return identity(configuration, "")

    def validate(self, factors: tuple[FactorConfiguration, ...]) -> None:
        """
        模拟未知定义与缺参数的保存失败。
        """
        for factor in factors:
            if factor.factor_id != "opening" or (factor.enabled and not factor.parameters):
                raise ContractViolation("factors：因子不存在或缺少显式参数。")


def configuration() -> PoolConfiguration:
    """
    保留原管理字段的一份完整业务配置。
    """
    return PoolConfiguration(
        "竞价股池",
        "auction_long",
        7,
        True,
        "09:20",
        "09:35",
        30,
        "source",
        (),
        BuyingConfiguration(
            Decimal(12000),
            "slots",
            3,
            Decimal("0.0003"),
            Decimal(5),
            Decimal("0.00001"),
            "离线费用依据",
            Decimal("0.2"),
        ),
        SellingConfiguration(Decimal(8), Decimal(4), 5, TimedSell(2, "14:30"), Decimal("0.3"), Decimal(2)),
    )


def application(scenario: Scenario, storage: SQLiteStorage, source: CandidateSource | None = None) -> Application:
    """
    装配同一核心入口，沿用其余离线合同替身。
    """
    workflow = Workflow(
        storage,
        scenario.clock,
        scenario.candidates,
        scenario.screening,
        scenario.market,
        scenario.rules,
        scenario.buying,
        scenario.portfolio,
        scenario.terminal,
        scenario.acceptance,
        rule_inputs=scenario.rule_inputs,
        mode=ExecutionMode.SIMULATION,
        send_gate=scenario.send_gate,
    )
    return Application(
        storage, scenario.clock, workflow, pools=PoolService(source or scenario.candidates, FactorValidator())
    )


def test_configuration_roundtrip_keeps_all_fields_and_rejects_invalid_version(tmp_path: Path) -> None:
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    app = application(scenario, storage)
    saved = app.save_pool("pool-1", configuration())
    accepted = app.submit(OperationRequest("pull-1", "pool-1", action=OperationAction.PULL_CANDIDATES))
    assert accepted.snapshot == saved
    with pytest.raises(ContractViolation, match="polling_end"):
        app.save_pool("pool-1", replace(configuration(), polling_end="09:00"))
    assert app.get_pool("pool-1").configuration == saved
    app.save_pool("pool-1", replace(configuration(), name="下一版本", sort="open_rise_desc"))
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    restored = application(scenario, reopened)
    assert restored.get_pool("pool-1").configuration.configuration == replace(
        configuration(), name="下一版本", sort="open_rise_desc"
    )
    task = restored.get_progress("pull-1")
    assert task is not None and task.snapshot.configuration == configuration()
    assert task.snapshot.version == 2 and task.request.action == "pull_candidates"
    reopened.close()


def payload(source: str = "auction_long", codes: tuple[str, ...] = ("000001", "600001")) -> dict[str, Any]:
    """
    现有 HTTP 协议的固定响应，不以候选代码格式证明普通股票身份。
    """
    return {
        "ok": True,
        "data": {
            "trading_date": "2026-11-16",
            "is_today": True,
            "strategy": {"key": source},
            "stock_count": len(codes),
            "stock_list": [{"stock_code": code, "stock_name": code} for code in codes],
        },
    }


def pull(app: Application, request_id: str) -> TaskProgress:
    """
    通过相同的接收和串行驱动入口拉取候选。
    """
    app.submit(OperationRequest(request_id, "pool-1", OperationAction.PULL_CANDIDATES))
    result = app.run_next()
    assert result is not None
    return result


def test_current_http_source_publishes_and_reuses_one_daily_batch(tmp_path: Path) -> None:
    scenario = Scenario()
    requests: list[httpx.Request] = []

    def transport(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=payload())

    source = PoolSource(SourceConfiguration("offline-token"), scenario.clock, transport=httpx.MockTransport(transport))
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    app = application(scenario, storage, source)
    app.save_pool("pool-1", configuration())
    first = pull(app, "pull-1")
    assert first.status == TaskStatus.COMPLETED and first.batch is not None
    assert [item.security.code for item in first.batch.candidates] == ["000001", "600001"]
    assert [item.security.exchange.value for item in first.batch.candidates] == ["SZ", "SH"]
    assert [item.source_order for item in first.batch.candidates] == [1, 2]
    assert all(not item.security.confirmed and item.security.reason for item in first.batch.candidates)
    repeated = pull(app, "pull-2")
    assert repeated.batch == first.batch
    assert requests[0].url.path == "/quant_api/v1/pools"
    assert requests[0].url.host == "www.gushi.in"
    assert requests[0].url.params["date"] == "2026-11-16"
    assert requests[0].url.params["strategy"] == "auction_long"
    assert requests[0].url.params["key"] == "offline-token"
    assert scenario.terminal.sent == []
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    day = application(scenario, reopened).get_pool("pool-1").day
    assert day is not None and day.batch == first.batch
    reopened.close()
    source.close()


def test_failed_and_pending_refresh_keep_original_batch_and_source_switch_isolates_batches(tmp_path: Path) -> None:
    scenario = Scenario()
    replies = [
        httpx.Response(200, json=payload()),
        httpx.Response(404, json={"ok": False, "error": {"code": "no_data"}}),
        httpx.Response(500, text="来源不可用"),
        httpx.Response(200, json=payload("morning_star", codes=("000002",))),
    ]
    source = PoolSource(
        SourceConfiguration("offline-token"), scenario.clock, transport=httpx.MockTransport(lambda _: replies.pop(0))
    )
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    app = application(scenario, storage, source)
    app.save_pool("pool-1", configuration())
    first = pull(app, "first")
    for request_id, status in (("pending", BatchStatus.PENDING), ("failed", BatchStatus.FAILED)):
        result = pull(app, request_id)
        assert result.batch is not None and result.batch.status == status
        day = app.get_pool("pool-1").day
        assert day is not None and day.batch == first.batch and day.latest == result.batch
    app.save_pool("pool-1", replace(configuration(), source="morning_star"))
    assert app.get_pool("pool-1").day is None
    app.submit(OperationRequest("switched", "pool-1", OperationAction.PULL_AND_SCREEN))
    switched = app.run_next()
    assert switched is not None and switched.status == TaskStatus.COMPLETED
    assert switched.batch is not None and switched.batch.source_id == "morning_star"
    assert [item.security.code for item in switched.batch.candidates] == ["000002"]
    assert switched.batch != first.batch and not scenario.terminal.sent
    day = app.get_pool("pool-1").day
    assert day is not None and day.batch == switched.batch
    source.close()
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    app = application(scenario, reopened)
    assert app.get_progress("first") == first
    app.save_pool("pool-1", configuration())
    day = app.get_pool("pool-1").day
    assert day is not None and day.batch == first.batch and day.latest.status == BatchStatus.FAILED
    reopened.close()


@pytest.mark.parametrize("case", ["order", "identity", "empty", "exchange", "same"])
def test_same_day_candidate_identity_and_order_cannot_replace_batch(tmp_path: Path, case: str) -> None:
    scenario = Scenario()
    original = payload()
    changed = payload(
        codes=("600001", "000001")
        if case == "order"
        else ("000002", "600001")
        if case == "identity"
        else ()
        if case == "empty"
        else ("000001", "600001")
    )
    if case == "exchange":
        changed["data"]["stock_list"][0]["exchange"] = "BJ"
    replies = [httpx.Response(200, json=original), httpx.Response(200, json=changed)]
    source = PoolSource(
        SourceConfiguration("offline-token"), scenario.clock, transport=httpx.MockTransport(lambda _: replies.pop(0))
    )
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    app = application(scenario, storage, source)
    app.save_pool("pool-1", configuration())
    first = pull(app, "first")
    refreshed = pull(app, "refresh")
    assert refreshed.batch is not None
    assert refreshed.batch.status == (BatchStatus.VALID if case == "same" else BatchStatus.CONFLICT)
    day = app.get_pool("pool-1").day
    assert day is not None and day.batch == first.batch and day.latest == refreshed.batch
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    restored = application(scenario, reopened).get_pool("pool-1")
    assert restored.day == day
    reopened.close()
    source.close()


@pytest.mark.parametrize(
    "case",
    [
        "timeout",
        "count",
        "source",
        "duplicate",
        "code",
        "date",
        "is_today",
        "ok",
        "http_error",
        "gzip",
        "deflate",
        "invalid_gzip",
        "empty",
        "unknown_exchange",
    ],
)
def test_http_validation_compression_timeout_and_token_redaction(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, case: str
) -> None:
    import gzip
    import json
    import logging
    import zlib

    caplog.set_level(logging.DEBUG)
    response = payload()
    if case == "count":
        response["data"]["stock_count"] = 9
    elif case == "source":
        response["data"]["strategy"]["key"] = "morning_star"
    elif case == "duplicate":
        response = payload(codes=("000001", "000001"))
    elif case == "code":
        response = payload(codes=("123",))
    elif case == "date":
        response["data"]["trading_date"] = "2026-11-15"
    elif case == "is_today":
        response["data"]["is_today"] = False
    elif case == "ok":
        response["ok"] = False
    elif case == "empty":
        response = payload(codes=())
    elif case == "unknown_exchange":
        response["data"]["stock_list"][0]["exchange"] = "OTHER"

    token = "isolated-source-token"

    def transport(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"]["read"] == 5
        if case == "timeout":
            raise httpx.ReadTimeout(f"包含凭据的错误 {token} {request.url}", request=request)
        if case == "http_error":
            return httpx.Response(401, json={"error": str(request.url)})
        if case in ("gzip", "deflate", "invalid_gzip"):
            content = json.dumps(response).encode("utf-8")
            content = (
                gzip.compress(content)
                if case == "gzip"
                else zlib.compress(content)
                if case == "deflate"
                else b"invalid"
            )
            return httpx.Response(
                200, content=content, headers={"Content-Encoding": "deflate" if case == "deflate" else "gzip"}
            )
        return httpx.Response(200, json=response)

    scenario = Scenario()
    source = PoolSource(SourceConfiguration(token), scenario.clock, transport=httpx.MockTransport(transport))
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    app = application(scenario, storage, source)
    saved = app.save_pool("pool-1", configuration())
    result = pull(app, "check-response")
    assert result.batch is not None
    assert result.batch.status == (BatchStatus.VALID if case in ("gzip", "deflate", "empty") else BatchStatus.FAILED)
    assert token not in repr((saved, result, app.get_pool("pool-1"), source)) + caplog.text
    source.close()
    storage.close()


def test_buy_action_requires_published_batch_and_never_reissues_candidates(tmp_path: Path) -> None:
    scenario = Scenario()

    def transport(_: httpx.Request) -> httpx.Response:
        raise AssertionError("买入动作不应发起选股 HTTP 请求")

    source = PoolSource(SourceConfiguration("offline-token"), scenario.clock, transport=httpx.MockTransport(transport))
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    app = application(scenario, storage, source)
    app.save_pool("pool-1", configuration())
    app.submit(OperationRequest("buy-without-batch", "pool-1"))
    result = app.run_next()
    assert result is not None and result.status == TaskStatus.BLOCKED
    assert result.batch is None and "完整批次" in result.message
    assert scenario.terminal.sent == []
    with pytest.raises(RequestConflict):
        app.submit(OperationRequest("buy-without-batch", "pool-1", OperationAction.PULL_CANDIDATES))
    source.close()
    storage.close()


@pytest.mark.parametrize("case", ["non_trading", "queued_cross_day", "response_cross_day", "calendar_cross_day"])
def test_date_is_rechecked_before_and_after_external_work(tmp_path: Path, case: str) -> None:
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())

    def transport(_: httpx.Request) -> httpx.Response:
        if case in ("non_trading", "queued_cross_day", "calendar_cross_day"):
            raise AssertionError("日期不满足时不应拉取来源")
        scenario.clock.current += timedelta(days=1)
        return httpx.Response(200, json=payload())

    class DelayedCalendar(FixedMarket):
        def is_trading_date(self, trading_date: date) -> bool:
            scenario.clock.current += timedelta(days=1)
            return True

    if case == "calendar_cross_day":
        scenario.market = DelayedCalendar(scenario.clock)
    source = PoolSource(SourceConfiguration("offline-token"), scenario.clock, transport=httpx.MockTransport(transport))
    app = application(scenario, storage, source)
    app.save_pool("pool-1", configuration())
    if case == "non_trading":
        scenario.clock.current += timedelta(days=6)
    app.submit(OperationRequest("date-check", "pool-1", OperationAction.PULL_CANDIDATES))
    if case == "queued_cross_day":
        scenario.clock.current += timedelta(days=1)
    result = app.run_next()
    assert result is not None and result.status == TaskStatus.BLOCKED and result.batch is None
    assert app.get_pool("pool-1").day is None
    scenario.clock.current = scenario.clock.current.replace(year=2026, month=11, day=16)
    assert app.get_pool("pool-1").day is None
    source.close()
    storage.close()


@pytest.mark.parametrize("case", ["unknown", "missing", "duplicate", "nonfinite"])
def test_factor_configuration_errors_do_not_activate_a_version(tmp_path: Path, case: str) -> None:
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    app = application(scenario, storage)
    saved = app.save_pool("pool-1", configuration())
    factor = FactorConfiguration(
        "unknown" if case == "unknown" else "opening",
        True,
        () if case == "missing" else (("maximum", Decimal("NaN") if case == "nonfinite" else Decimal(2)),),
    )
    with pytest.raises(ContractViolation, match="factors"):
        app.save_pool(
            "pool-1", replace(configuration(), factors=(factor, factor) if case == "duplicate" else (factor,))
        )
    assert app.get_pool("pool-1").configuration == saved
    disabled = FactorConfiguration("opening", False, ())
    assert app.save_pool("pool-1", replace(configuration(), factors=(disabled,))).factors == (disabled,)
    storage.close()


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
def test_candidate_task_and_daily_batch_commit_together(tmp_path: Path, outcome: CommitOutcome, persist: bool) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario = Scenario()
        source = PoolSource(
            SourceConfiguration("offline-token"),
            scenario.clock,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload())),
        )
        storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
        app = application(scenario, storage, source)
        app.save_pool("pool-1", configuration())
        accepted = app.submit(OperationRequest("commit-check", "pool-1", OperationAction.PULL_CANDIDATES))
        faults.fail_next_commit(outcome, persist=persist)
        with pytest.raises(StorageUnavailable):
            app.run_next()
        result = app.get_progress("commit-check")
        day = app.get_pool("pool-1").day
        if persist:
            assert result is not None and result.status == TaskStatus.COMPLETED
            assert day is not None and day.batch == result.batch
        else:
            assert result == accepted and day is None
        assert app.run_next() is None and scenario.terminal.sent == []
        source.close()
        storage.close()


def test_source_request_does_not_hold_write_transaction_and_keeps_task_snapshot(tmp_path: Path) -> None:
    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())

    def transport(_: httpx.Request) -> httpx.Response:
        other_storage = SQLiteStorage.open(tmp_path / "data")
        other = application(scenario, other_storage)
        other.save_pool("pool-1", replace(configuration(), name="来源请求期间的新版本"))
        other_storage.close()
        return httpx.Response(200, json=payload())

    source = PoolSource(SourceConfiguration("offline-token"), scenario.clock, transport=httpx.MockTransport(transport))
    app = application(scenario, storage, source)
    original = app.save_pool("pool-1", configuration())
    result = pull(app, "snapshot-check")
    assert result.snapshot == original and result.status == TaskStatus.COMPLETED
    assert app.get_pool("pool-1").configuration.version == 3
    source.close()
    storage.close()


@pytest.mark.parametrize("source_id", ["auction_long", "morning_star", "auction_alpha", "gold_230", "half_past_ten"])
def test_all_existing_source_choices_use_the_original_http_protocol(tmp_path: Path, source_id: str) -> None:
    scenario = Scenario()

    def transport(request: httpx.Request) -> httpx.Response:
        assert request.url.params["strategy"] == source_id
        return httpx.Response(200, json=payload(source_id, codes=("920001",)))

    source = PoolSource(SourceConfiguration("offline-token"), scenario.clock, transport=httpx.MockTransport(transport))
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    app = application(scenario, storage, source)
    app.save_pool("pool-1", replace(configuration(), source=source_id))
    result = pull(app, "source-choice")
    assert result.batch is not None and result.batch.status == BatchStatus.VALID
    assert result.batch.candidates[0].security.exchange.value == "BJ"
    assert not result.batch.candidates[0].security.confirmed
    source.close()
    storage.close()


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
def test_configuration_activation_is_atomic_under_commit_failures(
    tmp_path: Path, outcome: CommitOutcome, persist: bool
) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario = Scenario()
        storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
        app = application(scenario, storage)
        original = app.save_pool("pool-1", configuration())
        accepted = app.submit(OperationRequest("original", "pool-1", OperationAction.PULL_CANDIDATES))
        faults.fail_next_commit(outcome, persist=persist)
        with pytest.raises(StorageUnavailable):
            app.save_pool("pool-1", replace(configuration(), name="原子更新"))
        current = app.get_pool("pool-1").configuration
        assert current.configuration is not None
        assert current.configuration.name == ("原子更新" if persist else "竞价股池")
        assert current.version == (original.version + 1 if persist else original.version)
        assert app.get_progress("original") == accepted
        storage.close()
