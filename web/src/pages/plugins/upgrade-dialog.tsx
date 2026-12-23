import { ArrowUpCircle, FolderPlus, GitBranch, SearchCheck, Upload } from "lucide-react";
import { useEffect, useState } from "react";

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
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { useAction } from "@/hooks/use-command";
import { bytesToBase64 } from "@/lib/plugins";

import { InstallPreviewBox } from "./install-panel";

type SourceTab = "zip" | "git" | "local";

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
  const [zipFile, setZipFile] = useState<{ filename: string; base64: string } | null>(null);
  const [preview, setPreview] = useState<PluginInstallPreview | null>(null);
  const [zipError, setZipError] = useState<string | null>(null);

  const previewAction = useAction(api.previewPluginUpgrade);
  const upgradeAction = useAction(api.upgradePlugin);

  useEffect(() => {
    if (!open || !plugin) return;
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
    if (plugin.source_kind === "git") {
      setSourceTab("git");
      setRepoUrl(plugin.source_location ?? "");
      setGitRef(plugin.latest_tag ?? plugin.source_ref ?? "main");
      setDirectory("");
      setZipFile(null);
    } else if (plugin.source_kind === "local") {
      setSourceTab("local");
      setDirectory("");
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
  const busy = previewAction.pending || upgradeAction.pending;

  const handleZipChange = async (file: File | undefined) => {
    setPreview(null);
    setZipError(null);
    previewAction.reset();
    upgradeAction.reset();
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

        <div className="flex flex-col gap-3">
          <Tabs
            value={sourceTab}
            onValueChange={(value) => {
              setSourceTab(value as SourceTab);
              setPreview(null);
              previewAction.reset();
              upgradeAction.reset();
            }}
          >
            <TabsList aria-label="升级包来源">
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
              <Label htmlFor="upgrade-zip-file" className="text-body">
                新版 ZIP 安装包
              </Label>
              <Input
                id="upgrade-zip-file"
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
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-[minmax(0,1fr)_140px]">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="upgrade-git-url" className="text-body">
                  Git 仓库地址
                </Label>
                <Input
                  id="upgrade-git-url"
                  className="font-mono"
                  disabled={busy}
                  value={repoUrl}
                  onChange={(event) => {
                    setRepoUrl(event.target.value);
                    setPreview(null);
                  }}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="upgrade-git-ref" className="text-body">
                  目标分支或标签
                </Label>
                <Input
                  id="upgrade-git-ref"
                  className="font-mono"
                  disabled={busy}
                  value={gitRef}
                  onChange={(event) => {
                    setGitRef(event.target.value);
                    setPreview(null);
                  }}
                />
              </div>
            </div>
          )}

          {sourceTab === "local" && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="upgrade-local-dir" className="text-body">
                新版源码目录路径
              </Label>
              <Input
                id="upgrade-local-dir"
                className="font-mono"
                disabled={busy}
                value={directory}
                onChange={(event) => {
                  setDirectory(event.target.value);
                  setPreview(null);
                }}
              />
            </div>
          )}

          {zipError && (
            <Banner tone="fail" variant="inline" role="alert">
              {zipError}
            </Banner>
          )}
          <ErrorBanner error={previewAction.error ?? upgradeAction.error} />

          {preview && (
            <InstallPreviewBox preview={preview} capabilityNames={capabilityNames} />
          )}
        </div>

        <DialogFooter>
          <Button
            type="button"
            variant="secondary"
            disabled={!request || busy}
            pending={previewAction.pending}
            pendingText="检查中…"
            onClick={async () => {
              if (!request) return;
              const result = await previewAction.run(plugin.plugin_id, request);
              if (result) setPreview(result);
            }}
          >
            {!previewAction.pending && <SearchCheck />}
            预览升级
          </Button>
          <Button
            type="button"
            variant="primary"
            disabled={!request || busy || (preview !== null && !preview.can_install)}
            pending={upgradeAction.pending}
            pendingText="升级中…"
            onClick={async () => {
              if (!request) return;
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
            }}
          >
            {!upgradeAction.pending && <ArrowUpCircle />}
            确认升级
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
