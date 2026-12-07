import { getActiveApiBaseUrl } from './api';

export type PairTable = Record<string, string[]>;

export interface ReadinessRow {
  instrument: string;
  storedPercent: number;
  colour: 'green' | 'amber' | 'red';
  firstCandle: string | null;
  lastCandle: string | null;
  requestedYears: number | null;
  factsState: string;
  lastChecked: string | null;
  note: string;
}

export interface MatrixRow {
  resultId: string;
  strategy: string;
  variant?: string | null;
  pair?: string | null;
  timeframe?: string | null;
  trades: number;
  winRate: number;
  profitFactor: number | null;
  grossProfitFactor?: number | null;
  expectancyR: number;
  maxDrawdownPercent: number;
  tooFewTrades: boolean;
  verdict?: { label: string; plainLabel: string; reasons: string[] };
}

export interface MatrixJob {
  jobId: string;
  status: string;
  progressPercent: number;
  currentStep: string;
  totalPairs: number;
  completedPairs: number;
  results: MatrixRow[];
  skips: { strategy: string; pair: string | null; reason: string }[];
}

export interface PeriodRow {
  period: string;
  trades: number;
  winRate: number;
  profitFactor: number | null;
  netR: number;
}

export interface HeatmapRow {
  setting: string;
  values: { value: string; runs: number; averageProfitFactor: number }[];
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const baseUrl = getActiveApiBaseUrl().replace(/\/+$/, '');
  const response = await fetch(`${baseUrl}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(options?.headers ?? {}) },
    ...options,
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const body = await response.json();
      if (body?.detail) detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail);
    } catch {
      // keep the status text
    }
    throw new Error(detail);
  }
  return (await response.json()) as T;
}

export const researchApi = {
  getPairs: () =>
    request<{ table: PairTable; defaults: PairTable; instruments: string[]; retired: string[] }>(
      '/api/research/pairs'
    ),
  savePairs: (table: PairTable) =>
    request<{ table: PairTable }>('/api/research/pairs', {
      method: 'PUT',
      body: JSON.stringify({ table }),
    }),
  getReadiness: (historyLength: string) =>
    request<{ rows: ReadinessRow[]; lastChecked: string; downloadFromBroker: boolean }>(
      `/api/research/readiness?historyLength=${encodeURIComponent(historyLength)}`
    ),
  refreshReadiness: (historyLength: string) =>
    request<{ rows: ReadinessRow[]; lastChecked: string; downloadFromBroker: boolean }>(
      `/api/research/readiness/refresh?historyLength=${encodeURIComponent(historyLength)}`,
      { method: 'POST' }
    ),
  startMatrix: (payload: Record<string, unknown>) =>
    request<MatrixJob>('/api/research/matrix', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getMatrix: (jobId: string) => request<MatrixJob>(`/api/research/matrix/${jobId}`),
  cancelMatrix: (jobId: string) =>
    request<{ status: string }>(`/api/research/matrix/${jobId}/cancel`, { method: 'POST' }),
  getResultRows: () =>
    request<{ rows: MatrixRow[]; tooFewThreshold: number }>('/api/research/results'),
  getPeriods: (resultId: string, period: string) =>
    request<{ rows: PeriodRow[] }>(
      `/api/research/results/${encodeURIComponent(resultId)}/periods?period=${period}`
    ),
  getHeatmap: () => request<{ settings: HeatmapRow[] }>('/api/research/heatmap'),
  getNightly: () =>
    request<{ enabled: boolean; hourUtc: number; lastRun?: string; lastResult?: string }>(
      '/api/research/nightly'
    ),
  startNightly: () => request<Record<string, unknown>>('/api/research/nightly/start', { method: 'POST' }),
  getAlertStatus: () =>
    request<{ whatsapp: boolean; email: boolean; method: string }>('/api/research/alerts/status'),
  testAlert: () => request<Record<string, unknown>>('/api/research/alerts/test', { method: 'POST' }),
};
