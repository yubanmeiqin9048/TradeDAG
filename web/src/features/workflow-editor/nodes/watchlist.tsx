import { Link } from "@tanstack/react-router";
import { Bookmark } from "lucide-react";

import { watchlistLabel } from "../lib/node-summary-helpers";
import { Empty, Field, Section, Select } from "../inspector-primitives";
import type { NodeDescriptor, NodeInspectorProps } from "./types";

function WatchlistInspector({ config: c, onChange, catalog }: NodeInspectorProps<"watchlist">) {
  const list = catalog.watchlists ?? [];
  return (
    <Section title="目标股票池" aside={list.length ? `共 ${list.length} 个` : undefined}>
      <Field label="选择股票池" tip="读取当前有效成员和入池快照。当日有效池按北京时间自然日清空。">
        {list.length ? (
          <Select
            ariaLabel="目标股票池"
            value={c.watchlist_id}
            placeholder="请选择股票池…"
            options={list.map((w) => [
              w.watchlist_id,
              `${w.name}（${w.lifetime === "trading_day" ? "当日有效" : "长期有效"} · ${w.member_count} 只）`,
            ])}
            onChange={(watchlist_id) => onChange({ ...c, watchlist_id })}
          />
        ) : (
          <Empty>
            尚无股票池，请先在{" "}
            <Link to="/watchlists" className="underline">
              股票池管理
            </Link>{" "}
            创建
          </Empty>
        )}
      </Field>
    </Section>
  );
}

export const watchlistDescriptor: NodeDescriptor<"watchlist"> = {
  kind: "watchlist",
  visual: {
    icon: Bookmark,
    tone: "bg-node-fetch-bg text-node-fetch-fg ring-node-fetch-ring",
  },
  summary(c, catalog) {
    if (!c.watchlist_id.trim()) return "未选股票池";
    return watchlistLabel(c.watchlist_id, catalog);
  },
  summaryLines(c, catalog) {
    const missing = !c.watchlist_id.trim();
    return {
      primary: missing ? "未选股票池" : watchlistLabel(c.watchlist_id, catalog),
      secondary: missing ? undefined : "读取当前成员及入池快照",
      unconfigured: missing,
    };
  },
  Inspector: WatchlistInspector,
};
