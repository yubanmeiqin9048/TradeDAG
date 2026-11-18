import { useEffect, useState, type FormEvent } from "react";
import { DatabaseBackup, RotateCcw, Save } from "lucide-react";
import { ApiError, api, type AutomationView, type BackupView, type SystemStatus } from "./api";
import { Button } from "./components/ui/button";
import { changed, Freshness, time, useResource } from "./ui-state";

const backupsPath = "/api/settings/backups";
const jsonHeaders = { "Content-Type": "application/json" };
const moduleNames: Record<string, string> = {
  storage: "存储", pools: "选股来源", factors: "因子", market: "行情", market_rules: "市场规则",
  portfolio: "账本", execution_rules: "执行规则", terminal: "交易终端", acceptance: "验收记录",
};

export default function Settings({ status }: { status: ReturnType<typeof useResource<SystemStatus>> }) {
  const settings = useResource<AutomationView>("/api/automation");
  const backups = useResource<BackupView[]>(backupsPath);
  const [draft, setDraft] = useState<{ interval: string; tracking: boolean } | null>(null);
  const [backupId, setBackupId] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState<"save" | "backup" | "restore" | null>(null);
  const [restoreRequested, setRestoreRequested] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [saveFeedback, setSaveFeedback] = useState<{ error: boolean; message: string } | null>(null);
  const current = settings.data;
  const interval = draft?.interval ?? current?.sell_interval_seconds?.toString() ?? "";
  const tracking = draft?.tracking ?? current?.order_tracking ?? false;
  const deploy = status.data?.deployment;
  const selected = backups.data?.find(backup => backup.backup_id === backupId);

  useEffect(() => { void settings.refresh(); void backups.refresh(); }, [settings.refresh, backups.refresh]);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy("save"); setSaveFeedback(null);
    try {
      const saved = await api<AutomationView>("/api/automation/settings", {
        method: "PUT", headers: jsonHeaders, body: JSON.stringify({ sell_interval_seconds: Number(interval), order_tracking: tracking }),
      });
      setDraft({ interval: String(saved.sell_interval_seconds), tracking: saved.order_tracking });
      await settings.refresh();
      changed(); setSaveFeedback({ error: false, message: "运行设置已保存。" });
    } catch (reason) { setSaveFeedback({ error: true, message: reason instanceof Error ? reason.message : "运行设置未保存。" }); }
    finally { setBusy(null); }
  }

  async function createBackup() {
    setBusy("backup"); setNotice(""); setError("");
    try {
      const backup = await api<BackupView>(backupsPath, { method: "POST" });
      setNotice(`备份已创建并通过校验：${backup.backup_id}`);
      await backups.refresh();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "未能创建备份。"); }
    finally { setBusy(null); }
  }

  async function restore() {
    if (!selected || !confirmed) return;
    setBusy("restore"); setRestoreRequested(true); setNotice(""); setError("");
    try {
      const result = await api<{ message: string }>(`${backupsPath}/restore`, {
        method: "POST", headers: jsonHeaders, signal: AbortSignal.timeout(600_000), body: JSON.stringify({ backup_id: selected.backup_id, confirmed: true }),
      });
      setNotice(result.message);
    } catch (reason) {
      if (reason instanceof ApiError) {
        setError(reason.message);
        if (reason.status === 422) {
          setRestoreRequested(false); setBackupId(""); setConfirmed(false);
          await backups.refresh();
        }
      } else setError("恢复结果无法确认。请检查本机运行状态，确认维护结束前不要再次恢复。");
    }
    finally { setBusy(null); changed(); }
  }

  return <>
    <header className="page-header"><h1>设置</h1></header>
    <section className="section" aria-labelledby="run-settings"><h2 id="run-settings">运行设置</h2>
      {settings.error && <div className="error-banner"><p role="alert">{settings.error}</p><Button variant="outline" onClick={() => void settings.refresh()}>重试读取设置</Button></div>}
      {!current && !settings.error && <div className="loading" aria-label="正在读取运行设置" aria-busy="true"><div /><div /><div /></div>}
      {current && <form onSubmit={save}><fieldset className="automation-settings settings-form" disabled={!!settings.error || !!busy || restoreRequested}>
        <label>卖出检查间隔（秒）<input name="sellInterval" type="number" required min="1" max="86400" value={interval} onChange={event => setDraft({ interval: event.target.value, tracking })} /></label>
        <label><input name="trackOrders" type="checkbox" checked={tracking} onChange={event => setDraft({ interval, tracking: event.target.checked })} />独立跟踪已有委托</label>
        <Button type="submit" variant="outline"><Save size={16} aria-hidden="true" />{busy === "save" ? "保存中…" : "保存运行设置"}</Button>
      </fieldset></form>}
      {saveFeedback && <p role={saveFeedback.error ? "alert" : "status"} className={saveFeedback.error ? "error-banner" : "section-description"}>{saveFeedback.message}</p>}
    </section>
    <section className="section" aria-labelledby="backups"><div className="section-heading"><h2 id="backups">备份与恢复</h2>
      <Button variant="outline" disabled={!!busy || restoreRequested || !backups.data || !!backups.error} onClick={() => void createBackup()}><DatabaseBackup size={16} aria-hidden="true" />{busy === "backup" ? "正在创建并校验…" : "创建备份"}</Button>
    </div>
      {backups.error && <div className="error-banner"><p role="alert">{backups.error}</p><Button variant="outline" onClick={() => void backups.refresh()}>重试备份列表</Button></div>}
      {!backups.data && !backups.error && <div className="loading" aria-busy="true" aria-label="正在读取备份"><div /><div /><div /></div>}
      {backups.data?.length === 0 && <p className="section-description">还没有通过校验的本机备份。</p>}
      {!!backups.data?.length && <fieldset className="backup-options" disabled={!!busy || restoreRequested || !!backups.error}>
        <legend>已校验的本机备份 <small>（北京时间）</small></legend>
        <div className="row-list">{backups.data.map(backup => <label className="backup-row" key={backup.backup_id}>
          <input type="radio" name="backup" checked={backupId === backup.backup_id} onChange={() => { setBackupId(backup.backup_id); setConfirmed(false); }} />
          <span><strong>{time(backup.created_at)}</strong><small className="path-value">{backup.backup_id}</small></span><span>数据库 v{backup.database_version}</span>
        </label>)}</div>
      </fieldset>}
      {selected && !restoreRequested && <div className="task-detail restore-confirmation">
        <h3>恢复 {time(selected.created_at)} 的备份</h3>
        <p>系统会停止交易工作，等待在途收尾并保存证据，再替换本机配置和数据库。恢复后须退出并重新启动程序，核对未决委托；自动买卖保持关闭。</p>
        <label><input type="checkbox" checked={confirmed} disabled={!!busy || !!backups.error} onChange={event => setConfirmed(event.target.checked)} />我确认恢复所选备份</label>
        <div className="form-actions"><Button disabled={!confirmed || !!busy || !!backups.error} onClick={() => void restore()}><RotateCcw size={16} aria-hidden="true" />确认恢复备份</Button><Button variant="outline" onClick={() => { setBackupId(""); setConfirmed(false); }}>取消</Button></div>
      </div>}
      {busy === "restore" && <p role="status" className="section-description">正在停止交易工作并恢复备份，请等待结果。</p>}
      {notice && <p role="status" className="section-description path-value">{notice}</p>}
      {error && <p role="alert" className="error-banner">{error}</p>}
      {restoreRequested && !busy && <p className="section-description">维护完成后，退出当前程序并重新启动；再次启用自动买卖前须重新确认。</p>}
    </section>
    <section className="section" aria-labelledby="deployment"><h2 id="deployment">已生效的部署配置</h2>
      <p className="section-description">部署配置在本机配置文件中维护，修改后重启生效。</p>
      <Freshness lastSuccess={status.lastSuccess} error={status.error} />
      {status.error && <div className="error-banner"><p role="alert">{status.error}</p><Button variant="outline" onClick={() => void status.refresh()}>重试读取部署配置</Button></div>}
      {!deploy && !status.error && <div className="loading" aria-busy="true" aria-label="正在读取部署配置"><div /><div /><div /></div>}
      {deploy && <dl className="deployment-list">
        <div><dt>监听地址</dt><dd>{deploy.host}:{deploy.port}</dd></div>
        <div><dt>数据目录</dt><dd className="path-value">{deploy.data_dir}</dd></div>
        <div><dt>数据库版本</dt><dd>{deploy.schema_revision}</dd></div>
        <div><dt>核心进程数</dt><dd>{deploy.workers}</dd></div>
        {deploy.mode && <div><dt>运行模式</dt><dd>{deploy.mode === "simulation" ? "模拟" : "生产"}</dd></div>}
        {deploy.operation_timeout_seconds !== undefined && <div><dt>操作超时</dt><dd>{deploy.operation_timeout_seconds} 秒</dd></div>}
        <div><dt>来源凭据</dt><dd>{deploy.source_credentials_configured ? "已配置" : "未配置"}</dd></div>
        {deploy.account_configured !== undefined && <div><dt>终端账户</dt><dd>{deploy.account_configured ? "已配置" : "未配置"}</dd></div>}
      </dl>}
      {deploy?.implementations && <details><summary>查看模块实现</summary><dl className="deployment-list">{Object.entries(deploy.implementations).map(([module, implementation]) => <div key={module}><dt>{moduleNames[module] ?? module}</dt><dd>{implementation}</dd></div>)}</dl></details>}
    </section>
  </>;
}
