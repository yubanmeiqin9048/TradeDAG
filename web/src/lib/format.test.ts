import { describe, expect, it } from "vitest";
import {
  formatDate,
  formatDateTime,
  formatMoney,
  formatNumber,
  formatRemaining,
  formatShares,
  sessionLabel,
  shortId,
  subjectText,
} from "./format";

describe("format", () => {
  it("按北京时间展示时间", () => {
    expect(formatDateTime("2026-11-22T09:37:55.785Z")).toBe("2026-11-22 17:37:55");
    expect(formatDate("2026-11-22T16:30:00Z")).toBe("2026-11-23");
    expect(formatDate("2026-11-22")).toBe("2026-11-22");
  });

  it("空值保持可辨认", () => {
    expect(formatNumber(null)).toBe("—");
    expect(formatDateTime(null)).toBe("—");
    expect(shortId("abcdefghijk", 4)).toBe("abcd…");
    expect(shortId("abc", 4)).toBe("abc");
  });

  it("金额、股数与剩余时间使用稳定口径", () => {
    expect(formatMoney("1234.5")).toContain("1,234.50");
    expect(formatShares(1200)).toBe("1,200 股");
    expect(formatRemaining(90)).toBe("剩 1 分 30 秒");
    expect(formatRemaining(0)).toMatch(/^已过期/);
    expect(formatRemaining(null)).toBe("—");
  });

  it("休市优先于盘中时段", () => {
    const tradingTime = new Date("2026-11-20T02:00:00Z");
    expect(sessionLabel(tradingTime, "closed")).toBe("休市");
    expect(sessionLabel(tradingTime, "open")).toBe("盘中");
    const lunch = new Date("2026-11-20T04:30:00Z");
    expect(sessionLabel(lunch, "open")).toBe("午间");
  });

  it("主体区分证券与持仓上下文", () => {
    expect(subjectText({ market: "SZ", code: "000001" })).toBe("000001 · 深");
    expect(
      subjectText({ unit_id: "unit-1", security: { market: "SH", code: "600000" } }),
    ).toBe("600000 · unit-1");
  });
});
