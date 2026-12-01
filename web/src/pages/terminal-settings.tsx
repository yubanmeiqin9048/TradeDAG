/** 终端配置由插件声明，保存与连接分开；配置变化重启后生效。 */
import { useState } from "react";

import { api, type TerminalConfiguration, type TerminalView } from "@/api/workbench";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { SERVICE_STATE } from "@/lib/labels";

const SELECT_CLASS =
  "h-8 w-full min-w-0 rounded-md border border-input bg-inset px-2.5 text-xs text-foreground transition-colors focus-visible:border-primary focus-visible:outline-none disabled:opacity-45";

export function TerminalSettings() {
  const poll = usePoll((signal) => api.terminal(signal), []);
  const state = poll.data ? SERVICE_STATE[poll.data.state] : undefined;

  return (
    <Card className="flex min-w-0 flex-col">
      <CardHeader
        title="交易终端"
        hint="人工启动并登录终端后连接；配置和插件更新需重启"
        aside={state && <Badge tone={state[1]}>{state[0]}</Badge>}
      />
      {poll.error && (
        <p role="alert" className="mx-4 mt-3 rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg">
          {poll.error.problem.message}
        </p>
      )}
      {poll.data ? (
        <TerminalForm key={JSON.stringify(poll.data.configuration)} view={poll.data} onSaved={poll.refresh} />
      ) : (
        <p className="px-4 py-6 text-center text-2xs text-faint">读取终端设置中…</p>
      )}
    </Card>
  );
}

function TerminalForm({ view, onSaved }: { view: TerminalView; onSaved: () => void }) {
  const initialize = (pluginId: string, fillRequiredBooleans = true): TerminalConfiguration => {
    const selected = view.plugins.find((p) => p.plugin_id === pluginId);
    const values = { ...(pluginId === view.configuration.plugin_id ? view.configuration.values : {}) };
    for (const field of selected?.fields ?? []) {
      if (values[field.key] !== undefined) continue;
      if (field.default !== null && field.default !== undefined) values[field.key] = field.default;
      else if (fillRequiredBooleans && field.kind === "boolean" && field.required) values[field.key] = false;
    }
    return { plugin_id: pluginId, values };
  };
  const [draft, setDraft] = useState<TerminalConfiguration>(() => initialize(view.configuration.plugin_id));
  const save = useCommand(api.saveTerminal);
  const connect = useCommand(api.connectTerminal);
  const plugin = view.plugins.find((p) => p.plugin_id === draft.plugin_id);
  const active = view.plugins.find((p) => p.plugin_id === view.configuration.plugin_id);
  const dirty = JSON.stringify(draft) !== JSON.stringify(initialize(view.configuration.plugin_id, false));
  const locked = save.pending || save.uncertain;
  const update = (key: string, value: string | number | boolean | undefined) => {
    const values = { ...draft.values };
    if (value === undefined) delete values[key];
    else values[key] = value;
    setDraft({ ...draft, values });
  };

  return (
    <div className="flex flex-1 flex-col gap-3 px-4 py-3">
      <form
        id="terminal-settings-form"
        className="space-y-3"
        onSubmit={async (event) => {
          event.preventDefault();
          if (await save.run(draft)) onSaved();
        }}
      >
        <div className="space-y-1">
          <div className="grid grid-cols-[80px_1fr] items-center gap-2">
            <label className="text-2xs text-faint" htmlFor="terminal-plugin">
              终端插件
            </label>
            <select
              id="terminal-plugin"
              className={SELECT_CLASS}
              value={draft.plugin_id}
              disabled={locked}
              onChange={(event) => {
                setDraft(initialize(event.target.value));
              }}
            >
              {!view.plugins.some((p) => p.plugin_id === draft.plugin_id) && (
                <option value={draft.plugin_id}>{draft.plugin_id}（未找到）</option>
              )}
              {view.plugins.map((p) => (
                <option key={p.plugin_id} value={p.plugin_id} disabled={!p.available}>
                  {p.name} · {p.version ?? "版本未知"}
                  {p.available ? "" : "（不可用）"}
                </option>
              ))}
            </select>
          </div>
          {plugin?.available && (
            <p className="pl-[88px] text-2xs text-faint">
              版本 {plugin.version} · 接口 {plugin.api_version} 兼容
            </p>
          )}
          {view.plugins
            .filter((p) => !p.available)
            .map((p) => (
              <p key={p.plugin_id} className="pl-[88px] text-2xs text-warn-fg">
                {p.name}：{p.reason}
              </p>
            ))}
          {!view.plugins.length && <p className="pl-[88px] text-2xs text-faint">未发现可用终端插件。</p>}
        </div>

        {plugin?.fields.map((field) => {
          const value = draft.values[field.key];
          const id = `terminal-${field.key}`;
          return (
            <div key={field.key} className="space-y-1">
              <div className="grid grid-cols-[80px_1fr] items-center gap-2">
                <label htmlFor={id} className="text-2xs text-faint">
                  {field.label}
                </label>
                {field.kind === "boolean" ? (
                  <div className="flex h-8 items-center">
                    <input
                      id={id}
                      type="checkbox"
                      className="size-4 accent-primary"
                      checked={value === true}
                      disabled={locked}
                      onChange={(e) => update(field.key, e.target.checked)}
                    />
                  </div>
                ) : field.kind === "choice" ? (
                  <select
                    id={id}
                    className={SELECT_CLASS}
                    required={field.required}
                    disabled={locked}
                    value={String(value ?? "")}
                    onChange={(e) => update(field.key, e.target.value || undefined)}
                  >
                    <option value="">请选择</option>
                    {field.choices.map((choice) => (
                      <option key={choice} value={choice}>
                        {choice}
                      </option>
                    ))}
                  </select>
                ) : (
                  <Input
                    id={id}
                    type={field.kind === "integer" ? "number" : "text"}
                    step={field.kind === "integer" ? 1 : undefined}
                    required={field.required}
                    disabled={locked}
                    value={String(value ?? "")}
                    onChange={(e) =>
                      update(
                        field.key,
                        field.kind === "integer"
                          ? e.target.value === ""
                            ? undefined
                            : Number(e.target.value)
                          : e.target.value,
                      )
                    }
                  />
                )}
              </div>
              {field.description && <p className="pl-[88px] text-2xs text-faint">{field.description}</p>}
            </div>
          );
        })}
      </form>

      {save.error && (
        <p role="alert" className="rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg">
          {save.uncertain ? "保存结果未知，请重试同一配置。" : save.error.problem.message}
        </p>
      )}
      {connect.error && (
        <p role="alert" className="rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg">
          {connect.error.problem.message}
        </p>
      )}
      {view.restart_required && (
        <p className="rounded-md border border-warn/25 bg-warn/10 px-3 py-2 text-2xs text-warn-fg">
          配置已保存，请重启工作台后连接。
        </p>
      )}

      <div className="mt-auto flex items-center gap-2 border-t border-border-soft pt-3">
        <p className="min-w-0 flex-1 truncate text-2xs text-faint" title={view.reason ?? undefined}>
          {SERVICE_STATE[view.state][0]}
          {view.reason ? `：${view.reason}` : ""}
        </p>
        <Button type="submit" form="terminal-settings-form" disabled={!plugin?.available || !dirty || save.pending}>
          {save.pending ? "保存中…" : "保存终端配置"}
        </Button>
        <Button
          disabled={view.restart_required || !active?.available || dirty || connect.pending || save.pending || save.uncertain}
          onClick={async () => {
            if (await connect.run()) onSaved();
          }}
        >
          {connect.pending ? "连接中…" : "连接／重新连接"}
        </Button>
      </div>
    </div>
  );
}
