// @vitest-environment node
import { UNKNOWN, beijingTime, decimal, secondsLeft, yuan } from "./format";

describe("展示格式", () => {
  it("十进制字符串分组且只补零不取整", () => {
    expect(yuan("52310")).toBe("52,310.00");
    expect(yuan("1688.5")).toBe("1,688.50");
    expect(decimal("0.00125", 2)).toBe("0.00125");
    expect(yuan("-12086.4")).toBe("-12,086.40");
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
});
