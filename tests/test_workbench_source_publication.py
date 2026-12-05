"""
用实际来源服务、隔离 SQLite 和假传输验证共享发布进度，不读取真实来源。
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Event
from typing import Any

import httpx2
import pytest

from contracts.common import Rejected, Security
from market import source_store
from market.sources import GushiSources
from storage.workbench import WorkbenchDatabase
from tests.memory_uow import MemoryUnitOfWork
from tests.test_workbench_data import END, START, Clock, payload


@pytest.fixture
def setup():
    clock = Clock()
    db = MemoryUnitOfWork(source_store.create_tables, include_account_state=False)
    clients = []

    def create(send, *, token="private", endpoint="https://example.invalid/"):
        source = GushiSources(
            clock,
            db,
            token=token,
            endpoint=endpoint,
            transport=httpx2.MockTransport(send),
        )
        clients.append(source)
        return source

    yield clock, create
    for source in clients:
        source.close()
    db.close()


@pytest.fixture
def disk_setup(tmp_path):
    clock = Clock()
    db = replace(WorkbenchDatabase.initialize(tmp_path / "db", source_store.create_tables), synchronous="OFF")
    clients = []

    def create(send, *, token="private", endpoint="https://example.invalid/", reopen=False):
        source = GushiSources(
            clock,
            replace(WorkbenchDatabase.open(db.directory), synchronous="OFF") if reopen else db,
            token=token,
            endpoint=endpoint,
            transport=httpx2.MockTransport(send),
        )
        clients.append(source)
        return source

    yield clock, create
    for source in clients:
        source.close()


def test_publication_waits_merges_new_members_and_retries_without_exposing_partial_list(setup):
    clock, create = setup
    first = [f"00000{i}" for i in range(1, 6)]
    second = first + ["000006", "000007"]
    responses: list[Any] = [payload(first), payload(first), payload(), None, {"ok": False}, payload(second)]
    calls = []

    def send(request):
        calls.append(clock.now())
        response = responses.pop(0)
        if response is None:
            raise httpx2.ReadError("private")
        if response.get("data"):
            for row in response["data"]["stock_list"]:
                # 候选获取不要求开盘价；字段为零也不影响名单完成。
                row["open_price"] = 0
        return httpx2.Response(200, json=response)

    source = create(send)
    clock.at = START - timedelta(seconds=30)
    before = source.candidates("auction_long", START.date(), END)
    assert before.status == "pending" and before.next_check_at == START and not calls
    for i in range(5):
        clock.at = START + timedelta(seconds=10 * i)
        result = source.candidates("auction_long", START.date(), END)
        assert result.status == "pending" and result.members == () and result.snapshot_id is None
        assert result.next_check_at == clock.at + timedelta(seconds=10)
        if i >= 3:
            assert result.problem.code == ("read_failed" if i == 3 else "invalid")
        assert source.candidates("auction_long", START.date(), END) == result
        assert len(calls) == i + 1
    clock.at += timedelta(seconds=10)
    complete = source.candidates("auction_long", START.date(), END)
    assert complete.status == "ready" and complete.problem is None and complete.snapshot_id
    assert complete.members == tuple(Security("SZ", code) for code in second)
    observed = clock.at
    clock.at += timedelta(seconds=20)
    cached = source.candidates("auction_long", START.date(), END)
    assert cached.snapshot_id == complete.snapshot_id and cached.received_at == observed
    assert cached.members == complete.members and len(calls) == 6


def test_partial_progress_and_completed_snapshot_survive_reopen_for_late_consumers(disk_setup):
    clock, create = disk_setup
    first = create(lambda _: httpx2.Response(200, json=payload(["000001"])))
    assert first.candidates("auction_long", START.date(), END).status == "pending"
    first.close()
    clock.at += timedelta(seconds=80)
    second = create(lambda _: httpx2.Response(200, json=payload(["000001", "000002"])), reopen=True)
    complete = second.candidates("auction_long", START.date(), END)
    assert complete.status == "ready" and len(complete.members) == 2
    second.close()
    clock.at += timedelta(seconds=40)
    late = create(lambda _: pytest.fail("完整共享快照不应重新请求"), reopen=True)
    cached = late.candidates("auction_long", START.date(), END)
    assert cached == complete


def test_late_cold_consumer_cannot_invent_batches_and_new_after_window_read_replaces_partial(setup):
    clock, create = setup
    clock.at = END - timedelta(seconds=10)
    responses = [payload(["000001", "000002"]), payload()]
    calls = []

    def send(_):
        calls.append(clock.at)
        return httpx2.Response(200, json=responses.pop(0))

    source = create(send)
    partial = source.candidates("auction_long", START.date(), END)
    assert partial.status == "pending" and partial.members == ()
    clock.at = END
    with pytest.raises(Rejected) as expired:
        source.candidates("auction_long", START.date(), partial.deadline)
    assert expired.value.problem.code == "timeout" and len(calls) == 1
    complete = source.candidates("auction_long", START.date(), END + timedelta(minutes=1))
    assert complete.status == "ready" and complete.members == () and len(calls) == 2


def test_late_response_is_not_added_to_shared_progress(disk_setup):
    clock, create = disk_setup
    calls = []

    def send(_):
        calls.append(clock.at)
        clock.at = END
        return httpx2.Response(200, json=payload(["000001", "000002"]))

    source = create(send)
    clock.at = END - timedelta(seconds=1)
    with pytest.raises(Rejected):
        source.candidates("auction_long", START.date(), END + timedelta(minutes=1))
    source.close()
    clock.at += timedelta(seconds=10)
    reopened = create(lambda _: httpx2.Response(200, json=payload(["000003"])), reopen=True)
    complete = reopened.candidates("auction_long", START.date(), clock.at + timedelta(minutes=1))
    assert complete.members == (Security("SZ", "000003"),)


def test_short_consumer_timeout_preserves_shared_inflight_request_for_other_consumer(setup):
    clock, create = setup
    clock.at = END
    entered, release = Event(), Event()
    calls = []

    def send(_):
        calls.append(clock.at)
        entered.set()
        assert release.wait(3)
        return httpx2.Response(200, json=payload(["000001"]))

    source = create(send)
    with ThreadPoolExecutor(2) as pool:
        short = pool.submit(source.candidates, "auction_long", START.date(), END + timedelta(seconds=0.1))
        assert entered.wait(2)
        long = pool.submit(source.candidates, "auction_long", START.date(), END + timedelta(minutes=1))
        try:
            # 明确到达短消费者的截止点，不依赖操作系统等待恰好耗尽真实预算。
            clock.at = END + timedelta(seconds=0.1)
            with pytest.raises(Rejected) as expired:
                short.result(timeout=2)
            assert expired.value.problem.code == "timeout"
            assert not long.done() and len(calls) == 1
        finally:
            release.set()
        complete = long.result(timeout=2)
    assert complete.status == "ready" and len(calls) == 1
    cached = source.candidates("auction_long", START.date(), END + timedelta(minutes=1))
    assert cached.snapshot_id == complete.snapshot_id and len(calls) == 1


def test_other_strategy_can_retry_while_first_waits_for_publication(setup):
    clock, create = setup
    clock.at = END
    deadline = END + timedelta(minutes=1)
    entered, release = Event(), Event()
    calls = []

    def send(request):
        strategy = request.url.params["strategy"]
        calls.append(strategy)
        if strategy == "morning_star":
            entered.set()
            assert release.wait(3)
            return httpx2.Response(404, json={"ok": False, "error": {"code": "no_data"}})
        return httpx2.Response(200, json=payload(["000001"]))

    source = create(send)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(source.candidates, "morning_star", START.date(), deadline)
        try:
            assert entered.wait(2)
            deferred = source.candidates("auction_long", START.date(), deadline)
            assert deferred.status == "pending" and deferred.members == () and deferred.snapshot_id is None
            assert deferred.deadline == deadline and deferred.next_check_at == END + timedelta(milliseconds=100)
            assert calls == ["morning_star"]
        finally:
            release.set()
        waiting = first.result(timeout=2)

    assert waiting.status == "pending" and waiting.next_check_at == END + timedelta(seconds=10)
    # 实际请求已退出，首个来源等待发布不应继续占槽；按返回的时刻推进消费者。
    clock.at = deferred.next_check_at
    complete = source.candidates("auction_long", START.date(), deadline)
    assert complete.status == "ready" and complete.members == (Security("SZ", "000001"),)
    assert complete.deadline == deadline and complete.snapshot_id
    assert source.candidates("morning_star", START.date(), deadline) == waiting
    assert calls == ["morning_star", "auction_long"]


@pytest.mark.parametrize("change", ["token", "endpoint", "day", "strategy"])
def test_different_source_contexts_do_not_reuse_complete_snapshot(setup, change):
    clock, create = setup
    clock.at = END
    source = create(lambda _: httpx2.Response(200, json=payload(["000001"])))
    first = source.candidates("auction_long", START.date(), END + timedelta(minutes=1))
    calls = []

    def send(request):
        calls.append(request)
        value = payload(["000002"])
        value["data"]["trading_date"] = request.url.params["date"]
        value["data"]["strategy"]["key"] = request.url.params["strategy"]
        return httpx2.Response(200, json=value)

    if change == "day":
        clock.at += timedelta(days=1)
    other = create(
        send,
        **(
            {"token": "other"}
            if change == "token"
            else {"endpoint": "https://other.invalid/"}
            if change == "endpoint"
            else {}
        ),
    )
    result = other.candidates(
        "morning_star" if change == "strategy" else "auction_long", clock.at.date(), clock.at + timedelta(minutes=1)
    )
    assert result.status == "ready" and result.members == (Security("SZ", "000002"),)
    assert result.snapshot_id != first.snapshot_id and len(calls) == 1
