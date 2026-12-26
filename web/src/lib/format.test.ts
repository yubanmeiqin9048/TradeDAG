// @vitest-environment node
import { UNKNOWN, beijingTime, decimal, formatPrice, pricePlaces, roundDecimal, secondsLeft, signedPercent, yuan } from "./format";

describe("展示格式", () => {
  it("金额固定到分，通用十进制分组保留精度", () => {
    expect(yuan("123.100")).toBe("123.10");
    expect(yuan("123.105")).toBe("123.11");
    expect(yuan("52310")).toBe("52,310.00");
    expect(yuan("1688.5")).toBe("1,688.50");
    expect(decimal("0.00125", 2)).toBe("0.00125");
    expect(yuan("-12086.4")).toBe("-12,086.40");
  });

  it("券商百分比按精确十进制四舍五入保留两位并规范符号", () => {
    expect(roundDecimal("2.270829854733678410419101700", 2)).toBe("2.27");
    expect(roundDecimal("0.755269980836433322060647100", 2)).toBe("0.76");
    expect(roundDecimal("9.995", 2)).toBe("10.00");
    expect(roundDecimal("-0.004", 2)).toBe("0.00");
    expect(roundDecimal("-0.005", 2)).toBe("-0.01");

    expect(signedPercent("2.270829854733678410419101700")).toBe("+2.27%");
    expect(signedPercent("0.671140939597315436241610700")).toBe("+0.67%");
    expect(signedPercent("0.755269980836433322060647100")).toBe("+0.76%");
    expect(signedPercent("-5.00")).toBe("-5.00%");
    expect(signedPercent("0.00")).toBe("0.00%");
    expect(signedPercent("-0.004")).toBe("0.00%");
    expect(signedPercent("0.004")).toBe("0.00%");
    expect(signedPercent("0.005")).toBe("+0.01%");
    expect(signedPercent(null)).toBe(UNKNOWN);
  });

  it("缺值显示未知而不是零", () => {
    expect(yuan(null)).toBe(UNKNOWN);
    expect(beijingTime(undefined)).toBe(UNKNOWN);
  });

  it("按北京时间显示时刻", () => {
    expect(beijingTime("2026-11-24T01:25:42Z")).toBe("09:25:42");
  });

  it("剩余秒数过期后为零", () => {
    const now = Date.parse("2026-11-24T01:25:42Z");
    expect(secondsLeft("2026-11-24T01:26:30Z", now)).toBe(48);
    expect(secondsLeft("2026-11-24T01:25:00Z", now)).toBe(0);
  });

  it("按证券品种固定格式化价格：场内 ETF 固定三位小数，普通股固定两位小数", () => {
    const shEtf = { market: "SH", code: "510300" };
    const starEtf = { market: "SH", code: "588000" };
    const szEtf159 = { market: "SZ", code: "159915" };
    const szEtf158 = { market: "SZ", code: "158000" };
    const stock = { market: "SZ", code: "000001" };
    const starStock = { market: "SH", code: "688001" };

    expect(pricePlaces(shEtf)).toBe(3);
    expect(pricePlaces(starEtf)).toBe(3);
    expect(pricePlaces(szEtf159)).toBe(3);
    expect(pricePlaces(szEtf158)).toBe(3);
    expect(pricePlaces(stock)).toBe(2);
    expect(pricePlaces(starStock)).toBe(2);
    expect(pricePlaces(undefined)).toBe(2);

    expect(formatPrice("1.23", shEtf)).toBe("1.230");
    expect(formatPrice("1.2300", shEtf)).toBe("1.230");
    expect(formatPrice("1.2345", starEtf)).toBe("1.235");
    expect(formatPrice("1", szEtf159)).toBe("1.000");
    expect(formatPrice("0.985", szEtf158)).toBe("0.985");

    expect(formatPrice("12.3", stock)).toBe("12.30");
    expect(formatPrice("12.300", stock)).toBe("12.30");
    expect(formatPrice("12.345", starStock)).toBe("12.35");
    expect(formatPrice("1234.5", stock)).toBe("1,234.50");
    expect(formatPrice("12.300")).toBe("12.30");
    expect(formatPrice(null, shEtf)).toBe(UNKNOWN);
    expect(formatPrice(undefined, stock)).toBe(UNKNOWN);
  });
});
