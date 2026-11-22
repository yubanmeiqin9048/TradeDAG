import type { AllocationView, Reservation, Unit, UnitConfig } from "../../api/types";

export const ALLOCATION_MODE_LABELS: Record<UnitConfig["allocation"], string> = {
  equal_batch: "等分本批",
  remaining_slots: "余量按名额",
};

export const RESERVATION_STATUS_LABELS: Record<Reservation["status"], string> = {
  active: "占用中",
  released: "已释放",
  consumed: "已消耗",
};

export const ALLOCATION_STATUS_LABELS: Record<AllocationView["status"], string> = {
  preview: "预览",
  confirmed: "已确认",
};

export function unitAvailableCash(unit: Unit): number {
  return Number(unit.cash) - Number(unit.reserved_cash);
}

export function unitConfigDraft(unit: Unit | undefined): UnitConfig {
  if (!unit) return { name: "", max_holdings: 5, allocation: "equal_batch" };
  return { ...unit.config };
}
