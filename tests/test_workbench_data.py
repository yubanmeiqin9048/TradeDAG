"""
通过工作台公开接口与原始传输替身验证来源、行情及日历，不连接外部服务。
"""

import gzip
import json
from datetime import datetime, timedelta, timezone
from threading import Event

import httpx2
import pytest

from contracts.common import Rejected, Security
from market import source_store
from market.sources import GushiSources
from tests.memory_uow import MemoryUnitOfWork

BJ = timezone(timedelta(hours=8))
START = datetime(2026, 11, 20, 9, 27, tzinfo=BJ)
END = START + timedelta(minutes=3)
STOCK = Security("SZ", "000001")


class Clock:
    def __init__(self):
        self.at = START

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return (self.at - START).total_seconds()


def payload(codes=()):
    return {
        "ok": True,
        "data": {
            "strategy": {"key": "auction_long"},
            "trading_date": "2026-11-20",
            "is_today": True,
            "stock_count": len(codes),
            "stock_list": [{"stock_code": c, "stock_name": "样本"} for c in codes],
        },
    }


@pytest.fixture
def source_factory():
    db = MemoryUnitOfWork(source_store.create_tables, include_account_state=False)
    sources = []

    def create(clock, **kwargs):
        value = GushiSources(clock, db, **kwargs)
        sources.append(value)
        return value

    yield create
    for value in sources:
        value.close()
    db.close()


def test_gushi_decodes_gzip_validates_and_orders_distinct_candidates(source_factory):
    clock = Clock()
    clock.at = END

    def send(request):
        assert request.url.path == "/quant_api/v1/pools"
        assert dict(request.url.params) == {"key": "private", "strategy": "auction_long", "date": "2026-11-20"}
        assert 0 < request.extensions["timeout"]["read"] <= 15
        raw = json.dumps(payload(["000001", "688001", "000001"])).encode()
        return httpx2.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx2.ByteStream(gzip.compress(raw)))

    source = source_factory(clock, token="private", transport=httpx2.MockTransport(send))
    result = source.candidates("gushi", "auction_long", START.date(), END + timedelta(minutes=1))
    assert (result.status, result.members, result.received_at) == ("ready", (Security("SH", "688001"), STOCK), END)
    assert result.names == {Security("SH", "688001"): "样本", STOCK: "样本"}
    assert result.snapshot_id


def test_network_and_pending_retry_at_source_interval_then_empty_after_publication_completes(source_factory):
    clock = Clock()
    clock.at = END
    reads = []

    def send(request):
        reads.append((clock.now(), request.extensions["timeout"]["read"]))
        if len(reads) == 1:
            clock.at += timedelta(seconds=2)
            raise httpx2.ReadError("private")
        if len(reads) == 2:
            return httpx2.Response(404, json={"ok": False, "error": {"code": "no_data"}})
        return httpx2.Response(200, json=payload())

    source = source_factory(clock, token="private", transport=httpx2.MockTransport(send))
    deadline = END + timedelta(minutes=1)
    failed = source.candidates("gushi", "auction_long", START.date(), deadline)
    assert failed.status == "pending" and failed.problem.code == "read_failed" and len(reads) == 1
    clock.at = failed.next_check_at
    pending = source.candidates("gushi", "auction_long", START.date(), deadline)
    assert pending.status == "pending" and pending.problem is None
    clock.at = pending.next_check_at
    ready = source.candidates("gushi", "auction_long", START.date(), deadline)
    assert (ready.status, ready.members) == ("ready", ())
    assert [at for at, _ in reads] == [END, END + timedelta(seconds=12), END + timedelta(seconds=22)]


@pytest.mark.parametrize(
    "change",
    [
        {"trading_date": "2026-11-19"},
        {"stock_list": [{"stock_code": "689009", "stock_name": "存托"}], "stock_count": 1},
    ],
)
def test_gushi_invalid_retries_with_reason_without_delivering_empty(change, source_factory):
    calls = []

    def send(request):
        calls.append(request)
        raw = payload()
        raw["data"].update(change)
        return httpx2.Response(200, json=raw)

    source = source_factory(Clock(), token="private", transport=httpx2.MockTransport(send))
    result = source.candidates("gushi", "auction_long", START.date(), END)
    assert result.status == "pending" and result.members == () and result.snapshot_id is None
    assert result.problem.code == "invalid" and len(calls) == 1


def test_request_sent_before_cutoff_cannot_deliver_at_cutoff_or_start_another(source_factory):
    clock = Clock()
    calls = []

    def send(request):
        calls.append(request)
        clock.at = END
        return httpx2.Response(200, json=payload())

    source = source_factory(clock, token="private", transport=httpx2.MockTransport(send))
    clock.at = END - timedelta(seconds=1)
    for _ in range(2):
        with pytest.raises(Rejected) as exc:
            source.candidates("gushi", "auction_long", START.date(), END)
        assert exc.value.problem.code == "timeout"
    assert len(calls) == 1


def test_gushi_logical_timeout_does_not_release_transport(source_factory):
    clock = Clock()
    exit_call = Event()
    entered = Event()
    calls = []
    deadline = START + timedelta(seconds=0.1)

    def send(request):
        calls.append(request)
        # 实际传输已开始才触发调用者截止，保持传输未退出以检查槽的归属。
        clock.at = deadline
        entered.set()
        exit_call.wait(2)
        return httpx2.Response(200, json=payload())

    source = source_factory(clock, token="private", transport=httpx2.MockTransport(send))
    try:
        with pytest.raises(Rejected) as exc:
            source.candidates("gushi", "auction_long", START.date(), deadline)
        assert exc.value.problem.code == "timeout" and entered.is_set()
        other = source.candidates("gushi", "morning_star", START.date(), deadline + timedelta(seconds=1))
        assert other.status == "pending" and other.members == () and other.snapshot_id is None
        assert other.next_check_at == deadline + timedelta(seconds=0.1)
        assert len(calls) == 1
    finally:
        exit_call.set()


def test_strategy_route_lists_catalog_without_sending_requests(source_factory):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from market.api import router

    clock = Clock()
    sources = source_factory(clock, token="", transport=httpx2.MockTransport(lambda _: pytest.fail("目录不联网")))
    app = FastAPI()
    app.state.sources = sources
    app.include_router(router)
    with TestClient(app) as client:
        groups = client.get("/api/workbench/strategies").json()
        assert len(groups) == 1
        assert groups[0]["plugin_id"] == "gushi" and groups[0]["available"] is True
        assert len(groups[0]["strategies"]) == 5
        assert groups[0]["strategies"][1] == {
            "plugin_id": "gushi",
            "strategy_id": "morning_star",
            "name": "早盘之星",
        }


@pytest.mark.parametrize("kind,expected", [("network", "read_failed"), ("gzip", "invalid"), ("status", "read_failed")])
def test_gushi_redacts_secrets_and_defers_retry_to_source_interval(kind, expected, caplog, source_factory):
    calls = []

    def send(req):
        calls.append(req)
        if kind == "network":
            raise httpx2.ConnectError("credential-not-for-logs")
        if kind == "gzip":
            return httpx2.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx2.ByteStream(b"corrupt"))
        return httpx2.Response(403, content=b"credential-not-for-logs")

    source = source_factory(Clock(), token="credential-not-for-logs", transport=httpx2.MockTransport(send))
    result = source.candidates("gushi", "auction_long", START.date(), END)
    assert result.status == "pending" and result.problem.code == expected and len(calls) == 1
    assert "credential-not-for-logs" not in str(result.problem) + caplog.text


def test_gushi_raw_reader_enforces_batched_window_without_database():
    from market.gushi_source import GushiSourceReader
    from market.source_reader import ObservedMember

    clock = Clock()
    responses = [payload(["000001"]), payload(["000001"]), payload(), payload(["000001", "000002"]), payload()]
    calls = []

    def send(_):
        calls.append(clock.now())
        return httpx2.Response(200, json=responses.pop(0))

    reader = GushiSourceReader(clock, token="private", transport=httpx2.MockTransport(send))
    try:
        assert len(reader.strategies()) == 5 and not calls
        day_end = END + timedelta(hours=12)

        clock.at = START - timedelta(seconds=30)
        before = reader.read("auction_long", START.date(), day_end)
        assert before.status == "pending" and before.received_at is None
        assert before.next_check_at == START and before.cutoff == END and not calls

        clock.at = START
        batch1 = reader.read("auction_long", START.date(), day_end)
        assert batch1.status == "pending" and batch1.members == (STOCK,)
        assert batch1.cutoff == END and batch1.next_check_at == START + timedelta(seconds=10)
        assert batch1.replace is False

        observed = (ObservedMember(STOCK, START, "样本"),)
        clock.at = START + timedelta(seconds=10)
        same = reader.read("auction_long", START.date(), day_end, observed=observed)
        assert same.status == "pending" and same.replace is False

        clock.at = START + timedelta(seconds=20)
        empty_mid = reader.read("auction_long", START.date(), day_end, observed=observed)
        assert empty_mid.status == "pending" and empty_mid.members == () and empty_mid.replace is False

        clock.at = START + timedelta(seconds=30)
        batch2 = reader.read("auction_long", START.date(), day_end, observed=observed)
        assert batch2.status == "complete" and batch2.members == (STOCK, Security("SZ", "000002"))
        assert batch2.cutoff == END and batch2.replace is False

        clock.at = END
        after = reader.read("auction_long", START.date(), day_end, observed=observed)
        assert after.status == "complete" and after.members == ()
        assert after.cutoff is None and after.replace is True
        assert len(calls) == 5
    finally:
        reader.close()


def test_gushi_raw_reader_rejects_missing_token_without_sending_request():
    from market.gushi_source import GushiSourceReader

    clock = Clock()
    clock.at = END
    reader = GushiSourceReader(clock, token="", transport=httpx2.MockTransport(lambda _: pytest.fail("无凭据不联网")))
    try:
        with pytest.raises(Rejected) as exc:
            reader.read("auction_long", START.date(), END + timedelta(minutes=1))
        assert exc.value.problem.code == "read_failed"
    finally:
        reader.close()


@pytest.mark.parametrize("change", ["token", "endpoint"])
def test_gushi_sources_isolates_snapshots_by_token_and_endpoint(source_factory, change):
    clock = Clock()
    clock.at = END
    first = source_factory(
        clock,
        token="private",
        endpoint="https://example.invalid/",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json=payload(["000001"]))),
    )
    initial = first.candidates("gushi", "auction_long", START.date(), END + timedelta(minutes=1))
    calls = []

    def send(request):
        calls.append(request)
        return httpx2.Response(200, json=payload(["000002"]))

    other = source_factory(
        clock,
        token="other" if change == "token" else "private",
        endpoint="https://other.invalid/" if change == "endpoint" else "https://example.invalid/",
        transport=httpx2.MockTransport(send),
    )
    second = other.candidates("gushi", "auction_long", START.date(), END + timedelta(minutes=1))
    assert second.status == "ready" and second.members == (Security("SZ", "000002"),)
    assert second.snapshot_id != initial.snapshot_id and len(calls) == 1
