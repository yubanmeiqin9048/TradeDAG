import {
  factorDisplayName,
  markClass,
  orderStatusText,
  parseCondition,
  sortName,
  statusText,
  trackModel,
  trackPosition,
  trackValueText,
} from "./format";

describe("parseCondition", () => {
  it("解析最小值、最大值与区间条件", () => {
    expect(parseCondition("指标 ≥ 1.8 倍")).toEqual({ kind: "min", lower: 1.8, upper: 1.8, unit: "倍" });
    expect(parseCondition("指标 ≤ 8.0%")).toEqual({ kind: "max", lower: 8, upper: 8, unit: "%" });
    expect(parseCondition("20000 ≤ 指标 ≤ 120000 万元")).toEqual({
      kind: "range",
      lower: 20000,
      upper: 120000,
      unit: "万元",
    });
  });

  it("无法解析的条件返回 null", () => {
    expect(parseCondition("")).toBeNull();
    expect(parseCondition("无参考区间")).toBeNull();
  });
});

describe("trackModel", () => {
  it("把万元条件的成交额从元换算到万元", () => {
    const model = trackModel("380000000", "20000 ≤ 指标 ≤ 120000 万元");
    expect(model).not.toBeNull();
    expect(model?.value).toBe(38000);
    expect(model?.unit).toBe("万元");
    expect(trackValueText(model!, "380000000")).toBe("38,000 万元");
  });

  it("缺测时保留条件区间并标记为缺测", () => {
    const model = trackModel(null, "指标 ≥ 1.8 倍");
    expect(model?.missing).toBe(true);
    expect(trackValueText(model!, null)).toBe("缺测");
  });

  it("把指标标记限制在轨道内", () => {
    const model = trackModel("2.41", "指标 ≥ 1.8 倍");
    expect(model?.zoneStart).toBe(1.8);
    expect(trackPosition(2.41, model!)).toBeGreaterThan(50);
    expect(trackPosition(999, model!)).toBe(98);
  });
});

describe("展示文案", () => {
  it("区分筛选排序步骤与普通因子", () => {
    expect(factorDisplayName("opening_change", "开盘涨幅", "开盘涨幅排序")).toBe("开盘涨幅（排序）");
    expect(factorDisplayName("opening_change", "开盘涨幅", "opening_change")).toBe("开盘涨幅");
  });

  it("统一状态与排序名称", () => {
    expect(statusText("uncomputable")).toBe("不可计算");
    expect(orderStatusText("partially_filled")).toBe("部分成交");
    expect(sortName("open_rise_desc")).toBe("开盘涨幅降序");
    expect(markClass("uncomputable")).toBe("mark mark--miss");
  });
});
