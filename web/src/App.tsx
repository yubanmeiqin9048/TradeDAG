import { NAV, Shell } from "@/components/shell";
import { Toaster } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LiveProvider } from "@/hooks/use-live";
import { useRoute } from "@/hooks/use-route";
import { UnsavedGuardProvider } from "@/hooks/use-unsaved-guard";
import { StatusProvider } from "@/hooks/use-status";
import { ExecutionPage } from "@/pages/execution";
import { FormulasPage } from "@/pages/formulas";
import { PendingPage } from "@/pages/pending";
import { Placeholder } from "@/pages/placeholder";
import { PluginsPage } from "@/pages/plugins";
import { UnitsPage } from "@/pages/units";
import { WorkflowsPage } from "@/pages/workflows";

export function App() {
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
  } = useRoute();

  return (
    <TooltipProvider>
      <LiveProvider>
        <StatusProvider>
          <UnsavedGuardProvider>
            <Shell route={route}>
              {route === "pending" ? (
                <PendingPage key={planId} planId={planId} />
              ) : route === "plugins" ? (
                <PluginsPage tab={pluginsTab} pluginId={pluginId} />
              ) : route === "units" ? (
                <UnitsPage tab={unitsTab} unitId={unitId} />
              ) : route === "execution" ? (
                <ExecutionPage orderId={orderId} />
              ) : route === "workflows" ? (
                <WorkflowsPage workflowId={workflowId} runId={runId} editing={workflowEdit} />
              ) : route === "formulas" ? (
                <FormulasPage formulaId={formulaId} />
              ) : (
                <Placeholder title={NAV.find((n) => n.id === route)?.label ?? ""} />
              )}
            </Shell>
          </UnsavedGuardProvider>
        </StatusProvider>
        <Toaster />
      </LiveProvider>
    </TooltipProvider>
  );
}
