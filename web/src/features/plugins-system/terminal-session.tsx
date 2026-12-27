import { Plug, RefreshCw, ShieldAlert } from "lucide-react";

import {
  api,
  type CapabilitySummaryView,
  type TerminalCheckView,
  type TerminalSessionStatus,
} from "@/shared/api/resources";
import { ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { StatusDot } from "@/shared/ui/status-dot";
import { toast } from "@/shared/ui/toast";
import { Tip } from "@/shared/ui/tooltip";
import { useAction } from "@/shared/hooks/use-command";
import { beijingDateTime, beijingTime } from "@/shared/lib/format";
import { SERVICE_STATE, type Tone } from "@/shared/lib/labels";
import { cn } from "@/shared/lib/utils";

const CONNECTION_LABELS: Record<TerminalSessionStatus["connection_state"], [string, Tone]> = {
  unselected: ["未选用", "mute"],
  unavailable: ["插件不可用", "fail"],
  offline: ["离线待连接", "mute"],
  reconnecting: ["自动重连中", "warn"],
  connected: ["已连接", "ok"],
  blocked: ["连接或核对受阻", "fail"],
};

const CHECK_LABELS: Record<TerminalCheckView["state"], [string, Tone]> = {
  verified: ["已通过", "ok"],
  failed: ["失败", "fail"],
  unverified: ["未核验", "mute"],
  pending: ["待执行", "warn"],
};

function actionLabelFor(action: TerminalSessionStatus["recovery_action"]): string {
  switch (action) {
    case "check_login":
      return "检查登录后重试";
    case "verify_account":
      return "核验账户后重连";
    case "reconcile":
      return "重新核对";
    default:
      return "连接／重新连接";
  }
}

function blockingGuidanceFor(capability: CapabilitySummaryView): string | null {
  if (capability.plugin_state !== "available") return "请先选用并配置兼容终端插件";
  return null;
}

function CheckRow({ label, check }: { label: string; check: TerminalCheckView }) {
  const [stateLabel, tone] = CHECK_LABELS[check.state];
  return (
    <div
      className={cn(
        "flex flex-col gap-0.5 rounded-md border px-2 py-1.5",
        tone === "fail"
          ? "border-fail-border bg-fail-surface/65"
          : tone === "warn"
            ? "border-warn-border bg-warn-surface/65"
            : "border-border-soft/80 bg-card/60",
      )}
    >
      <div className="flex items-center justify-between gap-2 text-2xs">
        <span className="text-muted-foreground">{label}</span>
        <span
          className={cn(
            "inline-flex items-center gap-1.5 font-medium",
            tone === "fail"
              ? "text-fail-fg"
              : tone === "warn"
                ? "text-warn-fg"
                : tone === "mute"
                  ? "text-muted-foreground"
                  : "text-body",
          )}
        >
          <StatusDot tone={tone} />
          {stateLabel}
        </span>
      </div>
      {check.reason && (
        <p className={cn("text-2xs leading-snug break-words", tone === "fail" ? "text-fail-fg" : "text-faint")}>
          {check.reason}
        </p>
      )}
    </div>
  );
}

export function TerminalSessionBar({
  capability,
  onConnected,
}: {
  capability: CapabilitySummaryView;
  onConnected: () => void;
}) {
  const connect = useAction(api.connectTerminal);
  const session = capability.terminal_session ?? null;
  const sessionReady = capability.plugin_state === "available";
  const reconnecting = session?.connection_state === "reconnecting";
  const canConnect = sessionReady && !connect.pending && !reconnecting;
  const blockingGuidance = blockingGuidanceFor(capability);
  const [connLabel, connTone] = session
    ? CONNECTION_LABELS[session.connection_state]
    : ["会话就绪", "ok" as Tone];
  const buttonLabel = session ? actionLabelFor(session.recovery_action) : "连接／重新连接";
  const ButtonIcon = session?.recovery_action === "reconcile" ? RefreshCw : Plug;

  return (
    <div className="flex flex-col gap-2 rounded-lg bg-inset/60 px-3 py-2">
      <div className="flex flex-col gap-2 @[440px]:flex-row @[440px]:items-center @[440px]:justify-between">
        <div className="flex min-w-0 flex-col gap-0.5">
          <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0.5 text-2xs">
            <span className="font-medium text-foreground">终端运行会话</span>
            {(sessionReady || session) && (
              <span className="inline-flex items-center gap-1.5 text-muted-foreground">
                <StatusDot tone={connTone} />
                {connLabel}
              </span>
            )}
            {capability.checked_at && (
              <Tip content={`最近核验时间：${beijingDateTime(capability.checked_at)}`}>
                <span className="font-mono text-faint">核验于 {beijingTime(capability.checked_at)}</span>
              </Tip>
            )}
          </div>
          {blockingGuidance && (
            <p className={cn("text-2xs leading-relaxed text-muted-foreground")}>
              {blockingGuidance}
            </p>
          )}
        </div>

        <Button
          size="sm"
          className="flex-none self-start @[440px]:self-center"
          variant={canConnect ? "primary" : "secondary"}
          disabled={!canConnect}
          pending={connect.pending || reconnecting}
          pendingText={reconnecting ? "重连中…" : "连接中…"}
          onClick={async () => {
            const result = await connect.run();
            if (result) {
              const [label] = SERVICE_STATE[result.service_state];
              if (result.service_state === "available" && !result.terminal_session?.orders_blocked) {
                toast.success("交易终端已连接", result.reason ?? "连接、账户身份与完整核对通过");
              } else {
                toast.warn(
                  `终端状态：${label}`,
                  result.terminal_session?.recovery_hint ?? result.reason ?? undefined,
                );
              }
            }
            onConnected();
          }}
        >
          {!connect.pending && !reconnecting && <ButtonIcon />}
          {buttonLabel}
        </Button>
      </div>

      {session && (
        <div className="flex flex-col gap-1.5">
          <div className="grid grid-cols-1 gap-1.5 @[480px]:grid-cols-3">
            <CheckRow label="人工登录" check={session.login} />
            <CheckRow label="账户身份" check={session.identity} />
            <CheckRow label="完整核对" check={session.reconciliation} />
          </div>
          {session.orders_blocked && (
            <p className="inline-flex items-start gap-1.5 text-2xs leading-relaxed text-body">
              <ShieldAlert className="mt-0.5 size-3.5 flex-none text-warn" />
              <span>
                完整核对通过前已阻止新委托
                {session.recovery_hint ? `：${session.recovery_hint}` : ""}
              </span>
            </p>
          )}
        </div>
      )}

      <ErrorBanner error={connect.error} />
    </div>
  );
}
