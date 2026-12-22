import { Plug } from "lucide-react";

import { api, type CapabilitySummaryView } from "@/api/resources";
import { ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { StatusDot } from "@/components/ui/status-dot";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { beijingDateTime, beijingTime } from "@/lib/format";
import { SERVICE_STATE } from "@/lib/labels";
import { cn } from "@/lib/utils";

function blockingGuidanceFor(capability: CapabilitySummaryView): string | null {
  if (capability.restart_required) return "终端选择或配置已保存，请重启工作台后再连接";
  if (capability.plugin_state !== "available") return "请先选用并配置兼容终端插件后重启工作台";
  return null;
}

export function TerminalSessionBar({
  capability,
  onConnected,
}: {
  capability: CapabilitySummaryView;
  onConnected: () => void;
}) {
  const connect = useAction(api.connectTerminal);
  const sessionReady = capability.plugin_state === "available";
  const canConnect = !capability.restart_required && sessionReady && !connect.pending;
  const blockingGuidance = blockingGuidanceFor(capability);

  return (
    <div className="flex flex-col gap-2 rounded-lg bg-inset/60 px-3 py-2">
      <div className="flex flex-col gap-2 @[440px]:flex-row @[440px]:items-center @[440px]:justify-between">
        <div className="flex min-w-0 flex-col gap-0.5">
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-2xs">
            <span className="font-medium text-foreground">终端运行会话</span>
            {sessionReady && (
              <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                <StatusDot tone="ok" />
                会话就绪
              </span>
            )}
            {capability.checked_at && (
              <Tip content={`最近核验时间：${beijingDateTime(capability.checked_at)}`}>
                <span className="font-mono text-faint">核验于 {beijingTime(capability.checked_at)}</span>
              </Tip>
            )}
          </div>
          {blockingGuidance && (
            <p className={cn("text-2xs leading-relaxed", capability.restart_required ? "text-body" : "text-muted-foreground")}>
              {blockingGuidance}
            </p>
          )}
        </div>

        <Button
          size="sm"
          className="flex-none self-start @[440px]:self-center"
          variant={canConnect ? "primary" : "secondary"}
          disabled={!canConnect}
          pending={connect.pending}
          pendingText="连接中…"
          onClick={async () => {
            const result = await connect.run();
            if (result) {
              const [label] = SERVICE_STATE[result.service_state];
              if (result.service_state === "available") {
                toast.success("交易终端已连接", result.reason ?? "连接与账户身份核验通过");
              } else {
                toast.warn(`终端状态：${label}`, result.reason ?? undefined);
              }
              onConnected();
            }
          }}
        >
          {!connect.pending && <Plug />}
          连接／重新连接
        </Button>
      </div>

      <ErrorBanner error={connect.error} />
    </div>
  );
}
