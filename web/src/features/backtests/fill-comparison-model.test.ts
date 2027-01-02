// @vitest-environment node
import { describe, expect, it } from "vitest";

import {
  buildDailyFillComparison,
  classifyFillComparison,
  type FillComparisonItem,
} from "./fill-comparison-model";

const AGG_A = {
  shares: 600,
  amount: "13446.00",
  weighted_price: "22.410000",
  fees: "5.13",
  order_count: 1,
  fill_count: 1,
};

const AGG_B = {
  shares: 5200,
  amount: "13520.00",
  weighted_price: "2.600000",
  fees: "5.14",
  order_count: 1,
  fill_count: 1,
};

const AGG_B_SMALLER = {
  shares: 4800,
  amount: "12480.00",
  weighted_price: "2.600000",
  fees: "5.12",
  order_count: 1,
  fill_count: 1,
};

const ITEMS: FillComparisonItem[] = [
  {
    trading_date: "2026-10-09",
    unit_id: null,
    security: { market: "SH", code: "600028", name: "中国石化" },
    side: "buy",
    values: { u1: AGG_A, u2: AGG_A },
    differences: [],
    split_only: false,
  },
  {
    trading_date: "2026-10-09",
    unit_id: null,
    security: { market: "SH", code: "601872", name: "招商轮船" },
    side: "buy",
    values: { u1: null, u2: AGG_A },
    differences: ["presence"],
    split_only: false,
  },
  {
    trading_date: "2026-10-12",
    unit_id: null,
    security: { market: "SH", code: "601929", name: "吉视传媒" },
    side: "buy",
    values: { u1: AGG_B, u2: AGG_B_SMALLER },
    differences: ["shares", "amount", "fees"],
    split_only: false,
  },
  {
    trading_date: "2026-10-12",
    unit_id: null,
    security: { market: "SH", code: "601872", name: "招商轮船" },
    side: "sell",
    values: { u1: null, u2: AGG_A },
    differences: ["presence"],
    split_only: false,
  },
];

describe("buildDailyFillComparison", () => {
  it("默认按买入聚合每日对照，并在日内优先展示标的差异股票", () => {
    const result = buildDailyFillComparison(ITEMS, ["u1", "u2"], {
      side: "buy",
      onlyDiffs: false,
      diffScope: "presence",
      query: "",
    });
    expect(result.totalDays).toBe(2);
    expect(result.presenceDiffDays).toBe(1);
    expect(result.presenceDiffItems).toBe(1);
    expect(result.valueOrSplitDiffItems).toBe(1);
    expect(result.groups.map((g) => g.tradingDate)).toEqual(["2026-10-09", "2026-10-12"]);

    const oct09 = result.groups[0]!;
    expect(oct09.presenceDiffCount).toBe(1);
    expect(oct09.identicalCount).toBe(1);
    expect(oct09.itemsByReport.u1?.map((item) => item.security.code)).toEqual(["600028"]);
    expect(oct09.itemsByReport.u2?.map((item) => item.security.code)).toEqual(["601872", "600028"]);

    const oct12 = result.groups[1]!;
    expect(oct12.presenceDiffCount).toBe(0);
    expect(oct12.valueDiffCount).toBe(1);
    expect(oct12.visibleItems.map((item) => item.side)).toEqual(["buy"]);
  });

  it("开启仅差异且按标的差异过滤时排除同股量价差异，并记录隐藏同标的项数", () => {
    const presenceOnly = buildDailyFillComparison(ITEMS, ["u1", "u2"], {
      side: "buy",
      onlyDiffs: true,
      diffScope: "presence",
      query: "",
    });
    expect(presenceOnly.groups.map((g) => g.tradingDate)).toEqual(["2026-10-09"]);
    expect(presenceOnly.groups[0]!.visibleItems.map((item) => item.security.code)).toEqual(["601872"]);
    expect(presenceOnly.groups[0]!.hiddenCount).toBe(1);
    expect(presenceOnly.groups[0]!.itemsByReport.u1).toEqual([]);
    expect(presenceOnly.groups[0]!.itemsByReport.u2?.map((item) => item.security.code)).toEqual(["601872"]);

    const withQtyPrice = buildDailyFillComparison(ITEMS, ["u1", "u2"], {
      side: "buy",
      onlyDiffs: true,
      diffScope: "any",
      query: "",
    });
    expect(withQtyPrice.groups.map((g) => g.tradingDate)).toEqual(["2026-10-09", "2026-10-12"]);
    expect(withQtyPrice.groups[1]!.visibleItems.map((item) => item.security.code)).toEqual(["601929"]);
  });

  it("支持按方向与证券代码或简称筛选并准确归类差异类型", () => {
    expect(classifyFillComparison(ITEMS[0]!)).toBe("identical");
    expect(classifyFillComparison(ITEMS[1]!)).toBe("presence");
    expect(classifyFillComparison(ITEMS[2]!)).toBe("value");

    const sellOnly = buildDailyFillComparison(ITEMS, ["u1", "u2"], {
      side: "sell",
      onlyDiffs: false,
      diffScope: "presence",
      query: "",
    });
    expect(sellOnly.groups).toHaveLength(1);
    expect(sellOnly.groups[0]!.tradingDate).toBe("2026-10-12");

    const searched = buildDailyFillComparison(ITEMS, ["u1", "u2"], {
      side: "all",
      onlyDiffs: false,
      diffScope: "presence",
      query: "招商",
    });
    expect(searched.groups.map((g) => g.tradingDate)).toEqual(["2026-10-09", "2026-10-12"]);
    expect(searched.groups[1]!.visibleItems.map((item) => item.side)).toEqual(["sell"]);
  });
});
