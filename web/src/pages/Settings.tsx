import { useEffect, useState, type FormEvent } from "react";

import {
  ApiError,
  api,
  jsonHeaders,
  type AutomationView,
  type BackupView,
  type LocalSettingsView,
  type SystemStatus,
} from "../api";
import { useResource } from "../data";
import { time } from "../format";
import { ErrorBanner, Field, Icon, Loading, Notice, PageHeader, StatusMark } from "../ui";

const backupsPath = "/api/settings/backups";
const moduleNames: Record<string, string> = {
  storage: "存储",
  pools: "选股来源",
  factors: "因子",
  market: "行情",
  market_rules: "市场规则",
  portfolio: "账本",
  execution_rules: "执行规则",
  terminal: "交易终端",
  acceptance: "验收记录",
};

interface LocalDraft {
  apiKey: string;
  sourceTimeout: string;
  marketHost: string;
  marketPort: string;
  terminalConfigured: boolean;
  terminalAccount: string;
  terminalPath: string;
  terminalTimeout: string;
  factorsDirectory: string;
  mode: "production" | "simulation";
  operationTimeout: string;
  port: string;
}

function toLocalDraft(view: LocalSettingsView): LocalDraft {
  return {
    apiKey: "",
    sourceTimeout: String(view.source.timeout_seconds),
    marketHost: view.market.host ?? "",
    marketPort: view.market.port === null ? "" : String(view.market.port),
    terminalConfigured: view.terminal.configured,
    terminalAccount: "",
    terminalPath: view.terminal.path ?? "",
    terminalTimeout: String(view.terminal.timeout_seconds),
    factorsDirectory: view.factors.directory ?? "",
    mode: view.program.mode,
    operationTimeout: String(view.program.operation_timeout_seconds),
    port: String(view.program.port),
  };
}

function localPayload(draft: LocalDraft, apiKey: string | null) {
  const marketPort = draft.marketPort.trim();
  return {
    source: { api_key: apiKey, timeout_seconds: Number(draft.sourceTimeout) },
    market: { host: draft.marketHost.trim(), port: marketPort ? Number(marketPort) : null },
    terminal: {
      configured: draft.terminalConfigured,
      account_id: draft.terminalAccount.trim() ? draft.terminalAccount.trim() : null,
      path: draft.terminalPath.trim(),
      timeout_seconds: Number(draft.terminalTimeout),
    },
    factors: { directory: draft.factorsDirectory.trim() },
    program: {
      mode: draft.mode,
      operation_timeout_seconds: Number(draft.operationTimeout),
      port: Number(draft.port),
    },
  };
}

export default function Settings() {
  const status = useResource<SystemStatus>("/api/status", { intervalMs: 30000 });
  const settings = useResource<AutomationView>("/api/automation", { intervalMs: 30000 });
  const local = useResource<LocalSettingsView>("/api/settings/local", { intervalMs: 30000 });
  const backups = useResource<BackupView[]>(backupsPath, { intervalMs: 60000 });
  const [draft, setDraft] = useState<{ interval: string; tracking: boolean } | null>(null);
  const [backupId, setBackupId] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState<"save" | "backup" | "restore" | null>(null);
  const [restoreRequested, setRestoreRequested] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [saveFeedback, setSaveFeedback] = useState<{ error: boolean; message: string } | null>(null);
  const [localDraft, setLocalDraft] = useState<LocalDraft | null>(null);
  const [localBusy, setLocalBusy] = useState(false);
  const [localFeedback, setLocalFeedback] = useState<{ error: boolean; message: string } | null>(null);

  useEffect(() => {
    if (local.data && localDraft === null) setLocalDraft(toLocalDraft(local.data));
  }, [local.data, localDraft]);

  const current = settings.data;
  const interval = draft?.interval ?? current?.sell_interval_seconds?.toString() ?? "";
  const tracking = draft?.tracking ?? current?.order_tracking ?? false;
  const deploy = status.data?.deployment;
  const selectedBackup = backups.data?.find((item) => item.backup_id === backupId);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy("save");
    setSaveFeedback(null);
    try {
      const saved = await api<AutomationView>("/api/automation/settings", {
        method: "PUT",
        headers: jsonHeaders,
        body: JSON.stringify({ sell_interval_seconds: Number(interval), order_tracking: tracking }),
      });
      setDraft({ interval: String(saved.sell_interval_seconds), tracking: saved.order_tracking });
      await settings.refresh();
      setSaveFeedback({ error: false, message: "运行设置已保存。" });
    } catch (reason) {
      setSaveFeedback({ error: true, message: reason instanceof Error ? reason.message : "运行设置未保存。" });
    } finally {
      setBusy(null);
    }
  }

  async function saveLocalValues(apiKey: string | null, base = localDraft) {
    if (!base) return;
    setLocalBusy(true);
    setLocalFeedback(null);
    try {
      const saved = await api<LocalSettingsView>("/api/settings/local", {
        method: "PUT",
        headers: jsonHeaders,
        body: JSON.stringify(localPayload(base, apiKey)),
      });
      setLocalDraft(toLocalDraft(saved));
      setLocalFeedback({ error: false, message: saved.message });
      await local.refresh();
    } catch (reason) {
      setLocalFeedback({ error: true, message: reason instanceof Error ? reason.message : "本机配置未保存。" });
    } finally {
      setLocalBusy(false);
    }
  }

  async function saveLocal(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!localDraft || !local.data) return;
    const runtimeChanged =
      localDraft.port !== String(local.data.program.port) || localDraft.mode !== local.data.program.mode;
    if (
      runtimeChanged &&
      !window.confirm("修改运行模式或监听端口后，须重启程序，并可能改用新的访问地址。继续保存？")
    ) {
      return;
    }
    await saveLocalValues(localDraft.apiKey.trim() ? localDraft.apiKey.trim() : null);
  }

  async function clearSource() {
    if (!local.data) return;
    if (!window.confirm("清除已保存的 gushi.in API Key？保存后须重启程序生效。")) return;
    await saveLocalValues("", toLocalDraft(local.data));
  }

  async function createBackup() {
    setBusy("backup");
    setNotice("");
    setError("");
    try {
      const backup = await api<BackupView>(backupsPath, { method: "POST" });
      setNotice(`备份已创建并通过校验：${backup.backup_id}`);
      await backups.refresh();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "未能创建备份。");
    } finally {
      setBusy(null);
    }
  }

  async function restore() {
    if (!selectedBackup || !confirmed) return;
    setBusy("restore");
    setRestoreRequested(true);
    setNotice("");
    setError("");
    try {
      const result = await api<{ message: string }>(`${backupsPath}/restore`, {
        method: "POST",
        headers: jsonHeaders,
        signal: AbortSignal.timeout(600_000),
        body: JSON.stringify({ backup_id: selectedBackup.backup_id, confirmed: true }),
      });
      setNotice(result.message);
    } catch (reason) {
      if (reason instanceof ApiError) {
        setError(reason.message);
        if (reason.status === 422) {
          setRestoreRequested(false);
          setBackupId("");
          setConfirmed(false);
          await backups.refresh();
        }
      } else {
        setError("恢复结果无法确认。请检查本机运行状态，确认维护结束前不要再次恢复。");
      }
    } finally {
      setBusy(null);
    }
  }

  return (
    <>
      <PageHeader
        title="设置"
        meta="本机配置、运行设置、备份与恢复在本页操作；本机配置保存后须重启"
        actions={
          <button className="btn" onClick={() => void Promise.all([settings.refresh(), local.refresh(), backups.refresh(), status.refresh()])} type="button">
            <Icon name="refresh" size={14} />
            刷新
          </button>
        }
      />

      <section className="sheet mb-3">
        <div className="sheet-heading">
          <h2>本机配置</h2>
          <span>config.toml</span>
        </div>
        {local.error ? (
          <div className="px-4 py-2">
            <ErrorBanner message={local.error} onRetry={() => void local.refresh()} />
          </div>
        ) : null}
        {!local.data && !local.error ? <Loading label="正在读取本机配置" /> : null}
        {local.data && !localDraft && !local.error ? <Loading label="正在准备本机配置表单" /> : null}
        {local.data && localDraft ? (
          <form className="px-4 py-3" onSubmit={saveLocal}>
            <div className="grid gap-5 lg:grid-cols-2">
              <div className="min-w-0">
                <h3 className="text-[12px] font-semibold">选股来源 · gushi.in</h3>
                <p className="mt-1 max-w-[60ch] text-[10px] text-muted">
                  API Key 只写入本机 [pools].token，页面不会返回已保存值；清除后同样须重启。
                </p>
                <div className="mt-2 grid gap-3 sm:grid-cols-2">
                  <Field hint="留空保留已保存值" label="新的 API Key">
                    <input
                      autoComplete="off"
                      className="input mono"
                      disabled={!local.data.available || localBusy}
                      maxLength={512}
                      onChange={(event) => setLocalDraft({ ...localDraft, apiKey: event.target.value })}
                      placeholder={local.data.source.configured ? "已配置，留空保留" : "输入 gushi.in API Key"}
                      spellCheck={false}
                      type="password"
                      value={localDraft.apiKey}
                    />
                  </Field>
                  <Field hint="1 至 3600 秒" label="来源超时（秒）">
                    <input
                      className="input mono"
                      disabled={!local.data.available || localBusy}
                      max={3600}
                      min={1}
                      onChange={(event) => setLocalDraft({ ...localDraft, sourceTimeout: event.target.value })}
                      required
                      type="number"
                      value={localDraft.sourceTimeout}
                    />
                  </Field>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-[10px]">
                  <StatusMark
                    label={local.data.source.configured ? "文件已配置" : "文件未配置"}
                    status={local.data.source.configured ? "passed" : "waiting"}
                  />
                  {local.data.source.configured ? (
                    <button className="btn btn--quiet text-red" disabled={localBusy} onClick={() => void clearSource()} type="button">
                      清除 API Key
                    </button>
                  ) : null}
                </div>
              </div>

              <div className="min-w-0">
                <h3 className="text-[12px] font-semibold">行情连接</h3>
                <p className="mt-1 max-w-[60ch] text-[10px] text-muted">
                  主机和端口同时留空时使用 eltdx 内置服务器列表；填写时两者都必填。
                </p>
                <div className="mt-2 grid gap-3 sm:grid-cols-2">
                  <Field hint="留空使用默认列表" label="行情主机">
                    <input
                      className="input mono"
                      disabled={!local.data.available || localBusy}
                      maxLength={255}
                      onChange={(event) => setLocalDraft({ ...localDraft, marketHost: event.target.value })}
                      placeholder="留空使用默认列表"
                      value={localDraft.marketHost}
                    />
                  </Field>
                  <Field hint="1 至 65535" label="行情端口">
                    <input
                      className="input mono"
                      disabled={!local.data.available || localBusy}
                      max={65535}
                      min={1}
                      onChange={(event) => setLocalDraft({ ...localDraft, marketPort: event.target.value })}
                      placeholder="留空"
                      type="number"
                      value={localDraft.marketPort}
                    />
                  </Field>
                </div>
              </div>

              <div className="min-w-0">
                <h3 className="text-[12px] font-semibold">交易终端 · xiadan</h3>
                <p className="mt-1 max-w-[60ch] text-[10px] text-muted">
                  启用时必须填写账户和 xiadan.exe 绝对路径；账户留空保留已保存值。关闭后保存会清除账户与路径。
                </p>
                <div className="mt-2 grid gap-3 sm:grid-cols-2">
                  <label className="flex h-[34px] items-center gap-2 self-end text-[12px]">
                    <input
                      checked={localDraft.terminalConfigured}
                      disabled={!local.data.available || localBusy}
                      onChange={(event) => setLocalDraft({ ...localDraft, terminalConfigured: event.target.checked })}
                      type="checkbox"
                    />
                    启用交易终端
                  </label>
                  <Field hint={local.data.terminal.account_configured ? "已配置，留空保留" : "启用时必填"} label="终端账户">
                    <input
                      autoComplete="off"
                      className="input mono"
                      disabled={!local.data.available || localBusy || !localDraft.terminalConfigured}
                      maxLength={128}
                      onChange={(event) => setLocalDraft({ ...localDraft, terminalAccount: event.target.value })}
                      placeholder={local.data.terminal.account_configured ? "已配置，留空保留" : "输入终端账户"}
                      spellCheck={false}
                      type="password"
                      value={localDraft.terminalAccount}
                    />
                  </Field>
                  <Field hint="启用时必填，绝对路径" label="终端路径">
                    <input
                      className="input mono"
                      disabled={!local.data.available || localBusy || !localDraft.terminalConfigured}
                      maxLength={4096}
                      onChange={(event) => setLocalDraft({ ...localDraft, terminalPath: event.target.value })}
                      placeholder="C:\\交易终端\\xiadan.exe"
                      value={localDraft.terminalPath}
                    />
                  </Field>
                  <Field hint="1 至 3600 秒" label="终端超时（秒）">
                    <input
                      className="input mono"
                      disabled={!local.data.available || localBusy || !localDraft.terminalConfigured}
                      max={3600}
                      min={1}
                      onChange={(event) => setLocalDraft({ ...localDraft, terminalTimeout: event.target.value })}
                      required
                      type="number"
                      value={localDraft.terminalTimeout}
                    />
                  </Field>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-[10px]">
                  <StatusMark
                    label={local.data.terminal.configured ? "文件已启用" : "文件未启用"}
                    status={local.data.terminal.configured ? "passed" : "waiting"}
                  />
                  <span className="text-muted">
                    {local.data.terminal.account_configured ? "账户已配置" : "账户未配置"}
                  </span>
                </div>
              </div>

              <div className="min-w-0">
                <h3 className="text-[12px] font-semibold">因子目录与运行进程</h3>
                <p className="mt-1 max-w-[60ch] text-[10px] text-muted">
                  因子目录留空表示不加载额外本地文件。运行模式、端口和超时保存后须重启，端口变化会改变访问地址。
                </p>
                <div className="mt-2 grid gap-3 sm:grid-cols-2">
                  <Field hint="可选，绝对路径" label="本地因子目录">
                    <input
                      className="input mono"
                      disabled={!local.data.available || localBusy}
                      maxLength={4096}
                      onChange={(event) => setLocalDraft({ ...localDraft, factorsDirectory: event.target.value })}
                      placeholder="留空不加载"
                      value={localDraft.factorsDirectory}
                    />
                  </Field>
                  <Field hint="生产或模拟" label="运行模式">
                    <select
                      className="input"
                      disabled={!local.data.available || localBusy}
                      onChange={(event) =>
                        setLocalDraft({ ...localDraft, mode: event.target.value as LocalDraft["mode"] })
                      }
                      value={localDraft.mode}
                    >
                      <option value="production">生产</option>
                      <option value="simulation">模拟</option>
                    </select>
                  </Field>
                  <Field hint="1 至 3600 秒" label="操作超时（秒）">
                    <input
                      className="input mono"
                      disabled={!local.data.available || localBusy}
                      max={3600}
                      min={1}
                      onChange={(event) => setLocalDraft({ ...localDraft, operationTimeout: event.target.value })}
                      required
                      type="number"
                      value={localDraft.operationTimeout}
                    />
                  </Field>
                  <Field hint="1024 至 65535；重启后生效" label="监听端口">
                    <input
                      className="input mono"
                      disabled={!local.data.available || localBusy}
                      max={65535}
                      min={1024}
                      onChange={(event) => setLocalDraft({ ...localDraft, port: event.target.value })}
                      required
                      type="number"
                      value={localDraft.port}
                    />
                  </Field>
                </div>
              </div>
            </div>

            <div className="mt-4 flex flex-wrap items-center gap-2 border-t border-rule pt-3">
              <button
                className="btn btn--primary"
                disabled={!local.data.available || localBusy}
                type="submit"
              >
                {localBusy ? "保存中…" : "保存本机配置"}
              </button>
              <span className="text-[10px] text-muted">
                {local.data.message} 当前进程仍使用启动时配置。
              </span>
            </div>
            {localFeedback ? (
              <p
                className={`mt-2 text-[10px] ${localFeedback.error ? "text-red" : "text-green"}`}
                role={localFeedback.error ? "alert" : "status"}
              >
                {localFeedback.message}
              </p>
            ) : null}
            {local.data.restart_required ? (
              <div className="mt-2">
                <Notice tone="warn" title="等待重启">
                  本机配置文件已更新，当前进程仍使用启动时的连接、端点与凭据。退出并重新启动程序后再执行依赖这些配置的操作。
                </Notice>
              </div>
            ) : null}
            {!local.data.available ? (
              <div className="mt-2">
                <Notice tone="warn">当前运行未提供本机设置存储，不能从页面修改本机配置。</Notice>
              </div>
            ) : null}
          </form>
        ) : null}
      </section>

      <div className="grid gap-3 xl:grid-cols-2">
        <section className="sheet">
          <div className="sheet-heading">
            <h2>运行设置</h2>
          </div>
          {settings.error ? <ErrorBanner message={settings.error} onRetry={() => void settings.refresh()} /> : null}
          {!current && !settings.error ? <Loading label="正在读取运行设置" /> : null}
          {current ? (
            <form className="px-4 py-3" onSubmit={save}>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field hint="1 至 86400 秒" label="自动卖出检查间隔（秒）">
                  <input
                    className="input mono"
                    max={86400}
                    min={1}
                    onChange={(event) => setDraft({ interval: event.target.value, tracking })}
                    required
                    type="number"
                    value={interval}
                  />
                </Field>
                <Field hint="独立于自动买入与自动卖出" label="跟踪已有委托">
                  <label className="flex h-[34px] items-center gap-2 text-[12px]">
                    <input checked={tracking} onChange={(event) => setDraft({ interval, tracking: event.target.checked })} type="checkbox" />
                    独立跟踪
                  </label>
                </Field>
              </div>
              <div className="mt-3 flex items-center gap-2">
                <button className="btn btn--primary" disabled={busy !== null || restoreRequested} type="submit">
                  {busy === "save" ? "保存中…" : "保存运行设置"}
                </button>
                <span className="text-[10px] text-muted">关闭跟踪不会改变自动授权；保存后影响后续检查。</span>
              </div>
              {saveFeedback ? (
                <p className={`mt-2 text-[10px] ${saveFeedback.error ? "text-red" : "text-green"}`} role={saveFeedback.error ? "alert" : "status"}>
                  {saveFeedback.message}
                </p>
              ) : null}
            </form>
          ) : null}
        </section>

        <section className="sheet">
          <div className="sheet-heading">
            <h2>备份与恢复</h2>
            <button className="btn btn--quiet" disabled={busy !== null || restoreRequested || !backups.data} onClick={() => void createBackup()} type="button">
              <Icon name="backup" size={13} />
              {busy === "backup" ? "正在创建…" : "创建备份"}
            </button>
          </div>
          {backups.error ? <ErrorBanner message={backups.error} onRetry={() => void backups.refresh()} /> : null}
          {!backups.data && !backups.error ? <Loading label="正在读取备份列表" /> : null}
          {backups.data && backups.data.length === 0 ? (
            <div className="px-4 py-4 text-[11px] text-muted">还没有通过校验的本机备份。</div>
          ) : null}
          {backups.data && backups.data.length > 0 ? (
            <div className="divide-y divide-hair">
              {backups.data.map((backup) => (
                <label className="flex cursor-pointer items-start gap-3 px-4 py-2.5" key={backup.backup_id}>
                  <input
                    checked={backupId === backup.backup_id}
                    className="mt-1"
                    disabled={busy !== null || restoreRequested}
                    name="backup"
                    onChange={() => {
                      setBackupId(backup.backup_id);
                      setConfirmed(false);
                    }}
                    type="radio"
                  />
                  <span className="min-w-0 flex-1">
                    <span className="block text-[11px] font-medium">{time(backup.created_at)}</span>
                    <span className="mono block break-all text-[9px] text-muted">{backup.backup_id}</span>
                    <span className="mt-0.5 block text-[9px] text-muted">数据库 v{backup.database_version}</span>
                  </span>
                </label>
              ))}
            </div>
          ) : null}
          {selectedBackup && !restoreRequested ? (
            <div className="border-t border-rule bg-[#fdf7e9] px-4 py-3">
              <div className="text-[11px] font-medium">恢复 {time(selectedBackup.created_at)} 的备份</div>
              <p className="mt-1 text-[10px] text-muted">
                系统会停止交易工作、等待在途收尾并保存证据，再替换本机配置和数据库。恢复后须退出并重新启动程序，核对未决委托；自动买卖保持关闭。
              </p>
              <label className="mt-2 flex items-center gap-2 text-[10px]">
                <input checked={confirmed} disabled={busy !== null} onChange={(event) => setConfirmed(event.target.checked)} type="checkbox" />我确认恢复所选备份
              </label>
              <div className="mt-2 flex gap-2">
                <button className="btn btn--danger" disabled={!confirmed || busy !== null} onClick={() => void restore()} type="button">
                  <Icon name="restore" size={13} />
                  {busy === "restore" ? "正在恢复…" : "确认恢复"}
                </button>
                <button className="btn" onClick={() => { setBackupId(""); setConfirmed(false); }} type="button">
                  取消
                </button>
              </div>
            </div>
          ) : null}
          {busy === "restore" ? <div className="px-4 py-2 text-[10px] text-muted">正在停止交易工作并恢复备份，请等待结果。</div> : null}
          {notice ? <div className="px-4 py-2"><Notice title="维护结果">{notice}</Notice></div> : null}
          {error ? <div className="px-4 py-2"><ErrorBanner message={error} /></div> : null}
          {restoreRequested && busy === null && !notice ? <div className="px-4 py-2 text-[10px] text-muted">维护完成后，退出当前程序并重新启动。</div> : null}
        </section>
      </div>

      <section className="sheet mt-3">
        <div className="sheet-heading">
          <h2>已生效的部署配置</h2>
          <span>{deploy ? `${deploy.host}:${deploy.port}` : "读取中"}</span>
        </div>
        {status.error ? <ErrorBanner message={status.error} onRetry={() => void status.refresh()} /> : null}
        {!deploy && !status.error ? <Loading label="正在读取部署配置" /> : null}
        {deploy ? (
          <>
            <dl className="grid grid-cols-[140px_minmax(0,1fr)] gap-x-4 gap-y-2 px-4 py-3 text-[11px]">
              <dt className="text-muted">监听地址</dt>
              <dd className="mono">{deploy.host}:{deploy.port}</dd>
              <dt className="text-muted">数据目录</dt>
              <dd className="mono break-all">{deploy.data_dir}</dd>
              <dt className="text-muted">数据库版本</dt>
              <dd className="mono">{deploy.schema_revision}</dd>
              <dt className="text-muted">核心进程数</dt>
              <dd className="mono">{deploy.workers}</dd>
              <dt className="text-muted">运行模式</dt>
              <dd>{deploy.mode === "simulation" ? "模拟" : "生产"}</dd>
              {deploy.operation_timeout_seconds !== undefined ? (
                <>
                  <dt className="text-muted">操作超时</dt>
                  <dd className="mono">{deploy.operation_timeout_seconds} 秒</dd>
                </>
              ) : null}
              <dt className="text-muted">来源凭据</dt>
              <dd>{deploy.source_credentials_configured ? <StatusMark status="passed" label="已配置" /> : <StatusMark status="waiting" label="未配置" />}</dd>
              {deploy.account_configured !== undefined ? (
                <>
                  <dt className="text-muted">终端账户</dt>
                  <dd>{deploy.account_configured ? <StatusMark status="passed" label="已配置" /> : <StatusMark status="waiting" label="未配置" />}</dd>
                </>
              ) : null}
            </dl>
            {deploy.implementations ? (
              <details className="border-t border-rule px-4 py-2">
                <summary className="cursor-pointer text-[10px] text-muted">查看模块实现</summary>
                <dl className="mt-2 grid grid-cols-[140px_minmax(0,1fr)] gap-x-4 gap-y-1 text-[10px]">
                  {Object.entries(deploy.implementations).map(([module, implementation]) => (
                    <div className="contents" key={module}>
                      <dt className="text-muted">{moduleNames[module] ?? module}</dt>
                      <dd className="mono">{implementation}</dd>
                    </div>
                  ))}
                </dl>
              </details>
            ) : null}
            <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
              连接凭据仅保存在受权限保护的本机配置中，不回传页面；部署配置变更须重启。
            </div>
          </>
        ) : null}
      </section>
    </>
  );
}
