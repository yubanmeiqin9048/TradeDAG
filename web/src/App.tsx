import { Shell, type WorkspaceTab } from "@/components/shell";
import { Toaster } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LiveProvider } from "@/hooks/use-live";
import { useRoute, type ParsedRoute } from "@/hooks/use-route";
import { StatusProvider } from "@/hooks/use-status";
import { UnsavedGuardProvider } from "@/hooks/use-unsaved-guard";
import { ExecutionPage } from "@/pages/execution";
import { FillsPage } from "@/pages/fills";
import { FormulasPage } from "@/pages/formulas";
import { OverviewPage } from "@/pages/overview";
import { PendingPage } from "@/pages/pending";
import { PluginsPage } from "@/pages/plugins";
import { UnitsPage } from "@/pages/units";
import { WorkflowsPage } from "@/pages/workflows";

function workspaceTabs(parsed: ParsedRoute): WorkspaceTab[] | undefined {
  switch (parsed.workspace) {
    case "overview":
    case "desk":
      return undefined;
    case "strategy":
      return [
        { id: "workflows", label: "工作流", href: "#/workflows", active: parsed.route === "workflows" },
        { id: "formulas", label: "公式库", href: "#/formulas", active: parsed.route === "formulas" },
      ];
    case "ledger":
      return [
        {
          id: "units",
          group: "account",
          label: "交易单元",
          href: "#/units",
          active: parsed.route === "units" && parsed.unitsTab === "units",
        },
        {
          id: "unassigned",
          group: "account",
          label: "未分配资产",
          href: "#/units/unassigned",
          active: parsed.route === "units" && parsed.unitsTab === "unassigned",
        },
        {
          id: "fee-rule",
          group: "account",
          label: "交易费率",
          href: "#/units/fee-rule",
          active: parsed.route === "units" && parsed.unitsTab === "fee-rule",
        },
        {
          id: "execution",
          group: "trace",
          label: "原单与核对",
          href: "#/execution",
          active: parsed.route === "execution",
        },
        {
          id: "fills",
          group: "trace",
          label: "成交记录",
          href: "#/fills",
          active: parsed.route === "fills",
        },
      ];
    case "settings":
      return [
        {
          id: "plugins",
          label: "插件与终端",
          href: "#/plugins",
          active: parsed.pluginsTab === "plugins",
        },
        {
          id: "backups",
          label: "数据备份",
          href: "#/plugins/backups",
          active: parsed.pluginsTab === "backups",
        },
      ];
  }
}

export function App() {
  const parsed = useRoute();
  const {
    route,
    planId,
    workflowId,
    runId,
    workflowEdit,
    formulaId,
    unitsTab,
    unitId,
    orderId,
    pluginsTab,
    pluginId,
    filterUnitId,
    filterCycleId,
    filterOrderId,
    pendingFilter,
    executionFilter,
    workflowStatus,
  } = parsed;

  return (
    <TooltipProvider>
      <LiveProvider>
        <StatusProvider>
          <UnsavedGuardProvider>
            <Shell route={route} tabs={workspaceTabs(parsed)} from={parsed.from}>
              {route === "overview" ? (
                <OverviewPage />
              ) : route === "pending" ? (
                <PendingPage planId={planId} initialFilter={pendingFilter} />
              ) : route === "plugins" ? (
                <PluginsPage tab={pluginsTab} pluginId={pluginId} embedded />
              ) : route === "units" ? (
                <UnitsPage tab={unitsTab} unitId={unitId} embedded />
              ) : route === "execution" ? (
                <ExecutionPage
                  orderId={orderId}
                  unitId={filterUnitId}
                  cycleId={filterCycleId}
                  initialFilter={executionFilter}
                />
              ) : route === "fills" ? (
                <FillsPage unitId={filterUnitId} cycleId={filterCycleId} orderId={filterOrderId} />
              ) : route === "workflows" ? (
                <WorkflowsPage
                  workflowId={workflowId}
                  runId={runId}
                  editing={workflowEdit}
                  statusFilter={workflowStatus}
                />
              ) : (
                <FormulasPage formulaId={formulaId} />
              )}
            </Shell>
          </UnsavedGuardProvider>
        </StatusProvider>
        <Toaster />
      </LiveProvider>
    </TooltipProvider>
  );
}
