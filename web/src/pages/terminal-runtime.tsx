/**
 * 交易终端运行区：展示本次启动生效的终端插件状态并提供“连接／重新连接”操作；
 * 终端插件的选择与参数配置统一在通用“插件”页面（#/plugins）维护。
 */
import { ArrowUpRight, CheckCircle2, Plug, RefreshCw, Terminal } from "lucide-react";

import { api, type TerminalRuntimeView } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { beijingDateTime, beijingTime } from "@/lib/format";
import { SERVICE_STATE } from "@/lib/labels";
import { cn } from "@/lib/utils";

export function TerminalRuntimeCard({ onStateChange }: { onStateChange?: () => void } = {}) {
  const poll = usePoll((signal) => api.terminal(signal), [], { topics: ["status"] });
  const view = poll.data;
  const state = view ? SERVICE_STATE[view.state] : undefined;
  const initialLoading = poll.loading && !view;

  const accentClass = !view
    ? "bg-border"
    : view.state === "failed"
      ? "bg-destructive"
      : view.restart_required || view.state === "limited"
        ? "bg-warn"
        : view.state === "available"
          ? "bg-ok"
          : "bg-border";

  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <div aria-hidden className={cn("h-[3px] flex-none transition-colors", accentClass)} />
      <CardHeader
        title={
          <>
            <Terminal aria-hidden className="size-3.5 text-muted-foreground" />
            <span>交易终端运行</span>
            {view?.restart_required && <Badge tone="warn">待重启</Badge>}
          </>
        }
        hint="人工启动并登录终端后点击连接；插件选择与配置在插件页维护"
        aside={
          <div className="flex items-center gap-2">
            {view?.checked_at && (
              <Tip content={`最近核验时间：${beijingDateTime(view.checked_at)}`}>
                <span className="font-mono text-2xs text-faint">核验于 {beijingTime(view.checked_at)}</span>
              </Tip>
            )}
            {state && (
              <Badge tone={state[1]} dot>
                {state[0]}
              </Badge>
            )}
          </div>
        }
      />

      {poll.error && view && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          className="mx-4 mt-3"
          action={
            <Button size="sm" variant="secondary" onClick={poll.refresh}>
              <RefreshCw />
              重试读取
            </Button>
          }
        >
          {poll.error.problem.message}
        </Banner>
      )}

      {initialLoading ? (
        <TerminalRuntimeSkeleton />
      ) : view ? (
        <TerminalRuntimeBody
          view={view}
          onConnected={() => {
            poll.refresh();
            onStateChange?.();
          }}
        />
      ) : (
        <EmptyState
          compact
          tone="warn"
          title="读取交易终端运行状态失败"
          description={poll.error?.problem.message ?? "未能获取终端运行会话状态，请重试"}
          action={
            <Button size="sm" variant="secondary" onClick={poll.refresh}>
              <RefreshCw />
              重试读取
            </Button>
          }
        />
      )}
    </Card>
  );
}

function TerminalRuntimeSkeleton() {
  return (
    <div className="flex flex-col gap-3 px-4 py-3.5">
      <div className="flex items-center justify-between gap-2">
        <Skeleton className="h-4 w-40" />
        <Skeleton className="h-7 w-24" />
      </div>
      <Skeleton className="h-3.5 w-64" />
    </div>
  );
}

function TerminalRuntimeBody({ view, onConnected }: { view: TerminalRuntimeView; onConnected: () => void }) {
  const connect = useAction(api.connectTerminal);
  const canConnect = !view.restart_required && view.session_ready && !connect.pending;

  const actionNote = view.restart_required
    ? "配置或插件选择已变更，请重启工作台后再连接"
    : !view.session_ready
      ? "当前未建立可用终端会话，请先在插件页选择并配置兼容终端插件后重启"
      : null;

  const activeLabel = view.plugin_name ?? view.plugin_id ?? "未选用终端插件";

  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center justify-between gap-3 bg-inset/35 px-4 py-3.5">
        <div className="flex min-w-0 flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-semibold text-body">{activeLabel}</span>
            {view.plugin_id && <span className="font-mono text-2xs text-faint">{view.plugin_id}</span>}
            {view.plugin_version && <Badge tone="mute">v{view.plugin_version}</Badge>}
            {view.session_ready && (
              <span className="inline-flex items-center gap-1 text-2xs text-ok-fg">
                <CheckCircle2 aria-hidden className="size-3" />
                会话就绪
              </span>
            )}
          </div>
          <p className="text-2xs text-faint">如需切换终端插件或修改路径与核验账号，请前往通用插件管理页。</p>
        </div>
        <a
          href="#/plugins"
          className="inline-flex h-7 flex-none items-center gap-1 rounded-md border border-border bg-surface px-2.5 text-2xs font-medium text-body transition-colors hover:bg-inset"
        >
          前往插件页配置
          <ArrowUpRight aria-hidden className="size-3 text-muted-foreground" />
        </a>
      </div>

      {(connect.error || view.restart_required) && (
        <div className="flex flex-col gap-2 border-t border-border-soft px-4 py-3">
          <ErrorBanner error={connect.error} />
          {view.restart_required && (
            <Banner tone="warn" variant="inline">
              终端插件选择或配置已保存，请重启工作台后连接。
            </Banner>
          )}
        </div>
      )}

      <div className="flex flex-col gap-1.5 border-t border-border-soft bg-inset/40 px-4 py-2.5">
        <div className="flex items-center justify-between gap-3">
          <Tip content={view.reason ? `${SERVICE_STATE[view.state][0]}：${view.reason}` : undefined}>
            <p className="min-w-0 flex-1 truncate text-2xs text-muted-foreground">
              <span className="font-medium text-body">{SERVICE_STATE[view.state][0]}</span>
              {view.reason ? `：${view.reason}` : ""}
            </p>
          </Tip>
          <Button
            variant={canConnect ? "primary" : "secondary"}
            disabled={!canConnect}
            onClick={async () => {
              const result = await connect.run();
              if (result) {
                const [label] = SERVICE_STATE[result.state];
                if (result.state === "available") {
                  toast.success("交易终端已连接", result.reason ?? "连接核验通过");
                } else {
                  toast.warn(`终端状态：${label}`, result.reason ?? undefined);
                }
                onConnected();
              }
            }}
          >
            <Plug />
            {connect.pending ? "连接中…" : "连接／重新连接"}
          </Button>
        </div>
        {actionNote && (
          <p className={cn("text-2xs", view.restart_required ? "text-warn-fg" : "text-faint")}>{actionNote}</p>
        )}
      </div>
    </div>
  );
}
