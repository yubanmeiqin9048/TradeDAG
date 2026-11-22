import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useUnsavedGuard, useUnsavedState } from "./guard";

function Probe({ dirty, message }: { dirty: boolean; message: string }) {
  useUnsavedGuard(dirty, message);
  const state = useUnsavedState();
  return <div>{state.dirty ? state.message : "clean"}</div>;
}

describe("unsaved navigation guard", () => {
  it("按页面登记与注销未保存状态", async () => {
    const view = render(<Probe dirty={false} message="未保存" />);
    expect(screen.getByText("clean")).toBeInTheDocument();

    view.rerender(<Probe dirty message="公式未保存" />);
    expect(await screen.findByText("公式未保存")).toBeInTheDocument();

    view.rerender(<Probe dirty={false} message="公式未保存" />);
    await waitFor(() => expect(screen.getByText("clean")).toBeInTheDocument());
  });

  it("多个登记同时存在时保持离去警告", async () => {
    render(
      <>
        <Probe dirty message="单元未保存" />
        <Probe dirty message="费用未保存" />
      </>,
    );
    expect((await screen.findAllByText("单元未保存")).length).toBe(2);
  });
});
