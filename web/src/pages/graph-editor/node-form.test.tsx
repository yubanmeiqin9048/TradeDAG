import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { renderWithRouter as render } from "@/test/router";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { vi } from "vitest";

import { api, type Definition } from "@/api/resources";
import { constantOperand, emptyUse, type NodeConfig } from "@/lib/graph";
import { selectOption } from "@/test/ui";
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
  name = "满足",
  show_incomputable = false,
): NodeConfig => ({
  kind: "route",
  match_mode: "exclusive",
  show_other: true,
  show_incomputable, unit_ids: [],
  rules: [{ port_id: "rule-1", name, condition: { kind: "group", combine, items }, custom_name: false, pass_mode: "every_match" as const }],
});

it("一个条件内各输出分别设置阈值和范围，保留参数及组合方式", async () => {
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([{
        kind: "formula", use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 15 } },
        comparisons: { DIF: { operator: "between", threshold: constantOperand(-2), upper: constantOperand(2) } }, combine: "all",
      }], "any"),
    );
    saved = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  fireEvent.click(screen.getByRole("checkbox", { name: "DEA" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "柱值" }));
  fireEvent.click(within(screen.getByRole("radiogroup", { name: "输出组合" })).getByRole("radio", { name: "任一满足" }));
  await selectOption(screen.getByRole("combobox", { name: "DEA 比较符" }), /小于等于/);
  fireEvent.change(screen.getByLabelText("DEA 阈值"), { target: { value: "5" } });
  expect(saved!).toMatchObject({
    kind: "route",
    match_mode: "exclusive",
    rules: [{
      port_id: "rule-1", custom_name: false, pass_mode: "every_match" as const, condition: {
        kind: "group", combine: "any", items: [{
          kind: "formula", use: { formula_id: "macd", outputs: ["DIF", "DEA", "柱值"], parameters: { N: 15 } },
          comparisons: { DIF: { operator: "between", threshold: constantOperand(-2), upper: constantOperand(2) }, DEA: { operator: "le", threshold: constantOperand(5), upper: null }, 柱值: { operator: "gt", threshold: constantOperand(0), upper: null } }, combine: "any",
        }],
      },
    }],
  });
  expect(screen.getAllByRole("button", { name: "删除条件" })).toHaveLength(1);
  expect(screen.queryByText("追加为新条件")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", { name: "DIF" }));
  const firstItem = saved!.kind === "route" ? saved!.rules[0]!.condition.items[0] : undefined;
  expect(firstItem).toMatchObject({ use: { outputs: ["DEA", "柱值"] }, comparisons: { DEA: { threshold: constantOperand(5) } } });
  expect(firstItem?.kind === "formula" && firstItem.comparisons).not.toHaveProperty("DIF");
  fireEvent.click(screen.getByRole("checkbox", { name: "DIF" }));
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
])("选择 $formula.name 时默认以 $output 判断分流条件", async ({ formula, output, operator, threshold }) => {
  const initial: NodeConfig = routeCfg([{
    kind: "formula", combine: "all",
    use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 15 } },
    comparisons: { DIF: { operator: "ge", threshold: constantOperand(2), upper: null } },
  }]);
  let saved: NodeConfig = initial;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(initial);
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas: [...catalog.formulas, formula] }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  await selectOption(screen.getByRole("combobox", { name: "公式" }), formula.name);
  expect(saved).toEqual(
    routeCfg(
      [{
        kind: "formula", combine: "all",
        use: { ...emptyUse(), formula_id: formula.formula_id, outputs: [output] },
        comparisons: { [output]: { operator, threshold: constantOperand(threshold), upper: null } },
      }],
      "all",
      `${formula.name}.${output} · ${output} ${operator === "eq" ? "= 是" : `> ${threshold}`}`,
    ),
  );
});

const boardFilter: Catalog["formulas"][number] = {
  formula_id: "builtin-exclude-board",
  name: "基础筛选 · 板块排除",
  text: "科创板:=CODELIKE('688'); NOT(科创板 AND STAR=1);",
  parameters: [{ name: "STAR", kind: "integer", default: 1, minimum: 0, maximum: 1 }],
  outputs: [],
  archived: false,
};

it("条件分流节点选择仅筛选公式时直接判断条件，不配置命名输出或比较", async () => {
  let saved: NodeConfig;
  const inputs = { ...emptyUse().inputs, window: 60 };
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([{
        kind: "formula", combine: "any",
        use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF", "DEA"], parameters: { N: 15 }, inputs },
        comparisons: {
          DIF: { operator: "ge", threshold: constantOperand(0), upper: null },
          DEA: { operator: "gt", threshold: constantOperand(2), upper: null },
        },
      }], "any"),
    );
    saved = config;
    return <NodeForm config={config} catalog={{ ...catalog, formulas: [...catalog.formulas, boardFilter] }} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  await selectOption(screen.getByRole("combobox", { name: "公式" }), /板块排除/);
  expect(saved!).toEqual(routeCfg([{
    kind: "formula",
    use: { formula_id: boardFilter.formula_id, outputs: [], parameters: { STAR: 1 }, inputs },
    comparisons: {},
    combine: "all",
  }], "any", "板块排除(1) · 条件为真时通过"));
  expect(screen.getByText("末尾表达式为真时通过，无需设置比较规则。")).toBeInTheDocument();
  expect(screen.queryByText("选择输出")).not.toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: /比较符/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("radiogroup", { name: "输出组合" })).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("STAR"), { target: { value: "0" } });
  expect(saved!).toMatchObject({ rules: [{ condition: { items: [{ use: { outputs: [], parameters: { STAR: 0 } }, comparisons: {}, combine: "all" }] } }] });
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.getAllByText("板块排除(0) · 条件为真时通过").length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  await selectOption(screen.getByRole("combobox", { name: "公式" }), "MACD");
  expect(screen.getByLabelText("DIF 阈值")).toHaveValue("0");
});

it("排序仍默认选择首输出，且可批量追加但不提供仅筛选公式", async () => {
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
  await selectOption(screen.getByRole("combobox", { name: "公式" }), "MACD");
  fireEvent.click(screen.getByRole("checkbox", { name: "DEA" }));
  fireEvent.click(screen.getByRole("button", { name: /追加为新排序项/ }));
  expect(saved!.kind === "sort" && saved!.terms.map((term) => term.use?.outputs)).toEqual([["DIF"], ["DEA"]]);
});


it("保存后重开保留各输出规则，切换公式时清除旧规则", async () => {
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
      DIF: { operator: "between", threshold: constantOperand(-2), upper: constantOperand(2) },
      DEA: { operator: "le", threshold: constantOperand(5), upper: null },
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
  await selectOption(screen.getByRole("combobox", { name: "公式" }), "另一公式");
  expect(saved).toMatchObject({ rules: [{ condition: { items: [{
    use: { formula_id: "other", outputs: ["DIF"], parameters: { N: 12 } },
    comparisons: { DIF: { operator: "gt", threshold: constantOperand(0), upper: null } },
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
  expect(saved!.kind === "sort" && saved!.terms.map((term) => term.use?.outputs[0])).toEqual(["DEA", "DIF"]);
  fireEvent.click(screen.getByRole("button", { name: "下移排序项 1" }));
  expect(saved!.kind === "sort" && saved!.terms.map((term) => term.use?.outputs[0])).toEqual(["DIF", "DEA"]);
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
  const betaOpt = within(betaGroup).getByRole("option", { name: "精选十股" });
  await userEvent.click(betaOpt);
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
        comparisons: { DIF: { operator: "gt", threshold: constantOperand(0), upper: null } },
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

it("公式选择器点击弹出下拉菜单手选，且支持输入关键词搜索过滤", async () => {
  const user = userEvent.setup();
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
  expect(saved!).toMatchObject({ rules: [{ condition: { items: [{ use: { formula_id: singleSignal.formula_id } }] } }] });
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

it("支持编辑、保存和重开嵌套条件组，且多输出组合独立于所属条件组", async () => {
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
        comparisons: { DIF: { operator: "gt", threshold: constantOperand(0), upper: null } },
        combine: "all",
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
  await selectOption(within(subGroup).getByRole("combobox", { name: "公式" }), "MACD");
  fireEvent.click(within(subGroup).getByRole("checkbox", { name: "DEA" }));
  fireEvent.change(within(subGroup).getByLabelText("DEA 阈值"), { target: { value: "3" } });
  fireEvent.click(within(subGroup).getByRole("button", { name: "添加条件" }));
  fireEvent.click(
    within(within(subGroup).getByRole("radiogroup", { name: "条件形式" })).getByRole("radio", { name: "数值比较" }),
  );
  await selectOption(within(subGroup).getByRole("combobox", { name: "左侧类型" }), "排序名次");
  fireEvent.change(within(subGroup).getByLabelText("比较 阈值"), { target: { value: "5" } });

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
            { kind: "formula", use: { formula_id: "macd", outputs: ["DIF"] }, combine: "all" },
            {
              kind: "group",
              combine: "any",
              items: [
                {
                  kind: "formula",
                  use: { formula_id: "macd", outputs: ["DIF", "DEA"] },
                  comparisons: {
                    DIF: { operator: "gt", threshold: constantOperand(0), upper: null },
                    DEA: { operator: "gt", threshold: constantOperand(3), upper: null },
                  },
                  combine: "all",
                },
                { kind: "compare", left: { kind: "field", namespace: "sort", field: "rank", unit_scope: "current" }, comparison: { operator: "gt", threshold: constantOperand(5), upper: null } },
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
  expect(
    within(within(reopenedGroup).getByRole("radiogroup", { name: "输出组合" })).getByRole("radio", {
      name: "全部满足",
    }),
  ).toBeChecked();
  expect(within(reopenedGroup).getByLabelText("DEA 阈值")).toHaveValue("3");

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
              kind: "formula",
              use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 15 } },
              comparisons: { DIF: { operator: "ge", threshold: constantOperand(20), upper: null } },
              combine: "all",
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
  fireEvent.change(screen.getByLabelText("DIF 阈值"), { target: { value: "25" } });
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
  fireEvent.change(screen.getByLabelText("DIF 阈值"), { target: { value: "30" } });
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

it("统一数值操作数面板支持两侧独立选同公式不同参数、套用参数预设，保存重开不丢参数并按能力门控名次/得分", async () => {
  const maFormula: Catalog["formulas"][number] = {
    formula_id: "ma",
    name: "技术 · 均线",
    text: "均线:MA(C,N);",
    parameters: [{ name: "N", kind: "integer", default: 5, minimum: 1, maximum: 120 }],
    outputs: [{ name: "均线", kind: "number" }],
    archived: false,
  };
  const presetSpy = vi.spyOn(api, "presets").mockResolvedValue({
    items: [
      { preset_id: "p-ma20", formula_id: "ma", name: "20日均线", parameters: { N: 20 } },
    ],
    total: 1,
    refreshed_at: "2026-12-05T01:00:00Z",
  });

  try {
    let saved: NodeConfig;
    function Editor({ initial, ranked = false, scored = false }: { initial: NodeConfig; ranked?: boolean; scored?: boolean }) {
      const [config, setConfig] = useState<NodeConfig>(initial);
      saved = config;
      return (
        <NodeForm
          config={config}
          catalog={{ strategies: [], units: [], formulas: [maFormula] }}
          inputs={[]}
          onChange={setConfig}
          routeContext={{ ranked, scored }}
        />
      );
    }

    const start = routeCfg([{ kind: "formula", use: emptyUse(), comparisons: {}, combine: "all" }]);
    render(<Editor initial={start} ranked={false} scored={false} />);

    fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
    fireEvent.click(
      within(screen.getByRole("radiogroup", { name: "条件形式" })).getByRole("radio", { name: "数值比较" }),
    );

    await selectOption(screen.getByRole("combobox", { name: "左侧 公式" }), "技术 · 均线");
    fireEvent.change(screen.getByLabelText("左侧 N"), { target: { value: "5" } });

    await selectOption(screen.getByRole("combobox", { name: "比较 右侧类型" }), "公式输出");
    await selectOption(screen.getByRole("combobox", { name: "比较 右侧 公式" }), "技术 · 均线");

    const rightPresetSelect = await waitFor(() =>
      screen.getByRole("combobox", { name: "比较 右侧 参数预设" }),
    );
    await selectOption(rightPresetSelect, "20日均线");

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
                left: { kind: "formula", output: "均线", use: { formula_id: "ma", outputs: ["均线"], parameters: { N: 5 } } },
                comparison: {
                  operator: "gt",
                  threshold: { kind: "formula", output: "均线", use: { formula_id: "ma", outputs: ["均线"], parameters: { N: 20 } } },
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
    render(<Editor initial={JSON.parse(persisted) as NodeConfig} ranked={false} scored={false} />);
    fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
    expect(screen.getByLabelText("左侧 N")).toHaveValue("5");
    expect(screen.getByLabelText("比较 右侧 N")).toHaveValue("20");
  } finally {
    presetSpy.mockRestore();
  }
});

it("按上游能力门控排序名次与得分选项，改线丢失能力时在规则列表、收起条件项与操作数编辑区即时警告", () => {
  const maFormula: Catalog["formulas"][number] = {
    formula_id: "ma",
    name: "技术 · 均线",
    text: "均线:MA(C,5);",
    parameters: [],
    outputs: [{ name: "均线", kind: "number" }],
    archived: false,
  };
  const catalog: Catalog = { strategies: [], units: [], formulas: [maFormula] };

  function Editor({
    initial,
    ranked,
    scored,
  }: {
    initial: NodeConfig;
    ranked: boolean;
    scored: boolean;
  }) {
    const [config, setConfig] = useState<NodeConfig>(initial);
    return (
      <NodeForm
        config={config}
        catalog={catalog}
        inputs={[]}
        onChange={setConfig}
        routeContext={{ ranked, scored }}
      />
    );
  }

  const compareStart = routeCfg([
    {
      kind: "compare",
      left: { kind: "constant", value: 1 , unit: "number"},
      comparison: { operator: "le", threshold: constantOperand(2), upper: null },
    },
  ]);

  const { rerender } = render(<Editor initial={compareStart} ranked={false} scored={false} />);
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  const openLeftOptions = () => {
    const trigger = screen.getByRole("combobox", { name: "左侧类型" });
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    const names = screen.getAllByRole("option").map((el) => el.textContent ?? "");
    fireEvent.keyDown(trigger, { key: "Escape" });
    return names;
  };
  expect(openLeftOptions()).toEqual(["常量", "引用字段", "内联表达式", "公式输出", "集合统计"]);

  rerender(<Editor initial={compareStart} ranked={true} scored={false} />);
  expect(openLeftOptions()).toEqual(["常量", "引用字段", "内联表达式", "公式输出", "集合统计", "排序名次"]);

  rerender(<Editor initial={compareStart} ranked={true} scored={true} />);
  expect(openLeftOptions()).toEqual(["常量", "引用字段", "内联表达式", "公式输出", "集合统计", "排序名次", "排序得分"]);

  cleanup();

  const multiRule: NodeConfig = {
    kind: "route",
    match_mode: "exclusive",
    show_other: true,
    show_incomputable: false, unit_ids: [],
    rules: [
      {
        port_id: "rule-1",
        name: "均线达标",
        custom_name: true, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "formula",
              use: { ...emptyUse(), formula_id: "ma", outputs: ["均线"] },
              comparisons: { 均线: { operator: "gt", threshold: constantOperand(10), upper: null } },
              combine: "all",
            },
          ],
        },
      },
      {
        port_id: "rule-2",
        name: "核心前二",
        custom_name: true, pass_mode: "every_match" as const,
        condition: {
          kind: "group",
          combine: "all",
          items: [
            {
              kind: "compare",
              left: { kind: "field", namespace: "sort", field: "rank", unit_scope: "current" },
              comparison: { operator: "le", threshold: constantOperand(2), upper: null },
            },
            {
              kind: "compare",
              left: { kind: "field", namespace: "sort", field: "score", unit_scope: "current" },
              comparison: { operator: "ge", threshold: constantOperand(60), upper: null },
            },
          ],
        },
      },
    ],
  };

  const view = render(<Editor initial={multiRule} ranked={true} scored={true} />);
  expect(view.queryByRole("alert")).not.toBeInTheDocument();

  view.rerender(<Editor initial={multiRule} ranked={true} scored={false} />);
  expect(view.getByRole("alert")).toHaveTextContent(/核心前二.*排序得分/);
  const rule2Card = view.container.querySelector("[data-panel-rule='rule-2']") as HTMLElement;
  expect(within(rule2Card).getByText("缺少排序得分")).toBeInTheDocument();

  view.rerender(<Editor initial={multiRule} ranked={false} scored={false} />);
  expect(view.getByRole("alert")).toHaveTextContent(/核心前二.*排序名次、排序得分/);
  expect(within(rule2Card).getByText("缺少排序名次、排序得分")).toBeInTheDocument();

  fireEvent.click(within(rule2Card).getByRole("button", { name: /^核心前二/ }));
  expect(screen.getByRole("button", { name: /条件 1/ })).toHaveTextContent("缺少排序名次");
  expect(screen.getByRole("button", { name: /条件 2/ })).toHaveTextContent("缺少排序得分");

  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.getByText(/上游未提供可用排序名次/)).toBeInTheDocument();
});

test("RouteForm 对确定遮蔽、重复与区间矛盾在对应规则上展示非阻断警告，调序后清空且不同参数不误报", () => {
  const maFormula: Definition = {
    formula_id: "ma",
    name: "技术 · 均线",
    text: "均线:MA(C,N);",
    parameters: [{ name: "N", kind: "integer", default: 5, minimum: 1, maximum: 120 }],
    outputs: [{ name: "均线", kind: "number" }],
    archived: false,
  };
  const makeUse = (n: number) => ({
    ...emptyUse(),
    formula_id: "ma",
    outputs: ["均线"],
    parameters: { N: n },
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
          comparison: { operator: "ge" as const, threshold: { kind: "constant" as const, value: threshold , unit: "number" as const}, upper: null },
        },
      ],
    },
  });

  function Editor({ initial }: { initial: NodeConfig }) {
    const [config, setConfig] = useState<NodeConfig>(initial);
    return (
      <NodeForm
        config={config}
        catalog={{ strategies: [], units: [], formulas: [maFormula] }}
        inputs={[]}
        onChange={setConfig}
      />
    );
  }

  const { container, unmount } = render(
    <Editor
      initial={{
        kind: "route",
        match_mode: "exclusive",
        show_other: true,
        show_incomputable: false, unit_ids: [],
        rules: [makeGeRule("r10", "至少10%", 5, 10), makeGeRule("r20", "至少20%", 5, 20)],
      }}
    />,
  );
  const r20Card = container.querySelector("[data-panel-rule='r20']") as HTMLElement;
  const r10Card = container.querySelector("[data-panel-rule='r10']") as HTMLElement;
  expect(r20Card.querySelector("[data-rule-warning='shadowed']")?.textContent).toContain("至少10%");
  expect(r10Card.querySelector("[data-rule-warning]")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "上移规则 至少20%" }));
  expect(container.querySelector("[data-rule-warning]")).toBeNull();
  unmount();

  const multi = render(
    <Editor
      initial={{
        kind: "route",
        match_mode: "exclusive",
        show_other: true,
        show_incomputable: false, unit_ids: [],
        rules: [
          makeGeRule("r1", "首路", 5, 10),
          makeGeRule("r2", "重复路", 5, 10),
          {
            port_id: "r3",
            name: "矛盾路",
            custom_name: false, pass_mode: "every_match" as const,
            condition: {
              kind: "group",
              combine: "all",
              items: [
                {
                  kind: "compare",
                  left: { kind: "formula", use: makeUse(5), output: "均线" },
                  comparison: { operator: "ge", threshold: { kind: "constant", value: 20 , unit: "number"}, upper: null },
                },
                {
                  kind: "compare",
                  left: { kind: "formula", use: makeUse(5), output: "均线" },
                  comparison: { operator: "le", threshold: { kind: "constant", value: 10 , unit: "number"}, upper: null },
                },
              ],
            },
          },
        ],
      }}
    />,
  );
  expect(multi.container.querySelector("[data-panel-rule='r2'] [data-rule-warning='duplicate']")).not.toBeNull();
  expect(multi.container.querySelector("[data-panel-rule='r3'] [data-rule-warning='contradiction']")).not.toBeNull();
  multi.unmount();

  const diffParams = render(
    <Editor
      initial={{
        kind: "route",
        match_mode: "exclusive",
        show_other: true,
        show_incomputable: false, unit_ids: [],
        rules: [makeGeRule("r5", "MA5", 5, 10), makeGeRule("r20", "MA20", 20, 20)],
      }}
    />,
  );
  expect(diffParams.container.querySelector("[data-rule-warning]")).toBeNull();
  diffParams.unmount();
});

it("公式选择器按所选输出自适应隐藏无 K 线输入并约束逐日事件为已收盘日线", async () => {
  const turnover: Definition = {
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
  const dragon: Definition = {
    formula_id: "builtin-dragon-board",
    name: "行情指标 · 近期龙虎榜",
    text: "上榜次数:COUNT(上榜,DAYS);",
    parameters: [{ name: "DAYS", kind: "integer", default: 10, minimum: 1, maximum: 60 }],
    outputs: [{ name: "上榜次数", kind: "number" }],
    archived: false,
  };
  const sealRatio: Definition = {
    formula_id: "builtin-seal-ratio",
    name: "行情技术 · 封成比",
    text: "封成比:收盘封单额/AMOUNT;",
    parameters: [],
    outputs: [{ name: "封成比", kind: "number" }],
    archived: false,
  };

  let saved: NodeConfig;
  const customCatalog: Catalog = {
    ...catalog,
    formulas: [turnover, dragon, sealRatio],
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
          kind: "formula",
          combine: "all",
          use: {
            formula_id: turnover.formula_id,
            outputs: ["实时换手"],
            parameters: {},
            inputs: { period: "5m", adjustment: "forward", include_in_progress: true, window: 60 },
          },
          comparisons: { 实时换手: { operator: "gt", threshold: constantOperand(1), upper: null } },
        },
      ])}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  expect(screen.queryByRole("button", { name: /K 线输入/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /已收盘日线输入/ })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("checkbox", { name: "末根换手" }));
  expect(screen.getByRole("button", { name: /K 线输入/ })).toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "公式" }), /近期龙虎榜/);
  expect(saved!).toMatchObject({
    rules: [
      {
        condition: {
          items: [
            {
              use: {
                formula_id: dragon.formula_id,
                inputs: { period: "day", include_in_progress: false, window: 60 },
              },
            },
          ],
        },
      },
    ],
  });
  const closedDayTrigger = screen.getByRole("button", { name: /已收盘日线输入/ });
  fireEvent.click(closedDayTrigger);
  expect(screen.getByRole("combobox", { name: "周期" })).toBeDisabled();
  expect(screen.getByLabelText("窗口根数")).toHaveValue("60");
  expect(screen.queryByRole("radiogroup", { name: "复权" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("包含未完成的当前 K 线")).not.toBeInTheDocument();
  expect(screen.getByText(/龙虎榜最多回看 60 个交易日/)).toBeInTheDocument();

  await selectOption(screen.getByRole("combobox", { name: "公式" }), /封成比/);
  expect(screen.getByRole("radiogroup", { name: "复权" })).toBeInTheDocument();
  expect(screen.queryByLabelText("包含未完成的当前 K 线")).not.toBeInTheDocument();
  cleanup();

  render(
    <Editor
      initial={routeCfg([
        {
          kind: "formula",
          combine: "all",
          use: {
            formula_id: dragon.formula_id,
            outputs: ["上榜次数"],
            parameters: { DAYS: 10 },
            inputs: { period: "5m", adjustment: "none", include_in_progress: true, window: 30 },
          },
          comparisons: { 上榜次数: { operator: "ge", threshold: constantOperand(1), upper: null } },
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
          items: [{ use: { inputs: { period: "day", include_in_progress: false, window: 30 } } }],
        },
      },
    ],
  });
});

it("信号类输出统一使用「是 / 否」判断，多信号与追加信号均默认「是」，数值比较也同步切换", async () => {
  const limitStatus: Definition = {
    formula_id: "builtin-limit-status",
    name: "行情技术 · 涨停状态",
    text: "收盘涨停:收盘封板;\n开盘涨停:DYNAINFO(4)=DYNAINFO(26);\n当前涨停:DYNAINFO(7)=DYNAINFO(26);",
    parameters: [],
    outputs: [
      { name: "收盘涨停", kind: "signal" },
      { name: "开盘涨停", kind: "signal" },
      { name: "当前涨停", kind: "signal" },
    ],
    archived: false,
  };
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>(
      routeCfg([
        {
          kind: "formula",
          combine: "all",
          use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 12 } },
          comparisons: { DIF: { operator: "gt", threshold: constantOperand(0), upper: null } },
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

  await selectOption(screen.getByRole("combobox", { name: "公式" }), /涨停状态/);
  expect(screen.queryByRole("combobox", { name: "收盘涨停 比较符" })).not.toBeInTheDocument();
  const closeGroup = screen.getByRole("radiogroup", { name: "收盘涨停 信号判断" });
  expect(within(closeGroup).getByRole("radio", { name: "是" })).toHaveAttribute("aria-checked", "true");

  fireEvent.click(screen.getByRole("checkbox", { name: "开盘涨停 · 信号" }));
  const openGroup = screen.getByRole("radiogroup", { name: "开盘涨停 信号判断" });
  expect(within(openGroup).getByRole("radio", { name: "是" })).toHaveAttribute("aria-checked", "true");
  fireEvent.click(within(openGroup).getByRole("radio", { name: "否" }));

  expect(saved!).toMatchObject({
    rules: [
      {
        name: "涨停状态.收盘涨停、开盘涨停 · 收盘涨停 = 是 且 开盘涨停 = 否",
        condition: {
          items: [
            {
              kind: "formula",
              use: { formula_id: "builtin-limit-status", outputs: ["收盘涨停", "开盘涨停"] },
              comparisons: {
                收盘涨停: { operator: "eq", threshold: { kind: "constant", value: 1 , unit: "number"}, upper: null },
                开盘涨停: { operator: "eq", threshold: { kind: "constant", value: 0 , unit: "number"}, upper: null },
              },
            },
          ],
        },
      },
    ],
  });

  fireEvent.click(within(screen.getByRole("radiogroup", { name: "条件形式" })).getByRole("radio", { name: "数值比较" }));
  expect(screen.queryByRole("combobox", { name: "比较 比较符" })).not.toBeInTheDocument();
  const compareSignalGroup = screen.getByRole("radiogroup", { name: "比较 信号判断" });
  fireEvent.click(within(compareSignalGroup).getByRole("radio", { name: "否" }));
  expect(saved!).toMatchObject({
    rules: [
      {
        name: "涨停状态.收盘涨停 = 否",
        condition: {
          items: [
            {
              kind: "compare",
              left: { kind: "formula", output: "收盘涨停" },
              comparison: { operator: "eq", threshold: { kind: "constant", value: 0 , unit: "number"}, upper: null },
            },
          ],
        },
      },
    ],
  });

  await selectOption(screen.getByRole("combobox", { name: "左侧 公式" }), "MACD");
  expect(screen.getByRole("combobox", { name: "比较 比较符" })).toBeInTheDocument();
  expect(screen.queryByRole("radiogroup", { name: "比较 信号判断" })).not.toBeInTheDocument();
});

it("买入节点与持仓节点支持同时勾选实盘与模拟单元并展示类型标记", () => {
  const mixedUnits: Catalog["units"] = [
    {
      unit_id: "u-live",
      config: { name: "实盘主仓", max_holdings: 3, max_single_position_pct: null },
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
      config: { name: "模拟对照", max_holdings: 3, max_single_position_pct: null },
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
    sizing: { mode: "fixed_shares", shares: 200, direction: "both", min_delta_unit: "amount" },
    rule: {
      priority: 0,
      pricing: { mode: "ask", rank: 1, price: null, value: null, offset_mode: "none", offset_value: "0" },
      confirmation: "manual",
      shortage_policy: "best_effort",
      opening_auction: false,
      closing_auction: false,
      pre_submit: false,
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
  fireEvent.click(screen.getByRole("radio", { name: "调仓" }));
  expect(savedBuy).toMatchObject({
    kind: "trade",
    action: "rebalance",
    unit_ids: ["u-live", "u-sim"],
    sizing: { mode: "target_shares", shares: 200 },
  });
  fireEvent.click(screen.getByRole("radio", { name: "卖出" }));
  expect(savedBuy).toMatchObject({
    kind: "trade",
    action: "sell",
    unit_ids: ["u-live", "u-sim"],
    sizing: { mode: "all", shares: null },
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
    sizing: { mode: "fixed_shares", shares: 200, value: { kind: "constant", value: 200, unit: "shares" }, direction: "both", min_delta_unit: "amount" },
    max_buy_count: null,
    rule: {
      priority: 0,
      pricing: { mode: "ask", rank: 1, price: null, value: null, offset_mode: "none", offset_value: "0" },
      confirmation: "manual",
      shortage_policy: "best_effort",
      opening_auction: false,
      closing_auction: false,
      pre_submit: false,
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

  await selectOption(screen.getByRole("combobox", { name: "买入方式" }), "本批等额分配");
  expect(latest).toMatchObject({
    kind: "trade",
    action: "buy",
    sizing: { mode: "equal_batch", value: { kind: "constant", unit: "percent" } },
  });

  await selectOption(screen.getByRole("combobox", { name: "买入方式" }), "按剩余名额分配");
  expect(latest).toMatchObject({
    kind: "trade",
    action: "buy",
    sizing: { mode: "remaining_quota", value: null },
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

it("指定股票表单支持添加、去重校验和移除，条件分流按上游来源能力开放来源策略命中数", () => {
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
  unmount();

  const compareCfg = routeCfg([
    {
      kind: "compare",
      left: { kind: "constant", value: 1 , unit: "number"},
      comparison: { operator: "ge", threshold: constantOperand(2), upper: null },
    },
  ]);
  render(
    <NodeForm
      config={compareCfg}
      catalog={catalog}
      inputs={[]}
      routeContext={{ ranked: false, scored: false, hasStrategyHitCount: true }}
      onChange={vi.fn()}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: /条件 1/ }));
  const trigger = screen.getByRole("combobox", { name: "左侧类型" });
  fireEvent.keyDown(trigger, { key: "ArrowDown" });
  expect(screen.getAllByRole("option").map((el) => el.textContent ?? "")).toContain("来源策略命中数");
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
  expect(latest).toMatchObject({ schedule: { mode: "daily", times: ["09:30:00"] } });
  fireEvent.click(screen.getByRole("button", { name: "添加时刻" }));
  expect(latest).toMatchObject({ schedule: { mode: "daily", times: ["09:30:00", "14:50:00"] } });
  fireEvent.change(screen.getByLabelText("每日指定时刻 2"), { target: { value: "09:30:00" } });
  expect(screen.getByText(/重复时刻按精确到秒去重/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "删除时刻 2" }));
  expect(latest).toMatchObject({ schedule: { mode: "daily", times: ["09:30:00"] } });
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

it("定价规则支持对手/同侧/最新/字段/公式与金额比例偏移，调仓默认对手一档", () => {
  let latest: NodeConfig = {
    kind: "trade",
    action: "buy",
    unit_scope: "fixed",
    unit_ids: ["u1"],
    sizing: { mode: "fixed_shares", shares: 200, direction: "both", min_delta_unit: "amount" },
    rule: {
      priority: 0,
      pricing: { mode: "previous_close", rank: null, price: null, value: null, offset_mode: "none", offset_value: "0" },
      confirmation: "manual",
      shortage_policy: "best_effort",
      opening_auction: false,
      closing_auction: false,
      pre_submit: false,
    },
  };
  function Harness() {
    const [config, setConfig] = useState<NodeConfig>(latest);
    latest = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Harness />);

  fireEvent.click(screen.getByRole("radio", { name: "调仓" }));
  expect(latest.kind === "trade" && latest.rule.pricing.mode).toBe("counterparty");
  expect(latest.kind === "trade" && latest.rule.pricing.rank).toBe(1);
  expect(screen.getByText("对手盘口 第 1 档")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /更多设置/ }));
  fireEvent.click(screen.getByRole("radio", { name: "按比例（%）" }));
  const pctInput = screen.getByLabelText("比例偏移（%）");
  fireEvent.change(pctInput, { target: { value: "2" } });
  expect(latest.kind === "trade" && latest.rule.pricing.offset_mode).toBe("pct");
  expect(latest.kind === "trade" && latest.rule.pricing.offset_value).toBe("0.02");
  expect(screen.getByText("偏移 +2%")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("radio", { name: "按金额（元）" }));
  const amtInput = screen.getByLabelText("金额偏移（元）");
  fireEvent.change(amtInput, { target: { value: "0.05" } });
  expect(latest.kind === "trade" && latest.rule.pricing.offset_mode).toBe("amount");
  expect(latest.kind === "trade" && latest.rule.pricing.offset_value).toBe("0.05");
  expect(screen.getByText("偏移 +0.05 元")).toBeInTheDocument();
});
