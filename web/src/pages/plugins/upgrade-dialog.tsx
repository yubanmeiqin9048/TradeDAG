import { ArrowUpCircle, SearchCheck } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import {
  api,
  type PluginInstallPreview,
  type PluginInstallRequest,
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
  type SourceTab,
  type ZipSelection,
} from "./source-picker";

export function PluginUpgradeDialog({
  open,
  plugin,
  initialRequest,
  capabilityNames,
  onOpenChange,
  onUpgraded,
  onPendingRestart,
}: {
  open: boolean;
  plugin: PluginView | null;
  initialRequest?: PluginInstallRequest | null;
  capabilityNames: ReadonlyMap<string, string>;
  onOpenChange: (open: boolean) => void;
  onUpgraded: (plugin: PluginView) => void;
  onPendingRestart: () => void;
}) {
  const [sourceTab, setSourceTab] = useState<SourceTab>("zip");
  const [directory, setDirectory] = useState("");
  const [repoUrl, setRepoUrl] = useState("");
  const [gitRef, setGitRef] = useState("");
  const [zipFile, setZipFile] = useState<ZipSelection | null>(null);
  const [preview, setPreview] = useState<PluginInstallPreview | null>(null);
  const [zipError, setZipError] = useState<string | null>(null);
  const previewSeqRef = useRef(0);

  const previewAction = useAction(api.previewPluginUpgrade);
  const upgradeAction = useAction(api.upgradePlugin);

  useEffect(() => {
    if (!open || !plugin) return;
    previewSeqRef.current += 1;
    setPreview(null);
    setZipError(null);
    previewAction.reset();
    upgradeAction.reset();
    if (initialRequest) {
      setSourceTab(initialRequest.source_kind);
      setDirectory(initialRequest.directory ?? "");
      setRepoUrl(initialRequest.repo_url ?? "");
      setGitRef(initialRequest.ref ?? "");
      if (initialRequest.source_kind === "zip" && initialRequest.content_base64) {
        setZipFile({
          filename: initialRequest.filename ?? "plugin.zip",
          base64: initialRequest.content_base64,
        });
      } else {
        setZipFile(null);
      }
      return;
    }
    const repo = plugin.repository_url ?? (plugin.source_kind === "git" ? plugin.source_location : null);
    if (repo) {
      setSourceTab("git");
      setRepoUrl(repo);
      setGitRef(plugin.latest_tag ?? plugin.source_ref ?? "main");
      setDirectory("");
      setZipFile(null);
    } else if (plugin.source_kind === "local") {
      setSourceTab("local");
      setDirectory(plugin.source_location ?? "");
      setRepoUrl("");
      setGitRef("");
      setZipFile(null);
    } else {
      setSourceTab("zip");
      setDirectory("");
      setRepoUrl("");
      setGitRef("");
      setZipFile(null);
    }
  }, [open, plugin, initialRequest]);

  if (!plugin) return null;

  const request = buildPluginRequest({ sourceTab, zipFile, repoUrl, gitRef, directory });
  const busy = previewAction.pending || upgradeAction.pending;
  const canUpgrade = Boolean(request) && !busy && (preview === null || preview.can_install);

  const resetFeedback = () => {
    previewSeqRef.current += 1;
    setPreview(null);
    setZipError(null);
    previewAction.reset();
    upgradeAction.reset();
  };

  const runPreview = async (nextRequest: PluginInstallRequest) => {
    const seq = ++previewSeqRef.current;
    upgradeAction.reset();
    const result = await previewAction.run(plugin.plugin_id, nextRequest);
    if (seq !== previewSeqRef.current) return;
    setPreview(result ?? null);
  };

  const handleSelectZip = async (file: File) => {
    resetFeedback();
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

  const handleUpgrade = async () => {
    if (!request || !canUpgrade) return;
    const result = await upgradeAction.run(plugin.plugin_id, request);
    if (!result) return;
    if (result.status === "restart_required") {
      toast.warn("需要重启完成升级", result.message);
      onOpenChange(false);
      onPendingRestart();
      return;
    }
    if (result.plugin) {
      toast.success(`已升级 ${result.plugin.name}`, result.message);
      onOpenChange(false);
      onUpgraded(result.plugin);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>升级插件：{plugin.name}</DialogTitle>
          <DialogDescription>
            目标插件 ID：<span className="font-mono">{plugin.plugin_id}</span> · 当前版本{" "}
            <span className="font-mono">{plugin.version ?? "未知"}</span>。升级前会核验已有配置与选用，失败自动恢复原版本。
          </DialogDescription>
        </DialogHeader>

        <form
          className="flex flex-col gap-3.5"
          onSubmit={(event) => {
            event.preventDefault();
            if (preview?.can_install) {
              void handleUpgrade();
            } else if (request && !preview) {
              void runPreview(request);
            }
          }}
        >
          <PluginSourceFields
            idPrefix="upgrade"
            tabsAriaLabel="升级包来源"
            zipLabel="新版 ZIP 安装包"
            gitRefLabel="目标分支或标签"
            localLabel="新版源码目录路径"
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
          <ErrorBanner error={previewAction.error ?? upgradeAction.error} />

          {preview && (
            <InstallPreviewBox preview={preview} capabilityNames={capabilityNames} />
          )}

          <DialogFooter className="border-t border-border-soft pt-3.5">
            <Button
              type="button"
              variant="secondary"
              disabled={!request || busy}
              pending={previewAction.pending}
              pendingText="检查中…"
              onClick={() => request && void runPreview(request)}
            >
              {!previewAction.pending && <SearchCheck />}
              预览升级
            </Button>
            <Button
              type="button"
              variant={canUpgrade ? "primary" : "secondary"}
              disabled={!canUpgrade}
              pending={upgradeAction.pending}
              pendingText="升级中…"
              onClick={() => void handleUpgrade()}
            >
              {!upgradeAction.pending && <ArrowUpCircle />}
              确认升级
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
