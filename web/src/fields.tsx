import { useState, type ReactNode } from "react";
import { formSchemas, type FormulaUse } from "./contract.generated";
import { label } from "./labels";
import { List } from "./shared";

type Value = string | number | boolean | null | Value[] | { [key: string]: Value };
type Schema = {
  type?: string;
  $ref?: string;
  const?: Value;
  default?: Value;
  enum?: Value[];
  anyOf?: Schema[];
  properties?: Record<string, Schema>;
  items?: Schema;
  additionalProperties?: Schema | boolean;
  format?: string;
};
const schemas: Record<string, Schema> = formSchemas;
const refName = (s: Schema) => s.$ref?.split("/").pop();
const resolve = (s: Schema): Schema => schemas[refName(s) ?? ""] ?? s;
function initial(s: Schema): Value {
  if (refName(s) === "InputSpec")
    return { period: "day", adjustment: "none", include_in_progress: false, window: 500 };
  if (s.anyOf?.some((v) => v.type === "string") && s.anyOf.some((v) => v.type === "number"))
    return s.anyOf.some((v) => v.type === "null") ? null : "";
  s = resolve(s);
  if ("default" in s) return s.default!;
  if (s.const !== undefined) return s.const;
  if (s.enum) return s.enum[0];
  if (s.anyOf) return s.anyOf.some((x) => x.type === "null") ? null : initial(s.anyOf[0]);
  if (s.type === "object")
    return Object.fromEntries(Object.entries(s.properties ?? {}).map(([k, v]) => [k, initial(v)]));
  return s.type === "array"
    ? []
    : s.type === "boolean"
      ? false
      : s.type === "integer" || s.type === "number"
        ? 0
        : s.type === "null"
          ? null
          : "";
}
function MapFields({ value, change }: { value: Record<string, Value>; change: (v: Value) => void }) {
  const [name, setName] = useState("");
  return (
    <>
      {Object.entries(value).map(([k, v]) => (
        <div key={k}>
          <label>
            {k}
            <input
              type="number"
              step="any"
              value={String(v)}
              onChange={(e) => change({ ...value, [k]: Number(e.target.value) })}
            />
          </label>
          <button onClick={() => change(Object.fromEntries(Object.entries(value).filter(([key]) => key !== k)))}>
            移除 {k}
          </button>
        </div>
      ))}
      <label>
        参数名称
        <input value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      <button
        disabled={!name.trim() || name in value}
        onClick={() => {
          change({ ...value, [name]: 0 });
          setName("");
        }}
      >
        加入参数
      </button>
    </>
  );
}
function Choose({ title, children }: { title: string; children: ReactNode }) {
  const [open, set] = useState(false);
  return (
    <>
      <button onClick={() => set(!open)} aria-expanded={open}>
        {title}
      </button>
      {open && children}
    </>
  );
}
export function sampleWindow(id: string) {
  return ["ma-cross", "volume-breakout"].includes(id) ? 21 : 500;
}
function FormulaChoices({ use, change }: { use: FormulaUse; change: (v: Value) => void }) {
  return (
    <>
      <Choose title="选用当前公式">
        <List title="当前公式" op="list_formulas">
          {(rows) =>
            rows
              .filter((f) => !f.archived)
              .map((f) => (
                <button
                  key={f.formula_id}
                  onClick={() =>
                    change({
                      ...use,
                      inputs: { ...use.inputs, window: sampleWindow(f.formula_id) },
                      formula_id: f.formula_id,
                      output: f.outputs[0]?.name ?? "",
                      parameters: Object.fromEntries(f.parameters.map((p) => [p.name, p.default])),
                    })
                  }
                >
                  {f.name}
                </button>
              ))
          }
        </List>
      </Choose>
      {use.formula_id && (
        <Choose title="选择参数预设">
          <List title="复制预设至此处" op="list_presets" ids={{ formula_id: use.formula_id }}>
            {(rows) =>
              rows.map((p) => (
                <button key={p.preset_id} onClick={() => change({ ...use, parameters: { ...p.parameters } })}>
                  {p.name}
                </button>
              ))
            }
          </List>
        </Choose>
      )}
    </>
  );
}
function fieldChoice(s: Schema, v: Value) {
  const a = resolve(s);
  return a.type === "object"
    ? v !== null &&
        typeof v === "object" &&
        !Array.isArray(v) &&
        Object.keys(a.properties ?? {}).every((k) => k in v)
    : a.type === "null"
      ? v === null
      : typeof v === a.type || (a.type === "integer" && typeof v === "number");
}
function Field({
  s,
  field,
  value,
  change,
}: {
  s: Schema;
  field: string;
  value: Value;
  change: (v: Value) => void;
}) {
  const model = refName(s),
    title = label(field),
    spec = resolve(s);
  if (spec.const !== undefined) return null;
  if (spec.anyOf) {
    const options = spec.anyOf.filter((x) => x.type !== "null"),
      nullable = options.length !== spec.anyOf.length;
    const decimal = options.some((x) => x.type === "number") && options.some((x) => x.type === "string");
    const current = options.findIndex((x) => fieldChoice(x, value)),
      index = Math.max(0, current);
    return (
      <>
        {nullable && (
          <label>
            <input
              type="checkbox"
              checked={value != null}
              onChange={(e) => change(e.target.checked ? (decimal ? "" : initial(options[0])) : null)}
            />
            {title}：指定值
          </label>
        )}
        {(!nullable || value != null) && (
          <>
            {options.length > 1 && !decimal && (
              <label>
                {title}类型
                <select value={index} onChange={(e) => change(initial(options[Number(e.target.value)]))}>
                  {options.map((o, i) => (
                    <option key={i} value={i}>
                      {(
                        {
                          FormulaUse: "公式",
                          "Security-Input": "单证券",
                          "PositionKey-Input": "单元持仓",
                        } as Record<string, string>
                      )[refName(o) ?? ""] ?? "分数或名次"}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <Field s={decimal ? { type: "string" } : options[index]} field={field} value={value} change={change} />
          </>
        )}
      </>
    );
  }
  if (spec.type === "object") {
    const obj = (value ?? {}) as Record<string, Value>;
    return (
      <fieldset>
        <legend>{title}</legend>
        {model === "FormulaUse" && <FormulaChoices use={obj as FormulaUse} change={change} />}{" "}
        {spec.properties ? (
          Object.entries(spec.properties).map(([k, p]) => (
            <Field
              key={k}
              s={p}
              field={model === "Fill-Input" && k === "fill_id" ? "broker_fill_id" : k}
              value={obj[k] ?? p.default ?? null}
              change={(v) => change({ ...obj, [k]: v })}
            />
          ))
        ) : (
          <MapFields value={obj} change={change} />
        )}
      </fieldset>
    );
  }
  if (spec.items) {
    const rows = (value ?? []) as Value[];
    return (
      <fieldset>
        <legend>{title}</legend>
        {rows.map((v, i) => (
          <div key={i} className="array-item">
            <Field
              s={spec.items!}
              field={field === "unit_ids" ? "unit_id" : field}
              value={v}
              change={(next) => change(rows.map((r, j) => (i === j ? next : r)))}
            />
            <button onClick={() => change(rows.filter((_, j) => j !== i))}>移除此项</button>
          </div>
        ))}
        <button onClick={() => change([...rows, initial(spec.items!)])}>添加{title}</button>
      </fieldset>
    );
  }
  if (spec.enum)
    return (
      <label>
        {title}
        <select value={String(value)} onChange={(e) => change(e.target.value)}>
          {spec.enum.map((v) => (
            <option key={String(v)} value={String(v)}>
              {label(String(v))}
            </option>
          ))}
        </select>
      </label>
    );
  if (spec.type === "boolean")
    return (
      <label>
        <input type="checkbox" checked={!!value} onChange={(e) => change(e.target.checked)} />
        {title}
      </label>
    );
  if (field === "text")
    return (
      <label>
        {title}
        <textarea rows={7} value={String(value ?? "")} onChange={(e) => change(e.target.value)} />
      </label>
    );
  const num = spec.type === "integer" || spec.type === "number";
  return (
    <>
      <label>
        {title}
        <input
          type={num ? "number" : spec.format === "date" ? "date" : spec.format === "time" ? "time" : "text"}
          step={spec.type === "integer" || spec.format === "time" ? 1 : "any"}
          value={String(value ?? "")}
          onChange={(e) => change(num ? Number(e.target.value) : e.target.value)}
        />
      </label>
      {field === "strategy_id" && (
        <Choose title="选择 gushi 策略">
          <List title="策略目录" op="list_strategies">
            {(rows) =>
              rows.map((r) => (
                <button key={r.strategy_id} onClick={() => change(r.strategy_id)}>
                  {r.name}
                </button>
              ))
            }
          </List>
        </Choose>
      )}
      {field === "unit_id" && (
        <Choose title="从单元目录选择">
          <List title="单元目录" op="list_units">
            {(rows) =>
              rows
                .filter((r) => !r.archived)
                .map((r) => (
                  <button key={r.unit_id} onClick={() => change(r.unit_id)}>
                    {r.config.name}
                  </button>
                ))
            }
          </List>
        </Choose>
      )}
    </>
  );
}
// 值与完整类型之间的转换只在合同驱动的动态表单边界发生。
export function Fields<T extends object>({
  model,
  value,
  change,
  only,
  omit = [],
}: {
  model: keyof typeof formSchemas;
  value: T;
  change: (v: T) => void;
  only?: string[];
  omit?: string[];
}) {
  return (
    <>
      {Object.entries(schemas[model].properties ?? {})
        .filter(([k]) => (!only || only.includes(k)) && !omit.includes(k))
        .map(([k, s]) => (
          <Field
            key={k}
            field={k}
            s={s}
            value={(value as Record<string, Value>)[k] ?? s.default ?? null}
            change={(v) => change({ ...value, [k]: v })}
          />
        ))}
    </>
  );
}
