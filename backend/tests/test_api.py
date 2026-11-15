from pathlib import Path

import httpx
import pytest
from conftest import OfflineMarketSource
from trading.api import create_app
from trading.config import Settings
from trading.deployment import initialize_database


@pytest.mark.anyio
async def test_management_without_terminal_does_not_expose_credentials(
    tmp_path: Path,
    market_source: OfflineMarketSource,
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html>本机交易管理</html>", encoding="utf-8")
    settings = Settings(
        data_dir=tmp_path / "data",
        static_dir=static,
        source_token="do-not-leak",
    )
    initialize_database(settings)
    app = create_app(settings, market_source=market_source)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8765",
        ) as client,
    ):
        overview = await client.get("/api/overview")
        assert overview.status_code == 200
        assert overview.json()["automation"] == {"buy": False, "sell": False}
        status = await client.get("/api/status")
        assert status.json()["terminal"]["state"] == "unavailable"
        assert status.json()["capabilities"]["management"]["available"] is True
        assert status.json()["capabilities"]["trading"]["available"] is False
        assert status.json()["deployment"]["source_credentials_configured"] is True
        assert "do-not-leak" not in status.text + overview.text
        assert "本机交易管理" in (await client.get("/status")).text
        for page in (
            "/",
            "/pools",
            "/holdings?pool=alpha",
            "/orders?stock=000001",
            "/status",
        ):
            response = await client.get(page)
            assert response.status_code == 200
            assert "本机交易管理" in response.text
        assert (await client.get("/api/missing")).status_code == 404


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_mutations_require_same_origin_and_local_host_and_client(
    tmp_path: Path,
    market_source: OfflineMarketSource,
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("管理界面", encoding="utf-8")
    settings = Settings(data_dir=tmp_path / "data", static_dir=static)
    initialize_database(settings)
    app = create_app(settings, market_source=market_source)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8765",
        ) as client,
    ):
        operation = {"request_id": "browser-001", "action": "status_check"}
        assert (await client.post("/api/operations", json=operation)).status_code == 403
        cross_origin = await client.post(
            "/api/operations",
            json=operation,
            headers={"Origin": "https://attacker.example"},
        )
        assert cross_origin.status_code == 403
        rebound = await client.get(
            "/api/status", headers={"Host": "attacker.example:8765"}
        )
        assert rebound.status_code == 403
        accepted = await client.post(
            "/api/operations",
            json=operation,
            headers={"Origin": "http://127.0.0.1:8765"},
        )
        assert accepted.status_code == 202
        operation_id = accepted.json()["operation_id"]
        progress = await client.get(f"/api/operations/{operation_id}")
        assert progress.json()["request_id"] == "browser-001"
        conflict = await client.post(
            "/api/operations",
            json={**operation, "action": "buy_check"},
            headers={"Origin": "http://127.0.0.1:8765"},
        )
        assert conflict.status_code == 409
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("192.168.1.5", 50000)),
        base_url="http://127.0.0.1:8765",
    ) as remote:
        assert (await remote.get("/api/status")).status_code == 403


@pytest.mark.anyio
async def test_pool_configuration_api_preserves_field_locations_and_versions(
    tmp_path: Path, market_source: OfflineMarketSource
) -> None:
    from test_pools import configuration

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    app = create_app(settings, market_source=market_source)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765"},
        ) as client,
    ):
        invalid = await client.put(
            "/api/pools/auction", json=configuration(polling_end="09:10")
        )
        assert invalid.status_code == 422
        assert "body.polling_end" in invalid.json()["fields"]
        saved = await client.put("/api/pools/auction", json=configuration())
        assert saved.status_code == 200
        assert saved.json()["version"] == 2
        changed = await client.put(
            "/api/pools/auction", json=configuration(sort="open_rise_desc")
        )
        assert changed.json()["version"] == 3
        assert len(changed.json()["versions"]) == 2
        assert "后续轮次" in changed.json()["effective_from"]
        listing = (await client.get("/api/pools")).json()
        assert listing["pools"][0]["pool_id"] == "auction"
        assert len(listing["sources"]) == 5
        assert (await client.get("/pools")).status_code == 200


@pytest.mark.anyio
async def test_factor_api_reports_parameter_locations_and_exposes_screening_progress(
    tmp_path: Path,
) -> None:
    from datetime import date

    from test_factors import NOW, FactorMarket
    from test_pools import configuration, response

    settings = Settings(data_dir=tmp_path / "data", source_token="fixture-credential")
    initialize_database(settings)
    app = create_app(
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
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765"},
        ) as client,
    ):
        invalid = await client.put(
            "/api/pools/auction",
            json=configuration(
                factors=[
                    {
                        "factor_id": "volume_ratio",
                        "enabled": True,
                        "parameters": {"period": 2},
                    }
                ]
            ),
        )
        assert invalid.status_code == 422
        assert "body.factors.0.parameters.threshold" in invalid.json()["fields"]
        assert len((await client.get("/api/pools")).json()["factors"]) == 7
        await client.put(
            "/api/pools/auction",
            json=configuration(
                factors=[
                    {
                        "factor_id": "yesterday_change",
                        "enabled": True,
                        "parameters": {"threshold": 10},
                    }
                ]
            ),
        )
        for action in ("pull_candidates", "screen_candidates"):
            accepted = await client.post(
                "/api/operations",
                json={"request_id": action, "action": action, "target_id": "auction"},
            )
            app.state.runtime.tasks.wait()
            assert (
                await client.get(f"/api/operations/{accepted.json()['operation_id']}")
            ).json()["status"] == "completed"
        result = (await client.get("/api/pools/auction")).json()["screening"]
        assert result["trading_date"] == date(2026, 11, 13).isoformat()
        assert result["results"][0]["factors"][0]["value"] == "10.0"


@pytest.mark.anyio
async def test_concrete_reconciliation_and_scoped_resume_api_keep_audit(
    tmp_path: Path, market_source: OfflineMarketSource
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    app = create_app(settings, market_source=market_source)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765"},
        ) as client,
    ):
        result = await client.post(
            "/api/orders/reconcile",
            json={
                "request_id": "manual-missing",
                "order_id": "missing",
                "contract_no": "123",
                "trading_date": "2026-11-13",
                "final_status": "cancelled",
                "filled_quantity": 0,
                "filled_amount_yuan": "0",
                "filled_fee_yuan": "0",
                "pool_id": "a",
                "pool_quantity": 0,
                "source": "人工核实",
            },
        )
        assert result.status_code == 200 and result.json()["status"] == "failed"
        assert (await client.get("/api/orders")).json()["reconciliations"][0][
            "request_id"
        ] == "manual-missing"
        invalid = await client.post(
            "/api/recovery/resume", json={"request_id": "invalid", "scope": "all"}
        )
        assert invalid.status_code == 422 and "body.scope" in invalid.json()["fields"]


@pytest.mark.anyio
async def test_automation_preview_evidence_and_time_recovery_are_public_local_api(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    from test_pools import TradingCalendar, configuration

    settings = Settings(data_dir=tmp_path / "automation-api")
    initialize_database(settings)
    app = create_app(
        settings,
        market_source=TradingCalendar(),
        clock=lambda: datetime(2026, 11, 13, 2, tzinfo=UTC),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8765",
        ) as client,
    ):
        headers = {"origin": "http://127.0.0.1:8765"}
        await client.put("/api/pools/a", json=configuration(), headers=headers)
        preview = (await client.get("/api/automation/preview/buy")).json()
        assert preview["pools"][0]["pool_id"] == "a"
        assert preview["blockers"]
        result = await client.post(
            "/api/automation",
            headers=headers,
            json={
                "request_id": "pending-enable",
                "side": "buy",
                "enabled": True,
                "preview_token": preview["preview_token"],
                "confirmed_pool_ids": ["a"],
            },
        )
        assert result.status_code == 409
        off = await client.post(
            "/api/automation",
            headers=headers,
            json={"request_id": "off", "side": "buy", "enabled": False},
        )
        assert off.json()["status"] == "passed"
        saved = await client.put(
            "/api/automation/settings",
            headers=headers,
            json={"sell_interval_seconds": 8, "order_tracking": False},
        )
        assert saved.json()["sell_interval_seconds"] == 8
        evidence = await client.post(
            "/api/acceptance/evidence",
            headers=headers,
            json={
                "evidence_id": "offline",
                "scope": "market",
                "key": "main",
                "item": "identity",
                "result": "passed",
                "verification": "offline",
                "version": "fixture",
                "reference": "离线样例",
                "notes": "不能作为在线市场验收",
            },
        )
        assert evidence.json()["status"] == "passed"
        listing = (await client.get("/api/acceptance")).json()
        assert listing["evidence"][0]["verification"] == "offline"
        assert not listing["markets"][0]["available"]
        invalid = await client.post(
            "/api/recovery/time",
            headers=headers,
            json={
                "request_id": "wrong-phase",
                "scope": "clock",
                "confirmed_date": "2026-11-13",
                "confirmed_phase": "lunch",
                "source": "核对阶段",
            },
        )
        assert invalid.json()["status"] == "failed"


@pytest.mark.anyio
async def test_external_reconciliation_api_repeats_audit_and_rejects_conflict(
    tmp_path: Path, market_source: OfflineMarketSource
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    app = create_app(settings, market_source=market_source)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50000)),
            base_url="http://127.0.0.1:8765",
            headers={"Origin": "http://127.0.0.1:8765"},
        ) as client,
    ):
        payload = {
            "request_id": "external-api",
            "stock_code": "000001",
            "history_start": "2026-11-13",
            "history_end": "2026-11-13",
            "source": "日常终端核对",
            "external_fills": [
                {
                    "stock_code": "000001",
                    "original_order_date": "2026-11-13",
                    "trading_date": "2026-11-13",
                    "contract_no": "manual",
                    "trade_id": "manual-fill",
                    "side": "buy",
                    "quantity": 100,
                    "amount_yuan": "1000",
                    "fee_yuan": "5",
                    "ownership": "account_external",
                }
            ],
        }
        first = await client.post("/api/orders/reconcile-external", json=payload)
        assert first.status_code == 200 and first.json()["status"] == "failed"
        assert "初始账户" in first.json()["message"]
        repeat = await client.post("/api/orders/reconcile-external", json=payload)
        assert repeat.json() == first.json()
        conflict = await client.post(
            "/api/orders/reconcile-external", json=payload | {"source": "改变原证据"}
        )
        assert conflict.status_code == 409
        view = (await client.get("/api/orders")).json()
        assert view["reconciliations"][0]["request_id"] == "external-api"
        assert view["pauses"][0]["scope"] == "stock:000001"
