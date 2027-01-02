import { useMatch, useNavigate, useRouter, useSearch } from "@tanstack/react-router";

import { backtestReportReturnTarget } from "@/shared/lib/return-link";
import { backtestReportSearch, commonSearch } from "@/shared/lib/search";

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
  const router = useRouter();
  const { from } = useSearch({ from: "__root__" });
  const reportMatch = useMatch({ from: "/backtests/$reportId", shouldThrow: false });
  const compareMatch = useMatch({ from: "/backtests/compare", shouldThrow: false });
  const reportId = reportMatch?.params.reportId;

  if (compareMatch) {
    const compareIds = parseCompareIds(compareMatch.search.ids);
    const reportReturn = backtestReportReturnTarget(router, from);
    return (
      <BacktestCompareView
        key={compareIds.join(",")}
        comparisonIds={compareIds}
        initialBenchmark={compareMatch.search.benchmark}
        activeTab={compareMatch.search.tab ?? "performance"}
        backLabel={reportReturn ? "返回报告" : "返回报告列表"}
        onBack={() => {
          if (reportReturn) {
            void navigate({
              to: "/backtests/$reportId",
              params: { reportId: reportReturn.reportId },
              search: {
                ...commonSearch(reportReturn.search),
                ...backtestReportSearch(reportReturn.search),
                from: undefined,
              },
            });
            return;
          }
          void navigate({ to: "/backtests" });
        }}
      />
    );
  }

  if (reportId) {
    return <BacktestReportDetailView reportId={reportId} />;
  }

  return (
    <BacktestReportListView
      onCompare={(ids) =>
        void navigate({
          to: "/backtests/compare",
          search: { ids: ids.join(",") },
        })
      }
    />
  );
}
