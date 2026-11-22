import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { FormulaDefinition, Page, TrialValue, Unit } from "../api/types";
import { ToastProvider } from "../components/ui";
import { FormulasPage } from "./Formulas";

const definition: FormulaDefinition = {
  formula_id: "kdj",
  name: "KDJ",
  text: "K:SMA(RSV,3,1);",
  parameters: [{ name: "N", kind: "integer", default: 9, minimum: 1, maximum: 100 }],
  outputs: [{ name: "K", kind: "number" }],
  archived: false,
};

const formulaPage: Page<FormulaDefinition> = {
  items: [definition],
  total: 1,
  refreshed_at: "2026-11-22T09:00:00Z",
};

const emptyReferences = {
  items: [],
  total: 0,
  refreshed_at: "2026-11-22T09:00:00Z",
};

const emptyPresets = {
  items: [],
  total: 0,
  refreshed_at: "2026-11-22T09:00:00Z",
};

const unitsPage: Page<Unit> = {
  items: [],
  total: 0,
  refreshed_at: "2026-11-22T09:00:00Z",
};

const trialValue: TrialValue = {
  value: 1.25,
  use: {
    formula_id: "kdj",
    output: "K",
    parameters: { N: 9 },
    inputs: {
      period: "day",
      adjustment: "none",
      include_in_progress: false,
      window: 120,
    },
  },
  inputs: [],
};

beforeEach(() => {
  window.history.replaceState(null, "", "/?area=formulas&formula=kdj");
  vi.spyOn(api.formulas, "list").mockResolvedValue(formulaPage);
  vi.spyOn(api.formulas, "references").mockResolvedValue(emptyReferences);
  vi.spyOn(api.formulas, "presets").mockResolvedValue(emptyPresets);
  vi.spyOn(api.formulas, "trial").mockResolvedValue(trialValue);
  vi.spyOn(api.units, "list").mockResolvedValue(unitsPage);
});

describe("formula page", () => {
  it("载入定义并试算选定输出", async () => {
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <FormulasPage />
      </ToastProvider>,
    );

    expect(await screen.findByDisplayValue("KDJ")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "试算" }));

    const run = await screen.findByRole("button", { name: "试算一次" });
    await waitFor(() => expect(run).toBeEnabled());
    await user.click(run);

    expect(await screen.findByText("1.25")).toBeInTheDocument();
    expect(api.formulas.trial).toHaveBeenCalledTimes(1);
    const call = vi.mocked(api.formulas.trial).mock.calls[0];
    expect(call?.[1]).toMatchObject({
      formula_id: "kdj",
      output: "K",
      parameters: { N: 9 },
      inputs: { period: "day", window: 120 },
    });
    expect(call?.[2]).toEqual({ market: "SZ", code: "000001" });
  });

  it("展示引用与预设的空状态", async () => {
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <FormulasPage />
      </ToastProvider>,
    );

    expect(await screen.findByDisplayValue("KDJ")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: /引用/ }));
    expect(await screen.findByText("还没有保存修订引用此公式")).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: /预设/ }));
    expect(await screen.findByText("还没有预设")).toBeInTheDocument();
  });
});
