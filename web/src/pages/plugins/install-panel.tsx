import { Code2, FolderPlus, GitBranch, Package, SearchCheck, Upload } from "lucide-react";
import { useState } from "react";

import {
  api,
  type PluginInstallPreview,
  type PluginInstallRequest,
  type PluginOperationResult,
  type PluginView,
} from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { useAction } from "@/hooks/use-command";
import { bytesToBase64 } from "@/lib/plugins";

type SourceTab = "zip" | "git" | "local";

export function PluginInstallCard({
  capabilityNames,
  developerMode,
  onInstalled,
  onPendingRestart,
  onSwitchToUpgrade,
}: {
  capabilityNames: ReadonlyMap<string, string>;
  developerMode: boolean;
  onInstalled: (plugin: PluginView) => void;
  onPendingRestart: () => void;
  onSwitchToUpgrade: (pluginId: string, request: PluginInstallRequest) => void;
}) {
  const [sourceTab, setSourceTab] = useState<SourceTab>("zip");
  const [directory, setDirectory] = useState("");
  const [repoUrl, setRepoUrl] = useState("");
  const [gitRef, setGitRef] = useState("main");
  const [zipFile, setZipFile] = useState<{ filename: string; base64: string } | null>(null);
  const [preview, setPreview] = useState<PluginInstallPreview | null>(null);
  const [previewKey, setPreviewKey] = useState("");
  const [zipError, setZipError] = useState<string | null>(null);

  const previewAction = useAction(api.previewPluginInstall);
  const installAction = useAction(api.installPlugin);
  const devLoadAction = useAction(api.loadDeveloperPluginSource);

  const buildRequest = (): PluginInstallRequest | null => {
    if (sourceTab === "zip") {
      if (!zipFile) return null;
      return { source_kind: "zip", filename: zipFile.filename, content_base64: zipFile.base64 };
    }
    if (sourceTab === "git") {
      const url = repoUrl.trim();
      const ref = gitRef.trim();
      if (!url || !ref) return null;
      return { source_kind: "git", repo_url: url, ref };
    }
    const dir = directory.trim();
    if (!dir) return null;
    return { source_kind: "local", directory: dir };
  };

  const request = buildRequest();
  const requestKey = request ? JSON.stringify(request) : "";
  const activePreview = preview && previewKey === requestKey ? preview : null;
  const busy = previewAction.pending || installAction.pending || devLoadAction.pending;
  const canInstall = Boolean(request) && !busy && (!activePreview || activePreview.can_install);

  const resetFeedback = () => {
    previewAction.reset();
    installAction.reset();
    devLoadAction.reset();
    setZipError(null);
  };

  const handleZipChange = async (file: File | undefined) => {
    resetFeedback();
    setPreview(null);
    setPreviewKey("");
    if (!file) {
      setZipFile(null);
      return;
    }
    try {
      const buffer = await file.arrayBuffer();
      setZipFile({ filename: file.name, base64: bytesToBase64(new Uint8Array(buffer)) });
    } catch {
      setZipFile(null);
      setZipError("读取 ZIP 文件失败，请重新选择");
    }
  };

  const handlePreview = async () => {
    if (!request || busy) return;
    installAction.reset();
    devLoadAction.reset();
    const result = await previewAction.run(request);
    if (result) {
      setPreview(result);
      setPreviewKey(requestKey);
    } else {
      setPreview(null);
      setPreviewKey("");
    }
  };

  const handleOutcome = (result: PluginOperationResult) => {
    setPreview(null);
    setPreviewKey("");
    if (result.status === "restart_required") {
      toast.warn("需要重启完成依赖更新", result.message);
      onPendingRestart();
      return;
    }
    if (result.plugin) {
      setDirectory("");
      setZipFile(null);
      toast.success(
        `已安装 ${result.plugin.name}`,
        result.installed_dependencies.length > 0
          ? `已自动补齐依赖：${result.installed_dependencies.join("、")}；插件已登记为未选用`
          : `版本 ${result.plugin.version ?? "未知"} 已登记为未选用，可先配置再启用能力`,
      );
      onInstalled(result.plugin);
    }
  };

  const handleInstall = async () => {
    if (!request || !canInstall) return;
    previewAction.reset();
    const result = await installAction.run(request);
    if (result) handleOutcome(result);
  };

  const handleDevLoad = async () => {
    const dir = directory.trim();
    if (!dir || busy) return;
    previewAction.reset();
    installAction.reset();
    const loaded = await devLoadAction.run(dir);
    if (loaded) {
      setDirectory("");
      setPreview(null);
      setPreviewKey("");
      toast.success("已直接加载本地源码", "原源码目录与版本库受保护，不会复制或删除");
      onInstalled(loaded);
    }
  };

  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            <FolderPlus aria-hidden className="size-3.5 text-muted-foreground" />
            <span>安装插件</span>
          </>
        }
        hint="ZIP、Git 与本地目录共用统一校验与依赖检查"
      />

      <div className="flex flex-col gap-3 px-4 py-3.5">
        <Tabs
          value={sourceTab}
          onValueChange={(value) => {
            setSourceTab(value as SourceTab);
            resetFeedback();
          }}
        >
          <TabsList aria-label="插件安装来源">
            <TabsTrigger value="zip" className="gap-1.5">
              <Upload className="size-3.5" />
              ZIP 上传
            </TabsTrigger>
            <TabsTrigger value="git" className="gap-1.5">
              <GitBranch className="size-3.5" />
              Git 仓库
            </TabsTrigger>
            <TabsTrigger value="local" className="gap-1.5">
              <FolderPlus className="size-3.5" />
              本地目录
            </TabsTrigger>
          </TabsList>
        </Tabs>

        {sourceTab === "zip" && (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="plugin-zip-file" className="text-body">
              选择插件 ZIP 安装包
            </Label>
            <Input
              id="plugin-zip-file"
              type="file"
              accept=".zip,application/zip"
              disabled={busy}
              onChange={(event) => void handleZipChange(event.target.files?.[0])}
            />
            {zipFile && (
              <p className="font-mono text-2xs text-muted-foreground">已选择：{zipFile.filename}</p>
            )}
          </div>
        )}

        {sourceTab === "git" && (
          <div className="grid grid-cols-1 gap-2 @[440px]:grid-cols-[minmax(0,1fr)_140px]">
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="plugin-git-url" className="text-body">
                Git 仓库地址
              </Label>
              <Input
                id="plugin-git-url"
                className="font-mono"
                disabled={busy}
                placeholder="https://example.invalid/org/plugin.git"
                value={repoUrl}
                onChange={(event) => {
                  setRepoUrl(event.target.value);
                  resetFeedback();
                }}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="plugin-git-ref" className="text-body">
                分支或标签
              </Label>
              <Input
                id="plugin-git-ref"
                className="font-mono"
                disabled={busy}
                placeholder="v1.0.0"
                value={gitRef}
                onChange={(event) => {
                  setGitRef(event.target.value);
                  resetFeedback();
                }}
              />
            </div>
          </div>
        )}

        {sourceTab === "local" && (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="local-plugin-dir" className="text-body">
              本机源码目录路径
            </Label>
            <Input
              id="local-plugin-dir"
              className="font-mono"
              disabled={busy}
              placeholder="例如 C:\plugins\demo 或 /path/to/demo"
              value={directory}
              onChange={(event) => {
                setDirectory(event.target.value);
                resetFeedback();
              }}
            />
            <p className="text-2xs leading-relaxed text-faint">
              目录须包含框架 v2 的 plugin.toml 且目录名与 plugin_id 一致；常规安装会复制到共享目录。
            </p>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-end gap-1.5">
          {sourceTab === "local" && developerMode && (
            <Button
              type="button"
              size="sm"
              variant="secondary"
              disabled={!directory.trim() || busy}
              pending={devLoadAction.pending}
              pendingText="加载中…"
              onClick={() => void handleDevLoad()}
            >
              {!devLoadAction.pending && <Code2 />}
              从本地源码直接加载
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            variant="secondary"
            disabled={!request || busy}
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

        {zipError && (
          <Banner tone="fail" variant="inline" role="alert">
            {zipError}
          </Banner>
        )}
        <ErrorBanner error={previewAction.error ?? installAction.error ?? devLoadAction.error} />

        {activePreview && (
          <InstallPreviewBox
            preview={activePreview}
            capabilityNames={capabilityNames}
            onSwitchToUpgrade={
              request && activePreview.already_installed
                ? () => onSwitchToUpgrade(activePreview.plugin_id, request)
                : undefined
            }
          />
        )}
      </div>
    </Card>
  );
}

export function InstallPreviewBox({
  preview,
  capabilityNames,
  onSwitchToUpgrade,
}: {
  preview: PluginInstallPreview;
  capabilityNames: ReadonlyMap<string, string>;
  onSwitchToUpgrade?: () => void;
}) {
  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-border-soft bg-inset/50 px-3 py-2.5 text-2xs">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <span className="text-xs font-semibold text-foreground">{preview.name}</span>
        <span className="font-mono text-faint">{preview.plugin_id}</span>
        <span className="font-mono text-body">版本 {preview.version}</span>
        <span className="font-mono text-faint">框架 v{preview.framework_version}</span>
        <span className="font-mono text-faint">Python {preview.requires_python}</span>
      </div>

      <div className="flex flex-wrap items-center gap-1.5">
        {preview.capabilities.map((cap) => {
          const capName = capabilityNames.get(cap.capability_id) ?? cap.capability_id;
          return (
            <Badge key={cap.capability_id} tone={cap.state === "incompatible" ? "fail" : "ok"}>
              {capName} {cap.capability_id}:v{cap.declared_version}
            </Badge>
          );
        })}
      </div>

      {preview.dependencies.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <Package aria-hidden className="size-3.5 text-muted-foreground" />
          {preview.dependencies.map((dep) => (
            <code
              key={dep}
              className="rounded border border-border-soft bg-card px-1.5 py-0.5 font-mono text-2xs text-foreground"
            >
              {dep}
            </code>
          ))}
        </div>
      )}

      {preview.dependencies_to_install && preview.dependencies_to_install.length > 0 && (
        <p className="text-2xs text-muted-foreground">
          将自动补齐或更新依赖：{preview.dependencies_to_install.join("、")}
        </p>
      )}

      {preview.dependency_conflicts && preview.dependency_conflicts.length > 0 ? (
        <Banner
          tone="fail"
          variant="inline"
          role="alert"
          action={
            preview.already_installed && onSwitchToUpgrade ? (
              <Button type="button" size="sm" variant="secondary" onClick={onSwitchToUpgrade}>
                转为升级该插件
              </Button>
            ) : undefined
          }
        >
          {preview.dependency_conflicts.join("；")}
        </Banner>
      ) : preview.already_installed && onSwitchToUpgrade ? (
        <Banner
          tone="warn"
          variant="inline"
          role="status"
          action={
            <Button type="button" size="sm" variant="secondary" onClick={onSwitchToUpgrade}>
              转为升级该插件
            </Button>
          }
        >
          <span>
            {preview.reason ?? "插件已安装，请通过同 ID 升级流程更新版本"}
            {preview.installed_version ? `（当前已安装版本 ${preview.installed_version}）` : ""}
          </span>
          {preview.restart_packages && preview.restart_packages.length > 0 && (
            <span className="mt-1 block text-2xs">
              需要替换已加载的共享依赖（{preview.restart_packages.join("、")}），升级提交后将进入待重启状态，由您决定重启时机。
            </span>
          )}
        </Banner>
      ) : preview.restart_packages && preview.restart_packages.length > 0 ? (
        <Banner tone="warn" variant="inline" role="status">
          需要替换已加载的共享依赖（{preview.restart_packages.join("、")}），提交后将进入待重启状态，由您决定重启时机。
        </Banner>
      ) : !preview.compatible ? (
        <Banner tone="fail" variant="inline" role="alert">
          {preview.reason ?? "插件与当前宿主环境不兼容"}
        </Banner>
      ) : (
        <Banner tone="ok" variant="inline" role="status">
          校验通过；{preview.already_installed ? "可继续执行同 ID 升级。" : "首次安装仅登记声明，不会自动选用任何能力。"}
        </Banner>
      )}
    </div>
  );
}
