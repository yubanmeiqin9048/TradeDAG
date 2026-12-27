import {
  AlertTriangle,
  ArrowLeft,
  CircleHelp,
  LayoutGrid,
  Redo2,
  Save,
  ShieldCheck,
  Undo2,
} from "lucide-react";

import type { Problem } from "@/shared/api/client";
import type {
  api,
  CanvasReplayRequest,
  DryRunEventSample,
  EntryImpact,
  Unit,
} from "@/shared/api/resources";
import { EntryImpactPopover } from "@/shared/components/entry-impact";
import { shortId } from "@/shared/lib/format";
import { cn } from "@/shared/lib/utils";
import { Badge } from "@/shared/ui/badge";
import { Button } from "@/shared/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/popover";
import { Tip } from "@/shared/ui/tooltip";

import type { Selection } from "./canvas";
import type { ManualSampleDraft } from "./dry-run-panel";
import { DryRunControl } from "./dry-run-popover";
import type { StudioEditorNav } from "./editor-helpers";
import type { Graph, GraphWarning } from "./lib/graph";
import { ReplayControl } from "./replay-popover";

export function EditorToolbar({
  workflowId,
  workflowName,
  revId,
  graph,
  formalGraph,
  studioNav,
  readOnly,
  hasUnsavedChanges,
  dirty,
  structuralDirty,
  draftState,
  hasServerDraft,
  discardingDraft,
  onDiscardDraft,
  onClose,
  canUndo,
  canRedo,
  onUndo,
  onRedo,
  onAutoLayout,
  issues,
  warnings,
  problem,
  checkedMatchesStructure,
  onRevealIssues,
  onFocusIssue,
  previewImpact,
  savedImpact,
  units,
  dryEntryId,
  onSelectDryEntryId,
  drySampleId,
  onSelectDrySampleId,
  dryRealSamples,
  onDrySamplesLoaded,
  dryManualDraft,
  onChangeDryManualDraft,
  dryRunPending,
  dryResetPending,
  drySessionActive,
  onRunDryRun,
  onResetDryRun,
  replaySessionId,
  replayPending,
  replayCancelling,
  replayClearing,
  replayErrorMessage,
  onStartReplay,
  onCancelReplay,
  onClearReplay,
  checkPending,
  onRunCheck,
  canSave,
  savePending,
  onRunSave,
}: {
  workflowId: string;
  workflowName: string;
  revId: string;
  graph: Graph;
  formalGraph: Graph;
  studioNav?: StudioEditorNav;
  readOnly: boolean;
  hasUnsavedChanges: boolean;
  dirty: boolean;
  structuralDirty: boolean;
  draftState: "idle" | "saving" | "saved";
  hasServerDraft: boolean;
  discardingDraft: boolean;
  onDiscardDraft: () => void;
  onClose: () => void;
  canUndo: boolean;
  canRedo: boolean;
  onUndo: () => void;
  onRedo: () => void;
  onAutoLayout: () => void;
  issues: Problem[];
  warnings: GraphWarning[];
  problem?: Problem;
  checkedMatchesStructure: boolean;
  onRevealIssues: () => void;
  onFocusIssue: (sel: Selection, focusNodeId?: string) => void;
  previewImpact: () => ReturnType<typeof api.revisionImpact>;
  savedImpact?: EntryImpact[];
  units: Unit[];
  dryEntryId: string;
  onSelectDryEntryId: (next: string) => void;
  drySampleId: string;
  onSelectDrySampleId: (next: string) => void;
  dryRealSamples: DryRunEventSample[];
  onDrySamplesLoaded: (samples: DryRunEventSample[]) => void;
  dryManualDraft: ManualSampleDraft;
  onChangeDryManualDraft: (next: ManualSampleDraft) => void;
  dryRunPending: boolean;
  dryResetPending: boolean;
  drySessionActive: boolean;
  onRunDryRun: () => void;
  onResetDryRun: () => void;
  replaySessionId: string | null;
  replayPending: boolean;
  replayCancelling: boolean;
  replayClearing: boolean;
  replayErrorMessage: string | null;
  onStartReplay: (body: CanvasReplayRequest) => Promise<boolean>;
  onCancelReplay: () => void;
  onClearReplay: () => void;
  checkPending: boolean;
  onRunCheck: () => void;
  canSave: boolean;
  savePending: boolean;
  onRunSave: () => void;
}) {
  return (
    <header
      className={cn(
        "flex min-h-[48px] flex-none flex-wrap items-center gap-x-2 gap-y-1.5 border-b border-border bg-card px-3 py-1.5 sm:px-4",
        studioNav && "lg:h-12 lg:flex-nowrap lg:justify-between lg:gap-x-2 lg:py-0",
      )}
    >
      {studioNav?.left ? (
        <div className="flex min-w-0 shrink items-center gap-1.5 overflow-hidden">
          {studioNav.left}
          {!readOnly && hasUnsavedChanges && (
            <>
              <Badge tone="draft" className="shrink-0">
                未发布
              </Badge>
              {draftState === "saving" ? (
                <span className="hidden shrink-0 text-2xs text-faint 2xl:inline">暂存中…</span>
              ) : hasServerDraft ? (
                <span className="hidden shrink-0 text-2xs text-faint 2xl:inline">草稿已暂存</span>
              ) : null}
              <Tip content="放弃当前未发布草稿，恢复为最近正式修订">
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label="放弃草稿"
                  disabled={discardingDraft}
                  onClick={onDiscardDraft}
                  className="h-7 shrink-0 px-1.5 text-2xs text-muted-foreground hover:text-fail-fg 2xl:px-2"
                >
                  <span className="hidden 2xl:inline">放弃草稿</span>
                  <span className="2xl:hidden">放弃</span>
                </Button>
              </Tip>
            </>
          )}
        </div>
      ) : (
        <>
          <Button size="sm" variant="ghost" onClick={onClose} className="-ml-1.5 shrink-0 text-foreground">
            <ArrowLeft />
            返回运行
          </Button>
          <span className="h-4 w-px flex-none bg-border-soft" aria-hidden />
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <span className="max-w-[180px] truncate text-[13px] font-semibold text-foreground">{workflowName}</span>
            <Tip content={`当前底稿修订：${revId}`}>
              <span className="hidden font-mono text-2xs text-faint xl:inline">
                底稿 {shortId(revId, "r-")} · {graph.nodes.length} 节点 · {graph.edges.length} 连线
              </span>
            </Tip>
            {hasUnsavedChanges && (
              <>
                <Badge tone="draft">未保存</Badge>
                {draftState === "saving" ? (
                  <span className="text-2xs text-faint">暂存中…</span>
                ) : hasServerDraft ? (
                  <span className="text-2xs text-faint">草稿已暂存</span>
                ) : null}
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={discardingDraft}
                  onClick={onDiscardDraft}
                  className="h-7 px-2 text-2xs text-muted-foreground hover:text-fail-fg"
                >
                  放弃草稿
                </Button>
              </>
            )}
          </div>
        </>
      )}

      {studioNav?.center && (
        <div className="mx-auto flex shrink-0 items-center lg:mx-1">{studioNav.center}</div>
      )}

      <div
        className={cn(
          "flex shrink-0 flex-wrap items-center gap-1 2xl:gap-1.5",
          studioNav && "lg:flex-nowrap",
          !studioNav?.center && "ml-auto",
        )}
      >
        {!readOnly && (
          <div className="flex flex-none items-center gap-0.5 border-r border-border-soft pr-1">
            <Tip content="撤销（Ctrl+Z）">
              <Button
                size="icon"
                variant="ghost"
                aria-label="撤销"
                disabled={!canUndo}
                onClick={onUndo}
              >
                <Undo2 />
              </Button>
            </Tip>
            <Tip content="重做（Ctrl+Y）">
              <Button
                size="icon"
                variant="ghost"
                aria-label="重做"
                disabled={!canRedo}
                onClick={onRedo}
              >
                <Redo2 />
              </Button>
            </Tip>
            <Tip content="按拓扑数据流向自动分层对齐节点">
              <Button
                size="sm"
                variant="ghost"
                aria-label="自动排版"
                disabled={graph.nodes.length === 0}
                onClick={onAutoLayout}
                className="size-7 px-0 2xl:w-auto 2xl:px-2.5"
              >
                <LayoutGrid />
                <span className="hidden 2xl:inline">自动排版</span>
              </Button>
            </Tip>
          </div>
        )}

        {issues.length > 0 ? (
          <button
            type="button"
            onClick={() => {
              onRevealIssues();
              const first = issues.find((i) => i.node_id || i.edge_id);
              if (first?.node_id) {
                onFocusIssue(
                  first.port_id ? { node: first.node_id, portId: first.port_id } : { node: first.node_id },
                  first.node_id,
                );
              } else if (first?.edge_id) {
                onFocusIssue({ edge: first.edge_id });
              }
            }}
            className="inline-flex cursor-pointer"
          >
            <Badge tone="fail">{issues.length} 个问题</Badge>
          </button>
        ) : problem ? (
          <button
            type="button"
            onClick={onRevealIssues}
            className="inline-flex cursor-pointer"
          >
            <Badge tone="fail">后端未通过</Badge>
          </button>
        ) : checkedMatchesStructure ? (
          <span className="hidden px-1 text-2xs text-muted-foreground 2xl:inline">
            校验通过
          </span>
        ) : null}

        {warnings.length > 0 && (
          <Popover>
            <PopoverTrigger className="inline-flex cursor-pointer rounded-md focus-visible:ring-1 focus-visible:ring-ring focus-visible:outline-none">
              <Badge tone="warn">{warnings.length} 项警告</Badge>
            </PopoverTrigger>
            <PopoverContent align="end" className="w-[340px] p-0">
              <div className="border-b border-border-soft bg-inset/60 px-3 py-2 text-xs font-semibold text-foreground">
                规则检查警告（点击定位）
              </div>
              <ul className="max-h-64 divide-y divide-border-soft/80 overflow-y-auto">
                {warnings.map((w, wi) => (
                  <li key={wi}>
                    <button
                      type="button"
                      onClick={() => {
                        onFocusIssue(
                          w.port_id ? { node: w.node_id, portId: w.port_id } : { node: w.node_id },
                          w.node_id,
                        );
                      }}
                      className="flex w-full cursor-pointer items-start gap-2 px-3 py-2 text-left text-2xs transition-colors hover:bg-inset"
                    >
                      <AlertTriangle aria-hidden className="mt-0.5 size-3.5 shrink-0 text-warn" />
                      <span className="min-w-0 flex-1 leading-snug text-body">{w.message}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </PopoverContent>
          </Popover>
        )}

        {!readOnly && (
          <span className={cn("inline-flex", studioNav && "hidden 2xl:inline-flex")}>
            <EntryImpactPopover
              load={structuralDirty && issues.length === 0 ? previewImpact : undefined}
              savedEntries={!dirty ? savedImpact : undefined}
            />
          </span>
        )}

        {studioNav?.rightBefore}

        {!readOnly && (
          <>
            <DryRunControl
              workflowId={workflowId}
              graph={graph}
              hasUnsavedChanges={hasUnsavedChanges}
              selectedEntryId={dryEntryId}
              onSelectEntryId={onSelectDryEntryId}
              selectedSampleId={drySampleId}
              onSelectSampleId={onSelectDrySampleId}
              realSamples={dryRealSamples}
              onSamplesLoaded={onDrySamplesLoaded}
              manualDraft={dryManualDraft}
              onChangeManualDraft={onChangeDryManualDraft}
              units={units}
              pending={dryRunPending}
              resetting={dryResetPending}
              hasActiveSession={drySessionActive}
              onRun={onRunDryRun}
              onReset={onResetDryRun}
            />

            <ReplayControl
              workflowId={workflowId}
              revisionId={revId}
              draftGraph={graph}
              savedGraph={formalGraph}
              hasUnsavedChanges={hasUnsavedChanges}
              units={units}
              sessionId={replaySessionId}
              pending={replayPending}
              cancelling={replayCancelling}
              clearing={replayClearing}
              errorMessage={replayErrorMessage}
              onStartReplay={onStartReplay}
              onCancelReplay={onCancelReplay}
              onClearReplay={onClearReplay}
            />

            <Tip content="运行整图后端语义校验">
              <Button
                size="icon"
                variant="ghost"
                aria-label="后端校验"
                pending={checkPending}
                onClick={onRunCheck}
              >
                <ShieldCheck className="size-4" />
              </Button>
            </Tip>

            <Popover>
              <Tip content="编排指南与快捷键">
                <PopoverTrigger
                  render={
                    <Button size="icon" variant="ghost" aria-label="编排指南">
                      <CircleHelp />
                    </Button>
                  }
                />
              </Tip>
              <PopoverContent align="end" className="w-80 p-4">
                <h3 className="text-xs font-semibold">快捷编排与调试</h3>
                <p className="mt-1 text-xs leading-relaxed text-faint">
                  编辑自动暂存为草稿，不影响线上运行；点击「发布新修订」后才对后续正式轮次生效。
                </p>
                <ul className="mt-3 flex flex-col gap-1.5 text-2xs text-body">
                  <li>• 按 <kbd className="rounded border bg-inset px-1 font-mono">/</kbd> 或双击画布空白处快捷搜索添加节点</li>
                  <li>• <strong>双击任意节点</strong>打开三栏调试视窗（输入 | 配置 | 输出）</li>
                  <li>• 从输出端口拖到空白处可就地新建并连接下游节点；拖动已有连线端点可换绑端口</li>
                  <li>• 悬停连线中点可插入节点或删除连线；<kbd className="rounded border bg-inset px-1 font-mono">Ctrl+S</kbd> 发布新修订</li>
                </ul>
              </PopoverContent>
            </Popover>

            <Tip content="发布为正式新修订（Ctrl+S）">
              <Button
                size="sm"
                variant="primary"
                aria-label={studioNav ? "发布新修订" : "保存为新修订"}
                disabled={!canSave}
                pending={savePending}
                pendingText="发布中…"
                onClick={onRunSave}
              >
                {!savePending && <Save />}
                {studioNav ? (
                  <>
                    <span className="hidden xl:inline">发布新修订</span>
                    <span className="xl:hidden">发布</span>
                  </>
                ) : (
                  "保存为新修订"
                )}
              </Button>
            </Tip>
          </>
        )}

        {studioNav?.rightAfter}
      </div>
    </header>
  );
}
