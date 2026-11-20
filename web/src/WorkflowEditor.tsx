import { useEffect, useRef, useState } from "react";
import type { PointerEvent } from "react";

import { nodeLabels, workflowRequest, WorkflowRequestError } from "./workflow-graph";
import type { GraphIssue, GraphNode, NodeKind, Workflow, WorkflowGraph } from "./workflow-graph";
import WorkflowNodeSettings, { defaultConfig } from "./WorkflowNodeSettings";
import "./workflow-editor.css";

const emptyGraph = (): WorkflowGraph => ({ nodes: [], edges: [] });

export default function WorkflowEditor({ workflow, onSaved, onDirty }: { workflow: Workflow; onSaved: (value: Workflow) => void; onDirty: (dirty: boolean) => void }) {
  const [saved, setSaved] = useState(workflow);
  const [renamed, setRenamed] = useState(workflow.name);
  const [copyName, setCopyName] = useState(`${workflow.name} 副本`);
  const pendingCopy = useRef<{ name: string; expected_revision: number; request_id: string } | undefined>(undefined);
  const [graph, setGraph] = useState<WorkflowGraph>(workflow.graph || emptyGraph());
  const [selected, setSelected] = useState<string>();
  const [selectedEdge, setSelectedEdge] = useState<string>();
  const [connecting, setConnecting] = useState<string>();
  const [error, setError] = useState("");
  const [issues, setIssues] = useState<GraphIssue[]>([]);
  const [busy, setBusy] = useState(false);
  const svg = useRef<SVGSVGElement>(null);
  const settings = useRef<HTMLFormElement>(null);
  const drag = useRef<{ id: string; x: number; y: number } | undefined>(undefined);
  const graphDirty = JSON.stringify(graph) !== JSON.stringify(saved.graph || emptyGraph());
  const dirty = graphDirty || renamed !== saved.name;
  const current = graph.nodes.find((node) => node.node_id === selected);
  const locked = busy || Boolean(saved.archived);
  const label = (node: GraphNode) => `${nodeLabels[node.kind]} ${graph.nodes.indexOf(node) + 1}`;

  useEffect(() => { onDirty(dirty); }, [dirty, onDirty]);
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => { if (dirty) { event.preventDefault(); event.returnValue = ""; } };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  function update(node: GraphNode) { setGraph((old) => ({ ...old, nodes: old.nodes.map((item) => item.node_id === node.node_id ? node : item) })); }
  function add(kind: NodeKind) {
    const node: GraphNode = { node_id: crypto.randomUUID(), kind, position: { x: 30 + graph.nodes.length % 4 * 220, y: 40 + Math.floor(graph.nodes.length / 4) * 110 }, enabled: true, config: defaultConfig(kind) };
    setGraph({ ...graph, nodes: [...graph.nodes, node] }); setSelected(node.node_id); setSelectedEdge(undefined);
  }
  function connect(target: string) {
    if (!connecting || connecting === target || locked) return;
    setGraph((old) => ({ ...old, edges: [...old.edges, { edge_id: crypto.randomUUID(), source: connecting, target }] }));
    setConnecting(undefined);
  }
  function point(event: PointerEvent) {
    const bounds = svg.current!.getBoundingClientRect();
    return { x: (event.clientX - bounds.left) * 1000 / (bounds.width || 1000), y: (event.clientY - bounds.top) * 600 / (bounds.height || 600) };
  }
  async function save() {
    if (settings.current && !settings.current.reportValidity()) return;
    setBusy(true); setError(""); setIssues([]);
    try {
      const result = await workflowRequest(`/api/workflows/${saved.workflow_id}/graph`, "PUT", { expected_revision: saved.revision, graph });
      setSaved(result); setGraph(result.graph || emptyGraph()); onSaved(result);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "保存失败。"); if (reason instanceof WorkflowRequestError) setIssues(reason.issues); }
    finally { setBusy(false); }
  }

  async function manage(action: "reload" | "rename" | "copy" | "archive" | "restore") {
    if (action !== "rename" && dirty && !window.confirm("有未保存草稿，确定放弃后继续？")) return;
    setBusy(true); setError(""); setIssues([]);
    const base = `/api/workflows/${saved.workflow_id}`;
    try {
      let result: Workflow;
      if (action === "reload") result = await workflowRequest(base);
      else if (action === "rename") result = await workflowRequest(base, "PATCH", { name: renamed.trim(), expected_revision: saved.revision });
      else if (action === "copy") {
        if (pendingCopy.current?.name !== copyName.trim() || pendingCopy.current?.expected_revision !== saved.revision) pendingCopy.current = { name: copyName.trim(), expected_revision: saved.revision, request_id: crypto.randomUUID() };
        result = await workflowRequest(`${base}/copy`, "POST", pendingCopy.current); pendingCopy.current = undefined;
      } else result = await workflowRequest(`${base}/${action}`, "POST", { expected_revision: saved.revision });
      setSaved(result); setRenamed(result.name);
      if (action !== "rename") { setGraph(result.graph || emptyGraph()); setSelected(undefined); setSelectedEdge(undefined); setConnecting(undefined); }
      onSaved(result);
    } catch (reason) { setError(reason instanceof Error ? reason.message : "操作失败。"); if (reason instanceof WorkflowRequestError) setIssues(reason.issues); }
    finally { setBusy(false); }
  }

  return <section className="workflow-editor" aria-label="工作流编辑器">
    <header><h2>{saved.name}</h2><p>{saved.paused ? "暂停" : "运行"} · 提交授权{saved.submission_enabled ? "开启" : "关闭"}</p><p>已保存修订 {saved.revision}</p><strong>{dirty ? "未保存草稿" : "草稿与已保存修订一致"}</strong></header>
    {saved.archived && <p>已归档</p>}
    <div className="workflow-toolbar"><button disabled={locked || !graphDirty} onClick={() => void save()}>保存整图</button><button disabled={busy} onClick={() => void manage("reload")}>重新载入已保存修订</button>{(Object.keys(nodeLabels) as NodeKind[]).map((kind) => <button key={kind} disabled={locked} onClick={() => add(kind)}>新增{nodeLabels[kind]}</button>)}</div>
    <details><summary>名称、复制与归档</summary><div className="workflow-toolbar"><form onSubmit={(event) => { event.preventDefault(); void manage("rename"); }}><label>重命名<input required maxLength={100} value={renamed} disabled={busy} onChange={(event) => setRenamed(event.target.value)} /></label><button disabled={busy || !renamed.trim()}>保存名称</button></form><form onSubmit={(event) => { event.preventDefault(); void manage("copy"); }}><label>副本名称<input required maxLength={100} value={copyName} disabled={busy} onChange={(event) => setCopyName(event.target.value)} /></label><button disabled={busy || !copyName.trim()}>复制已保存修订</button></form><button disabled={busy} onClick={() => void manage(saved.archived ? "restore" : "archive")}>{saved.archived ? "恢复工作流" : "归档工作流"}</button></div></details>
    {error && <div role="alert"><p>{error}</p>{issues.map((issue, index) => <button key={index} onClick={() => { setSelected(issue.node_id); setSelectedEdge(issue.edge_id); }}>{issue.field}：{issue.message}</button>)}</div>}
    <p className="workflow-help">拖动节点调整位置；从输出圆点拖到输入圆点，或依次点击两端连线。位置不决定执行优先级。</p>
    {connecting && <p role="status">请选择输入端口。<button onClick={() => setConnecting(undefined)}>取消连线</button></p>}
    <div className="workflow-layout">
      <svg ref={svg} viewBox="0 0 1000 600" aria-label="工作流画布" onPointerMove={(event) => { if (!drag.current || locked) return; const node = graph.nodes.find((item) => item.node_id === drag.current!.id)!; const p = point(event); update({ ...node, position: { x: Math.max(10, Math.min(810, p.x - drag.current.x)), y: Math.max(10, Math.min(530, p.y - drag.current.y)) } }); }} onPointerUp={() => { drag.current = undefined; }} onPointerCancel={() => { drag.current = undefined; }}>
        <defs><marker id="workflow-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 0 L 10 5 L 0 10 z" /></marker></defs>
        {graph.edges.map((edge) => { const source = graph.nodes.find((node) => node.node_id === edge.source); const target = graph.nodes.find((node) => node.node_id === edge.target); if (!source || !target) return null; return <g key={edge.edge_id} role="button" tabIndex={0} aria-label={`连线 ${label(source)} → ${label(target)}`} onClick={() => setSelectedEdge(edge.edge_id)} onKeyDown={(event) => { if (event.key === "Enter") setSelectedEdge(edge.edge_id); }}><line x1={source.position.x + 180} y1={source.position.y + 30} x2={target.position.x} y2={target.position.y + 30} className={selectedEdge === edge.edge_id ? "workflow-edge selected" : "workflow-edge"} markerEnd="url(#workflow-arrow)" /></g>; })}
        {graph.nodes.map((node) => <g key={node.node_id} transform={`translate(${node.position.x} ${node.position.y})`}>
          <g role="button" tabIndex={0} aria-label={label(node)} onClick={() => { setSelected(node.node_id); setSelectedEdge(undefined); }} onKeyDown={(event) => { if (event.key === "Enter") setSelected(node.node_id); }} onPointerDown={(event) => { if (locked) return; setSelected(node.node_id); const p = point(event); drag.current = { id: node.node_id, x: p.x - node.position.x, y: p.y - node.position.y }; svg.current?.setPointerCapture?.(event.pointerId); }}><rect width="180" height="60" rx="8" className={selected === node.node_id ? "workflow-node selected" : "workflow-node"} /><text x="14" y="35">{label(node)}{node.enabled === false ? "（禁用）" : ""}</text></g>
          {!["source", "holdings"].includes(node.kind) && <circle role="button" tabIndex={0} aria-label={`${label(node)} 输入`} cx="0" cy="30" r="9" onPointerUp={() => connect(node.node_id)} onClick={() => connect(node.node_id)} onKeyDown={(event) => { if (event.key === "Enter") connect(node.node_id); }} />}
          {!["buy", "sell"].includes(node.kind) && <circle role="button" tabIndex={0} aria-label={`${label(node)} 输出`} cx="180" cy="30" r="9" onPointerDown={() => { if (!locked) setConnecting(node.node_id); }} onClick={() => { if (!locked) setConnecting(node.node_id); }} onKeyDown={(event) => { if (event.key === "Enter" && !locked) setConnecting(node.node_id); }} />}
        </g>)}
      </svg>
      <aside aria-label="节点配置"><form ref={settings} onSubmit={(event) => event.preventDefault()}><fieldset disabled={locked}>{current ? <><h3>{label(current)}</h3><p className="workflow-identity">{current.node_id}</p><label>启用<input type="checkbox" checked={current.enabled !== false} onChange={(event) => update({ ...current, enabled: event.target.checked })} /></label>
        <WorkflowNodeSettings key={current.node_id} node={current} nodes={graph.nodes} inputs={graph.edges.filter((edge) => edge.target === current.node_id).map((edge) => edge.source)} onChange={(config) => update({ ...current, config })} />
        <button type="button" onClick={() => { setGraph({ nodes: graph.nodes.filter((node) => node.node_id !== current.node_id), edges: graph.edges.filter((edge) => edge.source !== current.node_id && edge.target !== current.node_id) }); setSelected(undefined); }}>删除节点</button></> : <p>选择节点编辑配置。</p>}{selectedEdge && <button type="button" onClick={() => { setGraph({ ...graph, edges: graph.edges.filter((edge) => edge.edge_id !== selectedEdge) }); setSelectedEdge(undefined); }}>删除连线</button>}</fieldset></form></aside>
    </div>
  </section>;
}
