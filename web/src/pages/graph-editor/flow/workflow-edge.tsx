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
    curvature: 0.28,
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
  const showEditActions = editable && (hovered || isSelected) && Boolean(data?.onInsertOnEdge || data?.onDeleteEdge);

  const strokeColor = isHighlighted || isSelected
    ? "var(--info)"
    : funnelAbnormal
      ? "var(--warn)"
      : hovered
        ? "var(--body)"
        : isStart
          ? "var(--muted-foreground)"
          : "var(--faint)";

  const strokeWidth = isHighlighted ? 2.4 : isSelected ? 2.2 : hovered ? 1.9 : 1.65;
  const opacity = hasHighlight && !isHighlighted ? 0.24 : isZeroFlow && !hovered && !isSelected ? 0.44 : 1;
  const markerId = `tradedag-edge-arrow-${id}`;
  const labelZIndex = hovered || isSelected ? 30 : isHighlighted ? 20 : 10;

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
      <defs>
        <marker
          id={markerId}
          viewBox="0 0 10 10"
          markerWidth="9"
          markerHeight="9"
          refX="8.5"
          refY="5"
          orient="auto"
          markerUnits="userSpaceOnUse"
        >
          <path
            d="M 1.5 2 L 8.5 5 L 1.5 8 L 3 5 Z"
            fill={strokeColor}
            fillOpacity={opacity}
          />
        </marker>
      </defs>

      {(isSelected || isHighlighted) && (
        <path
          d={edgePath}
          fill="none"
          stroke="var(--info)"
          strokeWidth={7}
          strokeOpacity={0.16}
          pointerEvents="none"
        />
      )}

      <BaseEdge
        id={id}
        path={edgePath}
        markerEnd={`url(#${markerId})`}
        interactionWidth={22}
        style={{
          stroke: strokeColor,
          strokeWidth,
          opacity,
          strokeDasharray: isStart ? "5 4" : isZeroFlow ? "3 3" : undefined,
          transition: "stroke 140ms ease, opacity 140ms ease, stroke-width 140ms ease",
        }}
      />

      {(showFunnelPill || showEditActions) && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: "absolute",
              transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
              pointerEvents: "all",
              zIndex: labelZIndex,
            }}
            className="nodrag nopan relative flex items-center justify-center"
            onMouseEnter={() => setHovered(true)}
            onMouseLeave={() => setHovered(false)}
          >
            {showFunnelPill && (
              <span
                data-edge-funnel={id}
                className={cn(
                  "inline-flex h-[19px] items-center rounded-full border px-1.5 font-mono text-[10px] leading-none font-medium whitespace-nowrap tabular-nums shadow-control transition-opacity",
                  isHighlighted
                    ? "border-info bg-info text-info-foreground"
                    : funnelAbnormal
                      ? "border-warn-border bg-warn-surface text-warn-fg"
                      : isZeroFlow
                        ? "border-border-soft bg-card text-faint"
                        : isSelected
                          ? "border-info/60 bg-card text-foreground"
                          : "border-border bg-card text-foreground",
                  hasHighlight && !isHighlighted && "opacity-35",
                )}
              >
                {funnelKnown && funnelCount !== undefined ? `${funnelCount}只` : "—"}
              </span>
            )}

            {showEditActions && edge && (
              <div
                className={cn(
                  showFunnelPill && " absolute bottom-full left-1/2 -translate-x-1/2 pb-1",
                )}
              >
                <div className="flex items-center gap-0.5 rounded-full border border-border bg-card p-0.5 shadow-popover">
                  {data?.onInsertOnEdge && edge.kind === "data" && (
                    <Tip content="在此连线插入节点">
                      <button
                        type="button"
                        data-edge-insert={edge.edge_id}
                        aria-label="在此连线插入节点"
                        className="grid size-[18px] place-items-center rounded-full text-muted-foreground transition-colors hover:bg-primary hover:text-primary-foreground"
                        onClick={(ev) => {
                          ev.stopPropagation();
                          const rect = ev.currentTarget.getBoundingClientRect();
                          data.onInsertOnEdge?.(edge.edge_id, {
                            x: rect.right + 6,
                            y: rect.top + rect.height / 2,
                          });
                        }}
                      >
                        <Plus className="size-2.5" />
                      </button>
                    </Tip>
                  )}
                  {data?.onDeleteEdge && (
                    <Tip content="删除连线（Delete）">
                      <button
                        type="button"
                        data-edge-delete={edge.edge_id}
                        aria-label="删除连线"
                        className="grid size-[18px] place-items-center rounded-full text-muted-foreground transition-colors hover:bg-destructive hover:text-destructive-foreground"
                        onClick={(ev) => {
                          ev.stopPropagation();
                          data.onDeleteEdge?.(edge.edge_id);
                        }}
                      >
                        <Trash2 className="size-2.5" />
                      </button>
                    </Tip>
                  )}
                </div>
              </div>
            )}
          </div>
        </EdgeLabelRenderer>
      )}
    </g>
  );
});
