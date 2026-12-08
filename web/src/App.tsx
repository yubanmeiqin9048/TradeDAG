import { NAV, Shell } from "@/components/shell";
import { Toaster } from "@/components/ui/toast";
import { TooltipProvider } from "@/components/ui/tooltip";
import { LiveProvider } from "@/hooks/use-live";
import { useRoute } from "@/hooks/use-route";
import { StatusProvider } from "@/hooks/use-status";
import { UnsavedGuardProvider } from "@/hooks/use-unsaved-guard";
import { DeskPage } from "@/pages/desk";
import { LedgerPage } from "@/pages/ledger";
import { Placeholder } from "@/pages/placeholder";
import { StudioPage } from "@/pages/studio";
import { SystemPage } from "@/pages/system";

export function App() {
  const {
    route,
    deskTab,
    ledgerTab,
    studioTab,
    systemTab,
    planId,
    workflowId,
    runId,
    workflowEdit,
    formulaId,
    unitId,
    orderId,
    pluginId,
  } = useRoute();

  return (
    <TooltipProvider>
      <LiveProvider>
        <StatusProvider>
          <UnsavedGuardProvider>
            <Shell route={route}>
              {route === "desk" ? (
                <DeskPage tab={deskTab} planId={planId} orderId={orderId} runId={runId} />
              ) : route === "ledger" ? (
                <LedgerPage tab={ledgerTab} unitId={unitId} orderId={orderId} />
              ) : route === "studio" ? (
                <StudioPage
                  tab={studioTab}
                  workflowId={workflowId}
                  runId={runId}
                  workflowEdit={workflowEdit}
                  formulaId={formulaId}
                />
              ) : route === "settings" ? (
                <SystemPage tab={systemTab} pluginId={pluginId} />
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
