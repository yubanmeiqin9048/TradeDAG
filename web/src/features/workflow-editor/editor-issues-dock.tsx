import { ChevronDown, ChevronUp, CircleAlert } from "lucide-react";

import type { Problem } from "@/shared/api/client";
import { cn } from "@/shared/lib/utils";

import type { Selection } from "./canvas";
import { findPort, type Graph } from "./lib/graph";
import { nodeDisplayTitle } from "./lib/node-summary";

export function EditorIssuesDock({
  graph,
  revId,
  issues,
  problem,
  conflict,
  collapsed,
  onToggleCollapsed,
  kindName,
  onSelect,
  onFocusNode,
}: {
  graph: Graph;
  revId: string;
  issues: Problem[];
  problem?: Problem;
  conflict: boolean;
  collapsed: boolean;
  onToggleCollapsed: () => void;
  kindName: (kind: string) => string;
  onSelect: (sel: Selection) => void;
  onFocusNode: (nodeId: string) => void;
}) {
  if (issues.length === 0 && !problem) return null;

  return (
    <section
      aria-label="校验问题"
      className="flex max-h-40 flex-none flex-col border-t border-fail-border bg-card"
    >
      <div className="flex flex-none items-center justify-between gap-2 bg-fail-surface/65 px-4 py-1.5">
        <h3 className="flex items-center gap-2 text-2xs font-semibold text-fail-fg">
          <CircleAlert aria-hidden className="size-3.5" />
          <span>校验问题 {issues.length + (problem ? 1 : 0)}</span>
          <span className="font-normal text-muted-foreground">点击问题直达并选中对应节点或连线</span>
        </h3>
        <button
          type="button"
          aria-label={collapsed ? "展开校验问题" : "收起校验问题"}
          onClick={onToggleCollapsed}
          className="inline-flex h-5 cursor-pointer items-center gap-1 rounded px-1.5 text-2xs text-muted-foreground hover:bg-accent hover:text-foreground"
        >
          {collapsed ? (
            <>
              <span>展开</span>
              <ChevronUp className="size-3" />
            </>
          ) : (
            <>
              <span>收起</span>
              <ChevronDown className="size-3" />
            </>
          )}
        </button>
      </div>
      {!collapsed && (
        <ul className="flex min-h-0 flex-col divide-y divide-border-soft/70 overflow-y-auto border-t border-border-soft px-4 py-1">
          {problem && (
            <li className="py-1 text-2xs text-fail-fg">
              {conflict ? (
                `预期修订 ${revId}，当前修订 ${problem.current_revision_id}。关闭编辑器载入最新修订后再改。`
              ) : (
                <button
                  type="button"
                  className={cn(
                    "flex w-full items-center gap-1.5 text-left text-2xs text-fail-fg",
                    (problem.node_id || problem.edge_id) && "cursor-pointer hover:underline",
                  )}
                  onClick={() => {
                    if (problem.node_id) {
                      onSelect(
                        problem.port_id
                          ? { node: problem.node_id, portId: problem.port_id }
                          : { node: problem.node_id },
                      );
                      onFocusNode(problem.node_id);
                    } else if (problem.edge_id) {
                      onSelect({ edge: problem.edge_id });
                    }
                  }}
                >
                  <span>后端：{problem.message}</span>
                  {problem.port_id && (
                    <span className="font-mono text-faint">端口 {problem.port_id}</span>
                  )}
                  {problem.field && <span className="font-mono text-faint">{problem.field}</span>}
                </button>
              )}
            </li>
          )}
          {issues.map((i, k) => {
            const targetNode = i.node_id ? graph.nodes.find((n) => n.node_id === i.node_id) : undefined;
            const targetPort =
              targetNode && i.port_id ? findPort(targetNode.config, i.port_id) : undefined;
            const nodeTitle = targetNode ? nodeDisplayTitle(targetNode, kindName) : i.node_id;
            const prefix = i.node_id
              ? targetPort
                ? `${nodeTitle} · ${targetPort.label}：`
                : `${nodeTitle}：`
              : i.edge_id
                ? "连线："
                : "";
            return (
              <li key={k} className="py-1">
                <button
                  type="button"
                  className={cn(
                    "flex w-full items-center gap-1.5 rounded px-1 py-0.5 text-left text-2xs transition-colors",
                    (i.node_id || i.edge_id) && "cursor-pointer hover:bg-inset",
                  )}
                  onClick={() => {
                    if (i.node_id) {
                      onSelect(i.port_id ? { node: i.node_id, portId: i.port_id } : { node: i.node_id });
                      onFocusNode(i.node_id);
                    } else if (i.edge_id) {
                      onSelect({ edge: i.edge_id });
                    }
                  }}
                >
                  {prefix && <span className="font-medium text-foreground">{prefix}</span>}
                  <span className="text-fail-fg">{i.message}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
