import { useEffect, useState } from "react";

import type { EntryImpact } from "@/api/workbench";

const EFFECT = {
  created: "新增入口，暂停且未授权",
  updated: "下一轮生效，保留暂停和提交授权状态",
  deleted: "删除入口，中断活动轮次并使未发送计划失效，原单继续核对",
};

export function EntryImpactSummary({ entries, saved = false }: { entries: EntryImpact[]; saved?: boolean }) {
  const title = saved ? "已保存的入口影响" : "保存影响预览";
  return (
    <section aria-label={title} className="space-y-1 border-t bg-muted/40 px-4 py-2 text-xs">
      <h3 className="font-semibold">{title}</h3>
      {entries.length ? (
        <ul className="space-y-1">
          {entries.map((entry) => (
            <li key={JSON.stringify([entry.workflow_id, entry.entry_id])}>
              <span title={`${entry.workflow_id} / ${entry.entry_id}`} className="font-medium">
                {entry.workflow_name} · {entry.entry_name}
              </span>
              <span className="ml-2 text-muted-foreground">{EFFECT[entry.change]}</span>
            </li>
          ))}
        </ul>
      ) : <p>没有受影响的入口。</p>}
      {entries.some(e => e.change === "updated") && (
        <p>已有轮次和计划沿用原修订、公式快照及期限。</p>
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
    return () => { current = false; clearTimeout(timer); };
  }, [load]);
  if (entries) return <EntryImpactSummary entries={entries} />;
  return <p className="border-t px-4 py-2 text-xs text-muted-foreground">{error ? `入口影响预览失败：${error}` : "正在读取受影响入口…"}</p>;
}
