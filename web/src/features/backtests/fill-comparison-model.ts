import type { BacktestComparisonResponse } from "@/shared/api/resources";

export type CommonPeriod = NonNullable<BacktestComparisonResponse["common_period"]>;
export type FillComparisonItem = CommonPeriod["fill_comparisons"][number];
export type FillSideFilter = "buy" | "sell" | "all";
export type FillDiffScope = "presence" | "any";
export type FillDiffCategory = "presence" | "value" | "split" | "identical";

export interface DailyFillGroup {
  readonly key: string;
  readonly tradingDate: string;
  readonly unitId: string | null;
  readonly allItems: readonly FillComparisonItem[];
  readonly visibleItems: readonly FillComparisonItem[];
  readonly hiddenCount: number;
  readonly presenceDiffCount: number;
  readonly valueDiffCount: number;
  readonly splitOnlyCount: number;
  readonly identicalCount: number;
  readonly itemsByReport: Readonly<Record<string, readonly FillComparisonItem[]>>;
}

export interface DailyFillComparisonResult {
  readonly totalItemsInSide: number;
  readonly matchedItemsBeforeDiffFilter: number;
  readonly totalDays: number;
  readonly presenceDiffDays: number;
  readonly presenceDiffItems: number;
  readonly valueOrSplitDiffItems: number;
  readonly groups: readonly DailyFillGroup[];
}

const CATEGORY_RANK: Record<FillDiffCategory, number> = {
  presence: 0,
  value: 1,
  split: 2,
  identical: 3,
};

export function classifyFillComparison(item: FillComparisonItem): FillDiffCategory {
  if (item.differences.includes("presence")) return "presence";
  if (item.split_only) return "split";
  if (item.differences.length > 0) return "value";
  return "identical";
}

export function matchesFillDiffScope(item: FillComparisonItem, scope: FillDiffScope): boolean {
  return scope === "presence" ? item.differences.includes("presence") : item.differences.length > 0;
}

export function presentTargetCount(item: FillComparisonItem, reportIds: readonly string[]): number {
  let count = 0;
  for (const rid of reportIds) {
    if (item.values[rid] != null) count += 1;
  }
  return count;
}

function matchesQuery(item: FillComparisonItem, normalizedQuery: string): boolean {
  if (!normalizedQuery) return true;
  const { market, code, name } = item.security;
  const candidates = [code, `${market}${code}`, `${market}.${code}`, name ?? ""];
  return candidates.some((part) => part.toLowerCase().includes(normalizedQuery));
}

function compareGroupItems(a: FillComparisonItem, b: FillComparisonItem): number {
  const rankDiff = CATEGORY_RANK[classifyFillComparison(a)] - CATEGORY_RANK[classifyFillComparison(b)];
  if (rankDiff !== 0) return rankDiff;
  if (a.side !== b.side) return a.side === "buy" ? -1 : 1;
  if (a.security.market !== b.security.market) return a.security.market.localeCompare(b.security.market);
  return a.security.code.localeCompare(b.security.code);
}

export function buildDailyFillComparison(
  items: readonly FillComparisonItem[],
  reportIds: readonly string[],
  options: {
    side: FillSideFilter;
    onlyDiffs: boolean;
    diffScope: FillDiffScope;
    query: string;
  },
): DailyFillComparisonResult {
  const sideItems = options.side === "all" ? items : items.filter((item) => item.side === options.side);
  const normalizedQuery = options.query.trim().toLowerCase();
  const matched = normalizedQuery
    ? sideItems.filter((item) => matchesQuery(item, normalizedQuery))
    : sideItems;

  const buckets = new Map<string, { tradingDate: string; unitId: string | null; items: FillComparisonItem[] }>();
  for (const item of matched) {
    const unitId = item.unit_id ?? null;
    const key = `${item.trading_date}::${unitId ?? ""}`;
    let bucket = buckets.get(key);
    if (!bucket) {
      bucket = { tradingDate: item.trading_date, unitId, items: [] };
      buckets.set(key, bucket);
    }
    bucket.items.push(item);
  }

  const orderedBuckets = [...buckets.entries()].sort(([, a], [, b]) => {
    const dateDiff = a.tradingDate.localeCompare(b.tradingDate);
    if (dateDiff !== 0) return dateDiff;
    return (a.unitId ?? "").localeCompare(b.unitId ?? "");
  });

  let presenceDiffDays = 0;
  let presenceDiffItems = 0;
  let valueOrSplitDiffItems = 0;
  const groups: DailyFillGroup[] = [];

  for (const [key, bucket] of orderedBuckets) {
    const allItems = [...bucket.items].sort(compareGroupItems);
    let presenceDiffCount = 0;
    let valueDiffCount = 0;
    let splitOnlyCount = 0;
    let identicalCount = 0;
    for (const item of allItems) {
      const category = classifyFillComparison(item);
      if (category === "presence") presenceDiffCount += 1;
      else if (category === "value") valueDiffCount += 1;
      else if (category === "split") splitOnlyCount += 1;
      else identicalCount += 1;
    }

    if (presenceDiffCount > 0) presenceDiffDays += 1;
    presenceDiffItems += presenceDiffCount;
    valueOrSplitDiffItems += valueDiffCount + splitOnlyCount;

    const visibleItems = options.onlyDiffs
      ? allItems.filter((item) => matchesFillDiffScope(item, options.diffScope))
      : allItems;
    if (options.onlyDiffs && visibleItems.length === 0) continue;

    const itemsByReport: Record<string, FillComparisonItem[]> = {};
    for (const rid of reportIds) {
      itemsByReport[rid] = visibleItems.filter((item) => item.values[rid] != null);
    }

    groups.push({
      key,
      tradingDate: bucket.tradingDate,
      unitId: bucket.unitId,
      allItems,
      visibleItems,
      hiddenCount: allItems.length - visibleItems.length,
      presenceDiffCount,
      valueDiffCount,
      splitOnlyCount,
      identicalCount,
      itemsByReport,
    });
  }

  return {
    totalItemsInSide: sideItems.length,
    matchedItemsBeforeDiffFilter: matched.length,
    totalDays: orderedBuckets.length,
    presenceDiffDays,
    presenceDiffItems,
    valueOrSplitDiffItems,
    groups,
  };
}
