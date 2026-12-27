import { CircleAlert, Columns3, Copy, Pencil, Play, Trash2, X } from "lucide-react";

import type { Problem } from "@/shared/api/client";
import { shortId } from "@/shared/lib/format";
import { TRADE_ACTION_LABEL } from "@/shared/lib/labels";
import { Banner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Switch } from "@/shared/ui/switch";
import { Tip } from "@/shared/ui/tooltip";

import type { Selection } from "./canvas";
import { KindIcon } from "./flow/kind-icon";
import { entryHasTradePath, findPort, type DraftNode, type Graph, type GraphWarning, type NodeConfig } from "./lib/graph";
import { NodeForm, type Catalog } from "./node-form";

export function InspectorDrawer({
  workflowId,
  graph,
  node,
  sel,
  readOnly,
  catalog,
  issues,
  warnings,
  dryRunPending,
  kindName,
  labelOf,
  onPutNode,
  onClose,
  onOpenDebug,
  onRunToNode,
  onCopyEntry,
  onDuplicateNode,
  onRemoveSelected,
  onFocusRoutePort,
  onRequestDeleteRule,
}: {
  workflowId: string;
  graph: Graph;
  node: DraftNode;
  sel: Selection;
  readOnly: boolean;
  catalog: Catalog;
  issues: Problem[];
  warnings: GraphWarning[];
  dryRunPending: boolean;
  kindName: (kind: string) => string;
  labelOf: (id: string) => string;
  onPutNode: (id: string, patch: { config?: NodeConfig; enabled?: boolean; name?: string }) => void;
  onClose: () => void;
  onOpenDebug: (nodeId: string) => void;
  onRunToNode: (nodeId: string) => void;
  onCopyEntry: (node: DraftNode) => void;
  onDuplicateNode: (nodeId: string) => void;
  onRemoveSelected: () => void;
  onFocusRoutePort: (nodeId: string, portId: string) => void;
  onRequestDeleteRule: (nodeId: string, portId: string) => void;
}) {
  const nodeIssues = issues.filter((i) => i.node_id === node.node_id);

  return (
    <aside
      aria-label="检查器"
      className="absolute inset-y-2 right-2 z-30 flex w-[min(376px,calc(100%-16px))] flex-none flex-col overflow-hidden rounded-xl border border-border bg-card shadow-popover xl:static xl:inset-auto xl:z-auto xl:w-[368px] xl:rounded-none xl:border-0 xl:border-l xl:border-border-soft xl:shadow-none 2xl:w-[392px]"
    >
      <div className="flex flex-none flex-col gap-2 border-b border-border-soft px-3.5 py-2.5">
        <div className="flex min-w-0 items-center gap-2.5">
          <KindIcon
            kind={node.config.kind}
            action={node.config.kind === "trade" ? node.config.action : undefined}
            className="size-7 shrink-0 rounded-lg"
          />
          <div className="group/title min-w-0 flex-1">
            <div className="flex min-w-0 items-center gap-1">
              {node.config.kind === "trigger" ? (() => {
                const triggerConfig = node.config;
                return (
                  <input
                    type="text"
                    aria-label="入口名称"
                    placeholder="触发入口"
                    value={triggerConfig.name}
                    disabled={readOnly}
                    onChange={(e) =>
                      onPutNode(node.node_id, { config: { ...triggerConfig, name: e.target.value } })
                    }
                    onKeyDown={(e) => {
                      if (e.key === "Enter") e.currentTarget.blur();
                    }}
                    className="-ml-1.5 min-w-0 flex-1 truncate rounded-md bg-transparent px-1.5 py-0.5 text-sm font-semibold text-foreground placeholder:text-foreground/75 transition-colors hover:bg-inset focus:bg-inset/70 focus:ring-1 focus:ring-ring focus:outline-none"
                  />
                );
              })() : (
                <input
                  type="text"
                  aria-label="节点名称"
                  placeholder={
                    node.config.kind === "trade"
                      ? TRADE_ACTION_LABEL[node.config.action]
                      : kindName(node.config.kind)
                  }
                  value={node.name ?? ""}
                  disabled={readOnly}
                  onChange={(e) => onPutNode(node.node_id, { name: e.target.value })}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") e.currentTarget.blur();
                  }}
                  className="-ml-1.5 min-w-0 flex-1 truncate rounded-md bg-transparent px-1.5 py-0.5 text-sm font-semibold text-foreground placeholder:text-foreground transition-colors hover:bg-inset focus:bg-inset/70 focus:ring-1 focus:ring-ring focus:outline-none"
                />
              )}
              {!readOnly && (
                <Pencil
                  aria-hidden
                  className="pointer-events-none size-3 shrink-0 text-faint opacity-0 transition-opacity group-hover/title:opacity-100 group-focus-within/title:opacity-0"
                />
              )}
            </div>
            <Tip content={`节点标识：${node.node_id}`}>
              <p className="truncate font-mono text-2xs text-faint">
                {node.config.kind === "trade"
                  ? TRADE_ACTION_LABEL[node.config.action]
                  : kindName(node.config.kind)}
                {" · "}
                {shortId(node.node_id.replace(/^n_/, ""), "n-")}
                {node.config.kind !== "trigger" && !node.enabled && " · 已停用"}
              </p>
            </Tip>
          </div>

          <div className="flex shrink-0 items-center gap-1">
            {!readOnly && node.config.kind !== "trigger" && (
              <Tip content={node.enabled ? "停用后本节点不参与运行" : "启用此节点"}>
                <span className="mr-0.5 inline-flex shrink-0 items-center">
                  <Switch
                    size="sm"
                    aria-label="启用节点"
                    checked={node.enabled}
                    onCheckedChange={(checked) => onPutNode(node.node_id, { enabled: checked })}
                  />
                </span>
              </Tip>
            )}
            <Tip content="关闭检查器（Esc）">
              <button
                type="button"
                aria-label="关闭检查器"
                onClick={onClose}
                className="grid size-7 shrink-0 place-items-center rounded-md text-faint hover:bg-accent hover:text-foreground"
              >
                <X className="size-3.5" />
              </button>
            </Tip>
          </div>
        </div>

        {!readOnly && (
          <div className="flex items-center gap-1.5">
            <Button
              size="sm"
              variant="secondary"
              aria-label="展开三栏调试"
              className="h-6 flex-1 px-2 text-2xs"
              onClick={() => onOpenDebug(node.node_id)}
            >
              <Columns3 className="size-3" />
              三栏调试
            </Button>
            <Button
              size="sm"
              variant="secondary"
              aria-label="运行到此节点"
              pending={dryRunPending}
              pendingText="试算中…"
              className="h-6 flex-1 px-2 text-2xs"
              onClick={() => onRunToNode(node.node_id)}
            >
              {!dryRunPending && <Play className="size-3" />}
              试算到此
            </Button>
            {node.config.kind === "trigger" ? (
              <Tip content="复制入口（含启动连线）">
                <Button
                  size="icon"
                  variant="ghost"
                  className="size-6 shrink-0"
                  aria-label="复制入口"
                  onClick={() => onCopyEntry(node)}
                >
                  <Copy className="size-3.5" />
                </Button>
              </Tip>
            ) : (
              <Tip content="克隆此节点（Ctrl+D）">
                <Button
                  size="icon"
                  variant="ghost"
                  className="size-6 shrink-0"
                  aria-label="克隆节点"
                  onClick={() => onDuplicateNode(node.node_id)}
                >
                  <Copy className="size-3.5" />
                </Button>
              </Tip>
            )}
            <Tip content="删除节点（Delete / Backspace）">
              <Button
                size="icon"
                variant="ghost"
                className="size-6 shrink-0 hover:text-fail-fg"
                aria-label="删除节点"
                onClick={onRemoveSelected}
              >
                <Trash2 className="size-3.5" />
              </Button>
            </Tip>
          </div>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3.5">
        <div className="flex flex-col gap-3.5">
          {!node.enabled && (
            <Banner tone="mute" variant="inline">
              当前节点已停用，轮次执行时不会参与计算。
            </Banner>
          )}
          {nodeIssues.length > 0 && (
            <div
              role="alert"
              className="rounded-lg border border-fail-border bg-fail-surface/75 px-3 py-2.5"
            >
              <p className="mb-1 flex items-center gap-1.5 text-2xs font-semibold text-fail-fg">
                <CircleAlert aria-hidden className="size-3.5" />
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
          <NodeForm
            key={node.node_id}
            config={node.config}
            catalog={catalog}
            inputs={graph.edges
              .filter((e) => e.target_node_id === node.node_id)
              .map((e) => {
                const srcNode = graph.nodes.find((n) => n.node_id === e.source_node_id);
                const srcPort = srcNode ? findPort(srcNode.config, e.source_port_id) : undefined;
                const tgtPort = findPort(node.config, e.target_port_id);
                return {
                  edgeId: e.edge_id,
                  sourceNodeId: e.source_node_id,
                  sourcePortId: e.source_port_id,
                  targetPortId: e.target_port_id,
                  label: srcPort ? `${labelOf(e.source_node_id)} · ${srcPort.label}` : labelOf(e.source_node_id),
                  targetPortLabel: tgtPort?.label ?? e.target_port_id,
                };
              })}
            connectedOutputPorts={
              new Set(
                graph.edges
                  .filter((e) => e.source_node_id === node.node_id)
                  .map((e) => e.source_port_id),
              )
            }
            hasTradePath={node.config.kind === "trigger" ? entryHasTradePath(graph, node.node_id) : true}
            editorContext={{
              workflowId,
              nodeId: node.node_id,
              graph,
            }}
            onChange={(config) => onPutNode(node.node_id, { config })}
            routeContext={
              node.config.kind === "route"
                ? {
                    focusedPortId:
                      sel && "node" in sel && sel.node === node.node_id ? sel.portId : undefined,
                    onFocusPort: (portId) => onFocusRoutePort(node.node_id, portId),
                    outgoingCountByPort: (() => {
                      const counts = new Map<string, number>();
                      for (const e of graph.edges) {
                        if (e.source_node_id === node.node_id) {
                          counts.set(e.source_port_id, (counts.get(e.source_port_id) ?? 0) + 1);
                        }
                      }
                      return counts;
                    })(),
                    onDeleteRule: (portId) => onRequestDeleteRule(node.node_id, portId),
                    warnings: warnings.filter((w) => w.node_id === node.node_id),
                  }
                : undefined
            }
          />
        </div>
      </div>
    </aside>
  );
}
