import { BaseEdge, EdgeLabelRenderer, getBezierPath, type EdgeProps } from "@xyflow/react";
import { Plus, Trash2 } from "lucide-react";
import { memo, useState } from "react";

import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

import type { WorkflowEdgeData } from "./types";

export const WorkflowEdge = memo(function WorkflowEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  data,
  selected,
}: EdgeProps & { data?: WorkflowEdgeData }) {
  const [hovered, setHovered] = useState(false);

  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });

  const edge = data?.edge;
  const editable = Boolean(data?.editable);
  const isStart = edge?.kind === "start";
  const isSelected = Boolean(selected || data?.isSelected);
  const isHighlighted = Boolean(data?.isHighlighted);
  const hasHighlight = Boolean(data?.hasHighlight);
  const funnelCount = data?.funnelCount;
  const funnelKnown = Boolean(data?.funnelKnown);
  const funnelAbnormal = Boolean(data?.funnelAbnormal);
  const isZeroFlow = Boolean(!isStart && funnelKnown && funnelCount === 0);

  const showFunnelPill = !isStart && (funnelKnown || funnelCount !== undefined);
  const showEditActions = editable && (hovered || isSelected);

  const strokeColor = isHighlighted
    ? "var(--primary)"
    : isSelected
      ? "var(--primary)"
      : funnelAbnormal
        ? "var(--warn)"
        : isStart
          ? "var(--muted-foreground)"
          : "var(--input)";

  const strokeWidth = isHighlighted ? 2.5 : isSelected ? 2.25 : 1.75;
  const opacity = hasHighlight && !isHighlighted ? 0.25 : isZeroFlow ? 0.38 : 1;

  return (
    <g
      data-edge-id={id}
      data-source-node={edge?.source_node_id}
      data-source-port={edge?.source_port_id}
      data-target-node={edge?.target_node_id}
      data-target-port={edge?.target_port_id}
      data-edge-path-active={isHighlighted ? "true" : undefined}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
    >
      <BaseEdge
        id={id}
        path={edgePath}
        interactionWidth={18}
        style={{
          stroke: strokeColor,
          strokeWidth,
          opacity,
          strokeDasharray: isStart ? "5 4" : isZeroFlow ? "3 3" : undefined,
          transition: "stroke 150ms ease, opacity 150ms ease, stroke-width 150ms ease",
        }}
      />

      <EdgeLabelRenderer>
        <div
          style={{
            position: "absolute",
            transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
            pointerEvents: "all",
          }}
          className="nodrag nopan flex items-center gap-1"
          onMouseEnter={() => setHovered(true)}
          onMouseLeave={() => setHovered(false)}
        >
          {showFunnelPill && !showEditActions && (
            <span
              data-edge-funnel={id}
              className={cn(
                "inline-flex h-5 items-center rounded-full border px-1.5 font-mono text-[10.5px] leading-none font-medium tabular-nums shadow-control transition-opacity",
                isHighlighted
                  ? "border-primary bg-primary text-primary-foreground"
                  : funnelAbnormal
                    ? "border-warn-border bg-warn-surface text-warn-fg"
                    : isZeroFlow
                      ? "border-border-soft bg-card/85 text-faint"
                      : "border-border bg-card text-foreground",
                hasHighlight && !isHighlighted && "opacity-35",
              )}
            >
              {funnelKnown && funnelCount !== undefined ? `${funnelCount}只` : "—"}
            </span>
          )}

          {showEditActions && edge && (
            <div className="flex items-center gap-1 rounded-full border border-border bg-card/95 p-0.5 shadow-popover backdrop-blur-xs">
              {data?.onInsertOnEdge && edge.kind === "data" && (
                <Tip content="在此连线插入节点">
                  <button
                    type="button"
                    data-edge-insert={edge.edge_id}
                    aria-label="在此连线插入节点"
                    className="grid size-5 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-primary hover:text-primary-foreground"
                    onClick={(ev) => {
                      ev.stopPropagation();
                      const rect = ev.currentTarget.getBoundingClientRect();
                      data.onInsertOnEdge?.(edge.edge_id, {
                        x: rect.right + 6,
                        y: rect.top + rect.height / 2,
                      });
                    }}
                  >
                    <Plus className="size-3" />
                  </button>
                </Tip>
              )}
              {data?.onDeleteEdge && (
                <Tip content="删除连线（Delete）">
                  <button
                    type="button"
                    data-edge-delete={edge.edge_id}
                    aria-label="删除连线"
                    className="grid size-5 place-items-center rounded-full text-muted-foreground transition-colors hover:bg-destructive hover:text-destructive-foreground"
                    onClick={(ev) => {
                      ev.stopPropagation();
                      data.onDeleteEdge?.(edge.edge_id);
                    }}
                  >
                    <Trash2 className="size-3" />
                  </button>
                </Tip>
              )}
            </div>
          )}
        </div>
      </EdgeLabelRenderer>
    </g>
  );
});
