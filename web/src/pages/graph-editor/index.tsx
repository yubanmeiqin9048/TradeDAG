/**
 * 节点图编辑器：以当前修订为底稿编辑整份图，嵌在工作流工作室的编辑模式中。
 * 布局为「编辑工具条 → 节点面板 | 画布 | 检查器 → 校验问题」，与查看模式共用同一画布视觉。
 * 本地校验就地标注节点与连线；后端校验不落库，保存带预期修订，他人先存时返回 revision_conflict，不覆盖。
 */
import {
  CircleExclamationPoint,
  CircleHelp,
  Copy,
  PanelLeftClose,
  PanelLeftOpen,
  PencilRuler,
  Plus,
  Save,
  ShieldCheck,
  Spline,
  Trash2,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from "react";

import {
  api,
  type EntryImpact,
  type NodeType,
  type Revision,
  type Workflow,
} from "@/api/workbench";
import { newCommandKey } from "@/api/client";
import { EntryImpactPopover, summarizeEntryImpact } from "@/components/entry-impact";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { shortId } from "@/lib/format";

import {
  blankGraph,
  defaultConfig,
  isStart,
  isTerminal,
  newId,
  connectionKind,
  reachableNodes,
  removeEdge,
  removeNode,
  validate,
  type Graph,
  type DraftNode,
  type NodeConfig,
  type NodeKind,
} from "@/lib/graph";
import { nodeSummary } from "@/lib/node-summary";
import { cn } from "@/lib/utils";

import { Canvas, KindIcon, type Overlay, type Selection } from "./canvas";
import { NodeForm, type Catalog } from "./node-form";


/** 修订读回的图与保存输入结构一致（价格读回为字符串，保存同样接受），补齐缺省字段即可作底稿。 */
function toDraft(r: Revision): Graph {
  return { ...blankGraph(), ...(structuredClone(r.graph) as unknown as Graph) };
}

/** 仅含节点逻辑配置与连线的结构指纹；拖动改坐标不会改变它，避免触发入口影响重查与重复校验。 */
function structureOf(g: Graph): string {
  return JSON.stringify({
    nodes: g.nodes.map(({ node_id, enabled, config }) => ({ node_id, enabled, config })),
    edges: g.edges,
  });
}

/** 离开编辑器前的异步确认守卫：无未保存修改时立即执行，有修改时弹出确认弹窗。 */
export type LeaveGuard = (proceed: () => void) => void;

export function GraphEditor({
  wf,
  revision,
  nodeTypes,
  onSaved,
  onClose,
  leaveGuard,
}: {
  wf: Workflow;
  revision: Revision;
  nodeTypes: NodeType[];
  onSaved: () => void;
  onClose: () => void;
  /**
   * 离开守卫：外层切换模式或工作流前调用，有未保存修改时弹出确认弹窗。
   */
  leaveGuard?: RefObject<LeaveGuard | null>;
}) {
  /** 保留用户摆放的位置；底稿有负坐标时只整体平移回画布内，相对位置不变，不算未保存修改。 */
  const base = useMemo(() => {
    const g = toDraft(revision);
    const dx = Math.min(0, ...g.nodes.map((n) => n.x));
    const dy = Math.min(0, ...g.nodes.map((n) => n.y));
    if (!dx && !dy) return g;
    return {
      ...g,
      nodes: g.nodes.map((n) => ({
        ...n,
        x: n.x - dx + (dx ? 24 : 0),
        y: n.y - dy + (dy ? 24 : 0),
      })),
    };
  }, [revision]);
  const [graph, setGraph] = useState(base);
  const graphRef = useRef(graph);
  graphRef.current = graph;
  // 保存后留在编辑器：底稿修订与“已保存”基线由编辑器自己推进，不随父组件重挂载。
  const [revId, setRevId] = useState(revision.revision_id);
  const [savedImpact, setSavedImpact] = useState<EntryImpact[]>();
  const structure = useMemo(() => structureOf(graph), [graph]);
  const [baseline, setBaseline] = useState(() => JSON.stringify(base));
  const [baseStructure, setBaseStructure] = useState(() => structureOf(base));
  // 入口影响仅取决于图结构与连线，不随节点坐标变化重发请求。
  const preview = useCallback(
    () =>
      api.revisionImpact(newCommandKey(), wf.workflow_id, {
        expected_revision_id: revId,
        graph: graphRef.current,
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [wf.workflow_id, revId, structure],
  );
  const [sel, setSel] = useState<Selection>();
  const [checked, setChecked] = useState<string>();
  const [paletteOpen, setPaletteOpen] = useState(true);
  const [pendingLeave, setPendingLeave] = useState<(() => void) | null>(null);
  const strategies = usePoll((s) => api.strategies({ limit: 100 }, s), []);
  const units = usePoll((s) => api.units({ limit: 100 }, s), []);
  const formulas = usePoll((s) => api.formulas({ limit: 100 }, s), []);
  const overlay = useMemo(() => {
    const g = graphRef.current;
    const entries = g.nodes.filter((n) => n.config.kind === "trigger").map((n) => n.node_id);
    const reachable = reachableNodes(g, entries);
    const statuses = new Map<string, Overlay>();
    for (const node of g.nodes) {
      if (!reachable.has(node.node_id)) statuses.set(node.node_id, { label: "未参与运行", tone: "mute" });
    }
    return statuses;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [structure]);
  const check = useCommand(api.validateGraph);
  const save = useCommand(api.saveRevision);

  const catalog: Catalog = {
    strategies: strategies.data?.items ?? [],
    units: units.data?.items ?? [],
    formulas: formulas.data?.items ?? [],
  };
  const kindName = (kind: string) =>
    nodeTypes.find((t) => t.kind === kind)?.name ?? kind;
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const issues = useMemo(() => validate(graphRef.current), [structure]);
  const problem = (save.error ?? check.error)?.problem;
  const flagged = new Set(
    [
      ...issues.flatMap((i) => [i.entry_id, i.node_id, i.edge_id]),
      problem?.entry_id,
      problem?.node_id,
      problem?.edge_id,
    ].filter((x): x is string => !!x),
  );
  const json = JSON.stringify(graph);
  const dirty = json !== baseline;
  const structuralDirty = structure !== baseStructure;
  const conflict = problem?.code === "revision_conflict";

  /** 结构性修改：清掉过时的校验结论与后端问题。 */
  const update = (g: Graph) => {
    setGraph(g);
    setChecked(undefined);
    check.reset();
    save.reset();
  };

  // 与运行模式共用同一摘要，切换模式时节点副标题保持一致。
  const summary = (id: string): string => {
    const c = graph.nodes.find((n) => n.node_id === id)?.config;
    return c ? nodeSummary(c, catalog) : "";
  };

  const addNode = (kind: NodeKind) => {
    const i = graph.nodes.length;
    const node = {
      node_id: newId("n"),
      // 避开左侧悬浮节点面板区域，让新节点直接出现在画布中央视野内。
      x: 248 + (i % 3) * 208,
      y: 40 + Math.floor(i / 3) * 96,
      enabled: true,
      config: defaultConfig(kind),
    };
    update({ ...graph, nodes: [...graph.nodes, node] });
    setSel({ node: node.node_id });
  };
  const copyEntry = (node: DraftNode) => {
    if (node.config.kind !== "trigger") return;
    const copy = {
      ...node,
      node_id: newId("n"),
      x: node.x + 24,
      y: node.y + 76,
      config: { ...node.config, name: `${node.config.name} 副本` },
    };
    const starts = graph.edges
      .filter(e => e.kind === "start" && e.source_node_id === node.node_id)
      .map(e => ({ ...e, edge_id: newId("e"), source_node_id: copy.node_id }));
    update({ nodes: [...graph.nodes, copy], edges: [...graph.edges, ...starts] });
    setSel({ node: copy.node_id });
    toast.info("已复制触发入口", copy.config.name);
  };

  const connect = (a: string, b: string) => {
    if (
      a === b ||
      graph.edges.some((e) => e.source_node_id === a && e.target_node_id === b)
    )
      return;
    const source = graph.nodes.find(n=>n.node_id===a);
    const target = graph.nodes.find(n=>n.node_id===b);
    const kind = source && target && connectionKind(source.config.kind,target.config.kind);
    if (!kind) return;
    const edge = {kind, edge_id: newId("e"), source_node_id: a, target_node_id: b };
    update({ ...graph, edges: [...graph.edges, edge] });
    setSel({ edge: edge.edge_id });
  };
  const putNode = (
    id: string,
    patch: { config?: NodeConfig; enabled?: boolean },
  ) =>
    update({
      ...graph,
      nodes: graph.nodes.map((n) =>
        n.node_id === id ? { ...n, ...patch } : n,
      ),
    });
  const removeSelected = () => {
    if (!sel) return;
    update(
      "node" in sel ? removeNode(graph, sel.node) : removeEdge(graph, sel.edge),
    );
    setSel(undefined);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (
        e.key !== "Delete" ||
        ["INPUT", "SELECT", "TEXTAREA"].includes(t.tagName)
      )
        return;
      removeSelected();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const runCheck = async () => {
    if (await check.run(wf.workflow_id, graph)) {
      setChecked(structure);
      toast.success("后端校验通过", `${graph.nodes.length} 个节点 · ${graph.edges.length} 条连线`);
    }
  };
  const runSave = async () => {
    const saved = await save.run(wf.workflow_id, {
      expected_revision_id: revId,
      graph,
    });
    if (!saved) return;
    setRevId(saved.revision_id);
    setSavedImpact(saved.affected_entries);
    setBaseline(json);
    setBaseStructure(structure);
    setChecked(structure);
    onSaved();
    toast.success("已保存为新修订", `${shortId(saved.revision_id, "r-")} · ${summarizeEntryImpact(saved.affected_entries)}`);
  };
  const requestLeave: LeaveGuard = (proceed) => {
    if (!dirty) {
      proceed();
      return;
    }
    setPendingLeave(() => proceed);
  };
  const close = () => requestLeave(onClose);
  useEffect(() => {
    if (!leaveGuard) return;
    leaveGuard.current = requestLeave;
    return () => {
      leaveGuard.current = null;
    };
  });

  const node =
    sel && "node" in sel
      ? graph.nodes.find((n) => n.node_id === sel.node)
      : undefined;
  const edge =
    sel && "edge" in sel
      ? graph.edges.find((e) => e.edge_id === sel.edge)
      : undefined;
  const label = (id: string) => {
    const n = graph.nodes.find((x) => x.node_id === id);
    return n ? `${kindName(n.config.kind)} · ${summary(id)}` : id;
  };

  // 节点面板按数据流向分组：入口 → 起点 → 处理 → 下单。
  const groups = (
    [
      ["入口", (k: NodeKind) => k === "trigger"],
      ["起点", (k: NodeKind) => isStart(k)],
      ["处理", (k: NodeKind) => k !== "trigger" && !isStart(k) && !isTerminal(k)],
      ["下单", (k: NodeKind) => isTerminal(k)],
    ] as const
  ).map(([group, match]) => ({ group, types: nodeTypes.filter((t) => match(t.kind as NodeKind)) }))
    .filter((g) => g.types.length);
  const nodeIssues = node ? issues.filter((i) => i.node_id === node.node_id) : [];

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex h-11 flex-none items-center gap-x-3 overflow-x-auto border-b bg-card/90 px-5 whitespace-nowrap backdrop-blur-xs [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
        <span className="flex flex-none items-center gap-1.5 text-xs font-semibold">
          <PencilRuler aria-hidden className="size-3.5 text-info" />
          编辑草稿
        </span>
        <Tip content={`当前底稿修订：${revId}`}>
          <span className="min-w-0 truncate font-mono text-2xs text-faint">
            底稿 {shortId(revId, "r-")} · {graph.nodes.length} 个节点 · {graph.edges.length} 条连线
          </span>
        </Tip>
        <span className="hidden flex-none text-2xs text-faint 2xl:inline">坐标只用于展示，不决定执行次序</span>
        <div className="ml-auto flex flex-none items-center gap-1.5">
          {dirty && <Badge tone="warn" dot>未保存</Badge>}
          {issues.length ? (
            <Badge tone="fail">{issues.length} 个问题</Badge>
          ) : problem ? (
            <Badge tone="fail">后端未通过</Badge>
          ) : checked === structure ? (
            <Badge tone="ok">后端校验通过</Badge>
          ) : (
            <Badge>本地校验通过</Badge>
          )}
          <EntryImpactPopover
            load={structuralDirty && issues.length === 0 ? preview : undefined}
            savedEntries={!dirty ? savedImpact : undefined}
          />
          <span className="mx-1 h-4 w-px bg-border" aria-hidden />
          <Button size="sm" variant="ghost" onClick={close}>
            关闭
          </Button>
          <Button
            size="sm"
            disabled={check.pending || issues.length > 0}
            onClick={runCheck}
          >
            <ShieldCheck />
            {check.pending ? "校验中…" : "后端校验"}
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={save.pending || !dirty || issues.length > 0 || conflict}
            onClick={runSave}
          >
            <Save />
            {save.pending ? "保存中…" : "保存为新修订"}
          </Button>
        </div>
      </div>
      {save.uncertain && (
        <Banner tone="warn">
          保存结果未知：再次点击「保存为新修订」会沿用原身份，不会重复写入。
        </Banner>
      )}

      {/* 全出血无限画布舞台：节点面板与属性检查器作为毛玻璃悬浮岛覆盖在画布之上，未选中节点时画布完整铺满视野。 */}
      <div className="relative min-h-[440px] flex-1 overflow-hidden">
        <Canvas
          graph={graph}
          kindName={kindName}
          summary={summary}
          selection={sel}
          flagged={flagged}
          overlay={overlay}
          onSelect={setSel}
          onMove={(id, x, y) =>
            setGraph((g) => ({
              ...g,
              nodes: g.nodes.map((n) =>
                n.node_id === id ? { ...n, x, y } : n,
              ),
            }))
          }
          onConnect={connect}
        />

        {/* 左侧悬浮节点面板岛（可折叠为轻量按钮） */}
        {paletteOpen ? (
          <nav
            aria-label="节点面板"
            className="absolute top-4 left-4 z-20 flex max-h-[calc(100%-2rem)] w-[204px] flex-col overflow-hidden rounded-xl border bg-card/94 shadow-popover backdrop-blur-md"
          >
            <div className="flex h-10 flex-none items-center justify-between border-b px-3">
              <span className="text-xs font-semibold">节点面板</span>
              <Tip content="收起节点面板">
                <button
                  type="button"
                  aria-label="收起节点面板"
                  onClick={() => setPaletteOpen(false)}
                  className="grid size-6 place-items-center rounded-md text-faint hover:bg-overlay/[.05] hover:text-foreground"
                >
                  <PanelLeftClose className="size-3.5" />
                </button>
              </Tip>
            </div>
            <div className="flex min-h-0 flex-1 flex-col gap-3.5 overflow-y-auto px-2.5 py-3">
              {groups.map(({ group, types }) => (
                <div key={group} className="flex flex-col gap-0.5">
                  <h3 className="px-2 pb-1 text-2xs font-semibold tracking-[.08em] text-faint">{group}</h3>
                  {types.map((t) => (
                    <Tip key={t.kind} side="right" content={`点击添加「${t.name}」节点到画布`}>
                      <button
                        type="button"
                        onClick={() => addNode(t.kind as NodeKind)}
                        className="group flex h-9 items-center gap-2.5 rounded-lg px-1.5 text-left text-xs text-body transition-colors hover:bg-overlay/[.05] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                      >
                        <KindIcon kind={t.kind} className="size-6" />
                        <span className="min-w-0 flex-1 truncate">{t.name}</span>
                        <Plus aria-hidden className="size-3.5 text-faint opacity-0 transition-opacity group-hover:opacity-100" />
                      </button>
                    </Tip>
                  ))}
                </div>
              ))}
            </div>
            <p className="flex-none border-t bg-inset/60 px-3 py-2 text-2xs leading-relaxed text-faint">
              点击添加节点 · 拖端口连线 · Delete 删除
            </p>
          </nav>
        ) : (
          <div className="absolute top-4 left-4 z-20">
            <Button
              size="sm"
              className="rounded-xl bg-card/94 shadow-popover backdrop-blur-md"
              onClick={() => setPaletteOpen(true)}
            >
              <PanelLeftOpen />
              添加节点
            </Button>
          </div>
        )}

        {/* 右侧按需悬浮检查器岛：选中节点或连线时滑出，未选中时仅留右上角轻量编排引导浮标，不占用画布空间。 */}
        {node || edge ? (
          <aside
            aria-label="检查器"
            className="absolute top-4 right-4 bottom-16 z-20 flex w-[400px] flex-col overflow-hidden rounded-xl border bg-card/96 shadow-popover backdrop-blur-md"
          >
            {node ? (
              <>
                <div className="flex flex-none min-w-0 items-center gap-2.5 border-b bg-inset/45 px-4 py-3">
                  <KindIcon kind={node.config.kind} className="size-9 rounded-lg" />
                  <div className="min-w-0 flex-1">
                    <h3 className="text-sm font-semibold whitespace-nowrap">
                      {kindName(node.config.kind)}
                    </h3>
                    <Tip content={`节点标识：${node.node_id}`}>
                      <p className="mt-0.5 truncate font-mono text-2xs text-faint">
                        {shortId(node.node_id.replace(/^n_/, ""), "n-")}
                        {node.config.kind !== "trigger" && ` · ${node.enabled ? "已启用" : "已停用"}`}
                      </p>
                    </Tip>
                  </div>
                  {node.config.kind !== "trigger" && (
                    <Tip content="停用的节点在轮次中记为已停用">
                      <label className="flex shrink-0 cursor-pointer items-center gap-1.5 text-2xs text-muted-foreground">
                        <input
                          type="checkbox"
                          className="peer sr-only"
                          checked={node.enabled}
                          onChange={(e) =>
                            putNode(node.node_id, { enabled: e.target.checked })
                          }
                        />
                        <span className="relative h-4 w-7 rounded-full bg-input transition-colors after:absolute after:top-0.5 after:left-0.5 after:size-3 after:rounded-full after:bg-card after:shadow-sm after:transition-transform after:content-[''] peer-checked:bg-primary peer-checked:after:translate-x-3 peer-focus-visible:ring-1 peer-focus-visible:ring-ring" />
                      </label>
                    </Tip>
                  )}
                  <Tip content="删除节点（Delete）">
                    <Button
                      size="sm"
                      variant="ghost"
                      className="shrink-0 px-1.5 hover:border-destructive/35 hover:text-fail-fg"
                      aria-label="删除节点"
                      onClick={removeSelected}
                    >
                      <Trash2 />
                    </Button>
                  </Tip>
                  <Tip content="关闭检查器">
                    <button
                      type="button"
                      aria-label="关闭检查器"
                      onClick={() => setSel(undefined)}
                      className="grid size-7 shrink-0 place-items-center rounded-md text-faint hover:bg-overlay/[.05] hover:text-foreground"
                    >
                      <X className="size-3.5" />
                    </button>
                  </Tip>
                </div>
                <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-4 py-3.5">
                  {!node.enabled && (
                    <Banner tone="mute" variant="inline">
                      当前节点已停用，轮次执行时不会参与计算。
                    </Banner>
                  )}
                  {nodeIssues.length > 0 && (
                    <div className="rounded-xl border border-destructive/35 bg-destructive/10 px-3 py-2.5">
                      <p className="mb-1 flex items-center gap-1.5 text-2xs font-semibold text-fail-fg">
                        <CircleExclamationPoint aria-hidden className="size-3.5" />
                        需修正 {nodeIssues.length} 项配置问题
                      </p>
                      <ul className="list-disc space-y-0.5 pl-4">
                        {nodeIssues.map((i, k) => (
                          <li key={k} className="text-2xs text-fail-fg">
                            {i.message}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {node.config.kind === "trigger" && (
                    <div className="flex items-center justify-between rounded-lg border border-border-soft bg-inset/45 px-3 py-2">
                      <span className="text-2xs text-muted-foreground">快捷复用入口与启动连线</span>
                      <Button size="sm" variant="ghost" className="h-6 bg-card px-2" onClick={() => copyEntry(node)}>
                        <Copy />
                        复制入口
                      </Button>
                    </div>
                  )}
                  <NodeForm
                    key={node.node_id}
                    config={node.config}
                    catalog={catalog}
                    inputs={graph.edges
                      .filter((e) => e.target_node_id === node.node_id)
                      .map((e) => ({
                        id: e.source_node_id,
                        label: label(e.source_node_id),
                      }))}
                    onChange={(config) => putNode(node.node_id, { config })}
                  />
                </div>
              </>
            ) : edge ? (
              <>
                <div className="flex flex-none items-center gap-2 border-b bg-card px-4 py-3">
                  <Spline aria-hidden className="size-4 text-muted-foreground" />
                  <h3 className="text-sm font-semibold">
                    {edge.kind === "start" ? "启动连线" : "数据连线"}
                  </h3>
                  <button
                    type="button"
                    aria-label="关闭检查器"
                    onClick={() => setSel(undefined)}
                    className="ml-auto grid size-7 place-items-center rounded-md text-faint hover:bg-overlay/[.05] hover:text-foreground"
                  >
                    <X className="size-3.5" />
                  </button>
                </div>
                <div className="flex flex-col gap-3 px-4 py-3">
                  <div className="flex flex-col gap-1 rounded-lg border bg-inset px-3 py-2 text-xs">
                    <span className="truncate">{label(edge.source_node_id)}</span>
                    <span className="text-2xs text-faint">↓</span>
                    <span className="truncate">{label(edge.target_node_id)}</span>
                  </div>
                  <Button size="sm" variant="danger" className="self-start" onClick={removeSelected}>
                    <Trash2 />
                    删除连线
                  </Button>
                </div>
              </>
            ) : null}
          </aside>
        ) : (
          <div className="absolute top-4 right-4 z-20 flex items-center gap-2">
            <Popover>
              <PopoverTrigger asChild>
                <button
                  type="button"
                  className="inline-flex h-8 items-center gap-1.5 rounded-xl border bg-card/92 px-3 text-2xs font-medium text-muted-foreground shadow-popover backdrop-blur-md transition-colors hover:text-foreground"
                >
                  <CircleHelp className="size-3.5 text-info" />
                  编排指南 · 点选节点编辑配置
                </button>
              </PopoverTrigger>
              <PopoverContent align="end" className="w-80 p-4">
                <h3 className="text-xs font-semibold">快速编排步骤</h3>
                <p className="mt-1 text-2xs leading-relaxed text-faint">
                  点击画布上的任意节点即可滑出属性检查器；选中连线可按 Delete 删除。
                </p>
                <ol className="mt-3 flex flex-col gap-2 text-xs text-body">
                  {[
                    "从左侧节点面板添加「触发入口」，设置调度与时限",
                    "从入口右侧端口拖线到来源或持仓，建立启动连线",
                    "依次连接筛选、集合、排序、截取等处理节点",
                    "以买入或卖出节点收尾，点击「保存为新修订」",
                  ].map((step, i) => (
                    <li key={step} className="flex gap-2">
                      <span className="grid size-5 flex-none place-items-center rounded-full bg-overlay/[.06] font-mono text-2xs text-muted-foreground">
                        {i + 1}
                      </span>
                      <span className="leading-5">{step}</span>
                    </li>
                  ))}
                </ol>
              </PopoverContent>
            </Popover>
          </div>
        )}
      </div>

      {(issues.length > 0 || problem) && (
        <section aria-label="校验问题" className="flex max-h-40 flex-none flex-col border-t border-destructive/25 bg-card shadow-[0_-4px_16px_rgb(220_38_38/.06)]">
          <h3 className="flex flex-none items-center gap-2 border-b border-border-soft bg-destructive/[.06] px-5 py-2 text-2xs font-semibold text-fail-fg">
            <CircleExclamationPoint aria-hidden className="size-3.5" />
            校验问题 {issues.length + (problem ? 1 : 0)}
            <span className="font-normal text-muted-foreground">点问题定位到对应节点或连线并打开检查器</span>
          </h3>
          <ul className="flex min-h-0 flex-col gap-1 overflow-y-auto px-5 py-2">
            {problem && (
              <li className="text-2xs text-fail-fg">
                {conflict
                  ? `预期修订 ${revId}，当前修订 ${problem.current_revision_id}。关闭编辑器载入最新修订后再改。`
                  : `后端：${problem.message}`}
                {problem.field && !conflict && (
                  <span className="ml-1.5 font-mono text-faint">
                    {problem.field}
                  </span>
                )}
              </li>
            )}
            {issues.map((i, k) => (
              <li key={k}>
                <button
                  className={cn(
                    "text-left text-2xs text-fail-fg",
                    (i.node_id || i.edge_id) && "hover:underline",
                  )}
                  onClick={() =>
                    i.node_id
                      ? setSel({ node: i.node_id })
                      : i.edge_id && setSel({ edge: i.edge_id })
                  }
                >
                  {i.node_id
                    ? `${label(i.node_id)}：`
                    : i.edge_id
                      ? "连线："
                      : ""}
                  {i.message}
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      <ConfirmDialog
        open={!!pendingLeave}
        onOpenChange={(open) => !open && setPendingLeave(null)}
        tone="warn"
        title="放弃未保存的修改？"
        description="当前节点图有尚未保存的改动，离开后草稿不会被保留。"
        confirmLabel="放弃修改"
        cancelLabel="继续编辑"
        onConfirm={() => {
          const proceed = pendingLeave;
          setPendingLeave(null);
          proceed?.();
        }}
      />
    </div>
  );
}
