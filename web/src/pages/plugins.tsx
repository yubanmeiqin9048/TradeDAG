import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMatch, useNavigate } from "@tanstack/react-router";
import {
  AlertTriangle,
  ArrowUpCircle,
  Blocks,
  Check,
  DatabaseBackup,
  Eye,
  EyeOff,
  History,
  Package,
  Plus,
  Puzzle,
  RefreshCw,
  RotateCcw,
  RotateCw,
  Save,
  Trash2,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";

import type { ApiError } from "@/api/client";
import { pluginConfigQueryOptions, pluginsOverviewQueryOptions, queryKeys, statusQueryOptions } from "@/api/queries";
import {
  api,
  type CapabilitySummaryView,
  type PluginConfigFieldView,
  type PluginConfigValue,
  type PluginConfigView,
  type PluginInstallRequest,
  type PluginsOverview,
  type PluginView,
} from "@/api/resources";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Checkbox, CheckboxGroup } from "@/components/ui/checkbox";
import { CountBadge } from "@/components/ui/count-badge";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RefreshButton } from "@/components/ui/refresh-button";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { StatusDot } from "@/components/ui/status-dot";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { toast } from "@/components/ui/toast";
import { Toggle } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { isUncertain, useAction } from "@/hooks/use-command";
import type { PluginsTab } from "@/lib/workspaces";
import { useUnsavedGuard } from "@/hooks/use-unsaved-guard";
import { beijingDateTime, beijingTime } from "@/lib/format";
import { SERVICE, SERVICE_STATE } from "@/lib/labels";
import { apiQueryFn, cancelInFlightQuery, commitQueryData } from "@/lib/query";
import {
  buildCapabilitySelectionBody,
  buildPluginConfigUpdate,
  CAPABILITY_PLUGIN_STATE,
  createPluginConfigDraft,
  formatSelectionSummary,
  hasPluginUpdate,
  isCapabilitySelectionDirty,
  isPluginConfigDirty,
  PLUGIN_CAPABILITY_STATE,
  PLUGIN_SOURCE_LABEL,
  PLUGIN_STATE,
  selectablePluginsForCapability,
  selectSingleCapability,
  toggleMultipleCapability,
  type PluginConfigDraft,
} from "@/lib/plugins";
import { cn } from "@/lib/utils";

import { BackupsPanel } from "./plugins/backups-panel";
import { DeveloperBar } from "./plugins/developer-bar";
import { PluginInstallDialog } from "./plugins/install-dialog";
import { PendingRestartBanner } from "./plugins/pending-restart-banner";
import { TerminalSessionBar } from "./plugins/terminal-session";
import { PluginUpgradeDialog } from "./plugins/upgrade-dialog";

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
  tab,
  embedded = false,
}: {
  tab?: PluginsTab;
  embedded?: boolean;
} = {}) {
  const navigate = useNavigate();
  const backups = useMatch({ from: "/plugins/backups", shouldThrow: false });
  const activeTab = tab ?? (backups ? "backups" : "plugins");
  const selectedPluginId = useMatch({ from: "/plugins/items/$pluginId", shouldThrow: false })?.params.pluginId;

  const queryClient = useQueryClient();
  const overviewEpochRef = useRef(0);
  const [checkingCapabilities, setCheckingCapabilities] = useState<ReadonlySet<string>>();
  const [configWrites, setConfigWrites] = useState<ReadonlyMap<string, ConfigWriteState>>(() => new Map());
  const [installOpen, setInstallOpen] = useState(false);
  const [upgradeTarget, setUpgradeTarget] = useState<{
    plugin: PluginView;
    initialRequest?: PluginInstallRequest | null;
  } | null>(null);
  const overviewBase = pluginsOverviewQueryOptions({ enabled: activeTab === "plugins" });
  const overview = useQuery({
    ...overviewBase,
    queryFn: apiQueryFn(async (signal) => {
      const token = ++overviewEpochRef.current;
      const result = await api.listPlugins(signal);
      if (!signal.aborted && token === overviewEpochRef.current) {
        setCheckingCapabilities(undefined);
      }
      return result;
    }),
  });
  const status = useQuery(statusQueryOptions());

  const data = overview.data;
  const plugins = data?.plugins ?? [];
  const capabilities = data?.capabilities ?? [];
  const developerMode = data?.developer_mode ?? false;
  const pendingUpgrades = data?.pending_upgrades ?? [];
  const upgradeNotices = data?.upgrade_notices ?? [];
  const hasGitPlugins = plugins.some((item) => Boolean(item.repository_url) || item.source_kind === "git");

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

  const initialLoading = overview.isPending && !data;

  const cancelOverviewInFlight = () => {
    overviewEpochRef.current += 1;
    cancelInFlightQuery(queryClient, queryKeys.plugins.overview);
  };

  const handleChanged = () => {
    cancelOverviewInFlight();
    void overview.refetch();
    void status.refetch();
  };

  const handleCapabilitySaved = (updated: CapabilitySummaryView) => {
    overviewEpochRef.current += 1;
    commitQueryData<PluginsOverview>(queryClient, queryKeys.plugins.overview, (prev) => {
      if (!prev) return prev;
      const nextCapabilities = prev.capabilities.map((cap) =>
        cap.capability_id === updated.capability_id ? updated : cap,
      );
      return {
        ...prev,
        capabilities: nextCapabilities,
      };
    });
    void overview.refetch();
    void status.refetch();
  };

  const switchTab = (next: PluginsTab) => {
    void navigate({ to: next === "backups" ? "/plugins/backups" : "/plugins" });
  };

  const configSectionRef = useRef<HTMLDivElement>(null);

  const selectPlugin = (nextPluginId: string, scrollIntoView = false) => {
    if (nextPluginId !== activePlugin?.plugin_id) {
      void navigate({ to: "/plugins/items/$pluginId", params: { pluginId: nextPluginId }, search: true });
    }
    if (scrollIntoView) {
      configSectionRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
    }
  };

  const refreshOverview = () =>
    Promise.all([overview.refetch(), status.refetch()]).then(([res]) => !res.isError);

  return (
    <div
      className={cn(
        "flex h-full min-h-0 flex-col",
        activeTab === "plugins" ? "overflow-hidden" : "gap-4 overflow-hidden px-3 py-3 sm:px-5 sm:py-4",
      )}
    >
      {!embedded && (
        <div
          className={cn(
            "flex flex-none flex-wrap items-center justify-between gap-3",
            activeTab === "plugins" && "border-b border-border-soft px-5 py-3",
          )}
        >
          <Tabs value={activeTab} onValueChange={(v) => switchTab(v as PluginsTab)}>
            <TabsList aria-label="插件与系统管理切页">
              <TabsTrigger value="plugins" className="gap-1.5 px-3">
                <Puzzle className="size-3.5" />
                <span>插件与接入</span>
                {plugins.length > 0 && <CountBadge value={plugins.length} />}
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
              refreshing={overview.isRefetching}
              onRefresh={refreshOverview}
            />
          )}
        </div>
      )}

      {activeTab === "backups" ? (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <BackupsPanel />
        </div>
      ) : (
        <section className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-4 sm:px-5 sm:py-5">
          <div className="mx-auto flex w-full max-w-[1520px] min-w-0 flex-col gap-4 pb-4">
            {(data?.directory_error || (overview.error && data)) && (
              <div className="flex flex-none flex-col gap-2">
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
                      <Button size="sm" variant="secondary" onClick={() => void overview.refetch()}>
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
              <Card className="mx-auto flex min-h-[260px] w-full max-w-4xl items-center justify-center">
                <EmptyState
                  tone="warn"
                  title="读取插件目录失败"
                  description={overview.error?.problem.message ?? "未能获取插件列表与能力状态，请重试"}
                  action={
                    <Button size="sm" variant="secondary" onClick={() => void overview.refetch()}>
                      <RefreshCw />
                      重试读取
                    </Button>
                  }
                />
              </Card>
            ) : (
              <>
                <PendingRestartBanner
                  pendingUpgrades={pendingUpgrades}
                  upgradeNotices={upgradeNotices}
                  onNoticesCleared={(updated) => {
                    overviewEpochRef.current += 1;
                    commitQueryData<PluginsOverview>(queryClient, queryKeys.plugins.overview, updated);
                  }}
                />

                <DeveloperBar
                  developerMode={developerMode}
                  hasGitPlugins={hasGitPlugins}
                  hasPlugins={plugins.length > 0}
                  onOpenInstall={() => setInstallOpen(true)}
                  onUpdated={(updated) => {
                    overviewEpochRef.current += 1;
                    commitQueryData<PluginsOverview>(queryClient, queryKeys.plugins.overview, updated);
                    void status.refetch();
                  }}
                />

                <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(0,11fr)_minmax(0,13fr)]">
                <div className="@container flex min-w-0 flex-col gap-5">
                  <CapabilitiesCard
                    overview={data}
                    pluginNames={pluginNames}
                    checkingCapabilities={checkingCapabilities}
                    readError={overview.error}
                    refreshAction={
                      embedded ? (
                        <RefreshButton
                          label="刷新"
                          tip="重新读取插件列表、能力状态与终端连接核验结果"
                          refreshing={overview.isRefetching}
                          onRefresh={refreshOverview}
                        />
                      ) : undefined
                    }
                    onRefresh={() => void overview.refetch()}
                    onFocusPlugin={(id) => selectPlugin(id, true)}
                    onTerminalConnected={() => {
                      void overview.refetch();
                      void status.refetch();
                    }}
                    onMutateStart={() => {
                      cancelOverviewInFlight();
                      if (checkingCapabilities?.size) void overview.refetch();
                    }}
                    onUncertain={(id) => {
                      setCheckingCapabilities((current) => new Set([...(current ?? []), id]));
                      handleChanged();
                    }}
                    onSaved={handleCapabilitySaved}
                  />
                </div>

                <div ref={configSectionRef} className="@container min-w-0">
                  <PluginsConfigCard
                    plugins={plugins}
                    activePlugin={activePlugin}
                    developerMode={developerMode}
                    capabilityNames={capabilityNames}
                    capabilityById={capabilityById}
                    checkingCapabilities={checkingCapabilities}
                    configWrites={configWrites}
                    setConfigWrites={setConfigWrites}
                    onSelectPlugin={(id) => selectPlugin(id)}
                    onOpenInstall={() => setInstallOpen(true)}
                    onOpenUpgrade={(target) => setUpgradeTarget({ plugin: target, initialRequest: null })}
                    onCapabilityMutateStart={() => {
                      cancelOverviewInFlight();
                      if (checkingCapabilities?.size) void overview.refetch();
                    }}
                    onCapabilityUncertain={(capId) => {
                      setCheckingCapabilities((current) => new Set([...(current ?? []), capId]));
                      handleChanged();
                    }}
                    onCapabilitySaved={handleCapabilitySaved}
                    onChanged={handleChanged}
                  />
                </div>
              </div>

              <PluginInstallDialog
                open={installOpen}
                capabilityNames={capabilityNames}
                developerMode={developerMode}
                onOpenChange={setInstallOpen}
                onPendingRestart={handleChanged}
                onSwitchToUpgrade={(pluginId, req) => {
                  const target = plugins.find((item) => item.plugin_id === pluginId);
                  if (target) {
                    setUpgradeTarget({ plugin: target, initialRequest: req });
                  }
                }}
                onInstalled={(installed) => {
                  overviewEpochRef.current += 1;
                  commitQueryData<PluginsOverview>(queryClient, queryKeys.plugins.overview, (prev) => {
                    if (!prev) return prev;
                    const exists = prev.plugins.some((item) => item.plugin_id === installed.plugin_id);
                    return {
                      ...prev,
                      plugins: exists
                        ? prev.plugins.map((item) =>
                            item.plugin_id === installed.plugin_id ? installed : item,
                          )
                        : [...prev.plugins, installed].sort((a, b) =>
                            a.plugin_id.localeCompare(b.plugin_id),
                          ),
                    };
                  });
                  void overview.refetch();
                  void status.refetch();
                  selectPlugin(installed.plugin_id, true);
                }}
              />

              <PluginUpgradeDialog
                open={upgradeTarget !== null}
                plugin={upgradeTarget?.plugin ?? null}
                initialRequest={upgradeTarget?.initialRequest ?? null}
                capabilityNames={capabilityNames}
                onOpenChange={(next) => {
                  if (!next) setUpgradeTarget(null);
                }}
                onPendingRestart={handleChanged}
                onUpgraded={() => {
                  handleChanged();
                }}
              />
              </>
            )}
          </div>
        </section>
      )}
    </div>
  );
}

function PluginsSkeleton() {
  return (
    <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[minmax(0,11fr)_minmax(0,13fr)]">
      <Card className="p-4">
        <Skeleton className="h-5 w-36" />
        <div className="mt-4 flex flex-col gap-3">
          <Skeleton className="h-24 w-full rounded-lg" />
          <Skeleton className="h-20 w-full rounded-lg" />
          <Skeleton className="h-20 w-full rounded-lg" />
        </div>
      </Card>
      <Card className="p-4">
        <Skeleton className="h-5 w-32" />
        <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-3">
          <Skeleton className="h-14 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
          <Skeleton className="h-14 w-full rounded-lg" />
        </div>
        <div className="mt-4 flex flex-col gap-3">
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
        </div>
      </Card>
    </div>
  );
}

/** 左栏：宿主已注册能力的插件选用（单选 / 多选）与终端就地连接核验。 */
function CapabilitiesCard({
  overview,
  pluginNames,
  checkingCapabilities,
  readError,
  refreshAction,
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
  readError: ApiError | null | undefined;
  refreshAction?: React.ReactNode;
  onRefresh: () => void;
  onFocusPlugin: (pluginId: string) => void;
  onTerminalConnected: () => void;
  onMutateStart: () => void;
  onUncertain: (id: string) => void;
  onSaved: (updated: CapabilitySummaryView) => void;
}) {
  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            <Blocks aria-hidden className="size-3.5 text-muted-foreground" />
            <span>能力选用与终端接入</span>
            <CountBadge value={overview.capabilities.length} />
          </>
        }
        hint="保存即生效，同一插件全部已选能力共同切换"
        aside={refreshAction}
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
  readError: ApiError | null | undefined;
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
  const selectionChanged = isCapabilitySelectionDirty(cap.active_selection, cap.configured_selection, cap.selection);
  const isTerminal = cap.capability_id === "terminal";

  const handleSave = async () => {
    if (!dirty || locked) return;
    const body = buildCapabilitySelectionBody(cap.selection, draft);
    onMutateStart();
    const updated = await save.run(cap.capability_id, body);
    if (updated) {
      lastConfiguredKeyRef.current = JSON.stringify(updated.configured_selection);
      setSyncedSelection(updated.configured_selection);
      setDraft([...updated.configured_selection]);
      toast.success(`已应用${cap.name}选用`, "变更已立即生效");
      onSaved(updated);
    }
  };

  return (
    <section aria-label={`${cap.name}能力选用`} className="flex flex-col gap-2.5 px-4 py-3.5">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-[13px] font-semibold text-foreground">{cap.name}</span>
        <span className="font-mono text-2xs text-faint">
          {cap.capability_id} · v{cap.api_version}
        </span>
        <div className="ml-auto flex flex-wrap items-center gap-1.5">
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

      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-2xs">
        <span className="flex-none text-faint">{selectionChanged ? "当前运行" : "当前生效"}</span>
        {cap.active_selection.length === 1 && pluginNames.has(cap.active_selection[0]) ? (
          <button
            type="button"
            onClick={() => onFocusPlugin(cap.active_selection[0])}
            className="truncate font-medium text-foreground underline decoration-border underline-offset-3 transition-colors hover:text-foreground hover:decoration-foreground"
          >
            {formatSelectionSummary(cap.active_selection, pluginNames)}
          </button>
        ) : (
          <span className="truncate font-medium text-body">
            {formatSelectionSummary(cap.active_selection, pluginNames)}
          </span>
        )}
        {selectionChanged && (
          <span className="truncate font-medium text-muted-foreground">
            （已保存：{formatSelectionSummary(cap.configured_selection, pluginNames)}）
          </span>
        )}
      </div>

      {cap.reason && (!isTerminal || !cap.terminal_session) && (
        <p
          className={cn(
            "text-2xs leading-relaxed break-words",
            serviceTone === "fail" ? "text-fail-fg" : serviceTone === "warn" ? "text-body" : "text-muted-foreground",
          )}
        >
          {cap.reason}
          {!isTerminal && cap.checked_at && (
            <span className="ml-1.5 font-mono text-faint">（{beijingTime(cap.checked_at)}）</span>
          )}
        </p>
      )}

      {isTerminal && (
        <TerminalSessionBar capability={cap} onConnected={onTerminalConnected} />
      )}

      {cap.selection === "single" ? (
        <div className="flex flex-col gap-2 @[440px]:flex-row @[440px]:items-center">
          <Select
            value={draft[0] ?? null}
            items={[
              { value: null, label: "未选择（无）" },
              ...unavailableSelected.map((id) => ({
                value: id,
                label: `${pluginNames.get(id) ?? id}（当前不可选）`,
              })),
              ...selectable.map((plugin) => ({
                value: plugin.plugin_id,
                label: `${plugin.name} · ${plugin.version ?? "版本未知"}`,
              })),
            ]}
            disabled={locked}
            onValueChange={(next) => {
              save.reset();
              setDraft(selectSingleCapability(next ?? null));
            }}
          >
            <SelectTrigger aria-label={`${cap.name}选用插件`} className="w-full @[440px]:max-w-xs">
              <SelectValue placeholder="未选择（无）" />
            </SelectTrigger>
            <SelectContent>
              <SelectGroup>
                <SelectItem value={null}>未选择（无）</SelectItem>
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

          <div className="flex items-center justify-end gap-1.5 @[440px]:ml-auto">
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
              variant={dirty ? "primary" : "ghost"}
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
      ) : (
        <div className="flex flex-col gap-2">
          {selectable.length === 0 && unavailableSelected.length === 0 ? (
            <p className="text-2xs text-faint">暂无提供兼容「{cap.name}」能力的插件。</p>
          ) : (
            <CheckboxGroup
              aria-label={`${cap.name}选用插件`}
              className="-mx-2 flex max-h-56 flex-col gap-0.5 overflow-y-auto px-1"
              disabled={locked}
              value={draft}
              onValueChange={(next) => {
                save.reset();
                setDraft(next);
              }}
            >
              {selectable.map((plugin) => {
                const checkboxId = `cap-${cap.capability_id}-${plugin.plugin_id}`;
                return (
                  <Label
                    key={plugin.plugin_id}
                    htmlFor={checkboxId}
                    className="flex shrink-0 cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-xs font-normal transition-colors hover:bg-inset/75"
                  >
                    <Checkbox id={checkboxId} aria-label={plugin.name} value={plugin.plugin_id} />
                    <span className="min-w-0 flex-1 truncate font-medium text-foreground">{plugin.name}</span>
                    <span className="font-mono text-2xs text-faint">
                      {plugin.plugin_id} · {plugin.version ?? "版本未知"}
                    </span>
                  </Label>
                );
              })}
              {unavailableSelected.map((id) => {
                const checkboxId = `cap-${cap.capability_id}-missing-${id}`;
                return (
                  <Label
                    key={id}
                    htmlFor={checkboxId}
                    className="flex shrink-0 cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-xs font-normal text-body transition-colors hover:bg-inset/75"
                  >
                    <Checkbox id={checkboxId} aria-label={pluginNames.get(id) ?? id} value={id} />
                    <span className="min-w-0 flex-1 truncate font-medium">{pluginNames.get(id) ?? id}</span>
                    <span className="text-2xs">当前不可用（可取消勾选）</span>
                  </Label>
                );
              })}
            </CheckboxGroup>
          )}

          <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
            <div className="flex items-center gap-2 text-2xs text-faint">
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
                variant={dirty ? "primary" : "ghost"}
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
        </div>
      )}

      {checking ? (
        <WriteVerification error={readError} onRefresh={onRefresh} />
      ) : (
        <ErrorBanner error={save.error && !isUncertain(save.error) ? save.error : undefined} />
      )}
    </section>
  );
}

/** 右栏：插件切换条 + 当前插件元信息、能力就地启用与共享配置表单。 */
function PluginsConfigCard({
  plugins,
  activePlugin,
  developerMode,
  capabilityNames,
  capabilityById,
  checkingCapabilities,
  configWrites,
  setConfigWrites,
  onSelectPlugin,
  onOpenInstall,
  onOpenUpgrade,
  onCapabilityMutateStart,
  onCapabilityUncertain,
  onCapabilitySaved,
  onChanged,
}: {
  plugins: readonly PluginView[];
  activePlugin: PluginView | null;
  developerMode: boolean;
  capabilityNames: ReadonlyMap<string, string>;
  capabilityById: ReadonlyMap<string, CapabilitySummaryView>;
  checkingCapabilities: ReadonlySet<string> | undefined;
  configWrites: ReadonlyMap<string, ConfigWriteState>;
  setConfigWrites: React.Dispatch<React.SetStateAction<ReadonlyMap<string, ConfigWriteState>>>;
  onSelectPlugin: (pluginId: string) => void;
  onOpenInstall: () => void;
  onOpenUpgrade: (plugin: PluginView) => void;
  onCapabilityMutateStart: () => void;
  onCapabilityUncertain: (capabilityId: string) => void;
  onCapabilitySaved: (updated: CapabilitySummaryView) => void;
  onChanged: () => void;
}) {
  const switcherGridCols =
    plugins.length === 1
      ? "grid-cols-1"
      : plugins.length === 2
        ? "grid-cols-1 @[420px]:grid-cols-2"
        : "grid-cols-1 @[420px]:grid-cols-2 @[600px]:grid-cols-3";

  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            <Puzzle aria-hidden className="size-3.5 text-muted-foreground" />
            <span>插件与共享配置</span>
            <CountBadge value={plugins.length} />
          </>
        }
        hint="同一插件共用一份配置"
      />

      {plugins.length === 0 ? (
        <EmptyState
          icon={Puzzle}
          title="尚未发现任何插件"
          description="可通过 ZIP 安装包或 Git 仓库安装标准 Python 插件包（pyproject.toml），开发者模式下支持直连本地源码；未安装插件时仍可维护工作流、公式与账本。"
          action={
            <Button type="button" size="sm" variant="primary" onClick={onOpenInstall}>
              <Plus />
              安装插件
            </Button>
          }
        />
      ) : (
        <>
          <div className="border-b border-border-soft bg-inset/45 px-4 py-2.5">
            <ul className={cn("grid gap-1.5", switcherGridCols)} role="list" aria-label="插件列表">
              {plugins.map((plugin) => {
                const active = plugin.plugin_id === activePlugin?.plugin_id;
                const [stateLabel, stateTone] = PLUGIN_STATE[plugin.state];
                const capSummary = plugin.capabilities
                  .map((cap) => capabilityDisplayName(cap.capability_id, capabilityNames))
                  .join(" · ");
                return (
                  <li key={plugin.plugin_id} className="min-w-0">
                    <button
                      type="button"
                      aria-current={active ? "true" : undefined}
                      onClick={() => onSelectPlugin(plugin.plugin_id)}
                      className={cn(
                        "flex w-full flex-col gap-0.5 rounded-lg px-3 py-2 text-left transition-[color,background-color,box-shadow] duration-150 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring",
                        active
                          ? "bg-card text-foreground shadow-control"
                          : "bg-transparent text-muted-foreground hover:bg-card/65 hover:text-foreground",
                      )}
                    >
                      <div className="flex items-center gap-2">
                        <span className="truncate text-xs font-semibold text-foreground">{plugin.name}</span>
                        <span
                          className={cn(
                            "ml-auto inline-flex flex-none items-center gap-1.5 text-2xs font-medium",
                            stateTone === "fail"
                              ? "text-fail-fg"
                              : stateTone === "warn"
                                ? "text-body"
                                : "text-muted-foreground",
                          )}
                        >
                          <StatusDot tone={stateTone} />
                          {stateLabel}
                        </span>
                      </div>
                      <span className="truncate text-2xs text-faint">
                        {capSummary || plugin.plugin_id}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          </div>

          {plugins
            .filter((plugin) => plugin === activePlugin || configWrites.has(plugin.plugin_id))
            .map((plugin) => {
              const visible = plugin === activePlugin;
              const id = plugin.plugin_id;
              return (
                <div key={id} className={visible ? "contents" : undefined} hidden={!visible}>
                  <PluginDetailBody
                    plugin={plugin}
                    visible={visible}
                    developerMode={developerMode}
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
                    onOpenUpgrade={onOpenUpgrade}
                    onCapabilityMutateStart={onCapabilityMutateStart}
                    onCapabilityUncertain={onCapabilityUncertain}
                    onCapabilitySaved={onCapabilitySaved}
                    onChanged={onChanged}
                  />
                </div>
              );
            })}
        </>
      )}
    </Card>
  );
}

/** 选中插件的元信息、能力就地启用控制、依赖提示与跨能力共享配置表单。 */
function PluginDetailBody({
  plugin,
  visible,
  developerMode,
  capabilityNames,
  capabilityById,
  checkingCapabilities,
  writeState,
  setWriteState,
  onOpenUpgrade,
  onCapabilityMutateStart,
  onCapabilityUncertain,
  onCapabilitySaved,
  onChanged,
}: {
  plugin: PluginView;
  visible: boolean;
  developerMode: boolean;
  capabilityNames: ReadonlyMap<string, string>;
  capabilityById: ReadonlyMap<string, CapabilitySummaryView>;
  checkingCapabilities: ReadonlySet<string> | undefined;
  writeState: ConfigWriteState | undefined;
  setWriteState: SetConfigWriteState;
  onOpenUpgrade: (plugin: PluginView) => void;
  onCapabilityMutateStart: () => void;
  onCapabilityUncertain: (capabilityId: string) => void;
  onCapabilitySaved: (updated: CapabilitySummaryView) => void;
  onChanged: () => void;
}) {
  const [, stateTone] = PLUGIN_STATE[plugin.state];
  const [togglingCapId, setTogglingCapId] = useState<string | null>(null);
  const [rollbackOpen, setRollbackOpen] = useState(false);
  const [uninstallOpen, setUninstallOpen] = useState(false);
  const [deleteConfig, setDeleteConfig] = useState(false);
  const quickSelect = useAction(
    api.selectCapabilityPlugins,
    () => {
      if (togglingCapId) onCapabilityUncertain(togglingCapId);
    },
  );
  const rollbackAction = useAction(api.rollbackPlugin);
  const uninstallAction = useAction(api.uninstallPlugin);
  const reloadAction = useAction(api.reloadPlugin);
  const hasUpdate = hasPluginUpdate(plugin);
  const sourceLabel = plugin.source_kind ? PLUGIN_SOURCE_LABEL[plugin.source_kind] : null;
  const canUpgrade =
    !plugin.editable &&
    plugin.source_kind !== "editable" &&
    plugin.source_kind !== "memory" &&
    plugin.state !== "not_found";
  const canUninstall = plugin.source_kind !== "memory" && plugin.state !== "not_found";
  const lifecycleBusy = rollbackAction.pending || uninstallAction.pending || reloadAction.pending;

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
        "变更已立即生效",
      );
      onCapabilitySaved(updated);
    }
  };

  return (
    <div className="flex min-w-0 flex-col">
      <div className="flex flex-col gap-3 border-b border-border-soft px-4 py-4">
        <div className="flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-1.5">
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-3 gap-y-0.5">
            <h3 className="text-[13.5px] font-semibold tracking-[-0.01em] text-foreground">{plugin.name}</h3>
            <span className="font-mono text-2xs text-faint">{plugin.plugin_id}</span>
            <span className="font-mono text-2xs text-faint">版本 {plugin.version ?? "未知"}</span>
            {plugin.framework_version !== null && (
              <span className="font-mono text-2xs text-faint">框架 v{plugin.framework_version}</span>
            )}
            {plugin.requires_python && (
              <span className="font-mono text-2xs text-faint">Python {plugin.requires_python}</span>
            )}
            {sourceLabel && <Badge tone="mute">{sourceLabel}</Badge>}
            {hasUpdate && plugin.latest_version && (
              <Badge tone="warn">有新版本 {plugin.latest_tag ?? plugin.latest_version}</Badge>
            )}
          </div>

          <div className="ml-auto flex flex-wrap items-center gap-1.5">
            {developerMode && plugin.can_reload && (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                disabled={lifecycleBusy}
                pending={reloadAction.pending}
                pendingText="重载中…"
                onClick={async () => {
                  const reloaded = await reloadAction.run(plugin.plugin_id);
                  if (reloaded) {
                    toast.success(`已重载 ${reloaded.name}`, "已重新读取源码及资源文件");
                    onChanged();
                  }
                }}
              >
                {!reloadAction.pending && <RotateCw />}
                手动重载
              </Button>
            )}
            {canUpgrade && (
              <Button
                type="button"
                size="sm"
                variant={hasUpdate ? "primary" : "secondary"}
                disabled={lifecycleBusy}
                onClick={() => onOpenUpgrade(plugin)}
              >
                <ArrowUpCircle />
                升级
              </Button>
            )}
            {plugin.can_rollback && (
              <Button
                type="button"
                size="sm"
                variant="secondary"
                disabled={lifecycleBusy}
                onClick={() => setRollbackOpen(true)}
              >
                <History />
                回退至 {plugin.previous_version ?? "上一版本"}
              </Button>
            )}
            {canUninstall && (
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={lifecycleBusy}
                onClick={() => {
                  setDeleteConfig(false);
                  setUninstallOpen(true);
                }}
              >
                <Trash2 />
                卸载
              </Button>
            )}
          </div>
        </div>

        {(plugin.repository_url || plugin.source_kind === "git" || ((developerMode || plugin.editable) && plugin.source_location)) && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-2xs text-faint">
            {plugin.package_name && <span className="font-mono">包：{plugin.package_name}</span>}
            {plugin.repository_url && (
              <span className="font-mono break-all">仓库：{plugin.repository_url}</span>
            )}
            {(developerMode || plugin.editable) && plugin.source_location && plugin.source_location !== plugin.repository_url && (
              <span className="font-mono break-all">源码路径：{plugin.source_location}</span>
            )}
            {plugin.source_ref && <span className="font-mono">引用：{plugin.source_ref}</span>}
            {plugin.installed_commit && (
              <span className="font-mono">提交：{plugin.installed_commit.slice(0, 8)}</span>
            )}
            {developerMode && (plugin.reload_epoch ?? 0) > 0 && (
              <span className="font-mono">重载代次：{plugin.reload_epoch}</span>
            )}
          </div>
        )}

        <ErrorBanner error={reloadAction.error ?? rollbackAction.error ?? uninstallAction.error} />

        {plugin.reason && (plugin.configurable || plugin.state === "not_found") && (
          <Banner tone={stateTone === "fail" ? "fail" : stateTone === "warn" ? "warn" : "info"} variant="inline">
            {plugin.reason}
          </Banner>
        )}

        {plugin.dependencies.length > 0 && (
          <div
            className={cn(
              "flex flex-wrap items-center gap-x-2 gap-y-1.5 rounded-lg px-3 py-2 text-2xs",
              plugin.state === "load_failed"
                ? "border border-border-soft bg-inset text-body"
                : "bg-inset text-body",
            )}
          >
            <div className="flex items-center gap-1.5 font-medium">
              <Package className="size-3.5 flex-none" />
              <span>
                {plugin.state === "load_failed"
                  ? "加载失败 · 声明依赖（请按需自行安装）"
                  : "声明依赖"}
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
          <div className="flex flex-col gap-1">
            <div className="divide-y divide-border-soft border-t border-border-soft">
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
                    className="flex flex-wrap items-center gap-2 py-2 text-2xs"
                  >
                    <span className="font-medium text-foreground">{capName}</span>
                    <span className="font-mono text-faint">
                      {cap.capability_id}
                      {cap.declared_version !== null ? ` v${cap.declared_version}` : ""}
                    </span>
                    {cap.selected && !configuredSelected && (
                      <Badge tone="mute">运行中已选</Badge>
                    )}
                    {capTone === "warn" || capTone === "fail" ? (
                      <Badge tone={capTone}>{capLabel}</Badge>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-2xs text-muted-foreground">
                        <StatusDot tone={capTone} />
                        {capLabel}
                      </span>
                    )}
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
                            {!rowPending && <Check className="text-muted-foreground" />}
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
              ? "工作台共享安装目录中未找到该插件；已有工作流引用与选用记录已保留，请重新安装同 ID 插件或在能力选用中调整。"
              : (plugin.reason ?? "该插件加载失败或框架版本不兼容，暂不可编辑配置。")
          }
        />
      )}
      <ConfirmDialog
        open={visible && rollbackOpen}
        onOpenChange={(open) => {
          if (!open) setRollbackOpen(false);
        }}
        tone="warn"
        title={`回退「${plugin.name}」至 ${plugin.previous_version ?? "上一版本"}？`}
        description="回退将切回上一可用版本并沿用当前有效凭据；用户已显式清空的敏感项不会被恢复。"
        confirmLabel="确认回退"
        pending={rollbackAction.pending}
        onConfirm={async () => {
          const result = await rollbackAction.run(plugin.plugin_id);
          if (result) {
            setRollbackOpen(false);
            toast.success(`已回退 ${plugin.name}`, result.message);
            onChanged();
          }
        }}
      />

      <ConfirmDialog
        open={visible && uninstallOpen}
        onOpenChange={(open) => {
          if (!open) setUninstallOpen(false);
        }}
        tone="danger"
        title={`卸载插件「${plugin.name}」？`}
        description={
          plugin.editable || plugin.source_kind === "editable"
            ? "将停用相关能力并移除项目虚拟环境的可编辑链接，本地源码目录不受影响；工作流引用与历史记录将被保留。"
            : "将停用相关能力并从项目虚拟环境卸载该 Python 插件包；已有工作流引用与历史记录将被保留。"
        }
        details={
          <Label htmlFor={`uninstall-delete-cfg-${plugin.plugin_id}`} className="flex cursor-pointer items-center gap-2 text-2xs text-foreground">
            <Checkbox
              id={`uninstall-delete-cfg-${plugin.plugin_id}`}
              checked={deleteConfig}
              onCheckedChange={(checked) => setDeleteConfig(checked === true)}
            />
            <span>同时删除当前数据目录中的配置与凭据（默认保留）</span>
          </Label>
        }
        confirmLabel="确认卸载"
        pending={uninstallAction.pending}
        onConfirm={async () => {
          const result = await uninstallAction.run(plugin.plugin_id, deleteConfig);
          if (result) {
            setUninstallOpen(false);
            toast.success(`已卸载 ${plugin.name}`, result.message);
            onChanged();
          }
        }}
      />
    </div>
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
  const queryClient = useQueryClient();
  const configEpochRef = useRef(0);
  const configKey = queryKeys.plugins.config(plugin.plugin_id);
  const configBase = pluginConfigQueryOptions(plugin.plugin_id);
  const configQuery = useQuery({
    ...configBase,
    queryFn: apiQueryFn(async (signal) => {
      const token = ++configEpochRef.current;
      const result = await api.getPluginConfig(plugin.plugin_id, signal);
      if (!signal.aborted && token === configEpochRef.current) {
        setWriteState(undefined, "checking");
      }
      return result;
    }),
  });
  const view = configQuery.data;

  if (configQuery.isPending && !view) {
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
        description={configQuery.error?.problem.message ?? "未能获取插件配置字段定义"}
        action={
          <Button size="sm" variant="secondary" onClick={() => void configQuery.refetch()}>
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
      readError={configQuery.error}
      onRefresh={() => void configQuery.refetch()}
      onMutateStart={() => {
        setWriteState("writing");
        configEpochRef.current += 1;
        cancelInFlightQuery(queryClient, configKey);
      }}
      onUncertain={() => {
        setWriteState("checking", "writing");
        configEpochRef.current += 1;
        cancelInFlightQuery(queryClient, configKey);
        void configQuery.refetch();
        onChanged();
      }}
      onUpdated={(updated) => {
        configEpochRef.current += 1;
        commitQueryData<PluginConfigView>(queryClient, configKey, updated);
        void configQuery.refetch();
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
  readError: ApiError | null | undefined;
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
        该插件未声明需要填写的配置项；启用对应能力即可立即生效。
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
              plugin.state === "unselected" || plugin.state === "discovered"
                ? "配置已预保存，启用能力后立即生效"
                : "配置已校验并立即生效",
            );
            onUpdated(updated);
          }
        }}
      >
        <div className="flex items-center gap-2">
          <span className="text-2xs font-semibold text-muted-foreground">共享配置</span>
          {plugin.state === "pending_config" && <Badge tone="warn">待配置</Badge>}
        </div>

        <div className="flex flex-col gap-3.5">
          {syncedView.fields.length === 0 && (
            <Banner tone="warn" variant="inline">
              该插件未声明需要填写的配置项，但本机保存的配置格式已损坏；请点击“保存配置”重置为空配置并立即生效。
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
                  className="grid grid-cols-1 gap-1.5 @[480px]:grid-cols-[128px_minmax(0,1fr)] @[480px]:items-start @[480px]:gap-x-4"
                >
                  <div className="flex min-w-0 items-center gap-1 @[480px]:h-8">
                    <Label htmlFor={inputId} className="truncate text-body">
                      {field.label}
                    </Label>
                    {field.required && (
                      <span className="flex-none text-2xs text-fail-fg" aria-hidden>
                        *
                      </span>
                    )}
                  </div>

                  <div className="flex min-w-0 flex-col gap-1">
                    <div className="flex flex-col gap-2 @[580px]:flex-row @[580px]:items-center">
                      <div className="relative flex w-full items-center @[580px]:min-w-[200px] @[580px]:flex-1">
                        <Input
                          id={inputId}
                          type={revealed ? "text" : "password"}
                          autoComplete="off"
                          className="pr-8 font-mono"
                          disabled={locked}
                          placeholder={
                            configured
                              ? "留空保留原值，输入以替换"
                              : "输入凭据"
                          }
                          value={typed}
                          onChange={(e) => updateSecret(field.key, e.target.value)}
                        />
                        <Toggle
                          aria-label={revealed ? `隐藏${field.label}` : `显示${field.label}`}
                          className="absolute right-1.5 grid size-6 cursor-pointer place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
                          pressed={revealed}
                          onPressedChange={(next) =>
                            setRevealedSecrets((prev) => ({ ...prev, [field.key]: next }))
                          }
                        >
                          {revealed ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                        </Toggle>
                      </div>
                      <div className="flex flex-none items-center justify-between gap-1.5 @[580px]:justify-start">
                        <Badge tone={configured ? "ok" : field.required ? "warn" : "mute"} dot={configured} className="flex-none">
                          {configured ? "已设置" : "未设置"}
                        </Badge>
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          className="flex-none"
                          disabled={!configured || locked}
                          onClick={() => setClearTarget(field)}
                        >
                          <Trash2 />
                          清空凭据
                        </Button>
                      </div>
                    </div>

                    {field.description && (
                      <p className="text-2xs leading-relaxed text-faint">{field.description}</p>
                    )}
                  </div>
                </div>
              );
            }

            const value = draft.values[field.key];
            return (
              <div
                key={field.key}
                className="grid grid-cols-1 gap-1.5 @[480px]:grid-cols-[128px_minmax(0,1fr)] @[480px]:items-start @[480px]:gap-x-4"
              >
                <div className="flex min-w-0 items-center gap-1 @[480px]:h-8">
                  <Label htmlFor={inputId} className="truncate text-body">
                    {field.label}
                  </Label>
                  {field.required && (
                    <span className="flex-none text-2xs text-fail-fg" aria-hidden>
                      *
                    </span>
                  )}
                </div>

                <div className="flex min-w-0 flex-col gap-1">
                  {field.kind === "boolean" ? (
                    <div className="flex h-8 items-center gap-2.5">
                      <Switch
                        id={inputId}
                        size="sm"
                        aria-label={field.label}
                        checked={value === true}
                        disabled={locked}
                        onCheckedChange={(checked) => updateValue(field.key, checked)}
                      />
                      <span className="text-xs text-muted-foreground">
                        {value === true ? "已开启" : "未开启"}
                      </span>
                    </div>
                  ) : field.kind === "choice" ? (
                    <Select
                      required={field.required}
                      disabled={locked}
                      value={value ? String(value) : null}
                      items={[
                        ...(!field.required ? [{ value: null, label: "请选择" }] : []),
                        ...field.choices.map((choice) => ({ value: choice, label: choice })),
                      ]}
                      onValueChange={(next) => updateValue(field.key, next ?? undefined)}
                    >
                      <SelectTrigger id={inputId} aria-label={field.label} className="w-full @[480px]:max-w-xs">
                        <SelectValue placeholder="请选择" />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectGroup>
                          {!field.required && <SelectItem value={null}>请选择</SelectItem>}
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
                        field.kind === "integer" && "font-mono tabular-nums @[480px]:max-w-xs",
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
                  {field.description && (
                    <p className="text-2xs leading-relaxed text-faint">{field.description}</p>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </form>

      {(checking || activeError || plugin.state === "pending_config") && (
        <div className="flex flex-col gap-2 border-t border-border-soft px-4 py-3">
          {checking ? <WriteVerification error={readError} onRefresh={onRefresh} /> : <ErrorBanner error={activeError} />}
          {plugin.state === "pending_config" && (
            <Banner tone="warn" variant="inline">
              缺少必需凭据，已进入待配置；补全并保存后自动恢复。
            </Banner>
          )}
        </div>
      )}

      <div className="flex items-center justify-between gap-3 border-t border-border-soft px-4 py-2.5">
        <span className="text-2xs text-faint">
          {plugin.state === "unselected" || plugin.state === "discovered"
            ? "未选用插件仍可预保存配置，启用能力后立即生效"
            : null}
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
        description="清空后将立即移除该敏感项并阻止后续调用继续使用旧值；必需凭据缺失时已选插件将进入待配置，补全保存后自动恢复。"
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
            toast.success(`已清空 ${field.label}`, field.required ? "已停止使用旧凭据，补全保存后自动恢复" : "已立即停止使用旧凭据");
            onUpdated(updated);
          }
        }}
      />
    </div>
  );
}

function WriteVerification({ error, onRefresh }: { error: ApiError | null | undefined; onRefresh: () => void }) {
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
