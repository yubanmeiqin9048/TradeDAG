import { useMatch } from "@tanstack/react-router";

import { BacktestReportDetailView } from "./backtests/report-detail";
import { BacktestReportListView } from "./backtests/report-list";

export function BacktestsPage() {
  const reportMatch = useMatch({ from: "/backtests/$reportId", shouldThrow: false });
  const reportId = reportMatch?.params.reportId;

  if (reportId) {
    return <BacktestReportDetailView reportId={reportId} />;
  }

  return <BacktestReportListView />;
}
