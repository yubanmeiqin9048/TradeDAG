import { AlertTriangle, CheckCircle2, ChevronDown, Info, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";

import type { EntryImpact } from "@/api/workbench";
import { Badge } from "@/components/ui/badge";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

const EFFECT = {
  created: "新增入口，默认暂停且禁止提交",
  updated: "下一轮生效，保留暂停状态和提交许可",
  deleted: "删除入口，中断活动轮次并使未发送计划失效，原单继续核对",
};

const CHANGE_BADGE = {
  created: ["新增", "live"],
  updated: ["更新", "mute"],
  deleted: ["删除", "fail"],
} as const;

/** 将受影响入口列表浓缩为工具条胶囊文案，优先暴露删除风险。 */
export function summarizeEntryImpact(entries: EntryImpact[]): string {
  if (!entries.length) return "无入口影响";
  let deleted = 0;
  let created = 0;
  let updated = 0;
  for (const entry of entries) {
    if (entry.change === "deleted") deleted += 1;
    else if (entry.change === "created") created += 1;
    else updated += 1;
  }
  const kinds = [deleted > 0, created > 0, updated > 0].filter(Boolean).length;
  if (kinds === 1) {
    if (deleted) return `删除 ${deleted} 入口`;
    if (created) return `新增 ${created} 入口`;
    return `更新 ${updated} 入口`;
  }
  const parts: string[] = [];
  if (deleted) parts.push(`删 ${deleted}`);
  if (created) parts.push(`增 ${created}`);
  if (updated) parts.push(`改 ${updated}`);
  return parts.join(" / ");
}

export function EntryImpactSummary({ entries, saved = false }: { entries: EntryImpact[]; saved?: boolean }) {
  const title = saved ? "已保存的入口影响" : "保存影响预览";
  const Icon = saved ? CheckCircle2 : Info;
  return (
    <section
      aria-label={title}
      className={cn(
        "flex flex-none flex-wrap items-center gap-x-3.5 gap-y-1.5 border-b px-4 py-2 text-xs",
        saved ? "border-ok/20 bg-ok/[.06]" : "border-info/20 bg-info/[.06]",
      )}
    >
      <h3 className={cn("flex flex-none items-center gap-1.5 font-semibold", saved ? "text-ok-fg" : "text-info")}>
        <Icon aria-hidden className="size-3.5" />
        {title}
      </h3>
      {entries.length ? (
        <ul className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1">
          {entries.map((entry) => {
            const [badgeLabel, badgeTone] = CHANGE_BADGE[entry.change];
            return (
              <li key={JSON.stringify([entry.workflow_id, entry.entry_id])} className="flex items-center gap-1.5">
                <Badge tone={badgeTone}>{badgeLabel}</Badge>
                <Tip content={`${entry.workflow_id} / ${entry.entry_id}`}>
                  <span className="font-medium">
                    {entry.workflow_name} · {entry.entry_name}
                  </span>
                </Tip>
                <span className="text-2xs text-muted-foreground">{EFFECT[entry.change]}</span>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="text-2xs text-muted-foreground">没有受影响的入口。</p>
      )}
      {entries.some((e) => e.change === "updated") && (
        <p className="text-2xs text-faint">已有轮次和计划沿用原修订、公式快照及期限。</p>
      )}
    </section>
  );
}

/** 随草稿预览，先前草稿的迟到结果不能覆盖当前列表。保存回执使用写事务内的实际范围。 */
export function EntryImpactPreview({ load }: { load: () => Promise<EntryImpact[]> }) {
  const [entries, setEntries] = useState<EntryImpact[]>();
  const [error, setError] = useState<string>();
  useEffect(() => {
    let current = true;
    setEntries(undefined);
    setError(undefined);
    const timer = setTimeout(async () => {
      try {
        const preview = await load();
        if (current) setEntries(preview);
      } catch (cause) {
        if (current) setError(cause instanceof Error ? cause.message : "读取失败");
      }
    }, 200);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [load]);
  if (entries) return <EntryImpactSummary entries={entries} />;
  if (error) {
    return (
      <p className="flex-none border-b border-warn/25 bg-warn/8 px-4 py-2 text-2xs text-warn-fg">
        入口影响预览失败：{error}
      </p>
    );
  }
  return (
    <div className="flex flex-none items-center gap-2.5 border-b bg-inset/50 px-4 py-2 text-2xs text-faint">
      <Skeleton className="h-3.5 w-24" />
      <span>正在读取受影响入口…</span>
    </div>
  );
}

/**
 * 零位移入口影响胶囊（Popover）：内嵌在固定高度工具条内展示影响摘要，
 * 点击按需浮层查看各入口明细，避免编辑期间插入横条造成画布与检查器上下跳动。
 * 连续编辑时保留上一次成功预览直到新结果到达，防止闪烁。
 */
export function EntryImpactPopover({
  load,
  savedEntries,
}: {
  /** 草稿存在有效结构修改时传入预览加载函数；为空时不发预览请求。 */
  load?: () => Promise<EntryImpact[]>;
  /** 保存完成后且草稿未再修改时展示的写事务回执。 */
  savedEntries?: EntryImpact[];
}) {
  const [entries, setEntries] = useState<EntryImpact[]>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>();

  useEffect(() => {
    if (!load) {
      setEntries(undefined);
      setLoading(false);
      setError(undefined);
      return;
    }
    let current = true;
    setLoading(true);
    setError(undefined);
    const timer = setTimeout(async () => {
      try {
        const preview = await load();
        if (current) {
          setEntries(preview);
          setLoading(false);
        }
      } catch (cause) {
        if (current) {
          setError(cause instanceof Error ? cause.message : "读取失败");
          setLoading(false);
        }
      }
    }, 200);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [load]);

  const isPreview = !!load;
  const isSaved = !isPreview && !!savedEntries;
  if (!isPreview && !isSaved) return null;

  const list = isSaved ? savedEntries : entries;
  const hasDelete = !!list?.some((e) => e.change === "deleted");
  const title = isSaved ? "已保存的入口影响" : "保存影响预览";
  const summaryText = list ? summarizeEntryImpact(list) : undefined;

  const triggerLabel = isSaved
    ? `已保存 · ${summaryText}`
    : error && !list
      ? "影响预览失败"
      : summaryText
        ? list && list.length > 0
          ? `保存影响 · ${summaryText}`
          : summaryText
        : "影响计算中…";

  const TriggerIcon = isSaved
    ? CheckCircle2
    : error || hasDelete
      ? AlertTriangle
      : loading && !list
        ? Loader2
        : Info;

  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          className={cn(
            "inline-flex h-6 flex-none items-center gap-1 rounded-md border px-2 text-2xs font-medium whitespace-nowrap transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
            isSaved
              ? "border-ok/30 bg-ok/[.08] text-ok-fg hover:bg-ok/15"
              : error
                ? "border-warn/35 bg-warn/10 text-warn-fg hover:bg-warn/15"
                : hasDelete
                  ? "border-destructive/35 bg-destructive/10 text-fail-fg hover:bg-destructive/15"
                  : list && list.length > 0
                    ? "border-info/30 bg-info/[.08] text-info hover:bg-info/15"
                    : "border-border bg-inset/70 text-muted-foreground hover:bg-overlay/[.04] hover:text-foreground",
          )}
        >
          <TriggerIcon aria-hidden className={cn("size-3 flex-none", loading && !list && "animate-spin")} />
          <span>{triggerLabel}</span>
          <ChevronDown aria-hidden className="size-3 flex-none opacity-70" />
        </button>
      </PopoverTrigger>
      <PopoverContent align="end" className="w-[min(440px,90vw)] p-0">
        <section aria-label={title}>
          <header
            className={cn(
              "flex items-center justify-between gap-2 border-b px-3.5 py-2.5 text-xs",
              isSaved
                ? "border-ok/20 bg-ok/[.06]"
                : hasDelete
                  ? "border-destructive/20 bg-destructive/[.06]"
                  : "border-border-soft bg-inset/50",
            )}
          >
            <h3
              className={cn(
                "flex items-center gap-1.5 font-semibold",
                isSaved ? "text-ok-fg" : hasDelete ? "text-fail-fg" : "text-info",
              )}
            >
              <TriggerIcon aria-hidden className="size-3.5" />
              {title}
            </h3>
            <span className="font-mono text-2xs text-faint">
              {loading && list ? "更新中…" : list && list.length > 0 ? `${list.length} 个入口` : ""}
            </span>
          </header>

          <div className="max-h-72 overflow-y-auto">
            {error && (
              <p className="border-b border-warn/25 bg-warn/8 px-3.5 py-2 text-2xs text-warn-fg">
                入口影响预览失败：{error}
              </p>
            )}
            {!list && !error ? (
              <div className="flex items-center gap-2.5 px-3.5 py-3 text-2xs text-faint">
                <Skeleton className="h-3.5 w-24" />
                <span>正在读取受影响入口…</span>
              </div>
            ) : list && list.length > 0 ? (
              <ul className="divide-y divide-border-soft">
                {list.map((entry) => {
                  const [badgeLabel, badgeTone] = CHANGE_BADGE[entry.change];
                  return (
                    <li key={JSON.stringify([entry.workflow_id, entry.entry_id])} className="px-3.5 py-2.5">
                      <div className="flex items-center gap-1.5 text-xs">
                        <Badge tone={badgeTone}>{badgeLabel}</Badge>
                        <Tip content={`${entry.workflow_id} / ${entry.entry_id}`}>
                          <span className="min-w-0 truncate font-medium">
                            {entry.workflow_name} · {entry.entry_name}
                          </span>
                        </Tip>
                      </div>
                      <p
                        className={cn(
                          "mt-1 text-2xs leading-relaxed",
                          entry.change === "deleted" ? "text-fail-fg" : "text-muted-foreground",
                        )}
                      >
                        {EFFECT[entry.change]}
                      </p>
                    </li>
                  );
                })}
              </ul>
            ) : (
              !error && <p className="px-3.5 py-3 text-2xs text-muted-foreground">没有受影响的入口。</p>
            )}
          </div>

          {list?.some((e) => e.change === "updated") && (
            <p className="border-t border-border-soft bg-inset/50 px-3.5 py-2 text-2xs text-faint">
              已有轮次和计划沿用原修订、公式快照及期限。
            </p>
          )}
        </section>
      </PopoverContent>
    </Popover>
  );
}
