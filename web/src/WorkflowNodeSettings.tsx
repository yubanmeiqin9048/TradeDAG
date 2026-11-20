import type { Condition, FormulaUse, GraphNode, NodeConfig, NodeKind, Price } from "./workflow-graph";

const formula = (): FormulaUse => ({ formula_id: "", output: "", parameters: {}, period: "day", adjustment: "none", include_current: false, window: 500 });

export function defaultConfig(kind: NodeKind): NodeConfig {
  switch (kind) {
    case "source": return { strategy_id: "" };
    case "holdings": return { unit_ids: [] };
    case "filter": return { conditions: [{ kind: "formula", formula: formula(), operator: "eq", value: 1 }] };
    case "set": return { operation: "union", primary_input: null };
    case "sort": return { mode: "single", terms: [{ formula: formula(), direction: "descending", weight: 1 }] };
    case "take": return { count: 1 };
    case "buy": return { unit_id: "", price: { mode: "book", level: "ask1" }, priority: 0, confirmation: "manual", opening_auction: false, closing_auction: false, presubmit: false };
    case "sell": return { price: { mode: "book", level: "bid1" }, priority: 0, confirmation: "manual", opening_auction: false, closing_auction: false, presubmit: false };
  }
}

function FormulaFields({ value, onChange }: { value: FormulaUse; onChange: (value: FormulaUse) => void }) {
  const parameterText = typeof value.parameters === "string" ? value.parameters : JSON.stringify(value.parameters);
  function parseParameters(text: string, input: HTMLTextAreaElement) {
    try {
      const parameters: unknown = JSON.parse(text);
      if (!parameters || Array.isArray(parameters) || typeof parameters !== "object" || Object.values(parameters).some((item) => typeof item !== "number" || !Number.isFinite(item))) throw new Error();
      input.setCustomValidity(""); onChange({ ...value, parameters: parameters as Record<string, number> });
    } catch { input.setCustomValidity("实际参数须为名称与有限数值组成的 JSON 对象。"); onChange({ ...value, parameters: text }); }
  }
  return <>
    <label>公式身份<input required value={value.formula_id} onChange={(event) => onChange({ ...value, formula_id: event.target.value })} /></label>
    <label>输出名称<input required value={value.output} onChange={(event) => onChange({ ...value, output: event.target.value })} /></label>
    <label>实际参数（JSON）<textarea value={parameterText} onChange={(event) => parseParameters(event.target.value, event.target)} /></label>
    <label>历史周期<select value={value.period || "day"} onChange={(event) => onChange({ ...value, period: event.target.value })}>{["day", "1m", "5m", "15m", "30m", "60m"].map((period) => <option key={period} value={period}>{period === "day" ? "日线" : period}</option>)}</select></label>
    <label>复权口径<select value={value.adjustment || "none"} onChange={(event) => onChange({ ...value, adjustment: event.target.value })}><option value="none">不复权</option><option value="forward">前复权</option><option value="backward">后复权</option></select></label>
    <label>窗口根数 W<input type="number" min="1" required value={value.window || 500} onChange={(event) => onChange({ ...value, window: Number(event.target.value) })} /></label>
    <label>包含进行中 K 线<input type="checkbox" checked={value.include_current || false} onChange={(event) => onChange({ ...value, include_current: event.target.checked })} /></label>
  </>;
}

export default function WorkflowNodeSettings({ node, nodes, inputs, onChange }: { node: GraphNode; nodes: GraphNode[]; inputs: string[]; onChange: (config: NodeConfig) => void }) {
  const config = node.config;
  const change = (patch: Partial<NodeConfig>) => onChange({ ...config, ...patch });
  const conditions = config.conditions || [];
  const terms = config.terms || [];
  const price = config.price || { mode: "book", level: "ask1" };
  const priceChange = (patch: Partial<Price>) => change({ price: { ...price, ...patch } });
  const updateCondition = (index: number, value: Condition) => change({ conditions: conditions.map((item, i) => i === index ? value : item) });
  return <>
    {node.kind === "source" && <label>外部策略身份<input required value={config.strategy_id || ""} onChange={(event) => change({ strategy_id: event.target.value })} /></label>}
    {node.kind === "holdings" && <label>交易单元身份（逗号分隔）<input required value={config.unit_ids?.join(",") || ""} onChange={(event) => change({ unit_ids: event.target.value.split(/[,，]/).map((item) => item.trim()) })} /></label>}
    {node.kind === "take" && <label>前 N 项<input required type="number" min="1" value={config.count} onChange={(event) => change({ count: Number(event.target.value) })} /></label>}
    {node.kind === "set" && <><label>集合操作<select value={config.operation} onChange={(event) => change({ operation: event.target.value, primary_input: null })}><option value="union">并集</option><option value="intersection">交集</option><option value="difference">差集</option></select></label>{config.operation === "difference" && <label>主输入节点<select required value={config.primary_input || ""} onChange={(event) => change({ primary_input: event.target.value })}><option value="">请选择上游节点</option>{inputs.map((id) => <option key={id} value={id}>{id}</option>)}</select></label>}</>}
    {node.kind === "filter" && <>
      {conditions.map((condition, index) => <fieldset key={index}><legend>条件 {index + 1}（全部满足）</legend>
        <label>条件依据<select value={condition.kind} onChange={(event) => updateCondition(index, { kind: event.target.value as Condition["kind"], operator: condition.operator, value: condition.value, ...(event.target.value === "formula" ? { formula: formula() } : { sort_node_id: "" }) })}><option value="formula">公式输出</option><option value="score">排序分数</option><option value="rank">原排序名次</option></select></label>
        {condition.kind === "formula" && condition.formula ? <FormulaFields value={condition.formula} onChange={(value) => updateCondition(index, { ...condition, formula: value })} /> : <label>所属排序节点<select required value={condition.sort_node_id} onChange={(event) => updateCondition(index, { ...condition, sort_node_id: event.target.value })}><option value="">请选择</option>{nodes.filter((item) => item.kind === "sort").map((item) => <option key={item.node_id} value={item.node_id}>{item.node_id}</option>)}</select></label>}
        <label>比较<select value={condition.operator} onChange={(event) => updateCondition(index, { ...condition, operator: event.target.value })}>{Object.entries({ eq: "等于", ne: "不等于", gt: "大于", gte: "大于等于", lt: "小于", lte: "小于等于" }).map(([value, text]) => <option key={value} value={value}>{text}</option>)}</select></label>
        <label>阈值<input required type="number" step="any" value={condition.value} onChange={(event) => updateCondition(index, { ...condition, value: Number(event.target.value) })} /></label>
        <button type="button" onClick={() => change({ conditions: conditions.filter((_, i) => i !== index) })}>删除条件 {index + 1}</button>
      </fieldset>)}
      <button type="button" onClick={() => change({ conditions: [...conditions, { kind: "formula", formula: formula(), operator: "eq", value: 1 }] })}>添加条件</button>
    </>}
    {node.kind === "sort" && <>
      <label>排序方式<select value={config.mode} onChange={(event) => change({ mode: event.target.value })}><option value="single">单因子</option><option value="lexicographic">多条件依次比较</option><option value="weighted">集合内加权评分</option></select></label>
      {terms.map((term, index) => <fieldset key={index}><legend>排序项 {index + 1}</legend><FormulaFields value={term.formula} onChange={(value) => change({ terms: terms.map((item, i) => i === index ? { ...item, formula: value } : item) })} />
        <label>方向<select value={term.direction} onChange={(event) => change({ terms: terms.map((item, i) => i === index ? { ...item, direction: event.target.value } : item) })}><option value="descending">降序，越大越好</option><option value="ascending">升序，越小越好</option></select></label>
        {config.mode === "weighted" && <label>权重<input required type="number" min="0" step="any" value={term.weight} onChange={(event) => change({ terms: terms.map((item, i) => i === index ? { ...item, weight: Number(event.target.value) } : item) })} /></label>}
        <button type="button" onClick={() => change({ terms: terms.filter((_, i) => i !== index) })}>删除排序项 {index + 1}</button>
      </fieldset>)}<button type="button" onClick={() => change({ terms: [...terms, { formula: formula(), direction: "descending", weight: 1 }] })}>添加排序项</button>
    </>}
    {(node.kind === "buy" || node.kind === "sell") && <>
      {node.kind === "buy" ? <label>买入交易单元身份<input required value={config.unit_id || ""} onChange={(event) => change({ unit_id: event.target.value })} /></label> : <p>卖出沿用输入持仓的原交易单元。</p>}
      <label>执行优先级（越小越优先）<input required type="number" min="0" value={config.priority ?? 0} onChange={(event) => change({ priority: Number(event.target.value) })} /></label>
      <label>确认方式<select value={config.confirmation || "manual"} onChange={(event) => change({ confirmation: event.target.value })}><option value="manual">人工确认</option><option value="automatic">自动提交</option></select></label>
      <label>定价方式<select value={price.mode} onChange={(event) => change({ price: event.target.value === "book" ? { mode: "book", level: node.kind === "buy" ? "ask1" : "bid1" } : event.target.value === "fixed" ? { mode: "fixed", value: 1 } : { mode: "reference", reference: "previous_close", offset_percent: 0 } })}><option value="book">指定盘口</option><option value="fixed">明确数值</option><option value="reference">参考量偏移</option></select></label>
      {price.mode === "book" && <label>盘口档位<select value={price.level} onChange={(event) => priceChange({ level: event.target.value })}>{["bid", "ask"].flatMap((side) => [1, 2, 3, 4, 5].map((level) => <option key={`${side}${level}`} value={`${side}${level}`}>{side === "bid" ? "买" : "卖"}{level}</option>))}</select></label>}
      {price.mode === "fixed" && <label>限价（元/股）<input required type="number" min="0.01" step="any" value={price.value} onChange={(event) => priceChange({ value: Number(event.target.value) })} /></label>}
      {price.mode === "reference" && <><label>参考量<select value={price.reference} onChange={(event) => priceChange({ reference: event.target.value })}><option value="previous_close">有效昨收</option><option value="open">当日实际开盘</option><option value="upper_limit">适用涨停价</option><option value="lower_limit">适用跌停价</option></select></label><label>偏移（%）<input required type="number" step="any" value={price.offset_percent} onChange={(event) => priceChange({ offset_percent: Number(event.target.value) })} /></label></>}
      {(["opening_auction", "closing_auction", "presubmit"] as const).map((key, index) => <label key={key}>{["允许开盘集合竞价", "允许收盘集合竞价", "允许 09:25—09:30 预提交"][index]}<input type="checkbox" checked={config[key] || false} onChange={(event) => change({ [key]: event.target.checked })} /></label>)}
      <p className="workflow-help">配置自动提交不会开启工作流提交授权。</p>
    </>}
  </>;
}
