import { useEffect, useMemo, useRef, useState } from "react";
import { ProblemError, api } from "../api/client";
import type { FormulaTextProblem } from "../components/FormulaEditor";
import type {
  FormulaDefinition,
  FormulaPreset,
  FormulaReference,
  Page,
} from "../api/types";
import { go, useRoute } from "../lib/route";
import { useUnsavedGuard } from "../lib/guard";
import { useHotkeys } from "../lib/hotkeys";
import { useAsync, useCommand } from "../lib/useAsync";
import { errorMessage, formatDateTime, shortId } from "../lib/format";
import {
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  IconButton,
  IdText,
  PageHeader,
  StatusPill,
  Tabs,
  TextInput,
  cx,
  useToast,
} from "../components/ui";
import {
  layoutTwoClass,
  pageClass,
  panelActionsClass,
  panelClass,
  panelHeadClass,
  panelTitleClass,
} from "../lib/styles";
import { DefinitionTab } from "./formulas/DefinitionTab";
import { TrialTab } from "./formulas/TrialTab";
import { ReferencesTab } from "./formulas/ReferencesTab";
import { PresetsTab } from "./formulas/PresetsTab";
import { newFormulaDraft } from "./formulas/helpers";
import { useTrial } from "./formulas/useTrial";

type TabId = "definition" | "trial" | "references" | "presets";
type PendingAction = { kind: "select"; id: string } | { kind: "create" } | null;

// 公式列表行：整行可点；选中态覆盖悬停底色，避免选中行悬停时变色。
const ROW_BASE =
  "flex w-full flex-col gap-[3px] rounded-md border border-transparent bg-transparent px-[9px] py-2 text-left " +
  "hover:bg-panel-subtle active:brightness-[0.97]";
const ROW_ACTIVE = "border-primary bg-primary-soft hover:bg-primary-soft";

export function FormulasPage() {
  const route = useRoute();
  const toast = useToast();
  const [draft, setDraft] = useState<FormulaDefinition | null>(null);
  const [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState<TabId>("definition");
  const [search, setSearch] = useState("");
  const [pendingAction, setPendingAction] = useState<PendingAction>(null);
  const [archiveOpen, setArchiveOpen] = useState(false);
  const loadedRef = useRef<string | null>(null);

  const list = useAsync<Page<FormulaDefinition>>(() => api.formulas.list({ limit: 200 }), []);
  const fallbackId = list.data?.items[0]?.formula_id;
  const selectedId = route.formula ?? fallbackId ?? null;
  const isStored = Boolean(
    selectedId && list.data?.items.some((formula) => formula.formula_id === selectedId),
  );

  const references = useAsync<Page<FormulaReference> | undefined>(
    () =>
      selectedId && isStored
        ? api.formulas.references(selectedId, { limit: 50 })
        : Promise.resolve(undefined),
    [selectedId, isStored],
  );
  const presets = useAsync<Page<FormulaPreset> | undefined>(
    () =>
      selectedId && isStored
        ? api.formulas.presets(selectedId, { limit: 50 })
        : Promise.resolve(undefined),
    [selectedId, isStored],
  );

  const save = useCommand();
  const validate = useCommand();
  const archive = useCommand();
  const trial = useTrial(draft);

  useEffect(() => {
    if (!route.formula && fallbackId) go({ formula: fallbackId }, { replace: true });
  }, [route.formula, fallbackId]);

  useEffect(() => {
    if (!selectedId) {
      setDraft(null);
      setDirty(false);
      return;
    }
    if (!list.data) return;
    const formula = list.data.items.find((entry) => entry.formula_id === selectedId);
    if (!formula) {
      if (loadedRef.current !== selectedId) {
        loadedRef.current = selectedId;
        setDraft(null);
        setDirty(false);
      }
      return;
    }
    if (loadedRef.current === selectedId) return;
    loadedRef.current = selectedId;
    setDraft(formula);
    setDirty(false);
    setTab("definition");
    save.clear();
    validate.clear();
    archive.clear();
    // 草稿只在切换公式时装载；保存后的列表刷新不覆盖当前编辑。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId, list.data]);

  useEffect(() => {
    if (!dirty) return;
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [dirty]);

  useUnsavedGuard(dirty, "当前公式有未保存修改；离开会丢失修改。", ["formula"]);

  const searchText = search.trim().toLowerCase();
  const filtered = useMemo(() => {
    const items = list.data?.items ?? [];
    if (!searchText) return items;
    return items.filter(
      (formula) =>
        formula.name.toLowerCase().includes(searchText) ||
        formula.formula_id.toLowerCase().includes(searchText),
    );
  }, [list.data, searchText]);

  // 校验或保存失败且服务端给出行列时，交给编辑器定位；引用值随错误对象变化，编辑器据此只定位一次。
  const textProblem = useMemo<FormulaTextProblem | null>(() => {
    const error = save.error ?? validate.error;
    if (!(error instanceof ProblemError) || !error.problem.line) return null;
    const { message, line, column } = error.problem;
    return { message, line, column };
  }, [save.error, validate.error]);

  const canValidate = Boolean(
    draft && !draft.archived && draft.name.trim() && draft.text.trim(),
  );
  const canSave = Boolean(canValidate && draft && dirty && draft.outputs.length > 0);

  const saveDraft = async () => {
    if (!draft) return;
    const result = await save.run(() => api.formulas.save(draft));
    if (!result.ok) return;
    setDraft(result.value);
    setDirty(false);
    validate.clear();
    toast.push({
      tone: "success",
      title: "公式已保存",
      description: `${result.value.name} · ${result.value.formula_id}`,
    });
    list.reload();
  };

  useHotkeys({
    save: () => {
      if (!canSave || save.pending) return false;
      void saveDraft();
    },
  });

  const validateDraft = async () => {
    if (!draft) return;
    const result = await validate.run(() => api.formulas.validate(draft));
    if (result.ok) {
      validate.clear();
      toast.push({
        tone: "success",
        title: "定义校验通过",
        description: "尚未保存；保存后才会成为当前公式定义。",
      });
    }
  };

  const applySelect = (id: string) => {
    setPendingAction(null);
    loadedRef.current = null;
    // 有未保存修改时已由本页确认框确认，不再经路由守卫重复询问。
    go({ formula: id }, { force: true });
  };

  const requestSelect = (id: string) => {
    if (id === selectedId) return;
    if (dirty) {
      setPendingAction({ kind: "select", id });
      return;
    }
    applySelect(id);
  };

  const applyCreate = () => {
    setPendingAction(null);
    const next = newFormulaDraft();
    loadedRef.current = next.formula_id;
    setDraft(next);
    setDirty(true);
    setTab("definition");
    save.clear();
    validate.clear();
    archive.clear();
    go({ formula: next.formula_id }, { force: true });
  };

  const requestCreate = () => {
    if (dirty) {
      setPendingAction({ kind: "create" });
      return;
    }
    applyCreate();
  };

  const confirmDiscard = () => {
    if (!pendingAction) return;
    if (pendingAction.kind === "select") applySelect(pendingAction.id);
    else applyCreate();
  };

  const confirmArchive = async () => {
    if (!draft) return;
    const result = await archive.run(() => api.formulas.archive(draft.formula_id));
    setArchiveOpen(false);
    if (result.ok) {
      setDraft(result.value);
      setDirty(false);
      list.reload();
      toast.push({
        tone: "success",
        title: "公式已归档",
        description: `${result.value.name} · 已有修订引用仍按快照读取`,
      });
    } else {
      toast.push({
        tone: "danger",
        title: "归档未完成",
        description: errorMessage(result.error),
      });
    }
  };

  const items = list.data?.items ?? [];
  const missingId = Boolean(
    route.formula && list.data && !isStored && draft?.formula_id !== route.formula,
  );

  return (
    <div className={pageClass}>
      <PageHeader
        title="公式"
        description="编辑当前唯一公式定义，试算单对象，查看保存修订中的引用与命名预设。保存不重算历史轮次。"
        meta={
          <>
            <span>共 {list.data?.total ?? "—"} 个公式</span>
            <span>参数与输出由服务端校验</span>
            {list.data ? <span>读取 {formatDateTime(list.data.refreshed_at)}</span> : null}
          </>
        }
        actions={
          <>
            <IconButton
              icon="refresh"
              label="刷新公式库"
              onClick={list.reload}
              disabled={list.refreshing}
            />
            <Button variant="primary" icon="plus" onClick={requestCreate}>
              新建公式
            </Button>
          </>
        }
      />

      <div className={cx(layoutTwoClass, "max-[1199px]:grid-cols-1")}>
        <aside
          className={cx(
            panelClass,
            "sticky top-0 flex h-[calc(100vh_-_196px)] flex-col self-start overflow-hidden",
            "max-[1199px]:static max-[1199px]:h-auto",
          )}
        >
          <div className="flex items-center justify-between gap-2 border-b border-line px-3.5 py-3">
            <div className={cx(panelTitleClass, "min-w-0 [&_p]:text-micro")}>
              <h2>公式库</h2>
              <p>当前唯一可编辑定义</p>
            </div>
            <span
              className={cx(
                "inline-flex h-5 min-w-[22px] items-center justify-center rounded-full border border-line",
                "bg-panel-subtle px-1.5 font-num text-micro text-muted",
              )}
            >
              {items.length}
            </span>
          </div>
          <div className="border-b border-line px-3 py-2.5">
            <TextInput
              className="h-7 text-meta"
              value={search}
              placeholder="搜索名称或 ID"
              aria-label="搜索公式"
              onChange={(event) => setSearch(event.currentTarget.value)}
            />
          </div>
          {/* 尚无数据时由下方 ErrorState 呈现；已有数据时只用一行提示刷新失败。 */}
          {list.error && list.data ? (
            <button
              className={cx(
                "block w-full border-0 border-b border-warning-border bg-warning-bg px-3 py-[7px]",
                "text-left text-[10.5px] text-warning",
              )}
              type="button"
              onClick={list.reload}
            >
              列表刷新失败 · 点击重试
            </button>
          ) : null}
          <div
            className={cx(
              "flex flex-1 flex-col gap-0.5 overflow-auto p-1.5",
              "max-[1199px]:max-h-[250px] max-[1199px]:flex-none",
            )}
          >
            {draft && !isStored ? (
              <div className={cx(ROW_BASE, ROW_ACTIVE, "cursor-default border-dashed")}>
                <span className="flex min-w-0 items-center gap-1.5">
                  <span className="min-w-0 flex-1 truncate text-body font-semibold text-ink">
                    {draft.name.trim() || "未命名公式"}
                  </span>
                  <StatusPill tone="warning">未保存</StatusPill>
                </span>
                <span className="flex items-center gap-2 text-micro text-muted">
                  <span>{draft.outputs.length} 输出</span>
                  <span>{draft.parameters.length} 参数</span>
                  <span>
                    <code className="font-code text-micro">{shortId(draft.formula_id, 7)}</code>
                  </span>
                </span>
              </div>
            ) : null}

            {list.status === "loading" && !list.data ? (
              <div className="px-2.5 py-3 text-meta text-muted">载入公式库…</div>
            ) : null}
            {list.status === "error" && !list.data ? (
              <div className="p-2.5">
                <ErrorState error={list.error} onRetry={list.reload} />
              </div>
            ) : null}

            {filtered.map((formula) => (
              <button
                key={formula.formula_id}
                type="button"
                className={cx(ROW_BASE, formula.formula_id === selectedId && ROW_ACTIVE)}
                onClick={() => requestSelect(formula.formula_id)}
              >
                <span className="flex min-w-0 items-center gap-1.5">
                  <span className="min-w-0 flex-1 truncate text-body font-semibold text-ink">
                    {formula.name}
                  </span>
                  {formula.formula_id === selectedId ? (
                    <span className="size-[5px] flex-none rounded-full bg-primary" aria-hidden="true" />
                  ) : null}
                  {formula.archived ? <StatusPill tone="muted">已归档</StatusPill> : null}
                </span>
                <span className="flex items-center gap-2 text-micro text-muted">
                  <span>{formula.outputs.length} 输出</span>
                  <span>{formula.parameters.length} 参数</span>
                  <span>
                    <code className="font-code text-micro">{shortId(formula.formula_id, 7)}</code>
                  </span>
                </span>
              </button>
            ))}

            {list.data && filtered.length === 0 && !(draft && !isStored) ? (
              <div className="px-2.5 py-3 text-meta text-muted">没有匹配的公式。</div>
            ) : null}
          </div>
          <div className="border-t border-line px-3.5 py-2 text-micro text-muted">
            {list.data
              ? searchText
                ? `匹配 ${filtered.length} / 共 ${list.data.total} 个`
                : `共 ${list.data.total} 个${list.data.total > items.length ? ` · 显示前 ${items.length} 个` : ""}`
              : "—"}
          </div>
        </aside>

        <section className={panelClass}>
          {!draft ? (
            <div className="px-6 py-12">
              {list.status === "error" && !list.data ? (
                <ErrorState error={list.error} onRetry={list.reload} />
              ) : (
                <EmptyState
                  icon="formula"
                  title={
                    list.status === "loading"
                      ? "正在载入公式库"
                      : missingId
                        ? "公式不在当前列表"
                        : "还没有可编辑的公式"
                  }
                  description={
                    list.status === "loading"
                      ? "读取本机保存的公式定义。"
                      : missingId
                        ? "地址中的公式 ID 不在当前列表；从左侧选择其他公式，或新建一份定义。"
                        : "新建公式后，它会成为当前唯一可编辑定义；保存后可用于节点参数。"
                  }
                  action={
                    list.status === "loading" ? undefined : (
                      <Button variant="primary" icon="plus" onClick={requestCreate}>
                        新建公式
                      </Button>
                    )
                  }
                />
              )}
            </div>
          ) : (
            <>
              <div
                className={cx(
                  panelHeadClass,
                  "items-center max-[1199px]:flex-col max-[1199px]:items-start max-[1199px]:gap-2",
                )}
              >
                <div
                  className={cx(
                    panelTitleClass,
                    "min-w-0",
                    "[&_h2]:flex [&_h2]:flex-wrap [&_h2]:items-center [&_h2]:gap-[7px] [&_h2]:text-[14px]",
                    "[&_p]:flex [&_p]:flex-wrap [&_p]:items-center [&_p]:gap-1 [&_p]:text-micro",
                  )}
                >
                  <h2>
                    {draft.name.trim() || "未命名公式"}
                    {dirty ? <StatusPill tone="warning">未保存</StatusPill> : null}
                    {draft.archived ? <StatusPill tone="muted">已归档</StatusPill> : null}
                  </h2>
                  <p>
                    <IdText value={draft.formula_id} length={12} label="公式 ID" /> ·{" "}
                    {draft.parameters.length} 参数 · {draft.outputs.length} 输出
                  </p>
                </div>
                <div className={cx(panelActionsClass, "max-[1199px]:flex-wrap")}>
                  <Button
                    size="sm"
                    icon="check"
                    onClick={validateDraft}
                    loading={validate.pending}
                    disabled={!canValidate || validate.pending}
                  >
                    校验
                  </Button>
                  <Button
                    variant="primary"
                    size="sm"
                    icon="save"
                    onClick={saveDraft}
                    loading={save.pending}
                    disabled={!canSave || save.pending}
                  >
                    保存定义
                  </Button>
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => setArchiveOpen(true)}
                    disabled={draft.archived || dirty || archive.pending}
                    title={dirty ? "先保存或放弃未保存修改" : undefined}
                  >
                    归档
                  </Button>
                </div>
              </div>

              <Tabs
                items={[
                  { id: "definition", label: "定义" },
                  { id: "trial", label: "试算" },
                  { id: "references", label: "引用", count: references.data?.total },
                  { id: "presets", label: "预设", count: presets.data?.total },
                ]}
                value={tab}
                onChange={(id) => setTab(id as TabId)}
                label="公式编辑分区"
                className="px-3"
              />

              <div className="min-w-0 p-4">
                {save.error || validate.error ? (
                  <div className="mb-3 flex flex-col gap-2">
                    {save.error ? (
                      <ErrorState error={save.error}>
                        <Button size="sm" onClick={save.clear}>
                          关闭
                        </Button>
                      </ErrorState>
                    ) : null}
                    {validate.error ? (
                      <ErrorState error={validate.error}>
                        <Button size="sm" onClick={validate.clear}>
                          关闭
                        </Button>
                      </ErrorState>
                    ) : null}
                  </div>
                ) : null}

                {tab === "definition" ? (
                  <DefinitionTab
                    draft={draft}
                    problem={textProblem}
                    onChange={(next) => {
                      setDraft(next);
                      setDirty(true);
                    }}
                  />
                ) : null}
                {tab === "trial" ? <TrialTab draft={draft} trial={trial} /> : null}
                {tab === "references" ? (
                  <ReferencesTab stored={isStored} references={references} />
                ) : null}
                {tab === "presets" ? (
                  <PresetsTab
                    draft={draft}
                    currentParameters={trial.parameters}
                    stored={isStored}
                    presets={presets}
                    applyParameters={trial.applyParameters}
                    onApplied={() => setTab("trial")}
                  />
                ) : null}
              </div>
            </>
          )}
        </section>
      </div>

      <ConfirmDialog
        open={pendingAction !== null}
        title="放弃未保存的修改？"
        description={
          pendingAction?.kind === "create"
            ? "当前公式的修改尚未保存；新建会丢弃这些修改。"
            : "切换公式会丢弃当前未保存的修改。历史轮次快照不受影响。"
        }
        confirmLabel={pendingAction?.kind === "create" ? "放弃并新建" : "放弃并切换"}
        tone="danger"
        onConfirm={confirmDiscard}
        onCancel={() => setPendingAction(null)}
      />

      <ConfirmDialog
        open={archiveOpen}
        title="归档公式？"
        description={
          draft
            ? `「${draft.name}」将不再出现在可用公式选项中；已保存修订中的引用仍按快照读取，当前没有取消归档接口。`
            : undefined
        }
        confirmLabel="归档"
        tone="danger"
        pending={archive.pending}
        onConfirm={confirmArchive}
        onCancel={() => {
          if (!archive.pending) setArchiveOpen(false);
        }}
      />
    </div>
  );
}
