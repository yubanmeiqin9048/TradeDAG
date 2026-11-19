import { useMemo } from "react";

import { type HoldingsView } from "../api";
import { useResource } from "../data";
import { money, number } from "../format";
import { Empty, ErrorBanner, Icon, Loading, Notice, PageHeader, StatusMark } from "../ui";

export default function Holdings() {
  const holdings = useResource<HoldingsView>("/api/holdings", { intervalMs: 30000 });
  const data = holdings.data;
  const totals = useMemo(() => {
    const positions = data?.positions ?? [];
    return {
      quantity: positions.reduce((total, item) => total + item.quantity, 0),
      sellable: positions.reduce((total, item) => total + item.sellable_quantity, 0),
      reserved: positions.reduce((total, item) => total + item.reserved_quantity, 0),
      principal: positions.reduce((total, item) => total + Number(item.principal_yuan), 0),
    };
  }, [data?.positions]);

  return (
    <>
      <PageHeader
        title="持仓"
        meta="股池持仓与账户持仓分开核对；可卖量按证券所属市场的交易日计算"
        actions={
          <button className="btn" onClick={() => void holdings.refresh()} type="button">
            <Icon name="refresh" size={14} />
            刷新
          </button>
        }
      />
      {holdings.error ? <ErrorBanner message={holdings.error} onRetry={() => void holdings.refresh()} /> : null}
      {holdings.loading && !data ? <Loading label="正在读取持仓" /> : null}

      {data ? (
        <>
          <section aria-label="持仓摘要" className="sheet mb-3 grid grid-cols-2 divide-x divide-rule md:grid-cols-4">
            {[
              { label: "股池份额", value: `${number(totals.quantity, 0)} 股`, note: `${data.positions.length} 个持仓` },
              { label: "可卖量", value: `${number(totals.sellable, 0)} 股`, note: "按交易日历计算" },
              { label: "预占", value: `${number(totals.reserved, 0)} 股`, note: "尚未解除" },
              { label: "持仓本金", value: money(totals.principal), note: "不含未确认费用" },
            ].map((item) => (
              <div className="px-4 py-3" key={item.label}>
                <div className="mono text-[9px] tracking-[0.1em] text-muted">{item.label}</div>
                <div className="mt-1 font-mono text-[17px] leading-none">{item.value}</div>
                <div className="mt-1 text-[10px] text-muted">{item.note}</div>
              </div>
            ))}
          </section>

          <div className="grid gap-3 xl:grid-cols-[minmax(0,1fr)_360px]">
            <section className="sheet min-w-0">
              <div className="sheet-heading">
                <h2>股池持仓</h2>
                <span>{data.positions.length} 行</span>
              </div>
              {data.positions.length === 0 ? (
                <Empty title="尚无股池持仓">买入成交后，份额按股池归属进入这里；账户持仓不能替代股池份额。</Empty>
              ) : (
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>股池</th>
                      <th>代码</th>
                      <th className="num">数量</th>
                      <th className="num">均价</th>
                      <th className="num">本金</th>
                      <th className="num">可卖</th>
                      <th className="num">预占</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.positions.map((position) => (
                      <tr key={`${position.pool_id}-${position.stock_code}`}>
                        <td className="code">{position.pool_id}</td>
                        <td className="code">{position.stock_code}</td>
                        <td className="num">{number(position.quantity, 0)}</td>
                        <td className="num">{money(position.average_buy_price_yuan)}</td>
                        <td className="num">{money(position.principal_yuan)}</td>
                        <td className="num">{number(position.sellable_quantity, 0)}</td>
                        <td className="num">{number(position.reserved_quantity, 0)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>

            <section className="sheet min-w-0">
              <div className="sheet-heading">
                <h2>账户持仓证据</h2>
                <span>{data.account_positions.length} 行</span>
              </div>
              {data.account_positions.length === 0 ? (
                <Empty title="尚无可靠账户快照">账户查询成功且证据在有效期内才会进入这里；过期证据不能当作当前持仓。</Empty>
              ) : (
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>代码</th>
                      <th className="num">数量</th>
                      <th className="num">可卖</th>
                      <th className="num">外部</th>
                      <th className="num">应有</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.account_positions.map((position) => (
                      <tr key={position.stock_code}>
                        <td className="code">{position.stock_code}</td>
                        <td className="num">{number(position.quantity, 0)}</td>
                        <td className="num">{number(position.sellable_quantity, 0)}</td>
                        <td className="num">{number(position.external_quantity, 0)}</td>
                        <td className="num">{number(position.expected_quantity, 0)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <div className="border-t border-rule px-4 py-2 text-[10px] text-muted">
                外部份额与系统份额分别保留；差异须核对，不自动归入股池。
              </div>
            </section>
          </div>

          <section className="sheet mt-3">
            <div className="sheet-heading">
              <h2>持仓批次</h2>
              <span>成交日 / 持有交易日</span>
            </div>
            {data.positions.length === 0 ? (
              <Empty title="尚无批次">批次按成交日保留；停牌不停止持有交易日计数。</Empty>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>股池</th>
                    <th>代码</th>
                    <th>成交日</th>
                    <th className="num">数量</th>
                    <th className="num">持有交易日</th>
                    <th>说明</th>
                  </tr>
                </thead>
                <tbody>
                  {data.positions.flatMap((position) =>
                    position.lots.map((lot, index) => (
                      <tr key={`${position.pool_id}-${position.stock_code}-${lot.filled_on}-${index}`}>
                        <td className="code">{position.pool_id}</td>
                        <td className="code">{position.stock_code}</td>
                        <td className="mono text-[10px]">{lot.filled_on}</td>
                        <td className="num">{number(lot.quantity, 0)}</td>
                        <td className="num">{lot.holding_days === null ? "日历不足" : number(lot.holding_days, 0)}</td>
                        <td className="text-[10px] text-muted">{lot.holding_days === null ? "不得用自然日或最近交易日替代" : "买入成交日为第 0 日"}</td>
                      </tr>
                    )),
                  )}
                </tbody>
              </table>
            )}
          </section>

          <section className="sheet mt-3">
            <div className="sheet-heading">
              <h2>卖出检查</h2>
              <span>{data.checks.length} 次检查</span>
            </div>
            {data.checks.length === 0 ? (
              <Empty title="尚无卖出检查记录">卖出按股池统一管理；检查结果只表达触发条件与是否生成卖单。</Empty>
            ) : (
              <div className="divide-y divide-hair">
                {data.checks.map((check) => (
                  <div className="px-4 py-3" key={check.operation_id}>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="code">{check.pool_id}</span>
                      <span className="mono text-[9px] text-muted">{check.operation_id}</span>
                    </div>
                    <table className="data-table mt-2">
                      <thead>
                        <tr>
                          <th>代码</th>
                          <th>触发条件</th>
                          <th>原因</th>
                          <th>原单</th>
                        </tr>
                      </thead>
                      <tbody>
                        {check.items.map((item, index) => (
                          <tr key={`${check.operation_id}-${item.stock_code}-${index}`}>
                            <td className="code">{item.stock_code}</td>
                            <td className="text-[10px]">{item.triggers.length ? item.triggers.join(" · ") : "—"}</td>
                            <td className="text-[10px] text-muted">{item.reason}</td>
                            <td>{item.order_id ? <StatusMark status="waiting" label="已生成" /> : <span className="marker">未生成</span>}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ))}
              </div>
            )}
          </section>

          {data.positions.some((position) => position.reserved_quantity > 0) ? (
            <div className="mt-3">
              <Notice tone="warn" title="存在尚未解除的预占">
                预占保留到对应委托或核对结论可靠；解除暂停不会自动重放旧任务。
              </Notice>
            </div>
          ) : null}
        </>
      ) : null}
    </>
  );
}
