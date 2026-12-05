/**
 * 系统：视口锁定非对称双栏工作区；
 * 左栏独立滚动接入与终端配置（连接与只写凭据、交易终端插件设置），
 * 右栏上侧固定展示服务状态体检、下侧独立滚动备份列表；
 * 清除 gushi 凭据使用非阻塞 ConfirmDialog，隔离恢复使用聚焦 Dialog（支持 commit_unknown 原身份重试）。
 * 账户快照、未分配资产与 A 股交易费用在交易单元页。
 */
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Copy,
  DatabaseBackup,
  Eye,
  EyeOff,
  FolderOutput,
  KeyRound,
  Link2,
  Plus,
  RefreshCw,
  RotateCcw,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

import {
  api,
  type BackupEntry,
  type ConnectionView,
  type Page,
  type Restored,
  type ServiceStatus,
} from "@/api/workbench";
import { ConfirmDialog } from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useCommand } from "@/hooks/use-command";
import { usePoll, type Poll } from "@/hooks/use-poll";
import { beijingDateTime, beijingTime, shortId } from "@/lib/format";
import { SERVICE, SERVICE_STATE, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";
import { TerminalSettings } from "./terminal-settings";

const CONNECTION_HINT: Record<ConnectionView["connection_id"], [string, string, string]> = {
  gushi: ["选股来源", "来源地址", "https://…"],
  eltdx: ["行情", "行情地址", "主机:端口"],
};

const SERVICE_ROLE: Record<ServiceStatus["service"], string> = {
  gushi: "选股来源",
  eltdx: "实时行情",
  terminal: "交易终端",
  calendar: "交易日历",
  scheduler: "定时调度",
  reconciliation: "成交核对",
};

const TONE_DOT: Record<Tone, string> = {
  live: "bg-info",
  ok: "bg-ok",
  warn: "bg-warn",
  fail: "bg-destructive",
  mute: "bg-faint",
};

const isAttentionService = (s: ServiceStatus) => s.state === "limited" || s.state === "failed";

type VerifiedMap = Record<string, { ok: boolean; at: string }>;

async function copyText(label: string, text: string) {
  try {
    await navigator.clipboard?.writeText(text);
    toast.info(`已复制${label}`, text);
  } catch {
    toast.warn(`无法复制${label}`);
  }
}

export function SystemPage() {
  const connections = usePoll((s) => api.connections(s), []);
  const status = usePoll((s) => api.status(s), []);
  const backups = usePoll((s) => api.backups({ limit: 20 }, s), [], { polling: false });
  const [verified, setVerified] = useState<VerifiedMap>({});
  const [serviceFilter, setServiceFilter] = useState<"all" | "attention">("all");

  const statusByService = useMemo(() => {
    const map = new Map<ServiceStatus["service"], ServiceStatus>();
    for (const item of status.data ?? []) map.set(item.service, item);
    return map;
  }, [status.data]);

  const attentionCount = (status.data ?? []).filter(isAttentionService).length;
  const effectiveServiceFilter = attentionCount > 0 ? serviceFilter : "all";

  return (
    <div className="grid h-full min-h-[600px] grid-cols-12 gap-4 overflow-hidden px-6 py-5">
      {/* 左栏独立滚动：连接与只写凭据、交易终端插件配置 */}
      <div className="col-span-7 flex min-h-0 flex-col gap-4 overflow-y-auto pr-1 pb-1">
        <ConnectionsCard
          poll={connections}
          statusByService={statusByService}
          onSaved={() => {
            connections.refresh();
            status.refresh();
          }}
        />
        <TerminalSettings onStateChange={status.refresh} />
      </div>

      {/* 右栏：上侧固定服务状态体检，下侧独立滚动备份与隔离恢复 */}
      <div className="col-span-5 flex min-h-0 flex-col gap-4 overflow-hidden">
        <ServiceHealthCard
          poll={status}
          filter={effectiveServiceFilter}
          onFilterChange={setServiceFilter}
        />
        <BackupCard
          poll={backups}
          verified={verified}
          onVerified={(id, entry) => setVerified((prev) => ({ ...prev, [id]: entry }))}
        />
      </div>
    </div>
  );
}

/** 左侧上半部：选股来源（gushi）与实时行情（eltdx）连接配置卡。 */
function ConnectionsCard({
  poll,
  statusByService,
  onSaved,
}: {
  poll: Poll<ConnectionView[]>;
  statusByService: Map<ServiceStatus["service"], ServiceStatus>;
  onSaved: () => void;
}) {
  const list = poll.data ?? [];
  const gushi = list.find((c) => c.connection_id === "gushi");
  const initialLoading = poll.loading && !poll.data;
  const accentClass = !poll.data ? "bg-border" : gushi?.credential_configured ? "bg-ok" : "bg-warn";

  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <div aria-hidden className={cn("h-[3px] flex-none transition-colors", accentClass)} />
      <CardHeader
        title={
          <>
            <Link2 aria-hidden className="size-3.5 text-muted-foreground" />
            <span>连接</span>
          </>
        }
        hint="eltdx 不需要凭据；gushi 令牌单独保存，不回显"
        aside={
          <Button size="sm" variant="ghost" onClick={poll.refresh}>
            <RefreshCw />
            刷新
          </Button>
        }
      />

      {poll.error && poll.data && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          className="mx-4 mt-3"
          action={
            <Button size="sm" variant="secondary" onClick={poll.refresh}>
              <RefreshCw />
              重试读取
            </Button>
          }
        >
          {poll.error.problem.message}
        </Banner>
      )}

      {initialLoading ? (
        <div className="flex flex-col gap-3 p-4">
          {[0, 1].map((i) => (
            <div key={i} className="flex flex-col gap-2.5 rounded-lg border border-border-soft bg-inset/50 p-3.5">
              <div className="flex items-center justify-between">
                <Skeleton className="h-4 w-28" />
                <Skeleton className="h-5 w-20" />
              </div>
              <div className="grid grid-cols-[64px_1fr_80px] items-center gap-2">
                <Skeleton className="h-4 w-12" />
                <Skeleton className="h-8 w-full" />
                <Skeleton className="h-8 w-full" />
              </div>
            </div>
          ))}
        </div>
      ) : list.length > 0 ? (
        <div className="flex flex-col gap-2.5 p-3">
          {list.map((c) => (
            <ConnectionRow
              key={`${c.connection_id}:${c.endpoint}`}
              view={c}
              liveStatus={statusByService.get(c.connection_id)}
              onSaved={onSaved}
            />
          ))}
        </div>
      ) : poll.error && poll.error.problem.code !== "not_found" ? (
        <EmptyState
          compact
          tone="warn"
          title="读取连接设置失败"
          description={poll.error.problem.message}
          action={
            <Button size="sm" variant="secondary" onClick={poll.refresh}>
              <RefreshCw />
              重试读取
            </Button>
          }
        />
      ) : (
        <EmptyState compact icon={Link2} title="没有可配置的连接" />
      )}
    </Card>
  );
}

function ConnectionRow({
  view,
  liveStatus,
  onSaved,
}: {
  view: ConnectionView;
  liveStatus: ServiceStatus | undefined;
  onSaved: () => void;
}) {
  const [endpoint, setEndpoint] = useState(view.endpoint);
  const [secret, setSecret] = useState("");
  const [showSecret, setShowSecret] = useState(false);
  const [confirmClear, setConfirmClear] = useState(false);
  const [lastCmd, setLastCmd] = useState<"save" | "setCred" | "clearCred">("save");

  const save = useCommand(api.saveConnection);
  const setCred = useCommand(api.setCredential);
  const clearCred = useCommand(api.clearCredential);

  const [role, field, example] = CONNECTION_HINT[view.connection_id];
  const address = endpoint.trim();
  const endpointDirty = address !== view.endpoint;
  const gushiEmptyError = view.connection_id === "gushi" && address === "";
  const canSave = endpointDirty && !gushiEmptyError && !save.pending;

  const activeError =
    lastCmd === "save"
      ? (save.error ?? setCred.error ?? clearCred.error)
      : lastCmd === "setCred"
        ? (setCred.error ?? save.error ?? clearCred.error)
        : (clearCred.error ?? save.error ?? setCred.error);

  const liveBadge = liveStatus ? SERVICE_STATE[liveStatus.state] : undefined;

  return (
    <div className="flex flex-col gap-2 rounded-lg border border-border-soft bg-inset/45 p-3">
      <div className="flex items-center gap-2">
        <span className="font-mono text-xs font-semibold text-foreground">{view.connection_id}</span>
        <span className="text-2xs text-faint">{role}</span>
        {liveBadge && (
          <Tip
            content={
              liveStatus?.reason
                ? `${liveBadge[0]}：${liveStatus.reason}`
                : liveStatus?.checked_at
                  ? `最近检查于 ${beijingTime(liveStatus.checked_at)}`
                  : "尚未检查"
            }
          >
            <Badge tone={liveBadge[1]} dot className="ml-1">
              检查：{liveBadge[0]}
            </Badge>
          </Tip>
        )}
        <div className="ml-auto flex items-center gap-1.5">
          {view.connection_id === "gushi" ? (
            <Badge tone={view.credential_configured ? "ok" : "warn"}>
              <KeyRound className="size-3" />
              {view.credential_configured ? "凭据已配置" : "凭据未配置"}
            </Badge>
          ) : (
            <Badge tone={view.endpoint ? "live" : "mute"}>
              {view.endpoint ? "自定义主机" : "SDK 默认主机"}
            </Badge>
          )}
        </div>
      </div>

      {/* 地址配置表单 */}
      <form
        className="grid grid-cols-[64px_1fr_auto] items-center gap-2"
        onSubmit={async (e) => {
          e.preventDefault();
          if (!canSave) return;
          setLastCmd("save");
          const result = await save.run(view.connection_id, address);
          if (result) {
            toast.success(
              `已保存 ${view.connection_id} 地址`,
              view.connection_id === "eltdx" && address === ""
                ? "已恢复 SDK 默认主机，重启工作台后生效"
                : address,
            );
            onSaved();
          }
        }}
      >
        <label htmlFor={`ep-${view.connection_id}`} className="text-2xs font-medium text-muted-foreground">
          {field}
        </label>
        <Input
          id={`ep-${view.connection_id}`}
          className="font-mono"
          placeholder={example}
          aria-describedby={view.connection_id === "eltdx" ? "eltdx-address-hint" : undefined}
          value={endpoint}
          disabled={save.pending || save.uncertain}
          onChange={(e) => setEndpoint(e.target.value)}
        />
        <div className="flex items-center gap-1.5">
          {endpointDirty && !save.pending && !save.uncertain && (
            <Button
              type="button"
              variant="ghost"
              size="md"
              onClick={() => {
                save.reset();
                setEndpoint(view.endpoint);
              }}
            >
              <RotateCcw />
              还原
            </Button>
          )}
          <Button type="submit" variant={canSave ? "primary" : "secondary"} size="md" disabled={!canSave}>
            {save.pending ? "保存中…" : "保存地址"}
          </Button>
        </div>
      </form>

      {gushiEmptyError && (
        <p className="pl-[72px] text-2xs text-warn-fg">来源地址不能为空，请填写完整的 https:// 根地址。</p>
      )}

      {view.connection_id === "eltdx" && (
        <div className="flex items-center justify-between gap-2 pl-[72px]">
          <p id="eltdx-address-hint" className="text-2xs text-faint">
            清空地址并保存可恢复 SDK 默认主机，重启后生效。
          </p>
          {address !== "" && !save.pending && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => setEndpoint("")}
            >
              清空为默认
            </Button>
          )}
        </div>
      )}

      {/* 仅 gushi 显示只写凭据配置 */}
      {view.connection_id === "gushi" && (
        <div className="flex flex-col gap-1.5 border-t border-border-soft pt-2.5">
          <form
            className="grid grid-cols-[64px_1fr_auto_auto] items-center gap-2"
            onSubmit={async (e) => {
              e.preventDefault();
              if (!secret || setCred.pending) return;
              setLastCmd("setCred");
              if (await setCred.run("gushi", secret)) {
                setSecret("");
                setShowSecret(false);
                toast.success(
                  view.credential_configured ? "已替换 gushi 凭据" : "已保存 gushi 凭据",
                  "凭据只写不读，配置变更后请结合服务状态确认连通性",
                );
                onSaved();
              }
            }}
          >
            <label htmlFor="cr-gushi" className="text-2xs font-medium text-muted-foreground">
              凭据
            </label>
            <div className="relative flex items-center">
              <Input
                id="cr-gushi"
                type={showSecret ? "text" : "password"}
                autoComplete="off"
                className="pr-8 font-mono"
                placeholder={view.credential_configured ? "输入新凭据以替换" : "输入凭据"}
                value={secret}
                disabled={setCred.pending}
                onChange={(e) => setSecret(e.target.value)}
              />
              <button
                type="button"
                aria-label={showSecret ? "隐藏凭据" : "显示凭据"}
                className="absolute right-1.5 grid size-6 place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
                onClick={() => setShowSecret((prev) => !prev)}
              >
                {showSecret ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
              </button>
            </div>
            <Button
              type="submit"
              variant={secret ? "primary" : "secondary"}
              size="md"
              disabled={!secret || setCred.pending}
            >
              {setCred.pending ? "保存中…" : view.credential_configured ? "替换" : "保存"}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="md"
              disabled={!view.credential_configured || clearCred.pending}
              onClick={() => setConfirmClear(true)}
            >
              <Trash2 />
              清除
            </Button>
          </form>
          <p className="pl-[72px] text-2xs text-faint">
            凭据仅单向写入本机密钥存储，提交后自动清空输入框且不回显原文。
          </p>

          <ConfirmDialog
            open={confirmClear}
            onOpenChange={setConfirmClear}
            tone="danger"
            title="清除 gushi 凭据？"
            description="清除后本机将移除已保存的选股来源令牌，工作台重启后 gushi 连接将不可用。"
            details={
              <div className="flex flex-col gap-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-faint">连接身份</span>
                  <span className="font-mono font-medium text-foreground">gushi（选股来源）</span>
                </div>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-faint">当前地址</span>
                  <span className="truncate font-mono text-body">{view.endpoint || "未设置"}</span>
                </div>
              </div>
            }
            confirmLabel="确认清除"
            pending={clearCred.pending}
            onConfirm={async () => {
              setLastCmd("clearCred");
              if (await clearCred.run("gushi")) {
                toast.success("已清除 gushi 凭据", "工作台重启后生效");
                onSaved();
              }
            }}
          />
        </div>
      )}

      <ErrorBanner error={activeError} />
    </div>
  );
}

/** 右侧上半部：6 项核心服务实时体检卡。 */
function ServiceHealthCard({
  poll,
  filter,
  onFilterChange,
}: {
  poll: Poll<ServiceStatus[]>;
  filter: "all" | "attention";
  onFilterChange: (next: "all" | "attention") => void;
}) {
  const refresh = useCommand(api.refreshStatus);
  const all = poll.data ?? [];
  const attentionCount = all.filter(isAttentionService).length;
  const failedCount = all.filter((s) => s.state === "failed").length;
  const visible = filter === "attention" ? all.filter(isAttentionService) : all;
  const initialLoading = poll.loading && !poll.data;

  const accentClass = !poll.data
    ? "bg-border"
    : failedCount > 0
      ? "bg-destructive"
      : attentionCount > 0
        ? "bg-warn"
        : all.length > 0
          ? "bg-ok"
          : "bg-border";

  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <div aria-hidden className={cn("h-[3px] flex-none transition-colors", accentClass)} />
      <CardHeader
        title={
          <>
            <Activity aria-hidden className="size-3.5 text-muted-foreground" />
            <span>服务状态</span>
            {all.length > 0 &&
              (attentionCount > 0 ? (
                <Badge tone={failedCount > 0 ? "fail" : "warn"}>{attentionCount} 项需关注</Badge>
              ) : (
                <Badge tone="ok">正常</Badge>
              ))}
          </>
        }
        hint="已配置凭据不代表连接可用，以检查结果为准"
        aside={
          <div className="flex items-center gap-1.5">
            {attentionCount > 0 && (
              <div className="flex items-center rounded-md border border-border-soft bg-inset p-0.5">
                <button
                  type="button"
                  aria-pressed={filter === "all"}
                  onClick={() => onFilterChange("all")}
                  className={cn(
                    "rounded px-1.5 py-0.5 text-2xs transition-colors",
                    filter === "all" ? "bg-card font-medium text-foreground" : "text-faint hover:text-foreground",
                  )}
                >
                  全部
                </button>
                <button
                  type="button"
                  aria-pressed={filter === "attention"}
                  onClick={() => onFilterChange("attention")}
                  className={cn(
                    "rounded px-1.5 py-0.5 text-2xs transition-colors",
                    filter === "attention"
                      ? "bg-warn/15 font-medium text-warn-fg"
                      : "text-faint hover:text-foreground",
                  )}
                >
                  需关注 {attentionCount}
                </button>
              </div>
            )}
            <Button
              size="sm"
              variant="secondary"
              disabled={refresh.pending}
              onClick={async () => {
                const next = await refresh.run();
                if (next) {
                  const issues = next.filter(isAttentionService).length;
                  if (issues > 0) {
                    toast.warn("服务状态已更新", `发现 ${issues} 项服务受限或异常`);
                  } else {
                    toast.success("服务状态检查完成", `已核验 ${next.length} 项服务`);
                  }
                  poll.refresh();
                }
              }}
            >
              <RefreshCw className={refresh.pending ? "animate-spin" : undefined} />
              {refresh.pending ? "检查中…" : "立即检查"}
            </Button>
          </div>
        }
      />

      <ErrorBanner error={refresh.error} className="mx-4 mt-3" />
      {poll.error && poll.data && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          className="mx-4 mt-3"
          action={
            <Button size="sm" variant="secondary" onClick={poll.refresh}>
              <RefreshCw />
              重试读取
            </Button>
          }
        >
          {poll.error.problem.message}
        </Banner>
      )}

      {initialLoading ? (
        <div className="flex flex-col gap-2 px-4 py-3">
          {[0, 1, 2, 3, 4, 5].map((i) => (
            <div key={i} className="flex h-9 items-center gap-3">
              <Skeleton className="size-2 rounded-full" />
              <Skeleton className="h-3.5 w-16" />
              <Skeleton className="h-3 flex-1" />
              <Skeleton className="h-5 w-14" />
            </div>
          ))}
        </div>
      ) : visible.length > 0 ? (
        <ul className="divide-y divide-border-soft px-4 py-1">
          {visible.map((s) => {
            const [label, tone] = SERVICE_STATE[s.state];
            return (
              <li key={s.service} className="flex min-h-[42px] items-center gap-2.5 py-2">
                <i aria-hidden className={cn("size-2 flex-none rounded-full", TONE_DOT[tone])} />
                <div className="w-[74px] flex-none">
                  <span className="block text-xs leading-tight font-medium text-body">{SERVICE[s.service]}</span>
                  <span className="block text-[10.5px] leading-tight text-faint">{SERVICE_ROLE[s.service]}</span>
                </div>
                <Tip content={s.reason ?? undefined}>
                  <span className="min-w-0 flex-1 truncate text-2xs text-muted-foreground">{s.reason ?? "—"}</span>
                </Tip>
                <Tip content={s.checked_at ? `最近检查：${beijingDateTime(s.checked_at)}` : undefined}>
                  <span className="flex-none whitespace-nowrap text-right font-mono text-2xs text-faint tabular-nums">
                    {s.checked_at ? `检查于 ${beijingTime(s.checked_at)}` : s.state === "idle" ? "—" : "尚未检查"}
                  </span>
                </Tip>
                <Badge tone={tone} className="min-w-[62px] flex-none justify-center">
                  {label}
                </Badge>
              </li>
            );
          })}
        </ul>
      ) : poll.error && poll.error.problem.code !== "not_found" ? (
        <EmptyState
          compact
          tone="warn"
          title="读取服务状态失败"
          description={poll.error.problem.message}
          action={
            <Button size="sm" variant="secondary" onClick={poll.refresh}>
              <RefreshCw />
              重试读取
            </Button>
          }
        />
      ) : (
        <EmptyState compact icon={Activity} title="没有服务状态" />
      )}
    </Card>
  );
}

/** 右侧下半部：独立滚动的备份与隔离恢复卡。 */
function BackupCard({
  poll,
  verified,
  onVerified,
}: {
  poll: Poll<Page<BackupEntry>>;
  verified: VerifiedMap;
  onVerified: (id: string, result: { ok: boolean; at: string }) => void;
}) {
  const create = useCommand(api.createBackup);
  const verify = useCommand(api.verifyBackup);
  const [verifyingId, setVerifyingId] = useState<string | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<BackupEntry | null>(null);
  const [restored, setRestored] = useState<Restored>();
  const [lastCmd, setLastCmd] = useState<"create" | "verify">("create");

  const items = poll.data?.items ?? [];
  const initialLoading = poll.loading && !poll.data;
  const activeError = lastCmd === "create" ? (create.error ?? verify.error) : (verify.error ?? create.error);

  const handleCreate = async () => {
    setLastCmd("create");
    const created = await create.run();
    if (created) {
      toast.success("备份已创建", shortId(created.backup_id, "BK-"));
      poll.refresh();
    }
  };

  return (
    <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            <DatabaseBackup aria-hidden className="size-3.5 text-muted-foreground" />
            <span>备份</span>
            {poll.data && (
              <span className="rounded bg-overlay/[.06] px-1.5 py-0.5 font-mono text-2xs font-medium text-muted-foreground tabular-nums">
                {poll.data.total}
              </span>
            )}
          </>
        }
        hint="恢复只写入隔离的空目录，不覆盖当前数据"
        aside={
          <div className="flex items-center gap-1.5">
            <Button size="sm" variant="ghost" onClick={poll.refresh}>
              <RefreshCw />
              刷新列表
            </Button>
            <Button size="sm" variant="primary" disabled={create.pending} onClick={handleCreate}>
              <Plus />
              {create.pending ? "创建中…" : "创建备份"}
            </Button>
          </div>
        }
      />

      {/* 固定顶部反馈区：不随列表滚动消失 */}
      <div className="flex flex-none flex-col gap-2 px-4 pt-3 empty:hidden">
        <ErrorBanner error={activeError} />
        {poll.error && poll.data && (
          <Banner
            tone="warn"
            variant="inline"
            role="alert"
            action={
              <Button size="sm" variant="secondary" onClick={poll.refresh}>
                <RefreshCw />
                重试读取
              </Button>
            }
          >
            {poll.error.problem.message}
          </Banner>
        )}
        {restored && (
          <Banner
            tone="ok"
            variant="inline"
            action={
              <div className="flex items-center gap-1">
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => copyText("恢复目录路径", restored.directory)}
                >
                  <Copy />
                  复制路径
                </Button>
                <button
                  type="button"
                  aria-label="关闭恢复提示"
                  onClick={() => setRestored(undefined)}
                  className="grid size-6 place-items-center rounded text-ok-fg/80 transition-colors hover:bg-overlay/5 hover:text-ok-fg"
                >
                  <X className="size-3.5" />
                </button>
              </div>
            }
          >
            已恢复备份 <span className="font-mono font-medium">{shortId(restored.backup_id, "BK-")}</span> 到{" "}
            <span className="font-mono">{restored.directory}</span>
          </Banner>
        )}
      </div>

      {/* 独立滚动备份列表 */}
      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-1">
        {initialLoading ? (
          <div className="flex flex-col gap-3 py-3">
            {[0, 1, 2].map((i) => (
              <div key={i} className="flex flex-col gap-1.5 border-b border-border-soft pb-3 last:border-b-0">
                <div className="flex items-center justify-between gap-2">
                  <Skeleton className="h-4 w-24" />
                  <Skeleton className="h-5 w-16" />
                </div>
                <Skeleton className="h-3 w-48" />
              </div>
            ))}
          </div>
        ) : items.length > 0 ? (
          <ul className="divide-y divide-border-soft">
            {items.map((b) => {
              const v = verified[b.backup_id];
              const isVerifying = verifyingId === b.backup_id && verify.pending;
              return (
                <li key={b.backup_id} className="flex flex-col gap-1.5 py-2.5">
                  <div className="flex items-center gap-2">
                    <Tip content={`完整备份编号：${b.backup_id}（点击复制）`}>
                      <button
                        type="button"
                        onClick={() => copyText("备份编号", b.backup_id)}
                        className="group inline-flex items-center gap-1 rounded font-mono text-xs font-medium text-foreground transition-colors hover:text-primary"
                      >
                        <span>{shortId(b.backup_id, "BK-")}</span>
                        <Copy className="size-3 text-faint opacity-0 transition-opacity group-hover:opacity-100" />
                      </button>
                    </Tip>
                    {v ? (
                      <Badge tone={v.ok ? "ok" : "warn"}>
                        {v.ok ? "校验通过" : "校验失败"} · {beijingTime(v.at)}
                      </Badge>
                    ) : (
                      <Badge>未校验</Badge>
                    )}
                    <div className="ml-auto flex items-center gap-1">
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={verify.pending}
                        onClick={async () => {
                          setLastCmd("verify");
                          setVerifyingId(b.backup_id);
                          const result = await verify.run(b.backup_id);
                          setVerifyingId(null);
                          onVerified(b.backup_id, { ok: !!result, at: new Date().toISOString() });
                          if (result) {
                            toast.success("备份校验通过", shortId(b.backup_id, "BK-"));
                          }
                        }}
                      >
                        <ShieldCheck />
                        {isVerifying ? "校验中…" : "校验"}
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => setRestoreTarget(b)}>
                        <FolderOutput />
                        隔离恢复
                      </Button>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs text-faint">
                    <span className={cn(!b.format && "text-warn-fg")}>{b.format ?? "清单异常"}</span>
                    <span aria-hidden>·</span>
                    {b.store_id ? (
                      <Tip content={`原配对库完整编号：${b.store_id}（点击复制）`}>
                        <button
                          type="button"
                          onClick={() => copyText("配对库编号", b.store_id!)}
                          className="font-mono text-faint transition-colors hover:text-foreground"
                        >
                          库 {shortId(b.store_id)}
                        </button>
                      </Tip>
                    ) : (
                      <span>库 未知</span>
                    )}
                  </div>

                  {b.problem && (
                    <Banner tone="warn" variant="inline" className="mt-1">
                      {b.problem.message}
                    </Banner>
                  )}
                </li>
              );
            })}
          </ul>
        ) : poll.error && poll.error.problem.code !== "not_found" ? (
          <EmptyState
            compact
            tone="warn"
            title="读取备份列表失败"
            description={poll.error.problem.message}
            action={
              <Button size="sm" variant="secondary" onClick={poll.refresh}>
                <RefreshCw />
                重试读取
              </Button>
            }
          />
        ) : (
          <EmptyState
            compact
            icon={DatabaseBackup}
            title="尚无备份"
            description="随时创建本机数据库的隔离快照，用于完整性校验或独立目录恢复"
            action={
              <Button size="sm" variant="primary" disabled={create.pending} onClick={handleCreate}>
                <Plus />
                立即创建备份
              </Button>
            }
          />
        )}
      </div>

      {/* 吸底元信息条 */}
      {poll.data && (
        <div className="flex flex-none items-center justify-between border-t border-border-soft bg-inset/40 px-4 py-2 text-2xs text-faint">
          <span className="font-mono tabular-nums">读取于 {beijingTime(poll.data.refreshed_at)}</span>
          <span>校验状态仅保留在当前会话</span>
        </div>
      )}

      {restoreTarget && (
        <RestoreBackupDialog
          key={restoreTarget.backup_id}
          backup={restoreTarget}
          verification={verified[restoreTarget.backup_id]}
          onClose={() => setRestoreTarget(null)}
          onRestored={(result) => {
            setRestored(result);
            setRestoreTarget(null);
            toast.success("备份隔离恢复完成", result.directory);
          }}
        />
      )}
    </Card>
  );
}

/** 隔离恢复模态弹窗：展示源备份元信息，支持 commit_unknown 锁定目标目录后按原身份重试。 */
function RestoreBackupDialog({
  backup,
  verification,
  onClose,
  onRestored,
}: {
  backup: BackupEntry;
  verification: { ok: boolean; at: string } | undefined;
  onClose: () => void;
  onRestored: (result: Restored) => void;
}) {
  const [dir, setDir] = useState("");
  const restore = useCommand(api.restoreBackup);
  const trimmed = dir.trim();
  const locked = restore.pending || restore.uncertain;

  return (
    <Dialog open onOpenChange={(open) => !open && !restore.pending && onClose()}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>隔离恢复备份</DialogTitle>
          <DialogDescription>
            备份内容将恢复到指定的空目录，绝不覆盖或改动当前正在运行的工作台数据。
          </DialogDescription>
        </DialogHeader>

        {/* 源备份元信息预览 */}
        <div className="flex flex-col gap-1.5 rounded-lg border bg-inset px-3.5 py-2.5 text-2xs">
          <div className="flex items-center justify-between gap-2">
            <span className="text-faint">源备份编号</span>
            <button
              type="button"
              onClick={() => copyText("备份编号", backup.backup_id)}
              className="inline-flex items-center gap-1 font-mono text-foreground hover:text-primary"
            >
              <span>{shortId(backup.backup_id, "BK-")}</span>
              <Copy className="size-3 text-faint" />
            </button>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="text-faint">格式与原配对库</span>
            <span className="font-mono text-body">
              {backup.format ?? "清单异常"} · {backup.store_id ? shortId(backup.store_id) : "未知"}
            </span>
          </div>
          <div className="flex items-center justify-between gap-2">
            <span className="text-faint">本会话校验状态</span>
            {verification ? (
              <Badge tone={verification.ok ? "ok" : "warn"}>
                {verification.ok ? <CheckCircle2 className="size-3" /> : <AlertTriangle className="size-3" />}
                {verification.ok ? "校验通过" : "校验失败"} · {beijingTime(verification.at)}
              </Badge>
            ) : (
              <Badge>尚未校验</Badge>
            )}
          </div>
        </div>

        {!verification?.ok && (
          <Banner tone="warn" variant="inline">
            {verification
              ? "该备份在当前会话中校验未通过，恢复可能会被后端拒绝。"
              : "建议恢复前先点击「校验」确认备份文件完整；也可直接尝试恢复由后端核验。"}
          </Banner>
        )}

        <form
          id="restore-backup-form"
          className="flex flex-col gap-2"
          onSubmit={async (e) => {
            e.preventDefault();
            if (!trimmed || restore.pending) return;
            const result = await restore.run(backup.backup_id, trimmed);
            if (result) onRestored(result);
          }}
        >
          <label htmlFor="restore-target-dir" className="text-2xs font-medium text-body">
            目标空目录
          </label>
          <Input
            id="restore-target-dir"
            autoFocus
            className="font-mono"
            placeholder="目标空目录，如 D:\\恢复\\2026-12-05"
            value={dir}
            disabled={locked}
            onChange={(e) => setDir(e.target.value)}
          />
          {!trimmed && !restore.uncertain && (
            <p className="text-2xs text-faint">请输入本机尚未使用的空目录路径后再执行恢复。</p>
          )}
          {restore.uncertain && (
            <p className="text-2xs text-warn-fg">
              上次恢复结果未知，已锁定目标目录；点击「按原身份重试」会沿用同一命令键。
            </p>
          )}
        </form>

        <ErrorBanner error={restore.error} />

        <DialogFooter>
          <Button variant="ghost" disabled={restore.pending} onClick={onClose}>
            取消
          </Button>
          <Button
            type="submit"
            form="restore-backup-form"
            variant="primary"
            disabled={!trimmed || restore.pending}
          >
            <FolderOutput />
            {restore.pending ? "恢复中…" : restore.uncertain ? "按原身份重试" : "开始隔离恢复"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
