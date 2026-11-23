import { useState } from "react";
import { api, newKey } from "../../api/client";
import type { FormulaDefinition, FormulaPreset, Page } from "../../api/types";
import type { AsyncResult } from "../../lib/useAsync";
import { useCommand } from "../../lib/useAsync";
import {
  Button,
  ConfirmDialog,
  EmptyState,
  ErrorState,
  Field,
  IconButton,
  Notice,
  TableSkeleton,
  TableWrap,
  TextInput,
  cx,
  useToast,
} from "../../components/ui";
import { fieldHintClass, tableClass } from "../../lib/styles";
import { errorMessage } from "../../lib/format";
import { formatParameters } from "./helpers";

// 预设表末列的操作按钮右对齐并保持单行。
const TABLE_ACTIONS = "flex items-center justify-end gap-1 whitespace-nowrap";

export function PresetsTab({
  draft,
  currentParameters,
  stored,
  presets,
  applyParameters,
  onApplied,
}: {
  draft: FormulaDefinition;
  currentParameters: Record<string, number>;
  stored: boolean;
  presets: AsyncResult<Page<FormulaPreset> | undefined>;
  applyParameters: (parameters: Record<string, number>) => void;
  onApplied: () => void;
}) {
  const toast = useToast();
  const save = useCommand();
  const remove = useCommand();
  const [name, setName] = useState("");
  const [deleting, setDeleting] = useState<FormulaPreset | null>(null);

  const savePreset = async () => {
    if (!stored || !name.trim()) return;
    const result = await save.run(() =>
      api.formulas.savePreset({
        preset_id: `p_${newKey().replace(/-/g, "").slice(0, 10)}`,
        formula_id: draft.formula_id,
        name: name.trim(),
        parameters: currentParameters,
      }),
    );
    if (result.ok) {
      setName("");
      presets.reload();
      toast.push({ tone: "success", title: `预设「${result.value.name}」已保存` });
    }
  };

  const confirmDelete = async () => {
    if (!deleting) return;
    const target = deleting;
    const result = await remove.run(() =>
      api.formulas.deletePreset(draft.formula_id, target.preset_id),
    );
    setDeleting(null);
    if (result.ok) {
      presets.reload();
      toast.push({ tone: "success", title: `预设「${target.name}」已删除` });
    } else {
      toast.push({
        tone: "danger",
        title: "预设删除未完成",
        description: errorMessage(result.error),
      });
    }
  };

  if (!stored) {
    return (
      <Notice tone="muted" title="保存后可管理预设">
        预设以公式身份保存；先保存当前公式，再把常用参数组合存为命名预设。
      </Notice>
    );
  }

  return (
    <div>
      <div className="flex flex-wrap items-end gap-2.5">
        <Field
          label="新预设名称"
          hint="名称用于在公式与节点中辨认；参数取自当前试算口径。"
          className="flex-[1_1_260px] max-w-[420px]"
        >
          <TextInput
            value={name}
            maxLength={80}
            placeholder="例如：短线 5 / 20"
            disabled={draft.archived}
            onChange={(event) => setName(event.currentTarget.value)}
          />
        </Field>
        <Button
          variant="primary"
          icon="save"
          onClick={savePreset}
          loading={save.pending}
          disabled={draft.archived || !name.trim() || save.pending}
        >
          以当前参数保存
        </Button>
      </div>
      <div className={cx(fieldHintClass, "mt-1.5 mb-3.5")}>
        当前参数：{formatParameters(currentParameters)}
      </div>

      {save.error ? (
        <div className="mb-3 flex flex-col gap-2">
          <ErrorState error={save.error}>
            <Button size="sm" onClick={save.clear}>
              关闭
            </Button>
          </ErrorState>
        </div>
      ) : null}

      {presets.status === "loading" && !presets.data ? (
        <TableSkeleton rows={3} columns={3} />
      ) : presets.error && !presets.data ? (
        <ErrorState error={presets.error} onRetry={presets.reload} />
      ) : !presets.data || presets.data.items.length === 0 ? (
        <EmptyState
          icon="formula"
          title="还没有预设"
          description="保存一组常用参数后，套用预设会把参数复制到试算口径；不会改写保存修订。"
        />
      ) : (
        <>
          {presets.error ? (
            <Notice
              tone="warning"
              title="预设可能不是最新"
              actions={
                <Button size="sm" onClick={presets.reload}>
                  重试
                </Button>
              }
            >
              {errorMessage(presets.error)}
            </Notice>
          ) : null}
          <TableWrap>
            <table className={tableClass}>
              <thead>
                <tr>
                  <th>名称</th>
                  <th>参数</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {presets.data.items.map((preset) => (
                  <tr key={preset.preset_id}>
                    <td>{preset.name}</td>
                    <td className="text-meta text-muted">{formatParameters(preset.parameters)}</td>
                    <td className={TABLE_ACTIONS}>
                      <Button
                        size="sm"
                        onClick={() => {
                          applyParameters(preset.parameters);
                          onApplied();
                          toast.push({
                            tone: "info",
                            title: `已套用「${preset.name}」`,
                            description: "参数已复制到试算口径，未修改保存修订。",
                          });
                        }}
                      >
                        套用
                      </Button>
                      <IconButton
                        icon="trash"
                        label={`删除预设 ${preset.name}`}
                        size={14}
                        tone="danger"
                        disabled={draft.archived}
                        onClick={() => setDeleting(preset)}
                      />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
          <div className={cx(fieldHintClass, "mt-1.5")}>
            共 {presets.data.total} 个预设
            {presets.data.total > presets.data.items.length
              ? `，当前显示前 ${presets.data.items.length} 个`
              : ""}
            。
          </div>
        </>
      )}

      <ConfirmDialog
        open={deleting !== null}
        title="删除预设？"
        description={
          deleting ? `预设「${deleting.name}」将从当前公式移除；已保存修订中的节点参数不受影响。` : undefined
        }
        confirmLabel="删除"
        tone="danger"
        pending={remove.pending}
        onConfirm={confirmDelete}
        onCancel={() => setDeleting(null)}
      />
    </div>
  );
}
