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

it("一个条件内各输出分别设置阈值和范围，保留参数及组合方式", () => {
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>({
      kind: "filter", combine: "any", conditions: [{
        kind: "formula", use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 15 } },
        comparisons: { DIF: { operator: "between", threshold: -2, upper: 2 } }, combine: "all",
      }],
    });
    saved = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByLabelText("DEA"));
  fireEvent.click(screen.getByLabelText("柱值"));
  fireEvent.click(within(screen.getByRole("radiogroup", { name: "输出组合" })).getByRole("radio", { name: "任一满足" }));
  selectRadixOption(screen.getByRole("combobox", { name: "DEA 比较符" }), /小于等于/);
  fireEvent.change(screen.getByLabelText("DEA 阈值"), { target: { value: "5" } });
  expect(saved!).toMatchObject({
    kind: "filter", combine: "any", conditions: [{
      kind: "formula", use: { formula_id: "macd", outputs: ["DIF", "DEA", "柱值"], parameters: { N: 15 } },
      comparisons: { DIF: { operator: "between", threshold: -2, upper: 2 }, DEA: { operator: "le", threshold: 5, upper: null }, 柱值: { operator: "gt", threshold: 0, upper: null } }, combine: "any",
    }],
  });
  expect(screen.getAllByRole("button", { name: "删除条件" })).toHaveLength(1);
  expect(screen.queryByText("追加为新条件")).not.toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("DIF"));
  expect(saved!.kind === "filter" && saved!.conditions[0]).toMatchObject({ use: { outputs: ["DEA", "柱值"] }, comparisons: { DEA: { threshold: 5 } } });
  expect(saved!.kind === "filter" && saved!.conditions[0].kind === "formula" && saved!.conditions[0].comparisons).not.toHaveProperty("DIF");
  fireEvent.click(screen.getByLabelText("DIF"));
  expect(screen.getByLabelText("DIF 阈值")).toHaveValue("0");
  expect(screen.getByLabelText("DEA 阈值")).toHaveValue("5");
  expect(JSON.stringify(saved!)).not.toContain('"output":');
});

it("多项排序仍通过批量追加生成有顺序的单输出项", () => {
  let saved: NodeConfig;
  function Editor() {
    const [config, setConfig] = useState<NodeConfig>({
      kind: "sort", method: "lexicographic", terms: [{
        use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF"], parameters: { N: 15 } },
        direction: "descending", weight: 1,
      }],
    });
    saved = config;
    return <NodeForm config={config} catalog={catalog} inputs={[]} onChange={setConfig} />;
  }
  render(<Editor />);
  fireEvent.click(screen.getByLabelText("DEA"));
  fireEvent.click(screen.getByRole("button", { name: /追加为新排序项/ }));
  expect(saved!.kind === "sort" && saved!.terms.map((term) => term.use.outputs)).toEqual([["DIF"], ["DEA"]]);
});


it("保存后重开保留各输出规则，切换公式时清除旧规则", () => {
  const formulas = [...catalog.formulas, { ...catalog.formulas[0], formula_id: "other", name: "另一公式" }];
  const initial: NodeConfig = {
    kind: "filter", combine: "all", conditions: [{
      kind: "formula", combine: "any",
      use: { ...emptyUse(), formula_id: "macd", outputs: ["DIF", "DEA"], parameters: { N: 15 } },
      comparisons: {
        DIF: { operator: "between", threshold: -2, upper: 2 },
        DEA: { operator: "le", threshold: 5, upper: null },
      },
    }],
  };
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
  expect(screen.getByLabelText("DIF 下限")).toHaveValue("-2");
  expect(screen.getByLabelText("DEA 阈值")).toHaveValue("5");
  selectRadixOption(screen.getByRole("combobox", { name: "公式" }), "另一公式");
  expect(saved).toMatchObject({ conditions: [{
    use: { formula_id: "other", outputs: ["DIF"], parameters: { N: 12 } },
    comparisons: { DIF: { operator: "gt", threshold: 0, upper: null } },
  }] });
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
