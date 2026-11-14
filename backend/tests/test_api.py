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
