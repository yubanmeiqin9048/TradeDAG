/**
 * 数据备份与隔离恢复面板（`#/plugins/backups`）。
 */
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  DatabaseBackup,
  FolderOutput,
  HardDrive,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";

import { queryKeys } from "@/shared/api/queries";
import { api, type BackupEntry, type MarketHistoryCacheStatus, type Restored } from "@/shared/api/resources";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { Checkbox } from "@/shared/ui/checkbox";
import { CopyableId } from "@/shared/ui/copy-button";
import { CountBadge } from "@/shared/ui/count-badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/dialog";
import { EmptyState } from "@/shared/ui/empty-state";
import { Input } from "@/shared/ui/input";
import { Label } from "@/shared/ui/label";
import { PaginationBar, usePagination } from "@/shared/ui/pagination";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Skeleton } from "@/shared/ui/skeleton";
import { SortOrderToggle, type SortOrder } from "@/shared/ui/table";
import { toast } from "@/shared/ui/toast";
import { useAction, useCommand } from "@/shared/hooks/use-command";
import { beijingTime, formatBytes, shortId } from "@/shared/lib/format";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { cn } from "@/shared/lib/utils";

type VerifiedMap = Record<string, { ok: boolean; at: string }>;

export function BackupsPanel() {
  const queryClient = useQueryClient();
  const [order, setOrder] = useState<SortOrder>("asc");
  const { page, pageSize, offset, setPage, setPageSize, resetPage } = usePagination({
    initialPageSize: 20,
    scopeKey: order,
  });
  const backupsQuery = useQuery({
    ...workbenchQueryOptions({
      queryKey: queryKeys.backups.list({ offset, limit: pageSize, order }),
      queryFn: (s) => api.backups({ offset, limit: pageSize, order }, s),
      fallbackPoll: false,
    }),
    placeholderData: keepPreviousData,
  });
  const [verified, setVerified] = useState<VerifiedMap>({});
  const create = useAction(api.createBackup);
  const verify = useAction(api.verifyBackup);
  const [verifyingId, setVerifyingId] = useState<string | null>(null);
  const [restoreTarget, setRestoreTarget] = useState<BackupEntry | null>(null);
  const [restored, setRestored] = useState<Restored>();
  const [lastCmd, setLastCmd] = useState<"create" | "verify">("create");
  const retentionQuery = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.backups.retention,
      queryFn: (s) => api.retentionSettings(s),
      fallbackPoll: false,
    }),
  );
  const saveRetention = useAction((days: number | null) => api.updateRetentionSettings(days));
  const [permanentRetention, setPermanentRetention] = useState(false);
  const [retentionDaysInput, setRetentionDaysInput] = useState("30");
  const historyCacheQuery = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.backups.historyCache,
      queryFn: (s) => api.marketHistoryCacheStatus(s),
      fallbackPoll: false,
    }),
  );
  const clearHistoryCache = useCommand(api.clearMarketHistoryCache);
  const [clearCacheOpen, setClearCacheOpen] = useState(false);

  const cacheStatus: MarketHistoryCacheStatus | undefined =
    historyCacheQuery.data && typeof historyCacheQuery.data.size_bytes === "number"
      ? historyCacheQuery.data
      : undefined;

  const handleClearHistoryCache = async () => {
    const cleared = await clearHistoryCache.run();
    if (cleared) {
      queryClient.setQueryData(queryKeys.backups.historyCache, cleared);
      toast.success("历史行情缓存已清理", `当前占用 ${formatBytes(cleared.size_bytes)}`);
    }
  };

  const loadedRetention = retentionQuery.data?.detail_retention_days;

  useEffect(() => {
    if (loadedRetention === undefined) return;
    if (loadedRetention === null) {
      setPermanentRetention(true);
    } else {
      setPermanentRetention(false);
      setRetentionDaysInput(String(loadedRetention));
    }
  }, [loadedRetention]);

  const handleSaveRetention = async () => {
    if (permanentRetention) {
      const saved = await saveRetention.run(null);
      if (saved) {
        toast.success("已更新明细保留策略", "永久保留全部运行明细");
        void retentionQuery.refetch();
      }
      return;
    }
    const parsed = Number.parseInt(retentionDaysInput, 10);
    if (!Number.isInteger(parsed) || parsed < 1) {
      toast.error("保留天数无效", "请输入大于等于 1 的正整数，或勾选永久保留");
      return;
    }
    const saved = await saveRetention.run(parsed);
    if (saved) {
      toast.success("已更新明细保留策略", `普通逐股中间明细保留最近 ${parsed} 天`);
      void retentionQuery.refetch();
    }
  };

  const items = backupsQuery.data?.items ?? [];
  const initialLoading = backupsQuery.isPending && !backupsQuery.data;
  const activeError = lastCmd === "create" ? (create.error ?? verify.error) : (verify.error ?? create.error);

  const handleCreate = async () => {
    setLastCmd("create");
    const created = await create.run();
    if (created) {
      toast.success("备份已创建", shortId(created.backup_id, "BK-"));
      if (offset === 0) {
        void backupsQuery.refetch();
      } else {
        resetPage();
      }
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-hidden">
      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            <DatabaseBackup aria-hidden className="size-3.5 text-muted-foreground" />
            <span>本机数据备份</span>
            {backupsQuery.data && <CountBadge value={backupsQuery.data.total} />}
          </>
        }
        hint="恢复时只写入指定的空目录，不覆盖当前工作台数据"
        aside={
          <div className="flex items-center gap-1.5">
            <SortOrderToggle
              size="xs"
              order={order}
              onChange={setOrder}
              ascLabel="编号升序"
              descLabel="编号降序"
            />
            <RefreshButton
              label="刷新列表"
              tip="重新读取本机备份目录清单"
              refreshing={backupsQuery.isRefetching}
              onRefresh={() => refetchAll(backupsQuery)}
            />
            <Button
              size="sm"
              variant="secondary"
              pending={create.pending}
              pendingText="创建中…"
              onClick={() => void handleCreate()}
            >
              {!create.pending && <Plus />}
              创建备份
            </Button>
          </div>
        }
      />

      <div
        data-testid="retention-settings-card"
        className="flex flex-none flex-col gap-2 border-b border-border-soft bg-inset/35 px-4 py-3"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <span className="text-xs font-semibold text-foreground">运行明细保留设置</span>
            <Badge tone={permanentRetention ? "ok" : "mute"}>
              {permanentRetention ? "永久保留" : `保留 ${retentionDaysInput || "30"} 天`}
            </Badge>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-2xs text-body">
              <Checkbox
                aria-label="永久保留运行明细"
                checked={permanentRetention}
                onCheckedChange={(checked) => setPermanentRetention(Boolean(checked))}
              />
              <span>永久保留</span>
            </label>
            {!permanentRetention && (
              <div className="inline-flex items-center gap-1.5 text-2xs text-body">
                <Label htmlFor="retention-days-input" className="text-2xs text-muted-foreground">
                  保留天数
                </Label>
                <Input
                  id="retention-days-input"
                  aria-label="运行明细保留天数"
                  type="number"
                  min={1}
                  step={1}
                  value={retentionDaysInput}
                  onChange={(e) => setRetentionDaysInput(e.target.value)}
                  className="h-7 w-20 px-2 font-mono text-xs tabular-nums"
                />
                <span>天</span>
              </div>
            )}
            <Button
              size="sm"
              variant="secondary"
              pending={saveRetention.pending}
              pendingText="保存中…"
              onClick={() => void handleSaveRetention()}
            >
              保存保留设置
            </Button>
          </div>
        </div>
        <p className="text-2xs text-muted-foreground">
          正式轮次摘要、出口计数与集合统计分母，以及实盘和模拟的计划、委托（含已发未成交）、撤单、成交、账本及对应原修订与公式快照始终永久受保护；其余普通逐股中间明细按上述天数清理。
        </p>
        <ErrorBanner error={saveRetention.error} />
      </div>

      <div className="flex flex-none flex-col gap-2 px-4 pt-3 empty:hidden">
        <ErrorBanner error={activeError} />
        {backupsQuery.error && backupsQuery.data && (
          <Banner
            tone="warn"
            variant="inline"
            role="alert"
            action={
              <Button size="sm" variant="secondary" onClick={() => void backupsQuery.refetch()}>
                <RefreshCw />
                重试读取
              </Button>
            }
          >
            {backupsQuery.error.problem.message}
          </Banner>
        )}
        {restored && (
          <Banner
            tone="ok"
            variant="inline"
            action={
              <div className="flex items-center gap-1">
                <CopyableId value={restored.directory} label="恢复目录路径" display="复制路径" />
                <button
                  type="button"
                  aria-label="关闭恢复提示"
                  onClick={() => setRestored(undefined)}
                  className="grid size-6 place-items-center rounded text-faint transition-colors hover:bg-overlay/5 hover:text-foreground"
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
                  <div className="flex flex-wrap items-center gap-2">
                    <CopyableId
                      value={b.backup_id}
                      prefix="BK-"
                      label="备份编号"
                      className="text-xs font-medium text-foreground"
                    />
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
                        disabled={verify.pending && !isVerifying}
                        pending={isVerifying}
                        pendingText="校验中…"
                        onClick={async () => {
                          setLastCmd("verify");
                          setVerifyingId(b.backup_id);
                          const result = await verify.run(b.backup_id);
                          setVerifyingId(null);
                          setVerified((prev) => ({
                            ...prev,
                            [b.backup_id]: { ok: !!result, at: new Date().toISOString() },
                          }));
                          if (result) {
                            toast.success("备份校验通过", shortId(b.backup_id, "BK-"));
                          }
                        }}
                      >
                        {!isVerifying && <ShieldCheck />}
                        校验
                      </Button>
                      <Button size="sm" variant="ghost" onClick={() => setRestoreTarget(b)}>
                        <FolderOutput />
                        隔离恢复
                      </Button>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-2xs text-faint">
                    <span className={cn(!b.format && "text-body")}>{b.format ?? "清单异常"}</span>
                    <span aria-hidden>·</span>
                    {b.store_id ? (
                      <CopyableId
                        value={b.store_id}
                        label="配对库编号"
                        display={`库 ${shortId(b.store_id)}`}
                        className="px-1 py-0 text-faint"
                      />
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
        ) : backupsQuery.error && backupsQuery.error.problem.code !== "not_found" ? (
          <EmptyState
            compact
            tone="warn"
            title="读取备份列表失败"
            description={backupsQuery.error.problem.message}
            action={
              <Button size="sm" variant="secondary" onClick={() => void backupsQuery.refetch()}>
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
              <Button
                size="sm"
                variant="primary"
                pending={create.pending}
                pendingText="创建中…"
                onClick={() => void handleCreate()}
              >
                {!create.pending && <Plus />}
                立即创建备份
              </Button>
            }
          />
        )}
      </div>

      {backupsQuery.data && (
        <PaginationBar
          density="compact"
          className="flex-none"
          page={page}
          pageSize={pageSize}
          total={backupsQuery.data.total}
          itemCount={items.length}
          onPageChange={setPage}
          onPageSizeChange={setPageSize}
          pageSizeOptions={[10, 20, 50]}
        />
      )}

      {backupsQuery.data && (
        <div className="flex flex-none flex-wrap items-center justify-between gap-2 border-t border-border-soft bg-inset/40 px-4 py-2 text-2xs text-faint">
          <span className="font-mono tabular-nums">读取于 {beijingTime(backupsQuery.data.refreshed_at)}</span>
          <span>校验结论仅在当前页面会话内保留</span>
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

    <Card data-testid="market-history-cache-card" className="flex flex-none flex-col overflow-hidden">
      <CardHeader
        title={
          <>
            <HardDrive aria-hidden className="size-3.5 text-muted-foreground" />
            <span>历史行情缓存</span>
          </>
        }
        hint="独立持久化已收盘历史分时、日线、除权除息、分笔与逐日事件，供历史回测直接复用"
        aside={
          <div className="flex items-center gap-1.5">
            <RefreshButton
              label="刷新缓存状态"
              tip="重新读取本地历史行情缓存占用与覆盖范围"
              refreshing={historyCacheQuery.isRefetching}
              onRefresh={() => refetchAll(historyCacheQuery)}
            />
            <Button
              size="sm"
              variant="secondary"
              pending={clearHistoryCache.pending}
              pendingText="清理中…"
              onClick={() => setClearCacheOpen(true)}
            >
              {!clearHistoryCache.pending && <Trash2 />}
              清理缓存
            </Button>
          </div>
        }
      />
      <div className="flex flex-col gap-2.5 px-4 py-3">
        {historyCacheQuery.isPending && !cacheStatus ? (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {[0, 1, 2, 3].map((i) => (
              <div key={i} className="flex flex-col gap-1.5">
                <Skeleton className="h-3 w-16" />
                <Skeleton className="h-4 w-24" />
              </div>
            ))}
          </div>
        ) : (
          <dl className="grid grid-cols-2 divide-y divide-border-soft rounded-lg border border-border-soft bg-inset/45 sm:grid-cols-4 sm:divide-x sm:divide-y-0">
            <div className="flex flex-col gap-0.5 px-3 py-2">
              <dt className="text-2xs text-faint">缓存占用</dt>
              <dd className="font-mono text-xs font-medium text-foreground tabular-nums">
                {cacheStatus ? formatBytes(cacheStatus.size_bytes) : "—"}
              </dd>
            </div>
            <div className="flex flex-col gap-0.5 px-3 py-2">
              <dt className="text-2xs text-faint">已缓存证券</dt>
              <dd className="font-mono text-xs font-medium text-foreground tabular-nums">
                {cacheStatus ? `${cacheStatus.security_count} 只` : "—"}
              </dd>
            </div>
            <div className="flex flex-col gap-0.5 px-3 py-2">
              <dt className="text-2xs text-faint">已缓存交易日</dt>
              <dd className="font-mono text-xs font-medium text-foreground tabular-nums">
                {cacheStatus ? `${cacheStatus.day_count} 天` : "—"}
              </dd>
            </div>
            <div className="flex flex-col gap-0.5 px-3 py-2">
              <dt className="text-2xs text-faint">交易日范围</dt>
              <dd className="font-mono text-xs font-medium text-foreground tabular-nums">
                {cacheStatus?.min_trading_date && cacheStatus.max_trading_date
                  ? `${cacheStatus.min_trading_date} ~ ${cacheStatus.max_trading_date}`
                  : "—"}
              </dd>
            </div>
          </dl>
        )}

        <p className="text-2xs text-muted-foreground">
          日常业务备份创建、校验与恢复自动排除本地历史行情缓存库（
          <span className="font-mono">market_history_cache.sqlite3</span>
          ）及其 WAL 伴随文件，不计入备份体积；清理缓存或隔离恢复后，工作台会在后续回测时自动按需重建。
        </p>

        <ErrorBanner error={clearHistoryCache.error} />
        {historyCacheQuery.error && (
          <Banner
            tone="warn"
            variant="inline"
            role="alert"
            action={
              <Button size="sm" variant="secondary" onClick={() => void historyCacheQuery.refetch()}>
                <RefreshCw />
                重试读取
              </Button>
            }
          >
            {historyCacheQuery.error.problem.message}
          </Banner>
        )}
      </div>

      <ConfirmDialog
        open={clearCacheOpen}
        onOpenChange={setClearCacheOpen}
        tone="danger"
        title="清理本地历史行情缓存"
        description="将清空本地历史行情缓存库中全部已收盘历史分时、日线、除权除息、分笔成交与逐日事件缓存，并回收磁盘空间。不影响正式交易账本与历史备份，后续回测时将自动按需重新拉取。"
        details={
          cacheStatus ? (
            <div className="flex flex-wrap items-center justify-between gap-2 font-mono tabular-nums">
              <span>当前占用 {formatBytes(cacheStatus.size_bytes)}</span>
              <span>
                {cacheStatus.security_count} 只证券 · {cacheStatus.day_count} 个交易日
              </span>
            </div>
          ) : undefined
        }
        confirmLabel="确认清理"
        pending={clearHistoryCache.pending}
        onConfirm={handleClearHistoryCache}
      />
    </Card>
    </div>
  );
}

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
            工作台将备份写入指定的空目录，当前工作台数据保持不变。
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-1.5 rounded-lg border bg-inset px-3.5 py-2.5 text-2xs">
          <div className="flex items-center justify-between gap-2">
            <span className="text-faint">源备份编号</span>
            <CopyableId value={backup.backup_id} prefix="BK-" label="备份编号" />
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
            placeholder="目标空目录，如 D:\恢复\2026-12-05"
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
            disabled={!trimmed}
            pending={restore.pending}
            pendingText="恢复中…"
          >
            {!restore.pending && <FolderOutput />}
            开始隔离恢复
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
