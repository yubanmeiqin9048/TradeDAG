import type { ComponentType } from "react";

import type { NodeConfig } from "./lib/graph";
import { Field, Segmented, Select } from "./inspector-primitives";
import { NODE_REGISTRY } from "./nodes/registry";
import type { Catalog, NodeInputBinding, NodeInspectorProps, RouteEditorContext } from "./nodes/types";
import type { EditorContext } from "./value-spec-editor";

export { Field, Segmented, Select };
export type { Catalog, NodeInputBinding, RouteEditorContext };

export function NodeForm({
  config,
  onChange,
  catalog,
  inputs,
  connectedOutputPorts,
  routeContext,
  editorContext,
  hasTradePath = true,
}: {
  config: NodeConfig;
  onChange: (c: NodeConfig) => void;
  catalog: Catalog;
  inputs: NodeInputBinding[];
  connectedOutputPorts?: ReadonlySet<string>;
  routeContext?: RouteEditorContext;
  editorContext?: EditorContext;
  hasTradePath?: boolean;
}) {
  const descriptor = NODE_REGISTRY[config.kind];
  const Inspector = descriptor.Inspector as ComponentType<NodeInspectorProps>;
  return (
    <Inspector
      config={config as never}
      onChange={onChange}
      catalog={catalog}
      inputs={inputs}
      connectedOutputPorts={connectedOutputPorts}
      routeContext={routeContext}
      editorContext={editorContext}
      hasTradePath={hasTradePath}
    />
  );
}
