import type { BacktestCostSettings } from '../types';

/** Cost boxes start blank, and a blank box means "use the instrument default". */
export const EMPTY_COST_SETTINGS: BacktestCostSettings = {
  spreadPips: null,
  commissionPerLot: null,
  slippagePips: null,
  swapPerNight: 0,
};

/** What an input should show: blank for "auto", otherwise the number. */
export function costInputValue(value: number | null): string | number {
  return value === null ? '' : value;
}

/** Parse one cost box: blank -> null (auto), a non-negative number -> that number. */
export function parseCostInput(raw: string): number | null {
  const text = raw.trim();
  if (text === '') {
    return null;
  }
  const parsed = Number(text);
  if (!Number.isFinite(parsed) || parsed < 0) {
    return null;
  }
  return parsed;
}

/** Send null for untouched boxes so the server fills in the instrument defaults. */
export function costsPayload(costs: BacktestCostSettings): BacktestCostSettings {
  return {
    spreadPips: costs.spreadPips,
    commissionPerLot: costs.commissionPerLot,
    slippagePips: costs.slippagePips,
    swapPerNight: costs.swapPerNight,
  };
}
