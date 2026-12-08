// @vitest-environment node
import { describe, expect, it } from "vitest";

import { parseRoute } from "./use-route";

describe("parseRoute", () => {
  it("resolves pending and order deep links with URL decoding", () => {
    expect(parseRoute("#/pending/plans/plan%2F1")).toMatchObject({
      route: "pending",
      planId: "plan/1",
    });
    expect(parseRoute("#/execution/orders/ord-9")).toMatchObject({
      route: "execution",
      orderId: "ord-9",
    });
  });

  it("resolves workflow studio run and edit sub-routes", () => {
    expect(parseRoute("#/workflows/wf-1/edit")).toMatchObject({
      route: "workflows",
      workflowId: "wf-1",
      workflowEdit: true,
      runId: undefined,
    });
    expect(parseRoute("#/workflows/wf-1/runs/run-42")).toMatchObject({
      route: "workflows",
      workflowId: "wf-1",
      workflowEdit: false,
      runId: "run-42",
    });
  });

  it("resolves units tabs, plugins deep links, and legacy #/system alias", () => {
    expect(parseRoute("#/units/unassigned")).toMatchObject({ route: "units", unitsTab: "unassigned" });
    expect(parseRoute("#/units/fee-rule")).toMatchObject({ route: "units", unitsTab: "fee-rule" });
    expect(parseRoute("#/units/u-alpha")).toMatchObject({ route: "units", unitsTab: "units", unitId: "u-alpha" });
    expect(parseRoute("#/plugins/xiadan")).toMatchObject({
      route: "plugins",
      pluginsTab: "plugins",
      pluginId: "xiadan",
    });
    expect(parseRoute("#/plugins/backups")).toMatchObject({ route: "plugins", pluginsTab: "backups" });
    expect(parseRoute("#/system")).toMatchObject({ route: "plugins", pluginsTab: "backups" });
  });
});
