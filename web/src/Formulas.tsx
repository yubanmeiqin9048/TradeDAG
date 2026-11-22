import { useState } from "react";
import { request } from "./api";
import type { Definition, FormulaUse, Preset, Subject_Input, TrialValue } from "./contract.generated";
import { Fields, sampleWindow } from "./fields";
import { Action, Facts, Jump, List, Resource, useDraftGuard, useNav } from "./shared";
export function Formulas() {
  const { route, go } = useNav(),
    [version, setVersion] = useState(0),
    id = route.formula_id;
  const fresh = () => ({ formula_id: crypto.randomUUID(), name: "", text: "", parameters: [], outputs: [] });
  const [draft, setDraft] = useState<Definition>(fresh);
  return (
    <>
      <h1>公式库</h1>
      <button
        onClick={() => {
          go({ area: "formulas", new: "1" });
        }}
      >
        新建公式
      </button>
      <List title="公式目录" op="list_formulas" version={version}>
        {(rows) =>
          rows.map((r) => (
            <Jump key={r.formula_id} to={{ area: "formulas", formula_id: r.formula_id }}>
              {r.name}
              {r.archived ? "（已归档）" : ""}
            </Jump>
          ))
        }
      </List>
      {id ? (
        <Resource op="get_formula" ids={{ formula_id: id }}>
          {(f) => <FormulaEditor key={id} initial={f} changed={() => setVersion((v) => v + 1)} />}
        </Resource>
      ) : (
        route.new && (
          <FormulaEditor
            key={draft.formula_id}
            initial={draft}
            isNew
            changed={(f) => {
              go({ area: "formulas", formula_id: f.formula_id });
              setDraft(fresh());
              setVersion((v) => v + 1);
            }}
          />
        )
      )}
    </>
  );
}
export function FormulaEditor({
  initial,
  changed,
  isNew = false,
}: {
  initial: Definition;
  changed: (f: Definition) => void;
  isNew?: boolean;
}) {
  const [def, set] = useState(initial),
    [base, setBase] = useState(initial),
    [value, result] = useState<TrialValue>(),
    [version, refresh] = useState(0),
    [fileError, setFileError] = useState("");
  const ids = { formula_id: initial.formula_id },
    [subject, setSubject] = useState<Subject_Input>({ market: "SZ", code: "" });
  const [use, setUse] = useState<FormulaUse>({
    formula_id: initial.formula_id,
    output: initial.outputs[0]?.name ?? "",
    parameters: Object.fromEntries(initial.parameters.map((p) => [p.name, p.default])),
    inputs: {
      period: "day",
      adjustment: "none",
      include_in_progress: false,
      window: sampleWindow(initial.formula_id),
    },
  });
  const emptyPreset = (): Preset => ({
    ...ids,
    preset_id: crypto.randomUUID(),
    name: "",
    parameters: { ...use.parameters },
  });
  const [preset, setPreset] = useState<Preset>(emptyPreset),
    dirty = JSON.stringify(base) !== JSON.stringify(def);
  useDraftGuard(dirty);
  const { guard } = useNav();
  function saved(f: Definition) {
    set(f);
    setBase(f);
    guard.current = false;
    changed(f);
  }
  return (
    <section>
      <h2>
        {isNew ? "新公式" : initial.name} · {dirty ? "未保存草稿" : "当前定义"}
      </h2>
      <p>
        公式身份 {def.formula_id} · {def.archived ? "已归档" : "未归档"}
      </p>
      <label>
        导入公式文本
        <input
          type="file"
          accept="text/plain,.txt,.tdx"
          onChange={async (e) => {
            const f = e.target.files?.[0];
            if (f)
              try {
                const text = await f.text();
                set((d) => ({ ...d, text }));
                setFileError("");
              } catch {
                setFileError("未能读取文件，请重新选择或粘贴文本。");
              }
          }}
        />
      </label>
      {fileError && <p role="alert">{fileError}</p>}
      <Fields model="Definition" omit={["archived", "formula_id"]} value={def} change={set} />
      <Action identity={JSON.stringify(def)} run={(k) => request("validate_formula", {}, def, {}, k)}>
        校验公式
      </Action>
      <Action
        identity={JSON.stringify(def)}
        run={async (k) => saved(await request("save_formula", ids, def, {}, k))}
      >
        保存当前定义
      </Action>
      {!isNew && (
        <Action
          disabled={!!def.archived}
          warn="归档已保存公式；保留历史依据。未保存的编辑不会提交。"
          run={async (k) => saved(await request("archive_formula", ids, undefined, {}, k))}
        >
          归档公式
        </Action>
      )}
      <section>
        <h3>单对象试算</h3>
        <p>试算不产生轮次或计划。成交量按手，百分数 5 表示 5%。</p>
        <Fields model="FormulaUse" only={["output", "parameters", "inputs"]} value={use} change={setUse} />
        <Fields model="Trial" only={["subject"]} value={{ subject }} change={(v) => setSubject(v.subject)} />
        <Action
          identity={JSON.stringify([def, use, subject])}
          run={async (k) => {
            result(undefined);
            result(await request("trial_formula", {}, { definition: def, use, subject }, {}, k));
          }}
        >
          试算当前草稿
        </Action>
        {value && (
          <>
            <h4>最近一次试算</h4>
            <Facts value={value} />
          </>
        )}
      </section>
      {!isNew && (
        <>
          <List title="当前引用位置" op="formula_references" ids={ids}>
            {(rows) =>
              rows.map((r) => (
                <article key={JSON.stringify(r)}>
                  <Facts value={r} />
                  <Jump
                    to={{
                      area: "workflows",
                      workflow_id: r.workflow_id,
                      revision_id: r.revision_id,
                      node_id: r.node_id,
                    }}
                  >
                    定位引用节点
                  </Jump>
                </article>
              ))
            }
          </List>
          <List title="命名预设" op="list_presets" ids={ids} version={version}>
            {(rows) =>
              rows.map((p) => (
                <article key={p.preset_id}>
                  <button onClick={() => setPreset(p)}>{p.name}</button>
                  <button onClick={() => setUse({ ...use, parameters: { ...p.parameters } })}>复制到试算</button>
                  <Action
                    warn={`删除预设 ${p.name}？已复制的参数不受影响。`}
                    run={async (k) => {
                      await request("delete_preset", { ...ids, preset_id: p.preset_id }, undefined, {}, k);
                      setPreset(emptyPreset());
                      refresh((v) => v + 1);
                    }}
                  >
                    删除预设
                  </Action>
                </article>
              ))
            }
          </List>
          <button onClick={() => setPreset(emptyPreset())}>新预设</button>
          <Fields model="Preset" only={["name", "parameters"]} value={preset} change={setPreset} />
          <Action
            disabled={!preset.name.trim()}
            identity={JSON.stringify(preset)}
            run={async (k) => {
              setPreset(await request("save_preset", { ...ids, preset_id: preset.preset_id }, preset, {}, k));
              refresh((v) => v + 1);
            }}
          >
            保存命名预设
          </Action>
        </>
      )}
    </section>
  );
}
