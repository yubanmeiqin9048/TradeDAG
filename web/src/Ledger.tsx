import { useState } from "react";
import { request } from "./api";
import type {
  Allocation_Input,
  AllocationView,
  FeeRule_Input,
  Unassigned,
  Unit,
  UnitConfig,
} from "./contract.generated";
import { Fields } from "./fields";
import { Action, Facts, Jump, List, Resource, Rows, useNav } from "./shared";
export function Fees() {
  const [rule, set] = useState<FeeRule_Input>({
      commission_rate: "",
      minimum_commission: "",
      buy_tax_rate: "",
      sell_tax_rate: "",
    }),
    [version, refresh] = useState(0);
  return (
    <section>
      <h3>账户费用规则</h3>
      <Resource op="get_fee_rule" version={version}>
        {(r) => (
          <>
            <Facts value={r} />
            <button onClick={() => set(r)}>载入当前费率到表单</button>
          </>
        )}
      </Resource>
      <Fields model="FeeRule-Input" value={rule} change={set} />
      <Action
        disabled={
          !Object.values(rule).every(
            (x) => String(x).trim() !== "" && Number.isFinite(Number(x)) && Number(x) >= 0,
          )
        }
        identity={JSON.stringify(rule)}
        run={async (k) => {
          set(await request("set_fee_rule", {}, rule, {}, k));
          refresh((v) => v + 1);
        }}
      >
        保存费用规则
      </Action>
    </section>
  );
}
export function Ownership({
  unit_id,
  assets,
  changed,
}: {
  unit_id: string;
  assets: Unassigned;
  changed: () => void;
}) {
  const [draft, set] = useState<Allocation_Input>({
    unit_id,
    account_snapshot_id: assets.account_snapshot_id,
    cash: "",
    lots: [],
  });
  const [preview, show] = useState<{ input: string; view: AllocationView }>();
  const input = JSON.stringify(draft),
    current = preview?.input === input ? preview.view : null;
  return (
    <section>
      <h3>资产归属</h3>
      <p>
        目标单元 {unit_id} · 未分配快照 {assets.account_snapshot_id}。确认时重新核对账户与占用。
      </p>
      <Fields
        model="Allocation-Input"
        only={["cash", "lots"]}
        value={draft}
        change={(d) => {
          set(d);
          show(undefined);
        }}
      />
      <Action
        identity={input}
        disabled={draft.cash === ""}
        run={async (k) => {
          show(undefined);
          show({ input, view: await request("preview_allocation", {}, draft, {}, k) });
        }}
      >
        预览资产归属
      </Action>
      {current && (
        <>
          <Facts value={current} />
          {current.status === "preview" && (
            <Action
              identity={current.allocation_id}
              warn={`确认将此份预览资产归属于 ${unit_id}？`}
              run={async (k) => {
                show({
                  input,
                  view: await request(
                    "confirm_allocation",
                    { allocation_id: current.allocation_id },
                    undefined,
                    {},
                    k,
                  ),
                });
                changed();
              }}
            >
              确认此份归属
            </Action>
          )}
        </>
      )}
    </section>
  );
}
function UnitEditor({ unit, changed }: { unit: Unit; changed: () => void }) {
  const [config, set] = useState(unit.config),
    ids = { unit_id: unit.unit_id };
  return (
    <section>
      <h2>{unit.config.name}</h2>
      <Facts value={unit} />
      <Fields model="UnitConfig" value={config} change={set} />
      <Action
        identity={JSON.stringify(config)}
        run={async (k) => {
          await request("edit_unit", ids, config, {}, k);
          changed();
        }}
      >
        保存单元配置
      </Action>
      <Action
        disabled={unit.archived}
        warn="归档不转移资产；有阻止事项时服务端将拒绝。继续？"
        run={async (k) => {
          await request("archive_unit", ids, undefined, {}, k);
          changed();
        }}
      >
        归档单元
      </Action>
      <Jump to={{ area: "execution", ...ids }}>查看本单元计划与原单</Jump>
    </section>
  );
}
export function Ledger() {
  const { route, go } = useNav(),
    unit_id = route.unit_id ?? "",
    [version, setVersion] = useState(0),
    [draft, setDraft] = useState<UnitConfig>({ name: "", max_holdings: 1, allocation: "equal_batch" });
  const [lot, setLot] = useState({ unit_id: "", market: "", code: "" }),
    refresh = () => setVersion((v) => v + 1);
  return (
    <>
      <h1>交易单元与持仓</h1>
      <details>
        <summary>新建交易单元</summary>
        <Fields model="UnitConfig" value={draft} change={setDraft} />
        <Action
          disabled={!draft.name.trim()}
          identity={JSON.stringify(draft)}
          run={async (k) => {
            const r = await request("create_unit", {}, draft, {}, k);
            refresh();
            go({ area: "units", unit_id: r.unit_id });
          }}
        >
          创建单元
        </Action>
      </details>
      <List title="单元目录" op="list_units" version={version}>
        {(rows) => (
          <>
            <Jump to={{ area: "units" }}>全部单元</Jump>
            {rows.map((u) => (
              <Jump key={u.unit_id} to={{ area: "units", unit_id: u.unit_id }}>
                {u.config.name}
                {u.archived ? "（已归档）" : ""}
              </Jump>
            ))}
          </>
        )}
      </List>
      {unit_id && (
        <Resource op="get_unit" ids={{ unit_id }} version={version}>
          {(u) => <UnitEditor key={u.unit_id} unit={u} changed={refresh} />}
        </Resource>
      )}
      <h2>账户事实</h2>
      <button onClick={refresh}>刷新账户与单元</button>
      <Resource op="account_snapshot" version={version}>
        {(a) => <Facts value={a} />}
      </Resource>
      <h3>未分配资产与差异</h3>
      <Resource op="unassigned_assets" version={version}>
        {(a) => (
          <>
            <Facts value={a} />
            {unit_id ? (
              <Ownership
                key={JSON.stringify([unit_id, a.account_snapshot_id])}
                assets={a}
                unit_id={unit_id}
                changed={refresh}
              />
            ) : (
              <p>选择目标单元后可预览归属。</p>
            )}
          </>
        )}
      </Resource>
      <List title="单元持仓" op="list_positions" query={{ unit_id }} version={version}>
        {(rows) =>
          rows.map((p) => (
            <article key={JSON.stringify(p.position)}>
              <Facts value={p} />
              <button onClick={() => setLot({ unit_id: p.position.unit_id, ...p.position.security })}>
                查看此持仓批次
              </button>
            </article>
          ))
        }
      </List>
      {lot.code && (!unit_id || unit_id === lot.unit_id) && (
        <List title="持仓买入批次" op="list_lots" query={lot} version={version}>
          {(rows) => <Rows items={rows} />}
        </List>
      )}
      <List title="单元预占" op="list_reservations" query={{ unit_id }} version={version}>
        {(rows) =>
          rows.map((r) => (
            <article key={r.reservation_id}>
              <Facts value={r} />
              <Jump to={{ area: "execution", order_id: r.order_id }}>核对关联原单</Jump>
            </article>
          ))
        }
      </List>
      <Fees />
    </>
  );
}
