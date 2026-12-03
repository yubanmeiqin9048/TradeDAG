from contracts.workflows import Graph, Node, SourceNode
from management.workbench_api import openapi_contract
from tests.test_workbench_workflows_service import _entry_graph, _finished


def _workflow(service, name):
    w = service.create(name, f"create-{name}")
    graph = Graph((Node("a", 0, 0, True, SourceNode("source", "a")),), ())
    rev = service.save(w.workflow_id, w.revision_id, _entry_graph(graph), f"save-{name}").revision_id
    service.control(w.workflow_id, "resume", f"resume-{name}")
    service.control_entry(w.workflow_id, "entry", "resume", "resume")
    return w.workflow_id, rev


def test_runs_across_workflows_newest_first_and_filtered_by_status(workflow_setup):
    service = workflow_setup[0]
    runs = []
    for name in ("甲", "乙"):
        wid, rev = _workflow(service, name)
        runs.append(_finished(service, service.trigger(wid, "entry", rev, f"t-{name}").run_id))
    page = service.list_all_runs()
    assert page.total == 2 and [r.run_id for r in page.items] == [runs[1].run_id, runs[0].run_id]
    status = runs[0].status
    assert service.list_all_runs(status).total == sum(r.status == status for r in runs)
    assert service.list_all_runs("interrupted").total == 0
    assert service.list_all_runs(None, 1, 1).items == (page.items[1],)


def test_contract_lists_cross_workflow_runs_with_status_filter():
    op = openapi_contract()["paths"]["/api/workbench/runs"]["get"]
    assert op["operationId"] == "list_all_runs"
    assert {p["name"] for p in op["parameters"]} == {"offset", "limit", "status"}
