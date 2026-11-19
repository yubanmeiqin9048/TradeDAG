"""
终端状态是只读诊断，不使用聚合验收结论，也不把过期资金当作当前资金。
"""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from contracts.core import OperationAction, OperationRequest
from contracts.terminal import TerminalFeature
from tests.core.test_buying import buying_scenario
from tests.management.test_api import http_client


def test_orders_report_query_capabilities_without_requiring_both_trade_sides(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(
            replace(item, available=item.feature != TerminalFeature.SELL) for item in capabilities().features
        ),
    )
    try:
        client = http_client(scenario.application())
        terminal = client.get("/api/orders").json()["terminal"]
        assert "accepted" not in terminal
        assert terminal["query_available"] is True
        assert any(item["feature"] == "sell" and not item["available"] for item in terminal["features"])
        assert "验收" not in terminal["message"]
    finally:
        storage.close()


def test_expired_account_does_not_erase_last_success_or_supply_spendable_cash(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    try:
        core.submit(OperationRequest("diagnostic-buy", "pool-1", OperationAction.BUY))
        core.run_next()
        client = http_client(core)
        fresh = client.get("/api/status").json()["terminal"]
        assert fresh["last_success"] is not None
        assert fresh["account_fresh"] is True
        scenario.clock.current += timedelta(seconds=6)
        scenario.clock.seconds += 6
        expired = client.get("/api/status").json()["terminal"]
        assert expired["last_success"] == fresh["last_success"]
        assert expired["account_fresh"] is False
        assert expired["available_cash_yuan"] is None
        assert core.get_management().account is None
    finally:
        storage.close()


def test_market_status_reports_cache_not_a_global_admission_gate(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    try:
        client = http_client(scenario.application())
        market = client.get("/api/status").json()["capabilities"]["markets"]
        assert market["available"] is False
        assert "缓存" in market["message"] and "按需" in market["message"]
    finally:
        storage.close()
