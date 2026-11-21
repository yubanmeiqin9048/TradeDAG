import { useRef, useState } from "react";
import type { Graph_Input, NodeConfig_Input, Node_Input, TradeRule_Input } from "./contract.generated";
import { Fields } from "./fields";
import { label } from "./labels";
import { Jump, Resource } from "./shared";
const trade: TradeRule_Input = {
  priority: 1,
  pricing: { mode: "ask", rank: 1, offset_pct: "0" },
  confirmation: "manual",
  opening_auction: false,
  closing_auction: false,
  pre_submit: false,
};
const configs: { [K in NodeConfig_Input["kind"]]: Extract<NodeConfig_Input, { kind: K }> } = {
  source: { kind: "source", strategy_id: "", wait_until: null, poll_seconds: 10 },
  positions: { kind: "positions", unit_ids: [] },
  filter: { kind: "filter", conditions: [], combine: "all" },
  set: { kind: "set", operation: "union", primary_node_id: null },
  sort: { kind: "sort", method: "single", terms: [] },
  take: { kind: "take", count: 1 },
  buy: { kind: "buy", unit_id: "", rule: trade },
  sell: { kind: "sell", rule: { ...trade, pricing: { mode: "bid", rank: 1, offset_pct: "0" } } },
};
const models = {
  source: "SourceNode",
  positions: "PositionsNode",
  filter: "FilterNode",
  set: "SetNode",
  sort: "SortNode",
  take: "TakeNode",
  buy: "BuyNode-Input",
  sell: "SellNode-Input",
} as const;
export function Canvas({
  graph,
  change,
  selected,
  select,
}: {
  graph: Graph_Input;
  change: (g: Graph_Input) => void;
  selected: string;
  select: (s: string) => void;
}) {
  const [target, setTarget] = useState("");
  const drag = useRef<{ id: string; x: number; y: number; link: boolean } | null>(null);
  const { nodes, edges } = graph,
    node = nodes.find((n) => n.node_id === selected);
  function edit(id: string, patch: Partial<Node_Input>) {
    change({ ...graph, nodes: nodes.map((n) => (n.node_id === id ? { ...n, ...patch } : n)) });
  }
  function add(kind: NodeConfig_Input["kind"]) {
    const n = {
      node_id: crypto.randomUUID(),
      x: 24 + (nodes.length % 3) * 190,
      y: 24 + Math.floor(nodes.length / 3) * 94,
      enabled: true,
      config: structuredClone(configs[kind]),
    };
    change({ ...graph, nodes: [...nodes, n] });
    select(n.node_id);
  }
  function link(from: string, to: string) {
    if (!to || from === to || edges.some((e) => e.source_node_id === from && e.target_node_id === to)) return;
    change({
      ...graph,
      edges: [...edges, { edge_id: crypto.randomUUID(), source_node_id: from, target_node_id: to }],
    });
  }
  const title = (n: Node_Input) => `${label(n.config.kind)} · ${n.node_id}`;
  const minX = Math.min(0, ...nodes.map((n) => n.x)),
    minY = Math.min(0, ...nodes.map((n) => n.y));
  return (
    <>
      <Resource op="node_types">
        {(types) => (
          <div className="tools">
            {types
              .filter((t) => Object.hasOwn(models, t.kind))
              .map((t) => (
                <button
                  title={`输入：${t.input_types.join("、") || "无"}`}
                  key={t.kind}
                  onClick={() => add(t.kind as keyof typeof models)}
                >
                  添加{t.name}
                </button>
              ))}
          </div>
        )}
      </Resource>
      <div className="editor">
        <section aria-label="流程画布" className="canvas">
          <div
            className="plane"
            style={{
              width: Math.max(580, ...nodes.map((n) => n.x - minX + 180)),
              height: Math.max(300, ...nodes.map((n) => n.y - minY + 90)),
            }}
            onDragOver={(e) => e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              const d = drag.current;
              drag.current = null;
              if (d && !d.link) {
                const rect = e.currentTarget.getBoundingClientRect();
                edit(d.id, {
                  x: Math.round(e.clientX - rect.left - d.x + minX),
                  y: Math.round(e.clientY - rect.top - d.y + minY),
                });
              }
            }}
          >
            <svg aria-hidden="true" width="100%" height="100%">
              <defs>
                <marker
                  id="arrow"
                  viewBox="0 0 10 10"
                  refX="9"
                  refY="5"
                  markerWidth="8"
                  markerHeight="8"
                  orient="auto-start-reverse"
                >
                  <path d="M0 0 L10 5 L0 10z" fill="#2c5d7c" />
                </marker>
              </defs>
              {edges.map((e) => {
                const a = nodes.find((n) => n.node_id === e.source_node_id),
                  b = nodes.find((n) => n.node_id === e.target_node_id);
                return (
                  a &&
                  b && (
                    <line
                      key={e.edge_id}
                      x1={a.x - minX + 142}
                      y1={a.y - minY + 20}
                      x2={b.x - minX}
                      y2={b.y - minY + 20}
                      stroke="#2c5d7c"
                      markerEnd="url(#arrow)"
                    />
                  )
                );
              })}
            </svg>
            {!nodes.length && <p>画布为空。使用上方按钮添加节点。</p>}
            {nodes.map((n) => (
              <div
                key={n.node_id}
                className="node"
                style={{ left: n.x - minX, top: n.y - minY }}
                onDragOver={(e) => e.preventDefault()}
                onDrop={(e) => {
                  if (drag.current?.link) {
                    e.stopPropagation();
                    e.preventDefault();
                    link(drag.current.id, n.node_id);
                    drag.current = null;
                  }
                }}
              >
                <button
                  draggable
                  aria-pressed={n === node}
                  title={n.node_id}
                  onDragStart={(e) => {
                    const r = e.currentTarget.getBoundingClientRect();
                    drag.current = { id: n.node_id, x: e.clientX - r.left, y: e.clientY - r.top, link: false };
                    e.dataTransfer.setData("text/plain", n.node_id);
                  }}
                  onClick={() => select(n.node_id)}
                >
                  {label(n.config.kind)}
                  {!n.enabled ? "（禁用）" : ""} <small>{n.node_id}</small>
                </button>
                <button
                  draggable
                  title="拖到目标节点建立连线"
                  onClick={() => select(n.node_id)}
                  onDragStart={(e) => {
                    drag.current = { id: n.node_id, x: 0, y: 0, link: true };
                    e.dataTransfer.setData("text/plain", n.node_id);
                  }}
                >
                  连线
                </button>
              </div>
            ))}
          </div>
        </section>
        <aside>
          <h3>节点设置</h3>
          {node ? (
            <>
              <p>{title(node)}</p>
              <Fields
                model="Node-Input"
                only={["x", "y", "enabled"]}
                value={node}
                change={(v) => edit(selected, v)}
              />
              <Fields
                model={models[node.config.kind]}
                value={node.config}
                change={(config) => edit(selected, { config })}
              />
              {node.config.kind === "buy" && node.config.unit_id && (
                <Jump to={{ area: "units", unit_id: node.config.unit_id }}>查看买入单元</Jump>
              )}
              <label>
                连线目标
                <select value={target} onChange={(e) => setTarget(e.target.value)}>
                  <option value="">选择节点</option>
                  {nodes
                    .filter((n) => n !== node)
                    .map((n) => (
                      <option key={n.node_id} value={n.node_id}>
                        {title(n)}
                      </option>
                    ))}
                </select>
              </label>
              <button disabled={!target || target === selected} onClick={() => link(selected, target)}>
                连接到目标
              </button>
              <button
                onClick={() => {
                  change({
                    ...graph,
                    nodes: nodes.filter((n) => n !== node),
                    edges: edges.filter((e) => ![e.source_node_id, e.target_node_id].includes(selected)),
                  });
                  select("");
                }}
              >
                删除节点及相连边
              </button>
            </>
          ) : (
            <p>在画布上选择节点以编辑配置。</p>
          )}
        </aside>
      </div>
      {!!edges.length && (
        <section>
          <h3>有向连线</h3>
          {edges.map((e) => (
            <p key={e.edge_id}>
              {e.edge_id}：{e.source_node_id} → {e.target_node_id}{" "}
              <button onClick={() => change({ ...graph, edges: edges.filter((x) => x !== e) })}>删除连线</button>
            </p>
          ))}
        </section>
      )}
      <details>
        <summary>整图日程与期限（北京时间）</summary>
        <Fields model="Graph-Input" omit={["nodes", "edges"]} value={graph} change={change} />
      </details>
    </>
  );
}
