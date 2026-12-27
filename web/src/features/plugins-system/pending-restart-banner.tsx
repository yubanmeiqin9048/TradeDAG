import { Power, RotateCw, X } from "lucide-react";

import {
  api,
  type PendingPluginUpgradeView,
  type PluginsOverview,
  type PluginUpgradeNoticeView,
} from "@/shared/api/resources";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { toast } from "@/shared/ui/toast";
import { useAction } from "@/shared/hooks/use-command";

export function PendingRestartBanner({
  pendingUpgrades,
  upgradeNotices,
  onNoticesCleared,
}: {
  pendingUpgrades: readonly PendingPluginUpgradeView[];
  upgradeNotices: readonly PluginUpgradeNoticeView[];
  onNoticesCleared?: (overview: PluginsOverview) => void;
}) {
  const restart = useAction(api.restartWorkbenchForPlugins);
  const clearNotices = useAction(api.clearPluginUpgradeNotices);

  if (pendingUpgrades.length === 0 && upgradeNotices.length === 0) {
    return null;
  }

  return (
    <div className="flex flex-col gap-2">
      {pendingUpgrades.length > 0 && (
        <Banner
          tone="warn"
          variant="inline"
          role="status"
          action={
            <Button
              type="button"
              size="sm"
              variant="primary"
              pending={restart.pending}
              pendingText="正在请求重启…"
              onClick={async () => {
                const res = await restart.run();
                if (res) {
                  toast.success("已发起工作台重启", res.message);
                }
              }}
            >
              {!restart.pending && <Power />}
              重启并完成升级
            </Button>
          }
        >
          <div className="flex flex-col gap-1">
            <span className="font-medium text-foreground">
              有 {pendingUpgrades.length} 项插件更新需要替换已加载的共享依赖，当前运行版本保持不变：
            </span>
            <ul className="flex flex-col gap-0.5 text-2xs">
              {pendingUpgrades.map((item) => (
                <li key={item.plugin_id} className="inline-flex flex-wrap items-center gap-1.5">
                  <RotateCw aria-hidden className="size-3 flex-none" />
                  <span className="font-mono font-medium text-foreground">
                    {item.plugin_id} {item.version}
                  </span>
                  <span className="text-muted-foreground">
                    （{item.operation === "upgrade" ? "升级" : "安装"} · 依赖：{item.packages.join("、")}）
                  </span>
                </li>
              ))}
            </ul>
          </div>
        </Banner>
      )}

      {upgradeNotices.length > 0 && (
        <div className="flex flex-col gap-1.5">
          {upgradeNotices.map((notice, index) => (
            <Banner
              key={`${notice.plugin_id}-${notice.created_at}-${index}`}
              tone="warn"
              variant="inline"
              role="alert"
              action={
                index === 0 ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    pending={clearNotices.pending}
                    pendingText="清除中…"
                    onClick={async () => {
                      const updated = await clearNotices.run();
                      if (updated) {
                        onNoticesCleared?.(updated);
                      }
                    }}
                  >
                    {!clearNotices.pending && <X />}
                    清除通知
                  </Button>
                ) : undefined
              }
            >
              <span className="font-mono font-medium text-foreground">{notice.plugin_id}</span>
              {notice.version ? `（${notice.version}）` : ""}：{notice.message}
            </Banner>
          ))}
        </div>
      )}

      <ErrorBanner error={restart.error ?? clearNotices.error} />
    </div>
  );
}
