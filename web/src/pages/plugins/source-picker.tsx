import { Code2, FileArchive, FolderPlus, GitBranch, Package, Upload, X } from "lucide-react";
import { useRef, useState } from "react";

import type { PluginInstallPreview } from "@/api/resources";
import { Badge } from "@/components/ui/badge";
import { Banner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { bytesToBase64 } from "@/lib/plugins";
import { cn } from "@/lib/utils";

export type SourceTab = "zip" | "git" | "local";
export type LocalInstallMode = "managed" | "dev_source";

export interface ZipSelection {
  filename: string;
  base64: string;
  sizeBytes?: number;
}

function formatFileSize(bytes?: number): string | null {
  if (bytes === undefined || !Number.isFinite(bytes) || bytes < 0) return null;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export async function readZipSelection(file: File): Promise<ZipSelection> {
  const buffer =
    typeof file.arrayBuffer === "function"
      ? await file.arrayBuffer()
      : await new Promise<ArrayBuffer>((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result as ArrayBuffer);
          reader.onerror = () => reject(reader.error ?? new Error("读取失败"));
          reader.readAsArrayBuffer(file);
        });
  return {
    filename: file.name,
    base64: bytesToBase64(new Uint8Array(buffer)),
    sizeBytes: file.size,
  };
}

export function ZipFileDropzone({
  id,
  label,
  value,
  disabled,
  checking,
  onSelectFile,
  onClear,
}: {
  id: string;
  label: string;
  value: ZipSelection | null;
  disabled?: boolean;
  checking?: boolean;
  onSelectFile: (file: File) => void;
  onClear: () => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const sizeText = formatFileSize(value?.sizeBytes);

  const handleFile = (file: File | undefined) => {
    if (!file || disabled) return;
    onSelectFile(file);
  };

  return (
    <div className="flex flex-col gap-1.5">
      <Label id={`${id}-label`} className="text-body">
        {label}
      </Label>
      <div className="relative">
        <input
          ref={inputRef}
          id={id}
          aria-labelledby={`${id}-label`}
          type="file"
          accept=".zip,application/zip"
          disabled={disabled}
          className="peer sr-only"
          onChange={(event) => {
            const file = event.target.files?.[0];
            if (file) {
              handleFile(file);
            } else {
              onClear();
            }
          }}
        />

        {value ? (
          <div
            className={cn(
              "flex items-center gap-3 rounded-lg bg-inset/65 px-3 py-2.5 ring-1 ring-border-soft transition-colors",
              "peer-focus-visible:ring-2 peer-focus-visible:ring-ring",
              disabled && "opacity-55",
            )}
          >
            <div className="grid size-8 flex-none place-items-center rounded-md bg-card text-muted-foreground shadow-control ring-1 ring-border-soft">
              <FileArchive aria-hidden className="size-4" />
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate font-mono text-xs font-medium text-foreground">{value.filename}</p>
              <p className="mt-0.5 text-2xs tabular-nums text-faint">
                {checking
                  ? "正在校验插件清单与依赖…"
                  : sizeText
                    ? `${sizeText} · ZIP 安装包`
                    : "ZIP 安装包"}
              </p>
            </div>
            <div className="flex flex-none items-center gap-1">
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={disabled}
                onClick={() => inputRef.current?.click()}
              >
                更换
              </Button>
              <Button
                type="button"
                size="icon"
                variant="ghost"
                aria-label="移除已选 ZIP 文件"
                disabled={disabled}
                onClick={() => {
                  if (inputRef.current) inputRef.current.value = "";
                  onClear();
                }}
              >
                <X aria-hidden className="size-3.5" />
              </Button>
            </div>
          </div>
        ) : (
          <label
            htmlFor={id}
            onDragEnter={(event) => {
              event.preventDefault();
              if (!disabled) setDragging(true);
            }}
            onDragOver={(event) => {
              event.preventDefault();
              if (!disabled) setDragging(true);
            }}
            onDragLeave={(event) => {
              event.preventDefault();
              if (event.currentTarget.contains(event.relatedTarget as Node | null)) return;
              setDragging(false);
            }}
            onDrop={(event) => {
              event.preventDefault();
              setDragging(false);
              if (disabled) return;
              const file = event.dataTransfer.files?.[0];
              if (file) handleFile(file);
            }}
            className={cn(
              "flex cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border border-dashed px-4 py-5 text-center transition-[border-color,background-color,box-shadow] duration-150",
              dragging
                ? "border-ring bg-primary/[.05] ring-2 ring-ring/15"
                : "border-border bg-inset/40 hover:border-foreground/25 hover:bg-inset/70",
              "peer-focus-visible:border-ring peer-focus-visible:ring-2 peer-focus-visible:ring-ring/15",
              disabled && "pointer-events-none opacity-45",
            )}
          >
            <span className="grid size-8 place-items-center rounded-md bg-card text-muted-foreground shadow-control ring-1 ring-border-soft">
              <Upload aria-hidden className="size-4" />
            </span>
            <div className="flex flex-col gap-0.5">
              <span className="text-xs font-medium text-foreground">
                {dragging ? "松开以导入此 ZIP 文件" : "点击选择或拖拽 .zip 安装包"}
              </span>
              <span className="text-2xs text-faint">须包含声明 [tool.tradedag] 的 pyproject.toml</span>
            </div>
          </label>
        )}
      </div>
    </div>
  );
}

export function PluginSourceFields({
  idPrefix,
  tabsAriaLabel,
  zipLabel,
  gitRefLabel,
  localLabel,
  sourceTab,
  onSourceTabChange,
  zipFile,
  onSelectZipFile,
  onClearZipFile,
  zipChecking,
  repoUrl,
  onRepoUrlChange,
  gitRef,
  onGitRefChange,
  directory,
  onDirectoryChange,
  localMode,
  onLocalModeChange,
  disabled,
}: {
  idPrefix: string;
  tabsAriaLabel: string;
  zipLabel: string;
  gitRefLabel: string;
  localLabel: string;
  sourceTab: SourceTab;
  onSourceTabChange: (next: SourceTab) => void;
  zipFile: ZipSelection | null;
  onSelectZipFile: (file: File) => void;
  onClearZipFile: () => void;
  zipChecking?: boolean;
  repoUrl: string;
  onRepoUrlChange: (value: string) => void;
  gitRef: string;
  onGitRefChange: (value: string) => void;
  directory: string;
  onDirectoryChange: (value: string) => void;
  localMode?: LocalInstallMode;
  onLocalModeChange?: (mode: LocalInstallMode) => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex flex-col gap-3.5">
      <Tabs
        value={sourceTab}
        onValueChange={(value) => onSourceTabChange(value as SourceTab)}
      >
        <TabsList aria-label={tabsAriaLabel} className="grid w-full grid-cols-3">
          <TabsTrigger value="zip" disabled={disabled} className="gap-1.5">
            <Upload aria-hidden className="size-3.5" />
            ZIP 上传
          </TabsTrigger>
          <TabsTrigger value="git" disabled={disabled} className="gap-1.5">
            <GitBranch aria-hidden className="size-3.5" />
            Git 仓库
          </TabsTrigger>
          <TabsTrigger value="local" disabled={disabled} className="gap-1.5">
            <FolderPlus aria-hidden className="size-3.5" />
            本地目录
          </TabsTrigger>
        </TabsList>
      </Tabs>

      {sourceTab === "zip" && (
        <ZipFileDropzone
          id={`${idPrefix}-zip-file`}
          label={zipLabel}
          value={zipFile}
          disabled={disabled}
          checking={zipChecking}
          onSelectFile={onSelectZipFile}
          onClear={onClearZipFile}
        />
      )}

      {sourceTab === "git" && (
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-[minmax(0,1fr)_148px]">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${idPrefix}-git-url`} className="text-body">
              Git 仓库地址
            </Label>
            <Input
              id={`${idPrefix}-git-url`}
              className="font-mono"
              disabled={disabled}
              placeholder="https://github.com/owner/plugin.git"
              value={repoUrl}
              onChange={(event) => onRepoUrlChange(event.target.value)}
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${idPrefix}-git-ref`} className="text-body">
              {gitRefLabel}
            </Label>
            <Input
              id={`${idPrefix}-git-ref`}
              className="font-mono"
              disabled={disabled}
              placeholder="v1.0.0 或 main"
              value={gitRef}
              onChange={(event) => onGitRefChange(event.target.value)}
            />
          </div>
        </div>
      )}

      {sourceTab === "local" && (
        <div className="flex flex-col gap-2.5">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${idPrefix}-local-dir`} className="text-body">
              {localLabel}
            </Label>
            <Input
              id={`${idPrefix}-local-dir`}
              className="font-mono"
              disabled={disabled}
              placeholder="例如 C:\plugins\demo 或 /path/to/demo"
              value={directory}
              onChange={(event) => onDirectoryChange(event.target.value)}
            />
            <p className="text-2xs leading-relaxed text-faint">
              目录须包含标准 pyproject.toml（声明 [tool.tradedag] 与 tradedag.plugins 入口点）。
            </p>
          </div>

          {localMode && onLocalModeChange && (
            <div className="flex flex-col gap-1.5 rounded-lg bg-inset/60 p-2.5">
              <div className="flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 text-2xs font-medium text-foreground">
                  <Code2 aria-hidden className="size-3.5 text-muted-foreground" />
                  导入方式
                </span>
                <div className="inline-flex rounded-md bg-card p-0.5 ring-1 ring-border-soft">
                  <button
                    type="button"
                    disabled={disabled}
                    aria-pressed={localMode === "managed"}
                    onClick={() => onLocalModeChange("managed")}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 text-2xs transition-colors",
                      localMode === "managed"
                        ? "bg-inset font-medium text-foreground"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    复制安装
                  </button>
                  <button
                    type="button"
                    disabled={disabled}
                    aria-pressed={localMode === "dev_source"}
                    onClick={() => onLocalModeChange("dev_source")}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 text-2xs transition-colors",
                      localMode === "dev_source"
                        ? "bg-inset font-medium text-foreground"
                        : "text-muted-foreground hover:text-foreground",
                    )}
                  >
                    源码直连
                  </button>
                </div>
              </div>
              <p className="text-2xs leading-relaxed text-faint">
                {localMode === "dev_source"
                  ? "以可编辑方式（pip install -e）链接原目录供开发调试，卸载仅移除链接，不修改本地目录。"
                  : "构建并安装为项目虚拟环境中的标准 Python 插件包，支持统一升级与回退。"}
              </p>
            </div>
          )}
        </div>
      )}
    </div>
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
    <div className="flex flex-col gap-2.5 rounded-lg bg-inset/65 px-3.5 py-3 text-2xs">
      <div className="flex flex-wrap items-baseline gap-x-2.5 gap-y-1">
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
