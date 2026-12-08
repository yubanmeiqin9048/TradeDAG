import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it } from "vitest";

import { navigateHash, useRoute } from "./use-route";
import { UnsavedGuardProvider, useUnsavedGuard } from "./use-unsaved-guard";

function Editor() {
  const [value, setValue] = useState("");
  const release = useUnsavedGuard(value !== "", "测试编辑页", () => setValue(""));
  return <>
    <input aria-label="草稿" value={value} onChange={(event) => setValue(event.target.value)} />
    <button onClick={() => { release(); setValue(""); }}>保存</button>
  </>;
}

function Workspace() {
  const route = useRoute();
  return <>
    <output data-testid="route">{route.route}</output>
    <a href="#/studio/formulas">公式</a>
    <a href="#/ledger">账本</a>
    {route.route === "studio" && <Editor />}
  </>;
}

function setup() {
  window.history.replaceState(null, "", "#/desk");
  render(<UnsavedGuardProvider><Workspace /></UnsavedGuardProvider>);
  fireEvent.click(screen.getByRole("link", { name: "公式" }));
  fireEvent.change(screen.getByLabelText("草稿"), { target: { value: "保留我的修改" } });
}

afterEach(cleanup);

it("protects anchor and programmatic navigation and releases a saved draft", async () => {
  setup();
  fireEvent.click(screen.getByRole("link", { name: "账本" }));
  expect(screen.getByRole("alertdialog")).toBeInTheDocument();
  expect(window.location.hash).toBe("#/studio/formulas");
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByLabelText("草稿")).toHaveValue("保留我的修改");
  act(() => navigateHash("#/system"));
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  fireEvent.click(screen.getByRole("link", { name: "账本" }));
  expect(screen.getByTestId("route")).toHaveTextContent("ledger");
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
});

it("keeps the editor mounted on Back, restores history on cancel, and traverses on confirmation", async () => {
  setup();
  act(() => window.history.back());
  expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
  await waitFor(() => expect(window.location.hash).toBe("#/studio/formulas"));
  expect(screen.getByLabelText("草稿")).toHaveValue("保留我的修改");
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  act(() => window.history.back());
  await screen.findByRole("alertdialog");
  fireEvent.click(screen.getByRole("button", { name: "放弃并离开" }));
  await waitFor(() => expect(screen.getByTestId("route")).toHaveTextContent("desk"));
  expect(window.location.hash).toBe("#/desk");
  act(() => window.history.forward());
  await waitFor(() => expect(screen.getByLabelText("草稿")).toHaveValue(""));
});

it("guards direct hash changes before publishing the new route", async () => {
  setup();
  act(() => { window.location.hash = "#/ledger"; });
  await screen.findByRole("alertdialog");
  await waitFor(() => expect(window.location.hash).toBe("#/studio/formulas"));
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByTestId("route")).toHaveTextContent("studio");
  expect(screen.getByLabelText("草稿")).toHaveValue("保留我的修改");
});

it("preserves the current history position when the app remounts", async () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  fireEvent.click(screen.getByRole("link", { name: "账本" }));
  fireEvent.click(screen.getByRole("link", { name: "公式" }));
  cleanup();
  render(<UnsavedGuardProvider><Workspace /></UnsavedGuardProvider>);
  fireEvent.change(screen.getByLabelText("草稿"), { target: { value: "重开后编辑" } });
  act(() => window.history.back());
  await screen.findByRole("alertdialog");
  await waitFor(() => expect(window.location.hash).toBe("#/studio/formulas"));
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByLabelText("草稿")).toHaveValue("重开后编辑");
  act(() => window.history.back());
  await screen.findByRole("alertdialog");
  fireEvent.click(screen.getByRole("button", { name: "放弃并离开" }));
  await waitFor(() => expect(screen.getByTestId("route")).toHaveTextContent("ledger"));
});

it("tracks history jumps between repeated URLs before protecting the next Back", async () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: "保存" }));
  fireEvent.click(screen.getByRole("link", { name: "账本" }));
  fireEvent.click(screen.getByRole("link", { name: "公式" }));
  fireEvent.change(screen.getByLabelText("草稿"), { target: { value: "同地址草稿" } });
  const index = window.history.state.workbenchNavigation.index;
  act(() => window.history.go(-2));
  await waitFor(() => expect(window.history.state.workbenchNavigation.index).toBe(index - 2));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  act(() => window.history.back());
  await screen.findByRole("alertdialog");
  await waitFor(() => expect(window.history.state.workbenchNavigation.index).toBe(index - 2));
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByLabelText("草稿")).toHaveValue("同地址草稿");
});
