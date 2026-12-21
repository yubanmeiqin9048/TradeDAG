from __future__ import annotations

import json
from pathlib import Path

from api.application import field_catalog_contract, openapi_contract
from api.workflows import field_catalog
from contracts.common import CHANGE_TOPICS, security_rules_catalog
from contracts.workflows import trade_rules_catalog
from factors.builtin_formulas import BUILTIN_FORMULA_PREFIX
from factors.language import ARITY, CURRENT, FACTS, HISTORY, POSITION, SERIES_FUNCTIONS
from scheduler.fields import (
    BUILTIN_EXPRESSION_FIELD_MAP,
    EVENT_FIELD_SPECS,
    MARKET_FIELD_SPECS,
    OPEN_ORDER_FIELD_SPECS,
    POSITION_FIELD_SPECS,
    SORT_FIELD_SPECS,
    SOURCE_FIELD_SPECS,
    TRADE_FIELD_SPECS,
    UNIT_FIELD_SPECS,
    WATCHLIST_FIELD_SPECS,
)
from tests.test_trading_journeys import Scene

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_field_catalog_endpoint_matches_backend_contract() -> None:
    response = field_catalog().model_dump(mode="json")
    assert response == field_catalog_contract()


def test_web_openapi_matches_backend_contract() -> None:
    committed = json.loads((REPO_ROOT / "web" / "openapi.json").read_text(encoding="utf-8"))
    assert committed == openapi_contract()


def test_field_catalog_exports_complete_language_and_rules() -> None:
    payload = field_catalog().model_dump(mode="json")
    language = payload["language"]
    assert {item["name"] for item in language["functions"]} == set(ARITY)
    assert set(language["series_functions"]) == set(SERIES_FUNCTIONS)
    assert language["keywords"]
    assert tuple(payload["change_topics"]) == CHANGE_TOPICS
    assert payload["security_rules"] == security_rules_catalog()
    assert payload["trade_rules"] == trade_rules_catalog()
    assert payload["builtin_formula_prefix"] == BUILTIN_FORMULA_PREFIX


def test_market_field_tokens_exist_in_formula_language() -> None:
    supported_tokens = set(HISTORY) | set(CURRENT) | set(FACTS)
    missing = [spec.expression_token for spec in MARKET_FIELD_SPECS if spec.expression_token not in supported_tokens]
    assert not missing, f"行情静态字段表达式标识符未在 factors/language.py 中注册: {missing}"


def test_non_market_static_fields_registered_for_expressions() -> None:
    non_market = (
        *SOURCE_FIELD_SPECS,
        *WATCHLIST_FIELD_SPECS,
        *UNIT_FIELD_SPECS,
        *POSITION_FIELD_SPECS,
        *TRADE_FIELD_SPECS,
        *OPEN_ORDER_FIELD_SPECS,
        *SORT_FIELD_SPECS,
        *EVENT_FIELD_SPECS,
    )
    unmapped = [
        f"{spec.namespace}:{spec.field}({spec.expression_token})"
        for spec in non_market
        if spec.expression_token not in BUILTIN_EXPRESSION_FIELD_MAP and spec.expression_token not in POSITION
    ]
    assert not unmapped, f"静态业务字段未注册到表达式变量或语言持仓表: {unmapped}"


def test_inspect_endpoint_collects_multiple_issues_and_warnings(tmp_path: Path) -> None:
    with Scene(tmp_path).open() as s:
        wf = s.call("POST", "workflows", {"name": "检查接口测试"})
        wid = wf["workflow_id"]
        unit = s.call("POST", "units", {"name": "单元一", "environment": "live", "max_holdings": 5})
        uid = unit["unit_id"]

        graph = {
            "nodes": [
                {
                    "node_id": "trg",
                    "name": "",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "pos",
                    "name": "",
                    "x": 160,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "positions", "unit_ids": [uid]},
                },
                {
                    "node_id": "rt",
                    "name": "",
                    "x": 320,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "route",
                        "match_mode": "exclusive",
                        "show_other": True,
                        "show_incomputable": True,
                        "unit_ids": [],
                        "rules": [
                            {
                                "port_id": "r10",
                                "name": "涨幅10%",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "market",
                                                "field": "change_pct",
                                                "unit_scope": "current",
                                            },
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 0.1, "unit": "percent"},
                                            },
                                        }
                                    ],
                                },
                            },
                            {
                                "port_id": "r20",
                                "name": "涨幅20%",
                                "custom_name": True,
                                "pass_mode": "every_match",
                                "condition": {
                                    "kind": "group",
                                    "combine": "all",
                                    "items": [
                                        {
                                            "kind": "compare",
                                            "left": {
                                                "kind": "field",
                                                "namespace": "market",
                                                "field": "change_pct",
                                                "unit_scope": "current",
                                            },
                                            "comparison": {
                                                "operator": "ge",
                                                "threshold": {"kind": "constant", "value": 0.2, "unit": "percent"},
                                            },
                                        }
                                    ],
                                },
                            },
                        ],
                    },
                },
                {
                    "node_id": "cnl",
                    "name": "",
                    "x": 520,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "cancel",
                        "unit_scope": "inherit",
                        "unit_ids": [],
                        "side": None,
                        "scope": "current_workflow",
                    },
                },
                {
                    "node_id": "bad_src",
                    "name": "",
                    "x": 160,
                    "y": 160,
                    "enabled": True,
                    "config": {"kind": "source", "plugin_id": "", "strategy_id": ""},
                },
            ],
            "edges": [
                {
                    "edge_id": "e1",
                    "kind": "start",
                    "source_node_id": "trg",
                    "source_port_id": "start",
                    "target_node_id": "pos",
                    "target_port_id": "start",
                },
                {
                    "edge_id": "e2",
                    "kind": "data",
                    "source_node_id": "pos",
                    "source_port_id": "out",
                    "target_node_id": "rt",
                    "target_port_id": "in",
                },
                {
                    "edge_id": "e3",
                    "kind": "data",
                    "source_node_id": "rt",
                    "source_port_id": "incomputable",
                    "target_node_id": "cnl",
                    "target_port_id": "in",
                },
            ],
        }

        res = s.call("POST", f"workflows/{wid}/inspect", graph)
        assert res["valid"] is False
        issue_nodes = {item["node_id"] for item in res["issues"]}
        assert "cnl" in issue_nodes
        assert "bad_src" in issue_nodes
        assert any(w["kind"] == "shadowed" and w["node_id"] == "rt" and w["port_id"] == "r20" for w in res["warnings"])
