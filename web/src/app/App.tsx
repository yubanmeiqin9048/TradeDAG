import { useQuery } from "@tanstack/react-query";
import { createRootRoute, createRoute, createRouter, Link, Outlet, redirect, useMatch, useMatches, useRouter, type RouterHistory } from "@tanstack/react-router";
import { lazy, Suspense } from "react";

import { QuickPeekProvider } from "@/shared/components/quick-peek";
import { Shell } from "@/shared/components/shell";
import { Toaster } from "@/shared/ui/toast";
import { TooltipProvider } from "@/shared/ui/tooltip";
import { LiveProvider } from "@/shared/hooks/use-live";
import { UnsavedGuardProvider } from "@/shared/hooks/use-unsaved-guard";
import { syncFieldCatalogQueryOptions } from "@/shared/lib/field-catalog";
import { createWorkbenchHistory } from "@/shared/lib/hash-history";
import { backtestReportReturnTarget } from "@/shared/lib/return-link";
import {
  backtestCompareSearch,
  backtestReportSearch,
  commonSearch,
  executionSearch,
  fillsSearch,
  parseSearch,
  plansSearch,
  stringifySearch,
  workflowSearch,
} from "@/shared/lib/search";
import { tabs, workspaces, type Route, type PluginsTab, type UnitsTab } from "@/shared/lib/workspaces";

const root = createRootRoute({
  component: Workbench,
  validateSearch: commonSearch,
  notFoundComponent: () => <div className="p-6">页面不存在。<Link to="/" className="underline">返回总览</Link></div>,
});

const overview = createRoute({
  getParentRoute: () => root, path: "/", staticData: { page: "overview" },
  component: lazy(() => import("@/features/overview/overview-page").then(module => ({ default: module.OverviewPage }))),
});
const execution = createRoute({
  getParentRoute: () => root, path: "execution", staticData: { page: "execution" }, validateSearch: executionSearch,
  component: lazy(() => import("@/features/trading-desk/execution/execution-page").then(module => ({ default: module.ExecutionPage }))),
});
const fills = createRoute({
  getParentRoute: () => root, path: "fills", staticData: { page: "fills" }, validateSearch: fillsSearch,
  component: lazy(() => import("@/features/trading-desk/fills/fills-page").then(module => ({ default: module.FillsPage }))),
});
const plans = createRoute({
  getParentRoute: () => root, path: "plans", staticData: { page: "plans" }, validateSearch: plansSearch,
  component: lazy(() => import("@/features/trading-desk/plans/plans-page").then(module => ({ default: module.PlansPage }))),
});
const workflows = createRoute({
  getParentRoute: () => root, path: "workflows", staticData: { page: "workflows" }, validateSearch: workflowSearch,
  component: lazy(() => import("@/features/workflow-list/workflows-page").then(module => ({ default: module.WorkflowsPage }))),
});
const watchlists = createRoute({
  getParentRoute: () => root, path: "watchlists", staticData: { page: "watchlists" },
  component: lazy(() => import("@/features/watchlists/watchlists-page").then(module => ({ default: module.WatchlistsPage }))),
});
const formulas = createRoute({
  getParentRoute: () => root, path: "formulas", staticData: { page: "formulas" },
  component: lazy(() => import("@/features/formulas/formulas-page").then(module => ({ default: module.FormulasPage }))),
});
const backtests = createRoute({
  getParentRoute: () => root, path: "backtests", staticData: { page: "backtests" },
  component: lazy(() => import("@/features/backtests/backtests-page").then(module => ({ default: module.BacktestsPage }))),
});
const units = createRoute({
  getParentRoute: () => root, path: "units", staticData: { page: "units" },
  component: lazy(() => import("@/features/units-account/units-page").then(module => ({ default: () => <module.UnitsPage embedded /> }))),
});
const plugins = createRoute({
  getParentRoute: () => root, path: "plugins", staticData: { page: "plugins" },
  component: lazy(() => import("@/features/plugins-system/plugins-page").then(module => ({ default: () => <module.PluginsPage embedded /> }))),
});

const order = createRoute({ getParentRoute: () => execution, path: "orders/$orderId" });
const plan = createRoute({ getParentRoute: () => plans, path: "$planId" });
const workflow = createRoute({ getParentRoute: () => workflows, path: "$workflowId" });
const workflowEdit = createRoute({
  getParentRoute: () => workflow,
  path: "edit",
  beforeLoad: ({ params, search }) => {
    throw redirect({ to: "/workflows/$workflowId", params: { workflowId: params.workflowId }, search, replace: true });
  },
});
const workflowRuns = createRoute({ getParentRoute: () => workflow, path: "runs" });
const workflowRun = createRoute({ getParentRoute: () => workflow, path: "runs/$runId" });
const formula = createRoute({ getParentRoute: () => formulas, path: "$formulaId" });
const backtestCompare = createRoute({ getParentRoute: () => backtests, path: "compare", validateSearch: backtestCompareSearch });
const backtestReport = createRoute({ getParentRoute: () => backtests, path: "$reportId", validateSearch: backtestReportSearch });
const unit = createRoute({ getParentRoute: () => units, path: "$unitId" });
const unassigned = createRoute({ getParentRoute: () => units, path: "unassigned", staticData: { tab: "unassigned" } });
const fees = createRoute({ getParentRoute: () => units, path: "fee-rule", staticData: { tab: "fee-rule" } });
const plugin = createRoute({ getParentRoute: () => plugins, path: "items/$pluginId" });
const backups = createRoute({ getParentRoute: () => plugins, path: "backups", staticData: { tab: "backups" } });

const routeTree = root.addChildren([
  overview,
  execution.addChildren([order]),
  fills,
  plans.addChildren([plan]),
  workflows.addChildren([workflow.addChildren([workflowEdit, workflowRuns, workflowRun])]),
  watchlists,
  formulas.addChildren([formula]),
  backtests.addChildren([backtestCompare, backtestReport]),
  units.addChildren([unit, unassigned, fees]),
  plugins.addChildren([plugin, backups]),
]);

export function createWorkbenchRouter(history: RouterHistory = createWorkbenchHistory()) {
  return createRouter({ routeTree, history, parseSearch, stringifySearch, notFoundMode: "root", search: { strict: true } });
}

declare module "@tanstack/react-router" {
  interface Register { router: ReturnType<typeof createWorkbenchRouter> }
  interface StaticDataRouteOption { page?: Route; tab?: UnitsTab | PluginsTab }
}

function Workbench() {
  const catalogQuery = useQuery(syncFieldCatalogQueryOptions());
  const page = useMatches({ select: matches => matches[1]?.staticData.page ?? "overview" });
  const active = useMatches({ select: matches => matches.at(-1)?.staticData.tab }) ?? page;
  const workspace = workspaces[page];
  const router = useRouter();
  const isWorkflowStudio = Boolean(useMatch({ from: "/workflows/$workflowId", shouldThrow: false }));
  const backtestReportMatch = useMatch({ from: "/backtests/$reportId", shouldThrow: false });
  const backtestCompareMatch = useMatch({ from: "/backtests/compare", shouldThrow: false });
  const isBacktestWorkspace = Boolean(backtestReportMatch || backtestCompareMatch);
  const { from } = root.useSearch();
  const shellFrom = backtestCompareMatch && backtestReportReturnTarget(router, from) ? undefined : from;
  const workspaceTabs = workspace === "ledger" || workspace === "orders" || workspace === "settings"
    ? tabs[workspace].map(tab => ({ ...tab, active: tab.id === active })) : undefined;

  return (
    <TooltipProvider>
      <LiveProvider>
        <UnsavedGuardProvider>
          <QuickPeekProvider>
            <Shell route={page} tabs={workspaceTabs} from={shellFrom} immersive={isWorkflowStudio || isBacktestWorkspace}>
              {catalogQuery.isPending ? (
                <div role="status" className="p-6">正在加载工作台目录…</div>
              ) : (
                <Suspense fallback={<div role="status" className="p-6">正在加载页面…</div>}>
                  <Outlet />
                </Suspense>
              )}
            </Shell>
          </QuickPeekProvider>
        </UnsavedGuardProvider>
        <Toaster />
      </LiveProvider>
    </TooltipProvider>
  );
}
