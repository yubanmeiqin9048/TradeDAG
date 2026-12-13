import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";

import { emptyUse, type NodeConfig } from "@/lib/graph";
import { selectRadixOption } from "@/test/radix";
import { NodeForm, type Catalog } from "./node-form";

const catalog: Catalog = {
  strategies: [], units: [], formulas: [{
    formula_id: "macd", name: "MACD", text: "DIF:1;DEA:2;柱值:3;", archived: false,
    parameters: [{ name: "N", kind: "integer", default: 12, minimum: 1, maximum: 100 }],
    outputs: ["DIF", "DEA", "柱值"].map((name) => ({ name, kind: "number" })),
  }],
};

const routeCfg = (
  items: Extract<NodeConfig, { kind: "route" }>["rules"][number]["condition"]["items"],
  combine: "all" | "any" = "all",
): NodeConfig => ({
  kind: "route",
  rules: [{ port_id: "rule-1", name: "满足", condition: { kind: "group", combine, items }, custom_name: false }],
});

it("一个条件内各输出分别设置阈值和范围，保留参数及组合方式", () => {
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([{
        kind: "formula", use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 15 } },
        comparisons: { DIF: { operator: "between", threshold: -2, upper: 2 } }, combine: "all",
      }], "any"),
    );
    saved = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  fireEvent.click(screen.getByLabelText("DEA"));
  fireEvent.click(screen.getByLabelText("柱值"));
  fireEvent.click(within(screen.getByRole("radiogroup", { name: "输出组合" })).getByRole("radio", { name: "任一满足" }));
  selectRadixOption(screen.getByRole("combobox", { name: "DEA 比较符" }), /小于等于/);
  fireEvent.change(screen.getByLabelText("DEA 阈值"), { target: { value: "5" } });
  expect(saved!).toMatchObject({
    kind: "route",
    rules: [{
      port_id: "rule-1", name: "满足", condition: {
        kind: "group", combine: "any", items: [{
          kind: "formula", use: { formula_id: "macd", outputs: ["DIF", "DEA", "柱值"], parameters: { N: 15 } },
          comparisons: { DIF: { operator: "between", threshold: -2, upper: 2 }, DEA: { operator: "le", threshold: 5, upper: null }, 柱值: { operator: "gt", threshold: 0, upper: null } }, combine: "any",
        }],
      },
    }],
  });
  expect(screen.getAllByRole("button", { name: "删除条件" })).toHaveLength(1);
  expect(screen.queryByText("追加为新条件")).not.toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("DIF"));
  const firstItem = saved!.kind === "route" ? saved!.rules[0]!.condition.items[0] : undefined;
  expect(firstItem).toMatchObject({ use: { outputs: ["DEA", "柱值"] }, comparisons: { DEA: { threshold: 5 } } });
  expect(firstItem?.kind === "formula" && firstItem.comparisons).not.toHaveProperty("DIF");
  fireEvent.click(screen.getByLabelText("DIF"));
  expect(screen.getByLabelText("DIF 阈值")).toHaveValue("0");
  expect(screen.getByLabelText("DEA 阈值")).toHaveValue("5");
  expect(JSON.stringify(saved!)).not.toContain('"output":');
});

const singleSignal: Catalog["formulas"][number] = {
  formula_id: "price-cross",
  name: "均线金叉",
  text: "现价:C; 金叉:CROSS(C,MA(C,5));",
  parameters: [],
  outputs: [{ name: "现价", kind: "number" }, { name: "金叉", kind: "signal" }],
  archived: false,
};

it.each([
  { formula: singleSignal, output: "金叉", operator: "eq" as const, threshold: 1 },
  {
    formula: {
      ...singleSignal,
      formula_id: "price-cross-both",
      name: "均线双向信号",
      text: `${singleSignal.text} 死叉:CROSS(MA(C,5),C);`,
      outputs: [...singleSignal.outputs, { name: "死叉", kind: "signal" as const }],
    },
    output: "现价", operator: "gt" as const, threshold: 0,
  },
])("选择 $formula.name 时默认以 $output 判断分流条件", ({ formula, output, operator, threshold }) => {
  const initial: NodeConfig = routeCfg([{
    kind: "formula", combine: "all",
    use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 15 } },
    comparisons: { DIF: { operator: "ge", threshold: 2, upper: null } },
  }]);
  let saved: NodeConfig = initial;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(initial);
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas: [...catalog.formulas, formula] }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  selectRadixOption(screen.getByRole("combobox", { name: "公式" }), formula.name);
  expect(saved).toEqual(routeCfg([{
    kind: "formula", combine: "all",
    use: { ...emptyUse(), formula_id: formula.formula_id, outputs: [output] },
    comparisons: { [output]: { operator, threshold, upper: null } },
  }]));
});

const boardFilter: Catalog["formulas"][number] = {
  formula_id: "builtin-exclude-board",
  name: "基础筛选 · 板块排除",
  text: "科创板:=CODELIKE('688'); NOT(科创板 AND STAR=1);",
  parameters: [{ name: "STAR", kind: "integer", default: 1, minimum: 0, maximum: 1 }],
  outputs: [],
  archived: false,
};

it("条件分流节点选择仅筛选公式时直接判断条件，不配置命名输出或比较", () => {
  let saved: NodeConfig;
  const inputs = { ...emptyUse().inputs, window: 60 };
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([{
        kind: "formula", combine: "any",
        use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF", "DEA"], parameters: { N: 15 }, inputs },
        comparisons: {
          DIF: { operator: "ge", threshold: 0, upper: null },
          DEA: { operator: "gt", threshold: 2, upper: null },
        },
      }], "any"),
    );
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas: [...catalog.formulas, boardFilter] }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  selectRadixOption(screen.getByRole("combobox", { name: "公式" }), /板块排除/);
  expect(saved!).toEqual(routeCfg([{
    kind: "formula",
    use: { formula_id: boardFilter.formula_id, outputs: [], parameters: { STAR: 1 }, inputs },
    comparisons: {},
    combine: "all",
  }], "any"));
  expect(screen.getByText("末尾未命名表达式为真时通过，无需选择输出或设置比较规则。")).toBeInTheDocument();
  expect(screen.queryByText("选择输出")).not.toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: /比较符/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("radiogroup", { name: "输出组合" })).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("STAR"), { target: { value: "0" } });
  expect(saved!).toMatchObject({ rules: [{ condition: { items: [{ use: { outputs: [], parameters: { STAR: 0 } }, comparisons: {}, combine: "all" }] } }] });
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.getByText("板块排除(0) · 条件为真时通过")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  selectRadixOption(screen.getByRole("combobox", { name: "公式" }), "MACD");
  expect(screen.getByLabelText("DIF 阈值")).toHaveValue("0");
});

it("排序仍默认选择首输出，且可批量追加但不提供仅筛选公式", () => {
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>({
      kind: "sort", method: "lexicographic", terms: [{
        use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 15 } },
        direction: "descending", weight: 1,
      }],
    });
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas: [...catalog.formulas, singleSignal, boardFilter] }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.keyDown(screen.getByRole("combobox", { name: "公式" }), { key: "ArrowDown" });
  expect(screen.queryByRole("option", { name: /板块排除/ })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("option", { name: singleSignal.name }));
  expect(saved!).toMatchObject({ terms: [{ use: { formula_id: singleSignal.formula_id, outputs: ["现价"] } }] });
  selectRadixOption(screen.getByRole("combobox", { name: "公式" }), "MACD");
  fireEvent.click(screen.getByLabelText("DEA"));
  fireEvent.click(screen.getByRole("button", { name: /追加为新排序项/ }));
  expect(saved!.kind === "sort" && saved!.terms.map((term) => term.use.outputs)).toEqual([["DIF"], ["DEA"]]);
});


it("保存后重开保留各输出规则，切换公式时清除旧规则", () => {
  const [numeric] = catalog.formulas;
  const withSignal: Catalog["formulas"][number] = {
    ...numeric,
    text: `${numeric.text} 金叉:1;`,
    outputs: [...numeric.outputs, { name: "金叉", kind: "signal" }],
  };
  const formulas = [withSignal, { ...numeric, formula_id: "other", name: "另一公式" }];
  const initial: NodeConfig = routeCfg([{
    kind: "formula", combine: "any",
    use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF", "DEA"], parameters: { N: 15 } },
    comparisons: {
      DIF: { operator: "between", threshold: -2, upper: 2 },
      DEA: { operator: "le", threshold: 5, upper: null },
    },
  }]);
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
  expect(screen.getByLabelText("DIF 下限")).toHaveValue("-2");
  expect(screen.getByLabelText("DEA 阈值")).toHaveValue("5");
  selectRadixOption(screen.getByRole("combobox", { name: "公式" }), "另一公式");
  expect(saved).toMatchObject({ rules: [{ condition: { items: [{
    use: { formula_id: "other", outputs: ["DIF"], parameters: { N: 12 } },
    comparisons: { DIF: { operator: "gt", threshold: 0, upper: null } },
  }] } }] });
  expect(screen.getByLabelText("DIF 阈值")).toHaveValue("0");
  expect(screen.queryByLabelText("DEA 阈值")).not.toBeInTheDocument();
});

it("多项排序支持一键上移下移调整优先级顺序", () => {
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>({
      kind: "sort",
      method: "lexicographic",
      terms: [
        { use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 12 } }, direction: "descending", weight: 1 },
        { use: { ...emptyUse(), formula_id: "macd", outputs: ["DEA"], parameters: { N: 12 } }, direction: "ascending", weight: 1 },
      ],
    });
    saved = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: "上移排序项 2" }));
  expect(saved!.kind === "sort" && saved!.terms.map((term) => term.use.outputs[0])).toEqual(["DEA", "DIF"]);
  fireEvent.click(screen.getByRole("button", { name: "下移排序项 1" }));
  expect(saved!.kind === "sort" && saved!.terms.map((term) => term.use.outputs[0])).toEqual(["DIF", "DEA"]);
});

it("来源节点按插件分组选择同名策略并提示缺失插件状态", () => {
  const grouped: Catalog = {
    ...catalog,
    strategies: [
      {
        plugin_id: "alpha_src",
        plugin_name: "来源甲",
        available: true,
        reason: null,
        strategies: [{ plugin_id: "alpha_src", strategy_id: "top10", name: "精选十股" }],
      },
      {
        plugin_id: "beta_src",
        plugin_name: "来源乙",
        available: true,
        reason: null,
        strategies: [{ plugin_id: "beta_src", strategy_id: "top10", name: "精选十股" }],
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
  fireEvent.click(within(betaGroup).getByRole("option", { name: "精选十股" }));
  expect(saved).toEqual({ kind: "source", plugin_id: "beta_src", strategy_id: "top10" });
  expect(screen.queryByText(/缺失或未启用/)).not.toBeInTheDocument();
});

it("分流条件初始统一折叠（仅一条时也折叠），仅点击添加条件时新条件展开", () => {
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([{
        kind: "formula",
        combine: "all",
        use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 12 } },
        comparisons: { DIF: { operator: "gt", threshold: 0, upper: null } },
      }]),
    );
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  expect(screen.getByRole("button", { name: /条件 1/ })).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("combobox", { name: "公式" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "添加条件" }));
  expect(screen.getByRole("button", { name: /条件 1/ })).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByRole("button", { name: /条件 2/ })).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("combobox", { name: "公式" })).toBeInTheDocument();
});

it("公式选择器点击弹出下拉菜单手选，且支持输入关键词搜索过滤", () => {
  let saved: NodeConfig;
  const formulas = [...catalog.formulas, singleSignal, boardFilter];
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([{
        kind: "formula",
        combine: "all",
        use: emptyUse(),
        comparisons: {},
      }]),
    );
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  const combo = screen.getByRole("combobox", { name: "公式" });

  // 点击弹出全部候选，可手选
  fireEvent.click(combo);
  expect(screen.getByRole("option", { name: "MACD" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: "均线金叉" })).toBeInTheDocument();
  expect(screen.getByRole("option", { name: /板块排除/ })).toBeInTheDocument();

  // 输入搜索过滤候选并回车选中
  fireEvent.change(combo, { target: { value: "金叉" } });
  expect(screen.queryByRole("option", { name: "MACD" })).not.toBeInTheDocument();
  expect(screen.getByRole("option", { name: "均线金叉" })).toBeInTheDocument();
  fireEvent.keyDown(combo, { key: "Enter" });
  expect(saved!).toMatchObject({ rules: [{ condition: { items: [{ use: { formula_id: singleSignal.formula_id } }] } }] });
  expect(combo).toHaveValue("均线金叉");

  // 再次点击弹出完整列表（未残留搜索词）并可手选其他公式；输入无匹配时提示且 Escape 还原显示
  fireEvent.click(combo);
  expect(screen.getByRole("option", { name: "MACD" })).toBeInTheDocument();
  fireEvent.change(combo, { target: { value: "不存在的公式" } });
  expect(screen.getByText("没有匹配的公式")).toBeInTheDocument();
  fireEvent.keyDown(combo, { key: "Escape" });
  expect(combo).toHaveValue("均线金叉");
  expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
});

it("集合运算差集表单按显式端口展示被减数与减数，不提供旧主输入下拉", () => {
  const onChange = vi.fn();
  render(
    <NodeForm
      config={{ kind: "set", operation: "difference" }}
      catalog={catalog}
      inputs={[
        { targetPortId: "subtrahend", label: "选股来源 · 候选输出 (B)" },
        { targetPortId: "minuend", label: "选股来源 · 候选输出 (A)" },
      ]}
      onChange={onChange}
    />,
  );
  expect(screen.queryByLabelText("主输入")).not.toBeInTheDocument();
  expect(screen.getByText("被减数")).toBeInTheDocument();
  expect(screen.getByText("选股来源 · 候选输出 (A)")).toBeInTheDocument();
  expect(screen.getByText("减数")).toBeInTheDocument();
  expect(screen.getByText("选股来源 · 候选输出 (B)")).toBeInTheDocument();
});

it("支持编辑、保存和重开嵌套条件组，且多输出组合独立于所属条件组", () => {
  let saved: NodeConfig;
  function Editor({ initial }: { initial: NodeConfig }) {
    const [config, setConfig] = useState<NodeConfig>(initial);
    saved = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  const start = routeCfg(
    [
      {
        kind: "formula",
        use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 12 } },
        comparisons: { DIF: { operator: "gt", threshold: 0, upper: null } },
        combine: "all",
      },
    ],
    "all",
  );
  render(<Editor initial={start} />);

  // 顶层添加嵌套子组（默认与父组相反的 any），在子组内编辑多输出公式并保持输出组合为 all，独立于子组的 any
  fireEvent.click(screen.getByRole("button", { name: "添加条件组" }));
  const subGroup = screen.getByRole("region", { name: "条件组 2" });
  expect(
    within(within(subGroup).getByRole("radiogroup", { name: "条件组 2 组合" })).getByRole("radio", {
      name: "任一满足（或）",
    }),
  ).toBeChecked();

  // 在子组内展开第一条条件、选择 MACD 多输出（DIF + DEA）且保持输出组合为全部满足，再追加一条标量条件
  fireEvent.click(within(subGroup).getByRole("button", { name: /条件 2\.1/ }));
  selectRadixOption(within(subGroup).getByRole("combobox", { name: "公式" }), "MACD");
  fireEvent.click(within(subGroup).getByLabelText("DEA"));
  fireEvent.change(within(subGroup).getByLabelText("DEA 阈值"), { target: { value: "3" } });
  fireEvent.click(within(subGroup).getByRole("button", { name: "添加条件" }));
  fireEvent.click(
    within(within(subGroup).getByRole("radiogroup", { name: "判断依据" })).getByRole("radio", { name: "排序名次" }),
  );
  fireEvent.change(within(subGroup).getByLabelText("排序名次 阈值"), { target: { value: "5" } });

  // 验证嵌套结构与独立组合方式
  expect(saved!).toMatchObject({
    kind: "route",
    rules: [
      {
        port_id: "rule-1",
        condition: {
          kind: "group",
          combine: "all",
          items: [
            { kind: "formula", use: { formula_id: "macd", outputs: ["DIF"] }, combine: "all" },
            {
              kind: "group",
              combine: "any",
              items: [
                {
                  kind: "formula",
                  use: { formula_id: "macd", outputs: ["DIF", "DEA"] },
                  comparisons: {
                    DIF: { operator: "gt", threshold: 0, upper: null },
                    DEA: { operator: "gt", threshold: 3, upper: null },
                  },
                  combine: "all",
                },
                { kind: "scalar", value: "rank", comparison: { operator: "gt", threshold: 5, upper: null } },
              ],
            },
          ],
        },
      },
    ],
  });

  // 模拟保存后重开：完整回显嵌套组、组合方式、独立多输出组合及阈值，且支持删除子组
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
  expect(
    within(within(reopenedGroup).getByRole("radiogroup", { name: "输出组合" })).getByRole("radio", {
      name: "全部满足",
    }),
  ).toBeChecked();
  expect(within(reopenedGroup).getByLabelText("DEA 阈值")).toHaveValue("3");

  // 删除嵌套子组后仅剩顶层条件 1
  fireEvent.click(within(reopenedGroup).getByRole("button", { name: "删除条件组" }));
  expect(screen.queryByRole("region", { name: "条件组 2" })).not.toBeInTheDocument();
  expect(saved!.kind === "route" && saved!.rules[0]!.condition.items).toHaveLength(1);
});
