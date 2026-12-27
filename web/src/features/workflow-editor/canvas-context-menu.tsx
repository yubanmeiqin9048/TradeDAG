import {
  BoxSelect,
  ClipboardPaste,
  Columns3,
  Copy,
  GitBranch,
  LayoutGrid,
  Maximize,
  Network,
  Play,
  Plus,
  StickyNote,
  Trash2,
} from "lucide-react";
import { useMemo, type ReactNode } from "react";

import type { NodeType } from "@/shared/api/resources";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
} from "@/shared/ui/dropdown-menu";

import type { EditorMenuState, InsertNodeOpts } from "./editor-helpers";
import { KindIcon } from "./flow/kind-icon";
import {
  placeBranchChild,
  type AnnotationKind,
  type DraftNode,
  type Edge,
  type Graph,
  type NodeKind,
} from "./lib/graph";

function CanvasMenu({
  x,
  y,
  label,
  onClose,
  children,
  className,
}: {
  x: number;
  y: number;
  label: string;
  onClose: () => void;
  children: ReactNode;
  className: string;
}) {
  const anchor = useMemo(() => ({ getBoundingClientRect: () => new DOMRect(x, y, 0, 0) }), [x, y]);
  return (
    <DropdownMenu open modal={false} onOpenChange={(open) => !open && onClose()}>
      <DropdownMenuContent anchor={anchor} align="start" sideOffset={0} aria-label={label} className={className}>
        {children}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function CanvasContextMenus({
  menu,
  setMenu,
  graph,
  selectedIds,
  hasClipboard,
  quickAddSource,
  quickAddTypes,
  insertEdgeTarget,
  insertEdgeTypes,
  kindName,
  getViewportCenter,
  onFitCanvas,
  onCreateNodeAt,
  onCopyNodes,
  onDuplicateNodes,
  onOpenDebugNode,
  onRunToNode,
  onSelectDownstream,
  onCloneDownstream,
  onDeleteNodes,
  onDeleteEdge,
  onAddAnnotation,
  onPasteClipboard,
  onAutoLayout,
}: {
  menu: EditorMenuState;
  setMenu: (next: EditorMenuState | ((cur: EditorMenuState) => EditorMenuState)) => void;
  graph: Graph;
  selectedIds: string[];
  hasClipboard: boolean;
  quickAddSource?: DraftNode;
  quickAddTypes: NodeType[];
  insertEdgeTarget?: Edge;
  insertEdgeTypes: NodeType[];
  kindName: (kind: string) => string;
  getViewportCenter: () => { x: number; y: number };
  onFitCanvas: () => void;
  onCreateNodeAt: (kind: NodeKind, pos: { x: number; y: number }, opts?: InsertNodeOpts) => void;
  onCopyNodes: (ids: string[]) => void;
  onDuplicateNodes: (ids: string[]) => void;
  onOpenDebugNode: (nodeId: string) => void;
  onRunToNode: (nodeId: string) => void;
  onSelectDownstream: (nodeId: string) => void;
  onCloneDownstream: (nodeId: string) => void;
  onDeleteNodes: (ids: string[]) => void;
  onDeleteEdge: (edgeId: string) => void;
  onAddAnnotation: (kind: AnnotationKind, worldPos?: { x: number; y: number }) => void;
  onPasteClipboard: (worldPos?: { x: number; y: number }) => void;
  onAutoLayout: () => void;
}) {
  const quickAdd = menu && menu !== "add" && menu.kind === "quick" ? menu : null;
  const insertEdgeMenu = menu && menu !== "add" && menu.kind === "insert-edge" ? menu : null;
  const contextMenu =
    menu && menu !== "add" && menu.kind !== "quick" && menu.kind !== "insert-edge" ? menu : null;

  return (
    <>
      {quickAdd && (
        <CanvasMenu
          x={quickAdd.clientX}
          y={quickAdd.clientY}
          label="快捷添加节点"
          onClose={() => setMenu(null)}
          className="flex max-h-[min(18rem,var(--available-height))] w-52 flex-col rounded-xl p-0"
        >
          <div className="border-b border-border-soft bg-inset px-3 py-1.5 text-2xs font-semibold text-muted-foreground">
            {quickAddSource ? `连接到「${kindName(quickAddSource.config.kind)}」下游` : "在此添加节点"}
          </div>
          <div className="flex flex-col gap-0.5 overflow-y-auto p-1.5">
            {quickAddTypes.map((t) => (
              <DropdownMenuItem
                key={t.kind}
                className="h-8 shrink-0 rounded-lg px-2"
                onClick={() => {
                  const kind = t.kind as NodeKind;
                  if (quickAdd.sourceId) {
                    const pos = quickAdd.worldPos ?? placeBranchChild(graph, quickAdd.sourceId);
                    onCreateNodeAt(kind, pos, {
                      connectFrom: quickAdd.sourceId,
                      sourcePortId: quickAdd.sourcePortId,
                      avoidOverlap: false,
                    });
                  } else {
                    const pos = quickAdd.worldPos ?? getViewportCenter();
                    onCreateNodeAt(kind, pos, { avoidOverlap: false });
                  }
                }}
              >
                <KindIcon kind={t.kind} className="size-5" />
                <span className="truncate">{t.name}</span>
              </DropdownMenuItem>
            ))}
            {quickAddTypes.length === 0 && (
              <p className="px-2 py-2 text-2xs text-faint">该节点没有可用的下游类型</p>
            )}
          </div>
        </CanvasMenu>
      )}

      {contextMenu && (
        <CanvasMenu
          x={contextMenu.clientX}
          y={contextMenu.clientY}
          label="画布快捷菜单"
          onClose={() => setMenu((current) => (current === contextMenu ? null : current))}
          className="flex w-48 flex-col gap-0.5 rounded-xl p-1.5"
        >
          {contextMenu.kind === "node" ? (
            <>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  const ids = selectedIds.includes(contextMenu.nodeId) ? selectedIds : [contextMenu.nodeId];
                  onCopyNodes(ids);
                }}
              >
                <Copy className="size-3.5 text-muted-foreground" />
                <span className="flex-1">复制</span>
                <span className="font-mono text-[10px] text-faint">Ctrl+C</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  const ids = selectedIds.includes(contextMenu.nodeId) ? selectedIds : [contextMenu.nodeId];
                  onDuplicateNodes(ids);
                }}
              >
                <Copy className="size-3.5 text-muted-foreground" />
                <span className="flex-1">克隆</span>
                <span className="font-mono text-[10px] text-faint">Ctrl+D</span>
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  setMenu(null);
                  onOpenDebugNode(contextMenu.nodeId);
                }}
              >
                <Columns3 className="size-3.5 text-muted-foreground" />
                <span>三栏调试（输入/输出）</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  setMenu(null);
                  onRunToNode(contextMenu.nodeId);
                }}
              >
                <Play className="size-3.5 text-muted-foreground" />
                <span>运行到此节点</span>
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => onSelectDownstream(contextMenu.nodeId)}
              >
                <Network className="size-3.5 text-muted-foreground" />
                <span>选中下游分支</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => onCloneDownstream(contextMenu.nodeId)}
              >
                <GitBranch className="size-3.5 text-muted-foreground" />
                <span>克隆为新分支</span>
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                danger
                className="h-7 px-2"
                onClick={() => {
                  const ids = selectedIds.includes(contextMenu.nodeId) ? selectedIds : [contextMenu.nodeId];
                  onDeleteNodes(ids);
                }}
              >
                <Trash2 className="size-3.5" />
                <span className="flex-1">删除</span>
                <span className="font-mono text-[10px] opacity-70">Del</span>
              </DropdownMenuItem>
            </>
          ) : contextMenu.kind === "edge" ? (
            <>
              {(() => {
                const edgeObj = graph.edges.find((e) => e.edge_id === contextMenu.edgeId);
                if (!edgeObj || edgeObj.kind !== "data") return null;
                return (
                  <>
                    <DropdownMenuItem
                      className="h-7 px-2"
                      onClick={() => {
                        setMenu({
                          kind: "insert-edge",
                          edgeId: contextMenu.edgeId,
                          clientX: contextMenu.clientX,
                          clientY: contextMenu.clientY,
                        });
                      }}
                    >
                      <Plus className="size-3.5 text-muted-foreground" />
                      <span>在此连线插入节点…</span>
                    </DropdownMenuItem>
                    <DropdownMenuSeparator />
                  </>
                );
              })()}
              <DropdownMenuItem
                danger
                className="h-7 px-2"
                onClick={() => onDeleteEdge(contextMenu.edgeId)}
              >
                <Trash2 className="size-3.5" />
                <span className="flex-1">删除连线</span>
                <span className="font-mono text-[10px] opacity-70">Del</span>
              </DropdownMenuItem>
            </>
          ) : (
            <>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => {
                  setMenu({
                    kind: "quick",
                    clientX: contextMenu.clientX,
                    clientY: contextMenu.clientY,
                    worldPos: contextMenu.worldPos,
                  });
                }}
              >
                <Plus className="size-3.5 text-muted-foreground" />
                <span>在此添加节点…</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => onAddAnnotation("group", contextMenu.worldPos)}
              >
                <BoxSelect className="size-3.5 text-muted-foreground" />
                <span>添加分组框</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                className="h-7 px-2"
                onClick={() => onAddAnnotation("note", contextMenu.worldPos)}
              >
                <StickyNote className="size-3.5 text-muted-foreground" />
                <span>添加便签注释</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={!hasClipboard}
                className="h-7 px-2"
                onClick={() => onPasteClipboard(contextMenu.worldPos)}
              >
                <ClipboardPaste className="size-3.5 text-muted-foreground" />
                <span className="flex-1">粘贴</span>
                <span className="font-mono text-[10px] text-faint">Ctrl+V</span>
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem className="h-7 px-2" onClick={onFitCanvas}>
                <Maximize className="size-3.5 text-muted-foreground" />
                <span className="flex-1">适应画布</span>
                <span className="font-mono text-[10px] text-faint">F</span>
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={!graph.nodes.length}
                className="h-7 px-2"
                onClick={onAutoLayout}
              >
                <LayoutGrid className="size-3.5 text-muted-foreground" />
                <span>自动排版</span>
              </DropdownMenuItem>
            </>
          )}
        </CanvasMenu>
      )}

      {insertEdgeMenu && insertEdgeTarget && (
        <CanvasMenu
          x={insertEdgeMenu.clientX}
          y={insertEdgeMenu.clientY}
          label="在线上插入节点"
          onClose={() => setMenu((current) => (current === insertEdgeMenu ? null : current))}
          className="flex max-h-80 w-48 flex-col overflow-hidden rounded-xl"
        >
          <div className="border-b border-border-soft px-3 py-1.5 text-2xs font-medium text-muted-foreground">
            在此连线插入节点
          </div>
          <div className="flex flex-col gap-0.5 overflow-y-auto p-1.5">
            {insertEdgeTypes.map((t) => (
              <DropdownMenuItem
                key={t.kind}
                className="h-8 shrink-0 rounded-lg px-2"
                onClick={() => {
                  const kind = t.kind as NodeKind;
                  const src = graph.nodes.find((n) => n.node_id === insertEdgeTarget.source_node_id);
                  const tgt = graph.nodes.find((n) => n.node_id === insertEdgeTarget.target_node_id);
                  const mid =
                    src && tgt
                      ? { x: (src.x + tgt.x) / 2, y: (src.y + tgt.y) / 2 }
                      : { x: 248, y: 80 };
                  onCreateNodeAt(kind, mid, { insertEdgeId: insertEdgeTarget.edge_id, avoidOverlap: false });
                }}
              >
                <KindIcon kind={t.kind} className="size-5" />
                <span className="truncate">{t.name}</span>
              </DropdownMenuItem>
            ))}
            {insertEdgeTypes.length === 0 && (
              <p className="px-2 py-2 text-2xs text-faint">该连线暂无可插入的中间节点</p>
            )}
          </div>
        </CanvasMenu>
      )}
    </>
  );
}
