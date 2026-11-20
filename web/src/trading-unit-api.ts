export class UnitRequestError extends Error {
  constructor(message: string, public status: number) { super(message); }
}

export async function unitRequest<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new UnitRequestError(result.detail || "请求失败，请重试。", response.status);
  return result as T;
}

export type TradingUnit = { unit_id: string; revision: number; name: string; max_holdings: number; allocation_mode: "remaining_slots" | "batch_equal"; archived: boolean; cash: string };
export type AssignmentLot = { market: "SH" | "SZ"; code: string; quantity: number; acquired_on: string; cost_amount: string; basis: string };
export type UnitLedger = { unit: TradingUnit; reserved_cash: string; occupied_slots: number; pending_items: string[]; reservations: { order_id: string; market: string; code: string; side: string; cash: string; quantity: number }[]; positions: { position_id: string; market: string; code: string; quantity: number; cost_price: string; acquired_on: string; lots: (AssignmentLot & { lot_id: string })[] }[] };
export type AssetView = { account: { account_id: string; available_cash: string; completed_at: string; positions: { market: string; code: string; quantity: number; sellable_quantity: number }[] }; unallocated_cash: string; unallocated_positions: { market: string; code: string; quantity: number }[]; issues: string[] };
export type AssignmentCommand = { request_id: string; unit_id: string; cash: string; lots: AssignmentLot[] };
export type AssignmentPreview = { preview_id: string; command: AssignmentCommand; confirmed: boolean };
