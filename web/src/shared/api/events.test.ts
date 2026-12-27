// @vitest-environment node
import { getChangeTopics } from "@/shared/lib/field-catalog";
import { EVENTS_PATH, parseChangeTopics } from "./events";

describe("变更事件合同", () => {
  it("事件流与工作台接口共用 /api/workbench 前缀", () => {
    expect(EVENTS_PATH).toBe("/api/workbench/events");
  });

  it("只接受合同主题，去重并保持出现顺序", () => {
    expect(parseChangeTopics('["plans","orders","plans","account","status","unknown"]')).toEqual([
      "plans",
      "orders",
      "account",
      "status",
    ]);
    expect([...getChangeTopics()]).toEqual([
      "plans",
      "orders",
      "runs",
      "account",
      "workflows",
      "formulas",
      "watchlists",
      "status",
      "backtests",
    ]);
  });

  it("非法正文和非数组正文按无变更处理", () => {
    expect(parseChangeTopics("not json")).toEqual([]);
    expect(parseChangeTopics('"plans"')).toEqual([]);
    expect(parseChangeTopics('{"topics":["plans"]}')).toEqual([]);
    expect(parseChangeTopics("null")).toEqual([]);
  });
});
