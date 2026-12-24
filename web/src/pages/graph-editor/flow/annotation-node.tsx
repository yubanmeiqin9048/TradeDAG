import { NodeResizer, NodeToolbar, Position, type NodeProps } from "@xyflow/react";
import { StickyNote, Trash2 } from "lucide-react";
import { memo } from "react";

import type { AnnotationColor } from "@/lib/graph";
import { cn } from "@/lib/utils";

import type { AnnotationNodeData } from "./types";

const COLOR_SWATCHES: ReadonlyArray<{
  key: AnnotationColor;
  label: string;
  dot: string;
  groupSurface: string;
  noteSurface: string;
}> = [
  {
    key: "neutral",
    label: "石墨灰",
    dot: "bg-muted-foreground",
    groupSurface: "border-border bg-card/35 text-foreground",
    noteSurface: "border-border bg-card text-foreground",
  },
  {
    key: "indigo",
    label: "靛蓝",
    dot: "bg-primary",
    groupSurface: "border-primary/30 bg-primary/[0.045] text-foreground",
    noteSurface: "border-primary/35 bg-primary/[0.07] text-foreground",
  },
  {
    key: "amber",
    label: "琥珀",
    dot: "bg-warn",
    groupSurface: "border-warn-border bg-warn-surface/50 text-foreground",
    noteSurface: "border-warn-border bg-warn-surface text-foreground",
  },
  {
    key: "sky",
    label: "天青",
    dot: "bg-sell",
    groupSurface: "border-sell/30 bg-sell/[0.045] text-foreground",
    noteSurface: "border-sell/35 bg-sell/[0.08] text-foreground",
  },
  {
    key: "red",
    label: "绯红",
    dot: "bg-buy",
    groupSurface: "border-fail-border bg-fail-surface/55 text-foreground",
    noteSurface: "border-fail-border bg-fail-surface text-foreground",
  },
  {
    key: "emerald",
    label: "松绿",
    dot: "bg-loss",
    groupSurface: "border-loss/30 bg-loss/[0.045] text-foreground",
    noteSurface: "border-loss/35 bg-loss/[0.08] text-foreground",
  },
];

export const AnnotationNode = memo(function AnnotationNode({
  data,
}: NodeProps & { data: AnnotationNodeData }) {
  const { annotation, editable, selected, onUpdate, onDelete } = data;
  const isGroup = annotation.kind === "group";
  const palette =
    COLOR_SWATCHES.find((s) => s.key === annotation.color) ?? COLOR_SWATCHES[0]!;

  return (
    <>
      {editable && (
        <NodeResizer
          isVisible={selected}
          minWidth={isGroup ? 240 : 180}
          minHeight={isGroup ? 140 : 92}
          lineClassName="!border-primary/70"
          handleClassName="!size-2 !rounded-sm !border-primary !bg-card"
          onResizeEnd={(_ev, params) => {
            onUpdate?.(annotation.annotation_id, {
              x: Math.round(params.x / 8) * 8,
              y: Math.round(params.y / 8) * 8,
              width: Math.max(isGroup ? 240 : 180, Math.round(params.width / 8) * 8),
              height: Math.max(isGroup ? 140 : 92, Math.round(params.height / 8) * 8),
            });
          }}
        />
      )}

      {editable && (
        <NodeToolbar isVisible={selected} position={Position.Top} offset={8}>
          <div className="nodrag nopan flex items-center gap-1 rounded-lg border border-border bg-card px-2 py-1 shadow-popover">
            {COLOR_SWATCHES.map((swatch) => (
              <button
                key={swatch.key}
                type="button"
                title={swatch.label}
                aria-label={`切换颜色为${swatch.label}`}
                onClick={() => onUpdate?.(annotation.annotation_id, { color: swatch.key })}
                className={cn(
                  "grid size-5 place-items-center rounded-md transition-colors hover:bg-accent",
                  annotation.color === swatch.key && "ring-1 ring-primary",
                )}
              >
                <span className={cn("size-2.5 rounded-full", swatch.dot)} />
              </button>
            ))}
            <span aria-hidden className="mx-0.5 h-3.5 w-px bg-border-soft" />
            <button
              type="button"
              title="删除注释"
              aria-label="删除注释"
              onClick={() => onDelete?.(annotation.annotation_id)}
              className="grid size-5 place-items-center rounded-md text-muted-foreground hover:bg-fail-surface hover:text-fail-fg"
            >
              <Trash2 className="size-3" />
            </button>
          </div>
        </NodeToolbar>
      )}

      {isGroup ? (
        <div
          data-canvas-annotation={annotation.annotation_id}
          className={cn(
            "flex h-full w-full flex-col rounded-2xl border border-dashed p-3 transition-shadow",
            palette.groupSurface,
            selected && "ring-2 ring-primary/30",
          )}
        >
          <div className="flex items-center gap-2">
            {editable ? (
              <input
                type="text"
                aria-label="分组标题"
                value={annotation.title ?? ""}
                placeholder="分组名称"
                onChange={(e) =>
                  onUpdate?.(annotation.annotation_id, { title: e.target.value })
                }
                className="nodrag nopan min-w-0 flex-1 rounded bg-transparent px-1 py-0.5 text-xs font-semibold text-foreground placeholder:text-faint focus:bg-card/80 focus:ring-1 focus:ring-ring focus:outline-none"
              />
            ) : (
              <span className="truncate text-xs font-semibold text-foreground">
                {annotation.title || "分组"}
              </span>
            )}
          </div>
          {(editable || annotation.body) && (
            editable ? (
              <input
                type="text"
                aria-label="分组说明"
                value={annotation.body ?? ""}
                placeholder="添加分组说明…"
                onChange={(e) =>
                  onUpdate?.(annotation.annotation_id, { body: e.target.value })
                }
                className="nodrag nopan mt-0.5 w-full rounded bg-transparent px-1 py-0.5 text-[11px] text-muted-foreground placeholder:text-faint/70 focus:bg-card/80 focus:ring-1 focus:ring-ring focus:outline-none"
              />
            ) : (
              <p className="mt-0.5 truncate text-[11px] text-muted-foreground">
                {annotation.body}
              </p>
            )
          )}
        </div>
      ) : (
        <div
          data-canvas-annotation={annotation.annotation_id}
          className={cn(
            "flex h-full w-full flex-col rounded-xl border p-2.5 shadow-control transition-shadow",
            palette.noteSurface,
            selected && "ring-2 ring-primary/35 shadow-node-hover",
          )}
        >
          <div className="flex items-center gap-1.5">
            <StickyNote aria-hidden className="size-3.5 flex-none text-muted-foreground" />
            {editable ? (
              <input
                type="text"
                aria-label="便签标题"
                value={annotation.title ?? ""}
                placeholder="便签标题"
                onChange={(e) =>
                  onUpdate?.(annotation.annotation_id, { title: e.target.value })
                }
                className="nodrag nopan min-w-0 flex-1 rounded bg-transparent px-1 py-0.5 text-xs font-semibold text-foreground placeholder:text-faint focus:bg-card/80 focus:ring-1 focus:ring-ring focus:outline-none"
              />
            ) : (
              <span className="truncate text-xs font-semibold text-foreground">
                {annotation.title || "便签"}
              </span>
            )}
          </div>
          {editable ? (
            <textarea
              aria-label="便签内容"
              value={annotation.body ?? ""}
              placeholder="记录策略意图、参数理由或风控提醒…"
              onChange={(e) =>
                onUpdate?.(annotation.annotation_id, { body: e.target.value })
              }
              className="nodrag nopan mt-1.5 min-h-0 flex-1 resize-none rounded bg-transparent px-1 py-0.5 text-[11.5px] leading-relaxed text-body placeholder:text-faint/70 focus:bg-card/80 focus:ring-1 focus:ring-ring focus:outline-none"
            />
          ) : (
            <p className="mt-1.5 flex-1 overflow-auto whitespace-pre-wrap text-[11.5px] leading-relaxed text-body">
              {annotation.body}
            </p>
          )}
        </div>
      )}
    </>
  );
});
