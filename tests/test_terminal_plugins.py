"""
通过宿主 HTTP 边界验证旧配置恢复、未知委托与预占保留。
"""

from fastapi.testclient import TestClient

from app.host import open_workbench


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
        s.window.identity = lambda ctx: "test"
        assert s.call("POST", "terminal/connect")["state"] == "available"
        assert s.call("GET", f"units/{unit}") == before
        s.window.identity = lambda ctx: "other"
        assert s.http.post("terminal/connect", headers={"Idempotency-Key": "other"}).status_code == 503
        assert s.window.commands == []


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
