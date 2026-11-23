import { useState } from "react";
import { api } from "../../api/client";
import type { ConnectionId, ConnectionView } from "../../api/types";
import { useAsync, useCommand } from "../../lib/useAsync";
import { useUnsavedGuard } from "../../lib/guard";
import {
  Button,
  ConfirmDialog,
  ErrorState,
  Field,
  Notice,
  Panel,
  StatusPill,
  TextInput,
  useToast,
} from "../../components/ui";

const CONNECTION_COPY: Record<
  ConnectionId,
  {
    name: string;
    endpointLabel: string;
    endpointHint: string;
    credentialLabel: string;
    credentialHint: string;
    credentialNoun: string;
  }
> = {
  gushi: {
    name: "来源服务 gushi",
    endpointLabel: "API 地址",
    endpointHint: "用于候选来源；地址不得内嵌凭据。",
    credentialLabel: "API 令牌",
    credentialHint: "只写入本机；读取接口只返回是否已配置，不回显秘密。",
    credentialNoun: "令牌",
  },
  eltdx: {
    name: "行情服务 eltdx",
    endpointLabel: "行情地址",
    endpointHint: "用于实时行情与历史 K 线读取。",
    credentialLabel: "凭据",
    credentialHint: "只写入本机；读取接口只返回是否已配置，不回显秘密。",
    credentialNoun: "凭据",
  },
  xiadan: {
    name: "交易终端 xiadan",
    endpointLabel: "终端位置",
    endpointHint: "xiadan.exe 的绝对路径；保存后重启生效。",
    credentialLabel: "资金账号",
    credentialHint:
      "填写终端窗口显示的完整资金账号，用于核对会话归属；不要填交易密码。保存、更换后重启生效。",
    credentialNoun: "资金账号",
  },
};

export function ConnectionsPanel() {
  const connections = useAsync(() => api.admin.connections(), []);

  if (connections.status === "loading" && !connections.data) {
    return <div className="px-2.5 py-3 text-meta text-muted">读取连接设置…</div>;
  }
  if (connections.error && !connections.data) {
    return <ErrorState error={connections.error} onRetry={connections.reload} />;
  }

  return (
    <div>
      <Notice tone="neutral" title="凭据只写入本机，不回显" icon="shield">
        已配置凭据不代表连接通过；可用性以状态页的独立检查结果为准。更新地址不会隐式清除已有凭据。
      </Notice>
      <div className="grid grid-cols-3 items-start gap-4 max-[1199px]:grid-cols-1">
        {(connections.data ?? []).map((connection) => (
          <ConnectionCard
            key={connection.connection_id}
            connection={connection}
            onChanged={connections.reload}
          />
        ))}
      </div>
    </div>
  );
}

function ConnectionCard({
  connection,
  onChanged,
}: {
  connection: ConnectionView;
  onChanged: () => void;
}) {
  const toast = useToast();
  const [endpoint, setEndpoint] = useState(connection.endpoint);
  const [secret, setSecret] = useState("");
  const [clearOpen, setClearOpen] = useState(false);
  const endpointCommand = useCommand();
  const credentialCommand = useCommand();
  const clearCommand = useCommand();
  const copy = CONNECTION_COPY[connection.connection_id];
  const endpointDirty = endpoint !== connection.endpoint;

  useUnsavedGuard(
    endpointDirty || secret.length > 0,
    `${copy.name} 有未保存的连接设置；离开会丢失输入。`,
  );

  const saveEndpoint = async () => {
    if (!endpoint.trim()) return;
    const result = await endpointCommand.run(() =>
      api.admin.configure(connection.connection_id, endpoint.trim()),
    );
    if (result.ok) {
      setEndpoint(result.value.endpoint);
      onChanged();
      toast.push({ tone: "success", title: `${copy.name} 地址已保存` });
    }
  };

  const saveCredential = async () => {
    if (!secret) return;
    const result = await credentialCommand.run(() =>
      api.admin.setCredential(connection.connection_id, secret),
    );
    if (result.ok) {
      setSecret("");
      onChanged();
      toast.push({
        tone: "success",
        title: `${copy.name} 凭据已写入`,
        description: "已配置不等于连接通过；请在状态页查看检查结果。",
      });
    }
  };

  const clearCredential = async () => {
    const result = await clearCommand.run(() =>
      api.admin.clearCredential(connection.connection_id),
    );
    setClearOpen(false);
    if (result.ok) {
      setSecret("");
      onChanged();
      toast.push({ tone: "success", title: `${copy.name} 凭据已清除` });
    } else {
      toast.push({
        tone: "danger",
        title: `${copy.name} 凭据未清除`,
        description: result.error instanceof Error ? result.error.message : "请重试。",
      });
    }
  };

  return (
    <>
      <Panel
        title={copy.name}
        subtitle={copy.endpointHint}
        actions={
          <StatusPill tone={connection.credential_configured ? "success" : "muted"}>
            {connection.credential_configured
              ? `${copy.credentialNoun}已配置`
              : `${copy.credentialNoun}未配置`}
          </StatusPill>
        }
        className="min-w-0"
        bodyClassName="flex flex-col gap-3"
      >
        <Field label={copy.endpointLabel} hint="只保存地址，不接受内嵌秘密。">
          <div className="flex items-center gap-1.5">
            <TextInput
              className="min-w-0 flex-1"
              value={endpoint}
              placeholder={connection.connection_id === "gushi" ? "https://…" : "本机地址或路径"}
              onChange={(event) => setEndpoint(event.currentTarget.value)}
            />
            <Button
              size="sm"
              onClick={saveEndpoint}
              loading={endpointCommand.pending}
              disabled={!endpointDirty || !endpoint.trim() || endpointCommand.pending}
            >
              保存
            </Button>
          </div>
        </Field>

        <Field label={copy.credentialLabel} hint={copy.credentialHint}>
          <div className="flex items-center gap-1.5">
            <TextInput
              className="min-w-0 flex-1"
              type="password"
              value={secret}
              autoComplete="new-password"
              placeholder={
                connection.credential_configured
                  ? `输入新${copy.credentialLabel}以替换`
                  : `输入${copy.credentialLabel}`
              }
              onChange={(event) => setSecret(event.currentTarget.value)}
            />
            <Button
              size="sm"
              onClick={saveCredential}
              loading={credentialCommand.pending}
              disabled={!secret || credentialCommand.pending}
            >
              写入
            </Button>
          </div>
        </Field>

        {connection.credential_configured ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="danger"
              size="sm"
              icon="trash"
              onClick={() => setClearOpen(true)}
              disabled={clearCommand.pending}
            >
              清除{copy.credentialNoun}
            </Button>
            <span className="text-micro text-muted">清除后该连接需要重新配置{copy.credentialNoun}。</span>
          </div>
        ) : null}

        {endpointCommand.error ? (
          <ErrorState error={endpointCommand.error}>
            <Button size="sm" onClick={endpointCommand.clear}>
              关闭
            </Button>
          </ErrorState>
        ) : null}
        {credentialCommand.error ? (
          <ErrorState error={credentialCommand.error}>
            <Button size="sm" onClick={credentialCommand.clear}>
              关闭
            </Button>
          </ErrorState>
        ) : null}
      </Panel>

      <ConfirmDialog
        open={clearOpen}
        title={`清除这个连接的${copy.credentialNoun}？`}
        description={`${copy.name} 的${copy.credentialNoun}将从本机移除；读取接口仍只显示“未配置”。`}
        confirmLabel={`清除${copy.credentialNoun}`}
        tone="danger"
        pending={clearCommand.pending}
        onConfirm={clearCredential}
        onCancel={() => {
          if (!clearCommand.pending) setClearOpen(false);
        }}
      />
    </>
  );
}
