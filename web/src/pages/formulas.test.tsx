import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithRouter as render, startAt } from "@/test/router";
import { afterEach, expect, it, vi } from "vitest";

import { ApiError } from "@/api/client";
import { api, type Definition, type EntryImpact, type Preset, type TrialValue } from "@/api/resources";
import { toast } from "@/components/ui/toast";
import { UnsavedGuardProvider } from "@/hooks/use-unsaved-guard";
import { mockIntersectionObserver } from "@/test/intersection";

import { FormulasPage } from "./formulas";

const NOW = "2026-11-20T10:00:00+08:00";
const page = <T,>(items: T[]) => ({ items, total: items.length, refreshed_at: NOW });

startAt("/formulas");
afterEach(() => {
  cleanup();
  toast.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it("公式选择同步深链，浏览器返回与前进均保留未确认放弃的草稿", async () => {
  const first: Definition = { formula_id: "first", name: "公式一", text: "值:1;", parameters: [],
    outputs: [{ name: "值", kind: "number" }], archived: false };
  const second = { ...first, formula_id: "second", name: "公式二" };
  vi.spyOn(api, "formulas").mockResolvedValue(page([first, second]));
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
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
  let definition: Definition = {
    formula_id: "price",
    name: "观察值",
    text: "值:1;",
    outputs: [{ name: "值", kind: "number" }],
    parameters: [],
    archived: false,
  };
  const entries: EntryImpact[] = [
    { workflow_id: "first", workflow_name: "早盘", entry_id: "e", entry_name: "选股", change: "updated" },
    { workflow_id: "second", workflow_name: "盘中", entry_id: "e", entry_name: "检查", change: "updated" },
  ];
  vi.spyOn(api, "formulas").mockImplementation(async () => page([definition]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue(entries);
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  const save = vi.spyOn(api, "saveFormula").mockImplementation(async (draft) => {
    definition = draft;
    return { definition, affected_entries: [entries[0]] };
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
  const customDef: Definition = {
    formula_id: "f-custom-1",
    name: "放量突破",
    text: "放量:V>MA(V,N)*2;",
    parameters: [{ name: "N", kind: "integer", default: 10, minimum: 2, maximum: 60 }],
    outputs: [{ name: "放量", kind: "signal" }],
    archived: false,
  };
  const builtinDef: Definition = {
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
  };
  const archivedDef: Definition = {
    formula_id: "f-archived-1",
    name: "旧版回撤",
    text: "回撤:C/HHV(C,20);",
    parameters: [],
    outputs: [{ name: "回撤", kind: "number" }],
    archived: true,
  };

  vi.spyOn(api, "formulas").mockResolvedValue(page([customDef, builtinDef, archivedDef]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));

  render(<FormulasPage />);

  // 默认显示可用公式（2 个），已归档不混入可用列表
  expect(await screen.findByDisplayValue("放量突破")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /旧版回撤/ })).not.toBeInTheDocument();

  // 按输出名或参数名搜索
  const searchInput = screen.getByLabelText("搜索公式");
  fireEvent.change(searchInput, { target: { value: "SLOW" } });
  expect(screen.getByRole("button", { name: /双均线金叉/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /放量突破/ })).not.toBeInTheDocument();

  fireEvent.change(searchInput, { target: { value: "不存在的关键字" } });
  expect(screen.getByText("没有匹配的公式")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "清空搜索" }));

  // 切换到已归档标签页查看归档公式
  fireEvent.click(screen.getByRole("tab", { name: /已归档/ }));
  expect(screen.getByRole("button", { name: /旧版回撤/ })).toBeInTheDocument();

  // 切到内置标签页并复制为新公式（只读说明收进「内置 · 只读」徽标提示，不重复出现第二个复制按钮）
  fireEvent.click(screen.getByRole("tab", { name: /内置/ }));
  fireEvent.click(screen.getByRole("button", { name: /双均线金叉/ }));
  expect(await screen.findByText("内置 · 只读")).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "复制为新公式" })).toHaveLength(1);

  fireEvent.click(screen.getByRole("button", { name: "复制为新公式" }));
  expect(await screen.findByDisplayValue("双均线金叉 副本")).toBeInTheDocument();
  expect(screen.getAllByText("未保存").length).toBeGreaterThanOrEqual(1);
});

const boardFilter: Definition = {
  formula_id: "builtin-exclude-board",
  name: "基础筛选 · 板块排除",
  text: "科创板:=CODELIKE('688');\nNOT(科创板 AND STAR=1);",
  parameters: [{ name: "STAR", kind: "integer", default: 1, minimum: 0, maximum: 1 }],
  outputs: [],
  archived: false,
};

it.each(["参数预设", "试算参数"])("%s 可见时才读取共享预设，引用为空时不读取工作流", async (entry) => {
  const reveal = mockIntersectionObserver();
  const preset: Preset = {
    preset_id: "include-star",
    formula_id: boardFilter.formula_id,
    name: "含科创板",
    parameters: { STAR: 0 },
  };
  vi.spyOn(api, "formulas").mockResolvedValue(page([boardFilter]));
  const presets = vi.spyOn(api, "presets").mockResolvedValue(page([preset]));
  const references = vi.spyOn(api, "references").mockResolvedValue(page([]));
  const workflows = vi.spyOn(api, "workflows").mockResolvedValue(page([]));

  render(<FormulasPage />);
  expect(await screen.findByRole("textbox", { name: "公式文本" })).toBeInTheDocument();
  expect(screen.getByLabelText("试算参数 STAR")).toHaveValue("1");
  expect(presets).not.toHaveBeenCalled();
  expect(references).not.toHaveBeenCalled();
  expect(workflows).not.toHaveBeenCalled();

  const presetsHeading = screen.getByRole("heading", { name: "参数预设 —" });
  reveal(entry === "参数预设" ? presetsHeading : screen.getByText(entry));
  expect(await screen.findByRole("button", { name: "填入试算" })).toBeInTheDocument();
  expect(presets).toHaveBeenCalledTimes(1);
  fireEvent.click(screen.getByRole("button", { name: preset.name }));
  expect(screen.getByLabelText("试算参数 STAR")).toHaveValue("0");
  expect(references).not.toHaveBeenCalled();

  reveal(screen.getByRole("heading", { name: "工作流引用 —" }));
  expect(await screen.findByText("暂无工作流引用")).toBeInTheDocument();
  expect(references).toHaveBeenCalledTimes(1);
  expect(workflows).not.toHaveBeenCalled();
});

it("仅筛选内置公式可只读试算，按是否通过展示结果和输入依据", async () => {
  vi.spyOn(api, "formulas").mockResolvedValue(page([boardFilter]));
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  const trial = vi.spyOn(api, "trialFormula").mockImplementation(async ({ use, subject }) => ({
    outputs: {},
    matched: "code" in subject && subject.code === "600000",
    use,
    inputs: [{ input_id: "facts", source: "行情甲", trading_date: "2026-11-20", received_at: NOW, source_time: null, limit_basis: [] }],
  }));

  render(<FormulasPage />);
  expect(await screen.findByRole("heading", { name: boardFilter.name })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /板块排除.*仅筛选/ })).toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "公式文本" })).toHaveAttribute("readonly");
  expect(screen.queryByRole("toolbar", { name: "试算输出选择" })).not.toBeInTheDocument();
  expect(screen.queryByText(/公式至少需要一个输出/)).not.toBeInTheDocument();

  const code = screen.getByLabelText("试算证券代码");
  fireEvent.change(code, { target: { value: "688001" } });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));
  expect(await screen.findByText("不通过")).toBeInTheDocument();
  expect(screen.getByText("来源 行情甲 2026-11-20")).toBeInTheDocument();
  expect(trial).toHaveBeenLastCalledWith({
    definition: boardFilter,
    use: {
      formula_id: boardFilter.formula_id,
      outputs: [],
      parameters: { STAR: 1 },
      inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 120 },
    },
    subject: { market: "SH", code: "688001" },
  });

  fireEvent.change(code, { target: { value: "600000" } });
  fireEvent.keyDown(window, { key: "Enter", ctrlKey: true });
  expect(await screen.findByText("通过", { exact: true })).toBeInTheDocument();
  expect(screen.queryByText("不通过")).not.toBeInTheDocument();
});

it("复制后的仅筛选公式保持无命名输出，可编辑、校验和保存", async () => {
  let custom: Definition | undefined;
  vi.spyOn(api, "formulas").mockImplementation(async () => page(custom ? [boardFilter, custom] : [boardFilter]));
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  const validate = vi.spyOn(api, "validateFormula").mockResolvedValue({ valid: true });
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

  // 未命名表达式仍可作为旧式命名输出使用；切回仅筛选时不生成「结果」。
  fireEvent.click(filterMode);
  expect(within(screen.getByRole("group", { name: "试算输出选择" })).getByRole("button", { name: /结果/ })).toBeInTheDocument();
  fireEvent.click(filterMode);
  expect(screen.queryByRole("group", { name: "试算输出选择" })).not.toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("试算证券代码"), { target: { value: "600000" } });
  for (const text of ["条件:=1;", "条件:1; 0;", "1; 0;", "1; 条件:=0;"]) {
    fireEvent.change(editor, { target: { value: text } });
    expect(saveButton).toBeDisabled();
    expect(screen.getByRole("button", { name: "校验" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "试算" })).toBeDisabled();
  }

  const text = `${boardFilter.text.slice(0, -1)} AND NOT(CODELIKE('30'));`;
  fireEvent.change(editor, { target: { value: text } });
  const expected = { name: `${boardFilter.name} 副本`, text, outputs: [], parameters: boardFilter.parameters };
  fireEvent.click(screen.getByRole("button", { name: "校验" }));
  await waitFor(() => expect(validate).toHaveBeenCalledWith(expect.objectContaining(expected)));
  fireEvent.click(saveButton);
  await waitFor(() => expect(save).toHaveBeenCalledWith(expect.objectContaining(expected)));
  expect(save.mock.calls[0][0].formula_id).not.toBe(boardFilter.formula_id);
  expect(await screen.findByRole("button", { name: /板块排除 副本.*仅筛选/ })).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "仅筛选" })).toBeChecked();
});

it("未保存切换时通过 ConfirmDialog 拦截，归档通过更多菜单与 ConfirmDialog 执行（不使用 window.confirm）", async () => {
  let alpha: Definition = {
    formula_id: "f-alpha",
    name: "动量主信号",
    text: "动量:C/REF(C,5);",
    parameters: [],
    outputs: [{ name: "动量", kind: "number" }],
    archived: false,
  };
  const beta: Definition = {
    formula_id: "f-beta",
    name: "成交额排名",
    text: "成交额:AMOUNT;",
    parameters: [],
    outputs: [{ name: "成交额", kind: "number" }],
    archived: false,
  };

  const confirmSpy = vi.spyOn(window, "confirm");
  vi.spyOn(api, "formulas").mockImplementation(async () => page([alpha, beta]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue([]);
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  const archiveSpy = vi.spyOn(api, "archiveFormula").mockImplementation(async () => {
    alpha = { ...alpha, archived: true };
    return alpha;
  });

  render(<FormulasPage />);

  const nameInput = await screen.findByRole("textbox", { name: "公式名称" });
  fireEvent.change(nameInput, { target: { value: "动量主信号-草稿" } });

  // 有未保存修改时点击另一条公式，应弹出非阻塞确认窗
  fireEvent.click(screen.getByRole("button", { name: /成交额排名/ }));
  const leaveDialog = await screen.findByRole("alertdialog");
  expect(within(leaveDialog).getByText("放弃当前未保存的修改？")).toBeInTheDocument();
  fireEvent.click(within(leaveDialog).getByRole("button", { name: "继续编辑" }));
  expect(screen.getByDisplayValue("动量主信号-草稿")).toBeInTheDocument();

  // 点击还原恢复初始内容
  fireEvent.click(screen.getByRole("button", { name: "还原" }));
  expect(screen.getByDisplayValue("动量主信号")).toBeInTheDocument();

  // 打开「更多操作」下拉菜单 -> 归档公式 -> ConfirmDialog 确认
  const moreTrigger = screen.getByRole("button", { name: "更多操作" });
  fireEvent.click(moreTrigger);
  const archiveMenuItem = await screen.findByRole("menuitem", { name: "归档公式" });
  fireEvent.click(archiveMenuItem);

  const archiveDialog = await screen.findByRole("alertdialog");
  expect(within(archiveDialog).getByText("归档公式「动量主信号」？")).toBeInTheDocument();
  expect(confirmSpy).not.toHaveBeenCalled();

  fireEvent.click(within(archiveDialog).getByRole("button", { name: "确认归档" }));
  await waitFor(() => expect(archiveSpy).toHaveBeenCalledWith("f-alpha"));
  // 归档后当前视图自动切换到下一条可用公式，且已归档标签页中可查阅该公式的只读状态
  expect(await screen.findByDisplayValue("成交额排名")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: /已归档/ }));
  fireEvent.click(await screen.findByRole("button", { name: /动量主信号/ }));
  expect(await screen.findByRole("heading", { name: "动量主信号" })).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "公式名称" })).not.toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "复制为新公式" })).toHaveLength(1);
});

it("在弹窗中新增参数预设并处理失败重试、套用到多输出试算、以及确认删除预设", async () => {
  const def: Definition = {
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
  };
  let presetItems: Preset[] = [];
  const presetSaves: Preset[] = [];

  const confirmSpy = vi.spyOn(window, "confirm");
  vi.spyOn(api, "formulas").mockResolvedValue(page([def]));
  vi.spyOn(api, "presets").mockImplementation(async () => page(presetItems));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));

  vi.spyOn(api, "savePreset").mockImplementation(async (body) => {
    presetSaves.push(body);
    if (presetSaves.length === 1) {
      throw new ApiError(503, { code: "read_failed", message: "数据库写入失败" });
    }
    presetItems = [body];
    return body;
  });
  const deletePresetSpy = vi.spyOn(api, "deletePreset").mockImplementation(async (_fid, pid) => {
    const removed = presetItems.find((p) => p.preset_id === pid)!;
    presetItems = presetItems.filter((p) => p.preset_id !== pid);
    return removed;
  });
  const trialSpy = vi.spyOn(api, "trialFormula").mockResolvedValue({
    outputs: { 快线: 1528.45, 金叉: 1 },
    use: {
      formula_id: "f-cross",
      outputs: ["快线", "金叉"],
      parameters: { FAST: 8, SLOW: 30 },
      inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 120 },
    },
    inputs: [{ source: "eltdx", trading_date: "2026-11-20", kind: "bars", fetched_at: NOW }],
  } as unknown as TrialValue);

  render(<FormulasPage />);
  expect(await screen.findByDisplayValue("均线策略")).toBeInTheDocument();

  // 打开新增预设弹窗
  fireEvent.click(screen.getAllByRole("button", { name: "新增预设" })[0]);
  const dialog = await screen.findByRole("dialog");
  fireEvent.change(within(dialog).getByLabelText("预设名称"), { target: { value: "短线灵敏" } });

  // 越界参数时底部直接显示原因
  const fastInput = within(dialog).getByLabelText("预设参数 FAST");
  fireEvent.change(fastInput, { target: { value: "999" } });
  expect(within(dialog).getByText("参数「FAST」需在 1–60 范围内")).toBeInTheDocument();

  fireEvent.change(fastInput, { target: { value: "8" } });
  fireEvent.change(within(dialog).getByLabelText("预设参数 SLOW"), { target: { value: "30" } });

  // 第一次保存失败，重试沿用同一 preset_id（PUT 按资源 id 幂等）
  fireEvent.click(within(dialog).getByRole("button", { name: "保存预设" }));
  expect(await within(dialog).findByRole("alert")).toHaveTextContent("数据库写入失败");
  fireEvent.click(within(dialog).getByRole("button", { name: "重试" }));

  await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  expect(presetSaves).toHaveLength(2);
  expect(presetSaves[1].preset_id).toBe(presetSaves[0].preset_id);

  // 预设卡片与试算快捷芯片中均展示新建的预设，并可一键填入试算
  expect((await screen.findAllByText("短线灵敏")).length).toBeGreaterThanOrEqual(2);
  fireEvent.click(screen.getByRole("button", { name: "填入试算" }));
  expect(screen.getByLabelText("试算参数 FAST")).toHaveValue("8");
  expect(screen.getByLabelText("试算参数 SLOW")).toHaveValue("30");

  // 填写证券代码并执行多输出试算
  fireEvent.change(screen.getByLabelText("试算证券代码"), { target: { value: "600519" } });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));

  expect(await screen.findByText("1528.45")).toBeInTheDocument();
  expect(screen.getByText("1 · 触发")).toBeInTheDocument();
  expect(trialSpy).toHaveBeenCalledWith(
    expect.objectContaining({
      use: expect.objectContaining({
        outputs: ["快线", "金叉"],
        parameters: { FAST: 8, SLOW: 30 },
      }),
      subject: { market: "SH", code: "600519" },
    }),
  );

  // 删除预设使用 ConfirmDialog，不调用 window.confirm
  fireEvent.click(screen.getByRole("button", { name: "删除预设 短线灵敏" }));
  const delDialog = await screen.findByRole("alertdialog");
  expect(within(delDialog).getByText("删除参数预设「短线灵敏」？")).toBeInTheDocument();
  expect(confirmSpy).not.toHaveBeenCalled();

  fireEvent.click(within(delDialog).getByRole("button", { name: "确认删除" }));
  await waitFor(() => expect(deletePresetSpy).toHaveBeenCalledTimes(1));
  expect(await screen.findByText("尚无参数预设")).toBeInTheDocument();
});

it("展示语法速查浮层、带行列定位的校验错误，并在保存失败时按同一公式 id 重试", async () => {
  let def: Definition = {
    formula_id: "f-err",
    name: "因子校验",
    text: "值:MA(C,5);",
    parameters: [],
    outputs: [{ name: "值", kind: "number" }],
    archived: false,
  };
  const saveBodies: Definition[] = [];

  vi.spyOn(api, "formulas").mockImplementation(async () => page([def]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue([]);
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));

  vi.spyOn(api, "validateFormula").mockRejectedValueOnce(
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

  // 打开语法速查浮层，搜索内置函数与切换字段标签
  fireEvent.click(screen.getByRole("button", { name: "语法速查" }));
  expect(await screen.findByText("通达信公式子集速查")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("搜索语法速查"), { target: { value: "CROSS" } });
  expect(screen.getByText("A 在末根上穿 B")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: /字段/ }));
  fireEvent.change(screen.getByLabelText("搜索语法速查"), { target: { value: "持仓" } });
  expect(screen.getByText("持仓收益率")).toBeInTheDocument();

  // 触发服务端校验错误（含行列定位）
  fireEvent.click(screen.getByRole("button", { name: "校验" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("第 1 行第 3 列：不支持该函数");

  // 修改名称后保存失败 -> 按同一公式 id 重试成功
  fireEvent.change(screen.getByRole("textbox", { name: "公式名称" }), { target: { value: "因子校验-已修" } });
  fireEvent.click(screen.getByRole("button", { name: "保存公式" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("数据库写入失败");

  fireEvent.click(screen.getByRole("button", { name: "重试" }));
  await waitFor(() => expect(saveBodies).toHaveLength(2));
  expect(saveBodies[1].formula_id).toBe(saveBodies[0].formula_id);
  expect(await screen.findByRole("region", { name: "已保存的入口影响" })).toBeInTheDocument();
});

it("语法速查支持点击直接插入编辑器光标，且支持 Ctrl+S 保存与 Ctrl+Enter 试算快捷键", async () => {
  const def: Definition = {
    formula_id: "f-short",
    name: "快捷工坊",
    text: "均线:",
    parameters: [],
    outputs: [{ name: "均线", kind: "number" }],
    archived: false,
  };
  vi.spyOn(api, "formulas").mockResolvedValue(page([def]));
  vi.spyOn(api, "formulaImpact").mockResolvedValue([]);
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
  vi.spyOn(api, "references").mockResolvedValue(page([]));
  vi.spyOn(api, "workflows").mockResolvedValue(page([]));
  const saveSpy = vi.spyOn(api, "saveFormula").mockImplementation(async (draft) => ({
    definition: draft,
    affected_entries: [],
  }));
  const trialSpy = vi.spyOn(api, "trialFormula").mockResolvedValue({
    use: {
      formula_id: "f-short",
      outputs: ["均线"],
      parameters: {},
      inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 120 },
    },
    inputs: [],
    outputs: { 均线: 12.34 },
  } satisfies TrialValue);

  render(<FormulasPage />);
  const editor = (await screen.findByRole("textbox", { name: "公式文本" })) as HTMLTextAreaElement;
  editor.setSelectionRange(editor.value.length, editor.value.length);

  // 打开语法速查并点击 MA 函数直接插入到光标末尾
  fireEvent.click(screen.getByRole("button", { name: "语法速查" }));
  fireEvent.change(await screen.findByLabelText("搜索语法速查"), { target: { value: "MA" } });
  fireEvent.click(screen.getByRole("button", { name: "插入 MA" }));
  expect(editor.value).toBe("均线:MA()");

  // 补齐表达式后按 Ctrl+S 触发保存
  fireEvent.change(editor, { target: { value: "均线:MA(C,5);" } });
  fireEvent.keyDown(window, { key: "s", ctrlKey: true });
  await waitFor(() => expect(saveSpy).toHaveBeenCalledTimes(1));

  // 填写证券代码后按 Ctrl+Enter 触发试算
  fireEvent.change(screen.getByLabelText("试算证券代码"), { target: { value: "600000" } });
  fireEvent.keyDown(window, { key: "Enter", ctrlKey: true });
  await waitFor(() => expect(trialSpy).toHaveBeenCalledTimes(1));
  expect(await screen.findByText("12.34")).toBeInTheDocument();
});

it("试算与引用卡片按公式依赖自适应：无 K 线公式隐藏周期复权窗口，逐日事件锁定已收盘日线", async () => {
  const turnoverDef: Definition = {
    formula_id: "builtin-turnover-range",
    name: "行情技术 · 换手率",
    text: "实时换手:DYNAINFO(8)/CAPITAL*100;\n末根换手:V/CAPITAL*100;",
    parameters: [],
    outputs: [
      { name: "实时换手", kind: "number" },
      { name: "末根换手", kind: "number" },
    ],
    archived: false,
  };
  const dragonDef: Definition = {
    formula_id: "builtin-dragon-board",
    name: "行情指标 · 近期龙虎榜",
    text: "上榜次数:COUNT(上榜,DAYS);",
    parameters: [{ name: "DAYS", kind: "integer", default: 10, minimum: 1, maximum: 60 }],
    outputs: [{ name: "上榜次数", kind: "number" }],
    archived: false,
  };

  vi.spyOn(api, "formulas").mockResolvedValue(page([boardFilter, turnoverDef, dragonDef]));
  vi.spyOn(api, "presets").mockResolvedValue(page([]));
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
            parameters: { STAR: 1 },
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
            parameters: { DAYS: 10 },
            inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 30 },
          },
          entries: [],
        },
      ]);
    }
    return page([]);
  });
  const trialSpy = vi.spyOn(api, "trialFormula").mockImplementation(async ({ use }) => ({
    outputs: use.outputs.length ? Object.fromEntries(use.outputs.map((o) => [o, 2])) : {},
    matched: use.outputs.length ? null : true,
    use,
    inputs: [{ input_id: "facts", source: "eltdx", trading_date: "2026-11-20", received_at: NOW, source_time: null, limit_basis: [] }],
  }));

  render(<FormulasPage />);

  // 1. 不依赖 K 线的「板块排除」：试算区隐藏 K 线控件、结果不显示日线/复权/窗口，引用不拼接「· 日线」
  expect(await screen.findByRole("heading", { name: boardFilter.name })).toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: "试算周期" })).not.toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: "试算复权" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("试算窗口")).not.toBeInTheDocument();
  expect(screen.getByText(/当前输出不依赖 K 线/)).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("试算证券代码"), { target: { value: "600000" } });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));
  expect(await screen.findByText("通过", { exact: true })).toBeInTheDocument();
  expect(screen.queryByText(/日线 · 不复权/)).not.toBeInTheDocument();
  expect(await screen.findByText("早盘策略")).toBeInTheDocument();
  expect(screen.queryByText("仅筛选 · 日线")).not.toBeInTheDocument();

  // 2. 混合公式「换手率」：默认全选含「末根换手」显示 K 线控件，取消「末根换手」只留「实时换手」时自动隐藏
  fireEvent.click(screen.getByRole("button", { name: /换手率/ }));
  expect(await screen.findByRole("combobox", { name: "试算周期" })).toBeInTheDocument();
  const outputBar = screen.getByRole("group", { name: "试算输出选择" });
  fireEvent.click(within(outputBar).getByRole("button", { name: /末根换手/ }));
  expect(screen.queryByRole("combobox", { name: "试算周期" })).not.toBeInTheDocument();
  expect(screen.getByText(/当前输出不依赖 K 线/)).toBeInTheDocument();

  // 3. 逐日事件公式「近期龙虎榜」：锁定日线、隐藏复权与含当前开关，结果与引用展示「已收盘日线」
  fireEvent.click(screen.getByRole("button", { name: /近期龙虎榜/ }));
  expect(await screen.findByRole("heading", { name: dragonDef.name })).toBeInTheDocument();
  expect(screen.getByRole("combobox", { name: "试算周期" })).toBeDisabled();
  expect(screen.queryByRole("combobox", { name: "试算复权" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("含未完成的当前 K 线")).not.toBeInTheDocument();
  expect(screen.getByLabelText("试算窗口")).toBeInTheDocument();
  expect(screen.getByText(/龙虎榜最多 60 日/)).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("试算证券代码"), { target: { value: "600519" } });
  fireEvent.click(screen.getByRole("button", { name: "试算" }));
  expect(await screen.findByText("已收盘日线 · 120 根")).toBeInTheDocument();
  expect(trialSpy).toHaveBeenLastCalledWith(
    expect.objectContaining({
      use: expect.objectContaining({
        inputs: { period: "day", adjustment: "none", include_in_progress: false, window: 120 },
      }),
    }),
  );
  expect(await screen.findByText("上榜次数 · 已收盘日线")).toBeInTheDocument();
});

