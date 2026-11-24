import { useState } from "react";
import { api } from "../../api/client";
import type { components } from "../../api/schema";
import { Button, ErrorState, Field, Notice, Panel, Select, StatusPill, TextInput } from "../../components/ui";
import { useAsync, useCommand } from "../../lib/useAsync";
import { useUnsavedGuard } from "../../lib/guard";
import { SERVICE_STATE_LABELS, SERVICE_TONES } from "../../lib/services";

type TerminalView = components["schemas"]["TerminalView"];
type Configuration = components["schemas"]["TerminalConfiguration"];

export function TerminalPanel() {
  const terminal = useAsync(() => api.admin.terminal(), []);
  if (!terminal.data) {
    return terminal.error ? <ErrorState error={terminal.error} onRetry={terminal.reload} /> : <p>读取终端插件…</p>;
  }
  return <TerminalForm key={JSON.stringify(terminal.data.configuration)} initial={terminal.data} />;
}

function TerminalForm({ initial }: { initial: TerminalView }) {
  const [view, setView] = useState(initial);
  const [configuration, setConfiguration] = useState<Configuration>(initial.configuration);
  const command = useCommand();
  const plugin = view.plugins.find((item) => item.plugin_id === configuration.plugin_id);
  const dirty = JSON.stringify(configuration) !== JSON.stringify(view.configuration);
  useUnsavedGuard(dirty, "终端插件设置尚未保存，离开会丢失输入。");
  const value = (key: string, next: string | number | boolean) =>
    setConfiguration((previous) => {
      const values = { ...previous.values };
      if (next === "") delete values[key];
      else values[key] = next;
      return { ...previous, values };
    });

  const save = async () => {
    const values = { ...configuration.values };
    for (const field of plugin?.fields ?? []) {
      if (field.kind === "boolean" && field.required) values[field.key] ??= false;
    }
    const result = await command.run(() => api.admin.configureTerminal({ ...configuration, values }));
    if (result.ok) {
      setView(result.value);
      setConfiguration(result.value.configuration);
    }
  };
  const connect = async () => {
    const result = await command.run(() => api.admin.connectTerminal());
    if (result.ok) setView(result.value);
    else {
      const refreshed = await api.admin.terminal().catch(() => undefined);
      if (refreshed) setView(refreshed);
    }
  };

  return (
    <Panel title="交易终端" className="mt-4">
      <Notice tone="neutral" title="人工启动并登录终端">
        登录完成后点击连接。重新连接会核验原账户并继续核对未决委托。安装、升级插件或修改配置后需重启工作台。
      </Notice>
      <Field label="终端插件" hint="只显示本次启动时发现的已安装插件。">
        <Select value={configuration.plugin_id} disabled={command.pending}
          onChange={(event) => setConfiguration({ plugin_id: event.currentTarget.value, values: {} })}>
          {!plugin && <option value={configuration.plugin_id}>{configuration.plugin_id || "未选择"}（未安装）</option>}
          {view.plugins.map((item, index) => (
            <option key={`${item.plugin_id}-${index}`} value={item.plugin_id} disabled={!item.available}>
              {item.name}{item.available ? "" : "（不可用）"}
            </option>
          ))}
        </Select>
      </Field>
      {plugin?.fields.map((field) => (
        <Field key={field.key} label={field.label} hint={field.description}>
          {field.kind === "boolean" ? (
            <input aria-label={field.label} type="checkbox" checked={configuration.values[field.key] === true}
              onChange={(event) => value(field.key, event.currentTarget.checked)} />
          ) : field.kind === "choice" ? (
            <Select aria-label={field.label} value={String(configuration.values[field.key] ?? "")}
              required={field.required} onChange={(event) => value(field.key, event.currentTarget.value)}>
              <option value="">请选择</option>
              {field.choices.map((choice) => <option key={choice} value={choice}>{choice}</option>)}
            </Select>
          ) : (
            <TextInput aria-label={field.label} type={field.kind === "integer" ? "number" : "text"}
              step={field.kind === "integer" ? 1 : undefined} required={field.required}
              value={String(configuration.values[field.key] ?? "")}
              onChange={(event) => value(field.key, field.kind === "integer" && event.currentTarget.value !== ""
                ? Number(event.currentTarget.value) : event.currentTarget.value)} />
          )}
        </Field>
      ))}
      {plugin?.reason && <p>{plugin.reason}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <Button onClick={save} disabled={!dirty || !plugin?.available || command.pending}>保存配置</Button>
        <Button onClick={connect} loading={command.pending}
          disabled={dirty || view.restart_required || !plugin?.available || command.pending}>连接／重新连接</Button>
        <StatusPill tone={SERVICE_TONES[view.state]}>{SERVICE_STATE_LABELS[view.state]}</StatusPill>
      </div>
      {view.restart_required && <p className="mt-2">配置已保存，请重启工作台后连接。</p>}
      {view.reason && <p className="mt-2 text-meta text-muted">{view.reason}</p>}
      {command.error ? <ErrorState error={command.error} /> : null}
    </Panel>
  );
}
