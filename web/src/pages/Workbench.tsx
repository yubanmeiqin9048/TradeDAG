import { useCallback, useEffect, useMemo, useState } from "react";
import { api, newKey, ProblemError } from "../api/client";
import type {
  Batch,
  BookedFill,
  FormulaDefinition,
  Graph,
  GraphInput,
  Member,
  NodeConfig,
  NodeResult,
  NodeType,
  Order,
  OrderEvidence,
  Page,
  Plan,
  Revision,
  Run,
  Strategy,
  Unit,
  Workflow,
} from "../api/types";
import { go, useRoute } from "../lib/route";
import { useUnsavedGuard } from "../lib/guard";
import { useHotkeys } from "../lib/hotkeys";
import { useAsync, useCommand, useNow } from "../lib/useAsync";
import {
  errorMessage,
  formatDateTime,
  formatMoney,
  formatPrice,
  formatRemaining,
  formatShares,
  secondsUntil,
  shortId,
} from "../lib/format";
import {
  Button,
  ConfirmDialog,
  Dialog,
  EmptyState,
  ErrorState,
  IconButton,
  Kv,
  Notice,
  StatusPill,
  Switch,
  TableSkeleton,
  cx,
  useToast,
} from "../components/ui";
import { Icon } from "../components/Icon";
import { confirmBodyClass, deckInspectorClass, fieldHintClass, inputClass, sideTitleClass } from "../lib/styles";
import { Canvas } from "./workbench/Canvas";
import { NodeInspector } from "./workbench/NodeInspector";
import { Dock, type DockModel, type OutputLabel } from "./workbench/Dock";
import { NameDialog, SnapshotDialog } from "./workbench/Dialogs";
import { EvidenceDialog } from "./workbench/EvidenceDialog";
import { ScheduleEditor } from "./workbench/ScheduleEditor";
import {
  connectIssue,
  graphBounds,
  newNodeConfig,
  planText,
  planTone,
  runTone,
} from "./workbench/helpers";

type NameMode = "create" | "rename" | "copy";

const EMPTY_GRAPH: Graph = {
  nodes: [],
  edges: [],
  windows: [],
  interval_seconds: null,
  daily_times: [],
  run_seconds: 300,
  result_seconds: 60,
  plan_seconds: 60,
};

// 运行台网格：左栏工作流列表、中间画布、右侧检查器，底部轮次证据坞；窄屏收起检查器为覆盖层。
const DECK =
  "group grid h-full min-h-0 grid-cols-[236px_minmax(0,1fr)_332px] grid-rows-[minmax(0,1fr)_300px] " +
  "[grid-template-areas:'list_main_insp'_'list_dock_dock'] " +
  "max-[1439px]:grid-cols-[220px_minmax(0,1fr)_300px] " +
  "max-[1359px]:grid-cols-[220px_minmax(0,1fr)] max-[1359px]:[grid-template-areas:'list_main'_'list_dock']";
const DECK_DOCK = "flex min-h-0 flex-col border-t border-line bg-panel [grid-area:dock]";
const INSP_HEAD =
  "flex h-11 flex-none items-center justify-between gap-2 border-b border-line px-3 [&_h2]:min-w-0 [&_h2]:truncate [&_h2]:text-base [&_h2]:font-semibold";
const INSP_BODY = "flex min-h-0 flex-1 flex-col gap-3 overflow-auto p-3";
const EMPTY_BOX = "px-4 py-7 text-center text-muted";
const EMPTY_TEXT = "mx-auto mt-1 max-w-[44ch] text-[11.5px] leading-[1.55]";
const ACTION_ITEM =
  "flex items-start gap-2.5 rounded-md border border-line bg-panel p-2.5 text-left hover:border-primary hover:bg-primary-soft " +
  "[&>span]:flex [&>span]:flex-col [&>span]:gap-0.5 [&_b]:text-body [&_b]:font-semibold [&_small]:text-[10.5px] [&_small]:text-muted";

function findSpot(graph: Graph): { x: number; y: number } {
  for (let row = 0; row < 8; row += 1) {
    for (let column = 0; column < 8; column += 1) {
      const x = 40 + column * 160;
      const y = 40 + row * 110;
      if (!graph.nodes.some((node) => Math.abs(node.x - x) < 140 && Math.abs(node.y - y) < 90)) {
        return { x, y };
      }
    }
  }
  return { x: 40 + graph.nodes.length * 160, y: 40 };
}

function runStatusText(status: Run["status"]): string {
  return status === "running"
    ? "运行中"
    : status === "succeeded"
      ? "已完成"
      : status === "partial"
        ? "部分完成"
        : status === "failed"
          ? "失败"
          : status === "timed_out"
            ? "超时"
            : "已中断";
}

export function WorkbenchPage() {
  const route = useRoute();
  const toast = useToast();
  const now = useNow(1000);
  const [search, setSearch] = useState("");
  const [draft, setDraft] = useState<Graph | null>(null);
  const [dirty, setDirty] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [inspOpen, setInspOpen] = useState(false);
  const [selectedEdge, setSelectedEdge] = useState<string | null>(null);
  const [snapshotId, setSnapshotId] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [nameMode, setNameMode] = useState<NameMode | null>(null);
  const [actionsOpen, setActionsOpen] = useState(false);
  const [deleteNodeId, setDeleteNodeId] = useState<string | null>(null);
  const [triggerOpen, setTriggerOpen] = useState(false);
  const [authorizeOpen, setAuthorizeOpen] = useState(false);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [confirmPlanOpen, setConfirmPlanOpen] = useState(false);
  const [cancelOrderOpen, setCancelOrderOpen] = useState(false);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [pendingWorkflow, setPendingWorkflow] = useState<string | null>(null);
  // 丢弃整张草稿前的确认：revert 回到已保存修订，reload 在修订冲突后重新载入服务端修订。
  const [discardDraft, setDiscardDraft] = useState<"revert" | "reload" | null>(null);
  const [rejected, setRejected] = useState(false);
  const [ordersScope, setOrdersScope] = useState<"batch" | "all">("batch");
  const [membersVersion, setMembersVersion] = useState(0);

  const saveCommand = useCommand();
  const validateCommand = useCommand();
  const triggerCommand = useCommand();
  const workflowCommand = useCommand();
  const planCommand = useCommand();
  const orderCommand = useCommand();

  const workflows = useAsync<Page<Workflow>>(() => api.workflows.list({ limit: 100 }), []);
  const filteredWorkflows = useMemo(() => {
    const query = search.trim().toLowerCase();
    const items = workflows.data?.items ?? [];
    return query ? items.filter((workflow) => workflow.name.toLowerCase().includes(query)) : items;
  }, [search, workflows.data]);
  const fallbackId = filteredWorkflows[0]?.workflow_id;
  const selectedId = route.workflow ?? fallbackId;

  const workflow = useAsync<Workflow | undefined>(
    () => (selectedId ? api.workflows.get(selectedId) : Promise.resolve(undefined)),
    [selectedId],
  );
  const revision = useAsync<Revision | undefined>(
    () =>
      workflow.data
        ? api.workflows.revision(workflow.data.workflow_id, workflow.data.revision_id)
        : Promise.resolve(undefined),
    [workflow.data?.workflow_id, workflow.data?.revision_id],
  );
  const runs = useAsync<Page<Run> | undefined>(
    () => (selectedId ? api.workflows.runs(selectedId, { limit: 50 }) : Promise.resolve(undefined)),
    [selectedId],
  );
  const latestRunId = runs.data?.items[0]?.run_id;
  const selectedRunId = route.run ?? latestRunId;
  const run = useAsync<Run | undefined>(
    () => (selectedRunId ? api.runs.get(selectedRunId) : Promise.resolve(undefined)),
    [selectedRunId],
  );
  const results = useAsync<Page<NodeResult> | undefined>(
    () => (selectedRunId ? api.runs.results(selectedRunId, { limit: 200 }) : Promise.resolve(undefined)),
    [selectedRunId],
  );
  const batches = useAsync<Page<Batch> | undefined>(
    () =>
      selectedRunId ? api.execution.batches({ run_id: selectedRunId, limit: 20 }) : Promise.resolve(undefined),
    [selectedRunId],
  );
  const batch = batches.data?.items[0] ?? null;
  const plans = useAsync<Page<Plan> | undefined>(
    () => (batch ? api.execution.plans({ batch_id: batch.batch_id, limit: 100 }) : Promise.resolve(undefined)),
    [batch?.batch_id],
  );
  const orders = useAsync<Page<Order> | undefined>(() => api.execution.orders({ limit: 200 }), []);
  const selectedPlan = useAsync<Plan | undefined>(
    () => (route.plan ? api.execution.plan(route.plan) : Promise.resolve(undefined)),
    [route.plan],
  );
  const selectedOrder = useAsync<Order | undefined>(
    () => (route.order ? api.execution.order(route.order) : Promise.resolve(undefined)),
    [route.order],
  );
  const resultByNode = useMemo(
    () => new Map((results.data?.items ?? []).map((result) => [result.node_id, result])),
    [results.data],
  );
  const selectedResult = route.node ? resultByNode.get(route.node) : undefined;
  // 成员 outputs 以公式快照 ID 为键，且会携带上游节点的输出；快照不可变，按本轮全部快照 ID 读取一次即可。
  const snapshotKey = useMemo(
    () => [...new Set((results.data?.items ?? []).flatMap((result) => result.snapshot_ids))].sort().join(","),
    [results.data],
  );
  const snapshots = useAsync(
    () => Promise.all(snapshotKey ? snapshotKey.split(",").map((id) => api.runs.snapshot(id)) : []),
    [snapshotKey],
  );
  const outputLabels = useMemo(
    () =>
      new Map<string, OutputLabel>(
        (snapshots.data ?? []).map((snapshot) => {
          const { definition, use } = snapshot;
          const name = definition.outputs.length > 1 ? `${definition.name}.${use.output}` : definition.name;
          const parameters = Object.entries(use.parameters)
            .map(([key, value]) => `${key}=${value}`)
            .join(", ");
          return [
            snapshot.snapshot_id,
            {
              name,
              title: parameters ? `${definition.name}.${use.output}（${parameters}）` : `${definition.name}.${use.output}`,
              signal: definition.outputs.find((output) => output.name === use.output)?.kind === "signal",
            },
          ];
        }),
      ),
    [snapshots.data],
  );
  const members = useAsync<Page<Member> | undefined>(() => {
    if (route.dock !== "members" || !selectedResult) return Promise.resolve(undefined);
    const params = { offset: route.offset, limit: 50 };
    return rejected
      ? api.runs.rejectedMembers(selectedResult.result_id, params)
      : api.runs.members(selectedResult.result_id, params);
  }, [route.dock, selectedResult?.result_id, rejected, route.offset, membersVersion]);
  const fills = useAsync<Page<BookedFill> | undefined>(
    () =>
      route.order && route.dock === "fills"
        ? api.execution.fills(route.order, { limit: 100 })
        : Promise.resolve(undefined),
    [route.order, route.dock],
  );
  const evidence = useAsync<Page<OrderEvidence> | undefined>(
    () =>
      route.order && route.dock === "reconcile"
        ? api.execution.evidence(route.order, { limit: 50 })
        : Promise.resolve(undefined),
    [route.order, route.dock],
  );
  const nodeTypes = useAsync<NodeType[]>(() => api.meta.nodeTypes(), []);
  const strategies = useAsync<Page<Strategy>>(() => api.meta.strategies({ limit: 100 }), []);
  const units = useAsync<Page<Unit>>(() => api.units.list({ limit: 100 }), []);
  const formulas = useAsync<Page<FormulaDefinition>>(() => api.formulas.list({ limit: 200 }), []);

  const graph = draft ?? revision.data?.graph ?? null;
  const selectedNode = graph && route.node ? (graph.nodes.find((node) => node.node_id === route.node) ?? null) : null;
  const selectedNodeResult = selectedNode ? resultByNode.get(selectedNode.node_id) : undefined;
  const planItems = plans.data?.items ?? [];
  const planById = useMemo(() => new Map(planItems.map((plan) => [plan.plan_id, plan])), [planItems]);
  const planIds = useMemo(() => new Set(planItems.map((plan) => plan.plan_id)), [planItems]);
  const allOrders = orders.data?.items ?? [];
  const batchOrders = useMemo(
    () => allOrders.filter((order) => planIds.has(order.plan_id)),
    [allOrders, planIds],
  );
  const saveProblem = saveCommand.error instanceof ProblemError ? saveCommand.error.problem : null;
  const validateProblem = validateCommand.error instanceof ProblemError ? validateCommand.error.problem : null;
  const problem = saveProblem ?? validateProblem;
  const nodeProblem = problem && selectedNode && problem.node_id === selectedNode.node_id ? problem : null;
  const dockError =
    run.error ?? results.error ?? batches.error ?? plans.error ?? orders.error ?? null;

  useEffect(() => {
    if (!route.workflow && fallbackId) {
      go(
        { area: "workflows", workflow: fallbackId, run: undefined, node: undefined, dock: undefined, offset: 0 },
        { replace: true },
      );
    }
  }, [fallbackId, route.workflow]);

  useEffect(() => {
    if (!route.run && latestRunId) go({ run: latestRunId, node: undefined, offset: 0 }, { replace: true });
  }, [latestRunId, route.run]);

  useEffect(() => {
    if (route.run && run.data && selectedId && run.data.workflow_id !== selectedId) {
      go({ run: latestRunId, node: undefined, offset: 0 }, { replace: true });
    }
  }, [latestRunId, route.run, run.data, selectedId]);

  useEffect(() => {
    setDraft(null);
    setDirty(false);
    setSelectedEdge(null);
  }, [selectedId]);

  useEffect(() => {
    if (revision.data) {
      setDraft(revision.data.graph);
      setDirty(false);
    }
  }, [revision.data]);

  useEffect(() => {
    if (!dirty) return;
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [dirty]);

  useUnsavedGuard(dirty, "当前修订有未保存修改；离开会丢失草稿。", ["workflow"]);

  // 校验或保存的问题只针对提交时的草稿；草稿一改动就失效，避免画布红标指向旧结果。
  useEffect(() => {
    saveCommand.clear();
    validateCommand.clear();
  }, [draft, saveCommand.clear, validateCommand.clear]);

  useEffect(() => {
    if (!selectedEdge) return;
    const handler = (event: KeyboardEvent) => {
      const target = event.target;
      if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return;
      if (target instanceof HTMLElement && target.isContentEditable) return;
      // 对话框打开时按键属于对话框，不删除背后选中的连线。
      if (document.querySelector("dialog[open]")) return;
      if (event.key !== "Delete" && event.key !== "Backspace") return;
      if (!draft) return;
      event.preventDefault();
      setDraft({ ...draft, edges: draft.edges.filter((edge) => edge.edge_id !== selectedEdge) });
      setDirty(true);
      setSelectedEdge(null);
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [draft, selectedEdge]);

  const refreshEvidence = useCallback(() => {
    runs.reload();
    run.reload();
    results.reload();
    batches.reload();
    plans.reload();
    orders.reload();
    selectedPlan.reload();
    selectedOrder.reload();
    fills.reload();
    evidence.reload();
  }, [
    batches.reload,
    evidence.reload,
    fills.reload,
    orders.reload,
    plans.reload,
    results.reload,
    run.reload,
    runs.reload,
    selectedOrder.reload,
    selectedPlan.reload,
  ]);

  // 没有推送通道：轮次运行中每 2 秒刷新轮次、节点结果和成员；空闲时每 15 秒刷新，用来发现定时触发的新轮次。
  // 页面隐藏时跳过，避免后台标签页持续请求。
  const running = run.data?.status === "running";
  useEffect(() => {
    if (!selectedId) return;
    const timer = window.setInterval(
      () => {
        if (document.hidden) return;
        refreshEvidence();
        if (running) setMembersVersion((value) => value + 1);
      },
      running ? 2000 : 15000,
    );
    return () => window.clearInterval(timer);
  }, [selectedId, running, refreshEvidence]);

  const selectWorkflow = (workflowId: string) => {
    if (workflowId === route.workflow) return;
    if (dirty) {
      setPendingWorkflow(workflowId);
      return;
    }
    go({
      area: "workflows",
      workflow: workflowId,
      run: undefined,
      node: undefined,
      dock: undefined,
      offset: 0,
    });
    setInspOpen(false);
  };

  const selectNode = (nodeId: string | null) => {
    setSelectedEdge(null);
    if (!nodeId) {
      go({ node: undefined, offset: 0 });
      return;
    }
    go({ node: nodeId, offset: 0 });
    setInspOpen(true);
  };

  const updateNode = (nodeId: string, config: NodeConfig) => {
    if (!draft) return;
    setDraft({
      ...draft,
      nodes: draft.nodes.map((node) => (node.node_id === nodeId ? { ...node, config } : node)),
    });
    setDirty(true);
  };

  const updateSchedule = (patch: Partial<Pick<Graph, "windows" | "interval_seconds" | "daily_times">>) => {
    if (!draft) return;
    setDraft({ ...draft, ...patch });
    setDirty(true);
  };

  const moveNode = useCallback(
    (nodeId: string, x: number, y: number) => {
      setDraft((current) =>
        current
          ? {
              ...current,
              nodes: current.nodes.map((node) => (node.node_id === nodeId ? { ...node, x, y } : node)),
            }
          : current,
      );
      setDirty(true);
    },
    [],
  );

  const addNode = (kind: NodeConfig["kind"]) => {
    if (!draft) return;
    const position = findSpot(draft);
    const node = {
      node_id: `n_${newKey()}`,
      x: position.x,
      y: position.y,
      enabled: true,
      config: newNodeConfig(kind, units.data?.items ?? []),
    };
    setDraft({ ...draft, nodes: [...draft.nodes, node as Graph["nodes"][number]] });
    setDirty(true);
    setAddOpen(false);
    go({ node: node.node_id, offset: 0 });
    setInspOpen(true);
  };

  const connectNodes = (sourceId: string, targetId: string) => {
    if (!draft) return;
    const issue = connectIssue(draft, sourceId, targetId, nodeTypes.data ?? []);
    if (issue) {
      toast.push({ tone: "warning", title: "不能建立连线", description: issue });
      return;
    }
    setDraft({
      ...draft,
      edges: [
        ...draft.edges,
        { edge_id: `e_${newKey()}`, source_node_id: sourceId, target_node_id: targetId },
      ],
    });
    setDirty(true);
  };

  const deleteSelectedEdge = () => {
    if (!draft || !selectedEdge) return;
    setDraft({ ...draft, edges: draft.edges.filter((edge) => edge.edge_id !== selectedEdge) });
    setDirty(true);
    setSelectedEdge(null);
  };

  const saveRevision = async () => {
    const current = workflow.data;
    if (!current || !draft) return;
    const result = await saveCommand.run(() =>
      api.workflows.saveRevision(current.workflow_id, current.revision_id, draft as unknown as GraphInput),
    );
    if (result.ok) {
      setDraft(result.value.graph);
      setDirty(false);
      toast.push({ tone: "success", title: "修订已保存", description: `当前修订 ${shortId(result.value.revision_id, 10)}` });
      workflow.reload();
      revision.reload();
      runs.reload();
    }
  };

  useHotkeys({
    save: () => {
      if (!draft || !dirty || saveCommand.pending) return false;
      void saveRevision();
    },
    escape: () => {
      if (selectedEdge) setSelectedEdge(null);
      else if (inspOpen) setInspOpen(false);
      else return false;
    },
  });

  const validateGraph = async () => {
    const current = workflow.data;
    if (!current || !draft) return;
    const result = await validateCommand.run(() =>
      api.workflows.validate(current.workflow_id, draft as unknown as GraphInput),
    );
    if (result.ok) toast.push({ tone: "success", title: "整图校验通过", description: "尚未保存；保存后才会形成新修订。" });
  };

  const triggerRun = async () => {
    const current = workflow.data;
    if (!current) return;
    const result = await triggerCommand.run(() =>
      api.workflows.trigger(current.workflow_id, current.revision_id),
    );
    if (result.ok) {
      setTriggerOpen(false);
      toast.push({ tone: "success", title: "轮次已触发", description: `run ${shortId(result.value.run_id, 10)}` });
      runs.reload();
      go({ run: result.value.run_id, dock: "run", node: undefined, offset: 0 });
    }
  };

  const togglePause = async (paused: boolean) => {
    const current = workflow.data;
    if (!current) return;
    const result = await workflowCommand.run(() =>
      api.workflows.action(current.workflow_id, paused ? "pause" : "resume"),
    );
    if (result.ok) {
      toast.push({ tone: "success", title: paused ? "工作流已暂停" : "工作流已恢复" });
      workflows.reload();
      workflow.reload();
    } else {
      toast.push({ tone: "danger", title: "状态未改变", description: errorMessage(result.error) });
    }
  };

  const setAuthorization = async (authorized: boolean) => {
    const current = workflow.data;
    if (!current) return;
    const result = await workflowCommand.run(() =>
      api.workflows.authorize(current.workflow_id, authorized),
    );
    if (result.ok) {
      setAuthorizeOpen(false);
      toast.push({
        tone: "success",
        title: authorized ? "提交授权已开启" : "提交授权已关闭",
        description: "授权只控制提交，不代表券商已受理。",
      });
      workflow.reload();
      workflows.reload();
    }
  };

  const archiveWorkflow = async (archived: boolean) => {
    const current = workflow.data;
    if (!current) return;
    const result = await workflowCommand.run(() =>
      api.workflows.action(current.workflow_id, archived ? "archive" : "restore"),
    );
    if (result.ok) {
      setArchiveOpen(false);
      toast.push({ tone: "success", title: archived ? "工作流已归档" : "工作流已恢复" });
      workflows.reload();
      workflow.reload();
    }
  };

  const submitName = async (name: string) => {
    if (nameMode === "create") {
      const result = await workflowCommand.run(() => api.workflows.create(name));
      if (result.ok) {
        setNameMode(null);
        workflows.reload();
        toast.push({ tone: "success", title: "工作流已创建" });
        go({ area: "workflows", workflow: result.value.workflow_id, run: undefined, node: undefined, dock: undefined, offset: 0 });
      }
      return;
    }
    if (!workflow.data) return;
    if (nameMode === "rename") {
      const result = await workflowCommand.run(() =>
        api.workflows.rename(workflow.data!.workflow_id, name),
      );
      if (result.ok) {
        setNameMode(null);
        workflows.reload();
        workflow.reload();
        toast.push({ tone: "success", title: "名称已保存" });
      }
      return;
    }
    if (nameMode === "copy") {
      const result = await workflowCommand.run(() =>
        api.workflows.copy(workflow.data!.workflow_id, name),
      );
      if (result.ok) {
        setNameMode(null);
        workflows.reload();
        toast.push({ tone: "success", title: "副本已创建" });
        go({ area: "workflows", workflow: result.value.workflow_id, run: undefined, node: undefined, dock: undefined, offset: 0 });
      }
    }
  };

  const deleteNode = () => {
    if (!draft || !deleteNodeId) return;
    setDraft({
      ...draft,
      nodes: draft.nodes.filter((node) => node.node_id !== deleteNodeId),
      edges: draft.edges.filter(
        (edge) => edge.source_node_id !== deleteNodeId && edge.target_node_id !== deleteNodeId,
      ),
    });
    setDirty(true);
    setDeleteNodeId(null);
    if (route.node === deleteNodeId) go({ node: undefined });
  };

  const confirmPlan = async () => {
    if (!selectedPlan.data) return;
    const result = await planCommand.run(() => api.execution.confirmPlan(selectedPlan.data!.plan_id));
    if (result.ok) {
      setConfirmPlanOpen(false);
      toast.push({
        tone: "success",
        title: "确认已记录",
        description: "受理与成交分别以原单证据核对，不以确认代替受理。",
      });
      plans.reload();
      orders.reload();
      go({ order: result.value.order_id, dock: "orders", plan: result.value.plan_id });
    }
  };

  const queryOrder = async () => {
    if (!selectedOrder.data) return;
    const result = await orderCommand.run(() => api.execution.queryOrder(selectedOrder.data!.order_id));
    if (result.ok) {
      toast.push({ tone: "success", title: "查询已记录", description: "结果按原单身份追加；未知不会被当成失败。" });
      selectedOrder.reload();
      orders.reload();
      evidence.reload();
    }
  };

  const cancelOrder = async () => {
    if (!selectedOrder.data) return;
    const result = await orderCommand.run(() => api.execution.cancelOrder(selectedOrder.data!.order_id));
    if (result.ok) {
      setCancelOrderOpen(false);
      toast.push({
        tone: "success",
        title: "撤单请求已记录",
        description: "撤单回显不释放预占；以最终证据为准。",
      });
      selectedOrder.reload();
      orders.reload();
      evidence.reload();
    }
  };

  const fitGraph = () => {
    if (!graph) return;
    const bounds = graphBounds(graph);
    const width = Math.max(640, window.innerWidth - 56 - 236 - 332 - 40);
    const height = Math.max(320, window.innerHeight - 56 - 44 - 28 - 300 - 40);
    const next = Math.min(1, width / bounds.width, height / bounds.height);
    setZoom(Math.max(0.5, Math.round(next * 100) / 100));
  };

  const dockModel: DockModel = {
    tab: route.dock ?? "run",
    setTab: (tab) => go({ dock: tab, offset: 0 }),
    run: run.data ?? null,
    graph: graph ?? revision.data?.graph ?? EMPTY_GRAPH,
    results: results.data?.items ?? [],
    resultByNode,
    selectedNodeId: route.node ?? null,
    selectedResult,
    plans: planItems,
    planById,
    batchOrders,
    allOrders,
    ordersScope,
    setOrdersScope,
    selectedPlan: selectedPlan.data ?? null,
    selectedOrder: selectedOrder.data ?? null,
    members: members.data,
    outputLabels,
    membersOffset: route.offset,
    membersRejected: rejected,
    setMembersRejected: (value) => {
      setRejected(value);
      go({ offset: 0 });
    },
    membersLoading: members.status === "loading" || members.refreshing,
    membersError: members.error,
    onMembersOffset: (offset) => go({ offset }),
    onMembersReload: () => setMembersVersion((value) => value + 1),
    fills: fills.data,
    evidence: evidence.data,
    fillsLoading: fills.status === "loading",
    evidenceLoading: evidence.status === "loading",
    now,
    strategies: strategies.data?.items ?? [],
    units: units.data?.items ?? [],
    planPending: planCommand.pending,
    orderPending: orderCommand.pending,
    planError: planCommand.error,
    orderError: orderCommand.error,
    onSelectNode: (nodeId) => selectNode(nodeId),
    onShowMembers: (nodeId, rejectedFlag) => {
      setRejected(rejectedFlag);
      go({ node: nodeId, dock: "members", offset: 0 });
      setInspOpen(true);
    },
    onShowPlans: () => go({ dock: "plans", offset: 0 }),
    onSelectPlan: (plan) => go({ plan: plan.plan_id, dock: "plans" }),
    onSelectOrder: (order) => go({ order: order.order_id, dock: "orders" }),
    onShowFills: () => go({ dock: "fills" }),
    onShowReconcile: () => go({ dock: "reconcile" }),
    onConfirmPlan: () => setConfirmPlanOpen(true),
    onQueryOrder: queryOrder,
    onCancelOrder: () => setCancelOrderOpen(true),
    onOpenEvidence: () => setEvidenceOpen(true),
    onRefresh: refreshEvidence,
    onClearPlanError: planCommand.clear,
    onClearOrderError: orderCommand.clear,
    plansTotal: plans.data?.total ?? 0,
    resultsTotal: results.data?.total ?? 0,
    ordersTotal: orders.data?.total ?? 0,
    loadError: dockError,
    onReload: refreshEvidence,
  };

  const selectedWorkflow = workflow.data;
  const selectedPlanValue = selectedPlan.data;
  const selectedOrderValue = selectedOrder.data;
  const latestRun = run.data;

  return (
    <div className={DECK} data-insp-open={inspOpen || undefined}>
      <aside
        className="flex min-h-0 flex-col border-r border-line bg-panel [grid-area:list]"
        aria-label="工作流列表"
      >
        <div className="flex flex-none items-center justify-between gap-2 px-3 pt-3 pb-2 [&_h2]:text-body [&_h2]:font-semibold [&_h2]:text-ink-2">
          <h2>工作流</h2>
          <Button size="sm" variant="ghost" icon="plus" onClick={() => setNameMode("create")}>
            新建
          </Button>
        </div>
        <div className="flex flex-none gap-1.5 px-3 pb-2">
          <TextSearch value={search} onChange={setSearch} />
        </div>
        <div className="min-h-0 flex-1 overflow-auto">
          {workflows.status === "loading" && !workflows.data ? (
            <div className="p-3">
              <TableSkeleton rows={5} columns={2} />
            </div>
          ) : null}
          {workflows.status === "error" && !workflows.data ? (
            <div className="p-3">
              <ErrorState error={workflows.error} onRetry={workflows.reload} />
            </div>
          ) : null}
          {filteredWorkflows.length === 0 && workflows.status !== "loading" && !workflows.error ? (
            <div className="p-3">
              <EmptyState
                icon="workflow"
                title={search ? "没有匹配的工作流" : "还没有工作流"}
                description={search ? "换一个名称或清空搜索。" : "新建一张图，从来源或持仓节点起步。"}
                action={
                  !search ? (
                    <Button size="sm" variant="primary" icon="plus" onClick={() => setNameMode("create")}>
                      新建工作流
                    </Button>
                  ) : null
                }
              />
            </div>
          ) : null}
          {filteredWorkflows.map((entry) => {
            const active = entry.workflow_id === selectedId;
            return (
              <div
                key={entry.workflow_id}
                className={cx(
                  "flex w-full items-stretch border-0 border-b border-b-line-soft border-l bg-transparent text-left",
                  active ? "border-l-primary bg-primary-soft" : "border-l-transparent hover:bg-panel-subtle",
                )}
              >
                <button
                  type="button"
                  className="min-w-0 flex-1 border-0 bg-transparent py-[9px] pr-1 pl-3 text-left text-inherit active:brightness-[0.97]"
                  aria-current={active ? "page" : undefined}
                  onClick={() => selectWorkflow(entry.workflow_id)}
                  // 改名对话框读取当前选中的工作流，因此双击只对已选中的条目生效。
                  onDoubleClick={() => {
                    if (active && !entry.archived) setNameMode("rename");
                  }}
                  title={active && !entry.archived ? "双击重命名" : undefined}
                >
                  <span className="flex min-w-0 items-center justify-between gap-2">
                    <strong className="min-w-0 truncate text-[12.5px] font-semibold" title={entry.name}>
                      {entry.name}
                    </strong>
                    <span className="flex flex-none items-center gap-[5px] text-micro font-normal text-muted">
                      {entry.paused ? "已暂停" : "运行中"}
                    </span>
                  </span>
                  <span className="mt-[5px] flex items-center justify-between gap-2 text-micro text-muted">
                    <span>
                      {entry.archived ? "已归档" : `修订 ${shortId(entry.revision_id, 6)}`}
                    </span>
                    <span
                      className={cx(
                        "flex-none rounded-sm border px-1 text-[10.5px]",
                        entry.authorized
                          ? "border-success-border bg-success-bg text-success"
                          : "border-line text-muted",
                      )}
                    >
                      {entry.authorized ? "已授权" : "未授权"}
                    </span>
                  </span>
                </button>
                <div className="flex flex-none items-center gap-1 pr-2.5 pl-1">
                  {active && !entry.archived ? (
                    <IconButton
                      icon="edit"
                      label={`重命名 ${entry.name}`}
                      size={14}
                      disabled={workflowCommand.pending || !selectedWorkflow}
                      onClick={() => setNameMode("rename")}
                    />
                  ) : null}
                  <Switch
                    checked={!entry.paused}
                    label={entry.paused ? `恢复 ${entry.name}` : `暂停 ${entry.name}`}
                    disabled={workflowCommand.pending || entry.archived}
                    onChange={(checked) => {
                      workflowCommand.run(() =>
                        api.workflows.action(entry.workflow_id, checked ? "resume" : "pause"),
                      ).then((result) => {
                        if (result.ok) {
                          workflows.reload();
                          if (entry.workflow_id === selectedId) workflow.reload();
                          toast.push({ tone: "success", title: checked ? "工作流已恢复" : "工作流已暂停" });
                        } else {
                          toast.push({ tone: "danger", title: "状态未改变", description: errorMessage(result.error) });
                        }
                      });
                    }}
                  />
                </div>
              </div>
            );
          })}
        </div>
        <div className="flex-none border-t border-line px-3 py-2 text-micro text-muted">
          空库不代表空账户 · 新图默认暂停
        </div>
      </aside>

      <main className="flex min-h-0 min-w-0 flex-col [grid-area:main]">
        <div className="flex h-11 flex-none items-center gap-1.5 border-b border-line bg-panel px-2.5">
          <Button size="sm" icon="plus" onClick={() => setAddOpen(true)} disabled={!graph}>
            添加节点
          </Button>
          <Button size="sm" onClick={validateGraph} disabled={!graph || validateCommand.pending} loading={validateCommand.pending}>
            整图校验
          </Button>
          <Button
            size="sm"
            icon="save"
            onClick={saveRevision}
            disabled={!draft || !dirty || saveCommand.pending}
            loading={saveCommand.pending}
          >
            保存修订
          </Button>
          <IconButton icon="more" label="工作流操作" onClick={() => setActionsOpen(true)} disabled={!selectedWorkflow} />
          <span className="ml-auto" />
          <IconButton
            icon="panelRight"
            label="打开检查器"
            className="hidden max-[1359px]:inline-flex"
            onClick={() => setInspOpen(true)}
          />
          <IconButton icon="zoomOut" label="缩小" onClick={() => setZoom((value) => Math.max(0.5, Number((value - 0.1).toFixed(2))))} />
          <span className="min-w-[46px] px-1 text-center font-num text-meta text-muted">{Math.round(zoom * 100)}%</span>
          <IconButton icon="zoomIn" label="放大" onClick={() => setZoom((value) => Math.min(1.5, Number((value + 0.1).toFixed(2))))} />
          <IconButton icon="fit" label="适应画布" onClick={fitGraph} />
          <Button
            variant="primary"
            icon="play"
            onClick={() => setTriggerOpen(true)}
            disabled={!selectedWorkflow || !selectedWorkflow.revision_id || dirty || triggerCommand.pending}
            title={dirty ? "先保存修订；触发只使用已保存修订" : undefined}
          >
            触发轮次
          </Button>
        </div>

        {problem ? (
          <div className="border-b border-line bg-panel px-2.5 py-2">
            <ErrorState error={saveCommand.error ?? validateCommand.error}>
              {saveProblem?.code === "revision_conflict" ? (
                <Button size="sm" onClick={() => (dirty ? setDiscardDraft("reload") : (workflow.reload(), revision.reload()))}>
                  重新载入修订
                </Button>
              ) : null}
              <Button size="sm" variant="ghost" onClick={() => {
                saveCommand.clear();
                validateCommand.clear();
              }}>
                关闭
              </Button>
            </ErrorState>
          </div>
        ) : null}

        {graph ? (
          <Canvas
            graph={graph}
            selectedNodeId={route.node ?? null}
            selectedEdgeId={selectedEdge}
            results={resultByNode}
            problemNodeId={problem?.node_id ?? null}
            problemEdgeId={problem?.edge_id ?? null}
            zoom={zoom}
            strategies={strategies.data?.items ?? []}
            units={units.data?.items ?? []}
            onSelectNode={selectNode}
            onSelectEdge={(edgeId) => setSelectedEdge(edgeId)}
            onMoveNode={moveNode}
            onConnect={connectNodes}
            onAddNode={() => setAddOpen(true)}
          />
        ) : (
          <div className="relative min-h-0 flex-1 overflow-auto bg-[#fbfcfd] bg-[radial-gradient(circle_at_1px_1px,#dfe3ea_1px,transparent_0)] bg-size-[20px_20px]">
            <div className="absolute inset-0 flex items-center justify-center">
              {revision.status === "error" ? (
                <div style={{ width: "min(520px, 100%)", padding: 16 }}>
                  <ErrorState error={revision.error} onRetry={revision.reload} />
                </div>
              ) : workflow.status === "error" && !selectedWorkflow ? (
                <div style={{ width: "min(520px, 100%)", padding: 16 }}>
                  <ErrorState error={workflow.error} onRetry={workflow.reload} />
                </div>
              ) : workflow.status === "loading" && !selectedWorkflow ? (
                <div className={EMPTY_BOX}>
                  <Icon name="workflow" size={24} className="text-neutral-dot" />
                  <h3 className="mt-2 text-base font-semibold text-ink">正在读取工作流</h3>
                  <p className={EMPTY_TEXT}>读取完成后才会显示画布；保存后才可触发。</p>
                </div>
              ) : selectedWorkflow ? (
                <div className={EMPTY_BOX}>
                  <Icon name="workflow" size={24} className="text-neutral-dot" />
                  <h3 className="mt-2 text-base font-semibold text-ink">正在读取修订</h3>
                  <p className={EMPTY_TEXT}>读取完成后才会显示画布；保存后才可触发。</p>
                </div>
              ) : (
                <div className={EMPTY_BOX}>
                  <Icon name="workflow" size={24} className="text-neutral-dot" />
                  <h3 className="mt-2 text-base font-semibold text-ink">还没有工作流</h3>
                  <p className={EMPTY_TEXT}>新建一张图，从来源或持仓节点起步；新图默认暂停且没有提交授权。</p>
                  <div className="mt-3">
                    <Button variant="primary" icon="plus" onClick={() => setNameMode("create")}>
                      新建工作流
                    </Button>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
        <div className="flex h-7 flex-none items-center justify-between gap-3 border-t border-line bg-panel px-2.5 text-micro text-muted">
          <span>
            修订 {shortId(selectedWorkflow?.revision_id, 10)}
            {graph ? ` · ${graph.nodes.length} 节点 / ${graph.edges.length} 连线` : ""}
          </span>
          <span>
            {dirty ? "未保存改动 — 触发前需保存修订" : "已保存"}
            {selectedEdge ? (
              <Button size="sm" variant="danger" onClick={deleteSelectedEdge} style={{ marginLeft: 8 }}>
                删除连线
              </Button>
            ) : null}
          </span>
        </div>
      </main>

      {selectedNode ? (
        <NodeInspector
          node={selectedNode}
          graph={graph ?? EMPTY_GRAPH}
          strategies={strategies.data?.items ?? []}
          units={units.data?.items ?? []}
          formulas={formulas.data?.items ?? []}
          result={selectedNodeResult}
          run={run.data ?? null}
          dirty={dirty}
          problem={nodeProblem}
          onConfig={(config) => updateNode(selectedNode.node_id, config)}
          onDelete={() => setDeleteNodeId(selectedNode.node_id)}
          onRevert={() => setDiscardDraft("revert")}
          onOpenMembers={() => {
            go({ node: selectedNode.node_id, dock: "members", offset: 0 });
            setRejected(false);
          }}
          onOpenRejected={() => {
            go({ node: selectedNode.node_id, dock: "members", offset: 0 });
            setRejected(true);
          }}
          onOpenSnapshot={setSnapshotId}
          onOpenFormulas={() => go({ area: "formulas" })}
          onClose={() => setInspOpen(false)}
        />
      ) : (
        <aside className={deckInspectorClass} aria-label="工作流检查器">
          <div className={INSP_HEAD}>
            <h2>工作流概览</h2>
            <div className="flex flex-none items-center gap-1">
              <IconButton
                icon="close"
                label="关闭检查器"
                className="hidden max-[1359px]:inline-flex"
                onClick={() => setInspOpen(false)}
              />
            </div>
          </div>
          <div className={INSP_BODY}>
            {selectedWorkflow ? (
              <>
                <div className={sideTitleClass}>
                  <span>{selectedWorkflow.name}</span>
                  <StatusPill tone={selectedWorkflow.archived ? "muted" : selectedWorkflow.paused ? "warning" : "success"}>
                    {selectedWorkflow.archived ? "已归档" : selectedWorkflow.paused ? "已暂停" : "运行中"}
                  </StatusPill>
                </div>
                <Kv
                  items={[
                    ["工作流", shortId(selectedWorkflow.workflow_id, 12)],
                    ["当前修订", shortId(selectedWorkflow.revision_id, 12)],
                    ["节点 / 连线", graph ? `${graph.nodes.length} / ${graph.edges.length}` : "—"],
                    ["提交授权", selectedWorkflow.authorized ? "已开启" : "未开启"],
                  ]}
                />
                <div className="flex items-center justify-between gap-3 border-y border-line py-2.5">
                  <div>
                    <b className="block text-body font-semibold">运行</b>
                    <span className="mt-0.5 block text-micro leading-normal text-muted">
                      暂停只停止新触发；已发出的原单仍按原身份核对。
                    </span>
                  </div>
                  <Switch
                    checked={!selectedWorkflow.paused}
                    label="暂停或恢复工作流"
                    disabled={workflowCommand.pending || selectedWorkflow.archived}
                    onChange={(checked) => togglePause(!checked)}
                  />
                </div>
                <div className="mt-2 flex gap-2">
                  <Button size="sm" onClick={() => setAuthorizeOpen(true)}>
                    {selectedWorkflow.authorized ? "关闭提交授权" : "开启提交授权"}
                  </Button>
                  <Button size="sm" onClick={() => setActionsOpen(true)}>
                    更多操作
                  </Button>
                </div>
                {draft ? (
                  <ScheduleEditor
                    graph={draft}
                    disabled={selectedWorkflow.archived}
                    problem={problem}
                    onChange={updateSchedule}
                  />
                ) : null}
                {selectedWorkflow.archived ? (
                  <Notice tone="muted" title="已归档">
                    历史与修订仍保留；恢复后被暂停的工作流不会自动运行。
                  </Notice>
                ) : null}
                {selectedWorkflow.paused ? (
                  <Notice tone="warning" title="工作流已暂停">
                    定时触发不会推进；手动触发是否接纳由服务端门禁判断。
                  </Notice>
                ) : null}
                {!selectedWorkflow.authorized ? (
                  <Notice tone="neutral" title="提交授权未开启">
                    新轮次仅计算并保存节点结果，不生成交易计划、不提交委托。
                  </Notice>
                ) : (
                  <Notice tone="warning" title="提交授权已开启">
                    授权允许新轮次提交委托；受理与成交仍以原单证据为准。
                  </Notice>
                )}
                {dirty ? <Notice tone="warning" title="有未保存改动">触发轮次使用已保存修订；先保存再触发。</Notice> : null}
                <div className={cx(sideTitleClass, "mt-1")}>
                  <span>最近轮次</span>
                  {latestRun ? <StatusPill tone={runTone(latestRun.status)}>{runStatusText(latestRun.status)}</StatusPill> : null}
                </div>
                {latestRun ? (
                  <Kv
                    items={[
                      ["轮次", shortId(latestRun.run_id, 10)],
                      ["开始", formatDateTime(latestRun.started_at)],
                      ["结束", latestRun.ended_at ? formatDateTime(latestRun.ended_at) : "尚未结束"],
                      ["截止", formatDateTime(latestRun.deadline)],
                    ]}
                  />
                ) : (
                  <div className="text-meta text-muted">还没有轮次。保存修订后触发一轮。</div>
                )}
                <div className={fieldHintClass}>选择画布节点，查看参数、结果与轮次公式快照。</div>
              </>
            ) : workflow.status === "error" && !selectedWorkflow ? (
              <ErrorState error={workflow.error} onRetry={workflow.reload} />
            ) : (
              <EmptyState
                icon="workflow"
                title={workflow.status === "loading" ? "正在读取工作流" : "选择或新建工作流"}
                description="工作流概览会显示运行、暂停、授权与最近轮次。画布节点选中后，这里切换为节点检查器。"
              />
            )}
          </div>
          <div className="flex flex-none items-center justify-between gap-2 border-t border-line px-3 py-2.5">
            <Button size="sm" onClick={() => setNameMode("create")} disabled={workflowCommand.pending}>
              新建工作流
            </Button>
            <span className={cx(fieldHintClass, "text-right")}>保存修订在画布工具条</span>
          </div>
        </aside>
      )}

      {selectedWorkflow ? (
        <Dock model={dockModel} />
      ) : (
        <section className={DECK_DOCK} aria-label="轮次证据">
          <div className="p-3">
            <EmptyState
              icon="history"
              title="没有可显示的轮次"
              description="新建工作流并保存第一个修订后，触发轮次会在这里留下节点结果、计划、原单与核对证据。"
            />
          </div>
        </section>
      )}

      <Dialog
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="添加节点"
        description="节点添加后仍是草稿；整图校验通过并保存修订后才用于新轮次。"
        width={560}
        footer={<Button onClick={() => setAddOpen(false)}>取消</Button>}
      >
        {nodeTypes.status === "loading" ? <TableSkeleton rows={4} columns={2} /> : null}
        {nodeTypes.status === "error" ? <ErrorState error={nodeTypes.error} onRetry={nodeTypes.reload} /> : null}
        {nodeTypes.data ? (
          <div className="grid grid-cols-2 gap-2">
            {nodeTypes.data.map((type) => (
              <button
                key={type.kind}
                type="button"
                className="flex flex-col gap-0.5 rounded-md border border-line bg-panel p-2.5 text-left hover:border-primary hover:bg-primary-soft disabled:cursor-not-allowed disabled:opacity-50 [&_b]:font-code [&_b]:text-micro [&_b]:font-medium [&_b]:text-muted"
                onClick={() => addNode(type.kind as NodeConfig["kind"])}
                disabled={!selectedWorkflow || !draft}
              >
                <span className="flex items-center gap-1 text-[10.5px] tracking-[0.03em] text-muted before:size-[5px] before:rounded-full before:bg-primary before:content-['']">{type.name}</span>
                <b>{type.kind}</b>
                <span className="text-meta text-muted">
                  {type.input_types.length === 0
                    ? "无输入"
                    : `输入 ${type.input_types.map((value) => (value === "candidate" ? "候选" : "持仓")).join(" / ")}`}
                </span>
              </button>
            ))}
          </div>
        ) : null}
      </Dialog>

      <NameDialog
        open={nameMode !== null}
        title={nameMode === "create" ? "新建工作流" : nameMode === "rename" ? "重命名工作流" : "复制工作流"}
        description={
          nameMode === "copy"
            ? "复制会生成新的工作流身份与修订，不共享后续修改。"
            : "名称只用于展示；业务身份由服务端生成。"
        }
        label="名称"
        initial={nameMode === "rename" ? selectedWorkflow?.name ?? "" : nameMode === "copy" ? `${selectedWorkflow?.name ?? "工作流"} 副本` : ""}
        confirmLabel={nameMode === "create" ? "创建" : nameMode === "rename" ? "保存名称" : "创建副本"}
        pending={workflowCommand.pending}
        error={workflowCommand.error}
        onSubmit={submitName}
        onCancel={() => {
          setNameMode(null);
          workflowCommand.clear();
        }}
      />

      <Dialog
        open={actionsOpen}
        onClose={() => setActionsOpen(false)}
        title="工作流操作"
        description={selectedWorkflow ? `${selectedWorkflow.name} · 修订 ${shortId(selectedWorkflow.revision_id, 10)}` : undefined}
        width={480}
        footer={<Button onClick={() => setActionsOpen(false)}>关闭</Button>}
      >
        {selectedWorkflow ? (
          <div className="flex flex-col gap-1.5">
            <button type="button" className={ACTION_ITEM} onClick={() => { setActionsOpen(false); setNameMode("rename"); }}>
              <Icon name="edit" size={16} />
              <span><b>重命名</b><small>只改展示名称，不产生新修订。</small></span>
            </button>
            <button type="button" className={ACTION_ITEM} onClick={() => { setActionsOpen(false); setNameMode("copy"); }}>
              <Icon name="copy" size={16} />
              <span><b>复制</b><small>创建新的工作流身份与当前图副本。</small></span>
            </button>
            <button type="button" className={ACTION_ITEM} onClick={() => { setActionsOpen(false); setAuthorizeOpen(true); }}>
              <Icon name="shield" size={16} />
              <span><b>{selectedWorkflow.authorized ? "关闭提交授权" : "开启提交授权"}</b><small>授权只允许提交新委托，不表示券商受理。</small></span>
            </button>
            <button type="button" className={ACTION_ITEM} onClick={() => { setActionsOpen(false); setArchiveOpen(true); }}>
              <Icon name="backup" size={16} />
              <span><b>{selectedWorkflow.archived ? "恢复工作流" : "归档工作流"}</b><small>历史与修订保留；恢复后不会自动运行。</small></span>
            </button>
            {workflowCommand.error ? <ErrorState error={workflowCommand.error} /> : null}
          </div>
        ) : null}
      </Dialog>

      <ConfirmDialog
        open={authorizeOpen}
        title={selectedWorkflow?.authorized ? "关闭提交授权" : "开启提交授权"}
        description={selectedWorkflow ? `${selectedWorkflow.name} · 修订 ${shortId(selectedWorkflow.revision_id, 10)}` : undefined}
        confirmLabel={selectedWorkflow?.authorized ? "关闭授权" : "开启授权"}
        tone={selectedWorkflow?.authorized ? "danger" : "primary"}
        pending={workflowCommand.pending}
        onCancel={() => setAuthorizeOpen(false)}
        onConfirm={() => setAuthorization(!selectedWorkflow?.authorized)}
      >
        <Notice tone="warning" title={selectedWorkflow?.authorized ? "关闭后" : "开启后"}>
          {selectedWorkflow?.authorized
            ? "新轮次仅计算并保存节点结果，不生成交易计划、不提交委托；已发出的原单仍按原身份核对。"
            : "新轮次可在满足轮次门禁时提交真实委托；受理、成交与结果未知仍分别记录。"}
        </Notice>
        {workflowCommand.error ? <ErrorState error={workflowCommand.error} /> : null}
      </ConfirmDialog>

      <ConfirmDialog
        open={archiveOpen}
        title={selectedWorkflow?.archived ? "恢复工作流" : "归档工作流"}
        description={selectedWorkflow ? `${selectedWorkflow.name} · 修订 ${shortId(selectedWorkflow.revision_id, 10)}` : undefined}
        confirmLabel={selectedWorkflow?.archived ? "恢复" : "归档"}
        tone={selectedWorkflow?.archived ? "primary" : "danger"}
        pending={workflowCommand.pending}
        onCancel={() => setArchiveOpen(false)}
        onConfirm={() => archiveWorkflow(!selectedWorkflow?.archived)}
      >
        <div className={confirmBodyClass}>
          <div>归档不会删除历史、修订、轮次或交易事实；恢复后工作流仍保持暂停状态。</div>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={triggerOpen}
        title="触发轮次"
        description="按已保存修订启动一轮；不会修改修订，也不会补跑错过的触发。"
        confirmLabel="触发"
        pending={triggerCommand.pending}
        onCancel={() => { setTriggerOpen(false); triggerCommand.clear(); }}
        onConfirm={triggerRun}
      >
        <Kv
          items={[
            ["工作流", selectedWorkflow?.name ?? "—"],
            ["修订", shortId(selectedWorkflow?.revision_id, 12)],
            ["运行状态", selectedWorkflow?.paused ? "已暂停" : "运行中"],
            ["提交授权", selectedWorkflow?.authorized ? "已开启" : "未开启"],
          ]}
        />
        {selectedWorkflow?.paused ? (
          <Notice tone="warning" title="工作流已暂停">定时触发不会推进；本次手动触发是否接纳由服务端门禁判断。</Notice>
        ) : null}
        {!selectedWorkflow?.authorized ? (
          <Notice tone="neutral" title="未开启提交授权">本轮仅计算并保存节点结果，不生成交易计划、不提交委托。</Notice>
        ) : (
          <Notice tone="warning" title="提交授权已开启">满足门禁时可能提交真实委托；受理与成交分别以证据核对。</Notice>
        )}
        {dirty ? <Notice tone="danger" title="有未保存改动">触发只使用已保存修订；请先保存。</Notice> : null}
        {triggerCommand.error ? <ErrorState error={triggerCommand.error} /> : null}
      </ConfirmDialog>

      <ConfirmDialog
        open={deleteNodeId !== null}
        title="删除节点"
        description="同时删除与它相连的连线；这是草稿改动，保存修订后才影响新轮次。"
        confirmLabel="删除"
        tone="danger"
        onCancel={() => setDeleteNodeId(null)}
        onConfirm={deleteNode}
      >
        <div className={confirmBodyClass}>
          <div>将删除：{deleteNodeId ? shortId(deleteNodeId, 12) : "—"}</div>
          <div className="text-muted">历史轮次中的节点结果不会被删除；它们仍按原身份保留。</div>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={confirmPlanOpen}
        title="确认提交计划"
        description="确认只针对这张固定计划；不改价、不改量、不换主节点。"
        confirmLabel="确认"
        pending={planCommand.pending}
        onCancel={() => { setConfirmPlanOpen(false); planCommand.clear(); }}
        onConfirm={confirmPlan}
      >
        {selectedPlanValue ? (
          <Kv
            items={[
              ["证券", `${selectedPlanValue.position.security.code} · ${selectedPlanValue.position.security.market === "SH" ? "沪" : "深"}`],
              ["方向", selectedPlanValue.side === "buy" ? "买入" : "卖出"],
              ["限价", formatPrice(selectedPlanValue.limit_price)],
              ["数量", formatShares(selectedPlanValue.shares)],
              ["费用预估", formatMoney(selectedPlanValue.estimated_fee)],
              ["期限", formatRemaining(secondsUntil(selectedPlanValue.deadline, now))],
              ["状态", <StatusPill key="plan-status" tone={planTone(selectedPlanValue.status)}>{planText(selectedPlanValue.status)}</StatusPill>],
            ]}
          />
        ) : null}
        <Notice tone="warning" title="提交不等于受理">
          确认会生成原单并尝试提交；终端接收、券商受理、成交与结果未知分别记录。
        </Notice>
        {planCommand.error ? <ErrorState error={planCommand.error} /> : null}
      </ConfirmDialog>

      <ConfirmDialog
        open={cancelOrderOpen}
        title="申请撤单"
        description={selectedOrderValue ? `原单 ${selectedOrderValue.order_id}` : undefined}
        confirmLabel="申请撤单"
        tone="danger"
        pending={orderCommand.pending}
        onCancel={() => { setCancelOrderOpen(false); orderCommand.clear(); }}
        onConfirm={cancelOrder}
      >
        <div className={confirmBodyClass}>
          <div>撤单请求不会立即释放预占；撤单回显也不等于余量已确认撤销。</div>
          <div className="text-muted">只有充分证据才释放预占；此前成交仍然有效。</div>
        </div>
        {orderCommand.error ? <ErrorState error={orderCommand.error} /> : null}
      </ConfirmDialog>

      <SnapshotDialog snapshotId={snapshotId} onClose={() => setSnapshotId(null)} />

      <EvidenceDialog
        open={evidenceOpen}
        order={selectedOrderValue ?? null}
        onClose={() => setEvidenceOpen(false)}
        onSubmitted={() => {
          setEvidenceOpen(false);
          toast.push({ tone: "success", title: "核对证据已追加", description: "订单状态与预占以服务端重验结果为准。" });
          selectedOrder.reload();
          orders.reload();
          evidence.reload();
          plans.reload();
        }}
      />

      <ConfirmDialog
        open={pendingWorkflow !== null}
        title="放弃未保存改动？"
        description="切换工作流会丢弃当前草稿；已保存修订不受影响。"
        confirmLabel="放弃并切换"
        tone="danger"
        onCancel={() => setPendingWorkflow(null)}
        onConfirm={() => {
          const next = pendingWorkflow;
          setPendingWorkflow(null);
          setDirty(false);
          if (next) {
            go(
              { area: "workflows", workflow: next, run: undefined, node: undefined, dock: undefined, offset: 0 },
              { force: true },
            );
            setInspOpen(false);
          }
        }}
      >
        <div className={confirmBodyClass}>
          <div>当前图有未保存改动。</div>
        </div>
      </ConfirmDialog>

      <ConfirmDialog
        open={discardDraft !== null}
        title={discardDraft === "reload" ? "重新载入服务端修订？" : "放弃全部改动？"}
        description={
          discardDraft === "reload"
            ? "服务端修订已被更新；重新载入会丢弃当前草稿中的所有节点、连线和位置改动。"
            : "整张草稿会回到已保存修订，所有节点、连线和位置改动都会丢弃。"
        }
        confirmLabel={discardDraft === "reload" ? "放弃并重新载入" : "放弃全部改动"}
        tone="danger"
        onCancel={() => setDiscardDraft(null)}
        onConfirm={() => {
          const action = discardDraft;
          setDiscardDraft(null);
          if (action === "reload") {
            setDirty(false);
            saveCommand.clear();
            workflow.reload();
            revision.reload();
          } else if (revision.data) {
            setDraft(revision.data.graph);
            setDirty(false);
          }
        }}
      />
    </div>
  );
}

function TextSearch({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return (
    <label className="relative flex w-full items-center">
      <Icon name="search" size={14} className="pointer-events-none absolute left-2 text-muted" />
      <input
        className={cx(inputClass, "h-7 pl-[27px] text-meta")}
        value={value}
        placeholder="搜索工作流"
        onChange={(event) => onChange(event.currentTarget.value)}
        aria-label="搜索工作流"
      />
    </label>
  );
}
