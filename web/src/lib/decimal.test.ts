// @vitest-environment node
import { describe, expect, it } from "vitest";

import {
  avgFillPrice,
  compareDecimal,
  estimateFee,
  formatRateHint,
  isLargeCashSyncDelta,
  isNonZeroDecimal,
  isPositiveDecimal,
  subtractDecimal,
  sumDecimal,
} from "./decimal";

describe("decimal exact math", () => {
  it("sums and subtracts decimals without floating-point drift", () => {
    expect(sumDecimal(["0.1", "0.2", "100"])).toBe("100.30");
    expect(sumDecimal(["12.345", "-2.345"])).toBe("10.000");
    expect(subtractDecimal("5000.00", "1234.56")).toBe("3765.44");
    expect(compareDecimal("100.00", "99.999")).toBe(1);
    expect(compareDecimal("-0.01", "0")).toBe(-1);
  });

  it("checks sign, zero, and large sync delta threshold", () => {
    expect(isPositiveDecimal("0.01")).toBe(true);
    expect(isPositiveDecimal("0.00")).toBe(false);
    expect(isPositiveDecimal("-5.00")).toBe(false);
    expect(isNonZeroDecimal("-0.01")).toBe(true);
    expect(isNonZeroDecimal("0.00")).toBe(false);
    expect(isLargeCashSyncDelta("-100.00")).toBe(true);
    expect(isLargeCashSyncDelta("99.99")).toBe(false);
  });

  it("computes average fill price and A-share fee estimates accurately", () => {
    expect(avgFillPrice("1025.00", 100)).toBe("10.25");
    expect(avgFillPrice("1000.00", 300)).toBe("3.333");
    expect(avgFillPrice("1230.00", 1000, { market: "SH", code: "510300" })).toBe("1.230");
    expect(avgFillPrice("1234.50", 1000, { market: "SZ", code: "159915" })).toBe("1.235");
    expect(avgFillPrice("1000.00", 300, { market: "SH", code: "588000" })).toBe("3.333");
    expect(avgFillPrice("1025.00", 100, { market: "SZ", code: "000001" })).toBe("10.25");
    expect(avgFillPrice("1000.00", 300, { market: "SZ", code: "000001" })).toBe("3.33");
    expect(formatRateHint("0.00025")).toBe("约 万分之 2.5（0.025%）");
    expect(formatRateHint("0.0005")).toBe("约 万分之 5（0.05%）");
    expect(formatRateHint("0")).toBe("免收（0%）");

    const est = estimateFee(10_000, {
      commission_rate: "0.00025",
      minimum_commission: "5.00",
      transfer_fee_rate: "0.00001",
      stamp_tax_rate: "0.0005",
    });
    expect(est).toEqual({
      buyCommission: "5.00",
      buyMinApplied: true,
      transferFee: "0.10",
      stampTax: "5.00",
      buyTotal: "5.10",
      sellTotal: "10.10",
    });
  });
});
