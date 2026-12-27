import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { renderWithRouter as render } from "@/test/router";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, type Definition } from "@/shared/api/resources";
import {
  constantOperand,
  defaultComputedField,
  defaultInputs,
  expressionOperand,
  type ComputeNode,
  type Graph,
  type NodeConfig,
} from "@/features/workflow-editor/lib/graph";
import { TrialCard } from "@/features/formulas/trial-card";
import { selectOption } from "@/test/ui";

import { NodeForm, type Catalog } from "./node-form";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const DEVIATION_FORMULA: Definition = {
  formula_id: "builtin-price-deviation",
  name: "偏离率",
  text: "偏离率:最新价/BASE-1;",
  parameters: [{ name: "BASE", kind: "number", default: 10, minimum: 0.01, maximum: 10000 }],
  outputs: [{ name: "偏离率", kind: "number" }],
  archived: false,
  builtin: true,
};

const CATALOG: Catalog = {
  strategies: [],
  units: [],
  formulas: [DEVIATION_FORMULA],
};

describe("Ticket #270 ComputeNode 与批量试算 UI", () => {
  it("支持百分比按 % 输入并存为比例 0.2，支持可搜索字段插入与异源同名消歧显示", async () => {
    const graph: Graph = {
      nodes: [
        { node_id: "src", name: "", x: 0, y: 0, enabled: true, config: { kind: "source", plugin_id: "p", strategy_id: "s" } },
        {
          node_id: "c1",
          name: "早盘计算",
          x: 100,
          y: 0,
          enabled: true,
          config: { kind: "compute", fields: [{ ...defaultComputedField("动量"), value: expressionOperand("涨跌幅") }] },
        },
        {
          node_id: "c2",
          name: "尾盘计算",
          x: 100,
          y: 100,
          enabled: true,
          config: { kind: "compute", fields: [{ ...defaultComputedField("动量"), value: expressionOperand("C/O-1") }] },
        },
        { node_id: "u", name: "", x: 200, y: 0, enabled: true, config: { kind: "set", operation: "union" } },
        {
          node_id: "c3",
          name: "汇总计算",
          x: 300,
          y: 0,
          enabled: true,
          config: {
            kind: "compute",
            fields: [
              { kind: "field", name: "止盈阈值", unit: "percent", value: constantOperand(0.1, "percent") },
              { kind: "field", name: "超额", unit: "percent", value: expressionOperand("") },
            ],
          },
        },
      ],
      edges: [
        { edge_id: "e1", source_node_id: "src", source_port_id: "out", target_node_id: "c1", target_port_id: "in", kind: "data" },
        { edge_id: "e2", source_node_id: "src", source_port_id: "out", target_node_id: "c2", target_port_id: "in", kind: "data" },
        { edge_id: "e3", source_node_id: "c1", source_port_id: "out", target_node_id: "u", target_port_id: "in", kind: "data" },
        { edge_id: "e4", source_node_id: "c2", source_port_id: "out", target_node_id: "u", target_port_id: "in", kind: "data" },
        { edge_id: "e5", source_node_id: "u", source_port_id: "out", target_node_id: "c3", target_port_id: "in", kind: "data" },
      ],
    };

    let latest: ComputeNode = graph.nodes[4]!.config as ComputeNode;
    const availableFields = [
      {
        namespace: "computed" as const,
        field: "动量",
        label: "动量",
        display_label: "动量（早盘计算）",
        category: "computed" as const,
        unit: "number" as const,
        expression_token: "动量",
        source_node_id: "c1",
        source_label: "早盘计算",
        disambiguate_source: true,
        supports_security_override: false,
        description: "来自「早盘计算」的命名计算字段",
      },
      {
        namespace: "computed" as const,
        field: "动量",
        label: "动量",
        display_label: "动量（尾盘计算）",
        category: "computed" as const,
        unit: "number" as const,
        expression_token: "动量",
        source_node_id: "c2",
        source_label: "尾盘计算",
        disambiguate_source: true,
        supports_security_override: false,
        description: "来自「尾盘计算」的命名计算字段",
      },
      {
        namespace: "computed" as const,
        field: "止盈阈值",
        label: "止盈阈值",
        display_label: "止盈阈值",
        category: "computed" as const,
        unit: "percent" as const,
        expression_token: "止盈阈值",
        source_node_id: "c3",
        source_label: null,
        disambiguate_source: false,
        supports_security_override: false,
        description: "命名计算字段",
      },
    ];
    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(latest);
      latest = cfg as ComputeNode;
      return (
        <NodeForm
          config={cfg}
          catalog={CATALOG}
          inputs={[]}
          editorContext={{
            nodeId: "c3",
            graph: { ...graph, nodes: graph.nodes.map((n) => (n.node_id === "c3" ? { ...n, config: cfg } : n)) },
            availableFields,
          }}
          onChange={setCfg}
        />
      );
    }

    render(<Harness />);

    // 1. 百分比字段：界面显示 10（表示 10%），输入 20 后底层存储 0.2
    const numInput = screen.getByLabelText("止盈阈值 数值");
    expect(numInput).toHaveValue("10");
    fireEvent.change(numInput, { target: { value: "20" } });
    fireEvent.blur(numInput);
    expect(latest.fields[0]?.kind === "field" && latest.fields[0].value).toMatchObject({
      kind: "constant",
      value: 0.2,
      unit: "percent",
    });

    // 2. 展开第 2 项（内联表达式），打开可搜索字段插入，验证异源同名显示来源节点，而无冲突字段不带来源
    fireEvent.click(screen.getByRole("button", { name: /超额/ }));
    fireEvent.click(screen.getByRole("button", { name: "插入字段" }));
    const searchBox = screen.getByLabelText("超额 搜索待插入字段");
    fireEvent.change(searchBox, { target: { value: "动量" } });
    expect(screen.getByRole("button", { name: /动量（早盘计算）/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /动量（尾盘计算）/ })).toBeInTheDocument();

    fireEvent.change(searchBox, { target: { value: "止盈阈值" } });
    const localBtn = screen.getByRole("button", { name: /止盈阈值.*计算/ });
    expect(localBtn.textContent).not.toContain("汇总计算");
    fireEvent.click(localBtn);

    expect(screen.getByLabelText("超额 表达式")).toHaveValue("止盈阈值");

    // 3. 验证内联表达式接入了通用公式编辑器：Ctrl+空格可补全上下文计算字段与通达信函数
    const exprArea = screen.getByRole("textbox", { name: "超额 表达式" }) as HTMLTextAreaElement;
    fireEvent.focus(exprArea);
    fireEvent.change(exprArea, { target: { value: "止盈阈值 + 止", selectionStart: 8 } });
    exprArea.setSelectionRange(8, 8);
    fireEvent.keyDown(exprArea, { key: " ", ctrlKey: true });
    const listbox = await screen.findByRole("listbox", { name: "补全候选" });
    expect(listbox).toHaveTextContent("止盈阈值");
    fireEvent.keyDown(exprArea, { key: "Escape" });
  });

  it("支持公式参数绑定为字段并在 ComputeNode 试算面板定位预热不足/缺失错误", async () => {
    const spy = vi.spyOn(api, "trialFormulaBatch").mockResolvedValue({
      evaluated_at: "2026-04-20T09:35:00+08:00",
      total: 2,
      succeeded: 1,
      not_computable: 1,
      stamps: [],
      items: [
        {
          subject: { market: "SH", code: "600519", name: "贵州茅台" },
          security_name: "贵州茅台",
          status: "ok",
          inputs: { 最新价: 105, BASE: 100 },
          outputs: { 偏离率: 0.05 },
          matched: null,
          problem: null,
        },
        {
          subject: { market: "SZ", code: "000001", name: "平安银行" },
          security_name: "平安银行",
          status: "not_computable",
          inputs: { 最新价: null },
          outputs: {},
          matched: null,
          problem: { code: "warmup_short", message: "预热历史根数不足", line: 1, column: 5, field: "MA" },
        },
      ],
    });

    const initial: ComputeNode = {
      kind: "compute",
      fields: [
        {
          kind: "field",
          name: "偏离",
          unit: "percent",
          value: {
            kind: "formula",
            use: {
              formula_id: DEVIATION_FORMULA.formula_id,
              outputs: ["偏离率"],
              parameters: { BASE: constantOperand(10) },
              inputs: defaultInputs(),
            },
            output: "偏离率",
          },
        },
      ],
    };

    let latest: ComputeNode = initial;
    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(initial);
      latest = cfg as ComputeNode;
      return <NodeForm config={cfg} catalog={CATALOG} inputs={[]} onChange={setCfg} />;
    }

    render(<Harness />);

    // 将 BASE 参数从固定数值切换为绑定字段
    await selectOption(screen.getByRole("combobox", { name: "偏离 BASE 绑定方式" }), "绑定字段");
    expect(
      latest.fields[0]?.kind === "field" &&
        latest.fields[0].value.kind === "formula" &&
        latest.fields[0].value.use.parameters.BASE?.kind === "field",
    ).toBe(true);

    // 展开节点试算并执行试算
    fireEvent.click(screen.getByRole("button", { name: /节点试算/ }));
    fireEvent.click(screen.getByRole("button", { name: "执行试算" }));

    expect(await screen.findByText("偏离率: 5%")).toBeInTheDocument();
    expect(screen.getByText("预热不足")).toBeInTheDocument();
    expect(screen.getByText(/第 1 行第 5 列 · 字段 MA/)).toBeInTheDocument();
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("公式试算卡片支持参考指数快捷填充与批量集合试算定位错误", async () => {
    const spy = vi.spyOn(api, "trialFormulaBatch").mockResolvedValue({
      evaluated_at: "2026-04-20T09:35:00+08:00",
      total: 3,
      succeeded: 2,
      not_computable: 1,
      stamps: [],
      items: [
        {
          subject: { market: "SH", code: "000300", name: "沪深300" },
          security_name: "沪深300",
          status: "matched",
          inputs: { 最新价: 3800 },
          outputs: { 偏离率: 0.02 },
          matched: true,
          problem: null,
        },
        {
          subject: { market: "SZ", code: "000001", name: "平安银行" },
          security_name: "平安银行",
          status: "not_matched",
          inputs: { 最新价: 10 },
          outputs: { 偏离率: -0.01 },
          matched: false,
          problem: null,
        },
        {
          subject: { market: "SH", code: "600519", name: "贵州茅台" },
          security_name: "贵州茅台",
          status: "not_computable",
          inputs: {},
          outputs: {},
          matched: null,
          problem: { code: "missing_input", message: "缺少最新价", field: "最新价" },
        },
      ],
    });

    render(<TrialCard def={DEVIATION_FORMULA} outputIssue={null} presets={[]} />);

    // 快捷点击沪深300 填充单股试算代码
    fireEvent.click(screen.getByRole("button", { name: "沪深300" }));
    expect(screen.getByLabelText("试算证券代码")).toHaveValue("000300");

    // 切换到批量集合模式并执行试算
    fireEvent.click(screen.getByRole("button", { name: "批量集合" }));
    fireEvent.click(screen.getByRole("button", { name: "试算" }));

    await waitFor(() => expect(spy).toHaveBeenCalledTimes(1));
    expect(await screen.findByText("满足")).toBeInTheDocument();
    expect(screen.getByText("明确不满足")).toBeInTheDocument();
    expect(screen.getByText("输入缺失")).toBeInTheDocument();
    expect(screen.getByText(/缺少最新价（字段 最新价）/)).toBeInTheDocument();
  });
});

describe("Ticket #297 ETF 字段浏览器与表达式自动补全", () => {
  it("节点字段浏览器支持浏览、检索并选择 IOPV、折溢价率与是否场内 ETF，且内联表达式支持自动补全", async () => {
    let latest: ComputeNode = {
      kind: "compute",
      fields: [
        {
          kind: "field",
          name: "溢价筛选",
          unit: "percent",
          value: { kind: "field", namespace: "market", field: "last", unit_scope: "current" },
        },
        {
          kind: "field",
          name: "实时规则",
          unit: "number",
          value: expressionOperand(""),
        },
      ],
    };

    function Harness() {
      const [cfg, setCfg] = useState<NodeConfig>(latest);
      latest = cfg as ComputeNode;
      return <NodeForm config={cfg} catalog={CATALOG} inputs={[]} onChange={setCfg} />;
    }

    render(<Harness />);

    const fieldTrigger = screen.getByRole("button", { name: "溢价筛选 选择字段" });
    fireEvent.click(fieldTrigger);
    const search = await screen.findByLabelText("溢价筛选 搜索可用字段");

    fireEvent.change(search, { target: { value: "折价率" } });
    const premBtn = await screen.findByRole("button", { name: /折溢价率.*%/ });
    expect(premBtn).toBeInTheDocument();

    fireEvent.change(search, { target: { value: "参考净值" } });
    expect(await screen.findByRole("button", { name: /IOPV.*元/ })).toBeInTheDocument();

    fireEvent.change(search, { target: { value: "场内ETF" } });
    expect(await screen.findByRole("button", { name: /品种类型/ })).toBeInTheDocument();

    fireEvent.change(search, { target: { value: "折溢价率" } });
    fireEvent.click(await screen.findByRole("button", { name: /折溢价率.*%/ }));
    expect(latest.fields[0]?.kind === "field" && latest.fields[0].value).toMatchObject({
      kind: "field",
      namespace: "market",
      field: "premium_rate",
    });

    fireEvent.click(screen.getByRole("button", { name: /实时规则/ }));
    const exprArea = screen.getByRole("textbox", { name: "实时规则 表达式" }) as HTMLTextAreaElement;
    fireEvent.focus(exprArea);
    fireEvent.change(exprArea, { target: { value: "折溢", selectionStart: 2, selectionEnd: 2 } });
    exprArea.setSelectionRange(2, 2);
    fireEvent.keyDown(exprArea, { key: " ", ctrlKey: true });
    expect(await screen.findByRole("option", { name: /折溢价率/ })).toBeInTheDocument();
  });
});
