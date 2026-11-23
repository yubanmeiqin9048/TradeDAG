import { useState } from "react";
import { api } from "../../api/client";
import type { Backup, Page, Restored } from "../../api/types";
import { useAsync, useCommand } from "../../lib/useAsync";
import { shortId } from "../../lib/format";
import {
  Button,
  Checkbox,
  Dialog,
  EmptyState,
  ErrorState,
  Field,
  IconButton,
  Notice,
  Panel,
  TableSkeleton,
  TableWrap,
  TextInput,
  useToast,
} from "../../components/ui";
import { countBadgeClass, formStackClass, panelActionsClass, tableClass } from "../../lib/styles";

export function BackupsPanel() {
  const toast = useToast();
  const backups = useAsync<Page<Backup>>(() => api.admin.backups({ limit: 50 }), []);
  const create = useCommand();
  const verify = useCommand();
  const restore = useCommand();
  const [verifying, setVerifying] = useState<string | null>(null);
  const [restoring, setRestoring] = useState<Backup | null>(null);
  const [directory, setDirectory] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [restored, setRestored] = useState<Restored | null>(null);

  const createBackup = async () => {
    const result = await create.run(() => api.admin.createBackup());
    if (result.ok) {
      backups.reload();
      toast.push({
        tone: "success",
        title: "备份已创建",
        description: `备份 ${shortId(result.value.backup_id, 12)}`,
      });
    }
  };

  const verifyBackup = async (backup: Backup) => {
    setVerifying(backup.backup_id);
    const result = await verify.run(() => api.admin.verifyBackup(backup.backup_id));
    setVerifying(null);
    if (result.ok) {
      backups.reload();
      toast.push({
        tone: "success",
        title: "备份校验通过",
        description: `备份 ${shortId(backup.backup_id, 12)}`,
      });
    }
  };

  const openRestore = (backup: Backup) => {
    setRestoring(backup);
    setDirectory("");
    setConfirmed(false);
    setRestored(null);
    restore.clear();
  };

  const closeRestore = () => {
    if (restore.pending) return;
    setRestoring(null);
    setRestored(null);
  };

  const runRestore = async () => {
    if (!restoring || !directory.trim() || !confirmed) return;
    const result = await restore.run(() =>
      api.admin.restoreBackup(restoring.backup_id, directory.trim()),
    );
    if (result.ok) {
      setRestored(result.value);
      backups.reload();
      toast.push({
        tone: "success",
        title: "已恢复为隔离副本",
        description: "当前运行现场未切换；请人工核对副本后再决定后续操作。",
      });
    }
  };

  const loadError = create.error ?? verify.error;

  return (
    <div>
      <div className="mb-3.5 flex items-start justify-between gap-4">
        <div>
          <h2 className="text-[16px] font-semibold tracking-[-0.01em]">备份与恢复</h2>
          <p className="mt-1 max-w-[84ch] text-[11.5px] text-muted">
            备份引用原配对库；恢复只创建隔离副本，不覆盖当前运行现场。
          </p>
        </div>
        <div className={panelActionsClass}>
          <IconButton
            icon="refresh"
            label="刷新备份列表"
            onClick={backups.reload}
            disabled={backups.refreshing}
          />
          <Button
            variant="primary"
            icon="backup"
            onClick={createBackup}
            loading={create.pending}
            disabled={create.pending}
          >
            创建备份
          </Button>
        </div>
      </div>

      <Notice tone="neutral" title="恢复不是切换现场" icon="shield">
        恢复目标必须是新的空目录；不会替换当前数据目录，也不会自动重启服务。恢复后请先核对副本中的事实。
      </Notice>

      {loadError ? (
        <div className="mb-3 flex flex-col gap-2">
          <ErrorState error={loadError}>
            <Button size="sm" onClick={() => (create.error ? create.clear() : verify.clear())}>
              关闭
            </Button>
          </ErrorState>
        </div>
      ) : null}

      <Panel
        title="备份列表"
        subtitle="格式 trading.workbench.backup/1；只保存引用，不暴露任意源文件文本。"
        actions={<span className={countBadgeClass}>{backups.data?.total ?? 0}</span>}
        flush
      >
        {backups.status === "loading" && !backups.data ? (
          <TableSkeleton rows={3} columns={4} />
        ) : backups.error && !backups.data ? (
          <div className="p-3">
            <ErrorState error={backups.error} onRetry={backups.reload} />
          </div>
        ) : !backups.data || backups.data.items.length === 0 ? (
          <EmptyState
            icon="backup"
            title="还没有备份"
            description="创建一份备份以保存当前配对库的引用；备份不会被恢复流程自动切换。"
            action={
              <Button variant="primary" icon="backup" onClick={createBackup} loading={create.pending}>
                创建备份
              </Button>
            }
          />
        ) : (
          <>
            <TableWrap>
              <table className={tableClass}>
                <thead>
                  <tr>
                    <th>备份</th>
                    <th>库</th>
                    <th>格式</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {backups.data.items.map((backup) => (
                    <tr key={backup.backup_id}>
                      <td>
                        <code title={backup.backup_id} className="font-code">
                          {shortId(backup.backup_id, 14)}
                        </code>
                      </td>
                      <td>
                        <code title={backup.store_id} className="font-code">
                          {shortId(backup.store_id, 14)}
                        </code>
                      </td>
                      <td className="text-meta text-muted">{backup.format}</td>
                      <td className="flex items-center justify-end gap-1 whitespace-nowrap">
                        <Button
                          size="sm"
                          onClick={() => verifyBackup(backup)}
                          loading={verifying === backup.backup_id && verify.pending}
                          disabled={verifying === backup.backup_id && verify.pending}
                        >
                          验证
                        </Button>
                        <Button size="sm" icon="upload" onClick={() => openRestore(backup)}>
                          恢复副本
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
            <PaginationHint total={backups.data.total} shown={backups.data.items.length} />
          </>
        )}
      </Panel>

      <Dialog
        open={restoring !== null}
        onClose={closeRestore}
        title={restored ? "隔离副本已恢复" : "恢复备份为隔离副本"}
        description={
          restoring
            ? `源备份 ${restoring.backup_id}；恢复不会切换当前运行目录。`
            : undefined
        }
        width={580}
        dismissible={!restore.pending}
        footer={
          restored ? (
            <Button variant="primary" onClick={closeRestore}>
              关闭
            </Button>
          ) : (
            <>
              <Button onClick={closeRestore} disabled={restore.pending}>
                取消
              </Button>
              <Button
                variant="danger"
                onClick={runRestore}
                loading={restore.pending}
                disabled={!directory.trim() || !confirmed || restore.pending}
              >
                恢复副本
              </Button>
            </>
          )
        }
      >
        {restored ? (
          <div className={formStackClass}>
            <div className="text-body font-semibold">已恢复到独立目录</div>
            <code className="block [overflow-wrap:anywhere] rounded-md border border-line bg-panel-subtle p-2.5 font-code text-meta">
              {restored.directory}
            </code>
            <div className="flex flex-wrap gap-3 text-micro text-muted">
              <span>恢复 {shortId(restored.restore_id, 12)}</span>
              <span>库 {shortId(restored.store_id, 12)}</span>
            </div>
            <Notice tone="info" title="当前现场未切换">
              这只是一个隔离副本；核对完成前不要把它当成本机正在使用的数据目录。
            </Notice>
          </div>
 
        ) : (
          <div className={formStackClass}>
            <Field
              label="目标空目录"
              hint="必须是新的空目录；不会覆盖现有目录。示例：C:\Users\你\restore-副本"
            >
              <TextInput
                value={directory}
                placeholder="C:\Users\你\restore-副本"
                onChange={(event) => setDirectory(event.currentTarget.value)}
              />
            </Field>
            <Checkbox
              label="我确认目标是新的空目录，不覆盖当前运行现场"
              checked={confirmed}
              onChange={setConfirmed}
            />
            {restore.error ? (
              <ErrorState error={restore.error}>
                <Button size="sm" onClick={restore.clear}>
                  关闭
                </Button>
              </ErrorState>
            ) : null}
            <Notice tone="warning" title="恢复完成不会自动切换">
              恢复只写入你指定的目录；请人工核对数据后，再按启动流程选择新目录。
            </Notice>
          </div>
        )}
      </Dialog>
    </div>
  );
}

function PaginationHint({ total, shown }: { total: number; shown: number }) {
  return (
    <div className="flex items-center justify-between gap-3 border-t border-line px-3 py-2 text-meta text-muted">
      <span className="font-num tabular-nums">
        共 {total} 个{total > shown ? ` · 显示前 ${shown} 个` : ""}
      </span>
      <span className="font-num tabular-nums">备份列表</span>
    </div>
  );
}
