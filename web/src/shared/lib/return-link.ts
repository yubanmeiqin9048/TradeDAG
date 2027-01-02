import { useLocation, type RegisteredRouter } from "@tanstack/react-router";

import { shortId } from "./format";
import { parseSearch, stringifySearch } from "./search";

const labels = {
  overview: "总览", execution: "委托与成交", fills: "委托与成交", plans: "委托与成交",
  workflows: "工作流", watchlists: "股票池", formulas: "公式库", backtests: "历史回测", units: "账户账本", plugins: "设置",
};

export function useOrigin() {
  return useLocation({ select: location => location.pathname + stringifySearch({ ...location.search, from: undefined }) });
}

export function returnTarget(router: RegisteredRouter, from: string) {
  if (!from.startsWith("/") || from.startsWith("//") || /[\\#\s]/.test(from)) return;
  const url = new URL(from, "https://workbench.local");
  if (url.searchParams.has("from") || url.pathname !== from.split("?")[0]) return;
  const [parents, params, route] = router.getMatchedRoutes(url.pathname);
  const page = parents[1]?.options.staticData?.page;
  if (!route || !page || params["**"]) return;
  const detail = params.planId ? shortId(params.planId, "P-")
    : params.orderId ? shortId(params.orderId, "O-")
    : params.unitId ? shortId(params.unitId, "U-")
    : params.workflowId ? shortId(params.workflowId, "W-")
    : params.reportId ? shortId(params.reportId, "BT-") : undefined;
  return {
    label: detail ? `${labels[page]} · ${detail}` : labels[page],
    to: url.pathname,
    search: parseSearch(url.search),
  };
}

export function backtestReportReturnTarget(router: RegisteredRouter, from: string | undefined) {
  if (!from) return undefined;
  const target = returnTarget(router, from);
  if (!target) return undefined;
  const [, params, route] = router.getMatchedRoutes(target.to);
  if (route?.id !== "/backtests/$reportId" || !params.reportId) return undefined;
  return { ...target, reportId: params.reportId };
}
