/**
 * 系统：视口锁定双栏工作区；
 * 左栏独立滚动展示交易终端运行控制与服务状态体检，
 * 右栏独立滚动展示本机备份列表与聚焦隔离恢复 Dialog。
 * 插件选择与配置统一在通用“插件”页面（#/plugins）维护；
 * 账户快照、未分配资产与 A 股交易费用在交易单元页。
 */
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Copy,
  DatabaseBackup,
  FolderOutput,
  Plus,
  RefreshCw,
  ShieldCheck,
  X,
} from "lucide-react";
import { useState } from "react";

import {
  api,
  type BackupEntry,
  type Page,
  type Restored,
  type ServiceStatus,
} from "@/api/workbench";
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
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { toast } from "@/components/ui/toast";
import { ToggleGroup, ToggleGroupItem } from "@/components/ui/toggle-group";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { usePoll, type Poll } from "@/hooks/use-poll";
import { useWorkbenchStatus } from "@/hooks/use-status";
import { beijingDateTime, beijingTime, shortId } from "@/lib/format";
import { SERVICE, type Tone } from "@/lib/labels";
import { describeCapabilityService } from "@/lib/plugins";
import { cn } from "@/lib/utils";
import { TerminalRuntimeCard } from "./terminal-runtime";

const SERVICE_ROLE: Record<ServiceStatus["service"], string> = {
  sources: "能力汇总",
  market: "能力汇总",
  terminal: "能力汇总",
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
  const status = useWorkbenchStatus();
  const backups = usePoll((s) => api.backups({ limit: 20 }, s), [], { polling: false });
  const [verified, setVerified] = useState<VerifiedMap>({});
  const [serviceFilter, setServiceFilter] = useState<"all" | "attention">("all");

  const attentionCount = (status.data ?? []).filter(isAttentionService).length;
  const effectiveServiceFilter = attentionCount > 0 ? serviceFilter : "all";

  return (
    <div className="grid h-full min-h-[600px] grid-cols-12 gap-4 overflow-hidden px-6 py-5">
      {/* 左栏独立滚动：交易终端运行控制与服务状态体检 */}
      <div className="col-span-6 flex min-h-0 flex-col gap-4 overflow-y-auto pr-1 pb-1">
        <TerminalRuntimeCard onStateChange={status.refresh} />
        <ServiceHealthCard
          poll={status}
          filter={effectiveServiceFilter}
          onFilterChange={setServiceFilter}
        />
      </div>

      {/* 右栏：独立滚动备份与隔离恢复 */}
      <div className="col-span-6 flex min-h-0 flex-col gap-4 overflow-hidden">
        <BackupCard
          poll={backups}
          verified={verified}
          onVerified={(id, entry) => setVerified((prev) => ({ ...prev, [id]: entry }))}
        />
      </div>
    </div>
  );
}

/** 6 项核心能力与内置服务实时体检卡。 */
function ServiceHealthCard({
  poll,
  filter,
  onFilterChange,
}: {
  poll: Poll<ServiceStatus[]>;
  filter: "all" | "attention";
  onFilterChange: (next: "all" | "attention") => void;
}) {
  const refresh = useAction(api.refreshStatus);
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
        hint="插件已启动不代表外部可达，以最近检查或读取结果为准"
        aside={
          <div className="flex items-center gap-1.5">
            {attentionCount > 0 && (
              <ToggleGroup
                type="single"
                aria-label="服务状态筛选"
                value={filter}
                onValueChange={(next) => {
                  if (next) onFilterChange(next as "all" | "attention");
                }}
                className="rounded-md border border-border-soft bg-inset p-0.5"
              >
                <ToggleGroupItem value="all" className="rounded px-1.5 py-0.5 text-2xs data-[state=on]:ring-0">
                  全部
                </ToggleGroupItem>
                <ToggleGroupItem
                  value="attention"
                  className="rounded px-1.5 py-0.5 text-2xs data-[state=on]:bg-warn/15 data-[state=on]:text-warn-fg data-[state=on]:ring-0"
                >
                  需关注 {attentionCount}
                </ToggleGroupItem>
              </ToggleGroup>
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
            const { pluginBadge, externalBadge } = describeCapabilityService(s);
            const [label, tone] = externalBadge;
            return (
              <li key={s.service} className="flex min-h-[42px] items-center gap-2.5 py-2">
                <i aria-hidden className={cn("size-2 flex-none rounded-full", TONE_DOT[tone])} />
                <div className="w-[74px] flex-none">
                  <span className="block text-xs leading-tight font-medium text-body">{SERVICE[s.service]}</span>
                  <span className="block text-2xs leading-tight text-faint">{SERVICE_ROLE[s.service]}</span>
                </div>
                <Tip content={s.reason ?? undefined}>
                  <span className="min-w-0 flex-1 truncate text-2xs text-muted-foreground">{s.reason ?? "—"}</span>
                </Tip>
                <Tip content={s.checked_at ? `最近检查：${beijingDateTime(s.checked_at)}` : undefined}>
                  <span className="flex-none whitespace-nowrap text-right font-mono text-2xs text-faint tabular-nums">
                    {s.checked_at ? `检查于 ${beijingTime(s.checked_at)}` : s.state === "idle" ? "—" : "尚未检查"}
                  </span>
                </Tip>
                {pluginBadge && (
                  <Badge tone={pluginBadge[1]} className="flex-none justify-center">
                    {pluginBadge[0]}
                  </Badge>
                )}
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
  const create = useAction(api.createBackup);
  const verify = useAction(api.verifyBackup);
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
                        className="group inline-flex items-center gap-1 rounded font-mono text-xs font-medium text-foreground transition-colors hover:text-info"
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

/** 隔离恢复模态弹窗：展示源备份元信息，目标目录必须为未使用的空目录。 */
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
  const restore = useAction(api.restoreBackup);
  const trimmed = dir.trim();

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
              className="inline-flex items-center gap-1 font-mono text-foreground hover:text-info"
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
          <Label htmlFor="restore-target-dir" className="text-body">
            目标空目录
          </Label>
          <Input
            id="restore-target-dir"
            autoFocus
            className="font-mono"
            placeholder="目标空目录，如 D:\\恢复\\2026-12-05"
            value={dir}
            disabled={restore.pending}
            onChange={(e) => setDir(e.target.value)}
          />
          {!trimmed && (
            <p className="text-2xs text-faint">请输入本机尚未使用的空目录路径后再执行恢复。</p>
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
            {restore.pending ? "恢复中…" : "开始隔离恢复"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
