import { useState } from "react";
import { request } from "./api";
import type { Backup, ConnectionView, Restored, ServiceStatus } from "./contract.generated";
import { Action, Facts, List, Resource } from "./shared";
function Connection({ initial }: { initial: ConnectionView }) {
  const [view, set] = useState(initial),
    [endpoint, edit] = useState(view.endpoint),
    [secret, write] = useState(""),
    [attempt, bump] = useState(0),
    ids = { connection_id: view.connection_id };
  return (
    <section>
      <h3>{view.connection_id}</h3>
      <label>
        连接位置
        <input value={endpoint} onChange={(e) => edit(e.target.value)} />
      </label>
      <Action
        disabled={!endpoint.trim()}
        identity={endpoint}
        run={async (k) => set(await request("configure_connection", ids, { endpoint }, {}, k))}
      >
        保存连接位置
      </Action>
      <p>凭据{view.credential_configured ? "已配置" : "未配置"}，不代表已连通。</p>
      <label>
        新凭据
        <input
          type="password"
          disabled={view.connection_id === "eltdx"}
          autoComplete="new-password"
          value={secret}
          onChange={(e) => {
            write(e.target.value);
            bump((v) => v + 1);
          }}
        />
      </label>
      <Action
        disabled={!secret || view.connection_id === "eltdx"}
        identity={String(attempt)}
        run={async (k) => {
          write("");
          set(await request("set_credential", ids, { secret }, {}, k));
        }}
      >
        替换凭据
      </Action>
      <Action
        disabled={!view.credential_configured}
        warn={`清除 ${view.connection_id} 的本机凭据？`}
        run={async (k) => set(await request("clear_credential", ids, undefined, {}, k))}
      >
        清除凭据
      </Action>
    </section>
  );
}
function BackupDetail({ backup }: { backup: Backup }) {
  const [verified, setVerified] = useState(false),
    [directory, edit] = useState(""),
    [result, show] = useState<Restored>();
  const ids = { backup_id: backup.backup_id };
  return (
    <section>
      <Facts value={backup} />
      <Action
        run={async (k) => {
          setVerified(false);
          await request("verify_backup", ids, undefined, {}, k);
          setVerified(true);
        }}
      >
        校验备份
      </Action>
      {verified && <p>备份校验通过</p>}
      <label>
        隔离目标空目录
        <input
          value={directory}
          onChange={(e) => {
            edit(e.target.value);
            show(undefined);
          }}
        />
      </label>
      <Action
        disabled={!verified || !directory.trim()}
        identity={directory}
        warn={`把 ${backup.backup_id} 恢复到空目录 ${directory}？不会覆盖或切换运行现场。`}
        run={async (k) => show(await request("restore_backup", ids, { directory }, {}, k))}
      >
        恢复到隔离目录
      </Action>
      {result && (
        <>
          <p>已恢复隔离副本，运行现场未切换。</p>
          <Facts value={result} />
        </>
      )}
    </section>
  );
}
export function Settings() {
  const [version, refresh] = useState(0),
    [selected, select] = useState<Backup>();
  return (
    <>
      <h1>设置</h1>
      <h2>本机连接</h2>
      <p>位置与凭据保存后需重启才生效。gushi 使用 HTTPS 根地址和令牌，eltdx 使用主机:端口（无凭据），xiadan 使用本机程序绝对路径和账户标识。不要填写交易密码。</p>
      <Resource op="connections">
        {(rows) =>
          rows.length ? rows.map((c) => <Connection key={c.connection_id} initial={c} />) : <p>尚无连接配置</p>
        }
      </Resource>
      <section>
        <h2>新格式备份与恢复</h2>
        <Action
          run={async (k) => {
            select(await request("create_backup", {}, undefined, {}, k));
            refresh((v) => v + 1);
          }}
        >
          创建备份
        </Action>
        <List title="可用备份" op="list_backups" version={version}>
          {(rows) =>
            rows.map((b) => (
              <button key={b.backup_id} onClick={() => select(b)}>
                选择备份 {b.backup_id}
              </button>
            ))
          }
        </List>
        {selected && <BackupDetail key={selected.backup_id} backup={selected} />}
      </section>
    </>
  );
}
export function Status() {
  const [refreshed, set] = useState<ServiceStatus[]>();
  const statuses = (rows: ServiceStatus[]) =>
    rows.length ? (
      rows.map((r) => (
        <section key={r.service}>
          <h2>{r.service}</h2>
          <Facts value={r} />
        </section>
      ))
    ) : (
      <p>尚无服务状态记录</p>
    );
  return (
    <>
      <h1>系统状态</h1>
      <Action run={async (k) => set(await request("refresh_status", {}, undefined, {}, k))}>刷新服务状态</Action>
      {refreshed ? statuses(refreshed) : <Resource op="get_status">{statuses}</Resource>}
    </>
  );
}
