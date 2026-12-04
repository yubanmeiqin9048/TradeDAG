import { CheckCircle2, Info } from "lucide-react";
import { useEffect, useState } from "react";

import type { EntryImpact } from "@/api/workbench";
import { Badge } from "@/components/ui/badge";
import { Skeleton } from "@/components/ui/skeleton";
import { Tip } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

const EFFECT = {
  created: "新增入口，暂停且未授权",
  updated: "下一轮生效，保留暂停和提交授权状态",
  deleted: "删除入口，中断活动轮次并使未发送计划失效，原单继续核对",
};

const CHANGE_BADGE = {
  created: ["新增", "live"],
  updated: ["更新", "mute"],
  deleted: ["删除", "fail"],
} as const;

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
