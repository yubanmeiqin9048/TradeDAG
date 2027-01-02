import { createMemoryHistory, Link, useLocation, type RegisteredRouter } from "@tanstack/react-router";
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, expectTypeOf, it } from "vitest";

import { createWorkbenchRouter } from "./App";
import { ReturnBar } from "@/shared/components/return-bar";
import { backtestReportReturnTarget, returnTarget, useOrigin } from "@/shared/lib/return-link";
import type { FilterKey } from "@/features/trading-desk/execution/helpers";
import { renderWithRouter } from "@/test/router";

afterEach(cleanup);

it("按路由推导必填路径参数和可选筛选类型", () => {
  type Routes = RegisteredRouter["routesById"];
  type Order = Routes["/execution/orders/$orderId"]["types"];
  expectTypeOf<Order["allParams"]["orderId"]>().toEqualTypeOf<string>();
  expectTypeOf<Order["fullSearchSchema"]["filter"]>().toEqualTypeOf<FilterKey | undefined>();
});

it.each([
  ["/", "/"],
  ["/plugins/items/source", "/plugins/items/$pluginId"],
  ["/plugins/backups", "/plugins/backups"],
  ["/units/fee-rule", "/units/fee-rule"],
  ["/units/unassigned", "/units/unassigned"],
  ["/plans", "/plans"],
  ["/plans/plan-1", "/plans/$planId"],
  ["/workflows/w", "/workflows/$workflowId"],
  ["/workflows/w/runs", "/workflows/$workflowId/runs"],
  ["/workflows/w/runs/r", "/workflows/$workflowId/runs/$runId"],
  ["/backtests", "/backtests"],
  ["/backtests/compare?ids=r1,r2", "/backtests/compare"],
  ["/backtests/rep-1", "/backtests/$reportId"],
  ["/backtests/rep-1?tab=fills", "/backtests/$reportId"],
])("深链 %s 由路由树直接匹配", async (path, id) => {
  const router = createWorkbenchRouter(createMemoryHistory({ initialEntries: [path] }));
  await router.load();
  expect(router.state.matches.at(-1)?.routeId).toBe(id);
});

it("旧工作流编辑深链保留参数重定向到规范路由且返回目标仍有效", async () => {
  const history = createMemoryHistory({ initialEntries: ["/workflows/w/edit?node=n-1"] });
  const router = createWorkbenchRouter(history);
  await router.load();
  expect(router.state.matches.at(-1)?.routeId).toBe("/workflows/$workflowId");
  expect(router.state.location.href).toBe("/workflows/w?node=n-1");
  expect(history.length).toBe(1);
  expect(returnTarget(router, "/workflows/w/edit")).toEqual({
    label: "工作流 · W-W",
    to: "/workflows/w/edit",
    search: {},
  });
});

it("回测对比仅把单份回测报告来源识别为报告返回目标", () => {
  const router = createWorkbenchRouter(createMemoryHistory());
  expect(backtestReportReturnTarget(router, "/backtests/a%2Fb?unit=u-live&benchmark=SZ399006")).toEqual({
    label: "历史回测 · BT-A/B",
    to: "/backtests/a%2Fb",
    search: { unit: "u-live", benchmark: "SZ399006" },
    reportId: "a/b",
  });
  expect(backtestReportReturnTarget(router, "/backtests")).toBeUndefined();
  expect(backtestReportReturnTarget(router, "/backtests/compare?ids=r1,r2")).toBeUndefined();
  expect(backtestReportReturnTarget(router, "/overview")).toBeUndefined();
  expect(backtestReportReturnTarget(router, "/backtests/rep-1?from=%2Fbacktests")).toBeUndefined();
});

it("只解析当前页面的有效参数，数字和布尔形式的 ID 保持字符串", async () => {
  const router = createWorkbenchRouter(createMemoryHistory({ initialEntries: ["/execution?filter=bad&unit_id=123&cycle_id=true&open=true&env=bad"] }));
  await router.load();
  const match = router.state.matches.find(item => item.routeId === "/execution");
  expect(match?.search).toMatchObject({ unit_id: "123", cycle_id: "true" });
  expect(match?.search.filter).toBeUndefined();
  expect(match?.search.env).toBeUndefined();
  await router.navigate({ to: "/execution", search: true, replace: true });
  expect(router.state.location.href).toBe("/execution?unit_id=123&cycle_id=true");
});

it.each(["/overview", "/pending", "/system", "/settings", "/plugins/fee-rule", "/units/abc/extra", "//outside", "https://outside", "/execution?from=%2Funits"])(
  "返回条拒绝旧别名、未知、外部或嵌套地址 %s", from => {
    const router = createWorkbenchRouter(createMemoryHistory());
    expect(returnTarget(router, from)).toBeUndefined();
  },
);

function Drilldown() {
  const origin = useOrigin();
  const location = useLocation();
  return <>
    <output>{location.href}</output>
    <Link to="/execution/orders/$orderId" params={{ orderId: "原单/1" }} search={{ from: origin }}>原单</Link>
    {location.search.from && <ReturnBar from={location.search.from} />}
  </>;
}

it("跨页往返恢复选中项和筛选，保留编码 ID 且不嵌套来源", async () => {
  window.history.replaceState(null, "", "#/plans/a%2Fb?filter=pending&from=%2Ffills");
  const { router } = renderWithRouter(<Drilldown />);
  fireEvent.click(screen.getByText("原单"));
  await waitFor(() => expect(router.state.location.search.from).toBe("/plans/a%2Fb?filter=pending"));
  expect(router.state.matches.at(-1)?.params).toMatchObject({ orderId: "原单/1" });
  fireEvent.click(await screen.findByRole("link", { name: /返回 委托与成交/ }));
  await waitFor(() => expect(router.state.matches.at(-1)?.params).toMatchObject({ planId: "a/b" }));
  expect(router.state.location.search).toEqual({ filter: "pending" });
});
