import { go, useRoute } from "../lib/route";
import { Page, PageHeader, Tabs } from "../components/ui";
import { ConnectionsPanel } from "./settings/ConnectionsPanel";
import { BackupsPanel } from "./settings/BackupsPanel";

type SettingsTab = "connections" | "backups";

export function SettingsPage() {
  const route = useRoute();
  const tab: SettingsTab = route.tab === "backups" ? "backups" : "connections";

  return (
    <Page>
      <PageHeader
        title="设置"
        description="管理本机连接、凭据与备份。凭据只写入不回显；备份恢复只创建隔离副本，不覆盖当前现场。"
        meta={
          <>
            <span>仅本机回环访问</span>
            <span>已配置 ≠ 连接通过</span>
            <span>恢复 ≠ 切换运行目录</span>
          </>
        }
      />

      <Tabs
        items={[
          { id: "connections", label: "连接与凭据" },
          { id: "backups", label: "备份与恢复" },
        ]}
        value={tab}
        onChange={(id) => go({ tab: id })}
        label="设置分区"
      />

      <div className="mt-4">
        <div hidden={tab !== "connections"}>
          <ConnectionsPanel />
        </div>
        <div hidden={tab !== "backups"}>
          <BackupsPanel />
        </div>
      </div>
    </Page>
  );
}
