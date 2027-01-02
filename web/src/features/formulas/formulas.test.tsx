import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderWithRouter as render, startAt } from "@/test/router";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/shared/api/client";
import {
  api,
  type BatchTrialResponse,
  type Definition,
  type EntryImpact,
  type FormulaInputRequirement,
  type Position,
  type Unit,
} from "@/shared/api/resources";
import { selectOption } from "@/test/ui";
import { toast } from "@/shared/ui/toast";
import { UnsavedGuardProvider } from "@/shared/hooks/use-unsaved-guard";
import { constantOperand } from "@/features/workflow-editor/lib/graph";
import { mockIntersectionObserver } from "@/test/intersection";

import { FormulasPage } from "./formulas-page";
import { ReferencesCard } from "./presets-and-refs";

const NOW = "2026-11-20T10:00:00+08:00";
const page = <T,>(items: T[]) => ({ items, total: items.length, refreshed_at: NOW });

const KLINE_REQ: FormulaInputRequirement = {
  mode: "kline",
  uses_history: true,
  uses_event_fields: false,
  uses_dragon_board: false,
  uses_position_fields: false,
  uses_recursive_window: false,
  minimum_bars: 1,
};

const NONE_REQ: FormulaInputRequirement = {
  mode: "none",
  uses_history: false,
  uses_event_fields: false,
  uses_dragon_board: false,
  uses_position_fields: false,
  uses_recursive_window: false,
  minimum_bars: 0,
};

const DRAGON_REQ: FormulaInputRequirement = {
  mode: "closed_day",
  uses_history: false,
  uses_event_fields: true,
  uses_dragon_board: true,
  uses_position_fields: false,
  uses_recursive_window: false,
  minimum_bars: 1,
};

const makeDef = (
  base: Omit<Definition, "builtin" | "input_requirement" | "outputs"> & {
    outputs: Array<{ name: string; kind: "number" | "signal"; input_requirement?: FormulaInputRequirement }>;
    builtin?: boolean;
    input_requirement?: FormulaInputRequirement;
  },
): Definition => ({
  ...base,
  builtin: base.builtin ?? false,
  input_requirement: base.input_requirement ?? KLINE_REQ,
  outputs: base.outputs.map((o) => ({
    name: o.name,
    kind: o.kind,
    input_requirement: o.input_requirement ?? base.input_requirement ?? KLINE_REQ,
  })),
});

startAt("/formulas");
afterEach(() => {
  cleanup();
  toast.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("公式选择同步深链，浏览器返回与前进均保留未确认放弃的草稿", async () => {
  const first = makeDef({
    formula_id: "first",
    name: "公式一",
    text: "值:1;",
    parameters: [],
    outputs: [{ name: "值", kind: "number" }],
    archived: false,
  });
  const second = { ...first, formula_id: "second", name: "公式二" };
  vi.spyOn(api, "formulas").mockResolvedValue(page([first, second]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: KLINE_REQ });
  window.history.replaceState(null, "", "#/formulas/first");
  render(<UnsavedGuardProvider><FormulasPage /></UnsavedGuardProvider>);
  await screen.findByDisplayValue("公式一");
  fireEvent.click(screen.getByRole("button", { name: /公式二/ }));
  await screen.findByDisplayValue("公式二");
  expect(window.location.hash).toBe("#/formulas/second");
  fireEvent.change(screen.getByRole("textbox", { name: "公式名称" }), { target: { value: "第二份草稿" } });
  act(() => window.history.back());
  await screen.findByRole("alertdialog");
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByDisplayValue("第二份草稿")).toBeInTheDocument();
  await waitFor(() => expect(window.location.hash).toBe("#/formulas/second"));
  act(() => window.history.back());
  await screen.findByRole("alertdialog");
  fireEvent.click(screen.getByRole("button", { name: "放弃并离开" }));
  await screen.findByDisplayValue("公式一");
  fireEvent.change(screen.getByRole("textbox", { name: "公式名称" }), { target: { value: "第一份草稿" } });
  act(() => window.history.forward());
  await screen.findByRole("alertdialog");
  fireEvent.click(screen.getByRole("button", { name: "继续编辑" }));
  expect(screen.getByDisplayValue("第一份草稿")).toBeInTheDocument();
  await waitFor(() => expect(window.location.hash).toBe("#/formulas/first"));
});

it("保存共享公式时展示跨工作流的入口预览和本次保存的实际范围", async () => {
  let definition = makeDef({
    formula_id: "price",
    name: "观察值",
    text: "值:1;",
    outputs: [{ name: "值", kind: "number" }],
    parameters: [],
    archived: false,
  });
  const entries: EntryImpact[] = [
    { workflow_id: "first", workflow_name: "早盘", entry_id: "e", entry_name: "选股", change: "updated" },
    { workflow_id: "second", workflow_name: "盘中", entry_id: "e", entry_name: "检查", change: "updated" },
  ];
  vi.spyOn(api, "formulas").mockImplementation(async () => page([definition]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue(entries);
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: KLINE_REQ });
  const save = vi.spyOn(api, "saveFormula").mockImplementation(async (draft) => {
    definition = draft;
    return { definition, affected_entries: [entries[0]!] };
  });
  const confirm = vi.spyOn(window, "confirm");

  render(<FormulasPage />);
  fireEvent.change(await screen.findByRole("textbox", { name: "公式名称" }), { target: { value: "新观察值" } });

  const preview = within(await screen.findByRole("region", { name: "保存影响预览" }));
  expect(preview.getByText("早盘 · 选股")).toBeInTheDocument();
  expect(preview.getByText("盘中 · 检查")).toBeInTheDocument();
  expect(preview.getAllByText(/下一轮生效/)).toHaveLength(2);

  fireEvent.click(screen.getByRole("button", { name: "保存公式" }));
  const receipt = within(await screen.findByRole("region", { name: "已保存的入口影响" }));
  expect(receipt.getByText("早盘 · 选股")).toBeInTheDocument();
  expect(receipt.queryByText("盘中 · 检查")).toBeNull();
  expect(receipt.getByText(/已有轮次和计划沿用原修订、公式快照及期限/)).toBeInTheDocument();
  expect(save).toHaveBeenCalledTimes(1);
  expect(confirm).not.toHaveBeenCalled();
});

it("支持分类筛选、按输出/参数搜索，以及内置公式只读查阅与复制为新公式", async () => {
  const customDef = makeDef({
    formula_id: "f-custom-1",
    name: "放量突破",
    text: "放量:V>MA(V,N)*2;",
    parameters: [{ name: "N", kind: "integer", default: 10, minimum: 2, maximum: 60 }],
    outputs: [{ name: "放量", kind: "signal" }],
    archived: false,
  });
  const builtinDef = makeDef({
    formula_id: "builtin-ma-cross",
    name: "双均线金叉",
    text: "快线:MA(C,FAST);\n金叉:CROSS(快线,MA(C,SLOW));",
    parameters: [
      { name: "FAST", kind: "integer", default: 5, minimum: 1, maximum: 60 },
      { name: "SLOW", kind: "integer", default: 20, minimum: 2, maximum: 250 },
    ],
    outputs: [
      { name: "快线", kind: "number" },
      { name: "金叉", kind: "signal" },
    ],
    archived: false,
    builtin: true,
  });
  const archivedDef = makeDef({
    formula_id: "f-archived-1",
    name: "旧版回撤",
    text: "回撤:C/HHV(C,20);",
    parameters: [],
    outputs: [{ name: "回撤", kind: "number" }],
    archived: true,
  });

  vi.spyOn(api, "formulas").mockResolvedValue(page([customDef, builtinDef, archivedDef]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: KLINE_REQ });

  render(<FormulasPage />);

  expect(await screen.findByDisplayValue("放量突破")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /旧版回撤/ })).not.toBeInTheDocument();

  const searchInput = screen.getByLabelText("搜索公式");
  fireEvent.change(searchInput, { target: { value: "SLOW" } });
  expect(screen.getByRole("button", { name: /双均线金叉/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /放量突破/ })).not.toBeInTheDocument();

  fireEvent.change(searchInput, { target: { value: "不存在的关键字" } });
  expect(screen.getByText("没有匹配的公式")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "清空搜索" }));

  fireEvent.click(screen.getByRole("tab", { name: /已归档/ }));
  expect(screen.getByRole("button", { name: /旧版回撤/ })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("tab", { name: /内置/ }));
  fireEvent.click(screen.getByRole("button", { name: /双均线金叉/ }));
  expect(await screen.findByText("内置 · 只读")).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "复制为新公式" })).toHaveLength(1);

  fireEvent.click(screen.getByRole("button", { name: "复制为新公式" }));
  expect(await screen.findByDisplayValue("双均线金叉 副本")).toBeInTheDocument();
  expect(screen.getAllByText("未保存").length).toBeGreaterThanOrEqual(1);
});

const boardFilter = makeDef({
  formula_id: "builtin-exclude-board",
  name: "基础筛选 · 板块排除",
  text: "科创板:=CODELIKE('688');\nNOT(科创板 AND STAR=1);",
  parameters: [{ name: "STAR", kind: "integer", default: 1, minimum: 0, maximum: 1 }],
  outputs: [],
  archived: false,
  builtin: true,
  input_requirement: NONE_REQ,
});

it("工作流引用可见时才读取引用，引用为空时不读取工作流", async () => {
  const reveal = mockIntersectionObserver();
  vi.spyOn(api, "formulas").mockResolvedValue(page([boardFilter]));
  const references = vi.spyOn(api, "references").mockResolvedValue(page([]));
  const workflows = vi.spyOn(api, "workflows").mockResolvedValue(page([]));

  render(<FormulasPage />);
  expect(await screen.findByRole("textbox", { name: "公式文本" })).toBeInTheDocument();
  expect(screen.getByLabelText("试算参数 STAR")).toHaveValue("1");
  expect(references).not.toHaveBeenCalled();
  expect(workflows).not.toHaveBeenCalled();

  reveal(screen.getByRole("heading", { name: "工作流引用 —" }));
  expect(await screen.findByText("暂无工作流引用")).toBeInTheDocument();
  expect(references).toHaveBeenCalledTimes(1);
  expect(workflows).not.toHaveBeenCalled();
});

it("仅筛选内置公式可只读试算，按是否满足展示结果和输入依据", async () => {
  vi.spyOn(api, "formulas").mockResolvedValue(page([boardFilter]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  const trial = vi.spyOn(api, "trialFormulaBatch").mockImplementation(async ({ securities }): Promise<BatchTrialResponse> => {
    const security = securities?.[0];
    const matched = security?.code === "600000";
    return {
      evaluated_at: NOW,
      total: 1,
      succeeded: 1,
      not_computable: 0,
      items: [
        {
          subject: security!,
          security_name: null,
          status: matched ? "matched" : "not_matched",
          outputs: {},
          matched,
          inputs: {},
          problem: null,
        },
      ],
      stamps: [{ input_id: "facts", source: "行情甲", trading_date: "2026-11-20", received_at: NOW, source_time: null, limit_basis: [] }],
    };
  });

  render(<FormulasPage />);
  expect(await screen.findByRole("heading", { name: boardFilter.name })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /板块排除.*仅筛选/ })).toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "公式文本" })).toHaveAttribute("readonly");
  expect(screen.queryByRole("toolbar", { name: "试算输出选择" })).not.toBeInTheDocument();
  expect(screen.queryByText(/公式至少需要一个输出/)).not.toBeInTheDocument();

  const code = screen.getByLabelText("试算证券代码");
  fireEvent.change(code, { target: { value: "688001" } });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));
  expect(await screen.findByText("明确不满足")).toBeInTheDocument();
  expect(screen.getByText("来源 行情甲 2026-11-20")).toBeInTheDocument();
  expect(trial).toHaveBeenLastCalledWith(
    expect.objectContaining({
      mode: "security",
      securities: [{ market: "SH", code: "688001" }],
      definition: boardFilter,
      use: {
        formula_id: boardFilter.formula_id,
        outputs: [],
        parameters: { STAR: constantOperand(1) },
        inputs: null,
      },
    }),
  );

  fireEvent.change(code, { target: { value: "600000" } });
  fireEvent.keyDown(window, { key: "Enter", ctrlKey: true });
  expect(await screen.findByText("满足", { exact: true })).toBeInTheDocument();
  expect(screen.queryByText("明确不满足")).not.toBeInTheDocument();
});

it("复制后的仅筛选公式保持无命名输出，可编辑、校验和保存", async () => {
  let custom: Definition | undefined;
  vi.spyOn(api, "formulas").mockImplementation(async () => page(custom ? [boardFilter, custom] : [boardFilter]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  const validate = vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: NONE_REQ });
  const save = vi.spyOn(api, "saveFormula").mockImplementation(async (draft) => {
    custom = draft;
    return { definition: draft, affected_entries: [] };
  });

  render(<FormulasPage />);
  fireEvent.click(await screen.findByRole("button", { name: "复制为新公式" }));
  const editor = screen.getByRole("textbox", { name: "公式文本" });
  const filterMode = screen.getByRole("checkbox", { name: "仅筛选" });
  const saveButton = screen.getByRole("button", { name: "保存公式" });
  expect(editor).not.toHaveAttribute("readonly");
  expect(filterMode).toBeChecked();
  expect(saveButton).toBeEnabled();

  fireEvent.click(filterMode);
  expect(within(screen.getByRole("group", { name: "试算输出选择" })).getByRole("button", { name: /结果/ })).toBeInTheDocument();
  fireEvent.click(filterMode);
  expect(screen.queryByRole("group", { name: "试算输出选择" })).not.toBeInTheDocument();

  const text = `${boardFilter.text.slice(0, -1)} AND NOT(CODELIKE('30'));`;
  fireEvent.change(editor, { target: { value: text } });
  const expected = { name: `${boardFilter.name} 副本`, text, outputs: [], parameters: boardFilter.parameters, builtin: false };
  fireEvent.click(screen.getByRole("button", { name: "校验" }));
  await waitFor(() => expect(validate).toHaveBeenCalledWith(expect.objectContaining(expected)));
  fireEvent.click(saveButton);
  await waitFor(() => expect(save).toHaveBeenCalledWith(expect.objectContaining(expected)));
  expect(save.mock.calls[0]![0].formula_id).not.toBe(boardFilter.formula_id);
  expect(await screen.findByRole("button", { name: /板块排除 副本.*仅筛选/ })).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "仅筛选" })).toBeChecked();
});

it("未保存切换时通过 ConfirmDialog 拦截，归档通过更多菜单与 ConfirmDialog 执行（不使用 window.confirm）", async () => {
  let alpha = makeDef({
    formula_id: "f-alpha",
    name: "动量主信号",
    text: "动量:C/REF(C,5);",
    parameters: [],
    outputs: [{ name: "动量", kind: "number" }],
    archived: false,
  });
  const beta = makeDef({
    formula_id: "f-beta",
    name: "成交额排名",
    text: "成交额:AMOUNT;",
    parameters: [],
    outputs: [{ name: "成交额", kind: "number" }],
    archived: false,
  });

  const confirmSpy = vi.spyOn(window, "confirm");
  vi.spyOn(api, "formulas").mockImplementation(async () => page([alpha, beta]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue([]);
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: KLINE_REQ });
  const archiveSpy = vi.spyOn(api, "archiveFormula").mockImplementation(async () => {
    alpha = { ...alpha, archived: true };
    return alpha;
  });

  render(<FormulasPage />);

  const nameInput = await screen.findByRole("textbox", { name: "公式名称" });
  fireEvent.change(nameInput, { target: { value: "动量主信号-草稿" } });

  fireEvent.click(screen.getByRole("button", { name: /成交额排名/ }));
  const leaveDialog = await screen.findByRole("alertdialog");
  expect(within(leaveDialog).getByText("放弃当前未保存的修改？")).toBeInTheDocument();
  fireEvent.click(within(leaveDialog).getByRole("button", { name: "继续编辑" }));
  expect(screen.getByDisplayValue("动量主信号-草稿")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "还原" }));
  expect(screen.getByDisplayValue("动量主信号")).toBeInTheDocument();

  const moreTrigger = screen.getByRole("button", { name: "更多操作" });
  fireEvent.click(moreTrigger);
  const archiveMenuItem = await screen.findByRole("menuitem", { name: "归档公式" });
  fireEvent.click(archiveMenuItem);

  const archiveDialog = await screen.findByRole("alertdialog");
  expect(within(archiveDialog).getByText("归档公式「动量主信号」？")).toBeInTheDocument();
  expect(confirmSpy).not.toHaveBeenCalled();

  fireEvent.click(within(archiveDialog).getByRole("button", { name: "确认归档" }));
  await waitFor(() => expect(archiveSpy).toHaveBeenCalledWith("f-alpha"));
  expect(await screen.findByDisplayValue("成交额排名")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: /已归档/ }));
  fireEvent.click(await screen.findByRole("button", { name: /动量主信号/ }));
  expect(await screen.findByRole("heading", { name: "动量主信号" })).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "公式名称" })).not.toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "复制为新公式" })).toHaveLength(1);
});

it("多输出公式支持调整试算参数并展示数值与信号结果", async () => {
  const def = makeDef({
    formula_id: "f-cross",
    name: "均线策略",
    text: "快线:MA(C,FAST);\n金叉:CROSS(快线,MA(C,SLOW));",
    parameters: [
      { name: "FAST", kind: "integer", default: 5, minimum: 1, maximum: 60 },
      { name: "SLOW", kind: "integer", default: 20, minimum: 2, maximum: 250 },
    ],
    outputs: [
      { name: "快线", kind: "number" },
      { name: "金叉", kind: "signal" },
    ],
    archived: false,
  });

  vi.spyOn(api, "formulas").mockResolvedValue(page([def]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  const trialSpy = vi.spyOn(api, "trialFormulaBatch").mockResolvedValue({
    evaluated_at: NOW,
    total: 1,
    succeeded: 1,
    not_computable: 0,
    items: [
      {
        subject: { market: "SH", code: "600519", name: null },
        security_name: "贵州茅台",
        status: "ok",
        outputs: { 快线: 1528.45, 金叉: 1 },
        matched: null,
        inputs: {},
        problem: null,
      },
    ],
    stamps: [{ input_id: "bars", source: "eltdx", trading_date: "2026-11-20", received_at: NOW, source_time: null, limit_basis: [] }],
  });

  render(<FormulasPage />);
  expect(await screen.findByDisplayValue("均线策略")).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("试算参数 FAST"), { target: { value: "8" } });
  fireEvent.change(screen.getByLabelText("试算参数 SLOW"), { target: { value: "30" } });
  fireEvent.change(screen.getByLabelText("试算证券代码"), { target: { value: "600519" } });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));

  expect(await screen.findByText("1528.45")).toBeInTheDocument();
  expect(screen.getByText("1 · 触发")).toBeInTheDocument();
  expect(trialSpy).toHaveBeenCalledWith(
    expect.objectContaining({
      mode: "security",
      securities: [{ market: "SH", code: "600519" }],
      use: expect.objectContaining({
        outputs: ["快线", "金叉"],
        parameters: { FAST: constantOperand(8), SLOW: constantOperand(30) },
      }),
    }),
  );
});

it("展示语法速查浮层、带行列定位的校验错误，并在保存失败时按同一公式 id 重试", async () => {
  let def = makeDef({
    formula_id: "f-err",
    name: "因子校验",
    text: "值:MA(C,5);",
    parameters: [],
    outputs: [{ name: "值", kind: "number" }],
    archived: false,
  });
  const saveBodies: Definition[] = [];

  vi.spyOn(api, "formulas").mockImplementation(async () => page([def]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue([]);
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));

  vi.spyOn(api, "validateFormula").mockRejectedValue(
    new ApiError(400, { code: "invalid", message: "不支持该函数", line: 1, column: 3 }),
  );
  vi.spyOn(api, "saveFormula").mockImplementation(async (draft) => {
    saveBodies.push(draft);
    if (saveBodies.length === 1) {
      throw new ApiError(503, { code: "read_failed", message: "数据库写入失败" });
    }
    def = draft;
    return { definition: def, affected_entries: [] };
  });

  render(<FormulasPage />);
  expect(await screen.findByDisplayValue("因子校验")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "语法速查" }));
  expect(await screen.findByText("通达信公式子集速查")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("搜索语法速查"), { target: { value: "CROSS" } });
  expect(screen.getByText("A 在末根上穿 B")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: /字段/ }));
  fireEvent.change(screen.getByLabelText("搜索语法速查"), { target: { value: "持仓" } });
  expect(screen.getByText("持仓收益率")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "校验" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("第 1 行第 3 列：不支持该函数");

  fireEvent.change(screen.getByRole("textbox", { name: "公式名称" }), { target: { value: "因子校验-已修" } });
  fireEvent.click(screen.getByRole("button", { name: "保存公式" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("数据库写入失败");

  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  await waitFor(() => expect(saveBodies).toHaveLength(2));
  expect(saveBodies[1]!.formula_id).toBe(saveBodies[0]!.formula_id);
  expect(await screen.findByRole("region", { name: "已保存的入口影响" })).toBeInTheDocument();
});

it("语法速查支持点击直接插入编辑器光标，且支持 Ctrl+S 保存与 Ctrl+Enter 试算快捷键", async () => {
  const def = makeDef({
    formula_id: "f-short",
    name: "快捷工坊",
    text: "均线:",
    parameters: [],
    outputs: [{ name: "均线", kind: "number" }],
    archived: false,
  });
  vi.spyOn(api, "formulas").mockResolvedValue(page([def]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue([]);
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: KLINE_REQ });
  const saveSpy = vi.spyOn(api, "saveFormula").mockImplementation(async (draft) => ({
    definition: draft,
    affected_entries: [],
  }));
  const trialSpy = vi.spyOn(api, "trialFormulaBatch").mockResolvedValue({
    evaluated_at: NOW,
    total: 1,
    succeeded: 1,
    not_computable: 0,
    items: [
      {
        subject: { market: "SH", code: "600000", name: null },
        security_name: null,
        status: "ok",
        outputs: { 均线: 12.34 },
        matched: null,
        inputs: {},
        problem: null,
      },
    ],
    stamps: [],
  });

  render(<FormulasPage />);
  const editor = (await screen.findByRole("textbox", { name: "公式文本" })) as HTMLTextAreaElement;
  editor.setSelectionRange(editor.value.length, editor.value.length);

  fireEvent.click(screen.getByRole("button", { name: "语法速查" }));
  fireEvent.change(await screen.findByLabelText("搜索语法速查"), { target: { value: "MA" } });
  fireEvent.click(screen.getByRole("button", { name: "插入 MA" }));
  expect(editor.value).toBe("均线:MA()");

  fireEvent.change(editor, { target: { value: "均线:MA(C,5);" } });
  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));

  fireEvent.change(screen.getByLabelText("试算证券代码"), { target: { value: "600000" } });
  fireEvent.keyDown(window, { key: "Enter", ctrlKey: true });
  await waitFor(() => expect(trialSpy).toHaveBeenCalledTimes(1));
  expect(await screen.findByText("12.34")).toBeInTheDocument();
});

it("试算与引用卡片按公式依赖自适应：无 K 线公式隐藏周期复权窗口，逐日事件锁定已收盘日线", async () => {
  const turnoverDef = makeDef({
    formula_id: "builtin-turnover-range",
    name: "行情技术 · 换手率",
    text: "实时换手:DYNAINFO(8)/CAPITAL*100;\n末根换手:V/CAPITAL*100;",
    parameters: [],
    outputs: [
      { name: "实时换手", kind: "number", input_requirement: NONE_REQ },
      { name: "末根换手", kind: "number", input_requirement: KLINE_REQ },
    ],
    archived: false,
    builtin: true,
    input_requirement: KLINE_REQ,
  });
  const dragonDef = makeDef({
    formula_id: "builtin-dragon-board",
    name: "行情指标 · 近期龙虎榜",
    text: "上榜次数:COUNT(上榜,DAYS);",
    parameters: [{ name: "DAYS", kind: "integer", default: 10, minimum: 1, maximum: 60 }],
    outputs: [{ name: "上榜次数", kind: "number", input_requirement: DRAGON_REQ }],
    archived: false,
    builtin: true,
    input_requirement: DRAGON_REQ,
  });

  vi.spyOn(api, "formulas").mockResolvedValue(page([boardFilter, turnoverDef, dragonDef]));
  vi.spyOn(api, "workflows").mockResolvedValue(
    page([{ workflow_id: "wf-1", name: "早盘策略", active_revision_id: "rev-1", authorized: false } as never]),
  );
  vi.spyOn(api, "references").mockImplementation(async (fid) => {
    if (fid === boardFilter.formula_id) {
      return page([
        {
          workflow_id: "wf-1",
          revision_id: "rev-1",
          node_id: "n-board",
          context: "candidate",
          use: {
            formula_id: boardFilter.formula_id,
            outputs: [],
            parameters: { STAR: constantOperand(1) },
            inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 120 },
          },
          entries: [],
        },
      ]);
    }
    if (fid === dragonDef.formula_id) {
      return page([
        {
          workflow_id: "wf-1",
          revision_id: "rev-1",
          node_id: "n-dragon",
          context: "candidate",
          use: {
            formula_id: dragonDef.formula_id,
            outputs: ["上榜次数"],
            parameters: { DAYS: constantOperand(10) },
            inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 30 },
          },
          entries: [],
        },
      ]);
    }
    return page([]);
  });
  const trialSpy = vi.spyOn(api, "trialFormulaBatch").mockImplementation(async ({ securities, use }): Promise<BatchTrialResponse> => ({
    evaluated_at: NOW,
    total: 1,
    succeeded: 1,
    not_computable: 0,
    items: [
      {
        subject: securities![0]!,
        security_name: null,
        status: use?.outputs.length ? "ok" : "matched",
        outputs: use?.outputs.length ? Object.fromEntries(use.outputs.map((o) => [o, 2])) : {},
        matched: use?.outputs.length ? null : true,
        inputs: {},
        problem: null,
      },
    ],
    stamps: [{ input_id: "facts", source: "eltdx", trading_date: "2026-11-20", received_at: NOW, source_time: null, limit_basis: [] }],
  }));

  render(<FormulasPage />);

  expect(await screen.findByRole("heading", { name: boardFilter.name })).toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: "试算周期" })).not.toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: "试算复权" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("试算窗口")).not.toBeInTheDocument();
  expect(screen.getByText(/当前输出不依赖 K 线/)).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("试算证券代码"), { target: { value: "600000" } });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));
  expect(await screen.findByText("满足", { exact: true })).toBeInTheDocument();
  expect(await screen.findByText("早盘策略")).toBeInTheDocument();
  expect(screen.queryByText("仅筛选 · 日线")).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /换手率/ }));
  expect(await screen.findByRole("combobox", { name: "试算周期" })).toBeInTheDocument();
  const outputBar = screen.getByRole("group", { name: "试算输出选择" });
  fireEvent.click(within(outputBar).getByRole("button", { name: /末根换手/ }));
  expect(screen.queryByRole("combobox", { name: "试算周期" })).not.toBeInTheDocument();
  expect(screen.getByText(/当前输出不依赖 K 线/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /近期龙虎榜/ }));
  expect(await screen.findByRole("heading", { name: dragonDef.name })).toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "试算周期" })).toBeDisabled();
  expect(screen.queryByRole("combobox", { name: "试算复权" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("含未完成的当前 K 线")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("试算窗口")).not.toBeInTheDocument();
  expect(screen.getByText(/龙虎榜最多 60 日/)).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("试算证券代码"), { target: { value: "600519" } });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));
  await waitFor(() =>
    expect(trialSpy).toHaveBeenLastCalledWith(
      expect.objectContaining({
        use: expect.objectContaining({
          inputs: { period: "day", adjustment: "none", include_in_progress: false, window: null },
        }),
      }),
    ),
  );
  expect(await screen.findByText("上榜次数 · 已收盘日线")).toBeInTheDocument();
});

it("试算面板支持场内 ETF 单股与股基混排集合输入并拦截范围外代码", async () => {
  const closeDef = makeDef({
    formula_id: "f-close",
    name: "收盘价",
    text: "价:C;",
    parameters: [],
    outputs: [{ name: "价", kind: "number" }],
    archived: false,
  });
  vi.spyOn(api, "formulas").mockResolvedValue(page([closeDef]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: KLINE_REQ });
  const trialSpy = vi.spyOn(api, "trialFormulaBatch").mockResolvedValue({
    evaluated_at: NOW,
    reference_security: null,
    total: 1,
    succeeded: 1,
    not_computable: 0,
    items: [
      {
        subject: { market: "SZ", code: "159915", name: "创业板ETF" },
        security_name: "创业板ETF",
        status: "ok",
        inputs: { 收盘价: 2.135 },
        outputs: { 价: 2.135 },
        matched: null,
        problem: null,
      },
    ],
    stamps: [],
  });

  render(<FormulasPage />);
  expect(await screen.findByDisplayValue("收盘价")).toBeInTheDocument();

  const codeInput = screen.getByLabelText("试算证券代码");
  fireEvent.change(codeInput, { target: { value: "510301" } });
  expect(screen.getByRole("button", { name: "试算" })).toBeDisabled();

  fireEvent.change(codeInput, { target: { value: "159915" } });
  expect(screen.getByRole("button", { name: "试算" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "试算" }));
  await waitFor(() =>
    expect(trialSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        mode: "security",
        securities: [{ market: "SZ", code: "159915" }],
      }),
    ),
  );

  fireEvent.click(screen.getByRole("button", { name: "批量集合" }));
  const listInput = screen.getByLabelText("批量试算证券列表");
  fireEvent.change(listInput, { target: { value: "600519, 510300, 159915, SH.000300" } });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));
  await waitFor(() =>
    expect(trialSpy).toHaveBeenLastCalledWith(
      expect.objectContaining({
        mode: "collection",
        securities: [
          { market: "SH", code: "600519" },
          { market: "SH", code: "510300" },
          { market: "SZ", code: "159915" },
          { market: "SH", code: "000300" },
        ],
      }),
    ),
  );
});

it("语法速查按函数与字段分类检索并插入 DYNAINFO、FINANCE、ZTPRICE 与折溢价率", async () => {
  const etfDef = makeDef({
    formula_id: "f-etf-edit",
    name: "ETF筛选",
    text: "结果:",
    parameters: [],
    outputs: [{ name: "结果", kind: "signal" }],
    archived: false,
  });
  vi.spyOn(api, "formulas").mockResolvedValue(page([etfDef]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: KLINE_REQ });

  render(<FormulasPage />);
  expect(await screen.findByDisplayValue("ETF筛选")).toBeInTheDocument();

  const editor = (await screen.findByRole("textbox", { name: "公式文本" })) as HTMLTextAreaElement;
  editor.setSelectionRange(editor.value.length, editor.value.length);

  fireEvent.click(screen.getByRole("button", { name: "语法速查" }));
  const search = await screen.findByLabelText("搜索语法速查");

  fireEvent.change(search, { target: { value: "参考净值" } });
  expect(await screen.findByRole("button", { name: "插入 DYNAINFO" })).toBeInTheDocument();

  fireEvent.change(search, { target: { value: "品种类型" } });
  expect(await screen.findByRole("button", { name: "插入 FINANCE" })).toBeInTheDocument();

  fireEvent.change(search, { target: { value: "ZTPRICE" } });
  expect(await screen.findByRole("button", { name: "插入 ZTPRICE" })).toBeInTheDocument();

  fireEvent.click(await screen.findByRole("tab", { name: /字段/ }));
  fireEvent.change(search, { target: { value: "DYNAINFO" } });
  expect(screen.queryByRole("button", { name: /插入 DYNAINFO/ })).not.toBeInTheDocument();

  fireEvent.change(search, { target: { value: "折价率" } });
  const premBtn = await screen.findByRole("button", { name: "插入 折溢价率" });
  fireEvent.click(premBtn);

  expect(editor.value).toContain("折溢价率");
});

it("校验通过但保存遇到引用冲突时撤销校验通过态、展示工作流跳转链接，继续编辑后清除过期报错", async () => {
  const def = makeDef({
    formula_id: "f-ref-conflict",
    name: "红利低波评分",
    text: "评分:C;\n子项:O;",
    parameters: [],
    outputs: [
      { name: "评分", kind: "number" },
      { name: "子项", kind: "number" },
    ],
    archived: false,
  });
  vi.spyOn(api, "formulas").mockResolvedValue(page([def]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue([]);
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: KLINE_REQ });
  vi.spyOn(api, "saveFormula").mockRejectedValue(
    new ApiError(409, {
      code: "reference_conflict",
      message: "工作流「红利高抛低吸」节点 sort1 引用冲突：缺少输出 子项",
      formula_id: def.formula_id,
      output: "子项",
      workflow_id: "wf-dividend",
      node_id: "sort1",
    }),
  );

  render(<FormulasPage />);
  const editor = (await screen.findByRole("textbox", { name: "公式文本" })) as HTMLTextAreaElement;

  fireEvent.change(editor, { target: { value: "评分:C;" } });
  fireEvent.click(screen.getByRole("button", { name: "校验" }));
  expect(await screen.findByText("校验通过，可保存")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "保存公式" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("工作流「红利高抛低吸」节点 sort1 引用冲突：缺少输出 子项");
  expect(alert).not.toHaveTextContent("第 1 行");
  expect(within(alert).getByRole("link", { name: "查看工作流" })).toHaveAttribute("href", "/#/workflows/wf-dividend");
  expect(screen.queryByText("校验通过，可保存")).not.toBeInTheDocument();
  expect(screen.getByText("与现有工作流引用冲突，保存未生效")).toBeInTheDocument();
  expect(editor).not.toHaveAttribute("aria-invalid", "true");

  fireEvent.change(editor, { target: { value: "评分:C;\n子项:L;" } });
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "保存公式" })).toBeEnabled();
});

it("工作流引用卡片展示服务端总数并支持切换每页条数与页码直跳", async () => {
  const user = userEvent.setup();
  const reveal = mockIntersectionObserver();
  const refsSpy = vi.spyOn(api, "references").mockImplementation(async (_fid, { offset = 0, limit = 20 }) => {
    const total = 45;
    const count = Math.max(0, Math.min(limit, total - offset));
    return {
      items: Array.from({ length: count }, (_, idx) => ({
        workflow_id: `wf-${offset + idx + 1}`,
        revision_id: `rev-${offset + idx + 1}`,
        node_id: `node-${offset + idx + 1}`,
        context: "candidate" as const,
        use: {
          formula_id: "f-paged",
          outputs: ["评分"],
          parameters: {},
          inputs: { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 60 },
        },
        entries: [],
      })),
      total,
      refreshed_at: NOW,
    };
  });
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));

  render(<ReferencesCard formulaId="f-paged" />);
  reveal(screen.getByRole("heading", { name: /工作流引用/ }));

  expect(await screen.findByText(/node-1$/)).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: /工作流引用\s*45/ })).toBeInTheDocument();
  expect(refsSpy).toHaveBeenLastCalledWith(
    "f-paged",
    { offset: 0, limit: 20, order: "asc" },
    expect.any(AbortSignal),
  );

  const jump = screen.getByLabelText("跳转页码");
  fireEvent.change(jump, { target: { value: "2" } });
  fireEvent.keyDown(jump, { key: "Enter" });
  await waitFor(() =>
    expect(refsSpy).toHaveBeenLastCalledWith(
      "f-paged",
      { offset: 20, limit: 20, order: "asc" },
      expect.any(AbortSignal),
    ),
  );
  expect(await screen.findByText(/node-21$/)).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "当前顺序，点击切换为倒序" }));
  await waitFor(() =>
    expect(refsSpy).toHaveBeenLastCalledWith(
      "f-paged",
      { offset: 0, limit: 20, order: "desc" },
      expect.any(AbortSignal),
    ),
  );

  await user.click(screen.getByRole("combobox", { name: "每页条数" }));
  await user.click(await screen.findByRole("option", { name: "50 条/页" }));
  await waitFor(() =>
    expect(refsSpy).toHaveBeenLastCalledWith(
      "f-paged",
      { offset: 0, limit: 50, order: "desc" },
      expect.any(AbortSignal),
    ),
  );
  expect(await screen.findByText(/node-45$/)).toBeInTheDocument();
});

it("窄屏（<900px）支持公式列表与编辑器单栏切换、未保存返回拦截及宽转窄保持编辑态", async () => {
  const first = makeDef({
    formula_id: "f-narrow-1",
    name: "窄屏公式甲",
    text: "甲:C;",
    parameters: [],
    outputs: [{ name: "甲", kind: "number" }],
    archived: false,
  });
  const second = makeDef({
    formula_id: "f-narrow-2",
    name: "窄屏公式乙",
    text: "乙:O;",
    parameters: [],
    outputs: [{ name: "乙", kind: "number" }],
    archived: false,
  });
  vi.spyOn(api, "formulas").mockResolvedValue(page([first, second]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true, input_requirement: KLINE_REQ });

  let isCompact = true;
  const listeners = new Set<(event: MediaQueryListEvent) => void>();
  const originalMatchMedia = window.matchMedia;
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    get matches() {
      return query.includes("899px") && isCompact;
    },
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: (_type: string, cb: EventListenerOrEventListenerObject) => {
      if (typeof cb === "function" && query.includes("899px")) {
        listeners.add(cb as (event: MediaQueryListEvent) => void);
      }
    },
    removeEventListener: (_type: string, cb: EventListenerOrEventListenerObject) => {
      if (typeof cb === "function") listeners.delete(cb as (event: MediaQueryListEvent) => void);
    },
    dispatchEvent: vi.fn(),
  }));

  try {
    window.history.replaceState(null, "", "#/formulas");
    render(<FormulasPage />);

    expect(await screen.findByRole("button", { name: /窄屏公式甲/ })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "公式名称" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /窄屏公式甲/ }));
    expect(await screen.findByDisplayValue("窄屏公式甲")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /窄屏公式乙/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "返回公式列表" })).toBeInTheDocument();

    fireEvent.change(screen.getByRole("textbox", { name: "公式名称" }), { target: { value: "窄屏公式甲-改" } });
    fireEvent.click(screen.getByRole("button", { name: "返回公式列表" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("放弃当前未保存的修改？")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "继续编辑" }));
    expect(screen.getByDisplayValue("窄屏公式甲-改")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "返回公式列表" }));
    const dialogConfirm = await screen.findByRole("alertdialog");
    fireEvent.click(within(dialogConfirm).getByRole("button", { name: "放弃并返回" }));
    expect(await screen.findByRole("button", { name: /窄屏公式乙/ })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "公式名称" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /新建/ }));
    expect(await screen.findByRole("textbox", { name: "公式名称" })).toHaveValue("");

    act(() => {
      isCompact = false;
      for (const cb of listeners) cb({ matches: false } as MediaQueryListEvent);
    });
    expect(await screen.findByRole("button", { name: /窄屏公式乙/ })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "公式名称" })).toBeInTheDocument();

    act(() => {
      isCompact = true;
      for (const cb of listeners) cb({ matches: true } as MediaQueryListEvent);
    });
    expect(screen.getByRole("button", { name: "返回公式列表" })).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "公式名称" })).toBeInTheDocument();
  } finally {
    window.matchMedia = originalMatchMedia;
  }
});

it("单份持仓试算支持下拉选择交易单元与一键填入当前持仓，结果展示单元名称", async () => {
  const def = makeDef({
    formula_id: "f-holding",
    name: "持仓评分",
    text: "综合评分:C;",
    parameters: [],
    outputs: [{ name: "综合评分", kind: "number" }],
    archived: false,
  });
  const archivedUnit: Unit = {
    unit_id: "u-old",
    config: { name: "历史旧仓", max_holdings: 3, max_single_position_pct: null, base_position_limit_pct: "1" },
    archived: true,
    cash: "0",
    reserved_cash: "0",
    environment: "live",
    submission_paused: false,
    occupied_holding_quota: 0,
    blockers: [],
  };
  const liveUnit: Unit = {
    unit_id: "u-live",
    config: { name: "红利主仓", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
    archived: false,
    cash: "50000",
    reserved_cash: "0",
    environment: "live",
    submission_paused: false,
    occupied_holding_quota: 1,
    blockers: [],
  };
  const simUnit: Unit = {
    unit_id: "u-sim",
    config: { name: "模拟轮动", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
    archived: false,
    cash: "100000",
    reserved_cash: "0",
    environment: "simulated",
    submission_paused: false,
    occupied_holding_quota: 1,
    blockers: [],
  };
  const livePositions: Position[] = [
    {
      position: { unit_id: "u-live", security: { market: "SH", code: "600519", name: "贵州茅台" } },
      shares: 100,
      sellable_shares: 100,
      reserved_shares: 0,
      cost_price: "1500.00",
    },
  ];
  const simPositions: Position[] = [
    {
      position: { unit_id: "u-sim", security: { market: "SZ", code: "159915", name: "创业板ETF" } },
      shares: 2000,
      sellable_shares: 2000,
      reserved_shares: 0,
      cost_price: "2.10",
    },
  ];

  vi.spyOn(api, "formulas").mockResolvedValue(page([def]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  const unitsSpy = vi.spyOn(api, "units").mockResolvedValue(page([archivedUnit, liveUnit, simUnit]));
  const positionsSpy = vi.spyOn(api, "positions").mockImplementation(async ({ unit_id }) => {
    if (unit_id === "u-live") return page(livePositions);
    if (unit_id === "u-sim") return page(simPositions);
    return page([]);
  });
  const trialSpy = vi.spyOn(api, "trialFormulaBatch").mockResolvedValue({
    evaluated_at: NOW,
    reference_security: null,
    total: 1,
    succeeded: 1,
    not_computable: 0,
    items: [
      {
        subject: { unit_id: "u-sim", security: { market: "SZ", code: "159915", name: "创业板ETF" } },
        security_name: "创业板ETF",
        status: "ok",
        inputs: {},
        outputs: { 综合评分: 88.5 },
        matched: null,
        problem: null,
      },
    ],
    stamps: [],
  });

  render(<FormulasPage />);
  expect(await screen.findByDisplayValue("持仓评分")).toBeInTheDocument();
  expect(unitsSpy).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "单份持仓" }));
  const unitTrigger = await screen.findByRole("combobox", { name: "试算交易单元" });
  await waitFor(() => expect(unitTrigger).toHaveTextContent("红利主仓（实盘）"));

  const liveHoldingButton = await screen.findByRole("button", { name: /贵州茅台\s*600519/ });
  fireEvent.click(liveHoldingButton);
  expect(screen.getByLabelText("试算证券代码")).toHaveValue("600519");

  await selectOption(unitTrigger, "模拟轮动（模拟）");
  await waitFor(() => expect(positionsSpy).toHaveBeenCalledWith({ unit_id: "u-sim", limit: 50 }, expect.any(AbortSignal)));

  const simHoldingButton = await screen.findByRole("button", { name: /创业板ETF\s*159915/ });
  fireEvent.click(simHoldingButton);
  expect(screen.getByLabelText("试算证券代码")).toHaveValue("159915");
  expect(screen.getByRole("combobox", { name: "交易所" })).toHaveTextContent("SZ");

  fireEvent.click(screen.getByRole("button", { name: "试算" }));
  await waitFor(() =>
    expect(trialSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        mode: "holding",
        securities: [],
        positions: [{ unit_id: "u-sim", security: { market: "SZ", code: "159915" } }],
      }),
    ),
  );
  expect(await screen.findByText(/SZ\.159915 创业板ETF · 模拟轮动/)).toBeInTheDocument();
  expect(screen.getByText("88.5")).toBeInTheDocument();
});

it("尚无交易单元时，单份持仓试算禁用下拉与试算按钮并提示创建交易单元", async () => {
  const def = makeDef({
    formula_id: "f-holding-empty",
    name: "持仓检测",
    text: "评分:C;",
    parameters: [],
    outputs: [{ name: "评分", kind: "number" }],
    archived: false,
  });
  vi.spyOn(api, "formulas").mockResolvedValue(page([def]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  vi.spyOn(api, "units").mockResolvedValue(page([]));

  render(<FormulasPage />);
  expect(await screen.findByDisplayValue("持仓检测")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "单份持仓" }));
  expect(await screen.findByText("暂无可选交易单元，请先创建交易单元后再试算")).toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "试算交易单元" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "试算" })).toBeDisabled();
});
