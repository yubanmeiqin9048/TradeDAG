/**
 * 终端接入会话内嵌条：直接嵌在插件页「终端接入」能力与当前终端插件内，
 * 彻底终结原先「去插件页配参数 → 去插件页选能力 → 去系统页点连接」的多处折返跑。
 */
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

  const guidance = capability.restart_required
    ? "终端插件选择或配置已保存，请重启工作台后再连接"
    : !sessionReady
      ? "当前未建立可用终端会话，请先选用并配置兼容终端插件后重启工作台"
      : "人工启动并登录交易终端后，在此一键连接并核验原账户身份";

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border-soft bg-inset/60 px-3.5 py-2.5">
      <div className="flex flex-col gap-2.5 @[480px]:flex-row @[480px]:items-center @[480px]:justify-between">
        <div className="flex min-w-0 flex-col gap-0.5">
          <div className="flex flex-wrap items-center gap-2 text-2xs">
            <span className="font-semibold text-foreground">终端运行会话</span>
            {sessionReady && (
              <span className="inline-flex items-center gap-1.5 font-medium text-muted-foreground">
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
          <p className={cn("text-2xs leading-relaxed", capability.restart_required ? "text-warn-fg" : "text-muted-foreground")}>
            {guidance}
          </p>
        </div>

        <Button
          size="sm"
          className="self-start @[480px]:self-center"
          variant={canConnect ? "primary" : "secondary"}
          disabled={!canConnect}
          pending={connect.pending}
          pendingText="连接中…"
          onClick={async () => {
            const result = await connect.run();
            if (result) {
              const [label] = SERVICE_STATE[result.state];
              if (result.state === "available") {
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
