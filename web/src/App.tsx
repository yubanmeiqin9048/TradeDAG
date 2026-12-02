import { NAV, Shell } from "@/components/shell";
import { LiveProvider } from "@/hooks/use-live";
import { useRoute } from "@/hooks/use-route";
import { ExecutionPage } from "@/pages/execution";
import { FormulasPage } from "@/pages/formulas";
import { PendingPage } from "@/pages/pending";
import { Placeholder } from "@/pages/placeholder";
import { SystemPage } from "@/pages/system";
import { UnitsPage } from "@/pages/units";
import { WorkflowsPage } from "@/pages/workflows";

export function App() {
  const { route, planId, orderId } = useRoute();
  return (
    <LiveProvider>
      <Shell route={route}>
        {route === "pending" ? (
          <PendingPage key={planId} planId={planId} />
        ) : route === "system" ? (
          <SystemPage />
        ) : route === "units" ? (
          <UnitsPage />
        ) : route === "execution" ? (
          <ExecutionPage key={orderId} orderId={orderId} />
        ) : route === "workflows" ? (
          <WorkflowsPage />
        ) : route === "formulas" ? (
          <FormulasPage />
        ) : (
          <Placeholder title={NAV.find((n) => n.id === route)?.label ?? ""} />
        )}
      </Shell>
    </LiveProvider>
  );
}
