import { Tabs } from "../components/ui";
import { go, useRoute } from "../lib/route";
import { UnitsPanel } from "./units/UnitsPanel";
import { AccountPanel } from "./units/AccountPanel";
import { FeePanel } from "./units/FeePanel";

type UnitsTab = "units" | "account" | "fee";

export function UnitsPage() {
  const route = useRoute();
  const rawTab = route.tab;
  const tab: UnitsTab =
    rawTab === "account" || rawTab === "fee" ? rawTab : "units";

  return (
    <div className="page units-page">
      <div className="page-head">
        <div>
          <h1>交易单元与账本</h1>
          <p className="page-desc">
            单元现金与预占分开表达，账户快照只用于核对与资产归属；费率随计划固定，不覆盖历史证据。
          </p>
          <div className="page-meta">
            <span>名额按不同证券计</span>
            <span>外部账户 ≠ 单元账本</span>
            <span>买入以元、卖出以股预占</span>
          </div>
        </div>
      </div>

      <Tabs
        items={[
          { id: "units", label: "单元" },
          { id: "account", label: "账户与归属" },
          { id: "fee", label: "费用规则" },
        ]}
        value={tab}
        onChange={(id) => go({ tab: id })}
        label="交易单元与账本分区"
      />

      <div className="units-tab-body">
        <div hidden={tab !== "units"}>
          <UnitsPanel />
        </div>
        <div hidden={tab !== "account"}>
          <AccountPanel />
        </div>
        <div hidden={tab !== "fee"}>
          <FeePanel />
        </div>
      </div>
    </div>
  );
}
