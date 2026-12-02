/**
 * 节点图编辑器：以当前修订为底稿编辑整份图。本地校验就地标注节点与连线；
 * 后端校验不落库，保存带预期修订，他人先存时返回 revision_conflict，不覆盖。
 */
import { Plus, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import {
  api,
  type NodeType,
  type Revision,
  type Workflow,
} from "@/api/workbench";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { beijingTime, shortId } from "@/lib/format";
import { RESULT_STATUS, RUN_STATUS, resultCountText } from "@/lib/labels";
import {
  blankGraph,
  defaultConfig,
  edgeKind,
  isStart,
  isTerminal,
  newId,
  removeEdge,
  removeNode,
  validate,
  type Graph,
  type NodeConfig,
  type NodeKind,
} from "@/lib/graph";
import { cn } from "@/lib/utils";

import { Canvas, type Overlay, type Selection } from "./canvas";
import { NodeForm, type Catalog } from "./node-form";

/** 修订读回的图与保存输入结构一致（价格读回为字符串，保存同样接受），补齐缺省字段即可作底稿。 */
function toDraft(r: Revision): Graph {
  return { ...blankGraph(), ...(structuredClone(r.graph) as unknown as Graph) };
}

const SET_NAME = {
  union: "并集",
  intersection: "交集",
  difference: "差集",
} as const;
const SORT_NAME = {
  single: "单项",
  lexicographic: "逐条件",
  weighted: "加权",
} as const;

export function GraphEditor({
  wf,
  revision,
  nodeTypes,
  onSaved,
  onClose,
}: {
  wf: Workflow;
  revision: Revision;
  nodeTypes: NodeType[];
  onSaved: () => void;
  onClose: () => void;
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
  const [revId, setRevId] = useState(wf.revision_id);
  const [baseline, setBaseline] = useState(() => JSON.stringify(base));
  const [sel, setSel] = useState<Selection>();
  const [checked, setChecked] = useState<string>();
  const [checkedScopes, setCheckedScopes] = useState<{
    trigger_scopes: [string, string[]][];
    unscoped_node_ids: string[];
  }>();
  const strategies = usePoll((s) => api.strategies({ limit: 100 }, s), []);
  const units = usePoll((s) => api.units({ limit: 100 }, s), []);
  const formulas = usePoll((s) => api.formulas({ limit: 100 }, s), []);
  // 画布叠加某一轮次的节点结果，便于对照修改；只读，不影响草稿。
  const [runId, setRunId] = useState<string>();
  const runs = usePoll(
    (s) => api.workflowRuns(wf.workflow_id, { limit: 20 }, s),
    [wf.workflow_id],
  );
  const runResults = usePoll(
    (s) =>
      runId
        ? api.runResults(runId, { limit: 200 }, s)
        : Promise.resolve(undefined),
    [runId],
  );
  const overlay = useMemo(() => {
    if (!runId || !runResults.data) return undefined;
    const m = new Map<string, Overlay>();
    for (const r of runResults.data.items) {
      const [label, tone] = RESULT_STATUS[r.status];
      const ok = r.status === "succeeded" || r.status === "partial";
      const kind = graph.nodes.find((n) => n.node_id === r.node_id)?.config.kind;
      m.set(r.node_id, {
        label,
        tone,
        count: ok && kind ? resultCountText(kind, r) : undefined,
        title: r.problem?.message,
      });
    }
    return m;
  }, [runId, runResults.data, graph.nodes]);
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
      ...issues.flatMap((i) => [i.node_id, i.edge_id]),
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
    setCheckedScopes(undefined);
    check.reset();
    save.reset();
  };

  const summary = (id: string): string => {
    const c = graph.nodes.find((n) => n.node_id === id)?.config;
    if (!c) return "";
    switch (c.kind) {
      case "trigger":
        return c.name;
      case "source":
        return (
          catalog.strategies.find((s) => s.strategy_id === c.strategy_id)
            ?.name ??
          (c.strategy_id || "未选策略")
        );
      case "positions":
        return c.unit_ids.length ? `${c.unit_ids.length} 个单元` : "未选单元";
      case "filter":
        return `${c.conditions.length} 个条件 · ${c.combine === "all" ? "全部满足" : "任一满足"}`;
      case "set":
        return SET_NAME[c.operation];
      case "sort":
        return `${SORT_NAME[c.method]} · ${c.terms.length} 项`;
      case "take":
        return `前 ${c.count} 项`;
      case "buy":
        return (
          catalog.units.find((u) => u.unit_id === c.unit_id)?.config.name ??
          (c.unit_id || "未选单元")
        );
      case "sell":
        return "沿用原单元";
      default:
        return "";
    }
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
  const connect = (a: string, b: string) => {
    if (
      a === b ||
      graph.edges.some((e) => e.source_node_id === a && e.target_node_id === b)
    )
      return;
    const sourceKind = graph.nodes.find((n) => n.node_id === a)!.config.kind;
    const edge = {
      edge_id: newId("e"),
      source_node_id: a,
      target_node_id: b,
      kind: edgeKind(sourceKind),
    };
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
    const result = await check.run(wf.workflow_id, graph);
    if (result) {
      setChecked(json);
      setCheckedScopes(result);
    }
  };
  const runSave = async () => {
    const saved = await save.run(wf.workflow_id, {
      expected_revision_id: revId,
      graph,
    });
    if (!saved) return;
    setRevId(saved.revision_id);
    setBaseline(json);
    setChecked(json);
    onSaved();
  };
  const close = () => {
    if (dirty && !window.confirm("放弃未保存的修改？")) return;
    onClose();
  };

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

  return (
    <Card className="overflow-hidden">
      <CardHeader
        title="编辑图"
        hint={`底稿为修订 ${shortId(revId, "r-")} · ${graph.nodes.length} 个节点 · ${graph.edges.length} 条连线 · 坐标不决定执行次序`}
        aside={
          <div className="flex items-center gap-1.5">
            {save.uncertain && (
              <span className="text-2xs text-warn-fg">
                保存结果未知，重试沿用原身份，不会重复写入
              </span>
            )}
            {dirty && <Badge tone="warn">未保存</Badge>}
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
              {check.pending ? "校验中…" : "后端校验"}
            </Button>
            <Button
              size="sm"
              variant="primary"
              disabled={save.pending || !dirty || issues.length > 0 || conflict}
              onClick={runSave}
            >
              {save.pending ? "保存中…" : "保存为新修订"}
            </Button>
          </div>
        }
      />
      {(issues.length > 0 || problem) && (
        <ul className="flex flex-col gap-1 border-b bg-destructive/5 px-4 py-2.5">
          {problem && (
            <li className="text-2xs text-fail-fg">
              {conflict
                ? "保存前已有新修订，本草稿未写入。关闭编辑器载入最新修订后再改。"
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
      )}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b bg-muted/40 px-4 py-2">
        {(
          [
            ["入口/来源", (k: NodeKind) => isStart(k)],
            ["处理", (k: NodeKind) => !isStart(k) && !isTerminal(k)],
            ["下单", (k: NodeKind) => isTerminal(k)],
          ] as const
        ).map(([group, match]) => {
          const types = nodeTypes.filter((t) => match(t.kind as NodeKind));
          if (!types.length) return null;
          return (
            <div key={group} className="flex items-center gap-1">
              <span className="mr-1 text-2xs text-muted-foreground">
                {group}
              </span>
              {types.map((t) => (
                <Button
                  key={t.kind}
                  size="sm"
                  onClick={() => addNode(t.kind as NodeKind)}
                >
                  <Plus />
                  {t.name}
                </Button>
              ))}
            </div>
          );
        })}
        <label className="ml-auto flex items-center gap-1.5 text-2xs text-muted-foreground">
          叠加轮次
          <select
            className="h-7 max-w-56 rounded-md border border-input bg-inset px-1.5 text-2xs text-foreground"
            value={runId ?? ""}
            onChange={(e) => setRunId(e.target.value || undefined)}
          >
            <option value="">不显示</option>
            {(runs.data?.items ?? []).map((r) => (
              <option key={r.run_id} value={r.run_id}>
                {beijingTime(r.started_at)} · {RUN_STATUS[r.status][0]}
                {r.revision_id !== revId ? " · 旧修订" : ""}
              </option>
            ))}
          </select>
        </label>
      </div>
      <div className="grid h-[clamp(440px,calc(100vh-380px),760px)] grid-cols-[minmax(0,1fr)_380px] grid-rows-[minmax(0,1fr)]">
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
        <aside className="flex h-full min-h-0 flex-col gap-3 overflow-y-auto border-l bg-card px-4 py-3">
          {node ? (
            <>
              <div className="sticky -top-3 z-10 -mt-3 flex min-w-0 items-center gap-2.5 border-b bg-card pt-3 pb-2.5">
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
                <label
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
                  <span className="relative h-4 w-7 rounded-full bg-input transition-colors after:absolute after:top-0.5 after:left-0.5 after:size-3 after:rounded-full after:bg-foreground after:transition-transform after:content-[''] peer-checked:bg-primary peer-checked:after:translate-x-3 peer-focus-visible:ring-1 peer-focus-visible:ring-ring" />
                  {node.enabled ? "已启用" : "已停用"}
                </label>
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
              {!node.enabled && (
                <p className="-mt-1 text-2xs text-faint">
                  停用后，该节点在轮次中记为已停用。
                </p>
              )}
              {issues.some((i) => i.node_id === node.node_id) && (
                <ul className="flex flex-col gap-1 rounded-md border border-destructive/40 bg-destructive/10 px-2.5 py-2">
                  {issues
                    .filter((i) => i.node_id === node.node_id)
                    .map((i, k) => (
                      <li key={k} className="text-2xs text-fail-fg">
                        {i.message}
                      </li>
                    ))}
                </ul>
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
            </>
          ) : edge ? (
            <>
              <h3 className="text-sm font-semibold">连线</h3>
              <p className="text-xs">
                {label(edge.source_node_id)}
                <span className="px-1.5 text-faint">→</span>
                {label(edge.target_node_id)}
              </p>
              <Button size="sm" className="self-start" onClick={removeSelected}>
                <Trash2 />
                删除连线
              </Button>
            </>
          ) : null}
          {/* 入口由显式节点表达；这里展示后端校验得到的运行范围。 */}
          <div className={cn("flex flex-col gap-3", (node || edge) && "hidden")}>
            <div className="flex flex-col gap-0.5 border-b pb-2.5">
              <h3 className="text-sm font-semibold">入口与运行范围</h3>
              <p className="text-2xs text-faint">
                添加触发入口后，从入口拖线到来源或持仓起点。多个入口可连接同一起点并分别手动运行；未接入口的完整子图会标为未参与。
              </p>
            </div>
            {checkedScopes ? (
              <div className="flex flex-col gap-2">
                {checkedScopes.trigger_scopes.map(([triggerId, nodeIds]) => (
                  <div key={triggerId} className="rounded-md border border-border-soft px-2.5 py-2">
                    <p className="text-xs font-medium">
                      {graph.nodes.find((n) => n.config.kind === "trigger" && n.config.trigger_id === triggerId)
                        ?.config.kind === "trigger"
                        ? (graph.nodes.find((n) => n.config.kind === "trigger" && n.config.trigger_id === triggerId)!.config as Extract<NodeConfig, { kind: "trigger" }>).name
                        : triggerId}
                    </p>
                    <p className="mt-1 text-2xs text-muted-foreground">运行 {nodeIds.length} 个节点</p>
                  </div>
                ))}
                {checkedScopes.unscoped_node_ids.length > 0 && (
                  <div className="rounded-md border border-dashed px-2.5 py-2 text-2xs text-muted-foreground">
                    未参与运行：{checkedScopes.unscoped_node_ids.map(label).join("、")}
                  </div>
                )}
              </div>
            ) : (
              <p className="rounded-md border border-dashed px-3 py-2.5 text-center text-2xs text-faint">
                后端校验通过后显示各入口覆盖范围。
              </p>
            )}
          </div>
        </aside>
      </div>
    </Card>
  );
}
