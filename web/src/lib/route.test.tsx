import { act, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { usePendingNavigation, useUnsavedGuard } from "./guard";
import { go, useRoute } from "./route";

function Probe({ dirty }: { dirty: boolean }) {
  useUnsavedGuard(dirty, "公式未保存", ["formula"]);
  const route = useRoute();
  const pending = usePendingNavigation();
  return (
    <>
      <div data-testid="route">{`${route.area}:${route.formula ?? ""}:${route.tab ?? ""}`}</div>
      <div data-testid="pending">{pending?.message ?? "none"}</div>
      <button type="button" onClick={() => pending?.confirm()}>确认</button>
      <button type="button" onClick={() => pending?.cancel()}>取消</button>
    </>
  );
}

describe("route guard", () => {
  it("未保存时切换登记参数需要确认，确认后才导航", () => {
    window.history.replaceState(null, "", "/?area=formulas&formula=a");
    render(<Probe dirty />);
    act(() => go({ formula: "b" }));
    expect(screen.getByTestId("route")).toHaveTextContent("formulas:a:");
    expect(screen.getByTestId("pending")).toHaveTextContent("公式未保存");
    act(() => screen.getByText("确认").click());
    expect(screen.getByTestId("route")).toHaveTextContent("formulas:b:");
    expect(screen.getByTestId("pending")).toHaveTextContent("none");
  });

  it("未登记参数变化直接导航，跨区域导航取消后保持原地", () => {
    window.history.replaceState(null, "", "/?area=formulas&formula=a");
    render(<Probe dirty />);
    act(() => go({ tab: "trial" }));
    expect(screen.getByTestId("route")).toHaveTextContent("formulas:a:trial");
    act(() => go({ area: "units" }));
    expect(screen.getByTestId("pending")).toHaveTextContent("公式未保存");
    act(() => screen.getByText("取消").click());
    expect(screen.getByTestId("route")).toHaveTextContent("formulas:a:trial");
    expect(window.location.search).toContain("area=formulas");
  });

  it("force 和干净页面不请求确认", () => {
    window.history.replaceState(null, "", "/?area=formulas&formula=a");
    const view = render(<Probe dirty />);
    act(() => go({ formula: "c" }, { force: true }));
    expect(screen.getByTestId("route")).toHaveTextContent("formulas:c:");
    view.rerender(<Probe dirty={false} />);
    act(() => go({ area: "units" }));
    expect(screen.getByTestId("route")).toHaveTextContent("units::");
  });

  it("浏览器后退会丢草稿时恢复地址并请求确认", () => {
    window.history.replaceState(null, "", "/?area=formulas&formula=a");
    render(<Probe dirty />);
    act(() => {
      window.history.replaceState(null, "", "/?area=formulas&formula=z");
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    expect(window.location.search).toContain("formula=a");
    expect(screen.getByTestId("pending")).toHaveTextContent("公式未保存");
    act(() => screen.getByText("确认").click());
    expect(screen.getByTestId("route")).toHaveTextContent("formulas:z:");
  });
});
