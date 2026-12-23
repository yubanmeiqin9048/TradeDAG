import { FolderPlus, Package, SearchCheck } from "lucide-react";
import { useState } from "react";

import { api, type PluginInstallPreview, type PluginView } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { toast } from "@/components/ui/toast";
import { useAction } from "@/hooks/use-command";

export function LocalPluginInstallCard({
  capabilityNames,
  onInstalled,
}: {
  capabilityNames: ReadonlyMap<string, string>;
  onInstalled: (plugin: PluginView) => void;
}) {
  const [directory, setDirectory] = useState("");
  const [preview, setPreview] = useState<PluginInstallPreview | null>(null);
  const [previewedDir, setPreviewedDir] = useState<string>("");
  const previewAction = useAction(api.previewLocalPluginInstall);
  const installAction = useAction(api.installLocalPlugin);

  const trimmed = directory.trim();
  const busy = previewAction.pending || installAction.pending;
  const activePreview = preview && previewedDir === trimmed ? preview : null;
  const canInstall = Boolean(trimmed) && !busy && (!activePreview || activePreview.can_install);

  const handlePreview = async () => {
    if (!trimmed || busy) return;
    installAction.reset();
    const result = await previewAction.run(trimmed);
    if (result) {
      setPreview(result);
      setPreviewedDir(trimmed);
    } else {
      setPreview(null);
      setPreviewedDir("");
    }
  };

  const handleInstall = async () => {
    if (!trimmed || !canInstall) return;
    previewAction.reset();
    const installed = await installAction.run(trimmed);
    if (installed) {
      setDirectory("");
      setPreview(null);
      setPreviewedDir("");
      toast.success(
        `已安装 ${installed.name}`,
        `版本 ${installed.version ?? "未知"} 已登记为未选用，可先配置再启用能力`,
      );
      onInstalled(installed);
    }
  };

  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            <FolderPlus aria-hidden className="size-3.5 text-muted-foreground" />
            <span>安装本地插件</span>
          </>
        }
        hint="仅登记声明，不自动选用"
      />

      <div className="flex flex-col gap-3 px-4 py-3.5">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="local-plugin-dir" className="text-body">
            本机源码目录路径
          </Label>
          <div className="flex flex-col gap-2 @[440px]:flex-row @[440px]:items-center">
            <Input
              id="local-plugin-dir"
              className="font-mono"
              disabled={busy}
              placeholder="例如 C:\plugins\demo 或 /path/to/demo"
              value={directory}
              onChange={(event) => {
                setDirectory(event.target.value);
                previewAction.reset();
                installAction.reset();
              }}
            />
            <div className="flex flex-none items-center gap-1.5">
              <Button
                type="button"
                size="sm"
                variant="secondary"
                disabled={!trimmed || busy}
                pending={previewAction.pending}
                pendingText="检查中…"
                onClick={() => void handlePreview()}
              >
                {!previewAction.pending && <SearchCheck />}
                预览检查
              </Button>
              <Button
                type="button"
                size="sm"
                variant={activePreview?.can_install ? "primary" : "secondary"}
                disabled={!canInstall}
                pending={installAction.pending}
                pendingText="安装中…"
                onClick={() => void handleInstall()}
              >
                {!installAction.pending && <FolderPlus />}
                确认安装
              </Button>
            </div>
          </div>
          <p className="text-2xs leading-relaxed text-faint">
            目录须包含框架 v2 的 plugin.toml 且目录名与 plugin_id 一致；安装后复制到工作台共享目录，原目录保持不变。
          </p>
        </div>

        <ErrorBanner error={previewAction.error ?? installAction.error} />

        {activePreview && (
          <div className="flex flex-col gap-2.5 rounded-lg border border-border-soft bg-inset/50 px-3 py-2.5 text-2xs">
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
              <span className="text-xs font-semibold text-foreground">{activePreview.name}</span>
              <span className="font-mono text-faint">{activePreview.plugin_id}</span>
              <span className="font-mono text-body">版本 {activePreview.version}</span>
              <span className="font-mono text-faint">框架 v{activePreview.framework_version}</span>
              <span className="font-mono text-faint">Python {activePreview.requires_python}</span>
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              {activePreview.capabilities.map((cap) => {
                const capName = capabilityNames.get(cap.capability_id) ?? cap.capability_id;
                return (
                  <Badge key={cap.capability_id} tone={cap.state === "incompatible" ? "fail" : "ok"}>
                    {capName} {cap.capability_id}:v{cap.declared_version}
                  </Badge>
                );
              })}
            </div>

            {activePreview.dependencies.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5">
                <Package aria-hidden className="size-3.5 text-muted-foreground" />
                {activePreview.dependencies.map((dep) => (
                  <code
                    key={dep}
                    className="rounded border border-border-soft bg-card px-1.5 py-0.5 font-mono text-2xs text-foreground"
                  >
                    {dep}
                  </code>
                ))}
              </div>
            )}

            {activePreview.already_installed ? (
              <Banner tone="warn" variant="inline" role="status">
                {activePreview.reason ?? "插件已安装，请通过同 ID 升级流程更新版本"}
                {activePreview.installed_version ? `（当前已安装版本 ${activePreview.installed_version}）` : ""}
              </Banner>
            ) : !activePreview.compatible ? (
              <Banner tone="fail" variant="inline" role="alert">
                {activePreview.reason ?? "插件与当前宿主环境不兼容"}
              </Banner>
            ) : (
              <Banner tone="ok" variant="inline" role="status">
                校验通过；首次安装仅登记并加载声明，不会自动选用任何能力。
              </Banner>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}
