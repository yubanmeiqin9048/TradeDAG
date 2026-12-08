/**
 * 插件与系统管理页：
 * - 「插件与接入」切页：一站式完成能力选用、共享配置编辑（敏感项留空保留原值/显式清空）与终端运行会话连接核验；
 *   右侧插件详情内也可直接一键启用/移出该插件所声明的能力，无需跨卡片跨页面折返跑。
 * - 「数据备份」切页：本机快照创建、完整性校验与隔离恢复（兼容 `#/system` 与 `#/plugins/backups` 深链）。
 */
import {
  AlertTriangle,
  Blocks,
  Check,
  DatabaseBackup,
  Eye,
  EyeOff,
  KeyRound,
  Package,
  Puzzle,
  Receipt,
  RefreshCw,
  RotateCcw,
  Save,
  Settings2,
  Trash2,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { ApiError } from "@/api/client";
import {
  api,
  type CapabilitySummaryView,
  type PluginConfigFieldView,
  type PluginConfigValue,
  type PluginConfigView,
  type PluginsOverview,
  type PluginView,
} from "@/api/resources";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { isUncertain, useAction } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { navigateHash, routeHref, type SystemTab } from "@/hooks/use-route";
import { useUnsavedGuard } from "@/hooks/use-unsaved-guard";
import { useWorkbenchStatus } from "@/hooks/use-status";
import { beijingDateTime, beijingTime } from "@/lib/format";
import { SERVICE, SERVICE_STATE } from "@/lib/labels";
import {
  buildCapabilitySelectionBody,
  buildPluginConfigUpdate,
  CAPABILITY_PLUGIN_STATE,
  createPluginConfigDraft,
  formatSelectionSummary,
  hasPendingRestart,
  isCapabilitySelectionDirty,
  isPluginConfigDirty,
  PLUGIN_CAPABILITY_STATE,
  PLUGIN_STATE,
  selectablePluginsForCapability,
  selectSingleCapability,
  toggleMultipleCapability,
  type PluginConfigDraft,
} from "@/lib/plugins";
import { cn } from "@/lib/utils";

import { BackupsPanel } from "./plugins/backups-panel";
import { TerminalSessionBar } from "./plugins/terminal-session";
import { FeeCard } from "./units/account-panels";
import { ACCOUNT_CHANGES } from "./units/shared";

/** Radix Select 不接受空字符串选项值，用哨兵值表示未选择或清空可选下拉项。 */
const EMPTY_SELECTION = "__empty__";

function capabilityDisplayName(
  capabilityId: string,
  capabilityNames: ReadonlyMap<string, string>,
): string {
  const fromOverview = capabilityNames.get(capabilityId);
  if (fromOverview) return fromOverview;
  if (capabilityId in SERVICE) {
    return SERVICE[capabilityId as keyof typeof SERVICE];
  }
  return capabilityId;
}

type ConfigWriteState = "writing" | "checking";
type SetConfigWriteState = (next: ConfigWriteState | undefined, expected?: ConfigWriteState) => void;

export function PluginsPage({
  tab = "plugins",
  pluginId,
}: {
  tab?: SystemTab;
  pluginId?: string;
} = {}) {
  const [activeTab, setActiveTab] = useState<SystemTab>(tab);
  useEffect(() => {
    setActiveTab(tab);
  }, [tab]);

  const [checkingCapabilities, setCheckingCapabilities] = useState<ReadonlySet<string>>();
  const [configWrites, setConfigWrites] = useState<ReadonlyMap<string, ConfigWriteState>>(() => new Map());
  const overview = usePoll((signal) => api.listPlugins(signal), [], {
    topics: ["status"],
    onRead: () => setCheckingCapabilities(undefined),
  });
  const fee = usePoll(
    (signal) => (activeTab === "fee-rule" ? api.feeRule(signal) : Promise.resolve(undefined)),
    [activeTab === "fee-rule"],
    ACCOUNT_CHANGES,
  );
  const feeMissing = !fee.data && fee.error?.problem.code === "missing_input";
  const status = useWorkbenchStatus();
  const [selectedPluginId, setSelectedPluginId] = useState<string | null>(pluginId ?? null);

  useEffect(() => {
    if (pluginId) setSelectedPluginId(pluginId);
  }, [pluginId]);

  const data = overview.data;
  const plugins = data?.plugins ?? [];
  const capabilities = data?.capabilities ?? [];

  const pluginNames = useMemo(() => {
    const map = new Map<string, string>();
    for (const p of plugins) map.set(p.plugin_id, p.name);
    return map;
  }, [plugins]);

  const capabilityNames = useMemo(() => {
    const map = new Map<string, string>();
    for (const c of capabilities) map.set(c.capability_id, c.name);
    return map;
  }, [capabilities]);

  const capabilityById = useMemo(() => {
    const map = new Map<string, CapabilitySummaryView>();
    for (const c of capabilities) map.set(c.capability_id, c);
    return map;
  }, [capabilities]);

  const activePlugin = useMemo(() => {
    if (plugins.length === 0) return null;
    if (selectedPluginId) {
      const matched = plugins.find((p) => p.plugin_id === selectedPluginId);
      if (matched) return matched;
    }
    return plugins[0];
  }, [plugins, selectedPluginId]);

  const restartRequired = hasPendingRestart(data);
  const initialLoading = overview.loading && !data;

  const handleChanged = () => {
    overview.invalidate();
    void overview.refresh();
    void status.refresh();
  };

  const handleCapabilitySaved = (updated: CapabilitySummaryView) => {
    overview.commit((prev) => {
      if (!prev) return prev;
      const nextCapabilities = prev.capabilities.map((cap) =>
        cap.capability_id === updated.capability_id ? updated : cap,
      );
      return {
        ...prev,
        capabilities: nextCapabilities,
        restart_required: nextCapabilities.some((cap) => cap.restart_required),
      };
    });
    void overview.refresh();
    void status.refresh();
  };

  const switchTab = (next: SystemTab) => {
    navigateHash(routeHref.system(next), () => setActiveTab(next));
  };

  const selectPlugin = (nextPluginId: string) => {
    navigateHash(routeHref.plugin(nextPluginId), () => setSelectedPluginId(nextPluginId));
  };

  return (
    <div className="flex h-full min-h-[560px] flex-col gap-3 overflow-hidden px-5 py-4">
      <div className="flex flex-none flex-wrap items-center justify-between gap-3">
        <Tabs value={activeTab} onValueChange={(v) => switchTab(v as SystemTab)}>
          <TabsList aria-label="系统与规则管理切页">
            <TabsTrigger value="plugins" className="gap-1.5 px-3">
              <Puzzle className="size-3.5" />
              <span>插件与接入</span>
              {plugins.length > 0 && (
                <span className="rounded bg-overlay/[.06] px-1.5 py-px font-mono text-2xs text-muted-foreground">
                  {plugins.length}
                </span>
              )}
            </TabsTrigger>
            <TabsTrigger value="fee-rule" className="gap-1.5 px-3">
              <Receipt className="size-3.5" />
              <span>A 股交易费用</span>
            </TabsTrigger>
            <TabsTrigger value="backups" className="gap-1.5 px-3">
              <DatabaseBackup className="size-3.5" />
              <span>数据备份</span>
            </TabsTrigger>
          </TabsList>
        </Tabs>

        {activeTab === "plugins" && (
          <RefreshButton
            label="刷新"
            tip="重新读取插件列表、能力状态与终端连接核验结果"
            refreshing={overview.refreshing}
            onRefresh={() => Promise.all([overview.reload(), status.reload()]).then(([ok]) => ok)}
          />
        )}
        {activeTab === "fee-rule" && (
          <RefreshButton
            label="刷新"
            tip="重新读取账户统一交易费用配置"
            refreshing={fee.refreshing}
            onRefresh={() => fee.reload()}
          />
        )}
      </div>

      {activeTab === "backups" ? (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <BackupsPanel />
        </div>
      ) : activeTab === "fee-rule" ? (
        <section className="flex min-h-0 flex-1 flex-col overflow-y-auto pr-0.5">
          {fee.data || feeMissing ? (
            <FeeCard key={JSON.stringify(fee.data ?? null)} rule={fee.data} onSaved={() => void fee.refresh()} />
          ) : fee.loading ? (
            <Card className="mx-auto w-full max-w-4xl overflow-hidden">
              <CardHeader title="A 股交易费用" hint="对本账户所有交易单元生效" />
              <div className="grid grid-cols-2 gap-4 p-4">
                <Skeleton className="h-24 w-full rounded-lg" />
                <Skeleton className="h-24 w-full rounded-lg" />
                <Skeleton className="h-24 w-full rounded-lg" />
                <Skeleton className="h-24 w-full rounded-lg" />
              </div>
            </Card>
          ) : (
            <Card className="mx-auto w-full max-w-4xl">
              <CardHeader title="A 股交易费用" />
              <EmptyState
                compact
                tone="warn"
                title="A 股交易费用读取失败"
                description={fee.error?.problem.message ?? "请稍后重试"}
                action={
                  <Button size="sm" variant="secondary" onClick={() => void fee.refresh()}>
                    <RefreshCw />
                    重新读取
                  </Button>
                }
              />
            </Card>
          )}
        </section>
      ) : (
        <>
          {(restartRequired || data?.directory_error || (overview.error && data)) && (
            <div className="flex flex-none flex-col gap-2">
              {restartRequired && (
                <Banner tone="warn" variant="inline" role="status">
                  存在已保存的插件配置或能力选择变更，需要重启工作台后才会生效；重启前仍沿用本次启动时的插件与配置。
                </Banner>
              )}
              {data?.directory_error && (
                <Banner tone="fail" variant="inline" role="alert">
                  插件目录读取受限：{data.directory_error}
                </Banner>
              )}
              {overview.error && data && (
                <Banner
                  tone="warn"
                  variant="inline"
                  role="alert"
                  action={
                    <Button size="sm" variant="secondary" onClick={() => void overview.refresh()}>
                      <RefreshCw />
                      重试读取
                    </Button>
                  }
                >
                  {overview.error.problem.message}
                </Banner>
              )}
            </div>
          )}

          {initialLoading ? (
            <PluginsSkeleton />
          ) : !data ? (
            <Card className="flex flex-1 items-center justify-center">
              <EmptyState
                tone="warn"
                title="读取插件目录失败"
                description={overview.error?.problem.message ?? "未能获取插件列表与能力状态，请重试"}
                action={
                  <Button size="sm" variant="secondary" onClick={() => void overview.refresh()}>
                    <RefreshCw />
                    重试读取
                  </Button>
                }
              />
            </Card>
          ) : (
            <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 overflow-y-auto lg:grid-cols-12 lg:overflow-hidden">
              <div className="flex min-h-0 flex-col gap-4 lg:col-span-5 lg:overflow-y-auto lg:pr-1 lg:pb-1">
                <CapabilitiesCard
                  overview={data}
                  pluginNames={pluginNames}
                  checkingCapabilities={checkingCapabilities}
                  readError={overview.error}
                  onRefresh={() => void overview.refresh()}
                  onFocusPlugin={selectPlugin}
                  onTerminalConnected={() => {
                    void overview.refresh();
                    void status.refresh();
                  }}
                  onMutateStart={() => {
                    overview.invalidate();
                    if (checkingCapabilities?.size) void overview.refresh();
                  }}
                  onUncertain={(id) => {
                    setCheckingCapabilities((current) => new Set([...(current ?? []), id]));
                    handleChanged();
                  }}
                  onSaved={handleCapabilitySaved}
                />
                <PluginsDirectoryCard
                  plugins={plugins}
                  selectedId={activePlugin?.plugin_id ?? null}
                  capabilityNames={capabilityNames}
                  onSelect={selectPlugin}
                />
              </div>

              <div className="flex min-h-0 flex-col lg:col-span-7 lg:overflow-y-auto lg:pr-1 lg:pb-1">
                {plugins
                  .filter((plugin) => plugin === activePlugin || configWrites.has(plugin.plugin_id))
                  .map((plugin) => {
                    const visible = plugin === activePlugin;
                    const id = plugin.plugin_id;
                    return (
                      <div key={id} className={visible ? "contents" : undefined} hidden={!visible}>
                        <PluginDetailCard
                          plugin={plugin}
                          visible={visible}
                          capabilityNames={capabilityNames}
                          capabilityById={capabilityById}
                          checkingCapabilities={checkingCapabilities}
                          writeState={configWrites.get(id)}
                          setWriteState={(next, expected) =>
                            setConfigWrites((current) => {
                              if (current.get(id) === next || (expected && current.get(id) !== expected)) {
                                return current;
                              }
                              const updated = new Map(current);
                              if (next) updated.set(id, next);
                              else updated.delete(id);
                              return updated;
                            })
                          }
                          onCapabilityMutateStart={() => {
                            overview.invalidate();
                            if (checkingCapabilities?.size) void overview.refresh();
                          }}
                          onCapabilityUncertain={(capId) => {
                            setCheckingCapabilities((current) => new Set([...(current ?? []), capId]));
                            handleChanged();
                          }}
                          onCapabilitySaved={handleCapabilitySaved}
                          onChanged={handleChanged}
                        />
                      </div>
                    );
                  })}
                {!activePlugin && (
                  <Card className="flex min-h-[280px] flex-1 items-center justify-center">
                    <EmptyState
                      icon={Puzzle}
                      title="尚未发现任何插件"
                      description="可将兼容插件源码目录放入 plugins/<plugin_id>/ 后重启工作台；未安装插件时仍可维护工作流、公式与账本。"
                    />
                  </Card>
                )}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function PluginsSkeleton() {
  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 lg:grid-cols-12">
      <div className="flex flex-col gap-4 lg:col-span-5">
        <Card className="p-4">
          <Skeleton className="h-5 w-28" />
          <div className="mt-3 flex flex-col gap-3">
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-24 w-full" />
          </div>
        </Card>
        <Card className="p-4">
          <Skeleton className="h-5 w-24" />
          <div className="mt-3 flex flex-col gap-2">
            <Skeleton className="h-14 w-full" />
            <Skeleton className="h-14 w-full" />
          </div>
        </Card>
      </div>
      <Card className="p-4 lg:col-span-7">
        <Skeleton className="h-6 w-40" />
        <div className="mt-4 flex flex-col gap-3">
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
        </div>
      </Card>
    </div>
  );
}

/** 左上卡：宿主已注册能力的插件选用（单选 / 多选）与终端就地连接核验。 */
function CapabilitiesCard({
  overview,
  pluginNames,
  checkingCapabilities,
  readError,
  onRefresh,
  onFocusPlugin,
  onTerminalConnected,
  onMutateStart,
  onUncertain,
  onSaved,
}: {
  overview: PluginsOverview;
  pluginNames: ReadonlyMap<string, string>;
  checkingCapabilities: ReadonlySet<string> | undefined;
  readError: ApiError | undefined;
  onRefresh: () => void;
  onFocusPlugin: (pluginId: string) => void;
  onTerminalConnected: () => void;
  onMutateStart: () => void;
  onUncertain: (id: string) => void;
  onSaved: (updated: CapabilitySummaryView) => void;
}) {
  const anyRestart = overview.capabilities.some((c) => c.restart_required);
  const anyIssue = overview.capabilities.some(
    (c) => c.service_state === "failed" || c.service_state === "limited",
  );
  const accentClass = anyRestart ? "bg-warn" : anyIssue ? "bg-warn" : "bg-ok";

  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <div aria-hidden className={cn("h-[3px] flex-none transition-colors", accentClass)} />
      <CardHeader
        title={
          <>
            <Blocks aria-hidden className="size-3.5 text-muted-foreground" />
            <span>能力选用与接入</span>
            <span className="rounded bg-overlay/[.06] px-1.5 py-0.5 font-mono text-2xs font-medium text-muted-foreground tabular-nums">
              {overview.capabilities.length}
            </span>
          </>
        }
        hint="选用变更重启后生效；终端接入直接在此连接并核验原账户"
      />

      {overview.capabilities.length === 0 ? (
        <EmptyState compact icon={Blocks} title="当前未注册可配置能力" />
      ) : (
        <div className="divide-y divide-border-soft">
          {overview.capabilities.map((cap) => (
            <CapabilitySelectionRow
              key={cap.capability_id}
              capability={cap}
              plugins={overview.plugins}
              pluginNames={pluginNames}
              checking={checkingCapabilities?.has(cap.capability_id) ?? false}
              readError={readError}
              onRefresh={onRefresh}
              onFocusPlugin={onFocusPlugin}
              onTerminalConnected={onTerminalConnected}
              onMutateStart={onMutateStart}
              onUncertain={() => onUncertain(cap.capability_id)}
              onSaved={onSaved}
            />
          ))}
        </div>
      )}
    </Card>
  );
}

function CapabilitySelectionRow({
  capability: cap,
  plugins,
  pluginNames,
  checking,
  readError,
  onRefresh,
  onFocusPlugin,
  onTerminalConnected,
  onMutateStart,
  onUncertain,
  onSaved,
}: {
  capability: CapabilitySummaryView;
  plugins: readonly PluginView[];
  pluginNames: ReadonlyMap<string, string>;
  checking: boolean;
  readError: ApiError | undefined;
  onRefresh: () => void;
  onFocusPlugin: (pluginId: string) => void;
  onTerminalConnected: () => void;
  onMutateStart: () => void;
  onUncertain: () => void;
  onSaved: (updated: CapabilitySummaryView) => void;
}) {
  const configuredKey = JSON.stringify(cap.configured_selection);
  const lastConfiguredKeyRef = useRef(configuredKey);
  const [syncedSelection, setSyncedSelection] = useState<readonly string[]>(() => cap.configured_selection);
  const [draft, setDraft] = useState<string[]>(() => [...cap.configured_selection]);
  const save = useAction(api.selectCapabilityPlugins, onUncertain);
  const dirty = isCapabilitySelectionDirty(syncedSelection, draft, cap.selection);
  useUnsavedGuard(dirty, `${cap.name}选用`, () => setDraft([...syncedSelection]));
  const locked = save.pending || checking;

  useEffect(() => {
    if (configuredKey !== lastConfiguredKeyRef.current) {
      lastConfiguredKeyRef.current = configuredKey;
      setSyncedSelection(cap.configured_selection);
      if (!dirty) setDraft([...cap.configured_selection]);
    }
  }, [configuredKey, cap.configured_selection, dirty]);

  const selectable = useMemo(
    () => selectablePluginsForCapability(plugins, cap.capability_id),
    [plugins, cap.capability_id],
  );
  const selectableIds = useMemo(() => new Set(selectable.map((p) => p.plugin_id)), [selectable]);
  const unavailableSelected = draft.filter((id) => !selectableIds.has(id));

  const [pluginLabel, pluginTone] = CAPABILITY_PLUGIN_STATE[cap.plugin_state];
  const [serviceLabel, serviceTone] = SERVICE_STATE[cap.service_state];

  const handleSave = async () => {
    if (!dirty || locked) return;
    const body = buildCapabilitySelectionBody(cap.selection, draft);
    onMutateStart();
    const updated = await save.run(cap.capability_id, body);
    if (updated) {
      lastConfiguredKeyRef.current = JSON.stringify(updated.configured_selection);
      setSyncedSelection(updated.configured_selection);
      setDraft([...updated.configured_selection]);
      toast.success(
        `已保存${cap.name}选用`,
        updated.restart_required ? "变更将在重启工作台后生效" : "已与当前运行配置一致",
      );
      onSaved(updated);
    }
  };

  return (
    <section aria-label={`${cap.name}能力选用`} className="flex flex-col gap-2.5 px-4 py-3.5">
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="text-xs font-semibold text-foreground">{cap.name}</span>
        <span className="font-mono text-2xs text-faint">
          {cap.capability_id} · v{cap.api_version}
        </span>
        <Badge tone="mute">{cap.selection === "single" ? "单选" : "多选"}</Badge>
        {cap.restart_required && <Badge tone="warn">需要重启生效</Badge>}
        <div className="ml-auto flex items-center gap-1.5">
          <Tip content="插件加载与启动汇总状态（不代表外部服务可达）">
            <Badge tone={pluginTone}>{pluginLabel}</Badge>
          </Tip>
          <Tip
            content={
              cap.checked_at
                ? `外部可达状态 · 最近观测：${beijingDateTime(cap.checked_at)}`
                : "外部可达状态 · 尚未产生外部读取"
            }
          >
            <Badge tone={serviceTone} dot>
              外部：{serviceLabel}
            </Badge>
          </Tip>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2 rounded-md border border-border-soft bg-inset/45 px-2.5 py-2 text-2xs">
        <div className="min-w-0">
          <span className="block text-faint">本次启动生效</span>
          {cap.active_selection.length === 1 && pluginNames.has(cap.active_selection[0]) ? (
            <button
              type="button"
              onClick={() => onFocusPlugin(cap.active_selection[0])}
              className="mt-0.5 block max-w-full truncate font-medium text-info hover:underline"
            >
              {formatSelectionSummary(cap.active_selection, pluginNames)}
            </button>
          ) : (
            <span className="mt-0.5 block truncate font-medium text-body">
              {formatSelectionSummary(cap.active_selection, pluginNames)}
            </span>
          )}
        </div>
        <div className="min-w-0">
          <span className="block text-faint">已保存选用</span>
          <span className="mt-0.5 block truncate font-medium text-body">
            {formatSelectionSummary(cap.configured_selection, pluginNames)}
          </span>
        </div>
      </div>

      {cap.reason && (
        <p
          className={cn(
            "text-2xs leading-relaxed break-words",
            serviceTone === "fail" ? "text-fail-fg" : serviceTone === "warn" ? "text-warn-fg" : "text-muted-foreground",
          )}
        >
          {cap.reason}
          {cap.checked_at && (
            <span className="ml-1.5 font-mono text-faint">（{beijingTime(cap.checked_at)}）</span>
          )}
        </p>
      )}

      {cap.capability_id === "terminal" && (
        <TerminalSessionBar capability={cap} onConnected={onTerminalConnected} />
      )}

      {cap.selection === "single" ? (
        <div className="flex items-center gap-2">
          <Select
            value={draft[0] ?? EMPTY_SELECTION}
            disabled={locked}
            onValueChange={(next) => {
              save.reset();
              const chosen = next === EMPTY_SELECTION ? null : next;
              setDraft(selectSingleCapability(chosen));
              if (chosen) onFocusPlugin(chosen);
            }}
          >
            <SelectTrigger aria-label={`${cap.name}选用插件`} className="flex-1">
              <SelectValue placeholder="未选择（无）" />
            </SelectTrigger>
            <SelectContent>
              <SelectGroup>
                <SelectItem value={EMPTY_SELECTION}>未选择（无）</SelectItem>
                {unavailableSelected.map((id) => (
                  <SelectItem key={id} value={id} disabled>
                    {pluginNames.get(id) ?? id}（当前不可选）
                  </SelectItem>
                ))}
                {selectable.map((plugin) => (
                  <SelectItem key={plugin.plugin_id} value={plugin.plugin_id}>
                    {plugin.name} · {plugin.version ?? "版本未知"}
                  </SelectItem>
                ))}
              </SelectGroup>
            </SelectContent>
          </Select>
        </div>
      ) : (
        <div className="flex flex-col gap-1.5 rounded-md border border-border-soft bg-inset/35 p-2.5">
          {selectable.length === 0 && unavailableSelected.length === 0 ? (
            <span className="text-2xs text-faint">暂无提供兼容「{cap.name}」能力的插件。</span>
          ) : (
            <>
              {selectable.map((plugin) => {
                const checked = draft.includes(plugin.plugin_id);
                const checkboxId = `cap-${cap.capability_id}-${plugin.plugin_id}`;
                return (
                  <label
                    key={plugin.plugin_id}
                    htmlFor={checkboxId}
                    className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-xs transition-colors hover:bg-overlay/[.04]"
                  >
                    <Checkbox
                      id={checkboxId}
                      aria-label={plugin.name}
                      checked={checked}
                      disabled={locked}
                      onCheckedChange={(next) => {
                        save.reset();
                        setDraft((prev) => toggleMultipleCapability(prev, plugin.plugin_id, next === true));
                      }}
                    />
                    <span className="min-w-0 flex-1 truncate font-medium text-foreground">{plugin.name}</span>
                    <span className="font-mono text-2xs text-faint">
                      {plugin.plugin_id} · {plugin.version ?? "版本未知"}
                    </span>
                  </label>
                );
              })}
              {unavailableSelected.map((id) => {
                const checkboxId = `cap-${cap.capability_id}-missing-${id}`;
                return (
                  <label
                    key={id}
                    htmlFor={checkboxId}
                    className="flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-xs text-warn-fg transition-colors hover:bg-overlay/[.04]"
                  >
                    <Checkbox
                      id={checkboxId}
                      aria-label={pluginNames.get(id) ?? id}
                      checked
                      disabled={locked}
                      onCheckedChange={(next) => {
                        save.reset();
                        setDraft((prev) => toggleMultipleCapability(prev, id, next === true));
                      }}
                    />
                    <span className="min-w-0 flex-1 truncate font-medium">{pluginNames.get(id) ?? id}</span>
                    <span className="text-2xs">当前不可用（可取消勾选）</span>
                  </label>
                );
              })}
            </>
          )}
          <div className="mt-1 flex items-center justify-between border-t border-border-soft pt-1.5 text-2xs text-faint">
            <span>
              {draft.length === 0 ? "当前为空选择（不启用任何插件）" : `已勾选 ${draft.length} 个插件`}
            </span>
            {draft.length > 0 && !locked && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                onClick={() => {
                  save.reset();
                  setDraft([]);
                }}
              >
                清空已选
              </Button>
            )}
          </div>
        </div>
      )}

      {checking ? (
        <WriteVerification error={readError} onRefresh={onRefresh} />
      ) : (
        <ErrorBanner error={save.error && !isUncertain(save.error) ? save.error : undefined} />
      )}

      <div className="flex items-center justify-between gap-2">
        <span className="text-2xs text-faint">
          {dirty ? "有未保存的选择修改" : "与已保存选择一致"}
        </span>
        <div className="flex items-center gap-1.5">
          {dirty && !locked && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => {
                save.reset();
                setDraft([...syncedSelection]);
              }}
            >
              <RotateCcw />
              还原
            </Button>
          )}
          <Button
            type="button"
            size="sm"
            variant={dirty ? "primary" : "secondary"}
            disabled={!dirty || locked}
            pending={save.pending}
            pendingText="保存中…"
            onClick={() => void handleSave()}
          >
            {!save.pending && <Save />}
            保存选用
          </Button>
        </div>
      </div>
    </section>
  );
}

/** 左下卡：所有已发现或已选用插件目录列表。 */
function PluginsDirectoryCard({
  plugins,
  selectedId,
  capabilityNames,
  onSelect,
}: {
  plugins: readonly PluginView[];
  selectedId: string | null;
  capabilityNames: ReadonlyMap<string, string>;
  onSelect: (pluginId: string) => void;
}) {
  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            <Puzzle aria-hidden className="size-3.5 text-muted-foreground" />
            <span>插件列表</span>
            <span className="rounded bg-overlay/[.06] px-1.5 py-0.5 font-mono text-2xs font-medium text-muted-foreground tabular-nums">
              {plugins.length}
            </span>
          </>
        }
        hint="点击插件查看详情、就地启用能力或编辑共享配置"
      />

      {plugins.length === 0 ? (
        <EmptyState compact icon={Puzzle} title="未发现插件" description="plugins/ 目录下暂无插件源码目录" />
      ) : (
        <ul className="divide-y divide-border-soft" role="list" aria-label="插件列表">
          {plugins.map((plugin) => {
            const active = plugin.plugin_id === selectedId;
            const [stateLabel, stateTone] = PLUGIN_STATE[plugin.state];
            return (
              <li key={plugin.plugin_id}>
                <button
                  type="button"
                  aria-current={active ? "true" : undefined}
                  onClick={() => onSelect(plugin.plugin_id)}
                  className={cn(
                    "flex w-full flex-col gap-1.5 px-4 py-3 text-left transition-colors hover:bg-overlay/[.03] focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-inset",
                    active && "bg-primary/8 ring-1 ring-primary/25 ring-inset",
                  )}
                >
                  <div className="flex items-center gap-2">
                    <span className="truncate text-xs font-semibold text-foreground">{plugin.name}</span>
                    <span className="font-mono text-2xs text-faint">{plugin.plugin_id}</span>
                    <Badge tone={stateTone} dot className="ml-auto flex-none">
                      {stateLabel}
                    </Badge>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5 text-2xs text-faint">
                    <span className="font-mono">版本 {plugin.version ?? "未知"}</span>
                    {plugin.framework_version !== null && (
                      <span className="font-mono">· 框架 v{plugin.framework_version}</span>
                    )}
                    {plugin.capabilities.map((cap) => {
                      const [capLabel, capTone] = PLUGIN_CAPABILITY_STATE[cap.state];
                      return (
                        <Badge key={cap.capability_id} tone={capTone}>
                          {capabilityDisplayName(cap.capability_id, capabilityNames)}
                          {cap.declared_version !== null ? ` v${cap.declared_version}` : ""}
                          {cap.selected ? " · 已选" : ` · ${capLabel}`}
                        </Badge>
                      );
                    })}
                  </div>

                  {plugin.reason && (
                    <p className="line-clamp-2 text-2xs leading-relaxed text-muted-foreground">{plugin.reason}</p>
                  )}

                  {plugin.state === "load_failed" && plugin.dependencies.length > 0 && (
                    <div className="flex flex-wrap items-center gap-1 text-2xs text-warn-fg">
                      <Package className="size-3 flex-none" />
                      <span>声明依赖：{plugin.dependencies.join(", ")}</span>
                    </div>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

/** 右栏：选中插件的元信息、能力就地启用控制、依赖提示与跨能力共享配置表单。 */
function PluginDetailCard({
  plugin,
  visible,
  capabilityNames,
  capabilityById,
  checkingCapabilities,
  writeState,
  setWriteState,
  onCapabilityMutateStart,
  onCapabilityUncertain,
  onCapabilitySaved,
  onChanged,
}: {
  plugin: PluginView;
  visible: boolean;
  capabilityNames: ReadonlyMap<string, string>;
  capabilityById: ReadonlyMap<string, CapabilitySummaryView>;
  checkingCapabilities: ReadonlySet<string> | undefined;
  writeState: ConfigWriteState | undefined;
  setWriteState: SetConfigWriteState;
  onCapabilityMutateStart: () => void;
  onCapabilityUncertain: (capabilityId: string) => void;
  onCapabilitySaved: (updated: CapabilitySummaryView) => void;
  onChanged: () => void;
}) {
  const [stateLabel, stateTone] = PLUGIN_STATE[plugin.state];
  const [togglingCapId, setTogglingCapId] = useState<string | null>(null);
  const quickSelect = useAction(
    api.selectCapabilityPlugins,
    () => {
      if (togglingCapId) onCapabilityUncertain(togglingCapId);
    },
  );

  const accentClass =
    stateTone === "fail"
      ? "bg-destructive"
      : stateTone === "warn"
        ? "bg-warn"
        : stateTone === "ok"
          ? "bg-ok"
          : "bg-border";

  const handleQuickToggle = async (summary: CapabilitySummaryView, enable: boolean) => {
    setTogglingCapId(summary.capability_id);
    const nextIds =
      summary.selection === "single"
        ? selectSingleCapability(enable ? plugin.plugin_id : null)
        : toggleMultipleCapability(summary.configured_selection, plugin.plugin_id, enable);
    const body = buildCapabilitySelectionBody(summary.selection, nextIds);
    onCapabilityMutateStart();
    const updated = await quickSelect.run(summary.capability_id, body);
    setTogglingCapId(null);
    if (updated) {
      toast.success(
        enable ? `已为「${summary.name}」启用 ${plugin.name}` : `已从「${summary.name}」移出 ${plugin.name}`,
        updated.restart_required ? "变更将在重启工作台后生效" : "已与当前运行配置一致",
      );
      onCapabilitySaved(updated);
    }
  };

  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <div aria-hidden className={cn("h-[3px] flex-none transition-colors", accentClass)} />
      <CardHeader
        title={
          <>
            <Settings2 aria-hidden className="size-3.5 text-muted-foreground" />
            <span>{plugin.name}</span>
            <span className="font-mono text-2xs font-normal text-faint">{plugin.plugin_id}</span>
          </>
        }
        hint="同一插件仅维护一份共享配置，适用于其提供的全部能力；配置变更重启后生效"
        aside={
          <Badge tone={stateTone} dot>
            {stateLabel}
          </Badge>
        }
      />

      <div className="flex flex-col gap-3 border-b border-border-soft bg-inset/35 px-4 py-3.5">
        <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-2xs">
          <span>
            <span className="text-faint">插件标识：</span>
            <span className="font-mono text-body">{plugin.plugin_id}</span>
          </span>
          <span>
            <span className="text-faint">版本：</span>
            <span className="font-mono text-body">{plugin.version ?? "未知"}</span>
          </span>
          <span>
            <span className="text-faint">框架版本：</span>
            <span className="font-mono text-body">
              {plugin.framework_version !== null ? `v${plugin.framework_version}` : "未知"}
            </span>
          </span>
        </div>

        {plugin.reason && (
          <Banner tone={stateTone === "fail" ? "fail" : stateTone === "warn" ? "warn" : "info"} variant="inline">
            {plugin.reason}
          </Banner>
        )}

        {plugin.dependencies.length > 0 && (
          <div
            className={cn(
              "flex flex-col gap-1.5 rounded-md border px-3 py-2 text-2xs",
              plugin.state === "load_failed"
                ? "border-warn/30 bg-warn/8 text-warn-fg"
                : "border-border-soft bg-inset/60 text-body",
            )}
          >
            <div className="flex items-center gap-1.5 font-medium">
              <Package className="size-3.5 flex-none" />
              <span>
                {plugin.state === "load_failed"
                  ? "加载失败 — 插件声明的第三方依赖（请按需自行安装）"
                  : "插件声明的依赖列表"}
              </span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {plugin.dependencies.map((dep) => (
                <code
                  key={dep}
                  className="rounded border border-border-soft bg-card px-1.5 py-0.5 font-mono text-2xs text-foreground"
                >
                  {dep}
                </code>
              ))}
            </div>
          </div>
        )}

        {plugin.capabilities.length > 0 && (
          <div className="flex flex-col gap-1.5">
            <span className="text-2xs font-medium text-faint">声明的能力与就地启用</span>
            <div className="flex flex-col gap-1.5">
              {plugin.capabilities.map((cap) => {
                const [capLabel, capTone] = PLUGIN_CAPABILITY_STATE[cap.state];
                const summary = capabilityById.get(cap.capability_id);
                const capName = capabilityDisplayName(cap.capability_id, capabilityNames);
                const configuredSelected = summary?.configured_selection.includes(plugin.plugin_id) ?? cap.selected;
                const canQuickToggle =
                  Boolean(summary) &&
                  plugin.configurable &&
                  cap.state !== "incompatible" &&
                  !(checkingCapabilities?.has(cap.capability_id) ?? false);
                const rowPending = quickSelect.pending && togglingCapId === cap.capability_id;

                return (
                  <div
                    key={cap.capability_id}
                    className="flex flex-wrap items-center gap-2 rounded-md border border-border-soft bg-card/60 px-2.5 py-1.5 text-2xs"
                  >
                    <span className="font-medium text-foreground">{capName}</span>
                    <span className="font-mono text-faint">
                      {cap.capability_id}
                      {cap.declared_version !== null ? ` v${cap.declared_version}` : ""}
                    </span>
                    {cap.selected && <Badge tone="live">运行中已选</Badge>}
                    <Badge tone={capTone}>{capLabel}</Badge>
                    {cap.reason && <span className="min-w-0 flex-1 text-muted-foreground">{cap.reason}</span>}

                    {summary && canQuickToggle && (
                      <div className="ml-auto flex items-center gap-1.5">
                        {configuredSelected ? (
                          <Button
                            size="sm"
                            variant="ghost"
                            className="h-6 px-2"
                            disabled={quickSelect.pending}
                            pending={rowPending}
                            pendingText="保存中…"
                            onClick={() => void handleQuickToggle(summary, false)}
                          >
                            {!rowPending && <Check className="text-ok-fg" />}
                            已保存选用（点击停用）
                          </Button>
                        ) : (
                          <Button
                            size="sm"
                            variant="secondary"
                            className="h-6 px-2"
                            disabled={quickSelect.pending}
                            pending={rowPending}
                            pendingText="保存中…"
                            onClick={() => void handleQuickToggle(summary, true)}
                          >
                            {summary.selection === "single" ? `设为当前${capName}` : `加入${capName}`}
                          </Button>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
            <ErrorBanner
              error={quickSelect.error && !isUncertain(quickSelect.error) ? quickSelect.error : undefined}
            />
          </div>
        )}
      </div>

      {plugin.configurable ? (
        <PluginConfigPanel
          plugin={plugin}
          visible={visible}
          writeState={writeState}
          setWriteState={setWriteState}
          onChanged={onChanged}
        />
      ) : (
        <EmptyState
          compact
          tone="warn"
          icon={AlertTriangle}
          title="当前插件不可编辑配置"
          description={
            plugin.state === "not_found"
              ? "未在 plugins/ 目录中发现该插件源码目录；若已移除，请在左侧能力选用中取消勾选并重启。"
              : (plugin.reason ?? "该插件加载失败或框架版本不兼容，修复后重启工作台方可编辑配置。")
          }
        />
      )}
    </Card>
  );
}

function PluginConfigPanel({
  plugin,
  visible,
  writeState,
  setWriteState,
  onChanged,
}: {
  plugin: PluginView;
  visible: boolean;
  writeState: ConfigWriteState | undefined;
  setWriteState: SetConfigWriteState;
  onChanged: () => void;
}) {
  const poll = usePoll((signal) => api.getPluginConfig(plugin.plugin_id, signal), [plugin.plugin_id], {
    topics: ["status"],
    onRead: () => setWriteState(undefined, "checking"),
  });
  const view = poll.data;

  if (poll.loading && !view) {
    return (
      <div className="flex flex-col gap-3 px-4 py-4">
        <Skeleton className="h-4 w-24" />
        <Skeleton className="h-8 w-full" />
        <Skeleton className="h-8 w-full" />
      </div>
    );
  }

  if (!view) {
    return (
      <EmptyState
        compact
        tone="warn"
        title="读取插件配置失败"
        description={poll.error?.problem.message ?? "未能获取插件配置字段定义"}
        action={
          <Button size="sm" variant="secondary" onClick={() => void poll.refresh()}>
            <RefreshCw />
            重试读取
          </Button>
        }
      />
    );
  }

  return (
    <PluginConfigForm
      key={view.plugin_id}
      plugin={plugin}
      view={view}
      visible={visible}
      writeState={writeState}
      onWriteSettled={() => setWriteState(undefined, "writing")}
      readError={poll.error}
      onRefresh={() => void poll.refresh()}
      onMutateStart={() => {
        setWriteState("writing");
        poll.invalidate();
      }}
      onUncertain={() => {
        setWriteState("checking", "writing");
        poll.invalidate();
        void poll.refresh();
        onChanged();
      }}
      onUpdated={(updated) => {
        poll.commit(updated);
        void poll.refresh();
        onChanged();
      }}
    />
  );
}

function PluginConfigForm({
  plugin,
  view,
  visible,
  writeState,
  onWriteSettled,
  readError,
  onRefresh,
  onMutateStart,
  onUncertain,
  onUpdated,
}: {
  plugin: PluginView;
  view: PluginConfigView;
  visible: boolean;
  writeState: ConfigWriteState | undefined;
  onWriteSettled: () => void;
  readError: ApiError | undefined;
  onRefresh: () => void;
  onMutateStart: () => void;
  onUncertain: () => void;
  onUpdated: (next: PluginConfigView) => void;
}) {
  const serverKey = `${JSON.stringify(view.values)}:${JSON.stringify(view.secrets)}`;
  const lastServerKeyRef = useRef(serverKey);
  const [syncedView, setSyncedView] = useState<PluginConfigView>(view);
  const [draft, setDraft] = useState<PluginConfigDraft>(() => createPluginConfigDraft(view));
  const [revealedSecrets, setRevealedSecrets] = useState<Record<string, boolean>>({});
  const [clearTarget, setClearTarget] = useState<PluginConfigFieldView | null>(null);
  const [lastCmd, setLastCmd] = useState<"save" | "clear">("save");
  const save = useAction(api.savePluginConfig, onUncertain);
  const clearSecret = useAction(api.clearPluginSecret, onUncertain);
  const lastError = lastCmd === "save" ? save.error : clearSecret.error;
  const activeError = lastError && !isUncertain(lastError) ? lastError : undefined;

  useEffect(() => {
    if (serverKey !== lastServerKeyRef.current) {
      lastServerKeyRef.current = serverKey;
      const baseline = createPluginConfigDraft(syncedView);
      setSyncedView(view);
      setDraft((current) => {
        const next = createPluginConfigDraft(view);
        for (const field of view.fields) {
          const key = field.key;
          if (field.kind === "secret") {
            next.secrets[key] = current.secrets[key] ?? "";
          } else if (current.values[key] !== baseline.values[key]) {
            next.values[key] = current.values[key];
          }
        }
        return next;
      });
    }
  }, [serverKey, syncedView, view]);

  const dirty = isPluginConfigDirty(syncedView, draft);
  useUnsavedGuard(dirty, `${plugin.name}配置`, () => setDraft(createPluginConfigDraft(syncedView)));
  const checking = writeState === "checking";
  const locked = Boolean(writeState) || save.pending || clearSecret.pending;
  const canSave = (dirty || plugin.state === "invalid_config") && !locked;

  const updateValue = (key: string, next: PluginConfigValue | undefined) => {
    setDraft((prev) => {
      const values = { ...prev.values };
      if (next === undefined) delete values[key];
      else values[key] = next;
      return { ...prev, values };
    });
  };

  const updateSecret = (key: string, next: string) => {
    setDraft((prev) => ({
      ...prev,
      secrets: { ...prev.secrets, [key]: next },
    }));
  };

  if (syncedView.fields.length === 0 && plugin.state !== "invalid_config") {
    return (
      <div className="px-4 py-5 text-xs text-faint">
        该插件未声明需要填写的配置项；启用对应能力并重启工作台即可生效。
      </div>
    );
  }

  return (
    <div className="flex flex-col">
      <form
        id={`plugin-config-form-${plugin.plugin_id}`}
        className="flex flex-col gap-3 px-4 py-4"
        onSubmit={async (event) => {
          event.preventDefault();
          if (!visible || !canSave) return;
          setLastCmd("save");
          onMutateStart();
          const payload = buildPluginConfigUpdate(syncedView.fields, draft);
          const updated = await save.run(plugin.plugin_id, payload.values);
          onWriteSettled();
          if (updated) {
            lastServerKeyRef.current = `${JSON.stringify(updated.values)}:${JSON.stringify(updated.secrets)}`;
            setSyncedView(updated);
            setDraft(createPluginConfigDraft(updated));
            setRevealedSecrets({});
            toast.success(
              `已保存 ${plugin.name} 配置`,
              updated.restart_required ? "配置已校验保存，请重启工作台后生效" : "配置已校验保存",
            );
            onUpdated(updated);
          }
        }}
      >
        <div className="flex items-center justify-between pb-1">
          <div className="flex items-center gap-2">
            <span className="text-2xs font-semibold text-muted-foreground">共享配置参数</span>
            {view.restart_required && <Badge tone="warn">需要重启生效</Badge>}
          </div>
          <span className="font-mono text-2xs text-faint">{syncedView.fields.length} 项</span>
        </div>

        <div className="flex flex-col gap-3">
          {syncedView.fields.length === 0 && (
            <Banner tone="warn" variant="inline">
              该插件未声明需要填写的配置项，但本机保存的配置格式已损坏；请点击“保存配置”重置为空配置，重启工作台后生效。
            </Banner>
          )}
          {syncedView.fields.map((field) => {
            const inputId = `plugin-${plugin.plugin_id}-${field.key}`;

            if (field.kind === "secret") {
              const configured = Boolean(syncedView.secrets[field.key]);
              const typed = draft.secrets[field.key] ?? "";
              const revealed = Boolean(revealedSecrets[field.key]);
              return (
                <div
                  key={field.key}
                  className="flex flex-col gap-1.5 rounded-md border border-border-soft bg-inset/35 p-3"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex min-w-0 items-center gap-1">
                      <Label htmlFor={inputId} className="truncate text-body">
                        {field.label}
                      </Label>
                      {field.required && (
                        <span className="flex-none text-2xs text-fail-fg" aria-hidden>
                          *
                        </span>
                      )}
                    </div>
                    <Badge tone={configured ? "ok" : field.required ? "warn" : "mute"}>
                      <KeyRound className="size-3" />
                      {configured ? "已设置" : "未设置"}
                    </Badge>
                  </div>

                  <div className="flex items-center gap-2">
                    <div className="relative flex flex-1 items-center">
                      <Input
                        id={inputId}
                        type={revealed ? "text" : "password"}
                        autoComplete="off"
                        className="pr-8 font-mono"
                        disabled={locked}
                        placeholder={
                          configured
                            ? "已设置，留空则保留原值；输入新值以替换"
                            : "输入凭据（留空则不提交）"
                        }
                        value={typed}
                        onChange={(e) => updateSecret(field.key, e.target.value)}
                      />
                      <button
                        type="button"
                        aria-label={revealed ? `隐藏${field.label}` : `显示${field.label}`}
                        className="absolute right-1.5 grid size-6 place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
                        onClick={() =>
                          setRevealedSecrets((prev) => ({ ...prev, [field.key]: !prev[field.key] }))
                        }
                      >
                        {revealed ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                      </button>
                    </div>
                    <Button
                      type="button"
                      variant="ghost"
                      size="md"
                      disabled={!configured || locked}
                      onClick={() => setClearTarget(field)}
                    >
                      <Trash2 />
                      清空凭据
                    </Button>
                  </div>

                  <p className="text-2xs leading-relaxed text-faint">
                    {field.description ? `${field.description} · ` : ""}
                    修改其他字段时留空将保留原值；如需删除请点击“清空凭据”。
                  </p>
                </div>
              );
            }

            const value = draft.values[field.key];
            return (
              <div key={field.key} className="flex flex-col gap-1">
                <div className="grid grid-cols-[104px_1fr] items-center gap-2.5">
                  <div className="flex min-w-0 items-center gap-1">
                    <Label htmlFor={inputId} className="truncate text-body">
                      {field.label}
                    </Label>
                    {field.required && (
                      <span className="flex-none text-2xs text-fail-fg" aria-hidden>
                        *
                      </span>
                    )}
                  </div>

                  {field.kind === "boolean" ? (
                    <div className="flex h-8 items-center gap-2 rounded-md border border-border-soft bg-inset/60 px-2.5">
                      <Switch
                        id={inputId}
                        size="sm"
                        aria-label={field.label}
                        checked={value === true}
                        disabled={locked}
                        onCheckedChange={(checked) => updateValue(field.key, checked)}
                      />
                      <span className="text-2xs text-muted-foreground">
                        {value === true ? "已开启" : "未开启"}
                      </span>
                    </div>
                  ) : field.kind === "choice" ? (
                    <Select
                      required={field.required}
                      disabled={locked}
                      value={value ? String(value) : field.required ? undefined : EMPTY_SELECTION}
                      onValueChange={(next) =>
                        updateValue(field.key, next === EMPTY_SELECTION ? undefined : next)
                      }
                    >
                      <SelectTrigger id={inputId} aria-label={field.label}>
                        <SelectValue placeholder="请选择" />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectGroup>
                          {!field.required && <SelectItem value={EMPTY_SELECTION}>请选择</SelectItem>}
                          {field.choices.map((choice) => (
                            <SelectItem key={choice} value={choice}>
                              {choice}
                            </SelectItem>
                          ))}
                        </SelectGroup>
                      </SelectContent>
                    </Select>
                  ) : (
                    <Input
                      id={inputId}
                      type={field.kind === "integer" ? "number" : "text"}
                      step={field.kind === "integer" ? 1 : undefined}
                      required={field.required}
                      disabled={locked}
                      className={cn(
                        field.kind === "path" && "font-mono",
                        field.kind === "integer" && "font-mono tabular-nums",
                      )}
                      value={String(value ?? "")}
                      onChange={(e) =>
                        updateValue(
                          field.key,
                          field.kind === "integer"
                            ? e.target.value === ""
                              ? undefined
                              : Number(e.target.value)
                            : e.target.value,
                        )
                      }
                    />
                  )}
                </div>
                {field.description && (
                  <p className="pl-[114px] text-2xs leading-relaxed text-faint">{field.description}</p>
                )}
              </div>
            );
          })}
        </div>
      </form>

      {(checking || activeError || view.restart_required) && (
        <div className="flex flex-col gap-2 border-t border-border-soft px-4 py-3">
          {checking ? <WriteVerification error={readError} onRefresh={onRefresh} /> : <ErrorBanner error={activeError} />}
          {view.restart_required && (
            <Banner tone="warn" variant="inline">
              该插件配置或选用状态已变更，需要重启工作台后生效。
            </Banner>
          )}
        </div>
      )}

      <div className="flex items-center justify-between gap-3 border-t border-border-soft bg-inset/40 px-4 py-2.5">
        <span className="text-2xs text-muted-foreground">
          {plugin.state === "unselected" || plugin.state === "discovered"
            ? "该插件当前未选用，仍可预先保存配置，待选用并重启后生效。"
            : "保存时立即调用插件校验，校验通过后写入本机配置。"}
        </span>
        <div className="flex flex-none items-center gap-2">
          {dirty && !locked && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => {
                save.reset();
                clearSecret.reset();
                setDraft(createPluginConfigDraft(syncedView));
                setRevealedSecrets({});
              }}
            >
              <RotateCcw />
              还原
            </Button>
          )}
          <Button
            type="submit"
            form={`plugin-config-form-${plugin.plugin_id}`}
            variant={canSave ? "primary" : "secondary"}
            disabled={!canSave}
            pending={save.pending}
            pendingText="保存中…"
          >
            {!save.pending && <Save />}
            保存配置
          </Button>
        </div>
      </div>

      <ConfirmDialog
        open={visible && clearTarget !== null && Boolean(view.secrets[clearTarget.key])}
        onOpenChange={(open) => {
          if (!open) setClearTarget(null);
        }}
        tone="danger"
        title={clearTarget ? `清空「${clearTarget.label}」凭据？` : "清空凭据？"}
        description="清空后本机将移除该敏感项已保存的值，工作台重启后生效；依赖此凭据的能力在重新配置前可能不可用。"
        details={
          clearTarget && (
            <div className="flex flex-col gap-1">
              <div className="flex items-center justify-between gap-2">
                <span className="text-faint">插件</span>
                <span className="font-mono font-medium text-foreground">
                  {plugin.name}（{plugin.plugin_id}）
                </span>
              </div>
              <div className="flex items-center justify-between gap-2">
                <span className="text-faint">敏感字段</span>
                <span className="font-mono text-body">{clearTarget.key}</span>
              </div>
            </div>
          )
        }
        confirmLabel="确认清空"
        pending={locked}
        onConfirm={async () => {
          if (!visible || locked || !clearTarget || !view.secrets[clearTarget.key]) return;
          const field = clearTarget;
          setLastCmd("clear");
          onMutateStart();
          const updated = await clearSecret.run(plugin.plugin_id, field.key);
          onWriteSettled();
          if (updated) {
            lastServerKeyRef.current = `${JSON.stringify(updated.values)}:${JSON.stringify(updated.secrets)}`;
            setClearTarget(null);
            setSyncedView(updated);
            setDraft(createPluginConfigDraft(updated));
            toast.success(`已清空 ${field.label}`, "变更将在重启工作台后生效");
            onUpdated(updated);
          }
        }}
      />
    </div>
  );
}

function WriteVerification({ error, onRefresh }: { error: ApiError | undefined; onRefresh: () => void }) {
  return (
    <Banner
      tone="warn"
      variant="inline"
      role="status"
      action={
        error && (
          <Button type="button" size="sm" variant="secondary" onClick={onRefresh}>
            <RefreshCw />
            重试核对
          </Button>
        )
      }
    >
      {error ? "暂时无法核对写入结果，请重试读取。" : "正在读取已保存状态，核对写入结果。"}
    </Banner>
  );
}
