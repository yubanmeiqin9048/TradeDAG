// @vitest-environment node
import { describe, expect, it } from "vitest";

import { parseRoute } from "./use-route";

describe("parseRoute", () => {
  it("defaults empty, root, overview, and unknown hashes to the overview workspace", () => {
    for (const hash of ["", "#", "#/", "#/overview", "#/unknown-page"]) {
      expect(parseRoute(hash)).toMatchObject({
        route: "overview",
        workspace: "overview",
      });
    }
  });

  it("parses overview drill-down query parameters for pending, execution, and workflows", () => {
    expect(parseRoute("#/pending?env=all&filter=pending")).toMatchObject({
      route: "pending",
      workspace: "desk",
      filterEnv: "all",
      pendingFilter: "pending",
    });
    expect(parseRoute("#/pending?env=all&filter=attention")).toMatchObject({
      route: "pending",
      workspace: "desk",
      filterEnv: "all",
      pendingFilter: "attention",
    });
    expect(parseRoute("#/execution?env=all&open=true")).toMatchObject({
      route: "execution",
      workspace: "orders",
      filterEnv: "all",
      executionFilter: "open",
    });
    expect(parseRoute("#/workflows?status=running")).toMatchObject({
      route: "workflows",
      workspace: "workflows",
      workflowStatus: "running",
    });
  });

  it("resolves pending and order deep links into task workspaces with URL decoding", () => {
    expect(parseRoute("#/pending/plans/plan%2F1")).toMatchObject({
      route: "pending",
      workspace: "desk",
      planId: "plan/1",
    });
    expect(parseRoute("#/execution/orders/ord-9")).toMatchObject({
      route: "execution",
      workspace: "orders",
      orderId: "ord-9",
    });
  });

  it("resolves strategy workspace workflow and formula sub-routes", () => {
    expect(parseRoute("#/workflows/wf-1/edit")).toMatchObject({
      route: "workflows",
      workspace: "workflows",
      workflowId: "wf-1",
      workflowEdit: true,
      runId: undefined,
    });
    expect(parseRoute("#/workflows/wf-1/runs/run-42")).toMatchObject({
      route: "workflows",
      workspace: "workflows",
      workflowId: "wf-1",
      workflowEdit: false,
      runId: "run-42",
    });
    expect(parseRoute("#/formulas/f-macd")).toMatchObject({
      route: "formulas",
      workspace: "formulas",
      formulaId: "f-macd",
    });
  });

  it("resolves ledger tabs, settings sub-tabs, and legacy deep links", () => {
    expect(parseRoute("#/units/unassigned")).toMatchObject({
      route: "units",
      workspace: "ledger",
      unitsTab: "unassigned",
    });
    expect(parseRoute("#/units/u-alpha")).toMatchObject({
      route: "units",
      workspace: "ledger",
      unitsTab: "units",
      unitId: "u-alpha",
    });
    expect(parseRoute("#/units/fee-rule")).toMatchObject({
      route: "units",
      workspace: "ledger",
      unitsTab: "fee-rule",
    });
    expect(parseRoute("#/plugins/fee-rule")).toMatchObject({
      route: "units",
      workspace: "ledger",
      unitsTab: "fee-rule",
    });
    expect(parseRoute("#/settings/fee-rule")).toMatchObject({
      route: "units",
      workspace: "ledger",
      unitsTab: "fee-rule",
    });
    expect(parseRoute("#/plugins/xiadan")).toMatchObject({
      route: "plugins",
      workspace: "settings",
      pluginsTab: "plugins",
      pluginId: "xiadan",
    });
    expect(parseRoute("#/plugins/backups")).toMatchObject({
      route: "plugins",
      workspace: "settings",
      pluginsTab: "backups",
    });
    expect(parseRoute("#/system")).toMatchObject({
      route: "plugins",
      workspace: "settings",
      pluginsTab: "backups",
    });
  });
});
