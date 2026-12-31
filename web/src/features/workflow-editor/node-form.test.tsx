import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { renderWithRouter as render } from "@/test/router";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { vi } from "vitest";

import { type AvailableField, type Definition } from "@/shared/api/resources";
import {
  constantOperand,
  defaultComparison,
  defaultInputs,
  emptyCompareCondition,
  emptyUse,
  fieldRefOperand,
  formulaOperand,
  type Graph,
  type NodeConfig,
} from "@/features/workflow-editor/lib/graph";
import { selectOption } from "@/test/ui";
import { NodeForm, type Catalog } from "./node-form";

const catalog: Catalog = {
  strategies: [], units: [], formulas: [{
    formula_id: "macd", name: "MACD", text: "DIF:1;DEA:2;柱值:3;", archived: false, builtin: false,
    parameters: [{ name: "N", kind: "integer", default: 12, minimum: 1, maximum: 100 }],
    outputs: ["DIF", "DEA", "柱值"].map((name) => ({ name, kind: "number" as const })),
  }],
};

const routeCfg = (
  items: Extract<NodeConfig, { kind: "route" }>["rules"][number]["condition"]["items"],
  combine: "all" | "any" = "all",
  name = "满足",
  show_incomputable = false,
): NodeConfig => ({
  kind: "route",
  match_mode: "exclusive",
  show_other: true,
  show_incomputable, unit_ids: [],
  rules: [{ port_id: "rule-1", name, condition: { kind: "group", combine, items }, custom_name: false, pass_mode: "every_match" as const }],
});

it("同一条件组内多个公式输出分别设置区间与比较阈值，保留参数及组合方式", async () => {
  let saved: NodeConfig;
  const difUse = { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(15) } };
  const deaUse = { ...emptyUse(), formula_id: "macd", outputs: ["DEA"], parameters: { N: constantOperand(15) } };
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg(
        [
          {
            kind: "compare",
            left: formulaOperand(difUse, "DIF"),
            comparison: { operator: "between", threshold: constantOperand(-2), upper: constantOperand(2) },
          },
          {
            kind: "compare",
            left: formulaOperand(deaUse, "DEA"),
            comparison: defaultComparison(),
          },
        ],
        "all",
      ),
    );
    saved = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(within(screen.getByRole("radiogroup", { name: "条件组合" })).getByRole("radio", { name: "任一满足（或）" }));
  fireEvent.click(screen.getByRole("button", { name: /条件 2/ }));
  await selectOption(screen.getByRole("combobox", { name: "比较 比较符" }), /小于等于/);
  fireEvent.change(screen.getByLabelText("比较 右侧 数值"), { target: { value: "5" } });
  expect(saved!).toMatchObject({
    kind: "route",
    match_mode: "exclusive",
    rules: [{
      port_id: "rule-1", custom_name: false, pass_mode: "every_match" as const, condition: {
        kind: "group", combine: "any", items: [
          {
            kind: "compare",
            left: { kind: "formula", output: "DIF", use: { formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(15) } } },
            comparison: { operator: "between", threshold: constantOperand(-2), upper: constantOperand(2) },
          },
          {
            kind: "compare",
            left: { kind: "formula", output: "DEA", use: { formula_id: "macd", outputs: ["DEA"], parameters: { N: constantOperand(15) } } },
            comparison: { operator: "le", threshold: constantOperand(5), upper: null },
          },
        ],
      },
    }],
  });
  expect(screen.getAllByRole("button", { name: "删除条件" })).toHaveLength(2);
  await selectOption(screen.getByRole("combobox", { name: "左侧 公式输出" }), "柱值");
  expect(saved!.kind === "route" && saved!.rules[0]!.condition.items[1]).toMatchObject({
    kind: "compare",
    left: { kind: "formula", output: "柱值", use: { outputs: ["柱值"], parameters: { N: constantOperand(15) } } },
    comparison: { operator: "le", threshold: constantOperand(5), upper: null },
  });
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.getByLabelText("比较 下限 数值")).toHaveValue("-2");
  expect(screen.getByLabelText("比较 上限 数值")).toHaveValue("2");
});

const singleSignal: Catalog["formulas"][number] = {
  formula_id: "price-cross",
  name: "均线金叉",
  text: "现价:C; 金叉:CROSS(C,MA(C,5));",
  parameters: [],
  outputs: [{ name: "现价", kind: "number" }, { name: "金叉", kind: "signal" }],
  archived: false,
  builtin: false,
};

const signalFirst: Catalog["formulas"][number] = {
  formula_id: "signal-first",
  name: "均线信号优先",
  text: "金叉:CROSS(C,MA(C,5)); 现价:C;",
  parameters: [],
  outputs: [{ name: "金叉", kind: "signal" }, { name: "现价", kind: "number" }],
  archived: false,
  builtin: false,
};

it.each([
  { formula: signalFirst, output: "金叉", operator: "eq" as const, threshold: 1 },
  { formula: singleSignal, output: "现价", operator: "gt" as const, threshold: 0 },
])("选择 $formula.name 时默认以首输出 $output 判断分流条件", async ({ formula, output, operator, threshold }) => {
  const initial: NodeConfig = routeCfg([{
    kind: "compare",
    left: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(15) } }, "DIF"),
    comparison: { operator: "ge", threshold: constantOperand(2), upper: null },
  }]);
  let saved: NodeConfig = initial;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(initial);
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas: [...catalog.formulas, formula] }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), formula.name);
  const expectedComparison = operator === "eq"
    ? { operator: "eq" as const, threshold: constantOperand(1), upper: null }
    : { operator: "ge" as const, threshold: constantOperand(2), upper: null };
  expect(saved).toEqual(
    routeCfg(
      [{
        kind: "compare",
        left: formulaOperand({ ...emptyUse(), formula_id: formula.formula_id, outputs: [output], inputs: defaultInputs() }, output),
        comparison: expectedComparison,
      }],
      "all",
      `${formula.name}.${output} ${operator === "eq" ? "= 是" : `≥ ${expectedComparison.threshold.value}`}`,
    ),
  );
  if (threshold === 0) {
    await selectOption(screen.getByRole("combobox", { name: "左侧 公式输出" }), "金叉（信号）");
    expect(saved.kind === "route" && saved.rules[0]!.condition.items[0]).toMatchObject({
      kind: "compare",
      left: { kind: "formula", output: "金叉" },
      comparison: { operator: "eq", threshold: constantOperand(1), upper: null },
    });
  }
});

const boardFilter: Catalog["formulas"][number] = {
  formula_id: "builtin-exclude-board",
  name: "基础筛选 · 板块排除",
  text: "科创板:=CODELIKE('688'); NOT(科创板 AND STAR=1);",
  parameters: [{ name: "STAR", kind: "integer", default: 1, minimum: 0, maximum: 1 }],
  outputs: [],
  archived: false,
  builtin: true,
};

it("条件分流节点选择仅筛选公式时自动使用信号是/否判断，不配置数值比较符", async () => {
  let saved: NodeConfig;
  const inputs = { period: "day" as const, adjustment: "none" as const, include_in_progress: false, window: 60 };
  const boardFilterNoInput: Catalog["formulas"][number] = {
    ...boardFilter,
    input_requirement: {
      mode: "none",
      uses_history: false,
      uses_event_fields: false,
      uses_dragon_board: false,
      uses_position_fields: false,
      uses_recursive_window: false,
      minimum_bars: 0,
    },
  };
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([{
        kind: "compare",
        left: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(15) }, inputs }, "DIF"),
        comparison: { operator: "ge", threshold: constantOperand(0), upper: null },
      }], "any"),
    );
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas: [...catalog.formulas, boardFilterNoInput] }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), /板块排除/);
  expect(saved!).toEqual(routeCfg([{
    kind: "compare",
    left: formulaOperand({ formula_id: boardFilter.formula_id, outputs: [], parameters: { STAR: constantOperand(1) }, inputs: null }, null),
    comparison: { operator: "eq", threshold: constantOperand(1), upper: null },
  }], "any", "板块排除(1) = 是"));
  expect(screen.getByRole("radiogroup", { name: "比较 信号判断" })).toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: /比较符/ })).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("左侧 STAR"), { target: { value: "0" } });
  expect(saved!).toMatchObject({
    rules: [{
      condition: {
        items: [{
          kind: "compare",
          left: { kind: "formula", output: null, use: { outputs: [], parameters: { STAR: constantOperand(0) } } },
          comparison: { operator: "eq", threshold: constantOperand(1), upper: null },
        }],
      },
    }],
  });
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.getAllByText("板块排除(0) = 是").length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), "MACD");
  expect(screen.getByRole("combobox", { name: "比较 比较符" })).toBeInTheDocument();
  expect(screen.getByLabelText("比较 右侧 数值")).toHaveValue("0");
});

it("排序仍默认选择首输出，且可批量追加但不提供仅筛选公式", async () => {
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>({
      kind: "sort", method: "lexicographic", terms: [{
        value: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(15) } }, "DIF"),
        direction: "descending", weight: 1,
      }],
    });
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas: [...catalog.formulas, singleSignal, boardFilter] }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.keyDown(screen.getByRole("combobox", { name: "排序依据 选择公式" }), { key: "ArrowDown" });
  expect(screen.queryByRole("option", { name: /板块排除/ })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("option", { name: singleSignal.name }));
  expect(saved!).toMatchObject({ terms: [{ value: { kind: "formula", output: "现价", use: { formula_id: singleSignal.formula_id, outputs: ["现价"] } } }] });
  await selectOption(screen.getByRole("combobox", { name: "排序依据 选择公式" }), "MACD");
  fireEvent.click(screen.getByRole("checkbox", { name: "DEA" }));
  fireEvent.click(screen.getByRole("button", { name: /追加为新排序项/ }));
  expect(
    saved!.kind === "sort" && saved!.terms.map((term) => (term.value.kind === "formula" ? term.value.use.outputs : [])),
  ).toEqual([["DIF"], ["DEA"]]);
});


it("保存后重开保留各输出规则，切换公式时清除旧参数并切到首输出", async () => {
  const [numeric] = catalog.formulas;
  const withSignal: Catalog["formulas"][number] = {
    ...numeric,
    text: `${numeric.text} 金叉:1;`,
    outputs: [...numeric.outputs, { name: "金叉", kind: "signal" }],
  };
  const formulas = [withSignal, { ...numeric, formula_id: "other", name: "另一公式" }];
  const initial: NodeConfig = routeCfg([
    {
      kind: "compare",
      left: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(15) } }, "DIF"),
      comparison: { operator: "between", threshold: constantOperand(-2), upper: constantOperand(2) },
    },
    {
      kind: "compare",
      left: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DEA"], parameters: { N: constantOperand(15) } }, "DEA"),
      comparison: { operator: "le", threshold: constantOperand(5), upper: null },
    },
  ], "any");
  let saved: NodeConfig = initial;
  function Editor({ config }: { config: NodeConfig }) {
    const [current, setCurrent] = useState(config);
    saved = current;
    return <NodeForm config={current} catalog={{ ...catalog, formulas }} inputs={[]} onChange={setCurrent} />;
  }
  render(<Editor config={initial} />);
  const persisted = JSON.stringify(saved);
  cleanup();
  render(<Editor config={JSON.parse(persisted)} />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.getByLabelText("比较 下限 数值")).toHaveValue("-2");
  expect(screen.getByLabelText("比较 上限 数值")).toHaveValue("2");
  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), "另一公式");
  expect(saved).toMatchObject({ rules: [{ condition: { items: [{
    kind: "compare",
    left: { kind: "formula", output: "DIF", use: { formula_id: "other", outputs: ["DIF"], parameters: { N: constantOperand(12) } } },
  }, expect.anything()] } }] });
  fireEvent.click(screen.getByRole("button", { name: /条件 2/ }));
  expect(screen.getByLabelText("比较 右侧 数值")).toHaveValue("5");
});

it("多项排序支持一键上移下移调整优先级顺序", () => {
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>({
      kind: "sort",
      method: "lexicographic",
      terms: [
        { value: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(12) } }, "DIF"), direction: "descending", weight: 1 },
        { value: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DEA"], parameters: { N: constantOperand(12) } }, "DEA"), direction: "ascending", weight: 1 },
      ],
    });
    saved = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: "上移排序项 2" }));
  expect(saved!.kind === "sort" && saved!.terms.map((term) => (term.value.kind === "formula" ? term.value.output : null))).toEqual(["DEA", "DIF"]);
  fireEvent.click(screen.getByRole("button", { name: "下移排序项 1" }));
  expect(saved!.kind === "sort" && saved!.terms.map((term) => (term.value.kind === "formula" ? term.value.output : null))).toEqual(["DIF", "DEA"]);
});

it("来源节点按插件分组选择同名策略并提示缺失插件状态", async () => {
  const grouped: Catalog = {
    ...catalog,
    strategies: [
      {
        plugin_id: "alpha_src",
        plugin_name: "来源甲",
        available: true,
        reason: null,
        strategies: [{ plugin_id: "alpha_src", strategy_id: "top10", name: "精选十股", point_in_time: true }],
      },
      {
        plugin_id: "beta_src",
        plugin_name: "来源乙",
        available: true,
        reason: null,
        strategies: [{ plugin_id: "beta_src", strategy_id: "top10", name: "精选十股", point_in_time: true }],
      },
    ],
  };
  let saved: NodeConfig = { kind: "source", plugin_id: "removed_src", strategy_id: "top10" };
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(saved);
    saved = config;
    return <NodeForm config={config} catalog={grouped} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  expect(screen.getByText(/选股来源插件「removed_src」缺失或未启用/)).toBeInTheDocument();
  fireEvent.keyDown(screen.getByRole("combobox", { name: "来源策略" }), { key: "ArrowDown" });
  const betaGroup = screen.getByRole("group", { name: "来源乙" });
  const betaOpt = within(betaGroup).getByRole("option", { name: "精选十股" });
  await userEvent.click(betaOpt);
  expect(saved).toEqual({ kind: "source", plugin_id: "beta_src", strategy_id: "top10" });
  expect(screen.queryByText(/缺失或未启用/)).not.toBeInTheDocument();
});

it("分流条件初始统一折叠（仅一条时也折叠），仅点击添加条件时新条件展开", () => {
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([{
        kind: "compare",
        left: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(12) } }, "DIF"),
        comparison: { operator: "gt", threshold: constantOperand(0), upper: null },
      }]),
    );
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  expect(screen.getByRole("button", { name: /条件 1/ })).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("combobox", { name: "左侧 选择公式" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "添加条件" }));
  expect(screen.getByRole("button", { name: /条件 1/ })).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByRole("button", { name: /条件 2/ })).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("combobox", { name: "左侧 选择公式" })).toBeInTheDocument();
});

it("公式选择器点击弹出下拉菜单手选，且支持输入关键词搜索过滤", async () => {
  const user = userEvent.setup();
  let saved: NodeConfig;
  const formulas = [...catalog.formulas, singleSignal, boardFilter];
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([emptyCompareCondition()]),
    );
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  const combo = screen.getByRole("combobox", { name: "左侧 选择公式" });

  await user.click(combo);
  expect(screen.getByRole("option", { name: "MACD" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "均线金叉" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: /板块排除/ })).toBeInTheDocument();

  combo.focus();
  fireEvent.change(combo, { target: { value: "金叉" } });
  expect(screen.queryByRole("option", { name: "MACD" })).not.toBeInTheDocument();
  expect(screen.getByRole("option", { name: "均线金叉" })).toBeInTheDocument();
  fireEvent.keyDown(combo, { key: "ArrowDown" });
  fireEvent.keyDown(combo, { key: "Enter" });
  expect(saved!).toMatchObject({ rules: [{ condition: { items: [{ kind: "compare", left: { kind: "formula", use: { formula_id: singleSignal.formula_id } } }] } }] });
  expect(combo).toHaveValue("均线金叉");

  await user.click(combo);
  expect(screen.getByRole("option", { name: "MACD" })).toBeInTheDocument();
  fireEvent.change(combo, { target: { value: "不存在的公式" } });
  expect(screen.getByText("没有匹配的公式")).toBeInTheDocument();
  fireEvent.keyDown(combo, { key: "Escape" });
  expect(combo).toHaveValue("均线金叉");
  expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
});

it("集合运算差集表单按显式端口展示保留名单与排除名单，不提供旧主输入下拉", () => {
  const onChange = vi.fn();
  render(
    <NodeForm
      config={{ kind: "set", operation: "difference" }}
      catalog={catalog}
      inputs={[
        { targetPortId: "subtrahend", label: "选股来源 · 股票集合 (B)" },
        { targetPortId: "minuend", label: "选股来源 · 股票集合 (A)" },
      ]}
      onChange={onChange}
    />,
  );
  expect(screen.queryByLabelText("主输入")).not.toBeInTheDocument();
  expect(screen.getByText("保留名单")).toBeInTheDocument();
  expect(screen.getByText("选股来源 · 股票集合 (A)")).toBeInTheDocument();
  expect(screen.getByText("排除名单")).toBeInTheDocument();
  expect(screen.getByText("选股来源 · 股票集合 (B)")).toBeInTheDocument();
});

it("支持编辑、保存和重开嵌套条件组，组内逻辑与顶层逻辑独立", async () => {
  const rankField: AvailableField = {
    namespace: "sort",
    field: "rank",
    label: "排序名次",
    display_label: "排序名次",
    category: "sort",
    unit: "number",
    expression_token: "排序名次",
    source_node_id: null,
    source_label: null,
    disambiguate_source: false,
    supports_security_override: false,
    description: "上游排序名次",
  };
  let saved: NodeConfig;
  function Editor({ initial }: { initial: NodeConfig }) {
    const [config, setConfig] = useState<NodeConfig>(initial);
    saved = config;
    return (
      <NodeForm
        config={config}
        catalog={catalog}
        inputs={[]}
        editorContext={{ availableFields: [rankField] }}
        onChange={setConfig}
      />
    );
  }
  const start = routeCfg(
    [
      {
        kind: "compare",
        left: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(12) } }, "DIF"),
        comparison: { operator: "gt", threshold: constantOperand(0), upper: null },
      },
    ],
    "all",
  );
  render(<Editor initial={start} />);

  fireEvent.click(screen.getByRole("button", { name: "添加条件组" }));
  const subGroup = screen.getByRole("region", { name: "条件组 2" });
  expect(
    within(within(subGroup).getByRole("radiogroup", { name: "条件组 2 组合" })).getByRole("radio", {
      name: "任一满足（或）",
    }),
  ).toBeChecked();

  fireEvent.click(within(subGroup).getByRole("button", { name: /条件 2\.1/ }));
  await selectOption(within(subGroup).getByRole("combobox", { name: "左侧 选择公式" }), "MACD");
  await selectOption(within(subGroup).getByRole("combobox", { name: "左侧 公式输出" }), "DEA");
  fireEvent.change(within(subGroup).getByLabelText("比较 右侧 数值"), { target: { value: "3" } });
  fireEvent.click(within(subGroup).getByRole("button", { name: "添加条件" }));
  await selectOption(within(subGroup).getByRole("combobox", { name: "左侧 值来源" }), "引用字段");
  fireEvent.click(within(subGroup).getByRole("button", { name: "左侧 选择字段" }));
  fireEvent.click(within(subGroup).getByRole("button", { name: /排序名次/ }));
  fireEvent.change(within(subGroup).getByLabelText("比较 右侧 数值"), { target: { value: "5" } });

  expect(saved!).toMatchObject({
    kind: "route",
    match_mode: "exclusive",
    rules: [
      {
        port_id: "rule-1",
        condition: {
          kind: "group",
          combine: "all",
          items: [
            { kind: "compare", left: { kind: "formula", output: "DIF", use: { formula_id: "macd", outputs: ["DIF"] } } },
            {
              kind: "group",
              combine: "any",
              items: [
                {
                  kind: "compare",
                  left: { kind: "formula", output: "DEA", use: { formula_id: "macd", outputs: ["DEA"] } },
                  comparison: { operator: "gt", threshold: constantOperand(3), upper: null },
                },
                {
                  kind: "compare",
                  left: { kind: "field", namespace: "sort", field: "rank", unit_scope: "current" },
                  comparison: { operator: "gt", threshold: constantOperand(5), upper: null },
                },
              ],
            },
          ],
        },
      },
    ],
  });

  const persisted = JSON.stringify(saved!);
  cleanup();
  render(<Editor initial={JSON.parse(persisted) as NodeConfig} />);
  expect(
    within(screen.getByRole("radiogroup", { name: "条件组合" })).getByRole("radio", { name: "全部满足（且）" }),
  ).toBeChecked();
  const reopenedGroup = screen.getByRole("region", { name: "条件组 2" });
  expect(
    within(within(reopenedGroup).getByRole("radiogroup", { name: "条件组 2 组合" })).getByRole("radio", {
      name: "任一满足（或）",
    }),
  ).toBeChecked();
  fireEvent.click(within(reopenedGroup).getByRole("button", { name: /条件 2\.1/ }));
  expect(within(reopenedGroup).getByLabelText("比较 右侧 数值")).toHaveValue("3");

  fireEvent.click(within(reopenedGroup).getByRole("button", { name: "删除条件组" }));
  expect(screen.queryByRole("region", { name: "条件组 2" })).not.toBeInTheDocument();
  expect(saved!.kind === "route" && saved!.rules[0]!.condition.items).toHaveLength(1);
});

it("条件分流可展开与隐藏未连接的不可计算出口，已连接时禁止隐藏", () => {
  let latest: NodeConfig | undefined;
  function Harness({ connected }: { connected: boolean }) {
    const [config, setConfig] = useState<NodeConfig>(routeCfg([], "all", "满足", connected));
    latest = config;
    return (
      <NodeForm
        config={config}
        catalog={catalog}
        inputs={[]}
        connectedOutputPorts={connected ? new Set(["incomputable"]) : new Set()}
        onChange={setConfig}
      />
    );
  }

  const { unmount } = render(<Harness connected={false} />);
  expect(screen.queryByRole("switch", { name: "展开不可计算出口" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  const toggle = screen.getByRole("switch", { name: "展开不可计算出口" });
  expect(toggle).not.toBeChecked();
  expect(toggle).toBeEnabled();
  fireEvent.click(toggle);
  expect(latest).toMatchObject({ kind: "route", show_incomputable: true, unit_ids: [] });
  fireEvent.click(toggle);
  expect(latest).toMatchObject({ kind: "route", show_incomputable: false, unit_ids: [] });
  unmount();

  render(<Harness connected={true} />);
  expect(screen.getByRole("button", { name: /更多设置/ })).toHaveTextContent("显示「不可计算」");
  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  const lockedToggle = screen.getByRole("switch", { name: "展开不可计算出口" });
  expect(lockedToggle).toBeChecked();
  expect(lockedToggle).toHaveAttribute("aria-disabled", "true");
  expect(screen.getByText("已连接")).toBeInTheDocument();
});

it("条件分流面板支持多规则复制、自动/自定义命名与唯一性保护、兜底显隐锁定和最后一路不可删", () => {
  let saved: NodeConfig;
  const initial: NodeConfig = {
    kind: "route",
    match_mode: "exclusive",
    show_other: true,
    show_incomputable: false, unit_ids: [],
    rules: [
      {
        port_id: "tier-20",
        name: "MACD(15).DIF · DIF ≥ 20",
        custom_name: false, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "compare",
              left: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(15) } }, "DIF"),
              comparison: { operator: "ge", threshold: constantOperand(20), upper: null },
            },
          ],
        },
      },
    ],
  };

  function Editor({ otherConnected = false, focusedPortId }: { otherConnected?: boolean; focusedPortId?: string }) {
    const [config, setConfig] = useState<NodeConfig>(initial);
    saved = config;
    const outgoing = new Map<string, number>(otherConnected ? [["other", 1]] : []);
    return (
      <NodeForm
        config={config}
        catalog={catalog}
        inputs={[]}
        onChange={setConfig}
        routeContext={{
          focusedPortId,
          outgoingCountByPort: outgoing,
        }}
      />
    );
  }

  const { rerender } = render(<Editor />);

  expect(screen.getByRole("button", { name: /删除规则/ })).toBeDisabled();

  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  fireEvent.change(screen.getByLabelText("比较 右侧 数值"), { target: { value: "25" } });
  expect(saved!.kind === "route" && saved!.rules[0]!.name).toContain("25");
  expect(saved!.kind === "route" && saved!.rules[0]!.custom_name).toBe(false);

  expect(screen.queryByText("规则 1 配置")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("规则名称")).not.toBeInTheDocument();

  const autoName = saved!.kind === "route" ? saved!.rules[0]!.name : "";
  fireEvent.doubleClick(screen.getByRole("button", { name: (name) => name.startsWith(autoName) }));
  const renameInput = screen.getByLabelText(`重命名规则 ${autoName}`);
  fireEvent.change(renameInput, { target: { value: "高收益档" } });
  fireEvent.keyDown(renameInput, { key: "Enter" });
  expect(saved!.kind === "route" && saved!.rules[0]!.custom_name).toBe(true);
  fireEvent.change(screen.getByLabelText("比较 右侧 数值"), { target: { value: "30" } });
  expect(saved!.kind === "route" && saved!.rules[0]!.name).toBe("高收益档");

  fireEvent.click(screen.getByRole("button", { name: "复制规则 高收益档" }));
  const modeDialog = screen.getByRole("dialog", { name: "选择匹配模式" });
  fireEvent.click(within(modeDialog).getByRole("button", { name: "互斥匹配" }));
  expect(saved!.kind === "route" && saved!.rules).toHaveLength(2);
  let dupName = "";
  if (saved!.kind === "route") {
    expect(saved!.rules[1]!.port_id).not.toBe("tier-20");
    expect(saved!.rules[1]!.name).not.toBe("高收益档");
    expect(saved!.rules[1]!.condition).toEqual(saved!.rules[0]!.condition);
    dupName = saved!.rules[1]!.name;
  }

  fireEvent.doubleClick(screen.getByRole("button", { name: (name) => name.startsWith(dupName) }));
  const dupRenameInput = screen.getByLabelText(`重命名规则 ${dupName}`);
  fireEvent.change(dupRenameInput, { target: { value: "高收益档" } });
  fireEvent.keyDown(dupRenameInput, { key: "Enter" });
  expect(screen.getByText(/已存在名为「高收益档」/)).toBeInTheDocument();
  fireEvent.keyDown(dupRenameInput, { key: "Escape" });

  fireEvent.click(screen.getByRole("button", { name: "恢复自动命名 高收益档" }));
  expect(saved!.kind === "route" && saved!.rules[0]!.custom_name).toBe(false);
  expect(saved!.kind === "route" && saved!.rules[0]!.name).toContain("30");

  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  const toggleOther = screen.getByRole("switch", { name: "在画布显示「其他」出口" });
  expect(toggleOther).toBeEnabled();
  fireEvent.click(toggleOther);
  expect(saved!.kind === "route" && saved!.show_other).toBe(false);

  rerender(<Editor otherConnected />);
  expect(screen.getByRole("switch", { name: "在画布显示「其他」出口" })).toHaveAttribute("aria-disabled", "true");

  const addCondRow = screen.getByRole("button", { name: "添加条件" }).parentElement;
  expect(addCondRow?.className).not.toContain("-mb-3.5");
  expect(addCondRow?.className).not.toContain("sticky");
});

it("统一数值操作数面板支持两侧独立选同公式不同参数，保存重开不丢参数", async () => {
  const maFormula: Catalog["formulas"][number] = {
    formula_id: "ma",
    name: "技术 · 均线",
    text: "均线:MA(C,N);",
    parameters: [{ name: "N", kind: "integer", default: 5, minimum: 1, maximum: 120 }],
    outputs: [{ name: "均线", kind: "number" }],
    archived: false,
    builtin: false,
  };

  let saved: NodeConfig;
  function Editor({ initial }: { initial: NodeConfig }) {
    const [config, setConfig] = useState<NodeConfig>(initial);
    saved = config;
    return (
      <NodeForm
        config={config}
        catalog={{ strategies: [], units: [], formulas: [maFormula] }}
        inputs={[]}
        onChange={setConfig}
      />
    );
  }

  const start = routeCfg([emptyCompareCondition()]);
  render(<Editor initial={start} />);

  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));

  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), "技术 · 均线");
  fireEvent.change(screen.getByLabelText("左侧 N"), { target: { value: "5" } });

  await selectOption(screen.getByRole("combobox", { name: "比较 右侧 值来源" }), "公式输出");
  await selectOption(screen.getByRole("combobox", { name: "比较 右侧 选择公式" }), "技术 · 均线");
  fireEvent.change(screen.getByLabelText("比较 右侧 N"), { target: { value: "20" } });

  expect(saved!).toMatchObject({
    kind: "route",
    match_mode: "exclusive",
    rules: [
      {
        port_id: "rule-1",
        name: "均线(5) > 均线(20)",
        condition: {
          kind: "group",
          items: [
            {
              kind: "compare",
              left: { kind: "formula", output: "均线", use: { formula_id: "ma", outputs: ["均线"], parameters: { N: constantOperand(5) } } },
              comparison: {
                operator: "gt",
                threshold: { kind: "formula", output: "均线", use: { formula_id: "ma", outputs: ["均线"], parameters: { N: constantOperand(20) } } },
                upper: null,
              },
            },
          ],
        },
      },
    ],
  });

  const persisted = JSON.stringify(saved!);
  cleanup();
  render(<Editor initial={JSON.parse(persisted) as NodeConfig} />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.getByLabelText("左侧 N")).toHaveValue("5");
  expect(screen.getByLabelText("比较 右侧 N")).toHaveValue("20");
});

it("按后端可用字段目录开放排序名次与排序得分并支持引用字段选择", async () => {
  const baseMarketField: AvailableField = {
    namespace: "market",
    field: "last",
    label: "最新价",
    display_label: "最新价",
    category: "market",
    unit: "yuan",
    expression_token: "最新价",
    source_node_id: null,
    source_label: null,
    disambiguate_source: false,
    supports_security_override: true,
    description: "最新成交价",
  };
  const rankField: AvailableField = {
    namespace: "sort",
    field: "rank",
    label: "排序名次",
    display_label: "排序名次",
    category: "sort",
    unit: "number",
    expression_token: "排序名次",
    source_node_id: null,
    source_label: null,
    disambiguate_source: false,
    supports_security_override: false,
    description: "上游排序名次",
  };
  const scoreField: AvailableField = {
    namespace: "sort",
    field: "score",
    label: "排序得分",
    display_label: "排序得分",
    category: "sort",
    unit: "number",
    expression_token: "排序得分",
    source_node_id: null,
    source_label: null,
    disambiguate_source: false,
    supports_security_override: false,
    description: "上游排序综合分",
  };

  let saved: NodeConfig;
  function Editor({ initial, availableFields }: { initial: NodeConfig; availableFields: AvailableField[] }) {
    const [config, setConfig] = useState<NodeConfig>(initial);
    saved = config;
    return (
      <NodeForm
        config={config}
        catalog={catalog}
        inputs={[]}
        editorContext={{ availableFields }}
        onChange={setConfig}
      />
    );
  }

  const compareStart = routeCfg([
    {
      kind: "compare",
      left: fieldRefOperand("market", "last"),
      comparison: { operator: "le", threshold: constantOperand(2), upper: null },
    },
  ]);

  const { rerender } = render(<Editor initial={compareStart} availableFields={[baseMarketField]} />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  fireEvent.click(screen.getByRole("button", { name: "左侧 选择字段" }));
  expect(screen.queryByRole("button", { name: /排序名次/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /排序得分/ })).not.toBeInTheDocument();

  rerender(<Editor initial={compareStart} availableFields={[baseMarketField, rankField]} />);
  expect(screen.getByRole("button", { name: /排序名次/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /排序得分/ })).not.toBeInTheDocument();

  rerender(<Editor initial={compareStart} availableFields={[baseMarketField, rankField, scoreField]} />);
  expect(screen.getByRole("button", { name: /排序名次/ })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /排序得分/ }));
  expect(saved!.kind === "route" && saved!.rules[0]!.condition.items[0]).toMatchObject({
    kind: "compare",
    left: { kind: "field", namespace: "sort", field: "score" },
  });
  expect(screen.queryByLabelText("左侧 搜索可用字段")).not.toBeInTheDocument();
});

test("RouteForm 对后端返回的遮蔽、重复与区间矛盾警告在对应规则上展示并在清空后移除", () => {
  const maFormula: Definition = {
    formula_id: "ma",
    name: "技术 · 均线",
    text: "均线:MA(C,N);",
    parameters: [{ name: "N", kind: "integer", default: 5, minimum: 1, maximum: 120 }],
    outputs: [{ name: "均线", kind: "number" }],
    archived: false,
    builtin: false,
  };
  const makeUse = (n: number) => ({
    ...emptyUse(),
    formula_id: "ma",
    outputs: ["均线"],
    parameters: { N: constantOperand(n) },
  });
  const makeGeRule = (port_id: string, name: string, n: number, threshold: number) => ({
    port_id,
    name,
    custom_name: false, pass_mode: "every_match" as const,
    condition: {
      kind: "group" as const,
      combine: "all" as const,
      items: [
        {
          kind: "compare" as const,
          left: { kind: "formula" as const, use: makeUse(n), output: "均线" },
          comparison: { operator: "ge" as const, threshold: { kind: "constant" as const, value: threshold, unit: "number" as const }, upper: null },
        },
      ],
    },
  });

  const routeConfig: NodeConfig = {
    kind: "route",
    match_mode: "exclusive",
    show_other: true,
    show_incomputable: false,
    unit_ids: [],
    rules: [
      makeGeRule("r10", "至少10%", 5, 10),
      makeGeRule("r20", "至少20%", 5, 20),
      makeGeRule("r30", "矛盾路", 5, 30),
    ],
  };

  const view = render(
    <NodeForm
      config={routeConfig}
      catalog={{ strategies: [], units: [], formulas: [maFormula] }}
      inputs={[]}
      onChange={() => {}}
      routeContext={{
        warnings: [
          {
            kind: "shadowed",
            node_id: "rt",
            port_id: "r20",
            related_port_id: "r10",
            message: "规则「至少20%」被先前规则「至少10%」确定遮蔽，将永远不会命中",
          },
          {
            kind: "contradiction",
            node_id: "rt",
            port_id: "r30",
            related_port_id: null,
            message: "规则「矛盾路」存在简单区间矛盾，该规则无法命中",
          },
        ],
      }}
    />,
  );
  const r20Card = view.container.querySelector("[data-panel-rule='r20']") as HTMLElement;
  const r10Card = view.container.querySelector("[data-panel-rule='r10']") as HTMLElement;
  const r30Card = view.container.querySelector("[data-panel-rule='r30']") as HTMLElement;
  expect(r20Card.querySelector("[data-rule-warning='shadowed']")?.textContent).toContain("至少10%");
  expect(r10Card.querySelector("[data-rule-warning]")).toBeNull();
  expect(r30Card.querySelector("[data-rule-warning='contradiction']")).not.toBeNull();

  view.rerender(
    <NodeForm
      config={routeConfig}
      catalog={{ strategies: [], units: [], formulas: [maFormula] }}
      inputs={[]}
      onChange={() => {}}
      routeContext={{
        warnings: [
          {
            kind: "duplicate",
            node_id: "rt",
            port_id: "r20",
            related_port_id: "r10",
            message: "规则「至少20%」与先前规则「至少10%」条件重复",
          },
        ],
      }}
    />,
  );
  expect(view.container.querySelector("[data-panel-rule='r20'] [data-rule-warning='duplicate']")).not.toBeNull();

  view.rerender(
    <NodeForm
      config={routeConfig}
      catalog={{ strategies: [], units: [], formulas: [maFormula] }}
      inputs={[]}
      onChange={() => {}}
      routeContext={{ warnings: [] }}
    />,
  );
  expect(view.container.querySelector("[data-rule-warning]")).toBeNull();
});

it("公式选择器按所选输出自适应隐藏无 K 线输入、固定窗口隐藏窗口根数，并仅对递推/回看公式显示预热或回看窗口", async () => {
  const noInputReq = {
    mode: "none" as const,
    uses_history: false,
    uses_event_fields: false,
    uses_dragon_board: false,
    uses_position_fields: false,
    uses_recursive_window: false,
    minimum_bars: 0,
  };
  const klineReq = {
    mode: "kline" as const,
    uses_history: true,
    uses_event_fields: false,
    uses_dragon_board: false,
    uses_position_fields: false,
    uses_recursive_window: false,
    minimum_bars: 1,
  };
  const recursiveKlineReq = {
    mode: "kline" as const,
    uses_history: true,
    uses_event_fields: false,
    uses_dragon_board: false,
    uses_position_fields: false,
    uses_recursive_window: true,
    minimum_bars: 2,
  };
  const dragonReq = {
    mode: "closed_day" as const,
    uses_history: false,
    uses_event_fields: true,
    uses_dragon_board: true,
    uses_position_fields: false,
    uses_recursive_window: false,
    minimum_bars: 1,
  };
  const streakReq = {
    mode: "closed_day" as const,
    uses_history: false,
    uses_event_fields: true,
    uses_dragon_board: false,
    uses_position_fields: false,
    uses_recursive_window: true,
    minimum_bars: 1,
  };
  const sealReq = {
    mode: "closed_day" as const,
    uses_history: true,
    uses_event_fields: true,
    uses_dragon_board: false,
    uses_position_fields: false,
    uses_recursive_window: false,
    minimum_bars: 1,
  };
  const turnover: Definition = {
    formula_id: "builtin-turnover-range",
    name: "行情技术 · 换手率",
    text: "实时换手:DYNAINFO(8)/CAPITAL*100;\n末根换手:V/CAPITAL*100;",
    parameters: [],
    outputs: [
      { name: "实时换手", kind: "number", input_requirement: noInputReq },
      { name: "末根换手", kind: "number", input_requirement: klineReq },
    ],
    archived: false,
    builtin: true,
    input_requirement: klineReq,
  };
  const dragon: Definition = {
    formula_id: "builtin-dragon-board",
    name: "行情指标 · 近期龙虎榜",
    text: "上榜次数:COUNT(上榜,DAYS);",
    parameters: [{ name: "DAYS", kind: "integer", default: 10, minimum: 1, maximum: 60 }],
    outputs: [{ name: "上榜次数", kind: "number", input_requirement: dragonReq }],
    archived: false,
    builtin: true,
    input_requirement: dragonReq,
  };
  const limitEvents: Definition = {
    formula_id: "builtin-limit-up-events",
    name: "行情技术 · 涨停与炸板事件",
    text: "连板数:BARSLASTCOUNT(收盘封板);",
    parameters: [],
    outputs: [{ name: "连板数", kind: "number", input_requirement: streakReq }],
    archived: false,
    builtin: true,
    input_requirement: streakReq,
  };
  const macdDef: Definition = {
    formula_id: "builtin-macd-cross",
    name: "行情技术 · MACD",
    text: "DIF:EMA(C,12)-EMA(C,26);",
    parameters: [],
    outputs: [{ name: "DIF", kind: "number", input_requirement: recursiveKlineReq }],
    archived: false,
    builtin: true,
    input_requirement: recursiveKlineReq,
  };
  const sealRatio: Definition = {
    formula_id: "builtin-seal-ratio",
    name: "行情技术 · 封成比",
    text: "封成比:收盘封单额/AMOUNT;",
    parameters: [],
    outputs: [{ name: "封成比", kind: "number", input_requirement: sealReq }],
    archived: false,
    builtin: true,
    input_requirement: sealReq,
  };

  let saved: NodeConfig;
  const customCatalog: Catalog = {
    ...catalog,
    formulas: [turnover, dragon, limitEvents, macdDef, sealRatio],
  };
  function Editor({ initial }: { initial: NodeConfig }) {
    const [config, setConfig] = useState<NodeConfig>(initial);
    saved = config;
    return <NodeForm config={config} catalog={customCatalog} inputs={[]} onChange={setConfig} />;
  }

  render(
    <Editor
      initial={routeCfg([
        {
          kind: "compare",
          left: formulaOperand(
            {
              formula_id: turnover.formula_id,
              outputs: ["实时换手"],
              parameters: {},
              inputs: null,
            },
            "实时换手",
          ),
          comparison: { operator: "gt", threshold: constantOperand(1), upper: null },
        },
      ])}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.queryByRole("button", { name: /K 线输入/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /已收盘日线输入/ })).not.toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "左侧 公式输出" }), "末根换手");
  const klineTrigger = screen.getByRole("button", { name: /K 线输入/ });
  expect(klineTrigger).toBeInTheDocument();
  expect(klineTrigger).not.toHaveTextContent(/120 根/);
  expect(saved!).toMatchObject({
    rules: [
      {
        condition: {
          items: [
            {
              kind: "compare",
              left: {
                kind: "formula",
                use: {
                  formula_id: turnover.formula_id,
                  inputs: { period: "day", adjustment: "none", include_in_progress: false, window: null },
                },
              },
            },
          ],
        },
      },
    ],
  });

  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), /近期龙虎榜/);
  expect(saved!).toMatchObject({
    rules: [
      {
        condition: {
          items: [
            {
              kind: "compare",
              left: {
                kind: "formula",
                use: {
                  formula_id: dragon.formula_id,
                  inputs: { period: "day", adjustment: "none", include_in_progress: false, window: null },
                },
              },
            },
          ],
        },
      },
    ],
  });
  const closedDayTrigger = screen.getByRole("button", { name: /已收盘日线输入/ });
  fireEvent.click(closedDayTrigger);
  expect(screen.getByRole("combobox", { name: "左侧 K 线周期" })).toBeDisabled();
  expect(screen.queryByLabelText("左侧 回看窗口")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("左侧 预热窗口")).not.toBeInTheDocument();
  expect(screen.queryByRole("radiogroup", { name: "左侧 复权方式" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("左侧 含进行中 K 线")).not.toBeInTheDocument();
  expect(screen.getByText(/龙虎榜最多回看 60 个交易日/)).toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), /涨停与炸板事件/);
  expect(screen.getByLabelText("左侧 回看窗口")).toHaveValue("120");

  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), /MACD/);
  expect(screen.getByLabelText("左侧 预热窗口")).toHaveValue("120");

  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), /封成比/);
  expect(screen.getByRole("radiogroup", { name: "左侧 复权方式" })).toBeInTheDocument();
  expect(screen.queryByLabelText("左侧 含进行中 K 线")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("左侧 回看窗口")).not.toBeInTheDocument();
  cleanup();

  render(
    <Editor
      initial={routeCfg([
        {
          kind: "compare",
          left: formulaOperand(
            {
              formula_id: dragon.formula_id,
              outputs: ["上榜次数"],
              parameters: { DAYS: constantOperand(10) },
              inputs: { period: "5m", adjustment: "none", include_in_progress: true, window: null },
            },
            "上榜次数",
          ),
          comparison: { operator: "ge", threshold: constantOperand(1), upper: null },
        },
      ])}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  fireEvent.click(screen.getByRole("button", { name: /已收盘日线输入/ }));
  expect(screen.getByText(/逐日事件仅支持已收盘日线，当前配置保存时会被拒绝/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "改为已收盘日线" }));
  expect(saved!).toMatchObject({
    rules: [
      {
        condition: {
          items: [{ kind: "compare", left: { kind: "formula", use: { inputs: { period: "day", include_in_progress: false, window: null } } } }],
        },
      },
    ],
  });
});

it("信号类输出统一使用「是 / 否」判断并默认「是」，切回数值输出时同步恢复比较符", async () => {
  const limitStatus: Definition = {
    formula_id: "builtin-limit-status",
    name: "行情技术 · 涨停状态",
    text: "收盘涨停:收盘封板;\n开盘涨停:DYNAINFO(4)=涨停价;\n当前涨停:DYNAINFO(7)=涨停价;",
    parameters: [],
    outputs: [
      { name: "收盘涨停", kind: "signal" },
      { name: "开盘涨停", kind: "signal" },
      { name: "当前涨停", kind: "signal" },
    ],
    archived: false,
    builtin: true,
  };
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([
        {
          kind: "compare",
          left: formulaOperand({ ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: constantOperand(12) } }, "DIF"),
          comparison: { operator: "gt", threshold: constantOperand(0), upper: null },
        },
      ]),
    );
    saved = config;
    return (
      <NodeForm
        config={config}
        catalog={{ ...catalog, formulas: [...catalog.formulas, limitStatus] }}
        inputs={[]}
        onChange={setConfig}
      />
    );
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));

  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), /涨停状态/);
  expect(screen.queryByRole("combobox", { name: "比较 比较符" })).not.toBeInTheDocument();
  const signalGroup = screen.getByRole("radiogroup", { name: "比较 信号判断" });
  expect(within(signalGroup).getByRole("radio", { name: "是" })).toHaveAttribute("aria-checked", "true");
  fireEvent.click(within(signalGroup).getByRole("radio", { name: "否" }));

  expect(saved!).toMatchObject({
    rules: [
      {
        name: "涨停状态.收盘涨停 = 否",
        condition: {
          items: [
            {
              kind: "compare",
              left: { kind: "formula", output: "收盘涨停", use: { formula_id: "builtin-limit-status", outputs: ["收盘涨停"] } },
              comparison: { operator: "eq", threshold: { kind: "constant", value: 0, unit: "number" }, upper: null },
            },
          ],
        },
      },
    ],
  });

  await selectOption(screen.getByRole("combobox", { name: "左侧 公式输出" }), "开盘涨停（信号）");
  expect(saved!).toMatchObject({
    rules: [
      {
        name: "涨停状态.开盘涨停 = 否",
        condition: {
          items: [
            {
              kind: "compare",
              left: { kind: "formula", output: "开盘涨停", use: { formula_id: "builtin-limit-status", outputs: ["开盘涨停"] } },
              comparison: { operator: "eq", threshold: { kind: "constant", value: 0, unit: "number" }, upper: null },
            },
          ],
        },
      },
    ],
  });

  await selectOption(screen.getByRole("combobox", { name: "左侧 选择公式" }), "MACD");
  expect(screen.getByRole("combobox", { name: "比较 比较符" })).toBeInTheDocument();
  expect(screen.queryByRole("radiogroup", { name: "比较 信号判断" })).not.toBeInTheDocument();
});

it("买入节点与持仓节点支持同时勾选实盘与模拟单元并展示类型标记", () => {
  const mixedUnits: Catalog["units"] = [
    {
      unit_id: "u-live",
      config: { name: "实盘主仓", max_holdings: 3, max_single_position_pct: null, base_position_limit_pct: "1" },
      archived: false,
      cash: "30000",
      reserved_cash: "0",
      environment: "live",
      submission_paused: false,
      occupied_holding_quota: 0,
      blockers: [],
    },
    {
      unit_id: "u-sim",
      config: { name: "模拟对照", max_holdings: 3, max_single_position_pct: null, base_position_limit_pct: "1" },
      archived: false,
      cash: "50000",
      reserved_cash: "0",
      environment: "simulated",
      submission_paused: false,
      occupied_holding_quota: 1,
      blockers: [],
    },
  ];
  const mixedCatalog: Catalog = { ...catalog, units: mixedUnits };

  let savedBuy: NodeConfig = {
    kind: "trade",
    action: "buy",
    unit_scope: "fixed",
    unit_ids: [],
    sizing: {
      mode: "fixed_shares",
      value: constantOperand(200, "shares"),
      direction: "both",
      min_delta_unit: "amount",
      scale_with_position_limit: true,
      reserve_for_remaining_quota: false,
    },
    rule: {
      priority: 0,
      pricing: { mode: "counterparty", rank: 1, value: null, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
      confirmation: "manual",
      shortage_policy: "best_effort",
    },
  };
  function BuyEditor() {
    const [config, setConfig] = useState<NodeConfig>(savedBuy);
    savedBuy = config;
    return <NodeForm config={config} catalog={mixedCatalog} inputs={[]} onChange={setConfig} />;
  }
  const { unmount } = render(<BuyEditor />);
  expect(screen.getByText("实盘主仓")).toBeInTheDocument();
  expect(screen.getByText("模拟对照")).toBeInTheDocument();
  expect(screen.getByText("实盘")).toBeInTheDocument();
  expect(screen.getByText("模拟")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", { name: /实盘主仓/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: /模拟对照/ }));
  expect(savedBuy).toMatchObject({ kind: "trade", action: "buy", unit_ids: ["u-live", "u-sim"] });
  const buyRadio = screen.getByRole("radio", { name: "买入" });
  const sellRadio = screen.getByRole("radio", { name: "卖出" });
  const rebalanceRadio = screen.getByRole("radio", { name: "调仓" });
  expect(buyRadio.querySelector("i.bg-buy")).not.toBeNull();
  expect(sellRadio.querySelector("i.bg-sell")).not.toBeNull();
  expect(rebalanceRadio.querySelector("i.bg-info")).not.toBeNull();
  expect(rebalanceRadio.querySelector("i.bg-info")).toHaveClass("opacity-55");

  fireEvent.click(rebalanceRadio);
  expect(rebalanceRadio.querySelector("i.bg-info")).not.toHaveClass("opacity-55");
  expect(savedBuy).toMatchObject({
    kind: "trade",
    action: "rebalance",
    unit_ids: ["u-live", "u-sim"],
    sizing: { mode: "target_weight_pct", value: constantOperand(0.1, "percent") },
  });
  fireEvent.click(sellRadio);
  expect(savedBuy).toMatchObject({
    kind: "trade",
    action: "sell",
    unit_ids: ["u-live", "u-sim"],
    sizing: { mode: "all", value: null },
  });
  unmount();

  let savedPositions: NodeConfig = { kind: "positions", unit_ids: ["u-live"] };
  function PositionsEditor() {
    const [config, setConfig] = useState<NodeConfig>(savedPositions);
    savedPositions = config;
    return <NodeForm config={config} catalog={mixedCatalog} inputs={[]} onChange={setConfig} />;
  }
  render(<PositionsEditor />);
  expect(screen.getByText("实盘")).toBeInTheDocument();
  expect(screen.getByText("模拟")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", { name: /模拟对照/ }));
  expect(savedPositions).toMatchObject({ kind: "positions", unit_ids: ["u-live", "u-sim"] });
});

it("交易节点支持切换全部数量方式、调仓方向与最小差额，且更多设置折叠后展示限买上限摘要", async () => {
  let latest: NodeConfig = {
    kind: "trade",
    action: "buy",
    unit_scope: "fixed",
    unit_ids: ["u1"],
    sizing: {
      mode: "fixed_shares",
      value: { kind: "constant", value: 200, unit: "shares" },
      direction: "both",
      min_delta_unit: "amount",
      scale_with_position_limit: true,
      reserve_for_remaining_quota: false,
    },
    max_buy_count: null,
    rule: {
      priority: 0,
      pricing: { mode: "counterparty", rank: 1, value: null, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
      confirmation: "manual",
      shortage_policy: "best_effort",
    },
  };
  function Harness() {
    const [config, setConfig] = useState<NodeConfig>(latest);
    latest = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  const { unmount } = render(<Harness />);

  // 固定股数默认直接输入数值，不暴露冗余值来源与单位下拉，按需点击「动态值」展开
  expect(screen.queryByRole("combobox", { name: "交易数量 值来源" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("交易数量 数值")).toHaveValue("200");
  fireEvent.click(screen.getByRole("button", { name: "动态值" }));
  expect(screen.getByRole("combobox", { name: "交易数量 值来源" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "改为固定值" }));
  expect(screen.queryByRole("combobox", { name: "交易数量 值来源" })).not.toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "买入方式" }), "占总资产比例");
  expect(latest).toMatchObject({
    kind: "trade",
    action: "buy",
    sizing: {
      mode: "total_assets_pct",
      value: { kind: "constant", unit: "percent" },
      scale_with_position_limit: true,
    },
  });
  const scaleCheckbox = screen.getByRole("checkbox", { name: "随总仓位上限缩放" });
  expect(scaleCheckbox).toBeChecked();
  fireEvent.click(scaleCheckbox);
  expect(latest).toMatchObject({
    kind: "trade",
    action: "buy",
    sizing: { mode: "total_assets_pct", scale_with_position_limit: false },
  });

  await selectOption(screen.getByRole("combobox", { name: "买入方式" }), "平分剩余预算");
  expect(latest).toMatchObject({
    kind: "trade",
    action: "buy",
    sizing: {
      mode: "equal_budget",
      value: { kind: "constant", value: 1, unit: "percent" },
      reserve_for_remaining_quota: false,
    },
  });
  const reserveCheckbox = screen.getByRole("checkbox", { name: "按剩余持股名额留余" });
  expect(reserveCheckbox).not.toBeChecked();
  fireEvent.click(reserveCheckbox);
  expect(latest).toMatchObject({
    kind: "trade",
    action: "buy",
    sizing: { mode: "equal_budget", reserve_for_remaining_quota: true },
  });

  const moreTrigger = screen.getByRole("button", { name: /更多设置/ });
  expect(moreTrigger).toHaveTextContent("默认");
  fireEvent.click(moreTrigger);
  const maxBuyInput = screen.getByLabelText("本次最多买入（只）");
  fireEvent.change(maxBuyInput, { target: { value: "3" } });
  expect(latest).toMatchObject({ kind: "trade", action: "buy", max_buy_count: 3 });
  fireEvent.click(moreTrigger);
  expect(screen.getByRole("button", { name: /更多设置/ })).toHaveTextContent("限买 3 只");

  fireEvent.click(screen.getByRole("radio", { name: "调仓" }));
  expect(latest).toMatchObject({ kind: "trade", action: "rebalance", max_buy_count: null });
  await selectOption(screen.getByRole("combobox", { name: "调仓方式" }), "本批等权");
  fireEvent.click(screen.getByRole("radio", { name: "仅买入" }));
  // 最小调整差额收纳在更多设置内
  expect(screen.queryByRole("checkbox", { name: "启用最小调整差额" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: "启用最小调整差额" }));
  expect(latest).toMatchObject({
    kind: "trade",
    action: "rebalance",
    sizing: {
      mode: "equal_weight_batch",
      direction: "buy_only",
    },
  });
  expect(latest.kind === "trade" && latest.sizing.min_delta).not.toBeNull();
  expect(screen.getByRole("button", { name: /更多设置/ })).toHaveTextContent(/最小差额/);
  unmount();
});

it("指定股票表单支持添加、去重校验和移除，条件分流按上游可用字段目录开放来源策略命中数", async () => {
  let savedSec: NodeConfig = { kind: "securities", securities: [] };
  function SecuritiesEditor() {
    const [config, setConfig] = useState<NodeConfig>(savedSec);
    savedSec = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  const { unmount } = render(<SecuritiesEditor />);
  const input = screen.getByLabelText("添加证券代码");
  fireEvent.change(input, { target: { value: "600519" } });
  fireEvent.click(screen.getByRole("button", { name: "添加" }));
  expect(savedSec).toEqual({ kind: "securities", securities: [{ market: "SH", code: "600519", name: null }] });

  fireEvent.change(input, { target: { value: "600519" } });
  fireEvent.click(screen.getByRole("button", { name: "添加" }));
  expect(screen.getByText("已包含 SH.600519")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "移除 SH.600519" }));
  expect(savedSec).toEqual({ kind: "securities", securities: [] });

  fireEvent.change(input, { target: { value: "510301" } });
  fireEvent.click(screen.getByRole("button", { name: "添加" }));
  expect(screen.getByText("请输入受支持的 6 位沪深普通 A 股或场内 ETF 代码")).toBeInTheDocument();

  fireEvent.change(input, { target: { value: "510300" } });
  fireEvent.click(screen.getByRole("button", { name: "添加" }));
  fireEvent.change(input, { target: { value: "159915" } });
  fireEvent.click(screen.getByRole("button", { name: "添加" }));
  expect(savedSec).toEqual({
    kind: "securities",
    securities: [
      { market: "SH", code: "510300", name: null },
      { market: "SZ", code: "159915", name: null },
    ],
  });
  unmount();

  const compareCfg = routeCfg([
    {
      kind: "compare",
      left: fieldRefOperand("market", "last"),
      comparison: { operator: "ge", threshold: constantOperand(2), upper: null },
    },
  ]);
  const hitCountField: AvailableField = {
    namespace: "source",
    field: "strategy_hit_count",
    label: "来源策略命中数",
    display_label: "来源策略命中数",
    category: "source",
    unit: "number",
    expression_token: "来源策略命中数",
    source_node_id: null,
    source_label: null,
    disambiguate_source: false,
    supports_security_override: false,
    description: "上游选股策略命中次数",
  };
  render(
    <NodeForm
      config={compareCfg}
      catalog={catalog}
      inputs={[]}
      editorContext={{ availableFields: [hitCountField] }}
      onChange={vi.fn()}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.getByRole("button", { name: /来源策略命中数/ })).toBeInTheDocument();
});

it("触发入口支持多时刻每日调度、默认收起执行期限并在纯选股路径隐藏计划有效期", async () => {
  let latest: NodeConfig = {
    kind: "trigger",
    name: "早盘选股",
    schedule: { mode: "manual" },
    run_seconds: 300,
    result_seconds: 60,
    plan_seconds: 60,
  };
  function Harness({ hasTradePath }: { hasTradePath: boolean }) {
    const [config, setConfig] = useState<NodeConfig>(latest);
    latest = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} hasTradePath={hasTradePath} onChange={setConfig} />;
  }

  const { unmount } = render(<Harness hasTradePath={false} />);
  // 执行期限默认收起且纯选股路径汇总不含计划期限
  expect(screen.getByText("300s / 60s")).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "最长轮次（秒）" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "展开或收起执行期限" }));
  expect(screen.getByRole("textbox", { name: "最长轮次（秒）" })).toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "实时结果有效期（秒）" })).toBeInTheDocument();
  expect(screen.queryByRole("textbox", { name: "计划有效期（秒）" })).not.toBeInTheDocument();

  // 切换到交易日指定时刻并添加多个时刻（含重复时刻提示）
  await selectOption(screen.getByRole("combobox", { name: "调度模式" }), "交易日指定时刻");
  expect(latest).toMatchObject({ schedule: { mode: "daily", times: ["09:26:00"] } });
  fireEvent.click(screen.getByRole("button", { name: "添加时刻" }));
  expect(latest).toMatchObject({ schedule: { mode: "daily", times: ["09:26:00", "14:50:00"] } });
  fireEvent.change(screen.getByLabelText("每日指定时刻 2"), { target: { value: "09:26:00" } });
  expect(screen.getByText(/重复时刻按精确到秒去重/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "删除时刻 2" }));
  expect(latest).toMatchObject({ schedule: { mode: "daily", times: ["09:26:00"] } });
  unmount();

  // 含交易节点路径展示计划有效期
  render(<Harness hasTradePath={true} />);
  expect(screen.getByText("300s / 60s / 60s")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "展开或收起执行期限" }));
  expect(screen.getByRole("textbox", { name: "计划有效期（秒）" })).toBeInTheDocument();
});

it("筛选节点支持确认方式（连续次数/持续秒数）、放行方式与逐单元判断配置，单路隐藏模式切换", () => {
  let latest: NodeConfig = {
    kind: "route",
    match_mode: "exclusive",
    show_other: false,
    show_incomputable: false,
    unit_ids: [],
    rules: [
      {
        port_id: "rule-1",
        name: "满足",
        custom_name: false,
        pass_mode: "every_match",
        confirmation: { mode: "immediate", count: 1, seconds: 0 },
        condition: { kind: "group", combine: "all", items: [{ kind: "compare", left: { kind: "field", namespace: "position", field: "shares", unit_scope: "current", unit_id: null }, comparison: { operator: "eq", threshold: constantOperand(0), upper: null } }] },
      },
    ],
  };
  function Harness() {
    const [config, setConfig] = useState<NodeConfig>(latest);
    latest = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Harness />);

  // Single-rule hides match-mode switcher and folds confirmation/pass_mode/exits under 更多设置
  expect(screen.queryByRole("radiogroup", { name: "匹配模式" })).not.toBeInTheDocument();
  const moreTrigger = screen.getByRole("button", { name: /更多设置/ });
  expect(moreTrigger).toHaveTextContent("默认");
  expect(screen.queryByRole("radiogroup", { name: "确认方式" })).not.toBeInTheDocument();

  // Open 更多设置 -> switch confirmation to consecutive_count and pass_mode to first_match
  fireEvent.click(moreTrigger);
  fireEvent.click(screen.getByRole("radio", { name: "连续次数" }));
  expect(latest.kind === "route" && latest.rules[0]!.confirmation?.mode).toBe("consecutive_count");
  fireEvent.click(screen.getByRole("radio", { name: "当日仅首次" }));
  expect(latest.kind === "route" && latest.rules[0]!.pass_mode).toBe("first_match");
  expect(screen.getByRole("button", { name: /更多设置/ })).toHaveTextContent("连续 3 次 · 当日仅首次");

  // Switch confirmation to duration_seconds and pass_mode to rising_edge
  fireEvent.click(screen.getByRole("radio", { name: "持续秒数" }));
  expect(latest.kind === "route" && latest.rules[0]!.confirmation?.mode).toBe("duration_seconds");
  fireEvent.click(screen.getByRole("radio", { name: "转满足时" }));
  expect(latest.kind === "route" && latest.rules[0]!.pass_mode).toBe("rising_edge");
  expect(screen.getByRole("button", { name: /更多设置/ })).toHaveTextContent("持续 30 秒 · 转满足时");

  // Adding a 2nd rule opens match-mode dialog; picking independent preserves rule-1 confirmation & pass_mode
  fireEvent.click(screen.getByRole("button", { name: "添加分流规则" }));
  const dlg = screen.getByRole("dialog", { name: "选择匹配模式" });
  fireEvent.click(within(dlg).getByRole("button", { name: "独立匹配" }));
  expect(latest.kind === "route" && latest.match_mode).toBe("independent");
  expect(latest.kind === "route" && latest.rules).toHaveLength(2);
  expect(latest.kind === "route" && latest.rules[0]!.pass_mode).toBe("rising_edge");
});

it("定价规则支持对手/同侧/指定价格与金额比例偏移，调仓默认对手一档", () => {
  let latest: NodeConfig = {
    kind: "trade",
    action: "buy",
    unit_scope: "fixed",
    unit_ids: ["u1"],
    sizing: {
      mode: "fixed_shares",
      value: constantOperand(200, "shares"),
      direction: "both",
      min_delta_unit: "amount",
      scale_with_position_limit: true,
      reserve_for_remaining_quota: false,
    },
    rule: {
      priority: 0,
      pricing: {
        mode: "value",
        rank: null,
        value: fieldRefOperand("market", "previous_close"),
        offset_mode: "none",
        offset_value: "0",
        clamp_to_limits: false,
      },
      confirmation: "manual",
      shortage_policy: "best_effort",
    },
  };
  function Harness() {
    const [config, setConfig] = useState<NodeConfig>(latest);
    latest = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Harness />);

  fireEvent.click(screen.getByRole("radio", { name: "调仓" }));
  expect(latest.kind === "trade" && latest.rule.pricing?.mode).toBe("counterparty");
  expect(latest.kind === "trade" && latest.rule.pricing?.rank).toBe(1);
  expect(screen.getByText("对手盘口 第 1 档")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  fireEvent.click(screen.getByRole("radio", { name: "按比例" }));
  const pctInput = screen.getByLabelText("比例偏移（%）");
  fireEvent.change(pctInput, { target: { value: "2" } });
  expect(latest.kind === "trade" && latest.rule.pricing?.offset_mode).toBe("ratio");
  expect(latest.kind === "trade" && latest.rule.pricing?.offset_value).toBe("0.02");
  expect(screen.getByText("偏移 +2%")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("radio", { name: "按金额" }));
  const amtInput = screen.getByLabelText("金额偏移（元）");
  fireEvent.change(amtInput, { target: { value: "0.05" } });
  expect(latest.kind === "trade" && latest.rule.pricing?.offset_mode).toBe("amount");
  expect(latest.kind === "trade" && latest.rule.pricing?.offset_value).toBe("0.05");
  expect(screen.getByText("偏移 +0.05 元")).toBeInTheDocument();
});

it("交易节点价格偏移说明体现按品种最小报价单位四舍五入，并支持三位小数场内 ETF 定价与偏移输入", async () => {
  const user = userEvent.setup();
  let latest: NodeConfig = {
    kind: "trade",
    action: "buy",
    unit_scope: "fixed",
    unit_ids: ["u1"],
    sizing: {
      mode: "fixed_shares",
      value: constantOperand(100, "shares"),
      direction: "both",
      min_delta_unit: "amount",
      scale_with_position_limit: true,
      reserve_for_remaining_quota: false,
    },
    rule: {
      priority: 0,
      pricing: {
        mode: "value",
        rank: null,
        value: constantOperand(1.235, "yuan"),
        offset_mode: "none",
        offset_value: "0",
        clamp_to_limits: false,
      },
      confirmation: "manual",
      shortage_policy: "best_effort",
    },
  };
  function Harness() {
    const [config, setConfig] = useState<NodeConfig>(latest);
    latest = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Harness />);

  const fixedPriceInput = screen.getByLabelText("委托价格 数值");
  fireEvent.change(fixedPriceInput, { target: { value: "1.238" } });
  expect(latest.kind === "trade" && latest.rule.pricing?.value).toEqual(constantOperand(1.238, "yuan"));

  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  const tipBtn = screen.getByRole("button", { name: "价格偏移说明" });
  await user.hover(tipBtn);
  const tooltip = await screen.findByRole("tooltip");
  expect(tooltip).toHaveTextContent(/普通股 0\.01 元/);
  expect(tooltip).toHaveTextContent(/场内 ETF 0\.001 元/);

  fireEvent.click(screen.getByRole("radio", { name: "按金额" }));
  fireEvent.change(screen.getByLabelText("金额偏移（元）"), { target: { value: "0.005" } });
  expect(latest.kind === "trade" && latest.rule.pricing?.offset_value).toBe("0.005");
  expect(screen.getByText("偏移 +0.005 元")).toBeInTheDocument();
});

it("交易节点将优先级收纳进更多设置，并根据工作流启用交易节点数给出情境提示", async () => {
  const user = userEvent.setup();
  const baseTrade: Extract<NodeConfig, { kind: "trade" }> = {
    kind: "trade",
    action: "rebalance",
    unit_scope: "fixed",
    unit_ids: ["u1"],
    sizing: {
      mode: "target_weight_pct",
      value: constantOperand(0.2, "percent"),
      direction: "both",
      min_delta_unit: "amount",
      scale_with_position_limit: true,
      reserve_for_remaining_quota: false,
    },
    rule: {
      priority: 0,
      pricing: { mode: "counterparty", rank: 1, value: null, offset_mode: "none", offset_value: "0", clamp_to_limits: false },
      confirmation: "manual",
      shortage_policy: "best_effort",
    },
  };
  let latest: NodeConfig = baseTrade;
  const singleTradeGraph: Graph = {
    nodes: [{ node_id: "t1", x: 0, y: 0, enabled: true, name: "", config: baseTrade }],
    edges: [],
  };
  const multiTradeGraph: Graph = {
    nodes: [
      { node_id: "t1", x: 0, y: 0, enabled: true, name: "", config: baseTrade },
      { node_id: "t2", x: 200, y: 0, enabled: true, name: "", config: baseTrade },
    ],
    edges: [],
  };
  function Harness({ graph }: { graph: Graph }) {
    const [config, setConfig] = useState<NodeConfig>(latest);
    latest = config;
    return (
      <NodeForm
        config={config}
        catalog={catalog}
        inputs={[]}
        editorContext={{ graph }}
        onChange={setConfig}
      />
    );
  }
  const { rerender } = render(<Harness graph={singleTradeGraph} />);

  const moreBtn = screen.getByRole("button", { name: /更多设置/ });
  expect(moreBtn).toHaveTextContent("默认");
  expect(screen.queryByRole("button", { name: /高级设置/ })).not.toBeInTheDocument();

  // 单交易节点图展开「更多设置」时，优先级直接位于其中并通过气泡提示给出保持默认 0 的说明
  fireEvent.click(moreBtn);
  expect(screen.getByRole("textbox", { name: "优先级" })).toBeInTheDocument();
  const priorityTipBtn = screen.getByRole("button", { name: "优先级说明" });
  await user.hover(priorityTipBtn);
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    "当前工作流仅 1 个启用交易节点，保持默认 0 即可。",
  );
  await user.unhover(priorityTipBtn);

  // 多交易节点图切换为冲突与资金分配优先级说明
  rerender(<Harness graph={multiTradeGraph} />);
  await user.hover(screen.getByRole("button", { name: "优先级说明" }));
  expect(await screen.findByRole("tooltip")).toHaveTextContent(
    /同轮多交易节点冲突.*数字越小越优先；同级冲突跳过。/,
  );

  fireEvent.change(screen.getByRole("textbox", { name: "优先级" }), { target: { value: "-1" } });
  expect(latest.kind === "trade" && latest.rule.priority).toBe(-1);
  const clampCheckbox = screen.getByRole("checkbox", { name: "超涨跌停自动截断" });
  expect(clampCheckbox).not.toBeChecked();
  fireEvent.click(clampCheckbox);
  expect(latest.kind === "trade" && latest.rule.pricing?.clamp_to_limits).toBe(true);
  fireEvent.click(moreBtn);
  expect(moreBtn).toHaveTextContent("超涨跌停截断");
  expect(moreBtn).toHaveTextContent("优先级 -1");
});

it("交易节点价格基准提供三模式标注盘口方向，指定价格下支持 6 个常用快捷按钮", async () => {
  const user = userEvent.setup();
  let latest: NodeConfig = {
    kind: "trade",
    action: "buy",
    unit_scope: "fixed",
    unit_ids: ["u1"],
    sizing: {
      mode: "fixed_shares",
      value: constantOperand(100, "shares"),
      direction: "both",
      min_delta_unit: "amount",
      scale_with_position_limit: true,
      reserve_for_remaining_quota: false,
    },
    rule: {
      priority: 0,
      pricing: {
        mode: "value",
        rank: null,
        value: fieldRefOperand("market", "previous_close"),
        offset_mode: "none",
        offset_value: "0",
        clamp_to_limits: false,
      },
      confirmation: "manual",
      shortage_policy: "best_effort",
    },
  };
  function Harness() {
    const [config, setConfig] = useState<NodeConfig>(latest);
    latest = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Harness />);

  // 指定价格下展示 6 个快捷价格按钮
  for (const label of ["最新价", "涨停价", "跌停价", "开盘价", "昨收价", "固定价"]) {
    expect(screen.getByRole("button", { name: label })).toBeInTheDocument();
  }
  await user.click(screen.getByRole("button", { name: "涨停价" }));
  expect(latest.kind === "trade" && latest.rule.pricing?.value).toEqual(fieldRefOperand("market", "upper_limit"));
  await user.click(screen.getByRole("button", { name: "固定价" }));
  expect(latest.kind === "trade" && latest.rule.pricing?.value).toEqual(constantOperand(0, "yuan"));

  // 买入节点：对手/同侧标明对应卖盘/买盘
  await user.click(screen.getByRole("combobox", { name: "价格基准" }));
  expect(await screen.findByRole("option", { name: "对手盘口（卖盘）" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "同侧盘口（买盘）" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "指定价格" })).toBeInTheDocument();
  await user.click(screen.getByRole("option", { name: "对手盘口（卖盘）" }));
  expect(latest.kind === "trade" && latest.rule.pricing?.mode).toBe("counterparty");

  // 卖出节点：对手/同侧标明对应买盘/卖盘
  await user.click(screen.getByRole("radio", { name: "卖出" }));
  await user.click(screen.getByRole("combobox", { name: "价格基准" }));
  expect(await screen.findByRole("option", { name: "对手盘口（买盘）" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "同侧盘口（卖盘）" })).toBeInTheDocument();
  await user.keyboard("{Escape}");

  // 调仓节点：使用无方向括号的对手盘口/同侧盘口
  await user.click(screen.getByRole("radio", { name: "调仓" }));
  await user.click(screen.getByRole("combobox", { name: "价格基准" }));
  expect(await screen.findByRole("option", { name: "对手盘口" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "同侧盘口" })).toBeInTheDocument();
  await user.keyboard("{Escape}");
});

it("参考证券选择器支持选择场内 ETF 作为行情参考基准并拒绝范围外代码", async () => {
  let saved: NodeConfig = routeCfg([
    {
      kind: "compare",
      left: fieldRefOperand("market", "change_rate"),
      comparison: { operator: "gt", threshold: constantOperand(0, "percent"), upper: null },
    },
  ]);
  function RouteHarness() {
    const [config, setConfig] = useState<NodeConfig>(saved);
    saved = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<RouteHarness />);

  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  fireEvent.click(screen.getByRole("button", { name: /参考证券/ }));
  await selectOption(screen.getByRole("combobox", { name: /参考证券/ }), "其他股票、场内 ETF 或指数…");

  const codeInput = await screen.findByLabelText(/参考证券代码/);
  fireEvent.change(codeInput, { target: { value: "510301" } });
  expect(await screen.findByText(/沪深普通 A 股、场内 ETF 或参考指数/)).toBeInTheDocument();

  fireEvent.change(codeInput, { target: { value: "159915" } });
  expect(screen.queryByText(/沪深普通 A 股、场内 ETF 或参考指数/)).not.toBeInTheDocument();
  const cond =
    saved.kind === "route" ? saved.rules[0]!.condition.items[0]! : undefined;
  expect(cond?.kind === "compare" && cond.left.kind === "field" && cond.left.security).toEqual({
    market: "SZ",
    code: "159915",
  });
});

it("设置单元仓位节点按端口连接控制单元范围与集合统计，并支持外部建议仓位字段", async () => {
  const unitCatalog: Catalog = {
    ...catalog,
    units: [
      {
        unit_id: "u-main",
        config: { name: "主仓", max_holdings: 5, max_single_position_pct: null, base_position_limit_pct: "1" },
        archived: false,
        cash: "100000",
        reserved_cash: "0",
        environment: "live",
        submission_paused: false,
        occupied_holding_quota: 1,
        blockers: [],
      },
    ],
  };

  let latest: NodeConfig = {
    kind: "position_limit",
    unit_scope: "fixed",
    unit_ids: [],
    duration: "today",
    operation: "set",
    value: { kind: "constant", value: 0.5, unit: "percent" },
  };

  function Harness({ connectedPort }: { connectedPort: "start" | "in" }) {
    const [config, setConfig] = useState<NodeConfig>(latest);
    latest = config;
    const inputs =
      connectedPort === "start"
        ? [{ edgeId: "e1", sourceNodeId: "trg", sourcePortId: "start", targetPortId: "start", label: "开盘入口", targetPortLabel: "启动" }]
        : [{ edgeId: "e2", sourceNodeId: "src", sourcePortId: "out", targetPortId: "in", label: "强势池", targetPortLabel: "触发集合" }];
    return <NodeForm config={config} catalog={unitCatalog} inputs={inputs} onChange={setConfig} />;
  }

  const { rerender, unmount } = render(<Harness connectedPort="start" />);
  // 连 start 时不支持沿用输入归属，固定显示指定单元列表
  expect(screen.queryByRole("radio", { name: "沿用输入归属" })).not.toBeInTheDocument();
  expect(screen.getByText(/不可同时连接「触发集合」端口/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("checkbox", { name: /主仓/ }));
  fireEvent.click(screen.getByRole("radio", { name: "持久基准" }));
  fireEvent.click(screen.getByRole("radio", { name: "仅下调" }));
  expect(latest).toMatchObject({
    kind: "position_limit",
    unit_scope: "fixed",
    unit_ids: ["u-main"],
    duration: "persistent",
    operation: "lower_only",
  });

  // 切换到引用字段并选择外部建议仓位
  await selectOption(screen.getByRole("combobox", { name: "目标总仓位上限 值来源" }), "引用字段");
  expect(latest).toMatchObject({
    kind: "position_limit",
    value: { kind: "field", namespace: "advice", field: "position_pct" },
  });

  // 切换为连 in（触发集合）：开放沿用输入归属与集合统计
  rerender(<Harness connectedPort="in" />);
  fireEvent.click(screen.getByRole("radio", { name: "沿用输入归属" }));
  expect(latest).toMatchObject({
    kind: "position_limit",
    unit_scope: "inherit",
    unit_ids: [],
  });
  await selectOption(screen.getByRole("combobox", { name: "目标总仓位上限 值来源" }), "集合统计");
  expect(latest).toMatchObject({
    kind: "position_limit",
    value: { kind: "set_stat", stat: "count" },
  });
  unmount();
});
