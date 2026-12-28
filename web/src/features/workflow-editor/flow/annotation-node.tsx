import { NodeResizer, NodeToolbar, Position, type NodeProps, type OnResizeEnd } from "@xyflow/react";
import { BoxSelect, GripHorizontal, Pencil, StickyNote, Trash2 } from "lucide-react";
import { memo, useCallback, useEffect, useRef, useState } from "react";

import type { AnnotationColor } from "@/features/workflow-editor/lib/graph";
import { cn } from "@/shared/lib/utils";

import type { AnnotationNodeData } from "./types";

const COLOR_SWATCHES: ReadonlyArray<{
  key: AnnotationColor;
  label: string;
  dot: string;
  groupFrame: string;
  groupHeader: string;
  noteSurface: string;
}> = [
  {
    key: "neutral",
    label: "石墨灰",
    dot: "bg-muted-foreground",
    groupFrame: "border-border bg-card/30 text-foreground",
    groupHeader: "border-border-soft/80 bg-card/75",
    noteSurface: "border-border bg-card text-foreground",
  },
  {
    key: "indigo",
    label: "靛蓝",
    dot: "bg-info",
    groupFrame: "border-info/35 bg-info/[0.045] text-foreground",
    groupHeader: "border-info/25 bg-[color-mix(in_srgb,var(--card)_88%,var(--info))]/85",
    noteSurface: "border-info/35 bg-[color-mix(in_srgb,var(--card)_91%,var(--info))] text-foreground",
  },
  {
    key: "amber",
    label: "琥珀",
    dot: "bg-warn",
    groupFrame: "border-warn-border bg-warn-surface/45 text-foreground",
    groupHeader: "border-warn-border/80 bg-warn-surface/85",
    noteSurface: "border-warn-border bg-warn-surface text-foreground",
  },
  {
    key: "sky",
    label: "天青",
    dot: "bg-sell",
    groupFrame: "border-sell/35 bg-sell/[0.045] text-foreground",
    groupHeader: "border-sell/25 bg-[color-mix(in_srgb,var(--card)_88%,var(--sell))]/85",
    noteSurface: "border-sell/35 bg-[color-mix(in_srgb,var(--card)_91%,var(--sell))] text-foreground",
  },
  {
    key: "red",
    label: "绯红",
    dot: "bg-buy",
    groupFrame: "border-fail-border bg-fail-surface/45 text-foreground",
    groupHeader: "border-fail-border/80 bg-fail-surface/85",
    noteSurface: "border-fail-border bg-fail-surface text-foreground",
  },
];

export const AnnotationNode = memo(function AnnotationNode({
  data,
}: NodeProps & { data: AnnotationNodeData }) {
  const { annotation, editable, selected, onUpdate, onDelete } = data;
  const isGroup = annotation.kind === "group";
  const minWidth = isGroup ? 240 : 180;
  const minHeight = isGroup ? 140 : 92;
  const palette =
    COLOR_SWATCHES.find((s) => s.key === annotation.color) ?? COLOR_SWATCHES[0]!;

  const latestRef = useRef({ annotation, minWidth, minHeight, onUpdate });
  latestRef.current = { annotation, minWidth, minHeight, onUpdate };

  const [editingField, setEditingField] = useState<"title" | "body" | null>(null);
  const editing = editingField !== null;
  useEffect(() => {
    if (!selected || !editable) setEditingField(null);
  }, [selected, editable]);

  // Keep callback identity stable so NodeResizeControl does not tear down the active drag handler mid-resize.
  const handleResizeEnd = useCallback<OnResizeEnd>((_ev, params) => {
    const { annotation: cur, minWidth: minW, minHeight: minH, onUpdate: update } = latestRef.current;
    const nextX = Math.round(params.x / 8) * 8;
    const nextY = Math.round(params.y / 8) * 8;
    const nextWidth = Math.max(minW, Math.round(params.width / 8) * 8);
    const nextHeight = Math.max(minH, Math.round(params.height / 8) * 8);
    if (
      nextX === cur.x &&
      nextY === cur.y &&
      nextWidth === cur.width &&
      nextHeight === cur.height
    ) {
      return;
    }
    update?.(cur.annotation_id, {
      x: nextX,
      y: nextY,
      width: nextWidth,
      height: nextHeight,
    });
  }, []);

  return (
    <>
      {editable && (
        <NodeToolbar isVisible={selected} position={Position.Top} offset={8}>
          <div className="nodrag nopan flex items-center gap-1 rounded-lg border border-border bg-popover px-2 py-1 shadow-popover">
            {COLOR_SWATCHES.map((swatch) => (
              <button
                key={swatch.key}
                type="button"
                title={swatch.label}
                aria-label={`切换颜色为${swatch.label}`}
                onClick={() => onUpdate?.(annotation.annotation_id, { color: swatch.key })}
                className={cn(
                  "grid size-5 place-items-center rounded-md transition-colors hover:bg-accent",
                  annotation.color === swatch.key && "bg-accent ring-1 ring-info",
                )}
              >
                <span className={cn("size-2.5 rounded-full", swatch.dot)} />
              </button>
            ))}
            <span aria-hidden className="mx-0.5 h-3.5 w-px bg-border-soft" />
            <button
              type="button"
              title={isGroup ? "编辑分组标题与说明" : "编辑便签内容"}
              aria-label={isGroup ? "编辑分组标题" : "编辑便签"}
              onClick={() => setEditingField((prev) => (prev ? null : isGroup ? "title" : "body"))}
              className={cn(
                "grid size-5 place-items-center rounded-md text-muted-foreground transition-colors hover:bg-accent hover:text-foreground",
                editing && "bg-accent text-foreground ring-1 ring-info",
              )}
            >
              <Pencil className="size-3" />
            </button>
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
            "pointer-events-none relative flex h-full w-full flex-col rounded-xl border border-dashed transition-shadow",
            palette.groupFrame,
            selected && "ring-2 ring-info/30",
          )}
        >
          {editable && (
            <>
              <span aria-hidden className="tradedag-group-drag-handle pointer-events-auto absolute inset-x-0 -top-1 h-2 cursor-grab active:cursor-grabbing" />
              <span aria-hidden className="tradedag-group-drag-handle pointer-events-auto absolute inset-x-0 -bottom-1 h-2 cursor-grab active:cursor-grabbing" />
              <span aria-hidden className="tradedag-group-drag-handle pointer-events-auto absolute inset-y-0 -left-1 w-2 cursor-grab active:cursor-grabbing" />
              <span aria-hidden className="tradedag-group-drag-handle pointer-events-auto absolute inset-y-0 -right-1 w-2 cursor-grab active:cursor-grabbing" />
            </>
          )}

          <div
            data-group-header={annotation.annotation_id}
            title={editable && !editing ? "拖动移动分组与框内节点（按住 Alt 仅移框），双击编辑标题" : undefined}
            onDoubleClick={(e) => {
              if (!editable) return;
              e.stopPropagation();
              setEditingField("title");
            }}
            onBlur={(e) => {
              if (!editing) return;
              if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
                setEditingField(null);
              }
            }}
            className={cn(
              "group/grp-hdr pointer-events-auto flex flex-col gap-0.5 rounded-t-[13px] border-b border-dashed px-3 py-1.5 select-none",
              editable && !editing && "tradedag-group-drag-handle cursor-grab active:cursor-grabbing",
              palette.groupHeader,
            )}
          >
            <div className="flex items-center gap-1.5">
              <BoxSelect aria-hidden className="size-3.5 flex-none text-muted-foreground" />
              {editable && editing ? (
                <input
                  type="text"
                  autoFocus={editingField === "title"}
                  aria-label="分组标题"
                  value={annotation.title ?? ""}
                  placeholder="分组名称"
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === "Escape") {
                      e.stopPropagation();
                      setEditingField(null);
                    }
                  }}
                  onChange={(e) =>
                    onUpdate?.(annotation.annotation_id, { title: e.target.value })
                  }
                  className="nodrag nopan min-w-0 flex-1 rounded bg-card px-1.5 py-0.5 text-xs font-semibold text-foreground ring-1 ring-ring placeholder:text-faint focus:outline-none"
                />
              ) : (
                <>
                  <span
                    className={cn(
                      "min-w-0 flex-1 truncate text-xs font-semibold",
                      annotation.title ? "text-foreground" : "text-faint",
                    )}
                  >
                    {annotation.title || "分组"}
                  </span>
                  {editable && (
                    <GripHorizontal
                      aria-hidden
                      className="size-3.5 flex-none text-faint opacity-0 transition-opacity group-hover/grp-hdr:opacity-80"
                    />
                  )}
                </>
              )}
            </div>
            {editable && editing ? (
              <input
                type="text"
                autoFocus={editingField === "body"}
                aria-label="分组说明"
                value={annotation.body ?? ""}
                placeholder="添加分组说明…"
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === "Escape") {
                    e.stopPropagation();
                    setEditingField(null);
                  }
                }}
                onChange={(e) =>
                  onUpdate?.(annotation.annotation_id, { body: e.target.value })
                }
                className="nodrag nopan w-full rounded bg-card px-1.5 py-0.5 pl-5 text-[11px] text-muted-foreground ring-1 ring-border placeholder:text-faint focus:ring-ring focus:outline-none"
              />
            ) : annotation.body ? (
              <p className="truncate pl-5 text-[11px] text-muted-foreground">
                {annotation.body}
              </p>
            ) : null}
          </div>
        </div>
      ) : (
        <div
          data-canvas-annotation={annotation.annotation_id}
          title={editable && !editing ? "拖动移动便签，双击编辑内容" : undefined}
          onDoubleClick={(e) => {
            if (!editable || editing) return;
            e.stopPropagation();
            const hitTitle = Boolean((e.target as Element | null)?.closest("[data-note-title]"));
            setEditingField(hitTitle ? "title" : "body");
          }}
          onBlur={(e) => {
            if (!editing) return;
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
              setEditingField(null);
            }
          }}
          className={cn(
            "group/note flex h-full w-full flex-col rounded-xl border p-2.5 shadow-node transition-shadow",
            palette.noteSurface,
            editable && !editing && "cursor-grab select-none active:cursor-grabbing",
            selected && "ring-2 ring-info/35 shadow-node-hover",
          )}
        >
          <div
            data-note-title
            className="flex items-center gap-1.5 border-b border-border-soft/70 pb-1.5"
          >
            <StickyNote aria-hidden className="size-3.5 flex-none text-muted-foreground" />
            {editable && editing ? (
              <input
                type="text"
                autoFocus={editingField === "title"}
                aria-label="便签标题"
                value={annotation.title ?? ""}
                placeholder="便签标题"
                onKeyDown={(e) => {
                  if (e.key === "Escape" || e.key === "Enter") {
                    e.stopPropagation();
                    setEditingField(null);
                  }
                }}
                onChange={(e) =>
                  onUpdate?.(annotation.annotation_id, { title: e.target.value })
                }
                className="nodrag nopan nowheel min-w-0 flex-1 rounded bg-card px-1.5 py-0.5 text-xs font-semibold text-foreground ring-1 ring-border placeholder:text-faint focus:ring-ring focus:outline-none"
              />
            ) : (
              <>
                <span
                  className={cn(
                    "min-w-0 flex-1 truncate text-xs font-semibold",
                    annotation.title ? "text-foreground" : "text-faint",
                  )}
                >
                  {annotation.title || "便签"}
                </span>
                {editable && (
                  <GripHorizontal
                    aria-hidden
                    className="size-3.5 flex-none text-faint opacity-0 transition-opacity group-hover/note:opacity-80"
                  />
                )}
              </>
            )}
          </div>
          {editable && editing ? (
            <textarea
              autoFocus={editingField === "body"}
              aria-label="便签内容"
              value={annotation.body ?? ""}
              placeholder="记录策略意图、参数理由或风控提醒…"
              onKeyDown={(e) => {
                if (e.key === "Escape" || ((e.ctrlKey || e.metaKey) && e.key === "Enter")) {
                  e.stopPropagation();
                  setEditingField(null);
                }
              }}
              onChange={(e) =>
                onUpdate?.(annotation.annotation_id, { body: e.target.value })
              }
              className="nodrag nopan nowheel mt-1.5 min-h-0 flex-1 resize-none rounded bg-card px-1.5 py-1 text-[11.5px] leading-relaxed text-body ring-1 ring-border placeholder:text-faint focus:ring-ring focus:outline-none"
            />
          ) : annotation.body ? (
            <p className="mt-1.5 min-h-0 flex-1 overflow-hidden whitespace-pre-wrap text-[11.5px] leading-relaxed text-body">
              {annotation.body}
            </p>
          ) : editable ? (
            <p className="mt-1.5 flex-1 text-[11.5px] leading-relaxed text-faint">
              双击编辑便签内容…
            </p>
          ) : null}
        </div>
      )}

      {editable && (
        <NodeResizer
          isVisible={selected}
          minWidth={minWidth}
          minHeight={minHeight}
          lineClassName="!border-info/70"
          handleClassName="!rounded-[3px] !border-info !bg-card"
          onResizeEnd={handleResizeEnd}
        />
      )}
    </>
  );
});
