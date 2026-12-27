import { Plus, RefreshCw } from "lucide-react";

import { api, type PluginsOverview } from "@/shared/api/resources";
import { ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Label } from "@/shared/ui/label";
import { Switch } from "@/shared/ui/switch";
import { toast } from "@/shared/ui/toast";
import { useAction } from "@/shared/hooks/use-command";
import { hasPluginUpdate } from "@/shared/lib/plugins";

export function DeveloperBar({
  developerMode,
  hasGitPlugins,
  hasPlugins,
  onOpenInstall,
  onUpdated,
}: {
  developerMode: boolean;
  hasGitPlugins: boolean;
  hasPlugins: boolean;
  onOpenInstall: () => void;
  onUpdated: (overview: PluginsOverview) => void;
}) {
  const toggleDev = useAction(api.setPluginDeveloperMode);
  const checkUpdates = useAction(api.checkPluginUpdates);

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-border-soft bg-card px-3.5 py-2 shadow-surface">
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant={hasPlugins ? "secondary" : "primary"}
            onClick={onOpenInstall}
          >
            <Plus />
            安装插件
          </Button>

          {hasGitPlugins && (
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={checkUpdates.pending || toggleDev.pending}
              pending={checkUpdates.pending}
              pendingText="检查更新中…"
              onClick={async () => {
                const updated = await checkUpdates.run();
                if (updated) {
                  const count = updated.plugins.filter(hasPluginUpdate).length;
                  toast.success(
                    count > 0 ? `发现 ${count} 个 Git 插件有新版本` : "已检查 Git 更新",
                    count > 0 ? "请在对应插件详情中手动发起升级" : "当前 Git 插件均为最新版本",
                  );
                  onUpdated(updated);
                }
              }}
            >
              {!checkUpdates.pending && <RefreshCw />}
              检查 Git 更新
            </Button>
          )}
        </div>

        <div className="flex items-center gap-2">
          <Switch
            id="workbench-developer-mode"
            size="sm"
            aria-label="开发者模式"
            checked={developerMode}
            disabled={toggleDev.pending}
            onCheckedChange={async (checked) => {
              const updated = await toggleDev.run(checked);
              if (updated) {
                toast.success(
                  checked ? "已开启开发者模式" : "已关闭开发者模式",
                  checked ? "可查看源码路径、直接加载本地源码并手动重载" : "已隐藏源码调试入口",
                );
                onUpdated(updated);
              }
            }}
          />
          <Label htmlFor="workbench-developer-mode" className="cursor-pointer text-xs text-foreground">
            开发者模式
          </Label>
        </div>
      </div>

      <ErrorBanner error={toggleDev.error ?? checkUpdates.error} />
    </div>
  );
}
