import { NAV, Shell } from "@/components/shell";
import { Toaster } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LiveProvider } from "@/hooks/use-live";
import { useRoute } from "@/hooks/use-route";
import { StatusProvider } from "@/hooks/use-status";
import { ExecutionPage } from "@/pages/execution";
import { FormulasPage } from "@/pages/formulas";
import { PendingPage } from "@/pages/pending";
import { Placeholder } from "@/pages/placeholder";
import { PluginsPage } from "@/pages/plugins";
import { SystemPage } from "@/pages/system";
import { UnitsPage } from "@/pages/units";
import { WorkflowsPage } from "@/pages/workflows";

export function App() {
  const { route, planId } = useRoute();
  return (
    <TooltipProvider>
      <LiveProvider>
        <StatusProvider>
          <Shell route={route}>
            {route === "pending" ? (
              <PendingPage key={planId} planId={planId} />
            ) : route === "plugins" ? (
              <PluginsPage />
            ) : route === "system" ? (
              <SystemPage />
            ) : route === "units" ? (
              <UnitsPage />
            ) : route === "execution" ? (
              <ExecutionPage />
            ) : route === "workflows" ? (
              <WorkflowsPage />
            ) : route === "formulas" ? (
              <FormulasPage />
            ) : (
              <Placeholder title={NAV.find((n) => n.id === route)?.label ?? ""} />
            )}
          </Shell>
        </StatusProvider>
        <Toaster />
      </LiveProvider>
    </TooltipProvider>
  );
}
