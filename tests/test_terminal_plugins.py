"""
通过宿主 HTTP 边界验证插件缺失时仍可编辑，账户读取不会伪装成空账户。
"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench


def test_missing_plugin_keeps_workbench_available(tmp_path, monkeypatch):
    monkeypatch.setattr("importlib.metadata.entry_points", lambda **kwargs: ())
    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        terminal = http.get("/api/workbench/terminal")
        assert terminal.status_code == 200
        assert terminal.json()["state"] == "limited"
        assert terminal.json()["plugins"] == []
        assert http.get("/api/workbench/formulas").json()["total"] == 23
        assert http.get("/api/workbench/account").status_code == 503


@pytest.mark.parametrize("failure", ["load", "version", "duplicate"])
def test_broken_plugin_is_visible_without_preventing_startup(tmp_path, monkeypatch, failure):
    from trading_terminal_xiadan.plugin import XiadanPlugin

    plugin = XiadanPlugin()
    if failure == "version":
        plugin.api_version = 99

    def load():
        if failure == "load":
            raise RuntimeError("private-configuration")
        return plugin

    entry = SimpleNamespace(name="xiadan", load=load)
    monkeypatch.setattr(
        "importlib.metadata.entry_points", lambda **kwargs: (entry,) * (2 if failure == "duplicate" else 1)
    )
    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        result = http.get("/api/workbench/terminal")
        assert result.json()["state"] == "limited"
        assert all(not plugin["available"] for plugin in result.json()["plugins"])
        assert "private-configuration" not in result.text
        assert http.get("/api/workbench/formulas").status_code == 200


def test_legacy_configuration_reconnects_and_preserves_unit_after_restart(tmp_path):
    import json

    from tests.test_workbench_journeys import Scene

    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("原单元", "2005")
        before = s.call("GET", f"units/{unit}")
        backup = s.call("POST", "backups")["backup_id"]
        s.call("POST", f"backups/{backup}/verify")
    path = scene.path / "workbench.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document.pop("terminal")
    path.write_text(json.dumps(document), encoding="utf-8")
    with scene.open() as s:
        view = s.call("GET", "terminal")
        assert view["configuration"] == {
            "plugin_id": "xiadan",
            "values": {"path": str(tmp_path / "xiadan.exe"), "account_id": "test"},
        }
        s.window.identity = lambda ctx: (_ for _ in ()).throw(RuntimeError("尚未登录"))
        assert s.http.post("terminal/connect", headers={"Idempotency-Key": "first"}).status_code == 503
        from trading_terminal_xiadan.win32 import QueryIdentity

        s.window.identity = lambda ctx: QueryIdentity("test")
        assert s.call("POST", "terminal/connect")["state"] == "available"
        assert s.call("GET", f"units/{unit}") == before
        s.window.identity = lambda ctx: QueryIdentity("other")
        assert s.http.post("terminal/connect", headers={"Idempotency-Key": "other"}).status_code == 503
        assert s.window.commands == []


def test_installed_entry_point_and_dynamic_configuration_survive_restart(tmp_path, monkeypatch):
    from trading_terminal_api.plugin import ConfigField
    from trading_terminal_xiadan.plugin import XiadanPlugin, XiadanSession

    from tests.test_workbench_execution import Clock
    from tests.test_workbench_xiadan import Control

    clock = Clock()
    control = Control(clock)

    class DemoPlugin(XiadanPlugin):
        plugin_id = "demo"
        name = "测试插件"
        fields: tuple[ConfigField, ...] = (
            ConfigField("venue", "营业部", "text", "营业部名称"),
            ConfigField("count", "次数", "integer", "整次数"),
            ConfigField("enabled", "启用", "boolean", "是否启用"),
            ConfigField("mode", "模式", "choice", "选择模式", choices=("A", "B")),
        )

        def validate(self, config):
            if config["venue"] != "示例":
                raise ValueError("private-value")

        def create(self, config, clock):
            return XiadanSession("test", clock, control=control)

    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        assert any(
            p["plugin_id"] == "xiadan" and p["available"] for p in http.get("/api/workbench/terminal").json()["plugins"]
        )
    entry = SimpleNamespace(name="demo", load=DemoPlugin)
    monkeypatch.setattr("importlib.metadata.entry_points", lambda **kwargs: (entry,))
    base = "http://127.0.0.1:9001"
    configuration = {"plugin_id": "demo", "values": {"venue": "示例", "count": 2, "enabled": False, "mode": "A"}}
    for restart in (False, True):
        with (
            open_workbench(tmp_path, port=9001, clock=clock) as app,
            TestClient(
                app,
                base_url=base + "/api/workbench/",
                client=("127.0.0.1", 3214),
                headers={"Origin": base, "Idempotency-Key": "configure"},
            ) as http,
        ):
            if restart:
                view = http.get("terminal").json()
                assert view["configuration"] == configuration and not view["restart_required"]
                assert http.post("terminal/connect").json()["state"] == "available"
            else:
                bad = {"plugin_id": "demo", "values": {**configuration["values"], "venue": "private-value"}}
                response = http.put("terminal", json=bad)
                assert response.status_code == 422 and "private-value" not in response.text
                assert http.put("terminal", json=configuration).json()["restart_required"] is True
                assert http.post("terminal/connect").status_code == 409
                assert http.put("terminal", json=configuration).status_code == 200
                changed = {"plugin_id": "demo", "values": {**configuration["values"], "count": 3}}
                assert http.put("terminal", json=changed).status_code == 409
                assert http.put("terminal", json=changed, headers={"Idempotency-Key": "second"}).status_code == 200
                replay = http.put("terminal", json=configuration)
                assert replay.json()["configuration"] == configuration
                assert http.get("terminal").json()["configuration"] == changed
                http.put("terminal", json=configuration, headers={"Idempotency-Key": "third"})
                assert http.post("backups").status_code == 200


def test_unknown_send_preserves_reservation_through_reconnect_and_missing_plugin(tmp_path, monkeypatch):
    from tests.test_workbench_journeys import Scene, source, trade

    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        unit = s.setup_unit("原单元", "6000")
        workflow = s.graph({"source": source("morning_star"), "buy": trade(unit)}, [("source", "buy")])
        s.run(*workflow)
        plan = s.call("GET", "plans")["items"][0]
        send = s.window.send

        def lost_reply(command, context):
            send(command, context)
            raise TimeoutError("已发送但回报丢失")

        monkeypatch.setattr(s.window, "send", lost_reply)
        order = s.call("POST", f"plans/{plan['plan_id']}/confirm")
        assert order["external_order_id"] is None and order["termination"] == "unknown"
        reserves = s.call("GET", "reservations")["items"]
        assert reserves
        assert s.call("POST", "terminal/connect")["state"] == "available"
        assert s.call("POST", f"plans/{plan['plan_id']}/confirm")["order_id"] == order["order_id"]
        assert s.call("GET", "reservations")["items"] == reserves
    with (
        open_workbench(scene.path, port=9001, clock=scene.clock, client=scene.sdk, terminal_plugins=()) as app,
        TestClient(app, base_url="http://127.0.0.1:9001/api/workbench/", client=("127.0.0.1", 3214)) as http,
    ):
        assert http.get("terminal").json()["state"] == "limited"
        assert http.get("reservations").json()["items"] == reserves
        assert http.get(f"orders/{order['order_id']}").json()["termination"] == "unknown"
    with scene.open() as s:
        s.call("POST", "terminal/connect")
        assert s.call("GET", "reservations")["items"] == reserves
    assert len(scene.window.commands) == 1
