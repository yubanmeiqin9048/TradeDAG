/**
 * 公式库辅助模块：参数预设卡片、新增预设弹窗、工作流引用卡片与结构化报错横幅。
 */
import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ArrowUpRight, GitBranch, Plus, RefreshCw, SlidersHorizontal, Trash2 } from "lucide-react";
import { useEffect, useState, type ReactNode, type Ref } from "react";

import { newCommandKey, type ApiError } from "@/shared/api/client";
import { queryKeys, workflowsPageQueryOptions } from "@/shared/api/queries";
import { api, type Definition, type Page, type Preset, type Reference } from "@/shared/api/resources";
import { CountBadge } from "@/shared/ui/count-badge";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/dialog";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { Label as FormLabel } from "@/shared/ui/label";
import { NumberInput } from "@/shared/ui/number-input";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { Skeleton } from "@/shared/ui/skeleton";
import { SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { toast } from "@/shared/ui/toast";
import { Tip } from "@/shared/ui/tooltip";
import { useAction } from "@/shared/hooks/use-command";
import { useVisibleOnce } from "@/shared/hooks/use-visible-once";
import { shortId } from "@/shared/lib/format";
import { resolveDefinitionInputRequirement } from "@/features/workflow-editor/lib/graph";
import { INPUT_PERIOD_LABEL } from "@/shared/lib/labels";
import { workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

export { resolveDefinitionInputRequirement };


export function Field({ label, children }: { label: ReactNode; children: ReactNode }) {
  return (
    <FormLabel className="flex min-w-0 flex-col gap-1 font-normal">
      <span className="text-2xs text-faint">{label}</span>
      {children}
    </FormLabel>
  );
}

export function FormulaErrorBanner({ error, className }: { error: ApiError | undefined; className?: string }) {
  if (!error) return null;
  if (error.problem.code === "commit_unknown") {
    return <ErrorBanner error={error} className={className} />;
  }
  const where = [
    error.problem.line && `第 ${error.problem.line} 行`,
    error.problem.column && `第 ${error.problem.column} 列`,
  ]
    .filter(Boolean)
    .join("");
  const conflictWorkflowId =
    error.problem.code === "reference_conflict" ? error.problem.workflow_id : undefined;
  return (
    <Banner
      tone="fail"
      variant="inline"
      role="alert"
      className={className}
      action={
        conflictWorkflowId ? (
          <Link
            to="/workflows/$workflowId"
            params={{ workflowId: conflictWorkflowId }}
            className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 font-medium text-foreground hover:bg-overlay/5 hover:underline"
          >
            查看工作流
            <ArrowUpRight className="size-3" />
          </Link>
        ) : undefined
      }
    >
      {where ? `${where}：` : ""}
      {error.problem.message}
    </Banner>
  );
}

export function PresetsCard({
  cardRef,
  def,
  readOnly,
  presets,
  onApplyPreset,
}: {
  cardRef: Ref<HTMLElement>;
  def: Definition;
  readOnly: boolean;
  presets: UseQueryResult<Page<Preset>, ApiError>;
  onApplyPreset: (preset: Preset) => void;
}) {
  const remove = useAction(api.deletePreset);
  const [addOpen, setAddOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Preset | null>(null);
  const list = presets.data?.items ?? [];
  const canAdd = !readOnly && def.parameters.length > 0;

  return (
    <Card ref={cardRef} className="flex flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            参数预设
            <CountBadge value={presets.data ? list.length : "—"} />
          </>
        }
        hint="节点引用时可直接选用，也可一键填入试算"
        aside={
          canAdd && (
            <Button size="sm" variant="secondary" onClick={() => setAddOpen(true)}>
              <Plus />
              新增预设
            </Button>
          )
        }
      />

      <div className="flex-1">
        {presets.isPending && !presets.data ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-full" />
          </div>
        ) : presets.error && list.length === 0 ? (
          <EmptyState
            compact
            tone="warn"
            title="参数预设读取失败"
            description={presets.error.problem.message}
            action={
              <Button size="sm" variant="secondary" onClick={() => void presets.refetch()}>
                <RefreshCw />
                重试
              </Button>
            }
          />
        ) : list.length > 0 ? (
          <ul>
            {list.map((p) => {
              const entries = Object.entries(p.parameters as Record<string, unknown>);
              return (
                <li
                  key={p.preset_id}
                  className="flex flex-wrap items-center gap-2 border-b border-border-soft px-4 py-2.5 last:border-b-0"
                >
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-xs font-semibold text-foreground">{p.name}</div>
                    <div className="mt-1 flex flex-wrap gap-1">
                      {entries.map(([k, v]) => (
                        <span
                          key={k}
                          className="rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-muted-foreground"
                        >
                          <span className="text-syntax-parameter">{k}</span>={String(v)}
                        </span>
                      ))}
                    </div>
                  </div>
                  <div className="flex flex-none items-center gap-1">
                    <Tip content="将此预设参数填入上方试算区">
                      <Button size="sm" variant="ghost" onClick={() => onApplyPreset(p)}>
                        填入试算
                      </Button>
                    </Tip>
                    {!readOnly && (
                      <Tip content={`删除预设「${p.name}」`}>
                        <button
                          type="button"
                          aria-label={`删除预设 ${p.name}`}
                          disabled={remove.pending}
                          onClick={() => setDeleteTarget(p)}
                          className="grid size-7 place-items-center rounded-md text-faint transition-colors hover:bg-accent hover:text-fail-fg disabled:opacity-45"
                        >
                          <Trash2 className="size-3.5" />
                        </button>
                      </Tip>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <EmptyState
            compact
            icon={SlidersHorizontal}
            title="尚无参数预设"
            description={
              readOnly
                ? "已归档公式不可新增预设"
                : !def.parameters.length
                  ? "当前公式未定义外部参数，无需配置预设"
                  : "把常用参数组合保存为预设，在工作流节点与试算中一键复用"
            }
            action={
              canAdd && (
                <Button size="sm" variant="secondary" onClick={() => setAddOpen(true)}>
                  <Plus />
                  新增预设
                </Button>
              )
            }
          />
        )}
      </div>

      {remove.error && <ErrorBanner error={remove.error} className="mx-4 mb-3" />}

      <AddPresetDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        def={def}
        onCreated={() => void presets.refetch()}
      />

      <ConfirmDialog
        open={!!deleteTarget}
        onOpenChange={(open) => !open && setDeleteTarget(null)}
        tone="danger"
        title={deleteTarget ? `删除参数预设「${deleteTarget.name}」？` : "删除参数预设"}
        description="删除后节点仍保留已复制的参数值，但下拉列表中不再提供该预设。"
        details={
          deleteTarget && (
            <div className="flex flex-wrap gap-1.5 font-mono">
              {Object.entries(deleteTarget.parameters as Record<string, unknown>).map(([k, v]) => (
                <span key={k} className="rounded bg-card px-1.5 py-0.5 text-foreground">
                  {k}={String(v)}
                </span>
              ))}
            </div>
          )
        }
        confirmLabel="确认删除"
        pending={remove.pending}
        onConfirm={async () => {
          if (!deleteTarget) return;
          if (await remove.run(def.formula_id, deleteTarget.preset_id)) {
            toast.success("已删除参数预设", deleteTarget.name);
            void presets.refetch();
          }
        }}
      />
    </Card>
  );
}

function AddPresetDialog({
  open,
  onOpenChange,
  def,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  def: Definition;
  onCreated: () => void;
}) {
  const save = useAction(api.savePreset);
  const [presetId, setPresetId] = useState(() => newCommandKey());
  const [name, setName] = useState("");
  const [values, setValues] = useState<Record<string, number>>({});

  useEffect(() => {
    if (open) {
      setPresetId(newCommandKey());
      setName("");
      setValues({});
      save.reset();
    }
  }, [open, save.reset]);

  const invalidParam = def.parameters.find((p) => {
    const v = values[p.name] ?? p.default;
    return v < p.minimum || v > p.maximum;
  });
  const disabledReason = !name.trim()
    ? "请填写预设名称"
    : invalidParam
      ? `参数「${invalidParam.name}」需在 ${invalidParam.minimum}–${invalidParam.maximum} 范围内`
      : null;

  return (
    <Dialog open={open} onOpenChange={(next) => !save.pending && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>新增参数预设</DialogTitle>
          <DialogDescription>为「{def.name}」保存一组命名参数组合，供工作流节点与试算快捷选用。</DialogDescription>
        </DialogHeader>

        <form
          className="space-y-4"
          onSubmit={async (e) => {
            e.preventDefault();
            if (disabledReason) return;
            const parameters = Object.fromEntries(def.parameters.map((p) => [p.name, values[p.name] ?? p.default]));
            const saved = await save.run({
              preset_id: presetId,
              formula_id: def.formula_id,
              name: name.trim(),
              parameters,
            });
            if (saved) {
              toast.success("已新增参数预设", saved.name);
              onCreated();
              onOpenChange(false);
            }
          }}
        >
          <Field label="预设名称">
            <Input
              aria-label="预设名称"
              placeholder="如 短线灵敏、中线稳健"
              value={name}
              onChange={(e) => setName(e.target.value)}
              autoFocus
            />
          </Field>

          <div className="space-y-2">
            <span className="text-2xs font-medium text-muted-foreground">参数取值</span>
            <div className="grid grid-cols-2 gap-3 rounded-lg border border-border-soft bg-inset/40 p-3">
              {def.parameters.map((p) => {
                const v = values[p.name] ?? p.default;
                const bad = v < p.minimum || v > p.maximum;
                return (
                  <Field
                    key={p.name}
                    label={
                      <span className="flex items-center justify-between gap-1">
                        <span className="font-mono font-medium text-syntax-parameter">{p.name}</span>
                        <span className={cn("font-mono", bad ? "text-body" : "text-faint")}>
                          {p.minimum}–{p.maximum}
                        </span>
                      </span>
                    }
                  >
                    <NumberInput
                      aria-label={`预设参数 ${p.name}`}
                      integer={p.kind === "integer"}
                      value={v}
                      onChange={(nextVal) => setValues((prev) => ({ ...prev, [p.name]: nextVal }))}
                    />
                  </Field>
                );
              })}
            </div>
          </div>

          {save.error && <ErrorBanner error={save.error} />}

          <DialogFooter className="items-center justify-between gap-2">
            <span className="min-w-0 truncate text-2xs text-body">{disabledReason ?? ""}</span>
            <div className="flex flex-none items-center gap-2">
              <Button variant="ghost" disabled={save.pending} onClick={() => onOpenChange(false)}>
                取消
              </Button>
              <Button
                type="submit"
                variant="primary"
                disabled={!!disabledReason}
                pending={save.pending}
                pendingText="保存中…"
              >
                {save.error ? "重试" : "保存预设"}
              </Button>
            </div>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function ReferencesCard({ formulaId, definition }: { formulaId: string; definition?: Definition }) {
  const [order, setOrder] = useState<SortOrder>("asc");
  const { page, pageSize, offset, setPage, setPageSize } = usePagination({
    initialPageSize: 20,
    scopeKey: `${formulaId}:${order}`,
  });
  const { ref, visible } = useVisibleOnce<HTMLElement>();
  const refs = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.formulas.references(formulaId, { offset, limit: pageSize, order }),
      queryFn: (s) => api.references(formulaId, { offset, limit: pageSize, order }, s),
      enabled: visible,
      topics: ["formulas", "workflows"],
    }),
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === formulaId ? prev : undefined),
  });
  const list: Reference[] = refs.data?.items ?? [];
  const total = refs.data?.total ?? 0;
  const workflows = useQuery(workflowsPageQueryOptions({ limit: 200 }, { enabled: list.length > 0 }));
  const wfName = (id: string) => workflows.data?.items.find((w) => w.workflow_id === id)?.name ?? shortId(id, "W-");

  return (
    <Card ref={ref} className="flex flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            工作流引用
            <CountBadge value={refs.data ? refs.data.total : "—"} />
          </>
        }
        hint="哪些工作流修订的节点正在使用此公式"
        aside={
          <SortOrderToggle
            size="xs"
            order={order}
            onChange={setOrder}
            ascLabel="顺序"
            descLabel="倒序"
          />
        }
      />
      <div className="flex-1">
        {refs.isPending && !refs.data ? (
          <div className="space-y-2 p-4">
            <Skeleton className="h-9 w-full" />
            <Skeleton className="h-9 w-full" />
          </div>
        ) : refs.error && list.length === 0 ? (
          <EmptyState
            compact
            tone="warn"
            title="引用列表读取失败"
            description={refs.error.problem.message}
            action={
              <Button size="sm" variant="secondary" onClick={() => void refs.refetch()}>
                <RefreshCw />
                重试
              </Button>
            }
          />
        ) : list.length > 0 ? (
          <ul>
            {list.map((r, i) => {
              const req = definition
                ? resolveDefinitionInputRequirement(definition, r.use.outputs.length > 0 ? r.use.outputs : undefined)
                : undefined;
              const periodLabel =
                req?.mode === "none"
                  ? null
                  : req?.mode === "closed_day" && r.use.inputs.period === "day" && !r.use.inputs.include_in_progress
                    ? "已收盘日线"
                    : INPUT_PERIOD_LABEL[r.use.inputs.period];
              return (
                <li
                  key={`${r.workflow_id}-${r.revision_id}-${r.node_id}-${i}`}
                  className="flex flex-wrap items-center gap-x-2.5 gap-y-1 border-b border-border-soft px-4 py-2.5 text-xs last:border-b-0"
                >
                  <Link
                    to="/workflows/$workflowId" params={{ workflowId: r.workflow_id }}
                    className="inline-flex items-center gap-0.5 font-medium text-foreground hover:underline"
                  >
                    {wfName(r.workflow_id)}
                    <ArrowUpRight className="size-3" />
                  </Link>
                  <Tip content={`修订 ${r.revision_id} · 节点 ${r.node_id}`}>
                    <span className="rounded bg-inset px-1.5 py-0.5 font-mono text-2xs text-faint">
                      {shortId(r.revision_id, "r-")} · {r.node_id}
                    </span>
                  </Tip>
                  <div className="ml-auto flex items-center gap-1.5 text-2xs text-muted-foreground">
                    <Badge>
                      {r.context === "candidate" ? "候选" : "持仓"}
                    </Badge>
                    <span className="font-mono">
                      {r.use.outputs.join("、") || "仅筛选"}
                      {periodLabel ? ` · ${periodLabel}` : ""}
                    </span>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <EmptyState
            compact
            icon={GitBranch}
            title="暂无工作流引用"
            description="在工作流图编辑器的筛选或排序节点中选择此公式后，引用关系会显示在这里"
          />
        )}
      </div>
      {refs.data && (
        <PaginationBar
          density="compact"
          page={page}
          pageSize={pageSize}
          total={total}
          itemCount={list.length}
          onPageChange={setPage}
          onPageSizeChange={setPageSize}
          pageSizeOptions={[20, 50, 100]}
        />
      )}
    </Card>
  );
}
