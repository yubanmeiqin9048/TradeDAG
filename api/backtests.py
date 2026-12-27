"""
历史回测与画布回放集中式 HTTP 路由。
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from api.forms import CanvasReplayRequest
from backtest.replay import CanvasReplayManager
from contracts.backtest import (
    CanvasReplayDeleteResult,
    CanvasReplayRunDetail,
    CanvasReplaySessionSummary,
)
from contracts.common import Page, PositionKey, Security
from contracts.trace import RunStockTrace
from contracts.workflows import Member, MemberTrace, PortResult

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]


async def _canvas_replay(request: Request) -> CanvasReplayManager:
    return request.app.state.canvas_replay


type CanvasReplayDep = Annotated[CanvasReplayManager, Depends(_canvas_replay)]

router = APIRouter(prefix="/api/workbench", tags=["Backtest"])


@router.post("/workflows/{workflow_id}/replay", operation_id="start_canvas_replay")
def start_canvas_replay(
    manager: CanvasReplayDep,
    workflow_id: str,
    body: CanvasReplayRequest,
) -> CanvasReplaySessionSummary:
    return manager.run_replay(
        workflow_id,
        start_date=body.start_date,
        end_date=body.end_date,
        source_kind=body.source_kind,
        graph=body.graph,
        revision_id=body.revision_id,
        session_id=body.session_id,
        unit_overrides=body.unit_overrides,
        manual_schedules=body.manual_schedules,
        matching=body.matching,
        approximations=body.approximations,
    )


@router.get("/workflows/{workflow_id}/replay/{session_id}", operation_id="get_canvas_replay")
def get_canvas_replay(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
) -> CanvasReplaySessionSummary:
    return manager.get_summary(workflow_id, session_id)


@router.delete("/workflows/{workflow_id}/replay/{session_id}", operation_id="delete_canvas_replay")
def delete_canvas_replay(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
) -> CanvasReplayDeleteResult:
    return manager.delete_session(workflow_id, session_id)


@router.get("/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}", operation_id="get_canvas_replay_run")
def get_canvas_replay_run(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
) -> CanvasReplayRunDetail:
    return manager.get_run_detail(workflow_id, session_id, run_id)


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}",
    operation_id="canvas_replay_port_result",
)
def canvas_replay_port_result(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    node_id: str,
    port_id: str,
) -> PortResult:
    return manager.port_result(workflow_id, session_id, run_id, node_id, port_id)


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/members",
    operation_id="canvas_replay_port_members",
)
def canvas_replay_port_members(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    node_id: str,
    port_id: str,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    return manager.port_members(workflow_id, session_id, run_id, node_id, port_id, offset=offset, limit=limit)


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members",
    operation_id="canvas_replay_port_skipped_members",
)
def canvas_replay_port_skipped_members(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    node_id: str,
    port_id: str,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    return manager.port_members(
        workflow_id,
        session_id,
        run_id,
        node_id,
        port_id,
        offset=offset,
        limit=limit,
        skipped=True,
    )


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/trace",
    operation_id="trace_canvas_replay_run_stock",
)
def trace_canvas_replay_run_stock(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    query: Annotated[str, Query(min_length=1, description="按证券代码或证券简称检索")],
) -> RunStockTrace:
    return manager.trace_run_stock(workflow_id, session_id, run_id, query)


@router.get(
    "/workflows/{workflow_id}/replay/{session_id}/runs/{run_id}/member-trace",
    operation_id="canvas_replay_member_trace",
)
def canvas_replay_member_trace(
    manager: CanvasReplayDep,
    workflow_id: str,
    session_id: str,
    run_id: str,
    market: Literal["SH", "SZ"],
    code: str,
    unit_id: str | None = None,
) -> MemberTrace:
    sec = Security(market, code)
    subject = PositionKey(unit_id, sec) if unit_id else sec
    return manager.member_trace(workflow_id, session_id, run_id, subject)
