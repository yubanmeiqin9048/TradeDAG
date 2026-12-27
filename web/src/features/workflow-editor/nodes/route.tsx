import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  Copy,
  GitFork,
  GripVertical,
  Plus,
  RotateCcw,
  Trash2,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { Definition, GraphNode, Unit } from "@/shared/api/resources";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { Checkbox, CheckboxGroup } from "@/shared/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/shared/ui/dialog";
import { Label } from "@/shared/ui/label";
import { NumberInput } from "@/shared/ui/number-input";
import { Switch } from "@/shared/ui/switch";
import { Tip } from "@/shared/ui/tooltip";

import {
  defaultComparison,
  defaultConfirmation,
  emptyCompareCondition,
  emptyConditionGroup,
  isSignalOperand,
  ROUTE_INCOMPUTABLE_PORT_ID,
  ROUTE_OTHER_PORT_ID,
  signalComparison,
  signalComparisonValue,
  type ConfirmationRule,
  type NodeConfig,
  type PassMode,
} from "../lib/graph";
import {
  addRouteRule,
  conditionSummary,
  confirmationSummary,
  duplicateRouteRule,
  renameRouteRule,
  reorderRouteRules,
  ROUTE_MODES,
  ruleSummary,
  syncRuleAutoName,
  type RouteRuleDiagnostic,
} from "../lib/route-rules";
import { AddButton, AddButtonRow, CollapsibleSection, Empty, Field, HelpTip, Item, Section, Segmented } from "../inspector-primitives";
import { useAvailableFields, ValueSpecEditor, type EditorContext } from "../value-spec-editor";
import { ComparisonForm, shiftOpen, SignalComparisonForm } from "./shared";
import type { NodeConfigOf, NodeDescriptor, NodeInspectorProps, RouteEditorContext } from "./types";

type RouteRuleCfg = NodeConfigOf<"route">["rules"][number];
type GroupCfg = RouteRuleCfg["condition"];
type CondNode = GroupCfg["items"][number];

function countConditionLeaves(
  group: Extract<NodeConfig | GraphNode["config"], { kind: "route" }>["rules"][number]["condition"],
): { leaves: number; nested: boolean } {
  let leaves = 0;
  let nested = false;
  for (const item of group.items) {
    if (item.kind === "group") {
      nested = true;
      const sub = countConditionLeaves(item);
      leaves += sub.leaves;
    } else {
      leaves += 1;
    }
  }
  return { leaves, nested };
}

function ConditionGroupEditor({
  group,
  onChange,
  formulas,
  editorContext,
  depth = 0,
  pathLabel = "",
  actionsStickyAtPanelBottom = true,
  onRemove,
}: {
  group: GroupCfg;
  onChange: (next: GroupCfg) => void;
  formulas: Definition[];
  editorContext?: EditorContext;
  depth?: number;
  pathLabel?: string;
  actionsStickyAtPanelBottom?: boolean;
  onRemove?: () => void;
}) {
  const fields = useAvailableFields(editorContext);
  const [open, setOpen] = useState<number | null>(null);
  const putItem = (idx: number, nextItem: CondNode) =>
    onChange({
      ...group,
      items: group.items.map((x, j) => (j === idx ? nextItem : x)),
    });
  const removeItem = (idx: number) => {
    setOpen(shiftOpen(open, idx));
    onChange({
      ...group,
      items: group.items.filter((_, j) => j !== idx),
    });
  };
  const addCondition = () => {
    setOpen(group.items.length);
    onChange({
      ...group,
      items: [...group.items, emptyCompareCondition()],
    });
  };
  const addSubGroup = () => {
    const childCombine: "all" | "any" = group.combine === "all" ? "any" : "all";
    onChange({
      ...group,
      items: [...group.items, emptyConditionGroup(childCombine, true)],
    });
  };

  const combineLabel = depth === 0 ? "条件组合" : `条件组 ${pathLabel} 组合`;
  const combineControl = (
    <Segmented
      label={combineLabel}
      value={group.combine}
      options={[
        ["all", "全部满足（且）"],
        ["any", "任一满足（或）"],
      ]}
      onChange={(combine) => onChange({ ...group, combine })}
    />
  );

  const body = (
    <>
      {depth === 0 && group.items.length >= 2 && (
        <Section title="组合逻辑" aside={`${group.items.length} 项`}>
          <Field
            label="条件之间"
            tip="按配置顺序三值求值。全部满足遇否即否，任一满足遇是即是，未知不短路。"
          >
            {combineControl}
          </Field>
        </Section>
      )}
      {!group.items.length && <Empty>尚无分流条件，点击下方按钮添加</Empty>}
      <div className="flex flex-col gap-2">
        {group.items.map((item, i) => {
          const itemPath = pathLabel ? `${pathLabel}.${i + 1}` : `${i + 1}`;
          if (item.kind === "group") {
            return (
              <ConditionGroupEditor
                key={`group-${i}`}
                group={item}
                onChange={(nextChild) => putItem(i, nextChild)}
                formulas={formulas}
                editorContext={editorContext}
                depth={depth + 1}
                pathLabel={itemPath}
                onRemove={() => removeItem(i)}
              />
            );
          }
          const leftIsSignal = isSignalOperand(item.left, formulas);
          return (
            <Item
              key={`cond-${i}`}
              index={i}
              title={`条件 ${itemPath}`}
              summary={conditionSummary(item, formulas)}
              open={open === i}
              onToggle={() => setOpen(open === i ? null : i)}
              removeLabel="删除条件"
              onRemove={() => removeItem(i)}
            >
              <div className="flex flex-col gap-2.5">
                <ValueSpecEditor
                  ariaPrefix="左侧"
                  value={item.left}
                  formulas={formulas}
                  fields={fields}
                  onChange={(left) => {
                    const nextLeftIsSignal = isSignalOperand(left, formulas);
                    let nextComparison = item.comparison;
                    if (nextLeftIsSignal && (!leftIsSignal || signalComparisonValue(item.comparison) === null)) {
                      nextComparison = signalComparison(true);
                    } else if (!nextLeftIsSignal && leftIsSignal) {
                      nextComparison = defaultComparison();
                    }
                    putItem(i, { ...item, left, comparison: nextComparison });
                  }}
                />
                <div className="border-t border-border-soft/80 pt-2.5">
                  {leftIsSignal ? (
                    <SignalComparisonForm
                      label="比较"
                      comparison={item.comparison}
                      onChange={(comparison) => putItem(i, { ...item, comparison })}
                    />
                  ) : (
                    <ComparisonForm
                      label="比较"
                      comparison={item.comparison}
                      formulas={formulas}
                      fields={fields}
                      onChange={(comparison) => putItem(i, { ...item, comparison })}
                    />
                  )}
                </div>
              </div>
            </Item>
          );
        })}
      </div>
      <AddButtonRow stickyAtPanelBottom={actionsStickyAtPanelBottom && depth === 0}>
        <AddButton onClick={addCondition}>添加条件</AddButton>
        <AddButton onClick={addSubGroup}>添加条件组</AddButton>
      </AddButtonRow>
    </>
  );

  if (depth === 0) {
    return body;
  }

  return (
    <section
      aria-label={`条件组 ${pathLabel}`}
      className="flex flex-col gap-2.5 rounded-lg bg-inset/75 p-2.5 ring-1 ring-border-soft"
    >
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5">
          <span className="text-xs font-semibold text-foreground">条件组 {pathLabel}</span>
          <Badge className="font-mono text-2xs">
            {group.items.length} 项
          </Badge>
        </div>
        {onRemove && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-6 text-faint hover:text-destructive"
            aria-label="删除条件组"
            onClick={onRemove}
          >
            <Trash2 className="size-3.5" />
          </Button>
        )}
      </div>
      <Field label="组内逻辑">{combineControl}</Field>
      {body}
    </section>
  );
}

function RouteForm({
  c,
  onChange,
  formulas,
  units = [],
  incomputableConnected = false,
  routeContext,
  editorContext,
}: {
  c: NodeConfigOf<"route">;
  onChange: (c: NodeConfig) => void;
  formulas: Definition[];
  units?: Unit[];
  incomputableConnected?: boolean;
  routeContext?: RouteEditorContext;
  editorContext?: EditorContext;
}) {
  const [activePortId, setActivePortId] = useState<string>(
    () => routeContext?.focusedPortId ?? c.rules[0]?.port_id ?? "",
  );
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(
    () =>
      routeContext?.focusedPortId === ROUTE_OTHER_PORT_ID ||
      routeContext?.focusedPortId === ROUTE_INCOMPUTABLE_PORT_ID,
  );
  const [inlineRename, setInlineRename] = useState<{ portId: string; draft: string; error?: string } | null>(null);
  const [pendingModeAction, setPendingModeAction] = useState<
    { kind: "add" } | { kind: "duplicate"; index: number } | null
  >(null);
  const draggingIdxRef = useRef<number | null>(null);
  const [dropIdx, setDropIdx] = useState<number | null>(null);
  const ruleRefs = useRef<Map<string, HTMLDivElement>>(new Map());
  const specialOtherRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!routeContext?.focusedPortId) return;
    setActivePortId(routeContext.focusedPortId);
    if (
      routeContext.focusedPortId === ROUTE_OTHER_PORT_ID ||
      routeContext.focusedPortId === ROUTE_INCOMPUTABLE_PORT_ID
    ) {
      setAdvancedOpen(true);
      specialOtherRef.current?.scrollIntoView?.({ block: "nearest" });
    } else {
      ruleRefs.current.get(routeContext.focusedPortId)?.scrollIntoView?.({ block: "nearest" });
    }
  }, [routeContext?.focusedPortId]);

  const resolvedIdx = c.rules.findIndex((r) => r.port_id === activePortId);
  const activeIdx = resolvedIdx >= 0 ? resolvedIdx : 0;
  const activeRule = c.rules[activeIdx];
  const outgoingCounts = routeContext?.outgoingCountByPort;
  const otherCount = outgoingCounts?.get(ROUTE_OTHER_PORT_ID) ?? 0;
  const diagnosticsByPort = useMemo(() => {
    const map = new Map<string, RouteRuleDiagnostic[]>();
    for (const d of routeContext?.warnings ?? []) {
      if (!d.port_id) continue;
      const item: RouteRuleDiagnostic = {
        kind: d.kind,
        port_id: d.port_id,
        related_port_id: d.related_port_id ?? null,
        message: d.message,
      };
      const list = map.get(d.port_id);
      if (list) list.push(item);
      else map.set(d.port_id, [item]);
    }
    return map;
  }, [routeContext?.warnings]);
  const diagnosticBadgeLabel = (kind: RouteRuleDiagnostic["kind"]) =>
    kind === "duplicate" ? "重复" : kind === "contradiction" ? "区间矛盾" : "被遮蔽";

  const focusPort = (portId: string) => {
    setActivePortId(portId);
    routeContext?.onFocusPort?.(portId);
  };

  const updateRule = (idx: number, next: RouteRuleCfg, autoRefreshName = false) => {
    let nextRules = c.rules.map((r, i) => (i === idx ? next : r));
    if (autoRefreshName) {
      nextRules = syncRuleAutoName(nextRules, idx, formulas);
    }
    onChange({
      ...c,
      rules: nextRules,
    });
  };

  const handleAddRule = () => {
    if (c.rules.length === 1) {
      setPendingModeAction({ kind: "add" });
      return;
    }
    const { config: next, portId } = addRouteRule(c, formulas);
    onChange(next);
    focusPort(portId);
  };

  const handleDuplicateRule = (idx: number) => {
    if (c.rules.length === 1) {
      setPendingModeAction({ kind: "duplicate", index: idx });
      return;
    }
    const { config: next, portId } = duplicateRouteRule(c, idx);
    onChange(next);
    focusPort(portId);
  };

  const confirmSecondRuleMode = (match_mode: "exclusive" | "independent") => {
    if (!pendingModeAction) return;
    const { config: next, portId } =
      pendingModeAction.kind === "add"
        ? addRouteRule({ ...c, match_mode }, formulas)
        : duplicateRouteRule({ ...c, match_mode }, pendingModeAction.index);
    setPendingModeAction(null);
    onChange({ ...next, match_mode });
    focusPort(portId);
  };

  const handleReorder = (fromIndex: number, toIndex: number) => {
    if (fromIndex === toIndex) return;
    onChange(reorderRouteRules(c, fromIndex, toIndex));
  };

  const handleDeleteRule = (portId: string) => {
    if (c.rules.length <= 1) return;
    if (routeContext?.onDeleteRule) {
      routeContext.onDeleteRule(portId);
      return;
    }
    const nextRules = c.rules.filter((r) => r.port_id !== portId);
    onChange({ ...c, rules: nextRules });
    if (activePortId === portId && nextRules[0]) {
      focusPort(nextRules[0].port_id);
    }
  };

  const commitInlineRename = (portId: string, draft: string) => {
    const res = renameRouteRule(c, portId, draft);
    if (!res.ok) {
      setInlineRename({ portId, draft, error: res.error });
      return;
    }
    setInlineRename(null);
    onChange(res.config);
  };

  if (!activeRule) {
    return <Empty>尚无分流规则</Empty>;
  }

  return (
    <>
      <Section
        title="分流规则"
        aside={`${c.rules.length} 路`}
      >
        {c.rules.length >= 2 && (
          <Field
            label="匹配模式"
            tip={ROUTE_MODES.map((mode) => `${mode.label}：${mode.description}`).join(" ")}
          >
            <Segmented<"exclusive" | "independent">
              label="匹配模式"
              value={c.match_mode}
              options={ROUTE_MODES.map(({ value, label }) => [value, label])}
              onChange={(match_mode) => onChange({ ...c, match_mode })}
            />
          </Field>
        )}
        <div className="flex flex-col gap-1.5">
          {c.rules.map((rule, idx) => {
            const isFocused =
              activePortId === rule.port_id || (resolvedIdx < 0 && idx === 0 && activePortId !== ROUTE_OTHER_PORT_ID);
            const connCount = outgoingCounts?.get(rule.port_id) ?? 0;
            const summaryText = ruleSummary(rule, formulas);
            const isRenaming = inlineRename?.portId === rule.port_id;
            const ruleWarnings = diagnosticsByPort.get(rule.port_id) ?? [];
            return (
              <div
                key={rule.port_id}
                ref={(el) => {
                  if (el) ruleRefs.current.set(rule.port_id, el);
                  else ruleRefs.current.delete(rule.port_id);
                }}
                data-panel-rule={rule.port_id}
                data-rule-focused={isFocused ? "true" : "false"}
                onDragOver={(e) => {
                  if (draggingIdxRef.current === null) return;
                  e.preventDefault();
                  if (dropIdx !== idx) setDropIdx(idx);
                }}
                onDrop={(e) => {
                  if (draggingIdxRef.current === null) return;
                  e.preventDefault();
                  const from = draggingIdxRef.current;
                  draggingIdxRef.current = null;
                  setDropIdx(null);
                  handleReorder(from, idx);
                }}
                className={cn(
                  "overflow-hidden rounded-lg transition-colors",
                  isFocused
                    ? "bg-inset/80 ring-1 ring-primary/45"
                    : "bg-inset/45 hover:bg-inset/75",
                  dropIdx === idx && "ring-2 ring-primary",
                )}
              >
                <div className="flex items-start gap-1.5 px-2 py-1.5">
                  <Tip content="拖动调整规则顺序">
                    <span
                      role="img"
                      draggable
                      aria-label={`拖动调整规则「${rule.name}」顺序`}
                      onDragStart={(e) => {
                        draggingIdxRef.current = idx;
                        e.dataTransfer?.setData("text/plain", rule.port_id);
                      }}
                      onDragEnd={() => {
                        draggingIdxRef.current = null;
                        setDropIdx(null);
                      }}
                      className="mt-0.5 grid size-5 flex-none cursor-grab place-items-center rounded text-faint hover:bg-accent hover:text-foreground active:cursor-grabbing"
                    >
                      <GripVertical className="size-3.5" />
                    </span>
                  </Tip>
                  <span className="mt-0.5 inline-flex size-4 flex-none items-center justify-center rounded bg-card font-mono text-[10px] font-semibold text-muted-foreground shadow-control tabular-nums">
                    {idx + 1}
                  </span>
                  {isRenaming ? (
                    <input
                      type="text"
                      autoFocus
                      aria-label={`重命名规则 ${rule.name}`}
                      value={inlineRename.draft}
                      onChange={(e) =>
                        setInlineRename({ portId: rule.port_id, draft: e.target.value })
                      }
                      onBlur={() => commitInlineRename(rule.port_id, inlineRename.draft)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          commitInlineRename(rule.port_id, inlineRename.draft);
                        } else if (e.key === "Escape") {
                          e.preventDefault();
                          setInlineRename(null);
                        }
                      }}
                      className="h-6 min-w-0 flex-1 rounded border border-primary bg-card px-1.5 text-xs font-medium text-foreground outline-none"
                    />
                  ) : (
                    <Tip content={`${rule.name}（双击自定义名称）`}>
                      <button
                        type="button"
                        onClick={() => focusPort(rule.port_id)}
                        onDoubleClick={(e) => {
                          e.stopPropagation();
                          setInlineRename({ portId: rule.port_id, draft: rule.name });
                        }}
                        className="min-w-0 flex-1 text-left"
                      >
                        <span className="block truncate text-xs font-medium text-foreground">
                          {rule.name}
                        </span>
                        <span className="mt-0.5 block truncate font-mono text-[10.5px] text-muted-foreground">
                          {summaryText}
                        </span>
                      </button>
                    </Tip>
                  )}
                  <div className="flex flex-none items-center gap-0.5">
                    {ruleWarnings.length > 0 && (
                      <Badge tone="warn" className="mr-0.5 h-4 flex-none px-1 text-[10px]">
                        {diagnosticBadgeLabel(ruleWarnings[0]!.kind)}
                      </Badge>
                    )}
                    {connCount > 0 && (
                      <Badge className="mr-0.5 h-4 flex-none px-1 text-[10px]">已连 {connCount}</Badge>
                    )}
                    {rule.custom_name && (
                      <Tip content="恢复随条件自动命名">
                        <button
                          type="button"
                          aria-label={`恢复自动命名 ${rule.name}`}
                          onClick={() => {
                            const nextRules = syncRuleAutoName(
                              c.rules.map((r, i) => (i === idx ? { ...r, custom_name: false } : r)),
                              idx,
                              formulas,
                            );
                            onChange({ ...c, rules: nextRules });
                          }}
                          className="grid size-6 place-items-center rounded text-faint hover:bg-accent hover:text-foreground"
                        >
                          <RotateCcw className="size-3" />
                        </button>
                      </Tip>
                    )}
                    {c.rules.length > 1 && (
                      <>
                        <button
                          type="button"
                          aria-label={`上移规则 ${rule.name}`}
                          disabled={idx === 0}
                          onClick={() => handleReorder(idx, idx - 1)}
                          className="grid size-6 place-items-center rounded text-faint hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-30"
                        >
                          <ArrowUp className="size-3" />
                        </button>
                        <button
                          type="button"
                          aria-label={`下移规则 ${rule.name}`}
                          disabled={idx === c.rules.length - 1}
                          onClick={() => handleReorder(idx, idx + 1)}
                          className="grid size-6 place-items-center rounded text-faint hover:bg-accent hover:text-foreground disabled:pointer-events-none disabled:opacity-30"
                        >
                          <ArrowDown className="size-3" />
                        </button>
                      </>
                    )}
                    <Tip content="复制规则与参数到下一行（不复制连线）">
                      <button
                        type="button"
                        aria-label={`复制规则 ${rule.name}`}
                        onClick={() => handleDuplicateRule(idx)}
                        className="grid size-6 place-items-center rounded text-faint hover:bg-accent hover:text-foreground"
                      >
                        <Copy className="size-3" />
                      </button>
                    </Tip>
                    <Tip content={c.rules.length <= 1 ? "至少保留一条普通规则" : "删除规则"}>
                      <button
                        type="button"
                        aria-label={`删除规则 ${rule.name}`}
                        disabled={c.rules.length <= 1}
                        onClick={() => handleDeleteRule(rule.port_id)}
                        className="grid size-6 place-items-center rounded text-faint hover:bg-accent hover:text-fail-fg disabled:pointer-events-none disabled:opacity-30"
                      >
                        <Trash2 className="size-3" />
                      </button>
                    </Tip>
                  </div>
                </div>
                {isRenaming && inlineRename.error && (
                  <p className="border-t border-fail-border bg-fail-surface/60 px-2.5 py-1 text-2xs text-fail-fg">
                    {inlineRename.error}
                  </p>
                )}
                {ruleWarnings.length > 0 && (
                  <div className="space-y-1 border-t border-warn-border/60 bg-warn-surface/60 px-2.5 py-1.5">
                    {ruleWarnings.map((d, wi) => (
                      <p
                        key={`${d.kind}-${wi}`}
                        role="status"
                        data-rule-warning={d.kind}
                        className="flex items-start gap-1.5 text-2xs leading-snug text-warn-fg"
                      >
                        <AlertTriangle aria-hidden className="mt-0.5 size-3 flex-none" />
                        <span>{d.message}</span>
                      </p>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
        <Button
          type="button"
          size="sm"
          variant="ghost"
          onClick={handleAddRule}
          className="h-7 w-full rounded-lg border border-dashed border-border bg-transparent text-2xs text-muted-foreground hover:border-input hover:bg-inset/70 hover:text-foreground"
        >
          <Plus className="size-3.5" />
          添加分流规则
        </Button>
      </Section>

      <div className="flex flex-col gap-2.5 border-t border-border-soft pt-3.5">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-semibold tracking-[-0.01em] text-foreground">规则条件</span>
          {c.rules.length >= 2 && (
            <span className="max-w-[65%] truncate font-mono text-2xs text-muted-foreground tabular-nums">
              #{activeIdx + 1} · {activeRule.name}
            </span>
          )}
        </div>
        <ConditionGroupEditor
          key={activeRule.port_id}
          group={activeRule.condition}
          onChange={(condition) => updateRule(activeIdx, { ...activeRule, condition }, true)}
          formulas={formulas}
          editorContext={editorContext}
          actionsStickyAtPanelBottom={false}
        />
      </div>

      {(() => {
        const activeUnits = units.filter((u) => !u.archived);
        const activeConfSummary = confirmationSummary(activeRule);
        const anyConfSummary =
          activeConfSummary || (c.rules.some((r) => confirmationSummary(r)) ? "含频控" : "");
        const nonDefaultRouteMore: string[] = [];
        if (anyConfSummary) nonDefaultRouteMore.push(anyConfSummary);
        if ((c.unit_ids?.length ?? 0) > 0) nonDefaultRouteMore.push(`按单元 ${c.unit_ids!.length} 个`);
        if (Boolean(c.show_other) || otherCount > 0) nonDefaultRouteMore.push("显示「其他」");
        if (Boolean(c.show_incomputable) || incomputableConnected) nonDefaultRouteMore.push("显示「不可计算」");
        return (
          <CollapsibleSection
            title="更多设置"
            summary={nonDefaultRouteMore.length ? nonDefaultRouteMore.join(" · ") : "默认"}
            open={advancedOpen}
            onOpenChange={setAdvancedOpen}
          >
            <div className="flex flex-col gap-2.5">
              {c.rules.length >= 2 && (
                <div className="flex items-center justify-between gap-2 text-2xs text-muted-foreground">
                  <span className="font-medium text-foreground">当前规则频控</span>
                  <span className="truncate font-mono text-faint">{activeRule.name}</span>
                </div>
              )}
              <Field
                label="满足确认"
                tip="用于盘中轮询防抖。日频定时运行保持「立即」即可。"
              >
                <Segmented<ConfirmationRule["mode"]>
                  label="确认方式"
                  value={activeRule.confirmation?.mode ?? "immediate"}
                  options={[
                    ["immediate", "立即"],
                    ["consecutive_count", "连续次数"],
                    ["duration_seconds", "持续秒数"],
                  ]}
                  onChange={(mode) => {
                    const prev = activeRule.confirmation ?? defaultConfirmation();
                    updateRule(activeIdx, {
                      ...activeRule,
                      confirmation: {
                        mode,
                        count:
                          mode === "consecutive_count"
                            ? prev.mode === "consecutive_count"
                              ? Math.max(1, prev.count)
                              : prev.count > 1
                                ? prev.count
                                : 3
                            : 1,
                        seconds: mode === "duration_seconds" ? Math.max(1, prev.seconds || 30) : 0,
                      },
                    });
                  }}
                />
              </Field>
              {activeRule.confirmation?.mode === "consecutive_count" && (
                <Field label="连续满足次数">
                  <NumberInput
                    aria-label="连续满足次数"
                    integer
                    value={activeRule.confirmation.count}
                    onChange={(count) =>
                      updateRule(activeIdx, {
                        ...activeRule,
                        confirmation: { ...activeRule.confirmation!, count: Math.max(1, Math.trunc(count)) },
                      })
                    }
                  />
                </Field>
              )}
              {activeRule.confirmation?.mode === "duration_seconds" && (
                <Field label="持续满足秒数">
                  <NumberInput
                    aria-label="持续满足秒数"
                    integer
                    value={activeRule.confirmation.seconds}
                    onChange={(seconds) =>
                      updateRule(activeIdx, {
                        ...activeRule,
                        confirmation: { ...activeRule.confirmation!, seconds: Math.max(1, Math.trunc(seconds)) },
                      })
                    }
                  />
                </Field>
              )}
              <Field
                label="当日通过频次"
                tip="控制同一股票在同交易日内多次命中时的放行方式。转满足时仅在从不满足变为满足的那一轮通过。"
              >
                <Segmented<PassMode>
                  label="放行方式"
                  value={activeRule.pass_mode ?? "every_match"}
                  options={[
                    ["every_match", "每次"],
                    ["first_match", "当日仅首次"],
                    ["rising_edge", "转满足时"],
                  ]}
                  onChange={(pass_mode) => updateRule(activeIdx, { ...activeRule, pass_mode })}
                />
              </Field>
            </div>

            {activeUnits.length > 0 && (
              <div className="border-t border-border-soft pt-3">
                <Field
                  label="按交易单元判断"
                  aside={(c.unit_ids?.length ?? 0) > 0 ? `已选 ${c.unit_ids!.length} 个` : "不限"}
                  tip="对普通股票名单按所选单元的持仓或空仓分别判断，仅把通过的单元交给下游。"
                >
                  <CheckboxGroup
                    value={c.unit_ids ?? []}
                    onValueChange={(next) => onChange({ ...c, unit_ids: next })}
                    className="grid gap-1.5 pt-0.5"
                  >
                    {activeUnits.map((u) => (
                      <Label key={u.unit_id} className="flex cursor-pointer items-center gap-2 text-xs font-normal">
                        <Checkbox value={u.unit_id} />
                        <span>{u.config.name}</span>
                      </Label>
                    ))}
                  </CheckboxGroup>
                </Field>
              </div>
            )}

            <div className="flex flex-col gap-2 border-t border-border-soft pt-3">
              <div className="flex items-center gap-1 text-2xs font-medium text-muted-foreground">
                <span>画布出口</span>
                <HelpTip
                  label="画布出口说明"
                  content="仅控制画布是否展示出口连线点，不影响分流判定。已连接的出口需先断开连线才能隐藏。"
                />
              </div>
              <div className="divide-y divide-border-soft/80 overflow-hidden rounded-lg bg-inset/65">
                <div
                  ref={specialOtherRef}
                  data-panel-special-port={ROUTE_OTHER_PORT_ID}
                  className={cn(
                    "flex items-center justify-between gap-2 px-2.5 py-2 transition-shadow",
                    activePortId === ROUTE_OTHER_PORT_ID && "ring-1 ring-inset ring-primary/40",
                  )}
                >
                  <span className="inline-flex min-w-0 items-center gap-1 text-xs font-medium text-foreground">
                    <span className="truncate">显示「其他」出口</span>
                    <HelpTip
                      label="其他出口说明"
                      content={
                        otherCount > 0
                          ? "已连接下游，断开连线后才可隐藏。仅接收全部普通规则明确不满足的成员。"
                          : "接收全部普通规则明确不满足的成员。未命中且存在不可计算规则时归属仍未知。"
                      }
                    />
                    {otherCount > 0 && (
                      <Badge className="h-4 flex-none px-1 text-[10px]">已连 {otherCount}</Badge>
                    )}
                  </span>
                  <Switch
                    aria-label="在画布显示「其他」出口"
                    checked={Boolean(c.show_other) || otherCount > 0}
                    disabled={otherCount > 0}
                    onCheckedChange={(checked) => {
                      if (!checked && otherCount > 0) return;
                      onChange({ ...c, show_other: checked });
                    }}
                  />
                </div>
                <div
                  data-panel-special-port={ROUTE_INCOMPUTABLE_PORT_ID}
                  className={cn(
                    "flex items-center justify-between gap-2 px-2.5 py-2 transition-shadow",
                    activePortId === ROUTE_INCOMPUTABLE_PORT_ID && "ring-1 ring-inset ring-primary/40",
                  )}
                >
                  <span className="inline-flex min-w-0 items-center gap-1 text-xs font-medium text-foreground">
                    <span className="truncate">显示「不可计算」出口</span>
                    <HelpTip
                      label="不可计算出口说明"
                      content={
                        incomputableConnected
                          ? "已连接下游，断开连线后才可隐藏。须经独立替代判断得出明确结果才可交易。"
                          : "接收至少一路规则缺数据无法判定的成员。展开后可接入替代判断。"
                      }
                    />
                    {incomputableConnected && (
                      <Badge className="h-4 flex-none px-1 text-[10px]">已连接</Badge>
                    )}
                  </span>
                  <Switch
                    aria-label="展开不可计算出口"
                    checked={Boolean(c.show_incomputable || incomputableConnected)}
                    disabled={incomputableConnected}
                    onCheckedChange={(checked) => {
                      if (!checked && incomputableConnected) return;
                      onChange({ ...c, show_incomputable: checked });
                    }}
                  />
                </div>
              </div>
            </div>
          </CollapsibleSection>
        );
      })()}
      <Dialog open={!!pendingModeAction} onOpenChange={(open) => !open && setPendingModeAction(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>选择匹配模式</DialogTitle>
            <DialogDescription>添加第二路普通规则前请选择匹配方式，之后可随时切换且保留规则与连线。</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            {ROUTE_MODES.map(({ value, label, description }) => (
              <button
                key={value}
                type="button"
                aria-label={label}
                aria-describedby={`route-mode-choice-${value}`}
                className="grid cursor-pointer gap-1 rounded-lg border p-3 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => confirmSecondRuleMode(value)}
              >
                <span className="text-sm font-medium">{label}</span>
                <span id={`route-mode-choice-${value}`} className="text-xs text-muted-foreground">
                  {description}
                </span>
              </button>
            ))}
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
}

function RouteInspector({
  config: c,
  onChange,
  catalog,
  connectedOutputPorts,
  routeContext,
  editorContext,
}: NodeInspectorProps<"route">) {
  return (
    <RouteForm
      c={c}
      onChange={onChange}
      formulas={catalog.formulas}
      units={catalog.units}
      incomputableConnected={
        (routeContext?.outgoingCountByPort?.get(ROUTE_INCOMPUTABLE_PORT_ID) ?? 0) > 0 ||
        (connectedOutputPorts?.has(ROUTE_INCOMPUTABLE_PORT_ID) ?? false)
      }
      routeContext={routeContext}
      editorContext={editorContext}
    />
  );
}

export const routeDescriptor: NodeDescriptor<"route"> = {
  kind: "route",
  visual: {
    icon: GitFork,
    tone: "bg-node-route-bg text-node-route-fg ring-node-route-ring",
  },
  summary(c) {
    const base =
      c.rules.length === 1
        ? (() => {
            const rule = c.rules[0]!;
            const { leaves, nested } = countConditionLeaves(rule.condition);
            return `${leaves} 个条件${nested ? "（含子组）" : ""} · ${rule.condition.combine === "all" ? "全部满足" : "任一满足"}`;
          })()
        : `${c.match_mode === "independent" ? "独立匹配" : "互斥匹配"} · ${c.rules.length} 路`;
    const extras: string[] = [];
    if ((c.unit_ids?.length ?? 0) > 0) {
      extras.push(`分单元(${c.unit_ids.length})`);
    }
    if (c.rules.length === 1) {
      const confText = confirmationSummary(c.rules[0]!);
      if (confText) extras.push(confText);
      if (c.show_other) extras.push("显其他");
    } else {
      if (c.rules.some((r) => confirmationSummary(r))) extras.push("含频控");
      if (!c.show_other) extras.push("隐其他");
    }
    if (c.show_incomputable) extras.push("显不可计算");
    return extras.length ? `${base} · ${extras.join(" · ")}` : base;
  },
  summaryLines(c, catalog) {
    return { primary: routeDescriptor.summary(c, catalog) };
  },
  Inspector: RouteInspector,
};
