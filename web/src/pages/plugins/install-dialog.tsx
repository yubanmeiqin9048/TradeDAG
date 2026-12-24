import { Code2, FolderPlus, SearchCheck } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import {
  api,
  type PluginInstallPreview,
  type PluginInstallRequest,
  type PluginOperationResult,
  type PluginView,
} from "@/api/resources";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { toast } from "@/components/ui/toast";
import { useAction } from "@/hooks/use-command";
import { buildPluginRequest } from "@/lib/plugins";

import {
  InstallPreviewBox,
  PluginSourceFields,
  readZipSelection,
  type LocalInstallMode,
  type SourceTab,
  type ZipSelection,
} from "./source-picker";

export function PluginInstallDialog({
  open,
  capabilityNames,
  developerMode,
  onOpenChange,
  onInstalled,
  onPendingRestart,
  onSwitchToUpgrade,
}: {
  open: boolean;
  capabilityNames: ReadonlyMap<string, string>;
  developerMode: boolean;
  onOpenChange: (open: boolean) => void;
  onInstalled: (plugin: PluginView) => void;
  onPendingRestart: () => void;
  onSwitchToUpgrade: (pluginId: string, request: PluginInstallRequest) => void;
}) {
  const [sourceTab, setSourceTab] = useState<SourceTab>("zip");
  const [localMode, setLocalMode] = useState<LocalInstallMode>("managed");
  const [directory, setDirectory] = useState("");
  const [repoUrl, setRepoUrl] = useState("");
  const [gitRef, setGitRef] = useState("main");
  const [zipFile, setZipFile] = useState<ZipSelection | null>(null);
  const [preview, setPreview] = useState<PluginInstallPreview | null>(null);
  const [previewKey, setPreviewKey] = useState("");
  const [zipError, setZipError] = useState<string | null>(null);
  const previewSeqRef = useRef(0);

  const previewAction = useAction(api.previewPluginInstall);
  const installAction = useAction(api.installPlugin);
  const devLoadAction = useAction(api.loadDeveloperPluginSource);

  useEffect(() => {
    if (!open) return;
    previewSeqRef.current += 1;
    setSourceTab("zip");
    setLocalMode("managed");
    setDirectory("");
    setRepoUrl("");
    setGitRef("main");
    setZipFile(null);
    setPreview(null);
    setPreviewKey("");
    setZipError(null);
    previewAction.reset();
    installAction.reset();
    devLoadAction.reset();
  }, [open]);

  useEffect(() => {
    if (!developerMode && localMode === "dev_source") {
      setLocalMode("managed");
    }
  }, [developerMode, localMode]);

  const request = buildPluginRequest({ sourceTab, zipFile, repoUrl, gitRef, directory });
  const requestKey = request ? JSON.stringify(request) : "";
  const activePreview = preview && previewKey === requestKey ? preview : null;
  const isDevDirect = sourceTab === "local" && developerMode && localMode === "dev_source";
  const busy = previewAction.pending || installAction.pending || devLoadAction.pending;
  const canInstall = Boolean(request) && !busy && (!activePreview || activePreview.can_install);

  const resetFeedback = () => {
    previewSeqRef.current += 1;
    previewAction.reset();
    installAction.reset();
    devLoadAction.reset();
    setZipError(null);
  };

  const runPreview = async (nextRequest: PluginInstallRequest) => {
    const seq = ++previewSeqRef.current;
    const nextKey = JSON.stringify(nextRequest);
    installAction.reset();
    devLoadAction.reset();
    const result = await previewAction.run(nextRequest);
    if (seq !== previewSeqRef.current) return;
    if (result) {
      setPreview(result);
      setPreviewKey(nextKey);
    } else {
      setPreview(null);
      setPreviewKey("");
    }
  };

  const handleSelectZip = async (file: File) => {
    resetFeedback();
    setPreview(null);
    setPreviewKey("");
    try {
      const selection = await readZipSelection(file);
      setZipFile(selection);
      const nextRequest = buildPluginRequest({
        sourceTab: "zip",
        zipFile: selection,
        repoUrl,
        gitRef,
        directory,
      });
      if (nextRequest) {
        void runPreview(nextRequest);
      }
    } catch {
      setZipFile(null);
      setZipError("读取 ZIP 文件失败，请重新选择");
    }
  };

  const handleOutcome = (result: PluginOperationResult) => {
    setPreview(null);
    setPreviewKey("");
    if (result.status === "restart_required") {
      toast.warn("需要重启完成依赖更新", result.message);
      onOpenChange(false);
      onPendingRestart();
      return;
    }
    if (result.plugin) {
      toast.success(
        `已安装 ${result.plugin.name}`,
        result.installed_dependencies.length > 0
          ? `已自动补齐依赖：${result.installed_dependencies.join("、")}；插件已登记为未选用`
          : `版本 ${result.plugin.version ?? "未知"} 已登记为未选用，可先配置再启用能力`,
      );
      onOpenChange(false);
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
      toast.success("已直接加载本地源码", "原源码目录与版本库受保护，不会复制或删除");
      onOpenChange(false);
      onInstalled(loaded);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>安装插件</DialogTitle>
          <DialogDescription>
            首次安装仅登记插件声明，不会自动启用能力；安装后可在详情页完成配置并启用。
          </DialogDescription>
        </DialogHeader>

        <form
          className="flex flex-col gap-3.5"
          onSubmit={(event) => {
            event.preventDefault();
            if (isDevDirect) {
              void handleDevLoad();
            } else if (activePreview?.can_install) {
              void handleInstall();
            } else if (request && !activePreview) {
              void runPreview(request);
            }
          }}
        >
          <PluginSourceFields
            idPrefix="plugin-install"
            tabsAriaLabel="插件安装来源"
            zipLabel="插件 ZIP 安装包"
            gitRefLabel="分支或标签"
            localLabel="本机源码目录路径"
            sourceTab={sourceTab}
            onSourceTabChange={(next) => {
              setSourceTab(next);
              resetFeedback();
            }}
            zipFile={zipFile}
            onSelectZipFile={(file) => void handleSelectZip(file)}
            onClearZipFile={() => {
              resetFeedback();
              setZipFile(null);
              setPreview(null);
              setPreviewKey("");
            }}
            zipChecking={sourceTab === "zip" && previewAction.pending}
            repoUrl={repoUrl}
            onRepoUrlChange={(value) => {
              setRepoUrl(value);
              resetFeedback();
            }}
            gitRef={gitRef}
            onGitRefChange={(value) => {
              setGitRef(value);
              resetFeedback();
            }}
            directory={directory}
            onDirectoryChange={(value) => {
              setDirectory(value);
              resetFeedback();
            }}
            localMode={developerMode ? localMode : undefined}
            onLocalModeChange={
              developerMode
                ? (mode) => {
                    setLocalMode(mode);
                    resetFeedback();
                  }
                : undefined
            }
            disabled={busy}
          />

          {zipError && (
            <Banner tone="fail" variant="inline" role="alert">
              {zipError}
            </Banner>
          )}
          <ErrorBanner error={previewAction.error ?? installAction.error ?? devLoadAction.error} />

          {!isDevDirect && activePreview && (
            <InstallPreviewBox
              preview={activePreview}
              capabilityNames={capabilityNames}
              onSwitchToUpgrade={
                request && activePreview.already_installed
                  ? () => {
                      onOpenChange(false);
                      onSwitchToUpgrade(activePreview.plugin_id, request);
                    }
                  : undefined
              }
            />
          )}

          <DialogFooter className="border-t border-border-soft pt-3.5">
            {isDevDirect ? (
              <>
                <Button type="button" variant="ghost" disabled={busy} onClick={() => onOpenChange(false)}>
                  取消
                </Button>
                <Button
                  type="submit"
                  variant="primary"
                  disabled={!directory.trim() || busy}
                  pending={devLoadAction.pending}
                  pendingText="加载中…"
                >
                  {!devLoadAction.pending && <Code2 />}
                  从本地源码直接加载
                </Button>
              </>
            ) : (
              <>
                <Button
                  type="button"
                  variant="secondary"
                  disabled={!request || busy}
                  pending={previewAction.pending}
                  pendingText="检查中…"
                  onClick={() => request && void runPreview(request)}
                >
                  {!previewAction.pending && <SearchCheck />}
                  预览检查
                </Button>
                <Button
                  type="button"
                  variant={canInstall ? "primary" : "secondary"}
                  disabled={!canInstall}
                  pending={installAction.pending}
                  pendingText="安装中…"
                  onClick={() => void handleInstall()}
                >
                  {!installAction.pending && <FolderPlus />}
                  确认安装
                </Button>
              </>
            )}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
