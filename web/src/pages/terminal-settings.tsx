/**
 * 终端配置由插件声明，保存与连接分开；配置变化重启后生效。
 */
import { CheckCircle2, Plug, RefreshCw, RotateCcw, Save, Terminal } from "lucide-react";
import { useState } from "react";

import { api, type TerminalConfiguration, type TerminalView } from "@/api/workbench";
import { Badge } from "@/components/ui/badge";
import { Banner, ErrorBanner } from "@/components/ui/banner";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import { Tip } from "@/components/ui/tooltip";
import { useAction } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { beijingDateTime, beijingTime } from "@/lib/format";
import { SERVICE_STATE } from "@/lib/labels";
import { cn } from "@/lib/utils";

/** Radix Select 不接受空字符串选项值，用哨兵值表示清空可选下拉项。 */
const EMPTY_CHOICE = "__empty__";

export function TerminalSettings({ onStateChange }: { onStateChange?: () => void } = {}) {
  const poll = usePoll((signal) => api.terminal(signal), [], { topics: ["status"] });
  const view = poll.data;
  const state = view ? SERVICE_STATE[view.state] : undefined;
  const initialLoading = poll.loading && !view;

  const accentClass = !view
    ? "bg-border"
    : view.state === "failed"
      ? "bg-destructive"
      : view.restart_required || view.state === "limited"
        ? "bg-warn"
        : view.state === "available"
          ? "bg-ok"
          : "bg-border";

  return (
    <Card className="flex min-w-0 flex-none flex-col overflow-hidden">
      <div aria-hidden className={cn("h-[3px] flex-none transition-colors", accentClass)} />
      <CardHeader
        title={
          <>
            <Terminal aria-hidden className="size-3.5 text-muted-foreground" />
            <span>交易终端</span>
            {view?.restart_required && <Badge tone="warn">待重启</Badge>}
          </>
        }
        hint="人工启动并登录终端后连接；配置和插件更新需重启"
        aside={
          <div className="flex items-center gap-2">
            {view?.checked_at && (
              <Tip content={`最近核验时间：${beijingDateTime(view.checked_at)}`}>
                <span className="font-mono text-2xs text-faint">核验于 {beijingTime(view.checked_at)}</span>
              </Tip>
            )}
            {state && (
              <Badge tone={state[1]} dot>
                {state[0]}
              </Badge>
            )}
          </div>
        }
      />

      {poll.error && view && (
        <Banner
          tone="warn"
          variant="inline"
          role="alert"
          className="mx-4 mt-3"
          action={
            <Button size="sm" variant="secondary" onClick={poll.refresh}>
              <RefreshCw />
              重试读取
            </Button>
          }
        >
          {poll.error.problem.message}
        </Banner>
      )}

      {initialLoading ? (
        <TerminalSkeleton />
      ) : view ? (
        <TerminalForm
          key={JSON.stringify(view.configuration)}
          view={view}
          onSaved={() => {
            poll.refresh();
            onStateChange?.();
          }}
        />
      ) : (
        <EmptyState
          compact
          tone="warn"
          title="读取交易终端设置失败"
          description={poll.error?.problem.message ?? "未能获取终端配置与插件列表，请重试"}
          action={
            <Button size="sm" variant="secondary" onClick={poll.refresh}>
              <RefreshCw />
              重试读取
            </Button>
          }
        />
      )}
    </Card>
  );
}

function TerminalSkeleton() {
  return (
    <div className="divide-y divide-border-soft">
      <div className="bg-inset/35 px-4 py-3.5">
        <div className="grid grid-cols-[88px_1fr] items-center gap-2.5">
          <Skeleton className="h-4 w-16" />
          <Skeleton className="h-8 w-full" />
        </div>
        <Skeleton className="mt-2 ml-[98px] h-3 w-44" />
      </div>
      <div className="flex flex-col gap-2.5 px-4 py-3.5">
        <Skeleton className="h-3.5 w-20" />
        <div className="grid grid-cols-[88px_1fr] items-center gap-2">
          <Skeleton className="h-4 w-14" />
          <Skeleton className="h-8 w-full" />
        </div>
        <div className="grid grid-cols-[88px_1fr] items-center gap-2">
          <Skeleton className="h-4 w-16" />
          <Skeleton className="h-8 w-full" />
        </div>
      </div>
    </div>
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
  const save = useAction(api.saveTerminal);
  const connect = useAction(api.connectTerminal);

  const plugin = view.plugins.find((p) => p.plugin_id === draft.plugin_id);
  const active = view.plugins.find((p) => p.plugin_id === view.configuration.plugin_id);
  const unavailablePlugins = view.plugins.filter((p) => !p.available);
  const dirty = JSON.stringify(draft) !== JSON.stringify(initialize(view.configuration.plugin_id, false));
  const locked = save.pending || save.uncertain;

  const canSave = !!plugin?.available && dirty && !save.pending;
  const canConnect =
    !view.restart_required &&
    !!active?.available &&
    !dirty &&
    !connect.pending &&
    !save.pending &&
    !save.uncertain;

  const update = (key: string, value: string | number | boolean | undefined) => {
    const values = { ...draft.values };
    if (value === undefined) delete values[key];
    else values[key] = value;
    setDraft({ ...draft, values });
  };

  const actionNote = save.uncertain
    ? "上次保存结果未知，请核对当前配置后重新点击「保存终端配置」"
    : view.restart_required
      ? "配置变更需重启工作台后才可重新连接"
      : !plugin?.available
        ? "当前所选终端插件不可用，无法保存配置"
        : dirty
          ? "有未保存修改，请先保存或还原后再连接终端"
          : !active?.available
            ? "当前生效插件不可用，请先切换并保存可用插件"
            : null;

  return (
    <div className="flex flex-col">
      <form
        id="terminal-settings-form"
        className="divide-y divide-border-soft"
        onSubmit={async (event) => {
          event.preventDefault();
          const result = await save.run(draft);
          if (result) {
            toast.success("终端配置已保存", result.restart_required ? "请重启工作台后重新连接" : undefined);
            onSaved();
          }
        }}
      >
        {/* 插件选择与兼容信息 */}
        <div className="flex flex-col gap-2 bg-inset/35 px-4 py-3.5">
            <div className="grid grid-cols-[88px_1fr] items-center gap-2.5">
              <Label htmlFor="terminal-plugin">终端插件</Label>
              <Select
                value={draft.plugin_id || undefined}
                disabled={locked}
                onValueChange={(next) => {
                  save.reset();
                  setDraft(initialize(next));
                }}
              >
                <SelectTrigger id="terminal-plugin" aria-label="终端插件">
                  <SelectValue placeholder="请选择终端插件" />
                </SelectTrigger>
                <SelectContent>
                  <SelectGroup>
                    {draft.plugin_id && !view.plugins.some((p) => p.plugin_id === draft.plugin_id) && (
                      <SelectItem value={draft.plugin_id}>{draft.plugin_id}（未找到）</SelectItem>
                    )}
                    {view.plugins.map((p) => (
                      <SelectItem key={p.plugin_id} value={p.plugin_id} disabled={!p.available}>
                        {p.name} · {p.version ?? "版本未知"}
                        {p.available ? "" : "（不可用）"}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </div>

            {plugin?.available && (
              <div className="flex items-center gap-1.5 pl-[98px] text-2xs text-faint">
                <CheckCircle2 aria-hidden className="size-3 flex-none text-ok-fg" />
                <span>
                  版本 {plugin.version} · 接口 {plugin.api_version} 兼容
                </span>
              </div>
            )}

            {unavailablePlugins.length > 0 && (
              <Banner tone="warn" variant="inline" className="mt-0.5">
                <div className="flex flex-col gap-0.5">
                  {unavailablePlugins.map((p) => (
                    <span key={p.plugin_id}>
                      {p.name}：{p.reason}
                    </span>
                  ))}
                </div>
              </Banner>
            )}

            {!view.plugins.length && (
              <p className="pl-[98px] text-xs text-faint">未发现可用终端插件。</p>
            )}
          </div>

          {/* 插件声明的动态配置字段 */}
          {plugin && plugin.fields.length > 0 && (
            <div className="flex flex-col gap-2.5 px-4 py-3.5">
              <div className="flex items-center justify-between pb-1">
                <span className="text-2xs font-semibold text-muted-foreground">插件参数</span>
                <span className="font-mono text-2xs text-faint">{plugin.fields.length} 项</span>
              </div>
              <div className="flex flex-col gap-2.5">
                {plugin.fields.map((field) => {
                  const value = draft.values[field.key];
                  const id = `terminal-${field.key}`;
                  return (
                    <div key={field.key} className="flex flex-col gap-1">
                      <div className="grid grid-cols-[88px_1fr] items-center gap-2.5">
                        <div className="flex min-w-0 items-center gap-1">
                          <Label htmlFor={id} className="truncate text-body">
                            {field.label}
                          </Label>
                          {field.required && (
                            <span className="flex-none text-2xs text-fail-fg" aria-hidden>
                              *
                            </span>
                          )}
                        </div>
                        {field.kind === "boolean" ? (
                          <div className="flex h-8 items-center gap-2 rounded-md border border-border-soft bg-inset/60 px-2.5">
                            <Switch
                              id={id}
                              size="sm"
                              aria-label={field.label}
                              checked={value === true}
                              disabled={locked}
                              onCheckedChange={(checked) => update(field.key, checked)}
                            />
                            <span className="text-2xs text-muted-foreground">
                              {value === true ? "已开启" : "未开启"}
                            </span>
                          </div>
                        ) : field.kind === "choice" ? (
                          <Select
                            required={field.required}
                            disabled={locked}
                            value={value ? String(value) : field.required ? undefined : EMPTY_CHOICE}
                            onValueChange={(next) => update(field.key, next === EMPTY_CHOICE ? undefined : next)}
                          >
                            <SelectTrigger id={id} aria-label={field.label}>
                              <SelectValue placeholder="请选择" />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectGroup>
                                {!field.required && <SelectItem value={EMPTY_CHOICE}>请选择</SelectItem>}
                                {field.choices.map((choice) => (
                                  <SelectItem key={choice} value={choice}>
                                    {choice}
                                  </SelectItem>
                                ))}
                              </SelectGroup>
                            </SelectContent>
                          </Select>
                        ) : (
                          <Input
                            id={id}
                            type={field.kind === "integer" ? "number" : "text"}
                            step={field.kind === "integer" ? 1 : undefined}
                            required={field.required}
                            disabled={locked}
                            className={cn(
                              field.kind === "path" && "font-mono",
                              field.kind === "integer" && "font-mono tabular-nums",
                            )}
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
                      {field.description && (
                        <p className="pl-[98px] text-xs leading-relaxed text-faint">{field.description}</p>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}
      </form>

      {(save.error || connect.error || view.restart_required) && (
        <div className="flex flex-col gap-2 border-t border-border-soft px-4 py-3">
          {save.error &&
            (save.uncertain ? (
              <Banner tone="warn" variant="inline" role="alert">
                保存结果未知，请重试同一配置。
              </Banner>
            ) : (
              <ErrorBanner error={save.error} />
            ))}
          <ErrorBanner error={connect.error} />
          {view.restart_required && (
            <Banner tone="warn" variant="inline">
              配置已保存，请重启工作台后连接。
            </Banner>
          )}
        </div>
      )}

      {/* 吸底状态与操作栏：直接展示原因，不把不可点原因藏在悬停提示里 */}
      <div className="flex flex-col gap-1.5 border-t border-border-soft bg-inset/40 px-4 py-2.5">
        <div className="flex items-center justify-between gap-3">
          <Tip content={view.reason ? `${SERVICE_STATE[view.state][0]}：${view.reason}` : undefined}>
            <p className="min-w-0 flex-1 truncate text-2xs text-muted-foreground">
              <span className="font-medium text-body">{SERVICE_STATE[view.state][0]}</span>
              {view.reason ? `：${view.reason}` : ""}
            </p>
          </Tip>
          <div className="flex flex-none items-center gap-2">
            {dirty && !locked && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  save.reset();
                  setDraft(initialize(view.configuration.plugin_id));
                }}
              >
                <RotateCcw />
                还原
              </Button>
            )}
            <Button
              type="submit"
              form="terminal-settings-form"
              variant={canSave ? "primary" : "secondary"}
              disabled={!canSave}
            >
              <Save />
              {save.pending ? "保存中…" : "保存终端配置"}
            </Button>
            <Button
              variant={canConnect ? "primary" : "secondary"}
              disabled={!canConnect}
              onClick={async () => {
                const result = await connect.run();
                if (result) {
                  const [label] = SERVICE_STATE[result.state];
                  if (result.state === "available") {
                    toast.success("交易终端已连接", result.reason ?? "连接核验通过");
                  } else {
                    toast.warn(`终端状态：${label}`, result.reason ?? undefined);
                  }
                  onSaved();
                }
              }}
            >
              <Plug />
              {connect.pending ? "连接中…" : "连接／重新连接"}
            </Button>
          </div>
        </div>
        {actionNote && (
          <p className={cn("text-2xs", view.restart_required || save.uncertain ? "text-warn-fg" : "text-faint")}>
            {actionNote}
          </p>
        )}
      </div>
    </div>
  );
}
