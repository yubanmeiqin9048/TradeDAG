// @vitest-environment node
import { describe, expect, it } from "vitest";

import { parseRoute } from "./use-route";

describe("parseRoute", () => {
  it("resolves canonical 4-workspace routes (desk / ledger / studio / system)", () => {
    expect(parseRoute("")).toMatchObject({ route: "desk", deskTab: "queue" });
    expect(parseRoute("#/desk/plans/plan%2F1")).toMatchObject({
      route: "desk",
      deskTab: "queue",
      planId: "plan/1",
    });
    expect(parseRoute("#/desk/orders/ord-9")).toMatchObject({
      route: "desk",
      deskTab: "orders",
      orderId: "ord-9",
    });
    expect(parseRoute("#/desk/runs/run-7")).toMatchObject({
      route: "desk",
      deskTab: "runs",
      runId: "run-7",
    });

    expect(parseRoute("#/ledger/units/u-alpha")).toMatchObject({
      route: "ledger",
      ledgerTab: "units",
      unitId: "u-alpha",
    });
    expect(parseRoute("#/ledger/orders/ord-9")).toMatchObject({
      route: "ledger",
      ledgerTab: "orders",
      orderId: "ord-9",
    });
    expect(parseRoute("#/ledger/unassigned")).toMatchObject({
      route: "ledger",
      ledgerTab: "unassigned",
    });

    expect(parseRoute("#/studio/workflows/wf-1/edit")).toMatchObject({
      route: "studio",
      studioTab: "workflows",
      workflowId: "wf-1",
      workflowEdit: true,
      runId: undefined,
    });
    expect(parseRoute("#/studio/workflows/wf-1/runs/run-42")).toMatchObject({
      route: "studio",
      studioTab: "workflows",
      workflowId: "wf-1",
      workflowEdit: false,
      runId: "run-42",
    });
    expect(parseRoute("#/studio/formulas/f%2F1")).toMatchObject({
      route: "studio",
      studioTab: "formulas",
      formulaId: "f/1",
    });

    expect(parseRoute("#/settings/plugins/xiadan")).toMatchObject({
      route: "settings",
      systemTab: "plugins",
      pluginId: "xiadan",
    });
    expect(parseRoute("#/settings/fee-rule")).toMatchObject({
      route: "settings",
      systemTab: "fee-rule",
    });
    expect(parseRoute("#/settings/backups")).toMatchObject({
      route: "settings",
      systemTab: "backups",
    });
  });

  it("transparently maps legacy capability-oriented deep links to user-scenario workspaces", () => {
    expect(parseRoute("#/pending/plans/plan%2F1")).toMatchObject({
      route: "desk",
      deskTab: "queue",
      planId: "plan/1",
    });
    expect(parseRoute("#/execution/orders/ord-9")).toMatchObject({
      route: "ledger",
      ledgerTab: "orders",
      orderId: "ord-9",
    });
    expect(parseRoute("#/workflows/wf-1/edit")).toMatchObject({
      route: "studio",
      studioTab: "workflows",
      workflowId: "wf-1",
      workflowEdit: true,
    });
    expect(parseRoute("#/formulas/ma-cross")).toMatchObject({
      route: "studio",
      studioTab: "formulas",
      formulaId: "ma-cross",
    });
    expect(parseRoute("#/units/unassigned")).toMatchObject({
      route: "ledger",
      ledgerTab: "unassigned",
    });
    expect(parseRoute("#/units/fee-rule")).toMatchObject({
      route: "settings",
      systemTab: "fee-rule",
    });
    expect(parseRoute("#/units/u-alpha")).toMatchObject({
      route: "ledger",
      ledgerTab: "units",
      unitId: "u-alpha",
    });
    expect(parseRoute("#/plugins/items/xiadan")).toMatchObject({
      route: "settings",
      systemTab: "plugins",
      pluginId: "xiadan",
    });
    expect(parseRoute("#/plugins/backups")).toMatchObject({
      route: "settings",
      systemTab: "backups",
    });
    expect(parseRoute("#/system")).toMatchObject({
      route: "settings",
      systemTab: "backups",
    });
  });
});
