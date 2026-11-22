import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type {
  FormulaDefinition,
  FormulaUse,
  InputSpec,
  Page,
  TrialValue,
  Unit,
} from "../../api/types";
import { useAsync, useCommand } from "../../lib/useAsync";
import { trialSubject } from "./helpers";

const DEFAULT_SPEC: InputSpec = {
  period: "day",
  adjustment: "none",
  include_in_progress: false,
  window: 120,
};

/**
 * 公式试算的单对象口径。试算只读取当前标的，不创建轮次、计划或原单。
 */
export function useTrial(draft: FormulaDefinition | null) {
  const [outputName, setOutputName] = useState("");
  const [parameterValues, setParameterValues] = useState<Record<string, number>>({});
  const [spec, setSpec] = useState<InputSpec>(DEFAULT_SPEC);
  const [subjectMode, setSubjectMode] = useState<"security" | "position">("security");
  const [market, setMarket] = useState<"SH" | "SZ">("SZ");
  const [code, setCode] = useState("000001");
  const [unitId, setUnitId] = useState("");
  const [value, setValue] = useState<TrialValue | null>(null);
  const command = useCommand();
  const units = useAsync<Page<Unit>>(() => api.units.list({ limit: 100 }), []);

  useEffect(() => {
    if (!draft) return;
    setOutputName(draft.outputs[0]?.name ?? "");
    setParameterValues(
      Object.fromEntries(draft.parameters.map((parameter) => [parameter.name, parameter.default])),
    );
    setValue(null);
    command.clear();
    // 只在切换到另一份定义时重置试算口径；同一公式的编辑保留当前输入。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [draft?.formula_id]);

  useEffect(() => {
    if (unitId || !units.data) return;
    const first = units.data.items.find((unit) => !unit.archived) ?? units.data.items[0];
    if (first) setUnitId(first.unit_id);
  }, [units.data, unitId]);

  useEffect(() => {
    if (!draft) return;
    if (!draft.outputs.some((output) => output.name === outputName)) {
      setOutputName(draft.outputs[0]?.name ?? "");
    }
  }, [draft?.outputs, outputName, draft]);

  const parameters = Object.fromEntries(
    (draft?.parameters ?? []).map((parameter) => [
      parameter.name,
      parameterValues[parameter.name] ?? parameter.default,
    ]),
  );
  const codeOk = /^\d{6}$/.test(code);
  const blocked =
    !draft ||
    draft.archived ||
    !outputName ||
    !codeOk ||
    (subjectMode === "position" && !unitId);
  const subject = trialSubject(subjectMode, market, code, unitId);

  const run = async () => {
    if (!draft || blocked) return;
    setValue(null);
    const use: FormulaUse = {
      formula_id: draft.formula_id,
      output: outputName,
      parameters,
      inputs: spec,
    };
    const result = await command.run(() => api.formulas.trial(draft, use, subject));
    if (result.ok) setValue(result.value);
  };

  const applyParameters = (next: Record<string, number>) => {
    if (!draft) return;
    setParameterValues(
      Object.fromEntries(
        draft.parameters.map((parameter) => [parameter.name, next[parameter.name] ?? parameter.default]),
      ),
    );
    setValue(null);
  };

  return {
    outputName,
    setOutputName,
    parameterValues,
    setParameterValues,
    parameters,
    applyParameters,
    spec,
    setSpec,
    subjectMode,
    setSubjectMode,
    market,
    setMarket,
    code,
    setCode,
    unitId,
    setUnitId,
    value,
    setValue,
    command,
    units,
    subject,
    codeOk,
    blocked,
    run,
  };
}

export type TrialController = ReturnType<typeof useTrial>;
