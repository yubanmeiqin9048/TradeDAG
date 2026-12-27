import { Code2, FolderPlus, SearchCheck } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import {
  api,
  type PluginInstallPreview,
  type PluginInstallRequest,
  type PluginOperationResult,
  type PluginView,
} from "@/shared/api/resources";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/dialog";
import { toast } from "@/shared/ui/toast";
import { useAction } from "@/shared/hooks/use-command";
import { buildPluginRequest } from "@/shared/lib/plugins";

import {
  InstallPreviewBox,
  PluginSourceFields,
  readZipSelection,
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
  const devPreviewAction = useAction(api.previewDeveloperPluginSource);
  const devLoadAction = useAction(api.loadDeveloperPluginSource);

  useEffect(() => {
    if (!open) return;
    previewSeqRef.current += 1;
    setSourceTab("zip");
    setDirectory("");
    setRepoUrl("");
    setGitRef("main");
    setZipFile(null);
    setPreview(null);
    setPreviewKey("");
    setZipError(null);
    previewAction.reset();
    installAction.reset();
    devPreviewAction.reset();
    devLoadAction.reset();
  }, [open]);

  useEffect(() => {
    if (!developerMode && sourceTab === "editable") {
      setSourceTab("zip");
    }
  }, [developerMode, sourceTab]);

  const isDevDirect = sourceTab === "editable" && developerMode;
  const trimmedDir = directory.trim();
  const managedRequest =
    sourceTab === "zip" || sourceTab === "git"
      ? buildPluginRequest({ sourceTab, zipFile, repoUrl, gitRef })
      : null;
  const requestKey = isDevDirect
    ? trimmedDir
      ? `editable:${trimmedDir}`
      : ""
    : managedRequest
      ? JSON.stringify(managedRequest)
      : "";
  const activePreview = preview && previewKey === requestKey ? preview : null;
  const previewPending = previewAction.pending || devPreviewAction.pending;
  const busy = previewPending || installAction.pending || devLoadAction.pending;
  const canPreview = isDevDirect ? Boolean(trimmedDir) : Boolean(managedRequest);
  const canSubmit = canPreview && !busy && (!activePreview || activePreview.can_install);

  const resetFeedback = () => {
    previewSeqRef.current += 1;
    previewAction.reset();
    installAction.reset();
    devPreviewAction.reset();
    devLoadAction.reset();
    setZipError(null);
  };

  const runManagedPreview = async (nextRequest: PluginInstallRequest) => {
    const seq = ++previewSeqRef.current;
    const nextKey = JSON.stringify(nextRequest);
    installAction.reset();
    devPreviewAction.reset();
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

  const runDevPreview = async (dir: string) => {
    const seq = ++previewSeqRef.current;
    const nextKey = `editable:${dir}`;
    previewAction.reset();
    installAction.reset();
    devLoadAction.reset();
    const result = await devPreviewAction.run(dir);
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
      });
      if (nextRequest) {
        void runManagedPreview(nextRequest);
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
    if (!managedRequest || !canSubmit) return;
    previewAction.reset();
    const result = await installAction.run(managedRequest);
    if (result) handleOutcome(result);
  };

  const handleDevLoad = async () => {
    if (!trimmedDir || !canSubmit) return;
    previewAction.reset();
    installAction.reset();
    devPreviewAction.reset();
    const loaded = await devLoadAction.run(trimmedDir);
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
              if (activePreview?.can_install) {
                void handleDevLoad();
              } else if (trimmedDir && !activePreview) {
                void runDevPreview(trimmedDir);
              }
            } else if (activePreview?.can_install) {
              void handleInstall();
            } else if (managedRequest && !activePreview) {
              void runManagedPreview(managedRequest);
            }
          }}
        >
          <PluginSourceFields
            idPrefix="plugin-install"
            tabsAriaLabel="插件安装来源"
            zipLabel="插件 ZIP 安装包"
            gitRefLabel="分支或标签"
            localLabel="本机源码目录路径"
            allowLocalSource={developerMode}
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
            disabled={busy}
          />

          {zipError && (
            <Banner tone="fail" variant="inline" role="alert">
              {zipError}
            </Banner>
          )}
          <ErrorBanner
            error={previewAction.error ?? installAction.error ?? devPreviewAction.error ?? devLoadAction.error}
          />

          {activePreview && (
            <InstallPreviewBox
              preview={activePreview}
              capabilityNames={capabilityNames}
              onSwitchToUpgrade={
                managedRequest && activePreview.already_installed
                  ? () => {
                      onOpenChange(false);
                      onSwitchToUpgrade(activePreview.plugin_id, managedRequest);
                    }
                  : undefined
              }
            />
          )}

          <DialogFooter className="border-t border-border-soft pt-3.5">
            <Button
              type="button"
              variant="secondary"
              disabled={!canPreview || busy}
              pending={previewPending}
              pendingText="检查中…"
              onClick={() => {
                if (isDevDirect) {
                  if (trimmedDir) void runDevPreview(trimmedDir);
                } else if (managedRequest) {
                  void runManagedPreview(managedRequest);
                }
              }}
            >
              {!previewPending && <SearchCheck />}
              预览检查
            </Button>

            {isDevDirect ? (
              <Button
                type="button"
                variant={canSubmit ? "primary" : "secondary"}
                disabled={!canSubmit}
                pending={devLoadAction.pending}
                pendingText="加载中…"
                onClick={() => void handleDevLoad()}
              >
                {!devLoadAction.pending && <Code2 />}
                链接本地源码
              </Button>
            ) : (
              <Button
                type="button"
                variant={canSubmit ? "primary" : "secondary"}
                disabled={!canSubmit}
                pending={installAction.pending}
                pendingText="安装中…"
                onClick={() => void handleInstall()}
              >
                {!installAction.pending && <FolderPlus />}
                确认安装
              </Button>
            )}
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
