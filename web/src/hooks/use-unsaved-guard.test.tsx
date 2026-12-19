import { Link, useLocation, useNavigate } from "@tanstack/react-router";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it } from "vitest";

import { renderWithRouter, startAt } from "@/test/router";
import { UnsavedGuardProvider, useUnsavedGuard } from "./use-unsaved-guard";

function Editor() {
  const [value, setValue] = useState("");
  const release = useUnsavedGuard(!!value, "测试编辑页", () => setValue(""));
  return <>
    <input aria-label="草稿" value={value} onChange={event => setValue(event.target.value)} />
    <button onClick={() => { release(); setValue(""); }}>保存</button>
  </>;
}

function Workspace() {
  const pathname = useLocation({ select: location => location.pathname });
  const navigate = useNavigate();
  return <>
    <output>{pathname}</output>
    <Link to="/formulas">公式</Link>
    <Link to="/units">单元</Link>
    <button onClick={() => void navigate({ to: "/plugins" })}>设置</button>
    {pathname === "/formulas" && <Editor />}
  </>;
}

function mount() {
  return renderWithRouter(<UnsavedGuardProvider><Workspace /></UnsavedGuardProvider>);
}

async function edit() {
  fireEvent.click(screen.getByText("公式"));
  fireEvent.change(await screen.findByLabelText("草稿"), { target: { value: "保留我的修改" } });
}

async function cancel() {
  fireEvent.click(await screen.findByText("继续编辑"));
  await waitFor(() => expect(window.location.hash).toBe("#/formulas"));
  expect(screen.getByLabelText("草稿")).toHaveValue("保留我的修改");
}

startAt("/pending");
afterEach(cleanup);

it("保护链接、编程导航与关闭窗口，保存后解除保护", async () => {
  mount();
  await edit();
  fireEvent.click(screen.getByText("单元"));
  await cancel();
  fireEvent.click(screen.getByText("设置"));
  await cancel();
  const unload = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(unload);
  expect(unload.defaultPrevented).toBe(true);
  fireEvent.click(screen.getByText("保存"));
  fireEvent.click(screen.getByText("单元"));
  await screen.findByText("/units");
});

it.each([false, true])("后退取消保留原位置，确认后可前进（重新挂载：%s）", async remount => {
  const view = mount();
  await edit();
  if (remount) {
    view.unmount();
    mount();
    fireEvent.change(await screen.findByLabelText("草稿"), { target: { value: "保留我的修改" } });
  }
  act(() => window.history.back());
  await cancel();
  act(() => window.history.back());
  fireEvent.click(await screen.findByText("放弃并离开"));
  await screen.findByText("/pending");
  act(() => window.history.forward());
  expect(await screen.findByLabelText("草稿")).toHaveValue("");
});

it("直接修改地址栏 Hash 后取消跳转仍保留编辑内容", async () => {
  mount();
  await edit();
  act(() => { window.location.hash = "#/units"; });
  await cancel();
});

it("重复地址间跳转后再次后退仍能保护草稿", async () => {
  const { router } = mount();
  await edit();
  fireEvent.click(screen.getByText("保存"));
  fireEvent.click(screen.getByText("单元"));
  await screen.findByText("/units");
  await edit();
  const key = router.history.location.state.__TSR_key;
  act(() => window.history.go(-2));
  await waitFor(() => expect(router.history.location.state.__TSR_key).not.toBe(key));
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  act(() => window.history.back());
  await cancel();
});
