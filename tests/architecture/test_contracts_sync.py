from __future__ import annotations

import json
import re
from pathlib import Path

from tests.support.scenes import Scene
from tradedag.formula.builtins import BUILTIN_FORMULAS
from tradedag.formula.language import ARITY, CURRENT, FACTS, HISTORY, POSITION, SERIES_FUNCTIONS, STATIC_FIELDS
from tradedag.http.openapi import field_catalog_contract, openapi_contract
from tradedag.http.routes.overview import _FIFO_TOPICS, _FUNNEL_TOPICS
from tradedag.http.routes.workflows import field_catalog
from tradedag.kernel.types import CHANGE_TOPICS, security_rules_catalog
from tradedag.workflow.fields import (
    ADVICE_FIELD_SPECS,
    BUILTIN_EXPRESSION_FIELD_MAP,
    EVENT_FIELD_SPECS,
    FIELD_REGISTRY,
    MARKET_FIELD_SPECS,
    OPEN_ORDER_FIELD_SPECS,
    POSITION_FIELD_SPECS,
    SORT_FIELD_SPECS,
    SOURCE_FIELD_SPECS,
    TRADE_FIELD_SPECS,
    UNIT_FIELD_SPECS,
    WATCHLIST_FIELD_SPECS,
)
from tradedag.workflow.models import trade_rules_catalog

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_field_catalog_endpoint_matches_backend_contract() -> None:
    response = field_catalog().model_dump(mode="json")
    assert response == field_catalog_contract()


def test_web_openapi_matches_backend_contract_when_generated() -> None:
    openapi_path = REPO_ROOT / "web" / "openapi.json"
    if not openapi_path.exists():
        return
    generated = json.loads(openapi_path.read_text(encoding="utf-8"))
    assert generated == openapi_contract()


def test_overview_sse_topics_match_backend_cache_keys() -> None:
    queries_ts = (REPO_ROOT / "web" / "src" / "shared" / "api" / "queries.ts").read_text(encoding="utf-8")

    def extract_topics(const_name: str) -> set[str]:
        match = re.search(rf"export const {const_name}:[^=]*=\s*\[([^\]]+)\]", queries_ts)
        assert match is not None, f"未在 web/src/shared/api/queries.ts 找到 {const_name}"
        return set(re.findall(r'"([^"]+)"', match.group(1)))

    assert extract_topics("OVERVIEW_TOPICS") == set(_FUNNEL_TOPICS)
    assert extract_topics("OVERVIEW_DETAIL_TOPICS") == set(_FIFO_TOPICS)


def test_field_catalog_exports_complete_language_rules_and_registry() -> None:
    payload = field_catalog().model_dump(mode="json")
    language = payload["language"]
    assert {item["name"] for item in language["functions"]} == set(ARITY)
    assert set(language["series_functions"]) == set(SERIES_FUNCTIONS)
    assert language["keywords"]
    assert len(language["snippets"]) == 12
    assert tuple(payload["change_topics"]) == CHANGE_TOPICS
    assert payload["security_rules"] == security_rules_catalog()
    assert payload["trade_rules"] == trade_rules_catalog()
    assert len(payload["node_types"]) == 15
    assert all("default_config" in item for item in payload["node_types"])
    assert "schedules" in payload["node_templates"]
    assert all(f.builtin for f in BUILTIN_FORMULAS)

    all_static_specs = (
        *MARKET_FIELD_SPECS,
        *SOURCE_FIELD_SPECS,
        *ADVICE_FIELD_SPECS,
        *WATCHLIST_FIELD_SPECS,
        *UNIT_FIELD_SPECS,
        *POSITION_FIELD_SPECS,
        *TRADE_FIELD_SPECS,
        *OPEN_ORDER_FIELD_SPECS,
        *SORT_FIELD_SPECS,
        *EVENT_FIELD_SPECS,
    )
    assert len(FIELD_REGISTRY) == len(all_static_specs)
    for spec in all_static_specs:
        key = (spec.namespace, spec.field)
        assert key in FIELD_REGISTRY
        assert FIELD_REGISTRY[key] is spec
        assert callable(spec.evaluate)


def test_market_field_tokens_exist_in_formula_language() -> None:
    supported_tokens = set(HISTORY) | set(CURRENT) | set(FACTS) | set(STATIC_FIELDS)
    missing = [spec.expression_token for spec in MARKET_FIELD_SPECS if spec.expression_token not in supported_tokens]
    assert not missing, f"行情静态字段表达式标识符未在 tradedag/formula/language.py 中注册: {missing}"


def test_non_market_static_fields_registered_for_expressions() -> None:
    non_market = (
        *SOURCE_FIELD_SPECS,
        *ADVICE_FIELD_SPECS,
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
                                                "field": "change_rate",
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
                                                "field": "change_rate",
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
