/**
 * 节点图编辑器：以当前修订为底稿编辑整份图，嵌在工作流工作室的编辑模式中。
 * 布局为「编辑工具条 → 节点面板 | 画布 | 检查器 → 校验问题」，与查看模式共用同一画布视觉。
 * 本地校验就地标注节点与连线；后端校验不落库，保存带预期修订，他人先存时返回 revision_conflict，不覆盖。
 */
import {
  CircleExclamationPoint,
  Copy,
  PencilRuler,
  Plus,
  Save,
  ShieldCheck,
  Spline,
  Trash2,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState, type RefObject } from "react";

import {
  api,
  type EntryImpact,
  type NodeType,
  type Revision,
  type Workflow,
} from "@/api/workbench";
import { newCommandKey } from "@/api/client";
import { EntryImpactPreview, EntryImpactSummary } from "@/components/entry-impact";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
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
   * 离开守卫：外层切换模式或工作流前调用，返回 true 表示可以离开。
   * 有未保存修改时先请用户确认放弃。
   */
  leaveGuard?: RefObject<(() => boolean) | null>;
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
  // 保存后留在编辑器：底稿修订与“已保存”基线由编辑器自己推进，不随父组件重挂载。
  const [revId, setRevId] = useState(revision.revision_id);
  const [savedImpact, setSavedImpact] = useState<EntryImpact[]>();
  const preview = useCallback(() => api.revisionImpact(newCommandKey(), wf.workflow_id, {
    expected_revision_id: revId, graph,
  }), [wf.workflow_id, revId, graph]);
  const [baseline, setBaseline] = useState(() => JSON.stringify(base));
  const [sel, setSel] = useState<Selection>();
  const [checked, setChecked] = useState<string>();
  const strategies = usePoll((s) => api.strategies({ limit: 100 }, s), []);
  const units = usePoll((s) => api.units({ limit: 100 }, s), []);
  const formulas = usePoll((s) => api.formulas({ limit: 100 }, s), []);
  const overlay = useMemo(() => {
    const entries = graph.nodes.filter(n => n.config.kind === "trigger").map(n => n.node_id);
    const reachable = reachableNodes(graph, entries);
    const statuses = new Map<string, Overlay>();
    for (const node of graph.nodes) {
      if (!reachable.has(node.node_id)) statuses.set(node.node_id, { label: "未参与运行", tone: "mute" });
    }
    return statuses;
  }, [graph]);
  const check = useCommand(api.validateGraph);
  const save = useCommand(api.saveRevision);

  const catalog: Catalog = {
    strategies: strategies.data?.items ?? [],
    units: units.data?.items ?? [],
    formulas: formulas.data?.items ?? [],
  };
  const kindName = (kind: string) =>
    nodeTypes.find((t) => t.kind === kind)?.name ?? kind;
  const issues = useMemo(() => validate(graph), [graph]);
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
      x: 24 + (i % 4) * 208,
      y: 24 + Math.floor(i / 4) * 88,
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
    if (await check.run(wf.workflow_id, graph)) setChecked(json);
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
    setChecked(json);
    onSaved();
  };
  const confirmLeave = () => !dirty || window.confirm("放弃未保存的修改？");
  const close = () => {
    if (!confirmLeave()) return;
    onClose();
  };
  useEffect(() => {
    if (!leaveGuard) return;
    leaveGuard.current = confirmLeave;
    return () => { leaveGuard.current = null; };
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
      <div className="flex min-h-11 flex-none flex-wrap items-center gap-x-3 gap-y-1.5 border-b bg-inset/60 px-4 py-1.5">
        <span className="flex items-center gap-1.5 text-xs font-semibold">
          <PencilRuler aria-hidden className="size-3.5 text-muted-foreground" />
          编辑草稿
        </span>
        <span className="font-mono text-2xs text-faint" title={revId}>
          底稿 {shortId(revId, "r-")} · {graph.nodes.length} 个节点 · {graph.edges.length} 条连线
        </span>
        <span className="hidden text-2xs text-faint 2xl:inline">坐标只用于展示，不决定执行次序</span>
        <div className="ml-auto flex items-center gap-1.5">
          {save.uncertain && (
            <span className="text-2xs text-warn-fg">
              保存结果未知，重试沿用原身份，不会重复写入
            </span>
          )}
          {dirty && <Badge tone="warn" dot>未保存</Badge>}
          {issues.length ? (
            <Badge tone="fail">{issues.length} 个问题</Badge>
          ) : problem ? (
            <Badge tone="fail">后端未通过</Badge>
          ) : checked === json ? (
            <Badge tone="ok">后端校验通过</Badge>
          ) : (
            <Badge>本地校验通过</Badge>
          )}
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
      {dirty && issues.length === 0 && <EntryImpactPreview load={preview} />}
      {!dirty && savedImpact && <EntryImpactSummary entries={savedImpact} saved />}

      <div className="grid min-h-[440px] flex-1 grid-cols-[188px_minmax(0,1fr)_360px] grid-rows-[minmax(0,1fr)]">
        <nav aria-label="节点面板" className="flex min-h-0 flex-col gap-4 overflow-y-auto border-r bg-card px-2.5 py-3">
          {groups.map(({ group, types }) => (
            <div key={group} className="flex flex-col gap-0.5">
              <h3 className="px-2 pb-1 text-2xs font-semibold tracking-[.08em] text-faint">{group}</h3>
              {types.map((t) => (
                <button
                  key={t.kind}
                  type="button"
                  title={`添加${t.name}`}
                  onClick={() => addNode(t.kind as NodeKind)}
                  className="group flex h-9 items-center gap-2.5 rounded-md px-1.5 text-left text-xs text-body hover:bg-overlay/[.04] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                >
                  <KindIcon kind={t.kind} className="size-6" />
                  <span className="min-w-0 flex-1 truncate">{t.name}</span>
                  <Plus aria-hidden className="size-3.5 text-faint opacity-0 transition-opacity group-hover:opacity-100" />
                </button>
              ))}
            </div>
          ))}
          <p className="mt-auto px-2 text-2xs leading-relaxed text-faint">
            点击添加到画布；拖动节点调整位置，选中后按 Delete 删除。
          </p>
        </nav>
        <div className="relative min-h-0 min-w-0">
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
        </div>
        <aside aria-label="检查器" className="flex min-h-0 flex-col overflow-y-auto border-l bg-card">
          {node ? (
            <>
              <div className="sticky top-0 z-10 flex min-w-0 items-center gap-2.5 border-b bg-card px-4 py-3">
                <KindIcon kind={node.config.kind} className="size-8" />
                <div className="min-w-0 flex-1">
                  <h3 className="text-sm font-semibold whitespace-nowrap">
                    {kindName(node.config.kind)}
                  </h3>
                  <p
                    className="truncate font-mono text-2xs text-faint"
                    title={node.node_id}
                  >
                    {shortId(node.node_id.replace(/^n_/, ""), "n-")}
                  </p>
                </div>
                {node.config.kind !== "trigger" && <label
                  className="flex shrink-0 cursor-pointer items-center gap-1.5 text-2xs text-muted-foreground"
                  title="停用的节点在轮次中记为已停用"
                >
                  <input
                    type="checkbox"
                    className="peer sr-only"
                    checked={node.enabled}
                    onChange={(e) =>
                      putNode(node.node_id, { enabled: e.target.checked })
                    }
                  />
                  <span className="relative h-4 w-7 rounded-full bg-input transition-colors after:absolute after:top-0.5 after:left-0.5 after:size-3 after:rounded-full after:bg-card after:shadow-sm after:transition-transform after:content-[''] peer-checked:bg-primary peer-checked:after:translate-x-3 peer-focus-visible:ring-1 peer-focus-visible:ring-ring" />
                  {node.enabled ? "已启用" : "已停用"}
                </label>}
                <Button
                  size="sm"
                  variant="ghost"
                  className="shrink-0 px-1.5"
                  aria-label="删除节点"
                  title="删除节点（Delete）"
                  onClick={removeSelected}
                >
                  <Trash2 />
                </Button>
              </div>
              <div className="flex flex-col gap-3 px-4 py-3">
                {!node.enabled && (
                  <p className="text-2xs text-faint">
                    停用后，该节点在轮次中记为已停用。
                  </p>
                )}
                {nodeIssues.length > 0 && (
                  <ul className="flex flex-col gap-1 rounded-md border border-destructive/40 bg-destructive/10 px-2.5 py-2">
                    {nodeIssues.map((i, k) => (
                      <li key={k} className="text-2xs text-fail-fg">
                        {i.message}
                      </li>
                    ))}
                  </ul>
                )}
                {node.config.kind === "trigger" && (
                  <Button size="sm" className="self-start" onClick={() => copyEntry(node)}><Copy />复制入口</Button>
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
            <div className="flex flex-col gap-3 px-4 py-3">
              <h3 className="flex items-center gap-2 text-sm font-semibold">
                <Spline aria-hidden className="size-4 text-muted-foreground" />
                {edge.kind==="start"?"启动连线":"数据连线"}
              </h3>
              <div className="flex flex-col gap-1 rounded-md border bg-inset px-3 py-2 text-xs">
                <span className="truncate">{label(edge.source_node_id)}</span>
                <span className="text-2xs text-faint">↓</span>
                <span className="truncate">{label(edge.target_node_id)}</span>
              </div>
              <Button size="sm" className="self-start" onClick={removeSelected}>
                <Trash2 />
                删除连线
              </Button>
            </div>
          ) : (
            <div className="flex flex-col gap-4 px-4 py-4">
              <div>
                <h3 className="text-sm font-semibold">检查器</h3>
                <p className="mt-1 text-2xs leading-relaxed text-faint">选中节点编辑配置，选中连线可删除。</p>
              </div>
              <ol className="flex flex-col gap-2.5 text-xs text-body">
                {[
                  "从节点面板添加「触发入口」，设置调度与时限",
                  "从入口右侧端口拖线到来源或持仓，建立启动连线",
                  "依次连接筛选、集合、排序、截取等处理节点",
                  "以买入或卖出节点收尾，保存为新修订",
                ].map((step, i) => (
                  <li key={step} className="flex gap-2.5">
                    <span className="grid size-5 flex-none place-items-center rounded-full bg-overlay/[.06] font-mono text-2xs text-muted-foreground">{i + 1}</span>
                    <span className="leading-5">{step}</span>
                  </li>
                ))}
              </ol>
            </div>
          )}
        </aside>
      </div>

      {(issues.length > 0 || problem) && (
        <section aria-label="校验问题" className="flex max-h-44 flex-none flex-col border-t bg-destructive/[.04]">
          <h3 className="flex flex-none items-center gap-2 px-4 pt-2 pb-1 text-2xs font-semibold text-fail-fg">
            <CircleExclamationPoint aria-hidden className="size-3.5" />
            校验问题 {issues.length + (problem ? 1 : 0)}
            <span className="font-normal text-faint">点问题定位到节点或连线</span>
          </h3>
          <ul className="flex min-h-0 flex-col gap-0.5 overflow-y-auto px-4 pb-2">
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
    </div>
  );
}
