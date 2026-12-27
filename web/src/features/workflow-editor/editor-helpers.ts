import type { ReactNode } from "react";

import type { Revision } from "@/shared/api/resources";

import type { CanvasContextMenuEvent, CanvasHandle } from "./canvas";
import { blankGraph, NODE_H, NODE_W, type DraftNode, type Graph, type PortDescriptor } from "./lib/graph";

export const DRAFT_AUTOSAVE_MS = 300;
export const GRAPH_INSPECT_DEBOUNCE_MS = 120;
export const MAX_HISTORY = 50;

export type LeaveGuard = (proceed: () => void) => void;

export interface StudioEditorNav {
  left?: ReactNode;
  center?: ReactNode;
  rightBefore?: ReactNode;
  rightAfter?: ReactNode;
}

export interface InsertNodeOpts {
  connectFrom?: string;
  sourcePortId?: string;
  avoidOverlap?: boolean;
  insertEdgeId?: string;
}

export interface PendingPortChoice {
  targetLabel: string;
  ports: PortDescriptor[];
  onPick: (portId: string) => void;
}

export interface PendingRuleDelete {
  nodeId: string;
  portId: string;
  ruleName: string;
}

export type EditorMenuState =
  | CanvasContextMenuEvent
  | {
      kind: "quick";
      clientX: number;
      clientY: number;
      worldPos?: { x: number; y: number };
      sourceId?: string;
      sourcePortId?: string;
    }
  | {
      kind: "insert-edge";
      edgeId: string;
      clientX: number;
      clientY: number;
    }
  | "add"
  | null;

export function normalizeGraphNodes(g: Graph): Graph {
  return {
    ...blankGraph(),
    ...g,
    nodes: (g.nodes ?? []).map((n) => ({ ...n, name: n.name ?? "" })),
    edges: g.edges ?? [],
    annotations: g.annotations ?? [],
  };
}

export function toDraft(r: Revision): Graph {
  return normalizeGraphNodes(structuredClone(r.graph) as unknown as Graph);
}

export function structureOf(g: Graph): string {
  return JSON.stringify({
    nodes: g.nodes.map(({ node_id, enabled, config }) => ({ node_id, enabled, config })),
    edges: g.edges,
  });
}

const PASTE_OVERLAP_TOLERANCE = 16;
const PASTE_OVERLAP_STEP = 24;
const PASTE_OVERLAP_MAX_STEPS = 20;

export function pasteAnchorWorld(
  canvas: CanvasHandle | null,
  targetWorld?: { x: number; y: number },
): { x: number; y: number } {
  if (targetWorld) return targetWorld;
  const pointer = canvas?.getPointerWorldPos();
  if (pointer) return pointer;
  const center = canvas?.getViewportCenter() ?? { x: 248, y: 48 };
  return { x: center.x + NODE_W / 2, y: center.y + NODE_H / 2 };
}

export function avoidPasteOverlap(
  existing: readonly DraftNode[],
  pasted: readonly DraftNode[],
  offset: { dx: number; dy: number },
): { dx: number; dy: number } {
  let { dx, dy } = offset;
  const overlapsExisting = (ox: number, oy: number) =>
    pasted.some((cn) =>
      existing.some(
        (en) =>
          Math.abs(en.x - (cn.x + ox)) < PASTE_OVERLAP_TOLERANCE &&
          Math.abs(en.y - (cn.y + oy)) < PASTE_OVERLAP_TOLERANCE,
      ),
    );
  let steps = 0;
  while (overlapsExisting(dx, dy) && steps < PASTE_OVERLAP_MAX_STEPS) {
    dx += PASTE_OVERLAP_STEP;
    dy += PASTE_OVERLAP_STEP;
    steps += 1;
  }
  return { dx, dy };
}
