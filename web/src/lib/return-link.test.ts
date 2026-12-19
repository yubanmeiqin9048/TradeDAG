import { describe, expect, it } from "vitest";

import { parseRoute } from "@/hooks/use-route";

import { fromLabel, parseFrom, withFrom } from "./return-link";

describe("return-link", () => {
  it("round-trips an origin through the query string", () => {
    const href = withFrom("#/execution/orders/o1", "#/pending/plans/p1?filter=pending");
    const parsed = parseRoute(href);
    expect(parsed.route).toBe("execution");
    expect(parsed.orderId).toBe("o1");
    expect(parsed.from).toBe("#/pending/plans/p1?filter=pending");
  });

  it("appends with & when the target already has a query", () => {
    expect(withFrom("#/fills?unit_id=u1", "#/pending")).toBe("#/fills?unit_id=u1&from=%23%2Fpending");
  });

  it("never nests an origin that already carries from", () => {
    const href = withFrom("#/workflows/w1", "#/execution/orders/o1?from=%23%2Fpending");
    expect(decodeURIComponent(href.split("from=")[1] ?? "")).toBe("#/execution/orders/o1");
    expect(parseFrom("#/execution?from=x")).toBeUndefined();
  });

  it("rejects unknown or external origins", () => {
    expect(parseFrom(null)).toBeUndefined();
    expect(parseFrom("https://example.com")).toBeUndefined();
    expect(parseFrom("#/unknown/x")).toBeUndefined();
    expect(parseFrom("#/pending")).toBe("#/pending");
  });

  it("labels the origin by workspace and item", () => {
    expect(fromLabel("#/pending")).toBe("盘中执行");
    expect(fromLabel("#/overview")).toBe("总览");
    expect(fromLabel("#/pending/plans/abcdef123456")).toMatch(/^盘中执行 · P-/);
    expect(fromLabel("#/execution/orders/abcdef123456")).toMatch(/^委托与成交 · O-/);
  });
});
