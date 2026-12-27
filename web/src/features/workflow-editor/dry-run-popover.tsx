import { ChevronDown, Play, RotateCcw } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import {
  api,
  type DryRunEventSample,
  type EventSamplesQuery,
  type Unit,
} from "@/shared/api/resources";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { Input } from "@/shared/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/popover";
import { Tip } from "@/shared/ui/tooltip";
import type { DraftNode, Graph } from "@/features/workflow-editor/lib/graph";

import { isEventTrigger, type ManualSampleDraft } from "./dry-run-panel";
import { Select } from "./inspector-primitives";

function displayNodeName(node: DraftNode | undefined, fallbackId: string): string {
  if (!node) return fallbackId;
  if (node.name && node.name.trim()) return node.name.trim();
  if (node.config.kind === "trigger" && node.config.name.trim()) return node.config.name.trim();
  return node.node_id;
}

export interface DryRunControlProps {
  workflowId: string;
  graph: Graph;
  hasUnsavedChanges: boolean;
  selectedEntryId: string;
  onSelectEntryId: (entryId: string) => void;
  selectedSampleId: string;
  onSelectSampleId: (sampleId: string) => void;
  realSamples: DryRunEventSample[];
  onSamplesLoaded: (samples: DryRunEventSample[]) => void;
  manualDraft: ManualSampleDraft;
  onChangeManualDraft: (next: ManualSampleDraft) => void;
  units: Unit[];
  pending: boolean;
  resetting: boolean;
  hasActiveSession?: boolean;
  onRun: () => void;
  onReset: () => void;
}

/**
 * 顶栏紧凑试运行分体按钮：平时不占纵向画布高度，一键执行试运行；
 * 点击右侧下拉可切换入口、选择/手填事件样本或重置试运行会话。
 */
export function DryRunControl({
  workflowId,
  graph,
  hasUnsavedChanges,
  selectedEntryId,
  onSelectEntryId,
  selectedSampleId,
  onSelectSampleId,
  realSamples,
  onSamplesLoaded,
  manualDraft,
  onChangeManualDraft,
  units,
  pending,
  resetting,
  hasActiveSession = false,
  onRun,
  onReset,
}: DryRunControlProps) {
  const [open, setOpen] = useState(false);

  const triggerNodes = useMemo(
    () => graph.nodes.filter((n) => n.config.kind === "trigger"),
    [graph.nodes],
  );
  const selectedEntryNode = useMemo(
    () => triggerNodes.find((n) => n.node_id === selectedEntryId),
    [triggerNodes, selectedEntryId],
  );
  const eventEntry = isEventTrigger(selectedEntryNode);
  const schedKey =
    selectedEntryNode && selectedEntryNode.config.kind === "trigger"
      ? JSON.stringify(selectedEntryNode.config.schedule)
      : "";

  useEffect(() => {
    if (!selectedEntryNode || selectedEntryNode.config.kind !== "trigger") return;
    const sched = selectedEntryNode.config.schedule;
    if (sched.mode !== "watchlist_event" && sched.mode !== "order_event") return;

    const controller = new AbortController();
    const query: EventSamplesQuery =
      sched.mode === "watchlist_event"
        ? { event_type: "watchlist_event", watchlist_id: sched.watchlist_id, change: sched.change }
        : {
            event_type: "order_event",
            event_kind: sched.event_kind,
            scope: sched.scope,
            side: sched.side ?? undefined,
            unit_ids: sched.unit_ids,
            node_ids: sched.node_ids,
          };

    api
      .listEventSamples(workflowId, selectedEntryNode.node_id, query, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        onSamplesLoaded(res.samples);
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        onSamplesLoaded([]);
      });
    return () => controller.abort();
  }, [workflowId, selectedEntryNode?.node_id, schedKey]);

  const effectiveManual = eventEntry && (selectedSampleId === "manual" || realSamples.length === 0);
  const entryOptions: [string, string][] = [
    ...triggerNodes.map((n): [string, string] => [n.node_id, `入口：${displayNodeName(n, n.node_id)}`]),
    ...(triggerNodes.length > 0 ? ([["all", "全部入口预览"]] as [string, string][]) : []),
  ];
  const sampleOptions: [string, string][] = [
    ...realSamples.map((s): [string, string] => [s.sample_id, s.label || s.sample_id]),
    ["manual", "手动填写样本"],
  ];
  const unitOptions: [string, string][] = units.map((u) => [u.unit_id, u.config.name]);

  return (
    <div className="inline-flex items-center">
      <Tip
        content={
          triggerNodes.length === 0
            ? "请先添加至少一个触发入口"
            : `基于当前${hasUnsavedChanges ? "草稿" : "正式修订"}试运行（交易仅预览，不实际下单）`
        }
      >
        <Button
          size="sm"
          variant="secondary"
          disabled={triggerNodes.length === 0}
          pending={pending}
          pendingText="试运行中…"
          onClick={onRun}
          className="rounded-r-none border-r-0"
        >
          {!pending && <Play className="size-3.5" />}
          试运行
        </Button>
      </Tip>

      <Popover open={open} onOpenChange={setOpen}>
        <Tip content="试运行入口、事件样本与会话重置">
          <PopoverTrigger
            render={
              <Button
                size="sm"
                variant="secondary"
                aria-label="试运行设置"
                className="relative w-7 rounded-l-none px-0"
              >
                <ChevronDown className="size-3.5 text-muted-foreground" />
                {hasActiveSession && (
                  <i
                    aria-hidden
                    className="absolute top-1.5 right-1.5 size-1.5 rounded-full bg-info"
                  />
                )}
              </Button>
            }
          />
        </Tip>
        <PopoverContent align="end" className="w-[348px] p-3.5">
          <div className="flex items-center justify-between gap-2 pb-2.5">
            <span className="text-xs font-semibold text-foreground">试运行设置</span>
            <div className="flex items-center gap-1">
              {hasActiveSession && <Badge tone="live">连续会话</Badge>}
              <Badge tone={hasUnsavedChanges ? "draft" : "mute"}>
                {hasUnsavedChanges ? "基于当前草稿" : "基于正式修订"}
              </Badge>
            </div>
          </div>

          <div className="flex flex-col gap-3 text-xs">
            <div className="flex flex-col gap-1.5">
              <label className="text-2xs font-medium text-muted-foreground">试运行入口</label>
              <Select
                size="sm"
                ariaLabel="试运行入口"
                value={selectedEntryId}
                placeholder="选择试运行入口"
                disabled={entryOptions.length === 0}
                options={entryOptions}
                onChange={onSelectEntryId}
              />
            </div>

            {eventEntry && (
              <div className="flex flex-col gap-2 border-t border-border-soft pt-2.5">
                <div className="flex items-center justify-between">
                  <span className="text-2xs font-medium text-muted-foreground">事件触发样本</span>
                  {effectiveManual && <Badge tone="warn">手动样本</Badge>}
                </div>
                <Select
                  size="sm"
                  ariaLabel="事件样本"
                  value={effectiveManual ? "manual" : selectedSampleId}
                  options={sampleOptions}
                  onChange={onSelectSampleId}
                />

                {effectiveManual && (
                  <div className="grid grid-cols-2 gap-2 pt-0.5">
                    <div className="flex flex-col gap-1">
                      <span className="text-[11px] text-faint">市场</span>
                      <Select<"SH" | "SZ">
                        size="sm"
                        ariaLabel="样本市场"
                        value={manualDraft.market}
                        options={[
                          ["SH", "SH"],
                          ["SZ", "SZ"],
                        ]}
                        onChange={(market) => onChangeManualDraft({ ...manualDraft, market })}
                      />
                    </div>
                    <div className="flex flex-col gap-1">
                      <span className="text-[11px] text-faint">证券代码</span>
                      <Input
                        aria-label="样本证券代码"
                        value={manualDraft.code}
                        onChange={(e) => onChangeManualDraft({ ...manualDraft, code: e.target.value })}
                        placeholder="600519"
                        className="h-7 font-mono text-xs"
                      />
                    </div>
                    {selectedEntryNode?.config.kind === "trigger" &&
                      selectedEntryNode.config.schedule.mode === "order_event" && (
                        <>
                          <div className="flex flex-col gap-1">
                            <span className="text-[11px] text-faint">成交价（元）</span>
                            <Input
                              aria-label="样本成交价"
                              value={manualDraft.fillPrice}
                              onChange={(e) =>
                                onChangeManualDraft({ ...manualDraft, fillPrice: e.target.value })
                              }
                              placeholder="10.00"
                              className="h-7 font-mono text-xs"
                            />
                          </div>
                          <div className="flex flex-col gap-1">
                            <span className="text-[11px] text-faint">股数</span>
                            <Input
                              aria-label="样本股数"
                              value={manualDraft.fillShares}
                              onChange={(e) =>
                                onChangeManualDraft({ ...manualDraft, fillShares: e.target.value })
                              }
                              placeholder="100"
                              className="h-7 font-mono text-xs"
                            />
                          </div>
                          {selectedEntryNode.config.schedule.side == null && (
                            <div className="col-span-2 flex flex-col gap-1">
                              <span className="text-[11px] text-faint">委托方向</span>
                              <Select<"buy" | "sell">
                                size="sm"
                                ariaLabel="样本方向"
                                value={manualDraft.side}
                                options={[
                                  ["buy", "买入"],
                                  ["sell", "卖出"],
                                ]}
                                onChange={(side) => onChangeManualDraft({ ...manualDraft, side })}
                              />
                            </div>
                          )}
                          {units.length > 0 && (
                            <div className="col-span-2 flex flex-col gap-1">
                              <span className="text-[11px] text-faint">交易单元</span>
                              <Select
                                size="sm"
                                ariaLabel="样本单元"
                                value={manualDraft.unitId || units[0]?.unit_id || ""}
                                options={unitOptions}
                                onChange={(unitId) =>
                                  onChangeManualDraft({ ...manualDraft, unitId })
                                }
                              />
                            </div>
                          )}
                        </>
                      )}
                  </div>
                )}
              </div>
            )}

            {hasActiveSession && (
              <p className="border-t border-border-soft pt-2 text-2xs leading-snug text-faint">
                连续试运行会话已保留临时股票池与连续满足计数，点击下方重置可清空。
              </p>
            )}

            <div className="flex items-center justify-between gap-2 border-t border-border-soft pt-2.5">
              <Button
                size="sm"
                variant="ghost"
                pending={resetting}
                pendingText="重置中…"
                onClick={onReset}
              >
                {!resetting && <RotateCcw className="size-3.5" />}
                重置试运行状态
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={triggerNodes.length === 0}
                pending={pending}
                pendingText="运行中…"
                onClick={() => {
                  setOpen(false);
                  onRun();
                }}
              >
                {!pending && <Play className="size-3.5" />}
                立即试运行
              </Button>
            </div>
          </div>
        </PopoverContent>
      </Popover>
    </div>
  );
}
