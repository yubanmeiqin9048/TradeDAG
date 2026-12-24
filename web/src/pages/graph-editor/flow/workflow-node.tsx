import { Handle, Position, type NodeProps } from "@xyflow/react";
import { AlertTriangle, Play, Plus } from "lucide-react";
import { memo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { StatusDot } from "@/components/ui/status-dot";
import { Tip } from "@/components/ui/tooltip";
import {
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  inputPorts,
  outputPorts,
} from "@/lib/graph";
import { formatPortRatio } from "@/lib/labels";
import { nodeDisplayTitle } from "@/lib/node-summary";
import {
  ROUTE_MODES,
  isRouteIncomputableHidden,
  isRouteOtherHidden,
  ruleSummary,
} from "@/lib/route-rules";
import { cn } from "@/lib/utils";

import { KindIcon } from "./kind-icon";
import {
  NODE_HEADER_H,
  ROUTE_NODE_W,
  ROUTE_RUN_NODE_W,
  NODE_W,
  type WorkflowNodeData,
} from "./types";

function isUnconfiguredText(text: string): boolean {
  return !text || text.startsWith("未选") || text.startsWith("未配置") || text.startsWith("未指定") || text === "未命名入口";
}

function PortQuickAddButton({
  portId,
  label,
  visible,
  onClick,
}: {
  portId: string;
  label: string;
  visible: boolean;
  onClick: (pos: { x: number; y: number }) => void;
}) {
  return (
    <Tip content={label}>
      <button
        type="button"
        data-port-add={portId}
        aria-label={label}
        onPointerDown={(e) => e.stopPropagation()}
        onClick={(e) => {
          e.stopPropagation();
          const rect = e.currentTarget.getBoundingClientRect();
          onClick({ x: rect.right + 6, y: rect.top + rect.height / 2 });
        }}
        className={cn(
          "nodrag nopan absolute top-1/2 -right-6 z-10 grid size-5 -translate-y-1/2 place-items-center rounded-full border border-border bg-card text-muted-foreground shadow-control transition-all hover:border-primary hover:bg-primary hover:text-primary-foreground",
          visible
            ? "opacity-100"
            : "pointer-events-none opacity-0 group-hover/node:pointer-events-auto group-hover/node:opacity-100 focus-visible:pointer-events-auto focus-visible:opacity-100",
        )}
      >
        <Plus className="size-3" />
      </button>
    </Tip>
  );
}

export const WorkflowNode = memo(function WorkflowNode({
  data,
}: NodeProps & { data: WorkflowNodeData }) {
  const {
    draftNode: n,
    edges,
    kindLabel,
    summaryText,
    summaryLines,
    selected,
    focusedPortId,
    flagged,
    overlay: res,
    triggerOverlay,
    highlight,
    formulas,
    editable,
    onSelectPort,
    onQuickAddFrom,
    onRunToNode,
    onAddRouteRule,
    onRenameRouteRule,
  } = data;

  const [editingRulePortId, setEditingRulePortId] = useState<string | null>(null);
  const [editingRuleName, setEditingRuleName] = useState("");

  const kind = n.config.kind;
  const routeConfig = n.config.kind === "route" ? n.config : null;
  const isRoute = Boolean(routeConfig);
  const hasRunPorts = Boolean(res?.ports);
  const ins = inputPorts(n.config);
  const outs = outputPorts(n.config);

  const connectedIn = new Set(
    edges.filter((e) => e.target_node_id === n.node_id).map((e) => e.target_port_id),
  );
  const connectedOut = new Set(
    edges.filter((e) => e.source_node_id === n.node_id).map((e) => e.source_port_id),
  );

  const isHighlighted = Boolean(highlight?.nodeIds.has(n.node_id));
  const dimmedByHighlight = Boolean(highlight && !isHighlighted);
  const quiet = Boolean(res?.quiet) || !n.enabled;
  const width = isRoute ? (hasRunPorts ? ROUTE_RUN_NODE_W : ROUTE_NODE_W) : NODE_W;

  const title = nodeDisplayTitle(n, () => kindLabel);
  const primaryText = summaryLines?.primary ?? summaryText;
  const secondaryText = summaryLines?.secondary;
  const unconfigured = summaryLines?.unconfigured ?? isUnconfiguredText(primaryText);

  const showOther = Boolean(
    routeConfig && (hasRunPorts || !isRouteOtherHidden(routeConfig, n.node_id, edges)),
  );
  const showInc = Boolean(
    routeConfig && (hasRunPorts || !isRouteIncomputableHidden(routeConfig, n.node_id, edges)),
  );

  const commitRuleRename = () => {
    if (editingRulePortId) {
      onRenameRouteRule?.(n.node_id, editingRulePortId, editingRuleName.trim());
    }
    setEditingRulePortId(null);
  };

  return (
    <div
      data-canvas-node={n.node_id}
      data-node-kind={kind}
      data-path-active={isHighlighted ? "true" : undefined}
      data-path-dimmed={dimmedByHighlight ? "true" : undefined}
      style={{ width }}
      className={cn(
        "group/node relative rounded-xl border bg-card text-left shadow-node transition-[border-color,box-shadow,opacity] duration-150",
        flagged
          ? "border-destructive ring-2 ring-destructive/30"
          : isHighlighted
            ? "border-primary ring-2 ring-primary/35"
            : selected
              ? "border-primary ring-2 ring-primary/25 shadow-node-hover"
              : "border-border/90 hover:border-border hover:shadow-node-hover",
        (quiet || dimmedByHighlight) && "opacity-55",
      )}
    >
      {/* 节点上方浮空运行计数与状态微标 */}
      {res && (
        <Tip content={res.title}>
          <span
            className={cn(
              "absolute -top-3 right-2.5 z-10 flex items-center gap-1",
              !res.title && "pointer-events-none",
            )}
          >
            {res.quiet ? (
              res.label && (
                <span className="rounded-md border border-border-soft bg-card/95 px-1.5 py-0.5 text-[10px] leading-none text-faint shadow-control">
                  {res.label}
                </span>
              )
            ) : (
              <>
                {res.count && (
                  <Badge
                    tone={res.tone}
                    dot={!res.label}
                    className="h-[19px] gap-1 rounded-[5px] border-border bg-card font-mono leading-none font-medium text-foreground shadow-control tabular-nums"
                  >
                    {res.count}
                  </Badge>
                )}
                {res.label && (
                  <span className="rounded-[5px] bg-card shadow-control">
                    <Badge tone={res.tone} dot={res.tone === "live"}>
                      {res.label}
                    </Badge>
                  </span>
                )}
              </>
            )}
          </span>
        </Tip>
      )}

      {/* 卡片顶栏：语义图标 + 标题 + 状态/单步试运行入口 */}
      <div
        style={{ minHeight: NODE_HEADER_H }}
        className="flex items-center gap-2 px-2.5 py-1.5"
      >
        <KindIcon
          kind={kind}
          action={kind === "trade" ? n.config.action : undefined}
          className="size-6 rounded-md"
          iconClassName="size-3.5"
        />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <span className="truncate text-[12.5px] font-semibold text-foreground leading-tight">
              {title}
            </span>
            {!n.enabled && kind !== "trigger" && (
              <span className="flex-none rounded bg-muted px-1 py-0.5 text-[9.5px] leading-none text-faint">
                已停用
              </span>
            )}
          </div>
          {routeConfig && (routeConfig.rules.length > 1 || (hasRunPorts && res?.inputTotal !== undefined)) && (
            <div className="flex items-center gap-1.5 text-[10px] leading-tight text-faint">
              {routeConfig.rules.length > 1 && (() => {
                const modeLabel = ROUTE_MODES.find((m) => m.value === routeConfig.match_mode)?.label ?? routeConfig.match_mode;
                const shortMode = routeConfig.match_mode === "exclusive" ? "互斥" : "独立";
                return (
                  <span
                    data-route-mode={routeConfig.match_mode}
                    data-route-summary={`${modeLabel} · ${routeConfig.rules.length} 路`}
                  >
                    {shortMode} · {routeConfig.rules.length} 路
                  </span>
                );
              })()}
              {hasRunPorts && res?.inputTotal !== undefined && (
                <span className="font-mono tabular-nums text-muted-foreground">
                  输入 {res.inputTotal}
                </span>
              )}
            </div>
          )}
        </div>

        {triggerOverlay && (
          <Tip content={triggerOverlay.title}>
            <span className="inline-flex h-5 flex-none items-center gap-1 rounded-md border border-border-soft bg-inset/80 px-1.5 text-[10px] font-medium text-body">
              <StatusDot tone={triggerOverlay.tone} pulse={triggerOverlay.pulse} />
              <span className="max-w-[64px] truncate">{triggerOverlay.statusLabel}</span>
            </span>
          </Tip>
        )}

        {editable && onRunToNode && (
          <Tip content="试运行到此节点">
            <button
              type="button"
              aria-label={`试运行到 ${title}`}
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => {
                e.stopPropagation();
                onRunToNode(n.node_id);
              }}
              className="nodrag nopan grid size-6 flex-none place-items-center rounded-md text-muted-foreground opacity-0 transition-all hover:bg-primary/10 hover:text-primary group-hover/node:opacity-100 focus-visible:opacity-100"
            >
              <Play className="size-3" />
            </button>
          </Tip>
        )}
      </div>

      {/* 单输入端口 Handle（与顶栏下方或卡片左侧垂直居中对齐） */}
      {ins.length === 1 && (() => {
        const port = ins[0]!;
        const isConnected = connectedIn.has(port.port_id);
        return (
          <Handle
            type="target"
            position={Position.Left}
            id={port.port_id}
            aria-label={`输入端口 ${port.label}`}
            data-port-node={n.node_id}
            data-port-id={port.port_id}
            data-port-direction="in"
            style={{ top: isRoute ? 20 : "50%" }}
            className={cn(
              "!bg-card !ring-2 !ring-card",
              isConnected ? "!border-muted-foreground/80" : "!border-input",
              editable && "hover:!border-primary hover:!bg-primary",
            )}
          />
        );
      })()}

      {/* 卡片正文区域 */}
      {routeConfig ? (
        <div className="flex flex-col gap-1 px-2 pb-2">
          {routeConfig.rules.map((rule, idx) => {
            const portStat = res?.ports?.[rule.port_id];
            const portKnown = Boolean(
              portStat && (portStat.status === "succeeded" || portStat.status === "partial"),
            );
            const isZeroHit = Boolean(portKnown && portStat && portStat.total === 0);
            const isPortFocused = selected && focusedPortId === rule.port_id;
            const isPortHighlighted = Boolean(
              highlight?.portKeys.has(`${n.node_id}:${rule.port_id}`),
            );
            const isConnected = connectedOut.has(rule.port_id);
            const summaryStr = ruleSummary(rule, formulas ?? []);

            return (
              <div
                key={rule.port_id}
                data-route-row={rule.port_id}
                data-rule-index={idx}
                data-rule-summary={summaryStr}
                data-port-path-active={isPortHighlighted ? "true" : undefined}
                onClick={(e) => {
                  e.stopPropagation();
                  onSelectPort?.(n.node_id, rule.port_id);
                }}
                onDoubleClick={(e) => {
                  if (!editable) return;
                  e.stopPropagation();
                  setEditingRulePortId(rule.port_id);
                  setEditingRuleName(rule.name);
                }}
                className={cn(
                  "nodrag relative flex items-center gap-1.5 rounded-lg border px-2 py-1.5 text-left transition-colors",
                  isPortFocused || isPortHighlighted
                    ? "border-primary/60 bg-primary/[0.06]"
                    : "border-border-soft/90 bg-inset/65 hover:border-border",
                )}
              >
                <span className="grid size-4 flex-none place-items-center rounded bg-card font-mono text-[10px] font-semibold text-muted-foreground ring-1 ring-border-soft">
                  {idx + 1}
                </span>
                <div className="min-w-0 flex-1">
                  {editingRulePortId === rule.port_id ? (
                    <input
                      autoFocus
                      type="text"
                      aria-label="重命名规则"
                      value={editingRuleName}
                      onChange={(e) => setEditingRuleName(e.target.value)}
                      onBlur={commitRuleRename}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") commitRuleRename();
                        if (e.key === "Escape") setEditingRulePortId(null);
                      }}
                      onClick={(e) => e.stopPropagation()}
                      className="w-full rounded bg-card px-1 text-[11.5px] font-medium text-foreground ring-1 ring-ring focus:outline-none"
                    />
                  ) : (
                    <div className="truncate text-[11.5px] font-medium text-foreground leading-tight">
                      {rule.name || `规则 ${idx + 1}`}
                    </div>
                  )}
                  <div className="mt-0.5 truncate text-[10.5px] text-muted-foreground leading-tight">
                    {summaryStr}
                  </div>
                </div>

                {portStat && (
                  <span className="flex flex-none items-center gap-1 font-mono text-[10.5px] tabular-nums">
                    <span className={cn("font-semibold", isZeroHit ? "text-faint" : "text-foreground")}>
                      {portKnown ? portStat.total : "—"}
                    </span>
                    {portKnown && portStat.ratioPercent != null && (
                      <span className="text-faint">{formatPortRatio(portStat.ratioPercent)}</span>
                    )}
                  </span>
                )}

                <Handle
                  type="source"
                  position={Position.Right}
                  id={rule.port_id}
                  aria-label={`输出端口 ${rule.name || `规则 ${idx + 1}`}`}
                  data-port-node={n.node_id}
                  data-port-id={rule.port_id}
                  data-port-direction="out"
                  style={{ right: -13 }}
                  className={cn(
                    "!bg-card !ring-2 !ring-card",
                    isPortHighlighted
                      ? "!border-primary !bg-primary"
                      : isConnected
                        ? "!border-muted-foreground/80"
                        : "!border-input",
                    editable && "hover:!border-primary hover:!bg-primary",
                  )}
                />
                {editable && onQuickAddFrom && (
                  <PortQuickAddButton
                    portId={rule.port_id}
                    label={`在「${rule.name || `规则 ${idx + 1}`}」右侧追加节点`}
                    visible={selected}
                    onClick={(pos) => onQuickAddFrom(n.node_id, pos, rule.port_id)}
                  />
                )}
              </div>
            );
          })}

          {showOther && (() => {
            const portStat = res?.ports?.[ROUTE_OTHER_PORT_ID];
            const portKnown = Boolean(
              portStat && (portStat.status === "succeeded" || portStat.status === "partial"),
            );
            const isConnected = connectedOut.has(ROUTE_OTHER_PORT_ID);
            const isPortHighlighted = Boolean(
              highlight?.portKeys.has(`${n.node_id}:${ROUTE_OTHER_PORT_ID}`),
            );
            return (
              <div
                data-route-row={ROUTE_OTHER_PORT_ID}
                onClick={(e) => {
                  e.stopPropagation();
                  onSelectPort?.(n.node_id, ROUTE_OTHER_PORT_ID);
                }}
                className={cn(
                  "nodrag relative flex h-7 items-center justify-between gap-2 rounded-lg border border-dashed px-2 text-[11px]",
                  selected && focusedPortId === ROUTE_OTHER_PORT_ID
                    ? "border-primary/60 bg-primary/[0.05] text-foreground"
                    : "border-border-soft bg-inset/40 text-muted-foreground",
                )}
              >
                <span>其他（兜底）</span>
                {portStat && (
                  <span className="flex items-center gap-1 font-mono text-[10.5px] tabular-nums">
                    <span className={portKnown && portStat.total > 0 ? "font-semibold text-body" : "text-faint"}>
                      {portKnown ? portStat.total : "—"}
                    </span>
                    {portKnown && portStat.ratioPercent != null && (
                      <span className="text-faint">{formatPortRatio(portStat.ratioPercent)}</span>
                    )}
                  </span>
                )}
                <Handle
                  type="source"
                  position={Position.Right}
                  id={ROUTE_OTHER_PORT_ID}
                  aria-label="输出端口 其他"
                  data-port-node={n.node_id}
                  data-port-id={ROUTE_OTHER_PORT_ID}
                  data-port-direction="out"
                  style={{ right: -13 }}
                  className={cn(
                    "!bg-card !ring-2 !ring-card",
                    isPortHighlighted
                      ? "!border-primary !bg-primary"
                      : isConnected
                        ? "!border-muted-foreground/80"
                        : "!border-input",
                    editable && "hover:!border-primary hover:!bg-primary",
                  )}
                />
                {editable && onQuickAddFrom && (
                  <PortQuickAddButton
                    portId={ROUTE_OTHER_PORT_ID}
                    label="在「其他」出口右侧追加节点"
                    visible={selected}
                    onClick={(pos) => onQuickAddFrom(n.node_id, pos, ROUTE_OTHER_PORT_ID)}
                  />
                )}
              </div>
            );
          })()}

          {showInc && (() => {
            const portStat = res?.ports?.[ROUTE_INCOMPUTABLE_PORT_ID];
            const portKnown = Boolean(
              portStat && (portStat.status === "succeeded" || portStat.status === "partial"),
            );
            const hasAbnormal = Boolean(portKnown && portStat && portStat.total > 0);
            const isConnected = connectedOut.has(ROUTE_INCOMPUTABLE_PORT_ID);
            const isPortHighlighted = Boolean(
              highlight?.portKeys.has(`${n.node_id}:${ROUTE_INCOMPUTABLE_PORT_ID}`),
            );
            return (
              <div
                data-route-row={ROUTE_INCOMPUTABLE_PORT_ID}
                onClick={(e) => {
                  e.stopPropagation();
                  onSelectPort?.(n.node_id, ROUTE_INCOMPUTABLE_PORT_ID);
                }}
                className={cn(
                  "nodrag relative flex h-7 items-center justify-between gap-2 rounded-lg border px-2 text-[11px]",
                  hasAbnormal
                    ? "border-warn-border bg-warn-surface text-warn-fg"
                    : "border-border-soft bg-inset/40 text-muted-foreground",
                )}
              >
                <span className="inline-flex items-center gap-1">
                  <AlertTriangle className="size-3" />
                  不可计算
                </span>
                {portStat && (
                  <span className="flex items-center gap-1 font-mono text-[10.5px] tabular-nums">
                    <span className={hasAbnormal ? "font-semibold text-warn-fg" : "text-faint"}>
                      {portKnown ? portStat.total : "—"}
                    </span>
                    {portKnown && portStat.ratioPercent != null && (
                      <span className="text-faint">{formatPortRatio(portStat.ratioPercent)}</span>
                    )}
                  </span>
                )}
                <Handle
                  type="source"
                  position={Position.Right}
                  id={ROUTE_INCOMPUTABLE_PORT_ID}
                  aria-label="输出端口 不可计算"
                  data-port-node={n.node_id}
                  data-port-id={ROUTE_INCOMPUTABLE_PORT_ID}
                  data-port-direction="out"
                  style={{ right: -13 }}
                  className={cn(
                    "!bg-card !ring-2 !ring-card",
                    isPortHighlighted
                      ? "!border-primary !bg-primary"
                      : hasAbnormal
                        ? "!border-warn"
                        : isConnected
                          ? "!border-muted-foreground/80"
                          : "!border-input",
                    editable && "hover:!border-primary hover:!bg-primary",
                  )}
                />
                {editable && onQuickAddFrom && (
                  <PortQuickAddButton
                    portId={ROUTE_INCOMPUTABLE_PORT_ID}
                    label="在「不可计算」出口右侧追加节点"
                    visible={selected}
                    onClick={(pos) => onQuickAddFrom(n.node_id, pos, ROUTE_INCOMPUTABLE_PORT_ID)}
                  />
                )}
              </div>
            );
          })()}

          {editable && onAddRouteRule && (
            <button
              type="button"
              onPointerDown={(e) => e.stopPropagation()}
              onClick={(e) => {
                e.stopPropagation();
                onAddRouteRule(n.node_id);
              }}
              className="nodrag nopan mt-0.5 flex h-6 items-center justify-center gap-1 rounded-md border border-dashed border-border-soft text-[10.5px] text-muted-foreground transition-colors hover:border-border hover:bg-inset/70 hover:text-foreground"
            >
              <Plus className="size-3" />
              添加分流规则
            </button>
          )}
        </div>
      ) : ins.length > 1 ? (
        <div className="flex flex-col gap-1 px-2 pb-2">
          {ins.map((port) => {
            const isConnected = connectedIn.has(port.port_id);
            return (
              <div
                key={port.port_id}
                className="relative flex h-7 items-center rounded-lg border border-border-soft/90 bg-inset/65 px-2.5 text-[11.5px] font-medium text-body"
              >
                <Handle
                  type="target"
                  position={Position.Left}
                  id={port.port_id}
                  aria-label={`输入端口 ${port.label}`}
                  data-port-node={n.node_id}
                  data-port-id={port.port_id}
                  data-port-direction="in"
                  style={{ left: -13 }}
                  className={cn(
                    "!bg-card !ring-2 !ring-card",
                    isConnected ? "!border-muted-foreground/80" : "!border-input",
                    editable && "hover:!border-primary hover:!bg-primary",
                  )}
                />
                <span className="truncate">{port.label}</span>
              </div>
            );
          })}
        </div>
      ) : outs.length > 1 ? (
        <div className="flex flex-col gap-1 px-2 pb-2">
          <div className="rounded-lg border border-border-soft/85 bg-inset/65 px-2.5 py-1.5">
            <div
              className={cn(
                "truncate text-[11.5px] leading-snug",
                unconfigured ? "font-normal text-faint" : "font-medium text-body",
              )}
              title={primaryText}
            >
              {primaryText}
            </div>
            {secondaryText && (
              <div
                className="mt-0.5 truncate text-[10.5px] leading-snug text-muted-foreground"
                title={secondaryText}
              >
                {secondaryText}
              </div>
            )}
          </div>
          {outs.map((port) => {
            const isConnected = connectedOut.has(port.port_id);
            const isPortHighlighted = Boolean(
              highlight?.portKeys.has(`${n.node_id}:${port.port_id}`),
            );
            return (
              <div
                key={port.port_id}
                className="relative flex h-7 items-center justify-end rounded-lg border border-border-soft/90 bg-inset/65 px-2.5 text-[11px] font-medium text-body"
              >
                <span className="truncate">{port.label}</span>
                <Handle
                  type="source"
                  position={Position.Right}
                  id={port.port_id}
                  aria-label={`输出端口 ${port.label}`}
                  data-port-node={n.node_id}
                  data-port-id={port.port_id}
                  data-port-direction="out"
                  style={{ right: -13 }}
                  className={cn(
                    "!bg-card !ring-2 !ring-card",
                    isPortHighlighted
                      ? "!border-primary !bg-primary"
                      : isConnected
                        ? "!border-muted-foreground/80"
                        : "!border-input",
                    editable && "hover:!border-primary hover:!bg-primary",
                  )}
                />
                {editable && onQuickAddFrom && (
                  <PortQuickAddButton
                    portId={port.port_id}
                    label={`在「${port.label}」出口右侧追加下游节点`}
                    visible={selected}
                    onClick={(pos) => onQuickAddFrom(n.node_id, pos, port.port_id)}
                  />
                )}
              </div>
            );
          })}
        </div>
      ) : (
        <div className="px-2 pb-2">
          <div className="rounded-lg border border-border-soft/85 bg-inset/65 px-2.5 py-1.5">
            <div
              className={cn(
                "truncate text-[11.5px] leading-snug",
                unconfigured ? "font-normal text-faint" : "font-medium text-body",
              )}
              title={primaryText}
            >
              {primaryText}
            </div>
            {secondaryText && (
              <div
                className="mt-0.5 truncate text-[10.5px] leading-snug text-muted-foreground"
                title={secondaryText}
              >
                {secondaryText}
              </div>
            )}
          </div>
        </div>
      )}

      {/* 单输出端口 Handle + 右侧快捷追加按钮 */}
      {!isRoute && outs.length === 1 && (() => {
        const port = outs[0]!;
        const isConnected = connectedOut.has(port.port_id);
        const isPortHighlighted = Boolean(
          highlight?.portKeys.has(`${n.node_id}:${port.port_id}`),
        );
        return (
          <>
            <Handle
              type="source"
              position={Position.Right}
              id={port.port_id}
              aria-label={`输出端口 ${port.label}`}
              data-port-node={n.node_id}
              data-port-id={port.port_id}
              data-port-direction="out"
              className={cn(
                "!bg-card !ring-2 !ring-card",
                isPortHighlighted
                  ? "!border-primary !bg-primary"
                  : isConnected
                    ? "!border-muted-foreground/80"
                    : "!border-input",
                editable && "hover:!border-primary hover:!bg-primary",
              )}
            />
            {editable && onQuickAddFrom && (
              <PortQuickAddButton
                portId={port.port_id}
                label={`在「${title}」右侧追加节点`}
                visible={selected}
                onClick={(pos) => onQuickAddFrom(n.node_id, pos, port.port_id)}
              />
            )}
          </>
        );
      })()}
    </div>
  );
});
