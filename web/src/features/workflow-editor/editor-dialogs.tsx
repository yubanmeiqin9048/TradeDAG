import { ConfirmDialog } from "@/shared/ui/alert-dialog";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/shared/ui/dialog";

import type { PendingPortChoice, PendingRuleDelete } from "./editor-helpers";
import { findPort, type Graph } from "./lib/graph";
import { connectedRuleImpact, ROUTE_MODES } from "./lib/route-rules";

export function EditorDialogs({
  graph,
  labelOf,
  pendingPortChoice,
  onClearPortChoice,
  pendingSecondRuleNodeId,
  onClearSecondRule,
  onConfirmSecondRuleMode,
  pendingRuleDelete,
  onClearRuleDelete,
  onConfirmRuleDelete,
  pendingLeave,
  hasServerDraft,
  onClearLeave,
  onConfirmLeave,
}: {
  graph: Graph;
  labelOf: (id: string) => string;
  pendingPortChoice: PendingPortChoice | null;
  onClearPortChoice: () => void;
  pendingSecondRuleNodeId: string | null;
  onClearSecondRule: () => void;
  onConfirmSecondRuleMode: (mode: "exclusive" | "independent") => void;
  pendingRuleDelete: PendingRuleDelete | null;
  onClearRuleDelete: () => void;
  onConfirmRuleDelete: () => void;
  pendingLeave: (() => void) | null;
  hasServerDraft: boolean;
  onClearLeave: () => void;
  onConfirmLeave: () => void;
}) {
  return (
    <>
      <Dialog open={!!pendingPortChoice} onOpenChange={(open) => !open && onClearPortChoice()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>选择输入角色</DialogTitle>
            <DialogDescription>
              「{pendingPortChoice?.targetLabel}」存在多个可用输入角色，请选择本次连线的目标端口。
            </DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            {pendingPortChoice?.ports.map((port) => (
              <button
                key={port.port_id}
                type="button"
                aria-label={port.label}
                className="grid cursor-pointer gap-0.5 rounded-lg border p-3 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => {
                  const pick = pendingPortChoice.onPick;
                  onClearPortChoice();
                  pick(port.port_id);
                }}
              >
                <span className="text-sm font-medium">{port.label}</span>
                <span className="font-mono text-2xs text-faint">端口 {port.port_id}</span>
              </button>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      <Dialog open={!!pendingSecondRuleNodeId} onOpenChange={(open) => !open && onClearSecondRule()}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>选择匹配模式</DialogTitle>
            <DialogDescription>添加第二路普通规则前请选择匹配方式，之后可随时切换且保留规则与连线。</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2">
            {ROUTE_MODES.map(({ value, label, description }) => (
              <button
                key={value}
                type="button"
                aria-label={label}
                aria-describedby={`canvas-route-mode-${value}`}
                className="grid cursor-pointer gap-1 rounded-lg border p-3 text-left hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => onConfirmSecondRuleMode(value)}
              >
                <span className="text-sm font-medium">{label}</span>
                <span id={`canvas-route-mode-${value}`} className="text-xs leading-relaxed text-muted-foreground">
                  {description}
                </span>
              </button>
            ))}
          </div>
        </DialogContent>
      </Dialog>

      <ConfirmDialog
        open={!!pendingRuleDelete}
        onOpenChange={(open) => !open && onClearRuleDelete()}
        tone="danger"
        title={pendingRuleDelete ? `删除规则「${pendingRuleDelete.ruleName}」？` : "删除规则？"}
        description={
          pendingRuleDelete
            ? (() => {
                const impact = connectedRuleImpact(
                  graph,
                  pendingRuleDelete.nodeId,
                  pendingRuleDelete.portId,
                );
                return `该出口当前连接了 ${impact.edges.length} 条连线、涉及 ${impact.downstreamNodeIds.length} 个下游节点。确认后仅删除该规则及其连线，下游节点及其配置将被完整保留。`;
              })()
            : ""
        }
        details={
          pendingRuleDelete ? (
            (() => {
              const impact = connectedRuleImpact(
                graph,
                pendingRuleDelete.nodeId,
                pendingRuleDelete.portId,
              );
              return (
                <div className="flex flex-col gap-1.5 text-2xs">
                  <p className="font-medium text-foreground">受影响的连线与下游节点：</p>
                  <ul className="list-disc space-y-0.5 pl-4 text-muted-foreground">
                    {impact.edges.map((e) => {
                      const tgtNode = graph.nodes.find((n) => n.node_id === e.target_node_id);
                      const tgtPort = tgtNode ? findPort(tgtNode.config, e.target_port_id) : undefined;
                      return (
                        <li key={e.edge_id}>
                          {pendingRuleDelete.ruleName} → {labelOf(e.target_node_id)}
                          {tgtPort ? ` · ${tgtPort.label}` : ""}
                        </li>
                      );
                    })}
                  </ul>
                </div>
              );
            })()
          ) : undefined
        }
        confirmLabel="确认删除规则"
        cancelLabel="取消"
        onConfirm={onConfirmRuleDelete}
      />

      <ConfirmDialog
        open={!!pendingLeave}
        onOpenChange={(open) => !open && onClearLeave()}
        tone="danger"
        title="放弃未保存的修改？"
        description={
          hasServerDraft
            ? "草稿已自动暂存，直接刷新或重开编辑器可恢复；确认放弃将清除未保存草稿并返回运行页。"
            : "当前节点图有尚未保存的改动，离开后草稿不会被保留。"
        }
        confirmLabel="放弃修改"
        cancelLabel="继续编辑"
        onConfirm={onConfirmLeave}
      />
    </>
  );
}
