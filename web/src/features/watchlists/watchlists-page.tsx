import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, Bookmark, Pencil, Plus, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { queryKeys, strategiesQueryOptions, watchlistsQueryOptions } from "@/shared/api/queries";
import {
  api,
  type Watchlist,
  type WatchlistLifetime,
  type WatchlistMember,
} from "@/shared/api/resources";
import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Badge } from "@/shared/ui/badge";
import { Banner, ErrorBanner } from "@/shared/ui/banner";
import { Button } from "@/shared/ui/button";
import { Card, CardHeader } from "@/shared/ui/card";
import { Checkbox } from "@/shared/ui/checkbox";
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
import { PaginationBar, paginateItems, usePagination } from "@/shared/ui/pagination";
import { RefreshButton } from "@/shared/ui/refresh-button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/shared/ui/select";
import { Skeleton } from "@/shared/ui/skeleton";
import {
  DataTable,
  DataTableBody,
  DataTableHead,
  DataTableHeader,
  DataTableRow,
  SortableHead,
  compareNullable,
  nextSortState,
  type SortOrder,
} from "@/shared/ui/table";
import { toast } from "@/shared/ui/toast";
import { SecurityLabel } from "@/shared/components/security-label";
import { useAction } from "@/shared/hooks/use-command";
import { useMediaQuery } from "@/shared/hooks/use-media-query";
import { compareDecimal } from "@/shared/lib/decimal";
import { beijingDateTime, formatPrice } from "@/shared/lib/format";
import { marketForCode } from "@/features/workflow-editor/lib/graph";
import { WATCHLIST_LIFETIME_LABEL } from "@/shared/lib/labels";
import { refetchAll, workbenchQueryOptions } from "@/shared/lib/query";
import { formatSourceIdLabel } from "@/shared/lib/source-catalog";
import { cn } from "@/shared/lib/utils";

type WatchlistSortKey = "security" | "entered_at" | "entry_price" | "rank";

function parseTimestamp(value: string | null | undefined): number | null {
  if (!value) return null;
  const ms = Date.parse(value);
  return Number.isFinite(ms) ? ms : null;
}

function parseSecurityTokens(raw: string): { securities: { market: "SH" | "SZ"; code: string }[]; error?: string } {
  const tokens = raw
    .split(/[\s,，;；]+/)
    .map((t) => t.trim().toUpperCase())
    .filter(Boolean);
  if (!tokens.length) {
    return { securities: [], error: "请输入至少一个 6 位沪深普通 A 股或场内 ETF 代码" };
  }
  const seen = new Set<string>();
  const out: { market: "SH" | "SZ"; code: string }[] = [];
  for (const token of tokens) {
    const match = token.match(/^(?:(SH|SZ)\.)?(\d{6})$/);
    if (!match) {
      return { securities: [], error: `无法识别证券代码「${token}」，请使用 6 位代码或 SH.600519 / SH.510300 格式` };
    }
    const code = match[2]!;
    const expected = marketForCode(code);
    if (!expected || (match[1] && match[1] !== expected)) {
      return { securities: [], error: `证券「${token}」不是受支持的沪深普通 A 股或场内 ETF` };
    }
    const key = `${expected}.${code}`;
    if (!seen.has(key)) {
      seen.add(key);
      out.push({ market: expected, code });
    }
  }
  return { securities: out };
}

export function WatchlistsPage() {
  const compact = useMediaQuery("(max-width: 899px)");
  const list = useQuery(watchlistsQueryOptions());
  const strategies = useQuery(strategiesQueryOptions());
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [newName, setNewName] = useState("");
  const [newLifetime, setNewLifetime] = useState<WatchlistLifetime>("trading_day");
  const [renameTarget, setRenameTarget] = useState<Watchlist | null>(null);
  const [renameText, setRenameText] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<Watchlist | null>(null);
  const [addTarget, setAddTarget] = useState<Watchlist | null>(null);
  const [addInput, setAddInput] = useState("");
  const [updateExisting, setUpdateExisting] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);

  const items = list.data ?? [];
  useEffect(() => {
    if (!items.length) {
      setSelectedId(null);
      return;
    }
    if (!selectedId || !items.some((w) => w.watchlist_id === selectedId)) {
      setSelectedId(items[0]!.watchlist_id);
    }
  }, [items, selectedId]);

  const detail = useQuery(
    workbenchQueryOptions({
      queryKey: queryKeys.watchlists.detail(selectedId ?? ""),
      queryFn: (s) => api.watchlist(selectedId!, s),
      enabled: Boolean(selectedId),
      topics: ["watchlists"],
    }),
  );

  const createAct = useAction(api.createWatchlist);
  const renameAct = useAction(api.updateWatchlist);
  const deleteAct = useAction(api.deleteWatchlist);
  const addMembersAct = useAction(api.addWatchlistMembers);
  const removeMembersAct = useAction(api.removeWatchlistMembers);

  const handleCreate = async () => {
    const trimmed = newName.trim();
    if (!trimmed) return;
    const created = await createAct.run({ name: trimmed, lifetime: newLifetime });
    if (created) {
      toast.success("已创建股票池", created.name);
      setCreateOpen(false);
      setNewName("");
      setSelectedId(created.watchlist_id);
      void list.refetch();
    }
  };

  const handleRename = async () => {
    if (!renameTarget) return;
    const trimmed = renameText.trim();
    if (!trimmed) return;
    const updated = await renameAct.run(renameTarget.watchlist_id, { name: trimmed });
    if (updated) {
      toast.success("已重命名股票池", updated.name);
      setRenameTarget(null);
      void list.refetch();
      if (selectedId) void detail.refetch();
    }
  };

  const handleDelete = async () => {
    if (!deleteTarget) return;
    const ok = await deleteAct.run(deleteTarget.watchlist_id);
    if (ok !== undefined) {
      toast.success("已删除股票池", deleteTarget.name);
      setDeleteTarget(null);
      void list.refetch();
    }
  };

  const openAddDialog = (target: Watchlist) => {
    setAddTarget(target);
    setAddInput("");
    setUpdateExisting(false);
    setAddError(null);
    addMembersAct.reset();
  };

  const closeAddDialog = () => {
    setAddTarget(null);
    setAddInput("");
    setUpdateExisting(false);
    setAddError(null);
    addMembersAct.reset();
  };

  const handleManualAdd = async () => {
    if (!addTarget) return;
    const parsed = parseSecurityTokens(addInput);
    if (parsed.error) {
      setAddError(parsed.error);
      return;
    }
    setAddError(null);
    const res = await addMembersAct.run(addTarget.watchlist_id, {
      securities: parsed.securities,
      update_existing: updateExisting,
    });
    if (res) {
      const { joined, updated, unchanged } = res.diff;
      toast.success(
        "股票池已更新",
        `加入 ${joined.length} · 更新 ${updated.length} · 保留 ${unchanged.length}`,
      );
      closeAddDialog();
      void list.refetch();
      void detail.refetch();
    }
  };

  const handleRemoveMember = async (member: WatchlistMember) => {
    if (!selectedId) return;
    const res = await removeMembersAct.run(selectedId, {
      securities: [{ market: member.security.market, code: member.security.code }],
    });
    if (res) {
      toast.success("已移出股票池", member.security.name ?? member.security.code);
      void list.refetch();
      void detail.refetch();
    }
  };

  const active = detail.data;
  const [memberSort, setMemberSort] = useState<{ sort: WatchlistSortKey; order: SortOrder }>({
    sort: "security",
    order: "asc",
  });
  const membersPaging = usePagination({
    initialPageSize: 50,
    scopeKey: `${active?.watchlist_id ?? ""}:${memberSort.sort}:${memberSort.order}`,
  });
  const sortedMembers = useMemo(() => {
    const raw = active?.members ?? [];
    if (!raw.length) return raw;
    const compareSecurity = (a: WatchlistMember, b: WatchlistMember) =>
      `${a.security.market}.${a.security.code}`.localeCompare(`${b.security.market}.${b.security.code}`);
    return [...raw].sort((a, b) => {
      let cmp = 0;
      switch (memberSort.sort) {
        case "security":
          cmp = compareNullable(
            `${a.security.market}.${a.security.code}`,
            `${b.security.market}.${b.security.code}`,
            (x, y) => x.localeCompare(y),
            memberSort.order,
          );
          break;
        case "entered_at":
          cmp = compareNullable(
            parseTimestamp(a.entered_at),
            parseTimestamp(b.entered_at),
            (x, y) => x - y,
            memberSort.order,
          );
          break;
        case "entry_price":
          cmp = compareNullable(
            a.entry_price != null && a.entry_price !== "" ? a.entry_price : null,
            b.entry_price != null && b.entry_price !== "" ? b.entry_price : null,
            compareDecimal,
            memberSort.order,
          );
          break;
        case "rank":
          cmp = compareNullable(
            a.entry_rank,
            b.entry_rank,
            (x, y) => x - y,
            memberSort.order,
          );
          break;
      }
      return cmp !== 0 ? cmp : compareSecurity(a, b);
    });
  }, [active?.members, memberSort]);
  const pagedMembers = paginateItems(sortedMembers, membersPaging.page, membersPaging.pageSize);
  const missingQuoteCount = active?.members.filter((m) => m.entry_price == null).length ?? 0;

  const watchlistSelectItems = useMemo(() => {
    const map: Record<string, string> = {};
    for (const w of items) {
      map[w.watchlist_id] = `${w.name}（${w.member_count} 只）`;
    }
    return map;
  }, [items]);

  const detailPane = (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-inset/40 p-3 sm:p-4 dark:bg-background">
      <Card className="flex min-h-0 flex-1 flex-col overflow-hidden">
        {!active ? (
          <div className="grid min-h-0 flex-1 place-items-center p-6">
            <EmptyState
              tone="mute"
              title={selectedId ? "正在读取股票池…" : items.length === 0 ? "尚无股票池" : "选择一个股票池"}
              description={
                items.length === 0
                  ? "新建长期有效或当日有效股票池，即可手工维护并供多个工作流读写"
                  : "查看当前有效成员的冻结入池快照，或手工添加、移除成员"
              }
            />
          </div>
        ) : (
          <>
            <CardHeader
              title={active.name}
              hint={
                active.lifetime === "trading_day"
                  ? `当日有效（北京时间 ${active.trading_date ?? "当日"}）· ${active.member_count} 只有效成员`
                  : `长期有效 · ${active.member_count} 只有效成员`
              }
              aside={
                <div className="flex flex-wrap items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => openAddDialog(active)}
                  >
                    <Plus className="size-3.5" />
                    添加成员
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setRenameTarget(active);
                      setRenameText(active.name);
                      renameAct.reset();
                    }}
                  >
                    <Pencil className="size-3.5" />
                    重命名
                  </Button>
                  <Button size="sm" variant="secondary" onClick={() => setDeleteTarget(active)}>
                    <Trash2 className="size-3.5" />
                    删除
                  </Button>
                </div>
              }
            />

            {missingQuoteCount > 0 && (
              <div className="flex-none border-b border-border-soft px-4 py-2.5">
                <Banner tone="warn" variant="inline">
                  <span>
                    <strong className="font-medium">有 {missingQuoteCount} 只成员入池时缺少有效报价：</strong>
                    缺报价股票仍保留在池中，其入池价格标为不可计算；下游可使用 COALESCE 或显式缺失回退处理
                  </span>
                </Banner>
              </div>
            )}

            {active.members.length === 0 ? (
              <div className="grid min-h-0 flex-1 place-items-center p-6">
                <EmptyState
                  tone="mute"
                  title="当前无有效成员"
                  description="可通过右上角「添加成员」手工加入股票，或在工作流中使用「写入股票池」节点自动维护"
                />
              </div>
            ) : (
              <>
                <DataTable containerClassName="min-h-0 flex-1 overflow-auto">
                  <DataTableHeader className="z-20">
                    <tr>
                      <SortableHead
                        active={memberSort.sort === "security"}
                        order={memberSort.order}
                        onSort={() => setMemberSort((prev) => nextSortState(prev, "security", "asc"))}
                        className="sticky left-0 z-20 bg-table-head px-3 first:pl-4 last:pr-4"
                      >
                        证券
                      </SortableHead>
                      <SortableHead
                        active={memberSort.sort === "entered_at"}
                        order={memberSort.order}
                        onSort={() => setMemberSort((prev) => nextSortState(prev, "entered_at", "desc"))}
                        className="px-3 first:pl-4 last:pr-4"
                      >
                        入池时间
                      </SortableHead>
                      <SortableHead
                        active={memberSort.sort === "entry_price"}
                        order={memberSort.order}
                        onSort={() => setMemberSort((prev) => nextSortState(prev, "entry_price", "desc"))}
                        className="px-3 first:pl-4 last:pr-4"
                      >
                        入池价格 / 行情时点
                      </SortableHead>
                      <SortableHead
                        active={memberSort.sort === "rank"}
                        order={memberSort.order}
                        onSort={() => setMemberSort((prev) => nextSortState(prev, "rank", "asc"))}
                        className="px-3 first:pl-4 last:pr-4"
                      >
                        来源 / 名次 / 评分
                      </SortableHead>
                      <DataTableHead className="px-3 first:pl-4 last:pr-4">
                        命名快照字段
                      </DataTableHead>
                      <DataTableHead numeric className="px-3 first:pl-4 last:pr-4">
                        操作
                      </DataTableHead>
                    </tr>
                  </DataTableHeader>
                  <DataTableBody>
                    {pagedMembers.map((m) => (
                      <DataTableRow key={`${m.security.market}.${m.security.code}`}>
                        <td className="sticky left-0 z-10 bg-card px-3 py-2 whitespace-nowrap transition-colors group-hover/row:bg-table-row-hover first:pl-4">
                          <SecurityLabel security={m.security} />
                        </td>
                        <td className="px-3 py-2 font-mono text-2xs whitespace-nowrap text-muted-foreground">
                          {beijingDateTime(m.entered_at)}
                        </td>
                        <td className="px-3 py-2 whitespace-nowrap">
                          {m.entry_price != null ? (
                            <div className="flex flex-col">
                              <span className="font-mono font-medium text-foreground">
                                {formatPrice(m.entry_price, m.security)}
                              </span>
                              {m.entry_quote_at && (
                                <span className="font-mono text-2xs text-muted-foreground">
                                  {beijingDateTime(m.entry_quote_at)}
                                </span>
                              )}
                            </div>
                          ) : (
                            <div className="flex items-center gap-1 text-warn-fg">
                              <AlertTriangle className="size-3.5 shrink-0" />
                              <span>{m.entry_price_problem?.message ?? "入池缺少有效报价（不可计算）"}</span>
                            </div>
                          )}
                        </td>
                        <td className="px-3 py-2 text-2xs text-muted-foreground">
                          <div className="flex flex-wrap items-center gap-1">
                            {m.source_ids.length > 0 && (
                              <Badge tone="mute">
                                {m.source_ids
                                  .map((id) => (strategies.data ? formatSourceIdLabel(id, strategies.data) : id))
                                  .join("、")}
                              </Badge>
                            )}
                            {m.entry_rank != null && <Badge tone="mute">名次 #{m.entry_rank}</Badge>}
                            {m.entry_score != null && (
                              <Badge tone="mute" className="font-mono">
                                评分 {m.entry_score}
                              </Badge>
                            )}
                            {!m.source_ids.length && m.entry_rank == null && m.entry_score == null && "手工添加"}
                          </div>
                        </td>
                        <td className="px-3 py-2 text-2xs">
                          {m.snapshot_fields.length > 0 ? (
                            <div className="flex flex-wrap gap-1">
                              {m.snapshot_fields.map((sf) => (
                                <Badge key={sf.name} tone={sf.problem ? "warn" : "mute"} className="font-mono">
                                  {sf.name}: {sf.value != null ? sf.value : (sf.problem?.message ?? "不可计算")}
                                </Badge>
                              ))}
                            </div>
                          ) : (
                            <span className="text-faint">—</span>
                          )}
                        </td>
                        <td className="px-3 py-2 text-right whitespace-nowrap last:pr-4">
                          <Button
                            size="sm"
                            variant="ghost"
                            aria-label={`移除 ${m.security.code}`}
                            onClick={() => void handleRemoveMember(m)}
                            disabled={removeMembersAct.pending}
                          >
                            <Trash2 className="size-3.5" />
                            移除
                          </Button>
                        </td>
                      </DataTableRow>
                    ))}
                  </DataTableBody>
                </DataTable>
                <PaginationBar
                  className="flex-none"
                  page={membersPaging.page}
                  pageSize={membersPaging.pageSize}
                  total={active.members.length}
                  itemCount={pagedMembers.length}
                  onPageChange={membersPaging.setPage}
                  onPageSizeChange={membersPaging.setPageSize}
                  pageSizeOptions={[20, 50, 100]}
                />
              </>
            )}
          </>
        )}
      </Card>
    </div>
  );

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden bg-background">
      {(list.error || deleteAct.error) && (
        <div className="flex-none space-y-2 border-b border-border-soft px-4 py-2.5">
          {list.error && <ErrorBanner error={list.error} />}
          {deleteAct.error && <ErrorBanner error={deleteAct.error} />}
        </div>
      )}

      {compact ? (
        <>
          <div className="flex flex-none items-center gap-2 border-b border-border-soft bg-background px-3 py-2">
            <div className="min-w-0 flex-1">
              <Select
                items={watchlistSelectItems}
                value={selectedId ?? ""}
                disabled={items.length === 0}
                onValueChange={(next) => {
                  if (next) setSelectedId(next);
                }}
              >
                <SelectTrigger size="sm" aria-label="切换股票池">
                  <SelectValue placeholder={items.length === 0 ? "尚无股票池" : "选择股票池"} />
                </SelectTrigger>
                <SelectContent>
                  {items.map((w) => (
                    <SelectItem key={w.watchlist_id} value={w.watchlist_id}>
                      {w.name}（{w.member_count} 只）
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <RefreshButton
              tip="刷新股票池"
              aria-label="刷新股票池"
              onRefresh={() => refetchAll(list, selectedId ? detail : undefined)}
              refreshing={list.isRefetching || detail.isRefetching}
            />
            <Button size="sm" variant="secondary" onClick={() => setCreateOpen(true)}>
              <Plus className="size-3.5" />
              新建股票池
            </Button>
          </div>
          {detailPane}
        </>
      ) : (
        <div className="grid min-h-0 flex-1 grid-cols-[268px_minmax(0,1fr)] overflow-hidden xl:grid-cols-[296px_minmax(0,1fr)]">
          <section className="flex h-full min-h-0 flex-col overflow-hidden border-r border-border-soft bg-background">
            <CardHeader
              title={
                <>
                  全部股票池
                  <CountBadge value={items.length} />
                </>
              }
              aside={
                <div className="flex items-center gap-1.5">
                  <RefreshButton
                    tip="刷新股票池"
                    aria-label="刷新股票池"
                    onRefresh={() => refetchAll(list, selectedId ? detail : undefined)}
                    refreshing={list.isRefetching || detail.isRefetching}
                  />
                  <Button size="sm" variant="secondary" onClick={() => setCreateOpen(true)}>
                    <Plus className="size-3.5" />
                    新建股票池
                  </Button>
                </div>
              }
            />
            <div className="min-h-0 flex-1 divide-y divide-border-soft overflow-y-auto">
              {!list.data && list.isPending ? (
                <div className="space-y-2 p-3">
                  <Skeleton className="h-10 w-full" />
                  <Skeleton className="h-10 w-full" />
                </div>
              ) : items.length === 0 ? (
                <div className="p-4">
                  <EmptyState
                    compact
                    tone="mute"
                    title="尚无股票池"
                    description="新建长期有效或当日有效股票池，即可手工维护并供多个工作流读写"
                  />
                </div>
              ) : (
                items.map((w) => {
                  const isSelected = w.watchlist_id === selectedId;
                  return (
                    <button
                      key={w.watchlist_id}
                      type="button"
                      aria-current={isSelected || undefined}
                      onClick={() => setSelectedId(w.watchlist_id)}
                      className={cn(
                        "flex w-full cursor-pointer items-center justify-between gap-2 px-3.5 py-2.5 text-left transition-colors hover:bg-overlay/[.025]",
                        isSelected && "bg-muted/85",
                      )}
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5">
                          <Bookmark className="size-3.5 shrink-0 text-muted-foreground" />
                          <span className="truncate text-xs font-medium text-foreground">{w.name}</span>
                        </div>
                        <div className="mt-1 flex items-center gap-1.5 text-2xs text-muted-foreground">
                          <Badge tone={w.lifetime === "trading_day" ? "warn" : "mute"}>
                            {WATCHLIST_LIFETIME_LABEL[w.lifetime]}
                          </Badge>
                          {w.trading_date && <span className="font-mono">{w.trading_date}</span>}
                        </div>
                      </div>
                      <Badge tone="mute" className="shrink-0 font-mono">
                        {w.member_count} 只
                      </Badge>
                    </button>
                  );
                })
              )}
            </div>
          </section>
          {detailPane}
        </div>
      )}

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>新建股票池</DialogTitle>
            <DialogDescription>创建独立命名的股票池，支持多个工作流跨轮次读写与手工维护</DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div className="space-y-1">
              <Label htmlFor="wl-name">股票池名称</Label>
              <Input
                id="wl-name"
                placeholder="例如：早盘观察池"
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
              />
            </div>
            <div className="space-y-1">
              <Label>有效周期</Label>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {(["trading_day", "permanent"] as const).map((lt) => (
                  <button
                    key={lt}
                    type="button"
                    onClick={() => setNewLifetime(lt)}
                    className={cn(
                      "cursor-pointer rounded-md border px-3 py-2 text-left text-xs transition-colors",
                      newLifetime === lt
                        ? "border-primary bg-inset font-medium text-foreground"
                        : "border-border-soft text-muted-foreground hover:bg-inset/50",
                    )}
                  >
                    <div>{WATCHLIST_LIFETIME_LABEL[lt]}</div>
                    <div className="mt-0.5 text-2xs text-faint">
                      {lt === "trading_day" ? "按北京时间自然日隔离" : "跨日持续保留"}
                    </div>
                  </button>
                ))}
              </div>
            </div>
            {createAct.error && <ErrorBanner error={createAct.error} />}
          </div>
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
              取消
            </Button>
            <Button
              type="button"
              variant="primary"
              onClick={() => void handleCreate()}
              disabled={!newName.trim() || createAct.pending}
            >
              创建
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(addTarget)} onOpenChange={(open) => !open && closeAddDialog()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>添加股票池成员</DialogTitle>
            <DialogDescription>
              向「{addTarget?.name ?? ""}」手工加入股票，并按当前可用报价冻结入池快照
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <div className="space-y-1">
              <Label htmlFor="wl-add-securities">股票代码</Label>
              <Input
                id="wl-add-securities"
                placeholder="输入 6 位代码（可用空格或逗号分隔，如 600519, 510300, 159915）"
                value={addInput}
                onChange={(e) => {
                  setAddInput(e.target.value);
                  setAddError(null);
                }}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !addMembersAct.pending) void handleManualAdd();
                }}
              />
            </div>
            <label className="inline-flex items-center gap-2 text-xs text-muted-foreground">
              <Checkbox
                checked={updateExisting}
                onCheckedChange={(v) => setUpdateExisting(Boolean(v))}
              />
              已存在成员时刷新其入池快照（默认保留首次入池快照）
            </label>
            {addError && <p className="text-xs text-fail-fg">{addError}</p>}
            {addMembersAct.error && <ErrorBanner error={addMembersAct.error} />}
          </div>
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={closeAddDialog}>
              取消
            </Button>
            <Button
              type="button"
              variant="primary"
              onClick={() => void handleManualAdd()}
              disabled={!addInput.trim() || addMembersAct.pending}
            >
              添加
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(renameTarget)} onOpenChange={(open) => !open && setRenameTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>重命名股票池</DialogTitle>
            <DialogDescription>修改展示名称不影响工作流中的稳定引用</DialogDescription>
          </DialogHeader>
          <div className="space-y-3 py-2">
            <Input
              aria-label="新股票池名称"
              value={renameText}
              onChange={(e) => setRenameText(e.target.value)}
            />
            {renameAct.error && <ErrorBanner error={renameAct.error} />}
          </div>
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setRenameTarget(null)}>
              取消
            </Button>
            <Button
              type="button"
              variant="primary"
              onClick={() => void handleRename()}
              disabled={!renameText.trim() || renameAct.pending}
            >
              保存
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(open) => !open && setDeleteTarget(null)}
        title={`删除股票池「${deleteTarget?.name ?? ""}」？`}
        description="删除后该股票池的成员快照将一并清除；若仍被活动工作流引用，系统将拒绝删除。"
        confirmLabel="确认删除"
        tone="danger"
        onConfirm={() => void handleDelete()}
      />
    </div>
  );
}
