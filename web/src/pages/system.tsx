/**
 * 系统：连接与凭据、服务状态、备份。账户快照、未分配资产与 A 股交易费用在交易单元页。
 * 凭据只写不读：输入框提交成功即清空，界面只显示“已配置/未配置”。
 */
import { KeyRound, RefreshCw } from "lucide-react";
import { useState, type ReactNode } from "react";

import { api, type ConnectionView, type Restored } from "@/api/workbench";
import type { ApiError } from "@/api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useCommand } from "@/hooks/use-command";
import { usePoll } from "@/hooks/use-poll";
import { beijingTime, shortId } from "@/lib/format";
import { SERVICE, SERVICE_STATE } from "@/lib/labels";
import { TerminalSettings } from "./terminal-settings";

const CONNECTION_HINT: Record<ConnectionView["connection_id"], [string, string, string]> = {
  gushi: ["选股来源", "来源地址", "https://…"],
  eltdx: ["行情", "行情地址", "主机:端口"],
};

export function SystemPage() {
  const connections = usePoll((s) => api.connections(s), []);
  const status = usePoll((s) => api.status(s), []);
  const backups = usePoll((s) => api.backups({ limit: 20 }, s), [], { polling: false });
  const refresh = useCommand(api.refreshStatus);

  return (
    <div className="grid grid-cols-2 items-stretch gap-4 px-6 py-5">
      <Card className="flex min-w-0 flex-col">
        <CardHeader title="连接" hint="eltdx 不需要凭据；gushi 令牌单独保存，不回显" />
        <div className="divide-y divide-border-soft">
          {(connections.data ?? []).map((c) => (
            <ConnectionRow key={`${c.connection_id}:${c.endpoint}`} view={c} onSaved={() => (connections.refresh(), status.refresh())} />
          ))}
          <Empty poll={connections} empty="没有可配置的连接" />
        </div>
      </Card>

      <Card className="flex min-w-0 flex-col">
        <CardHeader
          title="服务状态"
          hint="已配置凭据不代表连接可用，以检查结果为准"
          aside={
            <Button
              size="sm"
              disabled={refresh.pending}
              onClick={async () => {
                if (await refresh.run()) status.refresh();
              }}
            >
              <RefreshCw className={refresh.pending ? "animate-spin" : undefined} />
              {refresh.pending ? "检查中…" : "立即检查"}
            </Button>
          }
        />
        <ErrorLine error={refresh.error} className="mx-4 mt-3" />
        <ul className="px-4 py-1">
          {(status.data ?? []).map((s) => {
            const [label, tone] = SERVICE_STATE[s.state];
            return (
              <li key={s.service} className="flex h-11 items-center gap-3 border-b border-border-soft last:border-b-0">
                <span className="w-16 flex-none text-xs font-medium text-body">{SERVICE[s.service]}</span>
                <span className="min-w-0 flex-1 truncate text-2xs text-faint">{s.reason ?? "—"}</span>
                <span className="w-24 flex-none text-right text-2xs text-faint">
                  {s.checked_at ? `检查于 ${beijingTime(s.checked_at)}` : s.state === "idle" ? "—" : "尚未检查"}
                </span>
                <Badge tone={tone} className="w-16 flex-none justify-center">
                  {label}
                </Badge>
              </li>
            );
          })}
        </ul>
        <Empty poll={status} empty="没有服务状态" />
      </Card>

      <TerminalSettings />

      <BackupCard poll={backups} />
    </div>
  );
}

function ConnectionRow({ view, onSaved }: { view: ConnectionView; onSaved: () => void }) {
  const [endpoint, setEndpoint] = useState(view.endpoint);
  const [secret, setSecret] = useState("");
  const save = useCommand(api.saveConnection);
  const setCred = useCommand(api.setCredential);
  const clearCred = useCommand(api.clearCredential);
  const [role, field, example] = CONNECTION_HINT[view.connection_id];
  const address = endpoint.trim();
  const canSave = address !== view.endpoint && (address !== "" || view.connection_id === "eltdx") && !save.pending;

  return (
    <div className="px-4 py-3">
      <div className="flex items-center gap-2">
        <span className="text-xs font-semibold">{view.connection_id}</span>
        <span className="text-2xs text-faint">{role}</span>
        {view.connection_id === "gushi" && (
          <Badge tone={view.credential_configured ? "ok" : "warn"} className="ml-auto">
            <KeyRound className="size-3" />
            {view.credential_configured ? "凭据已配置" : "凭据未配置"}
          </Badge>
        )}
      </div>
      <form
        className="mt-2.5 grid grid-cols-[64px_1fr_auto] items-center gap-2"
        onSubmit={async (e) => {
          e.preventDefault();
          if (canSave && await save.run(view.connection_id, address)) onSaved();
        }}
      >
        <label htmlFor={`ep-${view.connection_id}`} className="text-2xs text-faint">
          {field}
        </label>
        <Input
          id={`ep-${view.connection_id}`}
          placeholder={example}
          aria-describedby={view.connection_id === "eltdx" ? "eltdx-address-hint" : undefined}
          value={endpoint}
          onChange={(e) => setEndpoint(e.target.value)}
        />
        <Button type="submit" size="md" disabled={!canSave}>
          {save.pending ? "保存中…" : "保存地址"}
        </Button>
      </form>
      {view.connection_id === "eltdx" && (
        <p id="eltdx-address-hint" className="mt-1.5 text-2xs text-faint">
          清空地址并保存可恢复 SDK 默认主机，重启后生效。
        </p>
      )}
      {view.connection_id === "gushi" && (
        <form
          className="mt-2 grid grid-cols-[64px_1fr_auto_auto] items-center gap-2"
          onSubmit={async (e) => {
            e.preventDefault();
            if (await setCred.run("gushi", secret)) {
              setSecret("");
              onSaved();
            }
          }}
        >
          <label htmlFor="cr-gushi" className="text-2xs text-faint">
            凭据
          </label>
          <Input
            id="cr-gushi"
            type="password"
            autoComplete="off"
            placeholder={view.credential_configured ? "输入新凭据以替换" : "输入凭据"}
            value={secret}
            onChange={(e) => setSecret(e.target.value)}
          />
          <Button type="submit" size="md" disabled={!secret || setCred.pending}>
            {setCred.pending ? "保存中…" : view.credential_configured ? "替换" : "保存"}
          </Button>
          <Button
            type="button"
            variant="ghost"
            size="md"
            disabled={!view.credential_configured || clearCred.pending}
            onClick={async () => {
              if (!window.confirm("清除 gushi 的凭据？重启后该连接不可用。")) return;
              if (await clearCred.run("gushi")) onSaved();
            }}
          >
            清除
          </Button>
        </form>
      )}
      <ErrorLine error={save.error ?? setCred.error ?? clearCred.error} className="mt-2" />
    </div>
  );
}

function BackupCard({ poll }: { poll: ReturnType<typeof usePoll<Awaited<ReturnType<typeof api.backups>>>> }) {
  const create = useCommand(api.createBackup);
  const verify = useCommand(api.verifyBackup);
  const restore = useCommand(api.restoreBackup);
  const [target, setTarget] = useState<{ id: string; dir: string }>();
  const [verified, setVerified] = useState<Record<string, { ok: boolean; at: string }>>({});
  const [restored, setRestored] = useState<Restored>();

  return (
    <Card className="flex min-w-0 flex-col">
      <CardHeader
        title="备份"
        hint="恢复只写入隔离的空目录，不覆盖当前数据"
        aside={
          <div className="flex gap-2">
            <Button size="sm" variant="ghost" onClick={poll.refresh}>刷新列表</Button>
            <Button
              size="sm"
              disabled={create.pending}
              onClick={async () => {
                if (await create.run()) poll.refresh();
              }}
            >
              {create.pending ? "创建中…" : "创建备份"}
            </Button>
          </div>
        }
      />
      <ErrorLine error={create.error ?? verify.error ?? restore.error} className="mx-4 mt-3" />
      <ErrorLine error={poll.error} className="mx-4 mt-3" />
      {restored && (
        <p className="mx-4 mt-3 rounded-md border border-ok/25 bg-ok/8 px-3 py-2 text-2xs text-ok-fg">
          已恢复备份 {shortId(restored.backup_id, "BK-")} 到 <span className="font-mono">{restored.directory}</span>
        </p>
      )}
      <ul className="px-4 py-1">
        {(poll.data?.items ?? []).map((b) => (
          <li key={b.backup_id} className="border-b border-border-soft py-2.5 last:border-b-0">
            <div className="flex items-center gap-3">
              <span className="font-mono text-xs text-body" title={b.backup_id}>
                {shortId(b.backup_id, "BK-")}
              </span>
              <span className="text-2xs text-faint">
                {b.format ?? "清单异常"} · 库 {b.store_id ? shortId(b.store_id) : "未知"}
              </span>
              {verified[b.backup_id] ? (
                <Badge tone={verified[b.backup_id].ok ? "ok" : "warn"}>
                  {verified[b.backup_id].ok ? "校验通过" : "校验失败"} · {beijingTime(verified[b.backup_id].at)}
                </Badge>
              ) : <Badge>未校验</Badge>}
              <div className="ml-auto flex gap-1.5">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={verify.pending}
                  onClick={async () => {
                    const result = await verify.run(b.backup_id);
                    setVerified((s) => ({ ...s, [b.backup_id]: { ok: !!result, at: new Date().toISOString() } }));
                  }}
                >
                  校验
                </Button>
                <Button size="sm" variant="ghost" onClick={() => setTarget({ id: b.backup_id, dir: "" })}>
                  隔离恢复
                </Button>
              </div>
            </div>
            {b.problem && <p className="mt-2 text-2xs text-warn-fg">{b.problem.message}</p>}
            {target?.id === b.backup_id && (
              <form
                className="mt-2 flex gap-2"
                onSubmit={async (e) => {
                  e.preventDefault();
                  const result = await restore.run(b.backup_id, target.dir.trim());
                  if (result) {
                    setRestored(result);
                    setTarget(undefined);
                  }
                }}
              >
                <Input
                  autoFocus
                  placeholder="目标空目录，如 D:\\恢复\\2026-11-24"
                  value={target.dir}
                  onChange={(e) => setTarget({ id: b.backup_id, dir: e.target.value })}
                />
                <Button type="submit" disabled={!target.dir.trim() || restore.pending}>
                  {restore.pending ? "恢复中…" : "恢复"}
                </Button>
                <Button variant="ghost" onClick={() => setTarget(undefined)}>
                  取消
                </Button>
              </form>
            )}
          </li>
        ))}
      </ul>
      <Empty poll={poll} empty="尚无备份" />
    </Card>
  );
}

/** 读取状态：失败时显示后端原因，不把失败显示成空集。 */
function Empty({ poll, empty }: { poll: { data: unknown; error: ApiError | undefined; loading: boolean }; empty: string }) {
  const isEmpty = Array.isArray(poll.data)
    ? poll.data.length === 0
    : poll.data && typeof poll.data === "object" && "items" in poll.data
      ? (poll.data as { items: unknown[] }).items.length === 0
      : poll.data === undefined;
  if (!isEmpty) return null;
  let text: ReactNode = empty;
  if (poll.loading) text = "读取中…";
  else if (poll.error && poll.error.problem.code !== "not_found") text = <span className="text-warn-fg">{poll.error.problem.message}</span>;
  return <p className="px-4 py-6 text-center text-2xs text-faint">{text}</p>;
}

function ErrorLine({ error, className }: { error: ApiError | undefined; className?: string }) {
  if (!error) return null;
  return (
    <p role="alert" className={`rounded-md border border-destructive/35 bg-destructive/12 px-3 py-2 text-2xs text-fail-fg ${className ?? ""}`}>
      {error.problem.code === "commit_unknown" ? "未收到回应，结果未知。再次操作会沿用同一身份。" : error.problem.message}
    </p>
  );
}

