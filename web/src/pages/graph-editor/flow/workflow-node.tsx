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
  NODE_W,
  ROUTE_NODE_W,
  ROUTE_RUN_NODE_W,
  type WorkflowNodeData,
} from "./types";

function isUnconfiguredText(text: string): boolean {
  return (
    !text ||
    text.startsWith("未选") ||
    text.startsWith("未配置") ||
    text.startsWith("未指定") ||
    text === "未命名入口"
  );
}

function PortQuickAddButton({
  portId,
  label,
  visible,
  hoverScope = "node",
  onClick,
}: {
  portId: string;
  label: string;
  visible: boolean;
  hoverScope?: "node" | "port";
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
          "nodrag nopan absolute top-1/2 -right-[31px] z-10 grid size-5 -translate-y-1/2 place-items-center rounded-full border border-border bg-card text-muted-foreground shadow-control transition-[opacity,background-color,border-color,color] duration-150 hover:border-primary hover:bg-primary hover:text-primary-foreground",
          visible
            ? "opacity-100"
            : hoverScope === "port"
              ? "pointer-events-none opacity-0 group-hover/port:pointer-events-auto group-hover/port:opacity-100 focus-visible:pointer-events-auto focus-visible:opacity-100"
              : "pointer-events-none opacity-0 group-hover/node:pointer-events-auto group-hover/node:opacity-100 focus-visible:pointer-events-auto focus-visible:opacity-100",
        )}
      >
        <Plus className="size-3" />
      </button>
    </Tip>
  );
}

function handleStateClass(opts: {
  isHighlighted?: boolean;
  hasWarning?: boolean;
  isConnected: boolean;
}): string {
  if (opts.isHighlighted) {
    return "!border-info !bg-info";
  }
  if (opts.hasWarning) {
    return "!border-warn !bg-warn-surface";
  }
  if (opts.isConnected) {
    return "!border-muted-foreground !bg-muted";
  }
  return "!border-input !bg-card";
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
  const hasActiveOverlay = Boolean(res && !res.quiet);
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
  const hasAddRuleFooter = Boolean(routeConfig && editable && onAddRouteRule);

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
          ? "border-destructive ring-2 ring-destructive/25"
          : isHighlighted
            ? "border-info ring-2 ring-info/30 shadow-node-hover"
            : selected
              ? "border-info ring-2 ring-info/22 shadow-node-hover"
              : "border-border hover:border-input hover:shadow-node-hover",
        (quiet || dimmedByHighlight) && "opacity-55",
      )}
    >
      {res && (
        <Tip content={res.title}>
          <span
            className={cn(
              "absolute -top-2.5 right-2.5 z-10 flex items-center gap-1",
              !res.title && "pointer-events-none",
            )}
          >
            {res.quiet ? (
              res.label && (
                <span className="inline-flex h-[18px] items-center rounded-md border border-border-soft bg-card px-1.5 text-[10px] leading-none text-faint shadow-control">
                  {res.label}
                </span>
              )
            ) : (
              <>
                {res.count && (
                  <Badge
                    tone={res.tone}
                    dot={res.tone === "live" && !res.label}
                    className={cn(
                      "h-[19px] gap-1 rounded-md font-mono text-[10.5px] leading-none font-medium shadow-control tabular-nums",
                      (res.tone === "ok" || res.tone === "mute") &&
                        "border-border bg-card text-foreground",
                    )}
                  >
                    {res.count}
                  </Badge>
                )}
                {res.label && (
                  <Badge
                    tone={res.tone}
                    dot={res.tone === "live"}
                    className="h-[19px] rounded-md shadow-control"
                  >
                    {res.label}
                  </Badge>
                )}
              </>
            )}
          </span>
        </Tip>
      )}

      <div
        style={{ minHeight: NODE_HEADER_H }}
        className="relative flex items-center gap-2 px-3 py-2"
      >
        <KindIcon
          kind={kind}
          action={kind === "trade" ? n.config.action : undefined}
          className="size-6 rounded-md"
          iconClassName="size-3.5"
        />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <span className="truncate text-[12.5px] leading-tight font-semibold tracking-[-0.01em] text-foreground">
              {title}
            </span>
            {!n.enabled && kind !== "trigger" && (
              <span className="flex-none rounded bg-muted px-1 py-0.5 text-[9.5px] leading-none text-faint">
                已停用
              </span>
            )}
            {flagged && (
              <AlertTriangle
                aria-label="节点存在校验问题"
                className="size-3.5 flex-none text-fail-fg"
              />
            )}
          </div>
          {routeConfig &&
            (routeConfig.rules.length > 1 || (hasRunPorts && res?.inputTotal !== undefined)) && (
              <div className="mt-0.5 flex items-center gap-1.5 text-[10px] leading-tight text-faint">
                {routeConfig.rules.length > 1 &&
                  (() => {
                    const modeLabel =
                      ROUTE_MODES.find((m) => m.value === routeConfig.match_mode)?.label ??
                      routeConfig.match_mode;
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
                  <span className="font-mono text-muted-foreground tabular-nums">
                    输入 {res.inputTotal}
                  </span>
                )}
              </div>
            )}
        </div>

        {triggerOverlay && (
          <Tip content={triggerOverlay.title}>
            <span className="inline-flex h-5 flex-none items-center gap-1 rounded-md border border-border-soft bg-inset/85 px-1.5 text-[10px] font-medium text-body">
              <StatusDot tone={triggerOverlay.tone} pulse={triggerOverlay.pulse} />
              <span className="max-w-[70px] truncate">{triggerOverlay.statusLabel}</span>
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
              className="nodrag nopan absolute top-1/2 right-2 z-10 grid size-6 -translate-y-1/2 place-items-center rounded-md border border-border-soft bg-card/95 text-muted-foreground opacity-0 shadow-control transition-all hover:border-info/40 hover:bg-accent hover:text-info-fg group-hover/node:opacity-100 focus-visible:opacity-100"
            >
              <Play className="size-3" />
            </button>
          </Tip>
        )}
      </div>

      {ins.length === 1 &&
        (() => {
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
              style={{ top: isRoute || outs.length > 1 ? NODE_HEADER_H / 2 : "50%" }}
              className={handleStateClass({ isConnected })}
            />
          );
        })()}

      {routeConfig ? (
        <div className="flex flex-col">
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
            const ruleUnconfigured = summaryStr === "未配置条件";
            const isLastRow =
              idx === routeConfig.rules.length - 1 &&
              !showOther &&
              !showInc &&
              !hasAddRuleFooter;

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
                  "group/port nodrag relative flex items-center gap-2 border-t border-border-soft/85 px-3 py-2 text-left transition-colors",
                  isPortFocused || isPortHighlighted
                    ? "bg-info/[0.07]"
                    : "hover:bg-inset/55",
                  isLastRow && "rounded-b-[13px]",
                )}
              >
                <span
                  className={cn(
                    "grid size-4 flex-none place-items-center rounded-[4px] font-mono text-[10px] font-semibold tabular-nums",
                    isPortFocused || isPortHighlighted
                      ? "bg-info/15 text-info-fg"
                      : "bg-inset text-muted-foreground",
                  )}
                >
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
                    <div
                      className="truncate text-[11.5px] leading-tight font-medium text-foreground"
                      title={editable ? `${rule.name || `规则 ${idx + 1}`}（双击改名）` : undefined}
                    >
                      {rule.name || `规则 ${idx + 1}`}
                    </div>
                  )}
                  <div
                    className={cn(
                      "mt-0.5 truncate text-[10.5px] leading-tight",
                      ruleUnconfigured ? "text-faint" : "text-muted-foreground",
                    )}
                    title={summaryStr}
                  >
                    {summaryStr}
                  </div>
                </div>

                {portStat && (
                  <span className="flex flex-none items-center gap-1 font-mono text-[10.5px] tabular-nums">
                    <span
                      className={cn(
                        "font-semibold",
                        isZeroHit ? "text-faint" : "text-foreground",
                      )}
                    >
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
                  className={handleStateClass({ isHighlighted: isPortHighlighted, isConnected })}
                />
                {editable && onQuickAddFrom && (
                  <PortQuickAddButton
                    portId={rule.port_id}
                    label={`在「${rule.name || `规则 ${idx + 1}`}」右侧追加节点`}
                    visible={selected && !isConnected && !hasActiveOverlay}
                    hoverScope="port"
                    onClick={(pos) => onQuickAddFrom(n.node_id, pos, rule.port_id)}
                  />
                )}
              </div>
            );
          })}

          {showOther &&
            (() => {
              const portStat = res?.ports?.[ROUTE_OTHER_PORT_ID];
              const portKnown = Boolean(
                portStat && (portStat.status === "succeeded" || portStat.status === "partial"),
              );
              const isConnected = connectedOut.has(ROUTE_OTHER_PORT_ID);
              const isPortHighlighted = Boolean(
                highlight?.portKeys.has(`${n.node_id}:${ROUTE_OTHER_PORT_ID}`),
              );
              const isLastRow = !showInc && !hasAddRuleFooter;
              return (
                <div
                  data-route-row={ROUTE_OTHER_PORT_ID}
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelectPort?.(n.node_id, ROUTE_OTHER_PORT_ID);
                  }}
                  className={cn(
                    "group/port nodrag relative flex h-7 items-center justify-between gap-2 border-t border-dashed border-border-soft px-3 text-[11px] transition-colors",
                    (selected && focusedPortId === ROUTE_OTHER_PORT_ID) || isPortHighlighted
                      ? "bg-info/[0.06] text-foreground"
                      : "bg-inset/35 text-muted-foreground hover:bg-inset/60",
                    isLastRow && "rounded-b-[13px]",
                  )}
                >
                  <span>其他（兜底）</span>
                  {portStat && (
                    <span className="flex items-center gap-1 font-mono text-[10.5px] tabular-nums">
                      <span
                        className={
                          portKnown && portStat.total > 0 ? "font-semibold text-body" : "text-faint"
                        }
                      >
                        {portKnown ? portStat.total : "—"}
                      </span>
                      {portKnown && portStat.ratioPercent != null && (
                        <span className="text-faint">
                          {formatPortRatio(portStat.ratioPercent)}
                        </span>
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
                    className={handleStateClass({ isHighlighted: isPortHighlighted, isConnected })}
                  />
                  {editable && onQuickAddFrom && (
                    <PortQuickAddButton
                      portId={ROUTE_OTHER_PORT_ID}
                      label="在「其他」出口右侧追加节点"
                      visible={selected && !isConnected && !hasActiveOverlay}
                      hoverScope="port"
                      onClick={(pos) => onQuickAddFrom(n.node_id, pos, ROUTE_OTHER_PORT_ID)}
                    />
                  )}
                </div>
              );
            })()}

          {showInc &&
            (() => {
              const portStat = res?.ports?.[ROUTE_INCOMPUTABLE_PORT_ID];
              const portKnown = Boolean(
                portStat && (portStat.status === "succeeded" || portStat.status === "partial"),
              );
              const hasAbnormal = Boolean(portKnown && portStat && portStat.total > 0);
              const isConnected = connectedOut.has(ROUTE_INCOMPUTABLE_PORT_ID);
              const isPortHighlighted = Boolean(
                highlight?.portKeys.has(`${n.node_id}:${ROUTE_INCOMPUTABLE_PORT_ID}`),
              );
              const isLastRow = !hasAddRuleFooter;
              return (
                <div
                  data-route-row={ROUTE_INCOMPUTABLE_PORT_ID}
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelectPort?.(n.node_id, ROUTE_INCOMPUTABLE_PORT_ID);
                  }}
                  className={cn(
                    "group/port nodrag relative flex h-7 items-center justify-between gap-2 border-t px-3 text-[11px] transition-colors",
                    hasAbnormal
                      ? "border-warn-border bg-warn-surface text-warn-fg"
                      : (selected && focusedPortId === ROUTE_INCOMPUTABLE_PORT_ID) ||
                          isPortHighlighted
                        ? "border-border-soft bg-info/[0.06] text-foreground"
                        : "border-border-soft bg-inset/35 text-muted-foreground hover:bg-inset/60",
                    isLastRow && "rounded-b-[13px]",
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
                        <span className="text-faint">
                          {formatPortRatio(portStat.ratioPercent)}
                        </span>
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
                    className={handleStateClass({
                      isHighlighted: isPortHighlighted,
                      hasWarning: hasAbnormal,
                      isConnected,
                    })}
                  />
                  {editable && onQuickAddFrom && (
                    <PortQuickAddButton
                      portId={ROUTE_INCOMPUTABLE_PORT_ID}
                      label="在「不可计算」出口右侧追加节点"
                      visible={selected && !isConnected && !hasActiveOverlay}
                      hoverScope="port"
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
              className="nodrag nopan flex h-7 w-full items-center justify-center gap-1 rounded-b-[13px] border-t border-dashed border-border-soft text-[11px] text-muted-foreground transition-colors hover:bg-inset/65 hover:text-foreground"
            >
              <Plus className="size-3" />
              添加分流规则
            </button>
          )}
        </div>
      ) : ins.length > 1 ? (
        <div className="flex flex-col">
          {ins.map((port, idx) => {
            const isConnected = connectedIn.has(port.port_id);
            const isLast = idx === ins.length - 1;
            return (
              <div
                key={port.port_id}
                className={cn(
                  "relative flex h-[30px] items-center border-t border-border-soft/85 bg-inset/25 px-3 text-[11.5px] font-medium text-body",
                  isLast && "rounded-b-[13px]",
                )}
              >
                <Handle
                  type="target"
                  position={Position.Left}
                  id={port.port_id}
                  aria-label={`输入端口 ${port.label}`}
                  data-port-node={n.node_id}
                  data-port-id={port.port_id}
                  data-port-direction="in"
                  className={handleStateClass({ isConnected })}
                />
                <span className="truncate">{port.label}</span>
              </div>
            );
          })}
        </div>
      ) : outs.length > 1 ? (
        <div className="flex flex-col">
          <div className="border-t border-border-soft/80 bg-inset/25 px-3 py-1.5">
            <div
              className={cn(
                "flex items-center gap-1.5 truncate text-[11.5px] leading-snug",
                unconfigured ? "font-normal text-faint" : "font-medium text-body",
              )}
              title={primaryText}
            >
              {unconfigured && (
                <span aria-hidden className="size-1.5 flex-none rounded-full border border-input" />
              )}
              <span className="truncate">{primaryText}</span>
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
          {outs.map((port, idx) => {
            const isConnected = connectedOut.has(port.port_id);
            const isPortHighlighted = Boolean(
              highlight?.portKeys.has(`${n.node_id}:${port.port_id}`),
            );
            const isLast = idx === outs.length - 1;
            return (
              <div
                key={port.port_id}
                className={cn(
                  "group/port relative flex h-7 items-center justify-end border-t border-border-soft/85 bg-inset/35 px-3 text-[11px] font-medium text-body",
                  isLast && "rounded-b-[13px]",
                )}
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
                  className={handleStateClass({ isHighlighted: isPortHighlighted, isConnected })}
                />
                {editable && onQuickAddFrom && (
                  <PortQuickAddButton
                    portId={port.port_id}
                    label={`在「${port.label}」出口右侧追加下游节点`}
                    visible={selected && !isConnected && !hasActiveOverlay}
                    hoverScope="port"
                    onClick={(pos) => onQuickAddFrom(n.node_id, pos, port.port_id)}
                  />
                )}
              </div>
            );
          })}
        </div>
      ) : (
        <div className="rounded-b-[13px] border-t border-border-soft/80 bg-inset/25 px-3 py-2">
          <div
            className={cn(
              "flex items-center gap-1.5 truncate text-[11.5px] leading-snug",
              unconfigured ? "font-normal text-faint" : "font-medium text-body",
            )}
            title={primaryText}
          >
            {unconfigured && (
              <span aria-hidden className="size-1.5 flex-none rounded-full border border-input" />
            )}
            <span className="truncate">{primaryText}</span>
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
      )}

      {!isRoute &&
        outs.length === 1 &&
        (() => {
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
                className={handleStateClass({ isHighlighted: isPortHighlighted, isConnected })}
              />
              {editable && onQuickAddFrom && (
                <PortQuickAddButton
                  portId={port.port_id}
                  label={`在「${title}」右侧追加节点`}
                  visible={selected && !isConnected && !hasActiveOverlay}
                  onClick={(pos) => onQuickAddFrom(n.node_id, pos, port.port_id)}
                />
              )}
            </>
          );
        })()}
    </div>
  );
});
