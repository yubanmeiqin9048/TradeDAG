"""
通过管理 API、真实公式服务和隔离新库验证当前定义及常量试算。
"""

import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.workbench import WorkbenchRuntime
from management.workbench import create_app
from storage.workbench import DATABASE_FILE
from tests.contracts.test_workbench_storage import CommitFailure
from tests.management.test_workbench import client_for


def test_current_formula_survives_reopening_and_evaluates_explicit_parameters(tmp_path: Path) -> None:
    formula_id = str(uuid4())
    url = f"/api/formulas/{formula_id}"
    definition = {
        "name": "常量检查",
        "source": "{中文注释}\n基数:=N+2;\n结果:基数*3;",
        "parameters": [{"name": "N", "type": "integer", "default": 2, "minimum": 1, "maximum": 10}],
        "outputs": [{"name": "结果", "kind": "number"}],
    }
    with client_for(tmp_path) as client:
        response = client.put(url, json=definition)
        assert response.status_code == 200
        saved = response.json()
        assert saved["formula_id"] == formula_id
        assert saved["definition"] == definition
        trial = client.post(f"{url}/trial", json={"output": "结果", "parameters": {"N": 4}})
        assert trial.status_code == 200
        assert trial.json() == {"output": "结果", "kind": "number", "value": 18.0, "parameters": {"N": 4}}
    with client_for(tmp_path) as client:
        assert client.get(url).json() == saved
        assert client.get("/api/formulas").json()["items"] == [saved]


@pytest.mark.parametrize(
    ("source", "outputs", "code", "line", "column"),
    [
        ("结果:1;\n隐藏:DRAWLINE(1);", ["结果", "隐藏"], "unsupported_function", 2, 4),
        ("结果:1;\n隐藏:MA(C,5);", ["结果", "隐藏"], "unsupported_function", 2, 4),
        ("结果:1;\n隐藏:C;", ["结果", "隐藏"], "unsupported_input", 2, 4),
        ("结果:1;\n隐藏:未知;", ["结果", "隐藏"], "unknown_name", 2, 4),
        ("结果:甲;\n甲:=乙;\n乙:=甲;", ["结果"], "cycle", 3, 4),
        ("结果:1;\n结果:2;", ["结果"], "duplicate_name", 2, 1),
        ("结果:1;\n未声明:2;", ["结果"], "output", 2, 1),
        ("结果:1;", ["不存在"], "output", 1, 1),
        ("结果:1;\n{没有结束", ["结果"], "syntax", 2, 1),
        ("结果:1, COLORRED;", ["结果"], "syntax", 1, 5),
    ],
)
def test_invalid_save_is_located_and_preserves_current_definition(
    tmp_path: Path, source: str, outputs: list[str], code: str, line: int, column: int
) -> None:
    url = f"/api/formulas/{uuid4()}"
    definition = {"name": "有效定义", "source": "结果:7;", "outputs": [{"name": "结果", "kind": "number"}]}
    with client_for(tmp_path) as client:
        saved = client.put(url, json=definition).json()
        invalid = client.put(
            url,
            json={**definition, "source": source, "outputs": [{"name": name, "kind": "number"} for name in outputs]},
        )
        assert invalid.status_code == 422
        diagnostic = invalid.json()["diagnostic"]
        assert (diagnostic["code"], diagnostic["line"], diagnostic["column"]) == (code, line, column)
        assert diagnostic["message"]
        assert client.get(url).json() == saved


def test_presets_copy_explicit_parameters_and_archive_keeps_identity_and_content(tmp_path: Path) -> None:
    url = f"/api/formulas/{uuid4()}"
    definition = {
        "name": "预设公式",
        "source": "结果:N;",
        "parameters": [{"name": "N", "type": "integer", "default": 2, "minimum": 1, "maximum": 10}],
        "outputs": [{"name": "结果", "kind": "number"}],
    }
    with client_for(tmp_path) as client:
        client.put(url, json=definition).raise_for_status()
        assert client.put(f"{url}/presets/常用", json={"parameters": {}}).status_code == 422
        assert client.put(f"{url}/presets/常用", json={"parameters": {"N": 11}}).status_code == 422
        preset = client.put(f"{url}/presets/常用", json={"parameters": {"N": 4}})
        assert preset.status_code == 200
        copied = client.get(f"{url}/presets/常用/parameters").json()
        assert copied == {"N": 4}
        client.put(f"{url}/presets/常用", json={"parameters": {"N": 6}}).raise_for_status()
        assert client.post(f"{url}/trial", json={"output": "结果", "parameters": copied}).json()["value"] == 4
        archived = client.patch(url, json={"archived": True}).json()
        assert archived["archived"] is True
        assert client.get("/api/formulas").json()["total"] == 0
        assert client.get(f"{url}/references").json() == []
    with client_for(tmp_path) as client:
        assert client.get(url).json() == archived
        assert client.get("/api/formulas?archived=true").json()["items"] == [archived]
        assert client.get(f"{url}/presets").json()[0]["parameters"] == {"N": 6}
        assert client.get(f"{url}/presets/常用/parameters").json() == {"N": 6}
        assert client.post(f"{url}/trial", json={"output": "结果"}).json()["value"] == 2
        assert client.patch(url, json={"archived": False}).json()["archived"] is False


def test_draft_validation_and_trial_do_not_save_a_definition(tmp_path: Path) -> None:
    definition = {"name": "未保存草稿", "source": "选股:2>1;", "outputs": [{"name": "选股", "kind": "signal"}]}
    with client_for(tmp_path) as client:
        validation = client.post("/api/formulas/validate", json=definition)
        assert validation.status_code == 200
        assert validation.json()["outputs"] == definition["outputs"]
        result = client.post("/api/formulas/trial", json={"definition": definition, "output": "选股", "parameters": {}})
        assert result.status_code == 200
        assert result.json()["value"] == 1
        assert result.json()["kind"] == "signal"
        assert client.get("/api/formulas").json()["total"] == 0


def test_invalid_parameter_types_and_output_declarations_have_safe_diagnostics(tmp_path: Path) -> None:
    definition = {"name": "声明", "source": "结果:1;", "outputs": [{"name": "结果", "kind": "drawing"}]}
    with client_for(tmp_path) as client:
        invalid = client.post("/api/formulas/validate", json=definition)
        assert invalid.status_code == 422
        assert invalid.json()["diagnostic"]["field"] == "outputs.0.kind"
        assert invalid.json()["diagnostic"]["line"] == 1
        assert invalid.json()["diagnostic"]["column"] == 1
        definition["outputs"] = [{"name": "结果", "kind": "number"}]
        url = f"/api/formulas/{uuid4()}"
        client.put(url, json=definition).raise_for_status()
        invalid = client.post(f"{url}/trial", json={"output": "结果", "parameters": {"N": True}})
        assert invalid.status_code == 422
        assert invalid.json()["diagnostic"]["code"] == "request"
        assert "True" not in invalid.text
        invalid_name = client.put(f"{url}/presets/{'x' * 101}", json={"parameters": {}})
        assert invalid_name.status_code == 422


@pytest.mark.parametrize("committed", [False, True])
def test_formula_save_failure_is_reconciled_by_stable_identity_after_reopening(tmp_path: Path, committed: bool) -> None:
    runtime = WorkbenchRuntime(tmp_path)
    url = f"/api/formulas/{uuid4()}"
    definition = {"name": "原定义", "source": "结果:7;", "outputs": [{"name": "结果", "kind": "number"}]}
    updated = {**definition, "source": "结果:9;"}
    with TestClient(
        create_app(runtime),
        base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 50000),
        headers={"origin": "http://127.0.0.1:8765"},
    ) as client:
        original = client.put(url, json=definition).json()
        assert runtime.store is not None
        runtime.store.connection.close()
        connection = sqlite3.connect(
            tmp_path / DATABASE_FILE, factory=CommitFailure, isolation_level=None, check_same_thread=False
        )
        connection.committed = committed
        runtime.store.connection = connection
        failed = client.put(url, json=updated)
        assert failed.status_code == 503
        assert "driver-secret" not in failed.text
    with client_for(tmp_path) as client:
        current = client.get(url).json()
        assert current["formula_id"] == original["formula_id"]
        assert current["definition"]["source"] == ("结果:9;" if committed else "结果:7;")
        assert client.get("/api/formulas").json()["total"] == 1
