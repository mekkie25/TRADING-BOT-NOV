import { useCallback, useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { AIResearchPanel } from '../components/AIResearchPanel';
import { api } from '../services/api';
import type { Strategy } from '../types';
import {
  researchApi,
  type HeatmapRow,
  type MatrixJob,
  type MatrixRow,
  type PairTable,
  type PeriodRow,
  type ReadinessRow,
} from '../services/researchApi';

const METRIC_HELP: Record<string, string> = {
  trades: 'How many completed trades the test took. Fewer than 100 is still "too few trades" to judge.',
  winRate: 'The share of trades that ended with a profit. A high win rate can still lose money if the wins are small.',
  profitFactor: 'Total profit divided by total loss, after costs. Above 1.0 means it made money; 1.5 is healthy, under 1.0 loses.',
  expectancyR: 'The average result per trade measured in R (1R = the amount risked on that trade). Positive means the average trade earns.',
  maxDrawdown: 'The deepest fall from a peak in account value. Smaller is safer; this is not a promise about the future.',
  verdict: 'A plain judgement from the numbers, not proof. "Looks real" still means unverified.',
};

const CSV_COLUMNS: { key: keyof MatrixRow | 'verdict'; label: string }[] = [
  { key: 'strategy', label: 'Strategy' },
  { key: 'pair', label: 'Pair' },
  { key: 'trades', label: 'Trades' },
  { key: 'winRate', label: 'Win rate %' },
  { key: 'profitFactor', label: 'Profit factor' },
  { key: 'expectancyR', label: 'Expectancy R' },
  { key: 'maxDrawdownPercent', label: 'Max drawdown %' },
  { key: 'verdict', label: 'Verdict' },
];

function csvValue(row: MatrixRow, key: keyof MatrixRow | 'verdict'): string {
  if (key === 'verdict') return row.verdict?.plainLabel ?? '';
  const value = row[key];
  return value === null || value === undefined ? '' : String(value);
}

function downloadCsv(rows: MatrixRow[]) {
  const header = CSV_COLUMNS.map((column) => column.label).join(',');
  const lines = rows.map((row) =>
    CSV_COLUMNS.map((column) => `"${csvValue(row, column.key).replace(/"/g, '""')}"`).join(',')
  );
  const blob = new Blob([[header, ...lines].join('\n')], { type: 'text/csv;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = 'strategy-matrix-results.csv';
  anchor.click();
  URL.revokeObjectURL(url);
}

function colourClass(colour: string): string {
  if (colour === 'green') return 'bg-emerald-500';
  if (colour === 'amber') return 'bg-amber-500';
  return 'bg-red-500';
}

export function ResearchLabPage() {
  const [search, setSearch] = useSearchParams();
  const requestedTab = search.get('tab');
  const tab = requestedTab === 'ai' || requestedTab === 'readiness' || requestedTab === 'analysis' || requestedTab === 'settings'
    ? requestedTab : 'matrix';
  const setTab = (value: typeof tab) => setSearch((current) => {
    const next = new URLSearchParams(current);
    if (value === 'matrix') next.delete('tab');
    else next.set('tab', value);
    return next;
  });
  const [strategyGroup, setStrategyGroup] = useState<'existing' | '2gs_v1_1'>('existing');
  const [twoGsOptions, setTwoGsOptions] = useState<Strategy[]>([]);
  const [selected2gs, setSelected2gs] = useState('');
  const [mode, setMode] = useState<'designed' | 'all'>('designed');
  const [backtestMode, setBacktestMode] = useState<'follows_rules' | 'all_possible'>('follows_rules');
  const [timeframe, setTimeframe] = useState('H1');
  const [historyLength, setHistoryLength] = useState('1y');
  const [startingBalance, setStartingBalance] = useState(10000);
  const [riskPercent, setRiskPercent] = useState(1);
  const [dailyLossPercent, setDailyLossPercent] = useState(2);
  const [job, setJob] = useState<MatrixJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sortKey, setSortKey] = useState<keyof MatrixRow>('strategy');
  const [sortAsc, setSortAsc] = useState(true);
  const [rows, setRows] = useState<MatrixRow[]>([]);
  const [readiness, setReadiness] = useState<ReadinessRow[]>([]);
  const [readinessChecked, setReadinessChecked] = useState<string | null>(null);
  const [pairTable, setPairTable] = useState<PairTable>({});
  const [pairDraft, setPairDraft] = useState('');
  const [periods, setPeriods] = useState<PeriodRow[]>([]);
  const [selectedResult, setSelectedResult] = useState<string | null>(null);
  const [period, setPeriod] = useState<'quarter' | 'half_year'>('half_year');
  const [heatmap, setHeatmap] = useState<HeatmapRow[]>([]);
  const [alerts, setAlerts] = useState<{ whatsapp: boolean; email: boolean; method: string } | null>(null);
  const [nightly, setNightly] = useState<{ enabled: boolean; hourUtc: number; lastRun?: string; lastResult?: string } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadReadiness = useCallback(async (refresh = false) => {
    try {
      const data = refresh
        ? await researchApi.refreshReadiness(historyLength)
        : await researchApi.getReadiness(historyLength);
      setReadiness(data.rows);
      setReadinessChecked(data.lastChecked);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Readiness could not load.');
    }
  }, [historyLength]);

  useEffect(() => {
    void loadReadiness();
  }, [loadReadiness]);

  useEffect(() => {
    researchApi
      .getPairs()
      .then((data) => {
        setPairTable(data.table);
        setPairDraft(JSON.stringify(data.table, null, 2));
      })
      .catch(() => undefined);
    researchApi.getAlertStatus().then(setAlerts).catch(() => undefined);
    researchApi.getNightly().then(setNightly).catch(() => undefined);
    researchApi.getHeatmap().then((data) => setHeatmap(data.settings)).catch(() => undefined);
  }, []);

  const activeJobId = job && ['running', 'cancelling'].includes(job.status) ? job.jobId : null;

  useEffect(() => {
    if (!activeJobId) return;
    let stopped = false;
    let timer: number;
    let resultCount = -1;
    const poll = async () => {
      try {
        const updated = await researchApi.getMatrix(activeJobId);
        if (stopped) return;
        setJob((current) => current?.jobId === activeJobId ? updated : current);
        const results = updated.results ?? [];
        if (results.length !== resultCount) {
          resultCount = results.length;
          setRows(results);
        }
        if (!['running', 'cancelling'].includes(updated.status)) {
          setBusy(false);
          return;
        }
      } catch {
        if (stopped) return;
        // Keep checking after a brief local API interruption.
      }
      timer = window.setTimeout(poll, document.hidden ? 6000 : 1500);
    };
    timer = window.setTimeout(poll, 1500);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [activeJobId]);

  useEffect(() => {
    void api.getStrategies().then((items) => {
      setTwoGsOptions(items.filter(({ strategyGroup }) => strategyGroup === '2GS'));
    }).catch(() => undefined);
  }, []);

  const selectedProfile = twoGsOptions.find(({ id }) => id === selected2gs);
  const commonTwoGs = ['M1', 'M3', 'M5', 'M15', 'M30'].filter(
    (frame) => twoGsOptions.every(({ supportedTimeframes }) => (supportedTimeframes ?? ['M5']).some((item) => item === frame)),
  );
  const twoGsTimeframes = selectedProfile?.supportedTimeframes ?? (commonTwoGs.length ? commonTwoGs : ['M5']);

  const startMatrix = async () => {
    setBusy(true);
    setError(null);
    try {
      const started = await researchApi.startMatrix({
        mode: strategyGroup === '2gs_v1_1' ? 'designed' : mode,
        strategyVersion: strategyGroup === '2gs_v1_1' ? '2gs_v1_1' : 'dossier',
        strategyId: strategyGroup === '2gs_v1_1' && selected2gs ? selected2gs : undefined,
        timeframe,
        historyLength,
        startingBalance,
        riskPerTradePercent: riskPercent,
        backtestMode,
        dailyLossLimitPercent: dailyLossPercent,
        useStoredData: true,
      });
      setJob(started);
      setRows([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'The test could not start.');
      setBusy(false);
    }
  };

  const cancelMatrix = async () => {
    if (!job) return;
    try {
      await researchApi.cancelMatrix(job.jobId);
      setJob({ ...job, status: 'cancelling' });
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Cancel failed.');
    }
  };

  const sortedRows = useMemo(() => {
    const copy = [...rows];
    copy.sort((a, b) => {
      const left = a[sortKey];
      const right = b[sortKey];
      const compare = String(left ?? '').localeCompare(String(right ?? ''), undefined, { numeric: true });
      return sortAsc ? compare : -compare;
    });
    return copy;
  }, [rows, sortKey, sortAsc]);

  const loadPeriods = async (resultId: string) => {
    setSelectedResult(resultId);
    try {
      const data = await researchApi.getPeriods(resultId, period);
      setPeriods(data.rows);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Period results could not load.');
    }
  };

  const savePairs = async () => {
    try {
      const parsed = JSON.parse(pairDraft) as PairTable;
      const saved = await researchApi.savePairs(parsed);
      setPairTable(saved.table);
      setNotice('Pair table saved.');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'The pair table must be valid JSON.');
    }
  };

  const header = (key: keyof MatrixRow, label: string) => (
    <th
      className="cursor-pointer select-none px-2 py-2 text-left font-semibold text-slate-600 dark:text-slate-300"
      onClick={() => {
        if (sortKey === key) setSortAsc(!sortAsc);
        else {
          setSortKey(key);
          setSortAsc(true);
        }
      }}
      title={METRIC_HELP[String(key)] ?? undefined}
    >
      {label} {sortKey === key ? (sortAsc ? '▲' : '▼') : ''}
    </th>
  );

  const tabButton = (value: typeof tab, label: string) => (
    <button
      type="button"
      onClick={() => setTab(value)}
      aria-current={tab === value ? 'page' : undefined}
      className={`rounded-lg px-3 py-1.5 text-sm font-medium ${
        tab === value
          ? 'bg-blue-600 text-white'
          : 'bg-slate-100 text-slate-700 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300'
      }`}
    >
      {label}
    </button>
  );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h1 className="font-display text-xl font-bold text-slate-900 dark:text-slate-100">Research Lab</h1>
          <p className="text-sm text-slate-600 dark:text-slate-400">
            Test every strategy, check data readiness and judge finished results in plain words.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {tabButton('ai', 'AI Research')}
          {tabButton('matrix', 'Test all strategies')}
          {tabButton('readiness', 'Data readiness')}
          {tabButton('analysis', 'Results by period')}
          {tabButton('settings', 'Pairs & alerts')}
        </div>
      </div>

      {(error || notice) && (
        <div className={`rounded-lg border px-3 py-2 text-sm ${
          error
            ? 'border-red-500/40 bg-red-500/10 text-red-700 dark:text-red-300'
            : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
        }`}>
          {error ?? notice}
          <button type="button" className="ml-3 underline" onClick={() => { setError(null); setNotice(null); }}>
            dismiss
          </button>
        </div>
      )}

      {tab === 'ai' && <AIResearchPanel profiles={twoGsOptions} />}

      {tab === 'matrix' && (
        <div className="space-y-4">
          <section className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900/60">
            <div className="flex flex-wrap items-end gap-3">
              <label className="text-sm">
                <span className="block text-slate-600 dark:text-slate-400">Strategy group</span>
                <select
                  value={strategyGroup}
                  onChange={(event) => {
                    const group = event.target.value as 'existing' | '2gs_v1_1';
                    setStrategyGroup(group);
                    setTimeframe(group === '2gs_v1_1' ? 'M5' : 'H1');
                  }}
                  className="mt-1 rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                >
                  <option value="existing">Existing strategies</option>
                  <option value="2gs_v1_1">2GS Strategies</option>
                </select>
              </label>
              {strategyGroup === '2gs_v1_1' && (
                <label className="text-sm">
                  <span className="block text-slate-600 dark:text-slate-400">2GS strategy</span>
                  <select
                    value={selected2gs}
                    onChange={(event) => {
                      setSelected2gs(event.target.value);
                      setTimeframe('M5');
                    }}
                    className="mt-1 rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                  >
                    <option value="">All available 2GS strategies</option>
                    {twoGsOptions.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
                  </select>
                </label>
              )}
              <label className="text-sm">
                <span className="block text-slate-600 dark:text-slate-400">Which pairs</span>
                <select
                  value={strategyGroup === '2gs_v1_1' ? 'designed' : mode}
                  disabled={strategyGroup === '2gs_v1_1'}
                  onChange={(event) => setMode(event.target.value as 'designed' | 'all')}
                  className="mt-1 rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                >
                  <option value="designed">Only the pairs each strategy is designed for</option>
                  <option value="all">Every strategy on every pair</option>
                </select>
              </label>
              <label className="text-sm">
                <span className="block text-slate-600 dark:text-slate-400">Rules</span>
                <select
                  value={backtestMode}
                  onChange={(event) => setBacktestMode(event.target.value as 'follows_rules' | 'all_possible')}
                  className="mt-1 rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                >
                  <option value="follows_rules">{strategyGroup === '2gs_v1_1'
                    ? 'Follows 2GS session and daily limits' : 'Follows the rules (2 trades/day, 2% daily loss stop)'}</option>
                  <option value="all_possible">All possible trades</option>
                </select>
              </label>
              <label className="text-sm">
                <span className="block text-slate-600 dark:text-slate-400">Timeframe</span>
                <select
                  value={timeframe}
                  onChange={(event) => setTimeframe(event.target.value)}
                  className="mt-1 rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                >
                  {(strategyGroup === '2gs_v1_1' ? twoGsTimeframes : ['M5', 'M15', 'H1', 'H4', 'D1']).map((value) => (
                    <option key={value}>{value}</option>
                  ))}
                </select>
              </label>
              <label className="text-sm">
                <span className="block text-slate-600 dark:text-slate-400">History</span>
                <select
                  value={historyLength}
                  onChange={(event) => setHistoryLength(event.target.value)}
                  className="mt-1 rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                >
                  {['1y', '2y', '5y', 'Max available'].map((value) => (
                    <option key={value}>{value}</option>
                  ))}
                </select>
              </label>
              <label className="text-sm">
                <span className="block text-slate-600 dark:text-slate-400">Balance</span>
                <input
                  type="number"
                  value={startingBalance}
                  onChange={(event) => setStartingBalance(Number(event.target.value))}
                  className="mt-1 w-28 rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                />
              </label>
              <label className="text-sm">
                <span className="block text-slate-600 dark:text-slate-400">Risk %</span>
                <input
                  type="number"
                  value={riskPercent}
                  onChange={(event) => setRiskPercent(Number(event.target.value))}
                  className="mt-1 w-20 rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                />
              </label>
              {backtestMode === 'follows_rules' && (
                <label className="text-sm">
                  <span className="block text-slate-600 dark:text-slate-400">Daily loss stop %</span>
                  <input
                    type="number"
                    value={dailyLossPercent}
                    onChange={(event) => setDailyLossPercent(Number(event.target.value))}
                    className="mt-1 w-24 rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                  />
                </label>
              )}
              <button
                type="button"
                onClick={startMatrix}
                disabled={busy}
                className="rounded-lg bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-500 disabled:opacity-50"
              >
                {busy ? 'Running…' : 'Test all strategies'}
              </button>
              {job && ['running', 'cancelling'].includes(job.status) && (
                <button
                  type="button"
                  onClick={cancelMatrix}
                  className="rounded-lg border border-red-500/50 px-4 py-2 text-sm font-semibold text-red-600 dark:text-red-300"
                >
                  Cancel
                </button>
              )}
            </div>
            <p className="mt-2 text-xs text-slate-500 dark:text-slate-400">
              One strategy/pair runs at a time. A failed pair is listed as skipped and the rest continue.
              The daily loss stop only blocks new trades; it never closes an open trade.
            </p>
          </section>

          {job && (
            <section className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900/60">
              <div className="mb-1 flex items-center justify-between text-sm">
                <span className="font-medium">{job.status}</span>
                <span>{job.progressPercent}% · {job.completedPairs}/{job.totalPairs || '?'}</span>
              </div>
              <div className="h-2 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                <div className="h-full bg-blue-600 transition-all" style={{ width: `${job.progressPercent}%` }} />
              </div>
              <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">{job.currentStep}</p>
            </section>
          )}

          <section className="rounded-xl border border-slate-200 bg-white dark:border-slate-800 dark:bg-slate-900/60">
            <div className="flex items-center justify-between border-b border-slate-200 px-3 py-2 dark:border-slate-800">
              <h2 className="font-semibold">Results</h2>
              <button
                type="button"
                onClick={() => downloadCsv(sortedRows)}
                disabled={sortedRows.length === 0}
                className="rounded-lg border border-slate-300 px-3 py-1 text-xs font-medium disabled:opacity-50 dark:border-slate-700"
              >
                Export CSV
              </button>
            </div>
            <div className="overflow-x-auto">
              <table className="min-w-full text-xs">
                <thead className="border-b border-slate-200 bg-slate-50 dark:border-slate-800 dark:bg-slate-900">
                  <tr>
                    {header('strategy', 'Strategy')}
                    {header('pair', 'Pair')}
                    {header('trades', 'Trades')}
                    {header('winRate', 'Win %')}
                    {header('profitFactor', 'Profit factor')}
                    {header('expectancyR', 'Expectancy R')}
                    {header('maxDrawdownPercent', 'Max DD %')}
                    <th className="px-2 py-2 text-left font-semibold">Verdict</th>
                  </tr>
                </thead>
                <tbody>
                  {sortedRows.map((row) => (
                    <tr
                      key={row.resultId}
                      className="cursor-pointer border-b border-slate-100 hover:bg-slate-50 dark:border-slate-800/60 dark:hover:bg-slate-800/40"
                      onClick={() => { setTab('analysis'); void loadPeriods(row.resultId); }}
                    >
                      <td className="px-2 py-1.5">{row.strategy}</td>
                      <td className="px-2 py-1.5">{row.pair}</td>
                      <td className="px-2 py-1.5">
                        {row.trades}
                        {row.tooFewTrades && <span className="ml-1 text-amber-600">too few</span>}
                      </td>
                      <td className="px-2 py-1.5">{row.winRate}%</td>
                      <td className="px-2 py-1.5">{row.profitFactor ?? '—'}</td>
                      <td className="px-2 py-1.5">{row.expectancyR}</td>
                      <td className="px-2 py-1.5">{row.maxDrawdownPercent}%</td>
                      <td className="px-2 py-1.5">{row.verdict?.plainLabel ?? '—'}</td>
                    </tr>
                  ))}
                  {sortedRows.length === 0 && (
                    <tr>
                      <td colSpan={8} className="px-3 py-4 text-center text-slate-500">
                        No results yet. Choose the options above and press “Test all strategies”.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>

          {job && job.skips.length > 0 && (
            <section className="rounded-xl border border-amber-500/30 bg-amber-500/5 p-3">
              <h2 className="mb-1 text-sm font-semibold">Skipped ({job.skips.length})</h2>
              <ul className="space-y-1 text-xs text-slate-700 dark:text-slate-300">
                {job.skips.map((skip, index) => (
                  <li key={`${skip.strategy}-${skip.pair}-${index}`}>
                    <span className="font-medium">{skip.strategy}</span>
                    {skip.pair ? ` on ${skip.pair}` : ''}: {skip.reason}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}

      {tab === 'readiness' && (
        <div className="space-y-3">
          <section className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900/60">
            <div className="flex flex-wrap items-center gap-3">
              <label className="text-sm">
                <span className="mr-2 text-slate-600 dark:text-slate-400">History needed</span>
                <select
                  value={historyLength}
                  onChange={(event) => setHistoryLength(event.target.value)}
                  className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                >
                  {['1y', '2y', '5y', '10y', 'Max available'].map((value) => (
                    <option key={value}>{value}</option>
                  ))}
                </select>
              </label>
              <button
                type="button"
                onClick={() => void loadReadiness(true)}
                className="rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-blue-500"
              >
                Refresh metadata
              </button>
              <span className="text-xs text-slate-500">
                Local metadata only — this button does not download from cTrader.
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-500">Last checked: {readinessChecked ?? '—'}</p>
            <div className="mt-3 space-y-2">
              {readiness.map((row) => (
                <div key={row.instrument} className="rounded-lg border border-slate-200 px-3 py-2 dark:border-slate-800">
                  <div className="flex items-center justify-between text-sm">
                    <span className="font-medium">{row.instrument}</span>
                    <span>{row.storedPercent}% of requested history</span>
                  </div>
                  <div className="mt-1 h-2 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                    <div className={`h-full ${colourClass(row.colour)}`} style={{ width: `${Math.min(100, row.storedPercent)}%` }} />
                  </div>
                  <div className="mt-1 flex flex-wrap justify-between gap-2 text-xs text-slate-500 dark:text-slate-400">
                    <span>{row.firstCandle ?? '—'} → {row.lastCandle ?? '—'}</span>
                    <span>Saved facts: {row.factsState}</span>
                  </div>
                  <p className="text-xs text-slate-500 dark:text-slate-400">{row.note}</p>
                </div>
              ))}
              {readiness.length === 0 && <p className="text-sm text-slate-500">No readiness data yet.</p>}
            </div>
          </section>
        </div>
      )}

      {tab === 'analysis' && (
        <div className="space-y-3">
          <section className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900/60">
            <div className="flex flex-wrap items-center gap-3">
              <label className="text-sm">
                <span className="mr-2 text-slate-600 dark:text-slate-400">Result</span>
                <select
                  value={selectedResult ?? ''}
                  onChange={(event) => event.target.value && void loadPeriods(event.target.value)}
                  className="max-w-md rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                >
                  <option value="">Choose a finished result</option>
                  {rows.map((row) => (
                    <option key={row.resultId} value={row.resultId}>
                      {row.strategy} · {row.pair}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-sm">
                <span className="mr-2 text-slate-600 dark:text-slate-400">Period</span>
                <select
                  value={period}
                  onChange={(event) => {
                    const next = event.target.value as 'quarter' | 'half_year';
                    setPeriod(next);
                    if (selectedResult) {
                      researchApi.getPeriods(selectedResult, next).then((data) => setPeriods(data.rows)).catch(() => undefined);
                    }
                  }}
                  className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-800"
                >
                  <option value="half_year">Half-year</option>
                  <option value="quarter">Quarter</option>
                </select>
              </label>
              <button
                type="button"
                onClick={() => researchApi.getResultRows().then((data) => setRows(data.rows))}
                className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700"
              >
                Reload saved results
              </button>
            </div>
            <table className="mt-3 min-w-full text-xs">
              <thead className="bg-slate-50 dark:bg-slate-900">
                <tr>
                  <th className="px-2 py-1.5 text-left">Period</th>
                  <th className="px-2 py-1.5 text-left">Trades</th>
                  <th className="px-2 py-1.5 text-left">Win %</th>
                  <th className="px-2 py-1.5 text-left">Profit factor</th>
                  <th className="px-2 py-1.5 text-left">Net R</th>
                </tr>
              </thead>
              <tbody>
                {periods.map((row) => (
                  <tr key={row.period} className="border-b border-slate-100 dark:border-slate-800/60">
                    <td className="px-2 py-1.5">{row.period}</td>
                    <td className="px-2 py-1.5">{row.trades}</td>
                    <td className="px-2 py-1.5">{row.winRate}%</td>
                    <td className="px-2 py-1.5">{row.profitFactor ?? '—'}</td>
                    <td className="px-2 py-1.5">{row.netR}</td>
                  </tr>
                ))}
                {periods.length === 0 && (
                  <tr><td colSpan={5} className="px-2 py-3 text-center text-slate-500">Pick a result to see its periods.</td></tr>
                )}
              </tbody>
            </table>
          </section>

          <section className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900/60">
            <h2 className="mb-2 font-semibold">Settings heatmap</h2>
            <p className="mb-2 text-xs text-slate-500">Average profit factor per setting value. Green is above 1, red is below 1.</p>
            <div className="space-y-3">
              {heatmap.map((row) => (
                <div key={row.setting}>
                  <div className="text-xs font-medium">{row.setting}</div>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {row.values.map((cell) => {
                      const tint =
                        cell.averageProfitFactor >= 1.2
                          ? 'bg-emerald-500/70'
                          : cell.averageProfitFactor >= 1
                          ? 'bg-emerald-300/60'
                          : 'bg-red-400/60';
                      return (
                        <div key={cell.value} className={`rounded px-2 py-1 text-[11px] ${tint}`} title={`${cell.runs} run(s)`}>
                          {cell.value}: {cell.averageProfitFactor}
                        </div>
                      );
                    })}
                  </div>
                </div>
              ))}
              {heatmap.length === 0 && <p className="text-sm text-slate-500">Run some tests with different settings to fill this grid.</p>}
            </div>
          </section>
        </div>
      )}

      {tab === 'settings' && (
        <div className="space-y-3">
          <section className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900/60">
            <h2 className="font-semibold">Pairs each strategy is designed for</h2>
            <p className="mb-2 text-xs text-slate-500">
              Edit the JSON and save. Use ["any"] to mean every instrument. This is the config used by the
              “only designed pairs” mode.
            </p>
            <textarea
              value={pairDraft}
              onChange={(event) => setPairDraft(event.target.value)}
              rows={14}
              spellCheck={false}
              className="w-full rounded-lg border border-slate-300 bg-slate-50 p-2 font-mono text-xs dark:border-slate-700 dark:bg-slate-950"
            />
            <div className="mt-2 flex gap-2">
              <button type="button" onClick={savePairs} className="rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-semibold text-white">
                Save pair table
              </button>
              <button
                type="button"
                onClick={() => setPairDraft(JSON.stringify(pairTable, null, 2))}
                className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700"
              >
                Revert changes
              </button>
            </div>
          </section>

          <section className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900/60">
            <h2 className="font-semibold">Run-finished alerts</h2>
            <p className="mt-1 text-xs text-slate-500">
              Method: {alerts?.method ?? 'checking…'}. Configured: WhatsApp {alerts?.whatsapp ? 'yes' : 'no'},
              email {alerts?.email ? 'yes' : 'no'}. Missing settings simply means alerts are off.
            </p>
            <button
              type="button"
              onClick={() => researchApi.testAlert().then((result) => setNotice(JSON.stringify(result))).catch((err) => setError(err.message))}
              className="mt-2 rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700"
            >
              Send test alert
            </button>
          </section>

          <section className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900/60">
            <h2 className="font-semibold">Nightly data refresh</h2>
            <p className="mt-1 text-xs text-slate-500">
              Runs daily at {nightly?.hourUtc ?? 2}:00 UTC. Last run: {nightly?.lastRun ?? 'not yet'} —
              {nightly?.lastResult ?? 'no result'}. This uses the backend’s normal candle refresh.
            </p>
            <button
              type="button"
              onClick={() => researchApi.startNightly().then((result) => setNightly(result as typeof nightly)).catch((err) => setError(err.message))}
              className="mt-2 rounded-lg border border-slate-300 px-3 py-1.5 text-sm dark:border-slate-700"
            >
              Start nightly refresh
            </button>
          </section>

          <section className="rounded-xl border border-slate-200 bg-white p-4 text-sm dark:border-slate-800 dark:bg-slate-900/60">
            <h2 className="font-semibold">What the numbers mean</h2>
            <dl className="mt-2 space-y-1 text-xs text-slate-600 dark:text-slate-400">
              {Object.entries(METRIC_HELP).map(([key, text]) => (
                <div key={key}>
                  <dt className="inline font-semibold text-slate-800 dark:text-slate-200">{key}: </dt>
                  <dd className="inline">{text}</dd>
                </div>
              ))}
            </dl>
          </section>
        </div>
      )}
    </div>
  );
}
