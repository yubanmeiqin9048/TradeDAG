/**
 * 工作流：窄侧栏列表；详情头部集中表达运行控制、提交授权、触发与时限，操作按风险分层；
 * 当前修订按连线拓扑排成横向管线（可进入图编辑器保存为新修订）；
 * 轮次按北京日期分组，默认选中最新一轮，节点结果沿管线顺序展示并可展开成员。
 * 深链：#/workflows/{workflow_id}/runs/{run_id}、#/workflows/{workflow_id}/edit。
 */
import {
  Archive,
  ChevronRight,
  Copy,
  MoreHorizontal,
  Pause,
  Pencil,
  PenLine,
  Play,
  Plus,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";

import type { ApiError } from "@/api/client";
import {
  api,
  type Definition,
  type FormulaSnapshot,
  type GraphNode,
  type Member,
  type NodeResult,
  type Plan,
  type PlanDecision,
  type Run,
  type Strategy,
  type Unit,
  type Workflow,
} from "@/api/workbench";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { beijingTime, shares, shortId } from "@/lib/format";
import type { Comparison, FormulaUse } from "@/lib/graph";
import {
  pricingText,
  RESULT_STATUS,
  RUN_STATUS,
  resultCountText,
  type Tone,
} from "@/lib/labels";
import { cn } from "@/lib/utils";

import { GraphEditor } from "./graph-editor";

const TONE_TEXT: Record<Tone, string> = {
  live: "text-info",
  ok: "text-ok-fg",
  warn: "text-warn-fg",
  fail: "text-fail-fg",
  mute: "text-muted-foreground",
};

function parseHash(): { workflow?: string; run?: string; edit: boolean } {
  const [, wf, kind, run] = window.location.hash
    .replace(/^#\/?/, "")
    .split("/");
  return {
    workflow: wf || undefined,
    run: kind === "runs" ? run : undefined,
    edit: !!wf && kind === "edit",
  };
}

function useDeepLink() {
  const [link, setLink] = useState(parseHash);
  useEffect(() => {
    const on = () => setLink(parseHash());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  return link;
}

function go(workflow?: string, run?: string, edit = false) {
  const tail = edit ? "/edit" : run ? `/runs/${run}` : "";
  window.location.hash = `#/workflows${workflow ? `/${workflow}${tail}` : ""}`;
}

/** 工作流启停状态与提交授权分开表达（PRODUCT 原则 4）。 */
function workflowState(w: Workflow): [string, Tone] {
  if (w.archived) return ["已归档", "mute"];
  return w.paused ? ["已暂停", "warn"] : ["可运行", "ok"];
}

function authState(w: Workflow): [string, Tone] {
  return w.authorized ? ["已授权提交", "ok"] : ["未授权", "mute"];
}

export function WorkflowsPage() {
  const workflows = usePoll((s) => api.workflows({ limit: 200 }, s), []);
  const link = useDeepLink();
  const [creating, setCreating] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const all = workflows.data?.items ?? [];
  const list = all.filter(
    (w) => showArchived || !w.archived || w.workflow_id === link.workflow,
  );
  const archivedCount = all.filter((w) => w.archived).length;
  const current = all.find((w) => w.workflow_id === link.workflow) ?? list[0];

  // 工作流列表放在导航栏上部，最多占 40%，其余高度留给当前工作流的轮次列表。
  const nav = (
      <Card className="flex max-h-[40%] flex-none flex-col overflow-hidden">
        <header className="flex h-11 flex-none items-center gap-2 border-b px-3">
          <h2 className="text-[12.5px] font-semibold">工作流</h2>
          <span className="font-mono text-2xs text-faint">{list.length}</span>
          <Button
            size="sm"
            variant="ghost"
            className="ml-auto"
            onClick={() => setCreating(true)}
            disabled={creating}
          >
            <Plus />
            新建
          </Button>
        </header>
        {creating && (
          <div className="border-b bg-inset/60 px-3 py-3">
            <NameForm
              label="创建"
              action={api.createWorkflow}
              onCancel={() => setCreating(false)}
              onDone={(w) => (
                setCreating(false),
                workflows.refresh(),
                go(w.workflow_id)
              )}
            />
          </div>
        )}
        <ul className="min-h-0 overflow-y-auto">
          {list.map((w) => {
            const on = current?.workflow_id === w.workflow_id;
            const [sched, schedTone] = workflowState(w);
            const [auth, authTone] = authState(w);
            return (
              <li key={w.workflow_id}>
                <button
                  onClick={() => go(w.workflow_id)}
                  aria-current={on || undefined}
                  className={cn(
                    "block w-full border-b border-border-soft px-3 py-2.5 text-left hover:bg-overlay/[.02] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-inset",
                    on && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
                    w.archived && "opacity-60",
                  )}
                >
                  <span className="block truncate text-xs font-semibold">
                    {w.name}
                  </span>
                  <span className="mt-1 flex items-center gap-1.5 text-2xs">
                    <i
                      aria-hidden
                      className={cn(
                        "size-[5px] rounded-full bg-current",
                        TONE_TEXT[schedTone],
                      )}
                    />
                    <span className={TONE_TEXT[schedTone]}>{sched}</span>
                    {!w.archived && (
                      <>
                        <span className="text-faint">·</span>
                        <span className={TONE_TEXT[authTone]}>{auth}</span>
                      </>
                    )}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
        <Status
          poll={workflows}
          empty="尚无工作流 · 点「新建」创建"
          count={list.length}
        />
        {archivedCount > 0 && (
          <label className="flex cursor-pointer items-center gap-2 px-3 py-2.5 text-2xs text-faint hover:text-muted-foreground">
            <input
              type="checkbox"
              className="accent-[var(--primary)]"
              checked={showArchived}
              onChange={(e) => setShowArchived(e.target.checked)}
            />
            显示已归档（{archivedCount}）
          </label>
        )}
      </Card>
  );

  return current ? (
    <WorkflowDetail
      key={current.workflow_id}
      wf={current}
      runId={link.run}
      editing={link.edit}
      onChanged={workflows.refresh}
      nav={nav}
    />
  ) : (
    <Layout aside={nav}>
      <Card className="grid h-64 place-items-center text-xs text-faint">
        {workflows.loading
          ? "读取中…"
          : "尚无工作流 · 在左侧新建后，这里管理修订、触发与轮次"}
      </Card>
    </Layout>
  );
}

/**
 * 页面骨架：左侧导航栏（工作流 → 轮次）固定一屏高、栏内滚动，右侧主区随内容增长。
 * 编辑图时收起导航栏，把宽度让给画布。
 */
function Layout({
  aside,
  editing,
  children,
}: {
  aside: ReactNode;
  editing?: boolean;
  children: ReactNode;
}) {
  return (
    <div
      className={cn(
        "grid items-start gap-4 px-6 py-5",
        editing ? "grid-cols-1" : "grid-cols-[300px_minmax(0,1fr)]",
      )}
    >
      {!editing && (
        // 最多一屏（100px = 顶栏 60px + 上下内边距 40px）；内容少时按内容收缩，多时栏内滚动。
        <aside className="sticky top-5 flex max-h-[calc(100vh-100px)] flex-col gap-4">
          {aside}
        </aside>
      )}
      <div className="flex min-w-0 flex-col gap-4">{children}</div>
    </div>
  );
}

function NameForm({
  label,
  initial = "",
  action,
  onDone,
  onCancel,
}: {
  label: string;
  initial?: string;
  action: (key: string, name: string) => Promise<Workflow>;
  onDone: (w: Workflow) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(initial);
  const save = useCommand(action);
  const valid = name.trim() !== "" && name.trim() !== initial;
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={async (e) => {
        e.preventDefault();
        const w = await save.run(name.trim());
        if (w) onDone(w);
      }}
      onKeyDown={(e) => e.key === "Escape" && onCancel()}
    >
      <Input
        autoFocus
        value={name}
        onChange={(e) => setName(e.target.value)}
        placeholder="名称，如 竞价龙头"
      />
      <ErrorLine error={save.error} />
      <div className="flex justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={onCancel}>
          取消
        </Button>
        <Button
          size="sm"
          type="submit"
          variant="primary"
          disabled={!valid || save.pending}
        >
          {save.pending ? "保存中…" : label}
        </Button>
      </div>
    </form>
  );
}

/** 「更多」菜单：低频或不可逆操作收在这里，点外部或 Esc 关闭。 */
function MoreMenu({
  items,
}: {
  items: {
    label: string;
    icon: ReactNode;
    onSelect: () => void;
    danger?: boolean;
    disabled?: boolean;
  }[];
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) =>
      ref.current && !ref.current.contains(e.target as Node) && setOpen(false);
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => (
      document.removeEventListener("mousedown", close),
      document.removeEventListener("keydown", esc)
    );
  }, [open]);
  return (
    <div ref={ref} className="relative">
      <Button
        size="sm"
        variant="ghost"
        aria-label="更多操作"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <MoreHorizontal />
      </Button>
      {open && (
        <div
          role="menu"
          className="absolute top-full right-0 z-20 mt-1 min-w-36 rounded-md border bg-card py-1 shadow-popover"
        >
          {items.map((it) => (
            <button
              key={it.label}
              role="menuitem"
              disabled={it.disabled}
              onClick={() => (setOpen(false), it.onSelect())}
              className={cn(
                "flex w-full items-center gap-2 px-3 py-1.5 text-left text-xs text-body hover:bg-overlay/[.04] disabled:opacity-45 [&_svg]:size-3.5",
                it.danger && "text-fail-fg",
              )}
            >
              {it.icon}
              {it.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function WorkflowDetail({
  wf,
  runId,
  editing,
  onChanged,
  nav,
}: {
  wf: Workflow;
  runId?: string;
  /** 由深链 #/workflows/{id}/edit 决定，刷新或收藏后仍回到编辑状态。 */
  editing: boolean;
  onChanged: () => void;
  /** 工作流列表，与本工作流的轮次列表一起放进左侧导航栏。 */
  nav: ReactNode;
}) {
  const id = wf.workflow_id;
  const revision = usePoll(
    (s) => api.revision(id, wf.revision_id, s),
    [id, wf.revision_id],
  );
  const nodeTypes = usePoll((s) => api.nodeTypes(s), []);
  const strategies = usePoll((s) => api.strategies({ limit: 100 }, s), []);
  const units = usePoll((s) => api.units({ limit: 200 }, s), []);
  const formulas = usePoll((s) => api.formulas({ limit: 200 }, s), []);
  const runs = usePoll((s) => api.workflowRuns(id, { limit: 50 }, s), [id]);
  const action = useCommand(api.workflowAction);
  const entryAction = useCommand(api.workflowTriggerAction);
  const authorize = useCommand(api.authorizeWorkflow);
  const trigger = useCommand(api.triggerRun);
  const [form, setForm] = useState<"rename" | "copy">();
  const kindName = (kind: string) =>
    nodeTypes.data?.find((t) => t.kind === kind)?.name ?? kind;
  const catalog: NodeCatalog = {
    strategies: strategies.data?.items ?? [],
    units: units.data?.items ?? [],
    formulas: formulas.data?.items ?? [],
  };
  const graph = revision.data?.graph;
  const runList = runs.data?.items ?? [];
  const listedRun = runId
    ? runList.find((run) => run.run_id === runId)
    : undefined;
  // 深链可能指向最近 50 轮之外的轮次，按身份补读一次。
  const linkedRun = usePoll(
    (s) =>
      runId && !runs.loading && !listedRun
        ? api.run(runId, s)
        : Promise.resolve(undefined),
    [runId, runs.loading, listedRun?.run_id],
  );
  const loadedLinkedRun = linkedRun.data?.run_id === runId ? linkedRun.data : undefined;
  // 无深链时默认看最新一轮（列表按开始时间倒序）。
  const currentRun = listedRun ?? loadedLinkedRun ?? (runId ? undefined : runList[0]);
  const usesCurrentRevision = currentRun?.revision_id === wf.revision_id;
  const runRevisionKey = currentRun
    ? `${currentRun.run_id}:${currentRun.revision_id}`
    : "";
  const [activeRunRevisionKey, setActiveRunRevisionKey] = useState("");
  const runRevision = usePoll(
    (s) => {
      if (!currentRun || usesCurrentRevision) return Promise.resolve(undefined);
      setActiveRunRevisionKey(runRevisionKey);
      return api.revision(id, currentRun.revision_id, s);
    },
    [id, wf.revision_id, currentRun?.revision_id, runRevisionKey, usesCurrentRevision],
  );
  const loadedRunRevision =
    runRevision.data?.revision_id === currentRun?.revision_id
      ? runRevision.data
      : undefined;
  const runGraph =
    currentRun && usesCurrentRevision ? graph : loadedRunRevision?.graph;
  const runColumns = runGraph ? layers(runGraph.nodes, runGraph.edges) : [];
  const runOrder = new Map(
    runColumns.flat().map((node, index) => [node.node_id, index]),
  );
  const runGraphError = currentRun
    ? usesCurrentRevision
      ? revision.error
      : activeRunRevisionKey === runRevisionKey
        ? runRevision.error
        : undefined
    : undefined;
  const runTrigger = runGraph?.nodes.find(
    (node) =>
      node.config.kind === "trigger" &&
      node.config.trigger_id === currentRun?.trigger_id,
  );
  const runTriggerName =
    runTrigger?.config.kind === "trigger"
      ? runTrigger.config.name
      : wf.triggers.find((entry) => entry.trigger_id === currentRun?.trigger_id)
          ?.name;
  const [sched, schedTone] = workflowState(wf);
  const [auth, authTone] = authState(wf);

  const act = async (a: "archive" | "restore" | "pause" | "resume") => {
    if (
      a === "archive" &&
      !window.confirm(`归档「${wf.name}」？归档后不能开始新轮次。`)
    )
      return;
    if (await action.run(id, a)) onChanged();
  };

  const toggleAuth = async () => {
    if (
      !wf.authorized &&
      !window.confirm(
        `授权「${wf.name}」提交原单？授权后自动确认的计划会直接提交。`,
      )
    )
      return;
    if (await authorize.run(id, !wf.authorized)) onChanged();
  };

  const toggleEntry = async (triggerId: string, paused: boolean) => {
    if (await entryAction.run(id, triggerId, paused ? "resume" : "pause"))
      onChanged();
  };

  const runEntry = async (triggerId: string) => {
    const run = await trigger.run(id, wf.revision_id, triggerId);
    if (run) {
      runs.refresh();
      go(id, run.run_id);
    }
  };

  // 轮次列表占满导航栏剩余高度，在栏内滚动。
  const runsCard = (
    <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            轮次
            {runs.data && (
              <span className="font-mono text-2xs font-normal text-faint">
                {runs.data.total > runList.length
                  ? `最近 ${runList.length} / ${runs.data.total}`
                  : runList.length}
              </span>
            )}
          </>
        }
        aside={runs.data && `读取于 ${beijingTime(runs.data.refreshed_at)}`}
      />
      <RunList
        runs={runList}
        triggers={wf.triggers}
        currentId={currentRun?.run_id}
        revisionId={wf.revision_id}
        onSelect={(r) => go(id, r)}
      />
      <Status
        poll={runs}
        empty={
          wf.paused || wf.archived
            ? "尚无轮次"
            : "尚无轮次 · 点「立即运行」触发第一轮"
        }
        count={runList.length}
      />
    </Card>
  );

  return (
    <Layout
      editing={editing}
      aside={
        <>
          {nav}
          {runsCard}
        </>
      }
    >
      <Card>
        <div className="flex items-start gap-4 px-[18px] pt-4 pb-3">
          <div className="min-w-0">
            <h2 className="truncate text-lg font-semibold">{wf.name}</h2>
            <p
              className="mt-0.5 font-mono text-2xs text-faint"
              title={`${id}\n修订 ${wf.revision_id}`}
            >
              {shortId(id, "W-")} · 当前修订 {shortId(wf.revision_id, "r-")}
            </p>
          </div>
          <div className="ml-auto flex items-center gap-1.5">
            {wf.archived ? (
              <Button
                size="sm"
                disabled={action.pending}
                onClick={() => act("restore")}
              >
                恢复工作流
              </Button>
            ) : (
              <>
                <Button
                  size="sm"
                  disabled={action.pending}
                  onClick={() => act(wf.paused ? "resume" : "pause")}
                >
                  {wf.paused ? <Play /> : <Pause />}
                  {wf.paused ? "恢复工作流" : "暂停工作流"}
                </Button>
                <Button
                  size="sm"
                  disabled={authorize.pending}
                  onClick={toggleAuth}
                  className={cn(
                    wf.authorized && "border-ok/30 text-ok-fg",
                  )}
                >
                  {wf.authorized ? "撤销提交授权" : "授权提交"}
                </Button>
                <span aria-hidden className="mx-1 h-5 w-px bg-border" />
              </>
            )}
            <MoreMenu
              items={[
                {
                  label: "改名",
                  icon: <PenLine />,
                  onSelect: () => setForm("rename"),
                },
                {
                  label: "复制为新工作流",
                  icon: <Copy />,
                  onSelect: () => setForm("copy"),
                },
                ...(wf.archived
                  ? []
                  : [
                      {
                        label: "归档…",
                        icon: <Archive />,
                        danger: true,
                        disabled: action.pending,
                        onSelect: () => act("archive"),
                      },
                    ]),
              ]}
            />
          </div>
        </div>

        <dl className="grid grid-cols-[auto_auto_minmax(0,1fr)_auto] border-t border-border-soft text-xs [&>div]:flex [&>div]:min-w-0 [&>div]:flex-col [&>div]:gap-0.5 [&>div]:px-[18px] [&>div]:py-2.5 [&>div+div]:border-l [&>div+div]:border-border-soft [&_dt]:text-2xs [&_dt]:text-faint">
          <div>
            <dt>运行控制</dt>
            <dd className={cn("font-medium", TONE_TEXT[schedTone])}>{sched}</dd>
          </div>
          <div>
            <dt>提交授权</dt>
            <dd className={cn("font-medium", TONE_TEXT[authTone])}>{auth}</dd>
          </div>
          <div>
            <dt>入口</dt>
            <dd className="text-body">{wf.triggers.length} 个独立入口</dd>
          </div>
          <div>
            <dt>本轮固定策略</dt>
            <dd className="font-mono text-body tabular-nums">300s · 60s · 60s</dd>
          </div>
        </dl>

        <section className="border-t border-border-soft">
          <div className="flex items-center justify-between px-[18px] pt-3 pb-2">
            <h3 className="text-xs font-semibold">触发入口</h3>
            <span className="text-2xs text-faint">
              本阶段仅手动运行，入口尚未获得提交授权
            </span>
          </div>
          {wf.triggers.length ? (
            <ul className="divide-y divide-border-soft border-t border-border-soft">
              {wf.triggers.map((entry) => {
                const [entryTone, entryClass] = entry.paused
                  ? (["已暂停", "text-warn-fg"] as const)
                  : (["可手动运行", "text-ok-fg"] as const);
                const busy = runList.some(
                  (run) =>
                    run.trigger_id === entry.trigger_id && run.status === "running",
                );
                return (
                  <li
                    key={entry.trigger_id}
                    className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 px-[18px] py-2.5"
                  >
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="truncate text-xs font-medium">
                          {entry.name}
                        </span>
                        <span className={cn("text-2xs", entryClass)}>
                          {entryTone}
                        </span>
                        {busy && <Badge tone="live" dot>有轮次运行中</Badge>}
                      </div>
                      <p
                        className="mt-0.5 truncate font-mono text-2xs text-faint"
                        title={entry.trigger_id}
                      >
                        {shortId(entry.trigger_id, "T-")} · 未授权提交
                      </p>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <Button
                        size="sm"
                        disabled={entryAction.pending || wf.archived}
                        onClick={() => toggleEntry(entry.trigger_id, entry.paused)}
                      >
                        {entry.paused ? <Play /> : <Pause />}
                        {entry.paused ? "恢复入口" : "暂停入口"}
                      </Button>
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={
                          trigger.pending ||
                          entryAction.pending ||
                          wf.paused ||
                          wf.archived ||
                          entry.paused
                        }
                        onClick={() => runEntry(entry.trigger_id)}
                      >
                        <Play />
                        {trigger.pending ? "触发中…" : "立即运行"}
                      </Button>
                    </div>
                  </li>
                );
              })}
            </ul>
          ) : (
            <p className="border-t border-border-soft px-[18px] py-3 text-2xs text-faint">
              当前修订没有触发入口。编辑图并添加入口后才能手动运行。
            </p>
          )}
        </section>

        {form && (
          <div className="max-w-md border-t bg-inset/60 px-[18px] py-3">
            <p className="mb-2 text-2xs text-faint">
              {form === "rename"
                ? "改名不产生新修订"
                : "副本复制当前修订的图（含触发设置），不继承提交授权与轮次历史"}
            </p>
            <NameForm
              key={form}
              label={form === "rename" ? "保存名称" : "创建副本"}
              initial={form === "rename" ? wf.name : `${wf.name} 副本`}
              action={(key, name) =>
                form === "rename"
                  ? api.renameWorkflow(key, id, name)
                  : api.copyWorkflow(key, id, name)
              }
              onCancel={() => setForm(undefined)}
              onDone={(w) => (
                setForm(undefined),
                onChanged(),
                form === "copy" && go(w.workflow_id)
              )}
            />
          </div>
        )}
        {wf.paused && !wf.archived && (
          <p className="border-t border-warn/25 bg-warn/8 px-[18px] py-2 text-2xs text-warn-fg">
            已暂停：不能开始新轮次。点「恢复工作流」后可立即运行。
          </p>
        )}
        {wf.archived && (
          <p className="border-t border-border-soft px-[18px] py-2 text-2xs text-muted-foreground">
            已归档：不能开始新轮次或编辑图。点「恢复工作流」后可继续使用。
          </p>
        )}
        <ErrorLine
          error={
            action.error ??
            authorize.error ??
            entryAction.error ??
            trigger.error
          }
          className="mx-[18px] my-3"
        />
      </Card>

      {editing && !wf.archived && revision.data && nodeTypes.data ? (
        <GraphEditor
          wf={wf}
          revision={revision.data}
          nodeTypes={nodeTypes.data}
          // 保存后留在编辑页，只刷新工作流（列表与概要上的当前修订）。
          onSaved={onChanged}
          onClose={() => go(id)}
        />
      ) : (
        <Card>
          <CardHeader
            title={currentRun ? "原修订图" : "流程"}
            hint={
              currentRun && runGraph
                ? `${runGraph.nodes.length} 个节点 · ${runGraph.edges.length} 条连线 · 轮次 ${shortId(currentRun.run_id, "#")} 的原修订 ${shortId(currentRun.revision_id, "r-")}`
                : currentRun
                  ? "正在读取该轮原修订"
                  : graph
                    ? `${graph.nodes.length} 个节点 · ${graph.edges.length} 条连线 · 按连线顺序排列`
                    : "当前修订的图（只读）"
            }
            aside={
              <Button
                size="sm"
                disabled={wf.archived || !revision.data || !nodeTypes.data}
                onClick={() => go(id, undefined, true)}
              >
                <Pencil />
                编辑图
              </Button>
            }
          />
          {currentRun && runGraphError ? (
            <p
              role="alert"
              className="border-t border-destructive/35 bg-destructive/12 px-[18px] py-3 text-2xs text-fail-fg"
            >
              原修订读取失败：{runGraphError.problem.message}
            </p>
          ) : (
            <>
              {runColumns.length > 0 && (
                <Pipeline
                  columns={runColumns}
                  kindName={kindName}
                  catalog={catalog}
                />
              )}
              {!currentRun || usesCurrentRevision || activeRunRevisionKey === runRevisionKey ? (
                <Status
                  poll={currentRun && !usesCurrentRevision ? runRevision : revision}
                  empty={
                    currentRun
                      ? "该轮原修订没有节点"
                      : "该修订还没有节点 · 点「编辑图」添加"
                  }
                  count={currentRun ? runGraph?.nodes.length : graph?.nodes.length}
                />
              ) : null}
            </>
          )}
        </Card>
      )}

      {editing ? null : currentRun && runGraph ? (
        <RunDetail
          key={currentRun.run_id}
          run={currentRun}
          triggerName={runTriggerName}
          nodes={runGraph.nodes}
          order={runOrder}
          stale={currentRun.revision_id !== wf.revision_id}
          kindName={kindName}
          catalog={catalog}
        />
      ) : (
        <Card className="grid h-40 place-items-center text-xs text-faint">
          {runs.loading ? "读取中…" : "有轮次后，这里按流程顺序显示各节点结果"}
        </Card>
      )}
    </Layout>
  );
}

/**
 * 按连线分层：每个节点的列号是从起点出发的最长路径长度，同列按画布 y 排列。
 * 只用于展示顺序；成环（本地校验会拦下）时环上节点归入第 0 列，不抛错。
 */
function layers(
  nodes: GraphNode[],
  edges: { source_node_id: string; target_node_id: string }[],
): GraphNode[][] {
  const ids = new Set(nodes.map((n) => n.node_id));
  const inputs = new Map<string, string[]>();
  for (const e of edges) {
    if (!ids.has(e.source_node_id) || !ids.has(e.target_node_id)) continue;
    inputs.set(e.target_node_id, [
      ...(inputs.get(e.target_node_id) ?? []),
      e.source_node_id,
    ]);
  }
  const depth = new Map<string, number>();
  const visit = (nid: string, path: Set<string>): number => {
    const known = depth.get(nid);
    if (known !== undefined) return known;
    if (path.has(nid)) return -1;
    path.add(nid);
    const d =
      Math.max(-1, ...(inputs.get(nid) ?? []).map((s) => visit(s, path))) + 1;
    path.delete(nid);
    depth.set(nid, d);
    return d;
  };
  nodes.forEach((n) => visit(n.node_id, new Set()));
  const cols: GraphNode[][] = [];
  for (const n of nodes) (cols[depth.get(n.node_id) ?? 0] ??= []).push(n);
  return cols.filter(Boolean).map((c) => c.sort((a, b) => a.y - b.y));
}

export interface NodeCatalog {
  strategies: Strategy[];
  units: Unit[];
  formulas: Definition[];
}

const OP_SIGN: Record<Comparison["operator"], string> = {
  gt: ">",
  ge: "≥",
  lt: "<",
  le: "≤",
  eq: "=",
  ne: "≠",
  between: "∈",
};

const SET_LABEL = {
  union: "并集",
  intersection: "交集",
  difference: "差集",
} as const;

const SORT_LABEL = {
  single: "单项",
  lexicographic: "逐条件",
  weighted: "加权",
} as const;

function strategyLabel(id: string, catalog: NodeCatalog): string {
  return catalog.strategies.find((s) => s.strategy_id === id)?.name ?? id;
}

function unitLabel(id: string, catalog: NodeCatalog): string {
  return catalog.units.find((u) => u.unit_id === id)?.config.name ?? shortId(id, "U-");
}

function formulaLabel(use: FormulaUse, catalog: NodeCatalog, snaps?: (FormulaSnapshot | undefined)[]): string {
  const sn = snaps?.find((x) => x?.use.formula_id === use.formula_id);
  const def = sn?.definition ?? catalog.formulas.find((f) => f.formula_id === use.formula_id);
  if (!def) return shortId(use.formula_id, "F-");
  const name = def.name.split(" · ").pop() || def.name;
  const args = def.parameters.map((p) => use.parameters[p.name] ?? p.default);
  const output = use.outputs.join("、");
  const out = def.outputs.length > 1 && output ? `.${output}` : "";
  return `${name}${args.length ? `(${args.join(", ")})` : ""}${out}`;
}

function comparisonLabel(c: Comparison): string {
  const rhs = c.operator === "between"
    ? `[${c.threshold}, ${c.upper ?? c.threshold}]`
    : String(c.threshold);
  return `${OP_SIGN[c.operator]} ${rhs}`;
}

function conditionLabel(
  cond: Extract<GraphNode["config"], { kind: "filter" }>["conditions"][number],
  catalog: NodeCatalog,
  snaps?: (FormulaSnapshot | undefined)[],
): string {
  if (cond.kind === "scalar") {
    return `${cond.value === "score" ? "排序得分" : "排序名次"} ${comparisonLabel(cond.comparison)}`;
  }
  const sn = snaps?.find((x) => x?.use.formula_id === cond.use.formula_id);
  const def = sn?.definition ?? catalog.formulas.find((f) => f.formula_id === cond.use.formula_id);
  const baseName = def ? (def.name.split(" · ").pop() || def.name) : shortId(cond.use.formula_id, "F-");
  const args = def ? def.parameters.map((p) => cond.use.parameters[p.name] ?? p.default) : [];
  const head = `${baseName}${args.length ? `(${args.join(", ")})` : ""}`;
  const multi = (def ? def.outputs.length > 1 : cond.use.outputs.length > 1) || cond.use.outputs.length > 1;
  const rules = cond.use.outputs.map((out) =>
    `${multi ? `${out} ` : ""}${comparisonLabel(cond.comparisons[out])}`,
  );
  return `${head} ${rules.join(cond.combine === "all" ? " 且 " : " 或 ")}`;
}

function nodeSummary(n: GraphNode, catalog: NodeCatalog): string {
  const c = n.config;
  switch (c.kind) {
    case "trigger":
      return c.name;
    case "source":
      return `策略 ${strategyLabel(c.strategy_id, catalog)}`;
    case "positions":
      return c.unit_ids.length <= 2
        ? `${c.unit_ids.map((id) => unitLabel(id, catalog)).join("、")} 持仓`
        : `${c.unit_ids.length} 个单元的持仓`;
    case "filter":
      return `${c.conditions.length} 个条件 · ${c.combine === "all" ? "全部满足" : "任一满足"}`;
    case "set":
      return SET_LABEL[c.operation] ?? c.operation;
    case "sort":
      return `${SORT_LABEL[c.method]} · ${c.terms.length} 项`;
    case "take":
      return `取前 ${c.count} 只`;
    case "buy":
      return `买入到 ${unitLabel(c.unit_id, catalog)}`;
    case "sell":
      return "卖出持仓";
  }
}

function sameUse(a: FormulaUse, b: FormulaUse): boolean {
  if (a.formula_id !== b.formula_id) return false;
  if (a.outputs.length !== b.outputs.length || a.outputs.some((o, i) => o !== b.outputs[i])) {
    return false;
  }
  const ak = Object.keys(a.parameters);
  const bk = Object.keys(b.parameters);
  if (ak.length !== bk.length || ak.some((k) => a.parameters[k] !== b.parameters[k])) {
    return false;
  }
  return (
    a.inputs.period === b.inputs.period &&
    a.inputs.adjustment === b.inputs.adjustment &&
    a.inputs.include_in_progress === b.inputs.include_in_progress &&
    a.inputs.window === b.inputs.window
  );
}

function compareValue(c: Comparison, value: number): boolean {
  switch (c.operator) {
    case "eq":
      return value === c.threshold;
    case "ne":
      return value !== c.threshold;
    case "gt":
      return value > c.threshold;
    case "ge":
      return value >= c.threshold;
    case "lt":
      return value < c.threshold;
    case "le":
      return value <= c.threshold;
    case "between":
      return c.upper != null && value >= c.threshold && value <= c.upper;
  }
}

/** 成员展开区顶部的节点配置/选择条件说明条目。 */
function nodeConfigDetails(
  node: GraphNode | undefined,
  nodes: GraphNode[],
  kindName: (k: string) => string,
  catalog: NodeCatalog,
  snaps?: (FormulaSnapshot | undefined)[],
): { heading: string; items: string[] } | null {
  if (!node) return null;
  const c = node.config;
  switch (c.kind) {
    case "trigger":
      return { heading: "触发入口", items: [`名称：${c.name}`, "本阶段仅手动运行"] };
    case "source":
      return { heading: "选股来源", items: [`策略：${strategyLabel(c.strategy_id, catalog)}`] };
    case "positions":
      return {
        heading: "持仓范围",
        items: c.unit_ids.map((id) => unitLabel(id, catalog)),
      };
    case "filter":
      return {
        heading: `筛选条件（${c.combine === "all" ? "全部满足" : "任一满足"}）`,
        items: c.conditions.map(
          (cond, idx) => `${idx + 1}. ${conditionLabel(cond, catalog, snaps)}`,
        ),
      };
    case "set": {
      const items: string[] = [`运算：${SET_LABEL[c.operation]}`];
      if (c.operation === "difference" && c.primary_node_id) {
        const primary = nodes.find((x) => x.node_id === c.primary_node_id);
        items.push(
          `主输入：${primary ? `${kindName(primary.config.kind)}（${nodeSummary(primary, catalog)}）` : shortId(c.primary_node_id, "N-")}`,
        );
      }
      return { heading: "集合规则", items };
    }
    case "sort":
      return {
        heading: `排序规则（${SORT_LABEL[c.method]}）`,
        items: c.terms.map((t, idx) => {
          const dir = t.direction === "descending" ? "↓降序" : "↑升序";
          const weight = c.method === "weighted" ? ` · 权重 ${t.weight}` : t.weight === 0 ? " · 权重 0（未启用）" : "";
          return `${idx + 1}. ${formulaLabel(t.use, catalog, snaps)} ${dir}${weight}`;
        }),
      };
    case "take":
      return { heading: "截取规则", items: [`保留前 ${c.count} 只`] };
    case "buy":
      return {
        heading: "买入规则",
        items: [
          `单元：${unitLabel(c.unit_id, catalog)}`,
          `定价：${pricingText(c.rule.pricing)}`,
          c.rule.confirmation === "auto" ? "自动确认" : "人工确认",
          `优先级 ${c.rule.priority}`,
        ],
      };
    case "sell":
      return {
        heading: "卖出规则",
        items: [
          "沿用原持仓单元",
          `定价：${pricingText(c.rule.pricing)}`,
          c.rule.confirmation === "auto" ? "自动确认" : "人工确认",
          `优先级 ${c.rule.priority}`,
        ],
      };
  }
}

function Pipeline({
  columns,
  kindName,
  catalog,
}: {
  columns: GraphNode[][];
  kindName: (k: string) => string;
  catalog: NodeCatalog;
}) {
  return (
    // 放不下时换行，不再需要左右拖动。
    <ol className="flex flex-wrap items-center gap-x-1 gap-y-3 px-4 py-4">
      {columns.map((col, i) => (
        <li key={i} className="flex flex-none items-center gap-1">
          {i > 0 && (
            <ChevronRight
              aria-hidden
              className="size-4 flex-none text-muted-foreground"
            />
          )}
          <div className="flex flex-col gap-1.5">
            {col.map((n) => (
              <div
                key={n.node_id}
                title={n.node_id}
                className={cn(
                  "w-44 rounded-md border bg-inset px-3 py-2",
                  !n.enabled && "border-dashed opacity-55",
                )}
              >
                <div className="flex items-center gap-1.5">
                  <span className="text-xs font-semibold">
                    {kindName(n.config.kind)}
                  </span>
                  {!n.enabled && <Badge className="ml-auto">已停用</Badge>}
                </div>
                <p className="mt-0.5 truncate text-2xs text-muted-foreground">
                  {nodeSummary(n, catalog)}
                </p>
              </div>
            ))}
          </div>
        </li>
      ))}
    </ol>
  );
}

const DAY = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/** 北京日期分组标题：今天、昨天，其余为 MM-DD。 */
function dayLabel(iso: string, now = Date.now()): string {
  const key = DAY.format(new Date(iso));
  if (key === DAY.format(new Date(now))) return "今天";
  if (key === DAY.format(new Date(now - 86_400_000))) return "昨天";
  return key.slice(5).replace("/", "-");
}

function duration(run: Run): string {
  if (!run.ended_at) return run.status === "running" ? "进行中" : "—";
  const s = Math.round(
    (new Date(run.ended_at).getTime() - new Date(run.started_at).getTime()) /
      1000,
  );
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
}

function RunList({
  runs,
  triggers,
  currentId,
  revisionId,
  onSelect,
}: {
  runs: Run[];
  triggers: Workflow["triggers"];
  currentId?: string;
  revisionId: string;
  onSelect: (runId: string) => void;
}) {
  const groups: { day: string; runs: Run[] }[] = [];
  for (const r of runs) {
    const day = dayLabel(r.started_at);
    const last = groups.at(-1);
    if (last?.day === day) last.runs.push(r);
    else groups.push({ day, runs: [r] });
  }
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      {groups.map((g) => (
        <section key={g.day}>
          <h3 className="sticky top-0 z-10 border-b border-border-soft bg-card px-4 py-1.5 text-2xs font-medium text-faint">
            {g.day}
          </h3>
          <ul>
            {g.runs.map((r) => {
              const [label, tone] = RUN_STATUS[r.status];
              const on = r.run_id === currentId;
              const trigger = triggers.find(
                (entry) => entry.trigger_id === r.trigger_id,
              );
              return (
                <li key={r.run_id}>
                  <button
                    onClick={() => onSelect(r.run_id)}
                    aria-current={on || undefined}
                    className={cn(
                      "grid w-full grid-cols-[64px_52px_minmax(0,1fr)_auto] items-center gap-2 border-b border-border-soft px-4 py-2 text-left hover:bg-overlay/[.02] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-inset",
                      on && "bg-primary/7 shadow-[inset_2px_0_0_var(--primary)]",
                    )}
                  >
                    <span className="font-mono text-xs text-body tabular-nums">
                      {beijingTime(r.started_at)}
                    </span>
                    <span className="font-mono text-2xs text-faint tabular-nums">
                      {duration(r)}
                    </span>
                    <span className="min-w-0" title={r.trigger_id}>
                      <span className="block truncate text-2xs text-body">
                        {trigger?.name ?? shortId(r.trigger_id, "T-")}
                      </span>
                      {r.revision_id !== revisionId && (
                        <span className="block truncate font-mono text-2xs text-faint">
                          旧修订 {shortId(r.revision_id, "r-")}
                        </span>
                      )}
                    </span>
                    <Badge tone={tone} dot={tone === "live"}>
                      {label}
                    </Badge>
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </div>
  );
}

const PLAN_OUTCOME: Record<Plan["status"], string> = {
  pending: "待人工确认",
  authorized: "已授权待发送",
  invalid: "未提交 · 计划已失效",
  submitted: "已生成原单",
};

function decisionSummary(decisions: PlanDecision[], plans: Plan[]): string {
  const grouped = new Map<string, number>();
  for (const decision of decisions) {
    if (decision.plan_id) continue;
    grouped.set(decision.reason, (grouped.get(decision.reason) ?? 0) + 1);
  }
  const blocked = [...grouped].map(([reason, count]) => `${reason}（${count}）`).join("；");
  if (!blocked) return "";
  return `${plans.length ? "；" : "未生成计划 · "}${blocked}`;
}

function tradeOutcome(run: Run, result: NodeResult, plans: Plan[], decisions: PlanDecision[]): string {
  if (result.submission_problem) return `未提交 · ${result.submission_problem.message}`;
  if (!result.total) return "无交易意图";
  const blocked = decisionSummary(decisions, plans);
  if (!plans.length) {
    if (blocked) return blocked;
    return run.status === "running" ? "尚未生成计划" : "未生成计划";
  }

  const counts = new Map<string, number>();
  for (const plan of plans) {
    const label = plan.reason ? `${PLAN_OUTCOME[plan.status]}：${plan.reason}` : PLAN_OUTCOME[plan.status];
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }
  return [...counts].map(([label, count]) => `${label}（${count}）`).join("；") + blocked;
}

function blockerLink(blocker: PlanDecision["blocker"]): { href: string; label: string } | undefined {
  if (!blocker) return;
  return {
    href: `#/pending?${blocker.kind}=${encodeURIComponent(blocker.id)}`,
    label: `${blocker.kind === "plan" ? "计划" : "原单"} ${shortId(blocker.id, blocker.kind === "plan" ? "P-" : "O-")}`,
  };
}

export function RunDetail({
  run,
  triggerName,
  nodes,
  order,
  stale,
  kindName,
  catalog,
}: {
  run: Run;
  triggerName?: string;
  nodes: GraphNode[];
  /** 该轮次修订的管线顺序；缺失节点排在最后。 */
  order: Map<string, number>;
  stale: boolean;
  kindName: (k: string) => string;
  catalog: NodeCatalog;
}) {
  const results = usePoll(
    (s) => api.runResults(run.run_id, { limit: 200 }, s),
    [run.run_id],
  );
  const hasTrades = nodes.some((n) => n.config.kind === "buy" || n.config.kind === "sell");
  const execution = usePoll(async (signal) => {
    if (!hasTrades) return undefined;
    const { items: [batch] } = await api.batches({ run_id: run.run_id, limit: 1 }, signal);
    if (!batch) {
      return { plansByNode: new Map<string, Plan[]>(), decisionsByNode: new Map<string, PlanDecision[]>() };
    }
    const nodeByIntent = new Map(batch.intents.map((intent) => [intent.intent_id, intent.node_id]));
    const plansByNode = new Map<string, Plan[]>();
    let offset = 0;
    while (true) {
      const page = await api.plans({ batch_id: batch.batch_id, offset, limit: 200 }, signal);
      for (const plan of page.items) {
        const nodeIds = new Set(plan.intent_ids.map((id) => nodeByIntent.get(id) ?? plan.main_node_id));
        for (const nodeId of nodeIds) {
          const plans = plansByNode.get(nodeId) ?? [];
          plans.push(plan);
          plansByNode.set(nodeId, plans);
        }
      }
      offset += page.items.length;
      if (offset >= page.total || !page.items.length) break;
    }
    const decisions = await api.batchDecisions(batch.batch_id, signal);
    const decisionsByNode = new Map<string, PlanDecision[]>();
    for (const decision of decisions) {
      const items = decisionsByNode.get(decision.node_id) ?? [];
      items.push(decision);
      decisionsByNode.set(decision.node_id, items);
    }
    return { plansByNode, decisionsByNode };
  }, [run.run_id, hasTrades]);
  const [selected, setSelected] = useState<string>();
  const list = [...(results.data?.items ?? [])].sort(
    (a, b) =>
      (order.get(a.node_id) ?? Infinity) - (order.get(b.node_id) ?? Infinity),
  );
  const current = list.find((r) => r.result_id === selected);
  const nodeOf = (nodeId: string) => nodes.find((x) => x.node_id === nodeId);
  const kindOf = (nodeId: string) => {
    const n = nodeOf(nodeId);
    return n ? kindName(n.config.kind) : "节点";
  };
  const [label, tone] = RUN_STATUS[run.status];
  const toggle = (rid: string) =>
    setSelected(rid === selected ? undefined : rid);

  return (
    <Card className="overflow-hidden">
      <CardHeader
        title={
          <>
            轮次 <span className="font-mono">{shortId(run.run_id, "#")}</span>
            <Badge tone={tone} dot={tone === "live"}>
              {hasTrades && (run.status === "succeeded" || run.status === "partial") ? `计算${label}` : label}
            </Badge>
          </>
        }
        hint={`入口 ${triggerName ?? shortId(run.trigger_id, "T-")} · ${beijingTime(run.started_at)} 开始 · 截止 ${beijingTime(run.deadline)}${run.ended_at ? ` · ${beijingTime(run.ended_at)} 结束` : ""}`}
        aside={
          stale && (
            <span className="font-mono" title={run.revision_id}>
              按旧修订 {shortId(run.revision_id, "r-")} 运行
            </span>
          )
        }
      />
      <table className="w-full table-fixed text-xs">
        <thead>
          <tr className="text-left text-2xs text-faint [&>th]:h-8 [&>th]:border-b [&>th]:bg-overlay/[.014] [&>th]:px-4 [&>th]:font-medium">
            <th className="w-[34%]">节点与条件</th>
            <th className="w-28">计算状态</th>
            <th className="w-40 text-right">输出成员</th>
            <th>{hasTrades ? "执行进度 / 原因" : "原因"}</th>
          </tr>
        </thead>
        <tbody>
          {list.map((r) => {
            const [l, t] = RESULT_STATUS[r.status];
            const on = r.result_id === selected;
            // 未完成或失败的节点成员数不代表结果，显示为未知而不是 0。
            const known = r.status === "succeeded" || r.status === "partial";
            const node = nodeOf(r.node_id);
            const kind = node?.config.kind;
            const trade = kind === "buy" || kind === "sell";
            const decisions = execution.data?.decisionsByNode.get(r.node_id) ?? [];
            const blockers = [...new Map(
              decisions
                .filter((decision) => !decision.plan_id && decision.blocker)
                .map((decision) => [decision.blocker!.kind + decision.blocker!.id, decision.blocker]),
            ).values()]
              .map(blockerLink)
              .filter((link): link is { href: string; label: string } => !!link);
            let outcome = r.problem?.message;
            if (trade && known) {
              if (r.submission_problem || !r.total || execution.data) {
                outcome = tradeOutcome(
                  run,
                  r,
                  execution.data?.plansByNode.get(r.node_id) ?? [],
                  decisions,
                );
                if (execution.error && !r.submission_problem && r.total) outcome += " · 刷新失败，显示上次记录";
              } else {
                outcome = execution.error ? "执行进度读取失败" : "读取执行进度…";
              }
            }
            const summary = node ? nodeSummary(node, catalog) : undefined;
            // 成员表紧跟在展开的那一行下面，而不是表格末尾。
            return [
              <tr
                key={r.result_id}
                tabIndex={0}
                aria-selected={on}
                onClick={() => toggle(r.result_id)}
                onKeyDown={(e) =>
                  (e.key === "Enter" || e.key === " ") &&
                  (e.preventDefault(), toggle(r.result_id))
                }
                className={cn(
                  "cursor-pointer border-b border-border-soft hover:bg-overlay/[.02] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-inset [&>td]:h-9 [&>td]:px-4",
                  on && "bg-primary/7",
                )}
              >
                <td className="truncate" title={summary ? `${kindOf(r.node_id)} · ${summary}` : r.node_id}>
                  <ChevronRight
                    aria-hidden
                    className={cn(
                      "mr-1 inline size-3 text-faint transition-transform",
                      on && "rotate-90 text-foreground",
                    )}
                  />
                  <span className="font-medium">{kindOf(r.node_id)}</span>
                  {summary && (
                    <span className="ml-1.5 text-2xs text-muted-foreground">
                      {summary}
                    </span>
                  )}
                </td>
                <td>
                  <Badge tone={trade && r.status === "succeeded" ? "mute" : t} dot={t === "live"}>
                    {trade && r.status === "succeeded" ? "意图已计算" : l}
                  </Badge>
                </td>
                <td className="text-right font-mono tabular-nums">
                  {known ? (
                    <>
                      <span>
                        {kind
                          ? resultCountText(kind, {
                              total: r.total,
                              rejected_total: 0,
                              skipped_total: 0,
                            })
                          : r.total}
                      </span>
                      {!!r.rejected_total && (
                        <span className="text-2xs text-faint">
                          {" "}
                          未通过 {r.rejected_total}
                        </span>
                      )}
                      {!!r.skipped_total && (
                        <span className="text-2xs text-warn-fg">
                          {" "}
                          跳过 {r.skipped_total}
                        </span>
                      )}
                    </>
                  ) : (
                    <>
                      <span>—</span>
                      {!!r.skipped_total && (
                        <span className="text-2xs text-warn-fg">
                          {" "}
                          跳过 {r.skipped_total}
                        </span>
                      )}
                    </>
                  )}
                </td>
                <td
                  className="py-1 text-2xs text-muted-foreground"
                  title={outcome}
                >
                  {outcome ?? "—"}
                  {blockers.length > 0 && (
                    <span className="ml-1 inline-flex gap-1.5">
                      {blockers.map((link) => (
                        <a
                          key={link.href}
                          href={link.href}
                          onClick={(event) => event.stopPropagation()}
                          className="font-medium text-info hover:underline"
                        >
                          {link.label}
                        </a>
                      ))}
                    </span>
                  )}
                </td>
              </tr>,
              on && (
                <tr key={`${r.result_id}:members`} className="border-b border-border-soft">
                  <td colSpan={4} className="p-0">
                    <Members
                      result={r}
                      title={kindOf(r.node_id)}
                      node={node}
                      nodes={nodes}
                      kindName={kindName}
                      catalog={catalog}
                    />
                  </td>
                </tr>
              ),
            ];
          })}
        </tbody>
      </table>
      <Status poll={results} empty="该轮次尚无节点结果" count={list.length} />
      {list.length > 0 && !current && (
        <p className="px-4 py-2.5 text-2xs text-faint">点选节点查看成员</p>
      )}
    </Card>
  );
}

/** 根据成员视图与节点类型，返回切页标签。 */
function memberTabLabel(
  nodeKind: GraphNode["config"]["kind"] | undefined,
  tab: "members" | "rejected-members" | "skipped-members",
  result: NodeResult,
): string {
  if (tab === "skipped-members") return `不可计算 ${result.skipped_total ?? 0}`;
  if (tab === "rejected-members") return `未通过 ${result.rejected_total ?? 0}`;
  const noun: Record<GraphNode["config"]["kind"], string> = {
    source: "候选",
    positions: "持仓",
    filter: "通过",
    set: "结果",
    sort: "已排序",
    take: "保留",
    buy: "买入意图",
    sell: "卖出意图",
    trigger: "入口",
  };
  return `${nodeKind ? noun[nodeKind] : "保留"} ${result.total}`;
}

function Members({
  result,
  title,
  node,
  nodes,
  kindName,
  catalog,
}: {
  result: NodeResult;
  title: string;
  node: GraphNode | undefined;
  nodes: GraphNode[];
  kindName: (k: string) => string;
  catalog: NodeCatalog;
}) {
  const [kind, setKind] = useState<"members" | "rejected-members" | "skipped-members">("members");
  const members = usePoll(
    (s) => api.members(result.result_id, kind, { limit: 100 }, s),
    [result.result_id, kind],
  );
  const list = members.data?.items ?? [];
  const nodeKind = node?.config.kind;
  const isFilter = nodeKind === "filter";
  const isSort = nodeKind === "sort";
  const isSet = nodeKind === "set";
  const isTrade = nodeKind === "buy" || nodeKind === "sell";
  const filterConfig = node?.config.kind === "filter" ? node.config : undefined;
  const sortConfig = node?.config.kind === "sort" ? node.config : undefined;
  // 合并节点自身快照与成员实际携带的快照，确保条件与输出列名都能解析到真实名称。
  const snapshotIds = Array.from(
    new Set([
      ...(result.snapshot_ids ?? []),
      ...list.flatMap((m) => Object.keys(m.outputs ?? {})),
    ]),
  );
  const snaps = usePoll(
    (s) =>
      Promise.all(
        snapshotIds.map((id) => api.snapshot(id, s).catch(() => undefined)),
      ),
    [snapshotIds.join()],
  );
  const memberSnapshotIds = Array.from(
    new Set(list.flatMap((m) => Object.keys(m.outputs ?? {}))),
  );
  // 排序/筛选节点优先按本节点快照顺序展示输出列，其余上游遗留输出附在后面。
  const orderedSnapshotIds = [
    ...(result.snapshot_ids ?? []).filter((id) => memberSnapshotIds.includes(id)),
    ...memberSnapshotIds.filter((id) => !(result.snapshot_ids ?? []).includes(id)),
  ];
  const outputs = orderedSnapshotIds.flatMap((id) => {
    const names = Array.from(new Set(list.flatMap((m) => Object.keys(m.outputs[id] ?? {}))));
    return names.map((name) => ({ id, name }));
  });
  const colName = (id: string, output: string) => {
    const sn = snaps.data?.find((x) => x?.snapshot_id === id);
    if (!sn) return shortId(id, "#");
    const d = sn.definition;
    const name = d.name.split(" · ").pop() || d.name;
    const args = d.parameters.map((p) => sn.use.parameters[p.name] ?? p.default);
    const out = d.outputs.length > 1 ? `.${output}` : "";
    return `${name}${args.length ? `(${args.join(", ")})` : ""}${out}`;
  };
  const isSignalOutput = (id: string, output: string) => {
    const sn = snaps.data?.find((x) => x?.snapshot_id === id);
    return sn?.definition.outputs.find((o) => o.name === output)?.kind === "signal";
  };
  const outputComparison = (id: string, output: string): Comparison | undefined => {
    if (!filterConfig) return undefined;
    const sn = snaps.data?.find((x) => x?.snapshot_id === id);
    if (!sn) return undefined;
    for (const cond of filterConfig.conditions) {
      if (cond.kind === "formula" && sameUse(cond.use, sn.use)) {
        return cond.comparisons[output];
      }
    }
    return undefined;
  };
  const outputSortMeta = (id: string, output: string): string | undefined => {
    if (!sortConfig) return undefined;
    const sn = snaps.data?.find((x) => x?.snapshot_id === id);
    if (!sn) return undefined;
    const term = sortConfig.terms.find(
      (t) => t.use.outputs.includes(output) && sameUse(t.use, sn.use),
    );
    if (!term) return undefined;
    const dir = term.direction === "descending" ? "↓" : "↑";
    return sortConfig.method === "weighted" ? `${dir} 权${term.weight}` : dir;
  };
  const scalarHint = (field: "rank" | "score"): string | undefined => {
    if (!filterConfig) return undefined;
    const rules = filterConfig.conditions
      .filter((c): c is Extract<typeof c, { kind: "scalar" }> => c.kind === "scalar" && c.value === field)
      .map((c) => comparisonLabel(c.comparison));
    return rules.length ? rules.join(" · ") : undefined;
  };
  const rankHint = scalarHint("rank");
  const scoreHint = scalarHint("score");

  // 按节点类型与本页数据共同决定展示列，既避免无意义空列，又突出当前节点的核心维度。
  const hasConditions = isFilter ? list.some((m) => m.conditions.length > 0) : false;
  const hasRank = list.some((m) => m.rank !== null);
  const hasScore =
    sortConfig?.method === "lexicographic"
      ? false
      : list.some((m) => m.score !== null);
  const hasShares = list.some((m) => m.shares !== null);
  const hasSources =
    (isSet || nodeKind === "source") &&
    list.some((m) => m.source_ids.length > (nodeKind === "source" ? 1 : 0));
  const showSeq = isTrade || nodeKind === "take";

  const conditionTitles = filterConfig
    ? filterConfig.conditions.map((cond, idx) => `条件${idx + 1}：${conditionLabel(cond, catalog, snaps.data)}`)
    : [];
  const configDetails = nodeConfigDetails(node, nodes, kindName, catalog, snaps.data);

  // 保留原有的筛选切换栏形式，同时非筛选节点若无未通过/跳过记录则收起无意义的零计数 tab。
  const tabs: ("members" | "rejected-members" | "skipped-members")[] = [
    "members",
    ...(isFilter || (result.rejected_total ?? 0) > 0 || kind === "rejected-members"
      ? (["rejected-members"] as const)
      : []),
    ...(isFilter || isSort || (result.skipped_total ?? 0) > 0 || kind === "skipped-members"
      ? (["skipped-members"] as const)
      : []),
  ];

  const scoreHeading =
    sortConfig?.method === "weighted"
      ? "综合分"
      : sortConfig?.method === "single"
        ? "排序值"
        : "得分";

  return (
    <div className="border-t bg-inset/40">
      <div className="flex flex-wrap items-center gap-2 px-4 py-2">
        <span className="text-xs font-semibold">{title} · 成员</span>
        {result.total > list.length && kind === "members" && (
          <span className="text-2xs text-faint">
            当前显示前 {list.length} / {result.total}
          </span>
        )}
        <div role="group" className="ml-auto flex gap-1">
          {tabs.map((r) => (
            <button
              key={String(r)}
              aria-pressed={kind === r}
              onClick={() => setKind(r)}
              className={cn(
                "h-6 rounded-[5px] px-2 text-2xs text-muted-foreground hover:text-foreground",
                kind === r &&
                  "bg-secondary text-foreground shadow-[inset_0_0_0_1px_var(--input)]",
              )}
            >
              {memberTabLabel(nodeKind, r, result)}
            </button>
          ))}
        </div>
      </div>
      {configDetails && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-border-soft bg-overlay/[.018] px-4 py-2 text-2xs">
          <span className="shrink-0 font-medium text-muted-foreground">
            {configDetails.heading}
          </span>
          {configDetails.items.map((item, idx) => (
            <span
              key={idx}
              className="rounded border border-border-soft bg-card/80 px-1.5 py-0.5 font-mono text-body"
            >
              {item}
            </span>
          ))}
        </div>
      )}
      {!!list.length && (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-2xs text-faint [&>th]:h-7 [&>th]:whitespace-nowrap [&>th]:px-4 [&>th]:text-right [&>th]:font-medium">
                {showSeq && <th className="w-12 !text-left">顺位</th>}
                <th className="!text-left">证券</th>
                {hasSources && <th className="!text-left">来源策略</th>}
                {hasConditions && (
                  <th>
                    条件（{filterConfig?.combine === "any" ? "任一" : "全部"}）
                  </th>
                )}
                {hasRank && (
                  <th title={rankHint ? `条件：${rankHint}` : undefined}>
                    {isSort ? "名次" : "原名次"}
                    {rankHint && (
                      <span className="ml-1 font-mono text-[10px] text-muted-foreground">
                        {rankHint}
                      </span>
                    )}
                  </th>
                )}
                {hasScore && (
                  <th title={scoreHint ? `条件：${scoreHint}` : undefined}>
                    {scoreHeading}
                    {scoreHint && (
                      <span className="ml-1 font-mono text-[10px] text-muted-foreground">
                        {scoreHint}
                      </span>
                    )}
                  </th>
                )}
                {outputs.map((o) => {
                  const cmp = outputComparison(o.id, o.name);
                  const sortMeta = outputSortMeta(o.id, o.name);
                  const hint = cmp ? comparisonLabel(cmp) : sortMeta;
                  const label = colName(o.id, o.name);
                  return (
                    <th
                      key={`${o.id}:${o.name}`}
                      title={hint ? `${label} (${hint})` : label}
                      className="max-w-56 truncate"
                    >
                      {label}
                      {hint && (
                        <span className="ml-1 font-mono text-[10px] text-muted-foreground">
                          {hint}
                        </span>
                      )}
                    </th>
                  );
                })}
                {hasShares && <th>股数</th>}
                {kind === "skipped-members" && <th className="!text-left">原因</th>}
              </tr>
            </thead>
            <tbody>
              {list.map((m, i) => (
                <tr
                  key={i}
                  className="border-t border-border-soft tabular-nums [&>td]:h-8 [&>td]:whitespace-nowrap [&>td]:px-4 [&>td]:text-right"
                >
                  {showSeq && (
                    <td className="!text-left font-mono text-faint">{i + 1}</td>
                  )}
                  <td className="!text-left text-body">
                    <MemberSecurity member={m} catalog={catalog} />
                  </td>
                  {hasSources && (
                    <td className="!text-left text-2xs text-muted-foreground">
                      {m.source_ids.length
                        ? m.source_ids.map((sid) => strategyLabel(sid, catalog)).join("、")
                        : "—"}
                    </td>
                  )}
                  {hasConditions && (
                    <td
                      className="font-mono"
                      title={m.conditions
                        .map(
                          (p, idx) =>
                            `${conditionTitles[idx] ?? `条件${idx + 1}`} → ${p ? "通过" : "未通过"}`,
                        )
                        .join("\n")}
                    >
                      {m.conditions.length ? (
                        <span className="inline-flex items-center gap-1">
                          {m.conditions.map((p, idx) => (
                            <span
                              key={idx}
                              className={cn(
                                "inline-grid size-4 place-items-center rounded text-[11px]",
                                p
                                  ? "bg-ok/15 text-ok-fg"
                                  : "bg-destructive/15 text-fail-fg",
                              )}
                            >
                              {p ? "✓" : "✗"}
                            </span>
                          ))}
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                  )}
                  {hasRank && (
                    <td className="font-mono">{m.rank ?? "—"}</td>
                  )}
                  {hasScore && (
                    <td
                      className="font-mono"
                      title={m.score == null ? undefined : String(m.score)}
                    >
                      {num(m.score)}
                    </td>
                  )}
                  {outputs.map((o) => {
                    const v = m.outputs[o.id]?.[o.name];
                    const signal = isSignalOutput(o.id, o.name);
                    const cmp = outputComparison(o.id, o.name);
                    const matched =
                      cmp && typeof v === "number" ? compareValue(cmp, v) : undefined;
                    const text =
                      signal && typeof v === "number"
                        ? v !== 0
                          ? "是"
                          : "否"
                        : num(v);
                    const tip =
                      v == null
                        ? undefined
                        : cmp && matched !== undefined
                          ? `${v}（${comparisonLabel(cmp)}：${matched ? "满足" : "不满足"}）`
                          : String(v);
                    return (
                      <td
                        key={`${o.id}:${o.name}`}
                        className={cn(
                          "font-mono",
                          matched === true && "text-ok-fg",
                          matched === false && "text-fail-fg",
                          matched === undefined &&
                            signal &&
                            typeof v === "number" &&
                            (v !== 0 ? "text-ok-fg" : "text-faint"),
                        )}
                        title={tip}
                      >
                        {text}
                      </td>
                    );
                  })}
                  {hasShares && (
                    <td className="font-mono">
                      {m.shares === null ? "—" : shares(m.shares)}
                    </td>
                  )}
                  {kind === "skipped-members" && (
                    <td
                      className="max-w-72 truncate !text-left text-2xs text-warn-fg"
                      title={m.problem?.message}
                    >
                      {m.problem?.message ?? "—"}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Status
        poll={members}
        empty={
          kind === "skipped-members"
            ? "没有不可计算成员"
            : kind === "rejected-members"
              ? "没有未通过成员"
              : "没有成员"
        }
        count={list.length}
      />
    </div>
  );
}

/** 证券展示：有名称时显示「股票名称（SH600000）」，持仓另附所属单元名。 */
function MemberSecurity({
  member,
  catalog,
}: {
  member: Member;
  catalog: NodeCatalog;
}) {
  const s = member.subject as {
    market?: string;
    code?: string;
    unit_id?: string;
    security?: { market: string; code: string };
  };
  const code = s.security
    ? `${s.security.market}${s.security.code}`
    : `${s.market ?? ""}${s.code ?? ""}`;
  const unit = s.security && s.unit_id ? unitLabel(s.unit_id, catalog) : null;
  return (
    <span className="inline-flex items-baseline gap-1.5">
      {member.name ? (
        <>
          <span className="font-medium text-foreground">{member.name}</span>
          <span className="font-mono text-2xs text-muted-foreground">（{code}）</span>
        </>
      ) : (
        <span className="font-mono">{code}</span>
      )}
      {unit && (
        <span className="text-2xs text-faint">· {unit}</span>
      )}
    </span>
  );
}

/** 公式值截短显示：≥100 保留 2 位，≥1 保留 3 位，其余 4 位；完整值放在悬停提示里。 */
function num(v: unknown): string {
  if (typeof v !== "number") return v == null ? "—" : String(v);
  const a = Math.abs(v);
  return v.toLocaleString("en-US", {
    maximumFractionDigits: a >= 100 ? 2 : a >= 1 ? 3 : 4,
    useGrouping: false,
  });
}

function Status({
  poll,
  empty,
  count,
}: {
  poll: { error: ApiError | undefined; loading: boolean };
  empty: string;
  count: number | undefined;
}) {
  if (count) return null;
  const text: ReactNode = poll.loading ? (
    "读取中…"
  ) : poll.error ? (
    <span className="text-warn-fg">{poll.error.problem.message}</span>
  ) : (
    empty
  );
  return <p className="px-4 py-5 text-center text-2xs text-faint">{text}</p>;
}

function ErrorLine({
  error,
  className,
}: {
  error: ApiError | undefined;
  className?: string;
}) {
  if (!error) return null;
  return (
    <p
      role="alert"
      className={cn(
        "rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg",
        className,
      )}
    >
      {error.problem.code === "commit_unknown"
        ? "未收到回应，结果未知。再次操作会沿用同一身份。"
        : error.problem.current_run_id
          ? `${error.problem.message} 当前轮次 ${error.problem.current_run_id}`
          : error.problem.message}
    </p>
  );
}
