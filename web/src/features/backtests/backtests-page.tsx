import { useLocation, useMatch, useNavigate } from "@tanstack/react-router";
import { useState } from "react";

import { BacktestCompareView } from "./compare-view";
import { MAX_COMPARE } from "./helpers";
import { BacktestReportDetailView } from "./report-detail";
import { BacktestReportListView } from "./report-list";

function parseCompareIds(raw: string | undefined): string[] {
  if (!raw) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const part of raw.split(",")) {
    const id = part.trim();
    if (id && !seen.has(id) && out.length < MAX_COMPARE) {
      seen.add(id);
      out.push(id);
    }
  }
  return out;
}

export function BacktestsPage() {
  const navigate = useNavigate();
  const reportMatch = useMatch({ from: "/backtests/$reportId", shouldThrow: false });
  const compareMatch = useMatch({ from: "/backtests/compare", shouldThrow: false });
  const restoredIds = useLocation({
    select: (l) => {
      const raw = l.state.compareIds;
      return Array.isArray(raw) ? raw.filter((x): x is string => typeof x === "string") : [];
    },
  });
  const reportId = reportMatch?.params.reportId;

  const [selectedIds, setSelectedIds] = useState<string[]>(restoredIds);

  if (compareMatch) {
    const compareIds = parseCompareIds(compareMatch.search.ids);
    return (
      <BacktestCompareView
        key={compareIds.join(",")}
        comparisonIds={compareIds}
        initialBenchmark={compareMatch.search.benchmark}
        activeTab={compareMatch.search.tab ?? "performance"}
        onBack={() => {
          setSelectedIds(compareIds);
          void navigate({
            to: "/backtests",
            state: (prev) => ({ ...prev, compareIds }),
          });
        }}
      />
    );
  }

  if (reportId) {
    return <BacktestReportDetailView reportId={reportId} />;
  }

  return (
    <BacktestReportListView
      selectedIds={selectedIds}
      onSelectedIdsChange={setSelectedIds}
      onCompare={(ids) =>
        void navigate({
          to: "/backtests/compare",
          search: { ids: ids.join(",") },
        })
      }
    />
  );
}
