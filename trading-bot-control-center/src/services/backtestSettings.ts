import { getActiveApiBaseUrl, USE_MOCK } from './api';

export type SettingKind = 'boolean' | 'integer' | 'number' | 'text' | 'list';

export interface StrategySetting {
  key: string;
  type: SettingKind;
  default: boolean | number | string | string[];
  group: 'strategy' | 'shared';
  choices?: string[];
  hint?: string;
}

export interface StrategySettingsInfo {
  strategyId: string;
  variants: string[];
  defaultVariant: string | null;
  settings: StrategySetting[];
}

export type DataPart = 'all' | 'tuning' | 'final_check';

// Extra things a run can carry on top of the normal backtest configuration.
export interface RunExtras {
  variant?: string | null;
  parameters?: Record<string, boolean | number | string | string[]>;
  dataPart?: DataPart;
  finalCheckPercent?: number;
}

const EMPTY: StrategySettingsInfo = {
  strategyId: '',
  variants: [],
  defaultVariant: null,
  settings: [],
};

export async function getStrategySettings(strategyId: string): Promise<StrategySettingsInfo> {
  if (USE_MOCK || !strategyId) {
    return { ...EMPTY, strategyId };
  }
  const baseUrl = getActiveApiBaseUrl().replace(/\/+$/, '');
  const response = await fetch(
    `${baseUrl}/api/strategies/${encodeURIComponent(strategyId)}/settings`
  );
  if (!response.ok) {
    throw new Error(`Could not load strategy settings (HTTP ${response.status}).`);
  }
  return (await response.json()) as StrategySettingsInfo;
}

// How a default value is shown in an input box.
export function settingToText(value: StrategySetting['default']): string {
  if (Array.isArray(value)) return value.join(', ');
  return String(value);
}
