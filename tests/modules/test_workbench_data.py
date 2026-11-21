"""
通过工作台公开接口与原始传输替身验证来源、行情及日历，不连接外部服务。
"""

import gzip
import json
from datetime import datetime, timedelta, timezone
from threading import Event

import httpx
import pytest

from contracts.workbench.common import Rejected, Security
from market.workbench.sources import GushiSources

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


def test_gushi_decodes_gzip_validates_and_orders_distinct_candidates():
    clock = Clock()

    def send(request):
        assert request.url.path == "/quant_api/v1/pools"
        assert dict(request.url.params) == {"key": "private", "strategy": "auction_long", "date": "2026-11-20"}
        assert 0 < request.extensions["timeout"]["read"] <= 15
        raw = json.dumps(payload(["000001", "688001", "000001"])).encode()
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(gzip.compress(raw)))

    source = GushiSources(clock, token="private", transport=httpx.MockTransport(send))
    result = source.candidates("auction_long", START.date(), END)
    assert (result.status, result.members, result.received_at) == ("ready", (Security("SH", "688001"), STOCK), START)


def test_network_retry_spends_original_budget_then_poll_consumes_first_legal_empty():
    clock = Clock()
    reads = []

    def send(request):
        reads.append((clock.now(), request.extensions["timeout"]["read"]))
        if len(reads) == 1:
            clock.at += timedelta(seconds=2)
            raise httpx.ReadError("private")
        if len(reads) == 2:
            return httpx.Response(404, json={"ok": False, "error": {"code": "no_data"}})
        return httpx.Response(200, json=payload())

    source = GushiSources(clock, token="private", transport=httpx.MockTransport(send))
    assert source.candidates("auction_long", START.date(), END).status == "pending"
    assert reads[1][1] <= 13
    clock.at = START + timedelta(seconds=10)
    ready = source.candidates("auction_long", START.date(), END)
    assert (ready.status, ready.members) == ("ready", ())
    assert [at for at, _ in reads] == [START, START + timedelta(seconds=2), START + timedelta(seconds=10)]


@pytest.mark.parametrize(
    "change",
    [
        {"stock_count": True},
        {"stock_count": 1},
        {"trading_date": "2026-11-19"},
        {"strategy": {"key": "x"}},
        {"is_today": False},
        {"stock_list": [{"stock_code": "689009", "stock_name": "存托"}], "stock_count": 1},
    ],
)
def test_gushi_invalid_is_not_pending_or_empty(change):
    calls = []

    def send(request):
        calls.append(request)
        raw = payload()
        raw["data"].update(change)
        return httpx.Response(200, json=raw)

    source = GushiSources(Clock(), token="private", transport=httpx.MockTransport(send))
    with pytest.raises(Rejected) as exc:
        source.candidates("auction_long", START.date(), END)
    assert exc.value.problem.code == "invalid" and len(calls) == 1


def test_request_sent_before_cutoff_cannot_deliver_at_cutoff_or_start_another():
    clock = Clock()
    calls = []

    def send(request):
        calls.append(request)
        clock.at = END
        return httpx.Response(200, json=payload())

    source = GushiSources(clock, token="private", transport=httpx.MockTransport(send))
    clock.at = END - timedelta(seconds=1)
    for _ in range(2):
        with pytest.raises(Rejected) as exc:
            source.candidates("auction_long", START.date(), END)
        assert exc.value.problem.code == "timeout"
    assert len(calls) == 1


def test_gushi_logical_timeout_does_not_release_transport():
    exit_call = Event()
    entered = Event()
    calls = []

    def send(request):
        calls.append(request)
        entered.set()
        exit_call.wait(2)
        return httpx.Response(200, json=payload())

    source = GushiSources(Clock(), token="private", transport=httpx.MockTransport(send))
    try:
        for _ in range(2):
            with pytest.raises(Rejected) as exc:
                source.candidates("auction_long", START.date(), START + timedelta(seconds=0.1))
            assert exc.value.problem.code == "timeout" and entered.is_set()
        assert len(calls) == 1
    finally:
        exit_call.set()


def test_strategy_route_paginates_catalog_without_sending_requests():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from market.workbench.api import router

    clock = Clock()
    sources = GushiSources(clock, token="", transport=httpx.MockTransport(lambda _: pytest.fail("目录不联网")))
    app = FastAPI()
    app.include_router(router(sources, clock))
    with TestClient(app) as client:
        page = client.get("/api/workbench/strategies", params={"offset": 1, "limit": 1}).json()
        assert page["items"] == [{"strategy_id": "morning_star", "name": "早盘之星"}]
        assert page["total"] == 5 and datetime.fromisoformat(page["refreshed_at"]) == START
        assert client.get("/api/workbench/strategies?offset=20").json()["items"] == []
        assert client.get("/api/workbench/strategies?limit=0").status_code == 422


@pytest.mark.parametrize("kind,expected", [("network", "read_failed"), ("gzip", "invalid"), ("status", "read_failed")])
def test_gushi_redacts_secrets_and_retries_only_network_errors(kind, expected, caplog):
    calls = []

    def send(req):
        calls.append(req)
        if kind == "network":
            raise httpx.ConnectError("credential-not-for-logs")
        if kind == "gzip":
            return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"corrupt"))
        return httpx.Response(403, content=b"credential-not-for-logs")

    source = GushiSources(Clock(), token="credential-not-for-logs", transport=httpx.MockTransport(send))
    with pytest.raises(Rejected) as exc:
        source.candidates("auction_long", START.date(), END)
    assert exc.value.problem.code == expected and len(calls) == (2 if kind == "network" else 1)
    assert "credential-not-for-logs" not in str(exc.value) + caplog.text


def test_incomplete_compression_footer_is_not_a_valid_empty_response():
    compressed = gzip.compress(json.dumps(payload()).encode())[:-4]

    def send(_):
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(compressed))

    source = GushiSources(Clock(), token="private", transport=httpx.MockTransport(send))
    with pytest.raises(Rejected) as exc:
        source.candidates("auction_long", START.date(), END)
    assert exc.value.problem.code == "invalid"
