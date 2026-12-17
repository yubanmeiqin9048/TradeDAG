import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";

import { navigateHash, useRoute } from "@/hooks/use-route";

function Probe() {
  const route = useRoute();
  return <output data-testid="route">{route.route}</output>;
}

afterEach(cleanup);

it("replace updates the route without adding a history entry", () => {
  window.history.replaceState(null, "", "#/pending");
  render(<Probe />);
  act(() => navigateHash("#/execution"));
  const length = window.history.length;
  act(() => navigateHash("#/execution/orders/o1", undefined, { replace: true }));
  expect(window.history.length).toBe(length);
  expect(window.location.hash).toBe("#/execution/orders/o1");
  expect(screen.getByTestId("route")).toHaveTextContent("execution");
});

it("push still adds a history entry", () => {
  window.history.replaceState(null, "", "#/pending");
  render(<Probe />);
  const length = window.history.length;
  act(() => navigateHash("#/units"));
  expect(window.history.length).toBe(length + 1);
});
