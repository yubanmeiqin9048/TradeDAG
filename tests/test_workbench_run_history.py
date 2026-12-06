"""
通过离线宿主的公开接口核对重开后的轮次、画布与公式依据。
"""

from pathlib import Path
from unittest.mock import patch

from tests.test_workbench_entry_journeys import edge, node
from tests.test_workbench_journeys import Scene, source


def test_history_keeps_original_revision_formula_and_members_after_reopen(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "live")
    with scene.open() as s:
        w = s.call("POST", "workflows", {"name": "双入口历史"})
        workflow_path = f"workflows/{w['workflow_id']}"
        revisions = workflow_path + "/revisions"
        use = s.formula("1")
        shared = node("shared", source("auction_long"))
        sort = node(
            "sort",
            {"kind": "sort", "method": "single", "terms": [{"use": use, "direction": "descending", "weight": 1}]},
        )
        first = node("first", {"kind": "trigger", "name": "原入口"})
        second = node("second", {"kind": "trigger", "name": "另一入口"})
        graph = {
            "nodes": [first, second, shared, sort],
            "edges": [
                edge("first", "shared", "start"),
                edge("second", "shared", "start"),
                edge("shared", "sort", "data"),
            ],
        }
        original = s.call("POST", revisions, {"graph": graph, "expected_revision_id": w["revision_id"]})
        s.call("POST", workflow_path + "/resume")
        s.call("POST", workflow_path + "/entries/first/resume")
        first_run = s.call("POST", workflow_path + "/entries/first/runs", {"revision_id": original["revision_id"]})
        s.wait_run(first_run["run_id"])

        s.formula("2")
        current = s.call(
            "POST",
            revisions,
            {
                "expected_revision_id": original["revision_id"],
                "graph": {"nodes": [second, shared, sort], "edges": graph["edges"][1:]},
            },
        )
        s.call("POST", workflow_path + "/entries/second/resume")
        second_run = s.call("POST", workflow_path + "/entries/second/runs", {"revision_id": current["revision_id"]})
        s.wait_run(second_run["run_id"])

    with scene.open() as s, patch.object(scene.window, "identity", wraps=scene.window.identity) as terminal_read:
        assert s.call("POST", "account/refresh")["complete"]
        terminal_read.reset_mock()
        source_reads = list(scene.requests)
        market_reads = list(scene.market_capability.calls)
        assert [e["entry_id"] for e in s.call("GET", workflow_path + "/entries")["items"]] == ["second"]
        listed = s.call("GET", workflow_path + "/runs")["items"]
        assert {(r["entry_id"], r["revision_id"]) for r in listed} == {
            ("first", original["revision_id"]),
            ("second", current["revision_id"]),
        }
        for run, rev, value in [(first_run, original, 1), (second_run, current, 2)]:
            run_path = f"runs/{run['run_id']}"
            history = s.call("GET", run_path)
            assert (history["entry_id"], history["revision_id"]) == (run["entry_id"], rev["revision_id"])
            assert s.call("GET", f"{revisions}/{history['revision_id']}") == {
                "workflow_id": w["workflow_id"],
                "revision_id": rev["revision_id"],
                "graph": rev["graph"],
            }
            results = s.call("GET", run_path + "/results")["items"]
            assert {r["node_id"] for r in results} == set(history["node_ids"]) == {"shared", "sort"}
            result = next(r for r in results if r["node_id"] == "sort")
            (snapshot_id,) = result["snapshot_ids"]
            snapshot = s.call("GET", f"snapshots/{snapshot_id}")
            assert (snapshot["run_id"], snapshot["definition"]["text"]) == (run["run_id"], f"值:{value};")
            members = s.call("GET", f"results/{result['result_id']}/members?offset=1&limit=1")
            assert members["total"] == 2
            assert members["items"][0]["outputs"] == {snapshot_id: {"值": value}}

        other = s.call("POST", "workflows", {"name": "其他工作流"})
        missing = s.http.get(f"{revisions}/{other['revision_id']}")
        assert missing.status_code == 404
        failure = missing.json()
        assert failure["code"] == "not_found" and "修订" in failure["message"]
        assert (failure["workflow_id"], failure["revision_id"]) == (w["workflow_id"], other["revision_id"])
        assert scene.requests == source_reads and not scene.window.commands
        assert scene.market_capability.calls == market_reads
        terminal_read.assert_not_called()
