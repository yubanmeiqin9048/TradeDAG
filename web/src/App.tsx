import { useQuery } from "@tanstack/react-query";
import { createRootRoute, createRoute, createRouter, Link, Outlet, useMatch, useMatches, type RouterHistory } from "@tanstack/react-router";
import { lazy, Suspense } from "react";

import { QuickPeekProvider } from "@/components/quick-peek";
import { Shell } from "@/components/shell";
import { Toaster } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LiveProvider } from "@/hooks/use-live";
import { UnsavedGuardProvider } from "@/hooks/use-unsaved-guard";
import { fieldCatalogQueryOptions } from "@/lib/field-catalog";
import { createWorkbenchHistory } from "@/lib/hash-history";
import { commonSearch, executionSearch, fillsSearch, parseSearch, plansSearch, stringifySearch, workflowSearch } from "@/lib/search";
import { tabs, workspaces, type Route, type PluginsTab, type UnitsTab } from "@/lib/workspaces";

const root = createRootRoute({
  component: Workbench,
  validateSearch: commonSearch,
  notFoundComponent: () => <div className="p-6">页面不存在。<Link to="/" className="underline">返回总览</Link></div>,
});

const overview = createRoute({
  getParentRoute: () => root, path: "/", staticData: { page: "overview" },
  component: lazy(() => import("@/pages/overview").then(module => ({ default: module.OverviewPage }))),
});
const execution = createRoute({
  getParentRoute: () => root, path: "execution", staticData: { page: "execution" }, validateSearch: executionSearch,
  component: lazy(() => import("@/pages/execution").then(module => ({ default: module.ExecutionPage }))),
});
const fills = createRoute({
  getParentRoute: () => root, path: "fills", staticData: { page: "fills" }, validateSearch: fillsSearch,
  component: lazy(() => import("@/pages/fills").then(module => ({ default: module.FillsPage }))),
});
const plans = createRoute({
  getParentRoute: () => root, path: "plans", staticData: { page: "plans" }, validateSearch: plansSearch,
  component: lazy(() => import("@/pages/plans").then(module => ({ default: module.PlansPage }))),
});
const workflows = createRoute({
  getParentRoute: () => root, path: "workflows", staticData: { page: "workflows" }, validateSearch: workflowSearch,
  component: lazy(() => import("@/pages/workflows").then(module => ({ default: module.WorkflowsPage }))),
});
const watchlists = createRoute({
  getParentRoute: () => root, path: "watchlists", staticData: { page: "watchlists" },
  component: lazy(() => import("@/pages/watchlists").then(module => ({ default: module.WatchlistsPage }))),
});
const formulas = createRoute({
  getParentRoute: () => root, path: "formulas", staticData: { page: "formulas" },
  component: lazy(() => import("@/pages/formulas").then(module => ({ default: module.FormulasPage }))),
});
const backtests = createRoute({
  getParentRoute: () => root, path: "backtests", staticData: { page: "backtests" },
  component: lazy(() => import("@/pages/backtests").then(module => ({ default: module.BacktestsPage }))),
});
const units = createRoute({
  getParentRoute: () => root, path: "units", staticData: { page: "units" },
  component: lazy(() => import("@/pages/units").then(module => ({ default: () => <module.UnitsPage embedded /> }))),
});
const plugins = createRoute({
  getParentRoute: () => root, path: "plugins", staticData: { page: "plugins" },
  component: lazy(() => import("@/pages/plugins").then(module => ({ default: () => <module.PluginsPage embedded /> }))),
});

const order = createRoute({ getParentRoute: () => execution, path: "orders/$orderId" });
const plan = createRoute({ getParentRoute: () => plans, path: "$planId" });
const workflow = createRoute({ getParentRoute: () => workflows, path: "$workflowId" });
const workflowEdit = createRoute({ getParentRoute: () => workflow, path: "edit" });
const workflowRuns = createRoute({ getParentRoute: () => workflow, path: "runs" });
const workflowRun = createRoute({ getParentRoute: () => workflow, path: "runs/$runId" });
const formula = createRoute({ getParentRoute: () => formulas, path: "$formulaId" });
const backtestReport = createRoute({ getParentRoute: () => backtests, path: "$reportId" });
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
  backtests.addChildren([backtestReport]),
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
  const catalogQuery = useQuery(fieldCatalogQueryOptions());
  const page = useMatches({ select: matches => matches[1]?.staticData.page ?? "overview" });
  const active = useMatches({ select: matches => matches.at(-1)?.staticData.tab }) ?? page;
  const workspace = workspaces[page];
  const isWorkflowStudio = Boolean(useMatch({ from: "/workflows/$workflowId", shouldThrow: false }));
  const { from } = root.useSearch();
  const workspaceTabs = workspace === "ledger" || workspace === "orders" || workspace === "settings"
    ? tabs[workspace].map(tab => ({ ...tab, active: tab.id === active })) : undefined;

  return (
    <TooltipProvider>
      <LiveProvider>
        <UnsavedGuardProvider>
          <QuickPeekProvider>
            <Shell route={page} tabs={workspaceTabs} from={from} immersive={isWorkflowStudio}>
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
