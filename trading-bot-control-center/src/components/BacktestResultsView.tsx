import { memo, useEffect, useMemo, useState } from 'react';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ComposedChart,
  Legend,
  Line,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
  ZAxis,
} from 'recharts';
import { AlertTriangle, Download, Printer } from 'lucide-react';
import type {
  BacktestResult,
  ConditionBreakdownItem,
  JournalTrade,
  PooledBacktestResult,
} from '../types';
import { GradeBadge } from './GradeBadge';
import { useAppContext } from './AppContext';
import { TradeInspector } from './TradeInspector';
import {
  downloadFullBacktestJson,
  printBacktestReport,
} from '../utils/backtestExports';
import { api } from '../services/api';
import {
  exportTradesToCsv,
  formatCurrency,
  formatDateTime,
  formatDuration,
  formatPairPrice,
} from '../utils/formatters';

type ResultsTab =
  | 'overview'
  | 'conditions'
  | 'sltp'
  | 'maemfe'
  | 'grades'
  | 'robustness'
  | 'trades';

type ConditionDimension =
  | 'byVolatility'
  | 'byStructure'
  | 'bySession'
  | 'byDayOfWeek'
  | 'byTimeOfDay'
  | 'byWeek'
  | 'byMonth';

const TABS: Array<{ id: ResultsTab; label: string }> = [
  { id: 'overview', label: 'Overview' },
  { id: 'conditions', label: 'Market Conditions' },
  { id: 'sltp', label: 'SL/TP Optimizer' },
  { id: 'maemfe', label: 'MAE/MFE' },
  { id: 'grades', label: 'Setup Grades' },
  { id: 'robustness', label: 'Robustness' },
  { id: 'trades', label: 'Trades' },
];

const CONDITION_DIMENSIONS: Array<{ key: ConditionDimension; label: string }> = [
  { key: 'byVolatility', label: 'Volatility Regime' },
  { key: 'byStructure', label: 'Trend vs Range' },
  { key: 'bySession', label: 'Session' },
  { key: 'byDayOfWeek', label: 'Day of Week' },
  { key: 'byTimeOfDay', label: 'Time of Day' },
  { key: 'byWeek', label: 'Week of Month' },
  { key: 'byMonth', label: 'Month' },
];

export const BacktestResultsView = memo(function BacktestResultsView({
  result,
}: {
  result: BacktestResult;
}) {
  const { theme } = useAppContext();
  const isDark = theme === 'dark';

  const chartPalette = {
    grid: isDark ? '#1E293B' : '#E2E8F0',
    axisStroke: isDark ? '#64748B' : '#94A3B8',
    tickFill: isDark ? '#94A3B8' : '#475569',
    tooltipBg: isDark ? '#0E141F' : '#FFFFFF',
    tooltipBorder: isDark ? '#334155' : '#CBD5E1',
    tooltipText: isDark ? '#F1F5F9' : '#0F172A',
  };

  const [activeTab, setActiveTab] = useState<ResultsTab>('overview');
  const [conditionDim, setConditionDim] = useState<ConditionDimension>('byVolatility');
  const [heatmapMetric, setHeatmapMetric] = useState<'expectancyR' | 'netReturnPercent' | 'profitFactor'>('expectancyR');
  const [tradePage, setTradePage] = useState(1);
  const [selectedTradeId, setSelectedTradeId] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportMessage, setExportMessage] = useState<string | null>(null);

  const currency = result.config.currency;
  const ov = result.overview;
  const factorRecommendation = result.acsFactorRecommendation;
  const afterExitAnalysis = result.afterExitAnalysis ?? [];
  const selectedTradeIndex = result.trades.findIndex((trade) => trade.id === selectedTradeId);
  const selectedTrade: JournalTrade | null =
    selectedTradeIndex >= 0 ? result.trades[selectedTradeIndex] : null;
  const { winningMaeMfe, losingMaeMfe } = useMemo(() => ({
    winningMaeMfe: result.maeMfe.filter((point) => point.outcome === 'win'),
    losingMaeMfe: result.maeMfe.filter((point) => point.outcome === 'loss'),
  }), [result.maeMfe]);

  useEffect(() => {
    setSelectedTradeId(null);
  }, [result.id]);

  return (
    <div className="space-y-5">
      {/* Result Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] px-5 py-4">
        <div>
          <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">{result.name}</h2>
          <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
            {result.strategyName} · {result.config.pairs.join(', ')} · {result.config.timeframe} · {result.config.historyLength} · Risk {result.config.riskPerTradePercent}%
          </p>
        </div>
        <div className="flex flex-wrap items-center justify-end gap-3">
          <div className="flex items-center gap-6 text-right">
            <div>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">Net Profit</p>
              <p
                className={`font-mono text-sm font-bold tabular-nums ${
                  ov.netProfit >= 0
                    ? 'text-emerald-600 dark:text-emerald-400'
                    : 'text-red-600 dark:text-red-400'
                }`}
              >
                {formatCurrency(ov.netProfit, currency, { signed: true })} ({ov.netReturnPercent >= 0 ? '+' : ''}
                {ov.netReturnPercent.toFixed(1)}%)
              </p>
            </div>
            <div>
              <p className="text-[11px] text-slate-500 dark:text-slate-400">Expectancy</p>
              <p
                className={`font-mono text-sm font-bold tabular-nums ${
                  ov.expectancyR >= 0
                    ? 'text-emerald-600 dark:text-emerald-400'
                    : 'text-red-600 dark:text-red-400'
                }`}
              >
                {ov.expectancyR >= 0 ? '+' : ''}
                {ov.expectancyR.toFixed(2)}R
              </p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                setExportError(null);
                setExportMessage(null);
                const reportWindow = window.open('', '_blank');
                if (!reportWindow) {
                  setExportError('The report window was blocked. Allow pop-ups and try again.');
                  return;
                }
                void api.getFullBacktestExport(result.id).then((fullExport) => {
                  printBacktestReport(result, fullExport.fullRunSettings, reportWindow);
                }).catch((error) => {
                  reportWindow.close();
                  setExportError(error instanceof Error ? error.message : 'Could not prepare the PDF report.');
                });
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-800 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:hover:bg-slate-700 whitespace-nowrap"
            >
              <Printer className="h-3.5 w-3.5" />
              Export PDF
            </button>
            <button
              type="button"
              onClick={() => {
                setExportError(null);
                setExportMessage(null);
                void api.getFullBacktestExport(result.id).then((fullExport) => {
                  const parts = downloadFullBacktestJson(fullExport, result.id);
                  setExportMessage(
                    parts > 1
                      ? `The full export exceeded 8 MB and was downloaded as ${parts} numbered parts. Keep them together.`
                      : 'Full JSON export downloaded. It includes analysis and trades, but not candles.'
                  );
                }).catch((error) => {
                  setExportError(error instanceof Error ? error.message : 'Could not download the full JSON export.');
                });
              }}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-800 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:hover:bg-slate-700 whitespace-nowrap"
            >
              <Download className="h-3.5 w-3.5" />
              Export full JSON
            </button>
          </div>
        </div>
      </div>

      {exportError && (
        <p role="alert" className="text-xs text-red-600 dark:text-red-400">
          {exportError}
        </p>
      )}
      {exportMessage && (
        <p role="status" className="text-xs text-slate-500 dark:text-slate-400">
          {exportMessage}
        </p>
      )}

      {result.prototypeStatus === 'unverified' && (
        <div
          role="alert"
          className="flex gap-3 rounded-xl border border-amber-500/40 bg-amber-500/10 px-4 py-3 text-sm text-amber-900 dark:text-amber-200"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
          <div>
            <p className="font-semibold">Prototype results — unverified; do not treat as proven performance.</p>
            {result.assumptions && (
              <ul className="mt-1 list-disc space-y-0.5 pl-4 text-xs">
                {result.assumptions.map((assumption) => <li key={assumption}>{assumption}</li>)}
              </ul>
            )}
          </div>
        </div>
      )}

      {/* Tabs Navigation */}
      <div className="flex items-center gap-1 overflow-x-auto rounded-xl border border-slate-200 bg-slate-100 dark:border-slate-800/90 dark:bg-[#0B0F17] p-1.5">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() => setActiveTab(t.id)}
            className={`rounded-lg px-3.5 py-2 text-xs font-medium transition-colors whitespace-nowrap shrink-0 ${
              activeTab === t.id
                ? 'bg-blue-600 text-white shadow-xs'
                : 'text-slate-600 hover:bg-white hover:text-slate-900 dark:text-slate-400 dark:hover:bg-slate-800/70 dark:hover:text-slate-100'
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {/* Tab Content */}
      {activeTab === 'overview' && (
        <div className="space-y-6">
          {/* Metrics Grid */}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <MetricBox label="Wins / Losses" value={`${ov.wins} / ${ov.losses}`} />
            <MetricBox label="Win Rate" value={`${ov.winRate.toFixed(1)}%`} />
            <MetricBox
              label="Net Profit"
              value={formatCurrency(ov.netProfit, currency, { signed: true })}
              tone={ov.netProfit >= 0 ? 'profit' : 'loss'}
            />
            <MetricBox
              label="Expectancy"
              value={`${ov.expectancyR >= 0 ? '+' : ''}${ov.expectancyR.toFixed(2)}R`}
              tone={ov.expectancyR >= 0 ? 'profit' : 'loss'}
            />
            <MetricBox label="Profit Factor" value={ov.profitFactor.toFixed(2)} />
            <MetricBox label="Sharpe Ratio" value={ov.sharpeRatio.toFixed(2)} />
            <MetricBox
              label="Avg Win"
              value={formatCurrency(ov.avgWin, currency, { signed: true })}
              tone="profit"
            />
            <MetricBox
              label="Avg Loss"
              value={formatCurrency(ov.avgLoss, currency)}
              tone="loss"
            />
            <MetricBox
              label="Max Drawdown"
              value={`-${ov.maxDrawdownPercent.toFixed(2)}%`}
              tone="loss"
              subtext={formatCurrency(-ov.maxDrawdownAmount, currency)}
            />
            <MetricBox
              label="Longest Losing Streak"
              value={`${ov.longestLosingStreak} trades`}
            />
            <MetricBox label="Recovery Time" value={`${ov.recoveryTimeDays} days`} />
            <MetricBox
              label="Final Balance"
              value={formatCurrency(ov.finalBalance, currency)}
            />
          </div>

          {/* Equity Curve */}
          <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 mb-4">
              Simulated Equity Curve
            </h3>
            <div className="h-72 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={ov.equityCurve} margin={{ top: 8, right: 12, left: 4, bottom: 0 }}>
                  <defs>
                    <linearGradient id="btEqGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="#10B981" stopOpacity={0.3} />
                      <stop offset="95%" stopColor="#10B981" stopOpacity={0} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke={chartPalette.grid} strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="date" stroke={chartPalette.axisStroke} tick={{ fill: chartPalette.tickFill, fontSize: 11 }} minTickGap={24} />
                  <YAxis
                    stroke={chartPalette.axisStroke}
                    tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                    domain={['auto', 'auto']}
                    tickFormatter={(v) => `${(Number(v) / 1000).toFixed(0)}k`}
                    width={52}
                  />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: chartPalette.tooltipBg,
                      borderColor: chartPalette.tooltipBorder,
                      color: chartPalette.tooltipText,
                      borderRadius: '8px',
                      fontSize: '12px',
                    }}
                    formatter={(val) => [formatCurrency(Number(val ?? 0), currency), 'Equity']}
                  />
                  <Area type="monotone" dataKey="equity" stroke="#10B981" strokeWidth={2} fill="url(#btEqGrad)" />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          </div>

          {/* Drawdown Curve */}
          <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 mb-4">
              Underwater Drawdown (%)
            </h3>
            <div className="h-52 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={ov.equityCurve} margin={{ top: 8, right: 12, left: 4, bottom: 0 }}>
                  <defs>
                    <linearGradient id="btDdGrad" x1="0" y1="0" x2="0" y2="1">
                      <stop offset="5%" stopColor="#EF4444" stopOpacity={0.35} />
                      <stop offset="95%" stopColor="#EF4444" stopOpacity={0.05} />
                    </linearGradient>
                  </defs>
                  <CartesianGrid stroke={chartPalette.grid} strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="date" stroke={chartPalette.axisStroke} tick={{ fill: chartPalette.tickFill, fontSize: 11 }} minTickGap={24} />
                  <YAxis
                    stroke={chartPalette.axisStroke}
                    tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                    tickFormatter={(v) => `${Number(v).toFixed(1)}%`}
                    width={52}
                  />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: chartPalette.tooltipBg,
                      borderColor: chartPalette.tooltipBorder,
                      color: chartPalette.tooltipText,
                      borderRadius: '8px',
                      fontSize: '12px',
                    }}
                    formatter={(val) => [`${Number(val ?? 0).toFixed(2)}%`, 'Drawdown']}
                  />
                  <Area type="monotone" dataKey="drawdownPercent" stroke="#EF4444" strokeWidth={1.75} fill="url(#btDdGrad)" />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          </div>
        </div>
      )}

      {activeTab === 'conditions' && (
        <MarketConditionsTab
          items={result.marketConditions[conditionDim]}
          dimension={conditionDim}
          onChangeDimension={setConditionDim}
          currency={currency}
          chartPalette={chartPalette}
        />
      )}

      {activeTab === 'sltp' && (
        <div className="space-y-6">
          <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                  SL vs TP Optimization Heatmap (ATR Multiples)
                </h3>
                <p className="text-xs text-slate-500 dark:text-slate-400">
                  Rows: Stop-Loss ATR multiple · Columns: Take-Profit ATR multiple
                </p>
              </div>
              <div className="flex items-center gap-1 rounded-lg border border-slate-200 bg-white dark:border-slate-800 dark:bg-[#111824] p-1">
                {(
                  [
                    { key: 'expectancyR', label: 'Expectancy (R)' },
                    { key: 'netReturnPercent', label: 'Return %' },
                    { key: 'profitFactor', label: 'Profit Factor' },
                  ] as const
                ).map((m) => (
                  <button
                    key={m.key}
                    type="button"
                    onClick={() => setHeatmapMetric(m.key)}
                    className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors whitespace-nowrap ${
                      heatmapMetric === m.key
                        ? 'bg-slate-200 text-slate-900 dark:bg-slate-800 dark:text-slate-100'
                        : 'text-slate-500 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
                    }`}
                  >
                    {m.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-xs">
                <thead>
                  <tr>
                    <th className="p-2 text-left font-medium text-slate-500 dark:text-slate-400 border-b border-slate-200 dark:border-slate-800">
                      SL \ TP
                    </th>
                    {result.slTpOptimizer.tpMultiples.map((tp) => (
                      <th
                        key={tp}
                        className="p-2 text-center font-mono font-semibold text-slate-700 dark:text-slate-300 border-b border-slate-200 dark:border-slate-800"
                      >
                        {tp.toFixed(1)}x ATR
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {result.slTpOptimizer.slMultiples.map((sl) => (
                    <tr key={sl}>
                      <td className="p-2 font-mono font-semibold text-slate-700 dark:text-slate-300 border-r border-slate-200 dark:border-slate-800 whitespace-nowrap">
                        {sl.toFixed(2)}x ATR
                      </td>
                      {result.slTpOptimizer.tpMultiples.map((tp) => {
                        const cell = result.slTpOptimizer.cells.find(
                          (c) => c.slAtrMultiple === sl && c.tpAtrMultiple === tp
                        );
                        if (!cell) return <td key={tp} className="p-2" />;
                        const val = cell[heatmapMetric];
                        const isPositive =
                          heatmapMetric === 'profitFactor' ? val >= 1.0 : val >= 0;
                        const intensity =
                          heatmapMetric === 'expectancyR'
                            ? Math.min(isDark ? 0.65 : 0.38, Math.max(0.08, Math.abs(val) * 0.9))
                            : heatmapMetric === 'netReturnPercent'
                            ? Math.min(isDark ? 0.65 : 0.38, Math.max(0.08, Math.abs(val) / 80))
                            : Math.min(isDark ? 0.65 : 0.38, Math.max(0.08, Math.abs(val - 1) * 0.65));
                        const bgColor = isPositive
                          ? `rgba(16, 185, 129, ${intensity})`
                          : `rgba(239, 68, 68, ${intensity})`;

                        return (
                          <td
                            key={tp}
                            className="p-2.5 text-center font-mono tabular-nums border border-slate-200 dark:border-slate-900/80"
                            style={{ backgroundColor: bgColor }}
                            title={`SL ${sl}x / TP ${tp}x · WR ${cell.winRate}% · PF ${cell.profitFactor}`}
                          >
                            <div className="font-semibold text-slate-900 dark:text-slate-100">
                              {heatmapMetric === 'expectancyR'
                                ? `${val >= 0 ? '+' : ''}${val.toFixed(2)}R`
                                : heatmapMetric === 'netReturnPercent'
                                ? `${val >= 0 ? '+' : ''}${val.toFixed(1)}%`
                                : val.toFixed(2)}
                            </div>
                            <div className="text-[10px] text-slate-700 dark:text-slate-300/80">
                              WR {cell.winRate.toFixed(0)}%
                            </div>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* Optimal SL/TP by Volatility Level */}
          <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 mb-3">
              Optimal SL / TP by Volatility Regime
            </h3>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead>
                  <tr className="border-b border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400">
                    <th className="py-2 pr-4 font-medium">Volatility Level</th>
                    <th className="py-2 px-3 font-medium text-right">Best SL (ATR)</th>
                    <th className="py-2 px-3 font-medium text-right">Best TP (ATR)</th>
                    <th className="py-2 px-3 font-medium text-right">Expectancy (R)</th>
                    <th className="py-2 px-3 font-medium text-right">Win Rate</th>
                    <th className="py-2 px-3 font-medium text-right">Net Return</th>
                    <th className="py-2 pl-3 font-medium text-right">Trades</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-200 dark:divide-slate-800/70">
                  {result.slTpOptimizer.optimalByVolatility.map((row) => (
                    <tr key={row.volatilityRegime}>
                      <td className="py-2.5 pr-4 font-medium text-slate-900 dark:text-slate-100">
                        {row.volatilityRegime}
                      </td>
                      <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-700 dark:text-slate-200">
                        {row.bestSlAtr.toFixed(2)}x
                      </td>
                      <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-700 dark:text-slate-200">
                        {row.bestTpAtr.toFixed(2)}x
                      </td>
                      <td
                        className={`py-2.5 px-3 text-right font-mono font-semibold tabular-nums ${
                          row.expectancyR >= 0
                            ? 'text-emerald-600 dark:text-emerald-400'
                            : 'text-red-600 dark:text-red-400'
                        }`}
                      >
                        {row.expectancyR >= 0 ? '+' : ''}
                        {row.expectancyR.toFixed(2)}R
                      </td>
                      <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-700 dark:text-slate-200">
                        {row.winRate.toFixed(1)}%
                      </td>
                      <td
                        className={`py-2.5 px-3 text-right font-mono font-semibold tabular-nums ${
                          row.netReturnPercent >= 0
                            ? 'text-emerald-600 dark:text-emerald-400'
                            : 'text-red-600 dark:text-red-400'
                        }`}
                      >
                        {row.netReturnPercent >= 0 ? '+' : ''}
                        {row.netReturnPercent.toFixed(1)}%
                      </td>
                      <td className="py-2.5 pl-3 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">
                        <span className="inline-flex items-center gap-1.5">
                          {row.trades < 20 && (
                            <AlertTriangle
                              className="h-3.5 w-3.5 text-amber-500 dark:text-amber-400"
                              aria-label="Low sample size"
                            />
                          )}
                          {row.trades}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
          <AcsFactorPanel analysis={factorRecommendation} />
        </div>
      )}

      {activeTab === 'maemfe' && (
        <div className="space-y-6">
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
              MAE (Max Adverse Excursion) vs Final R
            </h3>
            <p className="mt-0.5 mb-4 text-xs text-slate-500 dark:text-slate-400">
              Shows how far trades went against entry (in R) before closing.
            </p>
            <div className="h-72 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ScatterChart margin={{ top: 10, right: 16, bottom: 10, left: 0 }}>
                  <CartesianGrid stroke={chartPalette.grid} strokeDasharray="3 3" />
                  <XAxis
                    type="number"
                    dataKey="maeR"
                    name="MAE (R)"
                    stroke={chartPalette.axisStroke}
                    tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                    unit="R"
                  />
                  <YAxis
                    type="number"
                    dataKey="rMultiple"
                    name="Final R"
                    stroke={chartPalette.axisStroke}
                    tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                    unit="R"
                  />
                  <ZAxis range={[36, 36]} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: chartPalette.tooltipBg,
                      borderColor: chartPalette.tooltipBorder,
                      color: chartPalette.tooltipText,
                      borderRadius: '8px',
                      fontSize: '12px',
                    }}
                  />
                  <Legend />
                  <Scatter
                    name="Winning Trades"
                    data={winningMaeMfe}
                    fill="#10B981"
                  />
                  <Scatter
                    name="Losing Trades"
                    data={losingMaeMfe}
                    fill="#EF4444"
                  />
                </ScatterChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
              MFE (Max Favourable Excursion) vs Final R
            </h3>
            <p className="mt-0.5 mb-4 text-xs text-slate-500 dark:text-slate-400">
              Reveals unrealized profit potential captured vs left on the table.
            </p>
            <div className="h-72 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ScatterChart margin={{ top: 10, right: 16, bottom: 10, left: 0 }}>
                  <CartesianGrid stroke={chartPalette.grid} strokeDasharray="3 3" />
                  <XAxis
                    type="number"
                    dataKey="mfeR"
                    name="MFE (R)"
                    stroke={chartPalette.axisStroke}
                    tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                    unit="R"
                  />
                  <YAxis
                    type="number"
                    dataKey="rMultiple"
                    name="Final R"
                    stroke={chartPalette.axisStroke}
                    tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                    unit="R"
                  />
                  <ZAxis range={[36, 36]} />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: chartPalette.tooltipBg,
                      borderColor: chartPalette.tooltipBorder,
                      color: chartPalette.tooltipText,
                      borderRadius: '8px',
                      fontSize: '12px',
                    }}
                  />
                  <Legend />
                  <Scatter
                    name="Winning Trades"
                    data={winningMaeMfe}
                    fill="#10B981"
                  />
                  <Scatter
                    name="Losing Trades"
                    data={losingMaeMfe}
                    fill="#EF4444"
                  />
                </ScatterChart>
              </ResponsiveContainer>
            </div>
          </div>
        </div>
        <div className="rounded-xl border border-amber-200 bg-slate-50 p-5 dark:border-slate-800/90 dark:bg-[#0B0F17]">
          <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
            Hindsight analysis · after exit
          </h3>
          <p className="mt-1 text-[10px] text-slate-500 dark:text-slate-400">
            Display-only review of the next candles after each exit. It never changes a signal, trade size,
            stop, target, or result. Favorable movement is measured in the trade’s ACS units.
          </p>
          {afterExitAnalysis.length > 0 ? (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left text-[10px]">
                <thead>
                  <tr className="text-slate-600 dark:text-slate-300">
                    <th className="p-2">
                      Trade
                      <span className="block font-normal text-slate-400">saved trade ID</span>
                    </th>
                    <th className="p-2">
                      Exit
                      <span className="block font-normal text-slate-400">reason recorded by simulator</span>
                    </th>
                    <th className="p-2 text-right">
                      Candles
                      <span className="block font-normal text-slate-400">checked / requested</span>
                    </th>
                    <th className="p-2 text-right">
                      Original target later hit?
                      <span className="block font-normal text-slate-400">only applies after a stop</span>
                    </th>
                    <th className="p-2 text-right">
                      Favorable move
                      <span className="block font-normal text-slate-400">ACS units after exit</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {afterExitAnalysis.map((point) => (
                    <tr
                      key={point.tradeId}
                      className="border-t border-slate-200 dark:border-slate-800"
                    >
                      <td className="p-2 font-mono text-slate-700 dark:text-slate-200">{point.tradeId}</td>
                      <td className="p-2 text-slate-600 dark:text-slate-300">{point.exitReason}</td>
                      <td className="p-2 text-right font-mono">
                        {point.candlesObserved} / {point.candlesRequested}
                      </td>
                      <td className="p-2 text-right">
                        {point.originalTargetReachedAfterStop === null
                          ? '—'
                          : point.originalTargetReachedAfterStop
                          ? 'Yes'
                          : 'No'}
                      </td>
                      <td className="p-2 text-right font-mono">
                        {point.favorableMoveAcs === null
                          ? 'Unavailable'
                          : `${point.favorableMoveAcs.toFixed(2)} ACS`}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="mt-3 text-xs text-slate-500 dark:text-slate-400">
              No after-exit candles are available for this result.
            </p>
          )}
        </div>
        </div>
      )}

      {activeTab === 'grades' && (
        <div className="space-y-6">
          <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 mb-4">
              Expectancy (R) &amp; Win Rate by Setup Grade
            </h3>
            <div className="h-72 w-full">
              <ResponsiveContainer width="100%" height="100%">
                <ComposedChart data={result.setupGrades} margin={{ top: 10, right: 16, left: 0, bottom: 0 }}>
                  <CartesianGrid stroke={chartPalette.grid} strokeDasharray="3 3" vertical={false} />
                  <XAxis dataKey="grade" stroke={chartPalette.axisStroke} tick={{ fill: chartPalette.tickFill, fontSize: 12 }} />
                  <YAxis
                    yAxisId="left"
                    stroke={chartPalette.axisStroke}
                    tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                    tickFormatter={(v) => `${v}R`}
                  />
                  <YAxis
                    yAxisId="right"
                    orientation="right"
                    stroke={chartPalette.axisStroke}
                    tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                    tickFormatter={(v) => `${v}%`}
                  />
                  <Tooltip
                    contentStyle={{
                      backgroundColor: chartPalette.tooltipBg,
                      borderColor: chartPalette.tooltipBorder,
                      color: chartPalette.tooltipText,
                      borderRadius: '8px',
                      fontSize: '12px',
                    }}
                  />
                  <Legend />
                  <Bar yAxisId="left" dataKey="expectancyR" name="Expectancy (R)" radius={[4, 4, 0, 0]}>
                    {result.setupGrades.map((entry) => (
                      <Cell
                        key={entry.grade}
                        fill={entry.expectancyR >= 0 ? '#10B981' : '#EF4444'}
                      />
                    ))}
                  </Bar>
                  <Line
                    yAxisId="right"
                    type="monotone"
                    dataKey="winRate"
                    name="Win Rate (%)"
                    stroke="#3B82F6"
                    strokeWidth={2}
                  />
                </ComposedChart>
              </ResponsiveContainer>
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400">
                  <th className="py-2 pr-4 font-medium">Setup Grade</th>
                  <th className="py-2 px-3 font-medium text-right">Trades</th>
                  <th className="py-2 px-3 font-medium text-right">Wins</th>
                  <th className="py-2 px-3 font-medium text-right">Win Rate</th>
                  <th className="py-2 px-3 font-medium text-right">Expectancy (R)</th>
                  <th className="py-2 px-3 font-medium text-right">Profit Factor</th>
                  <th className="py-2 pl-3 font-medium text-right">Net Profit</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800/70">
                {result.setupGrades.map((g) => (
                  <tr key={g.grade}>
                    <td className="py-2.5 pr-4">
                      <GradeBadge grade={g.grade} />
                    </td>
                    <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-800 dark:text-slate-200">
                      <span className="inline-flex items-center gap-1.5">
                        {g.trades < 20 && (
                          <AlertTriangle
                            className="h-3.5 w-3.5 text-amber-500 dark:text-amber-400"
                            aria-label="Low sample size"
                          />
                        )}
                        {g.trades}
                      </span>
                    </td>
                    <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">
                      {g.wins}
                    </td>
                    <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-800 dark:text-slate-200">
                      {g.winRate.toFixed(1)}%
                    </td>
                    <td
                      className={`py-2.5 px-3 text-right font-mono font-semibold tabular-nums ${
                        g.expectancyR >= 0
                          ? 'text-emerald-600 dark:text-emerald-400'
                          : 'text-red-600 dark:text-red-400'
                      }`}
                    >
                      {g.expectancyR >= 0 ? '+' : ''}
                      {g.expectancyR.toFixed(2)}R
                    </td>
                    <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-800 dark:text-slate-200">
                      {g.profitFactor.toFixed(2)}
                    </td>
                    <td
                      className={`py-2.5 pl-3 text-right font-mono font-semibold tabular-nums ${
                        g.netProfit >= 0
                          ? 'text-emerald-600 dark:text-emerald-400'
                          : 'text-red-600 dark:text-red-400'
                      }`}
                    >
                      {formatCurrency(g.netProfit, currency, { signed: true })}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {activeTab === 'robustness' && (
        <div className="space-y-6">
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
            <MetricBox
              label="Parameter Stability Rating"
              value={result.robustness.overallStabilityLabel}
              tone={result.robustness.overallStabilityLabel === 'Robust' ? 'profit' : 'neutral'}
            />
            <MetricBox
              label="Monte Carlo 95th Pct Max DD"
              value={`-${result.robustness.monteCarloMaxDd95Percent.toFixed(1)}%`}
              tone="loss"
            />
            <MetricBox
              label="Risk of Ruin (50% DD)"
              value={`${result.robustness.monteCarloRuinProbabilityPercent.toFixed(1)}%`}
            />
          </div>

          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            {/* Walk-Forward In-Sample vs Out-of-Sample */}
            <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
              <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 mb-4">
                Walk-Forward Analysis (In-Sample vs Out-of-Sample %)
              </h3>
              <div className="h-72 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={result.robustness.walkForwardFolds}>
                    <CartesianGrid stroke={chartPalette.grid} strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="fold" stroke={chartPalette.axisStroke} tick={{ fill: chartPalette.tickFill, fontSize: 11 }} />
                    <YAxis
                      stroke={chartPalette.axisStroke}
                      tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                      tickFormatter={(v) => `${v}%`}
                    />
                    <Tooltip
                      contentStyle={{
                        backgroundColor: chartPalette.tooltipBg,
                        borderColor: chartPalette.tooltipBorder,
                        color: chartPalette.tooltipText,
                        borderRadius: '8px',
                        fontSize: '12px',
                      }}
                    />
                    <Legend />
                    <Bar dataKey="inSampleReturnPercent" name="In-Sample %" fill="#3B82F6" radius={[4, 4, 0, 0]} />
                    <Bar dataKey="outOfSampleReturnPercent" name="Out-of-Sample %" fill="#10B981" radius={[4, 4, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>

            {/* Monte Carlo Percentile Drawdown */}
            <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
              <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 mb-4">
                Monte Carlo Drawdown Range (50th vs 95th Percentile)
              </h3>
              <div className="h-72 w-full">
                <ResponsiveContainer width="100%" height="100%">
                  <AreaChart data={result.robustness.monteCarloDistribution}>
                    <CartesianGrid stroke={chartPalette.grid} strokeDasharray="3 3" vertical={false} />
                    <XAxis
                      dataKey="tradeIndex"
                      stroke={chartPalette.axisStroke}
                      tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                      tickFormatter={(v) => `T${v}`}
                    />
                    <YAxis
                      stroke={chartPalette.axisStroke}
                      tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                      tickFormatter={(v) => `${v}%`}
                    />
                    <Tooltip
                      contentStyle={{
                        backgroundColor: chartPalette.tooltipBg,
                        borderColor: chartPalette.tooltipBorder,
                        color: chartPalette.tooltipText,
                        borderRadius: '8px',
                        fontSize: '12px',
                      }}
                      formatter={(val, name) => [`${Number(val ?? 0).toFixed(1)}%`, String(name ?? '')]}
                    />
                    <Legend />
                    <Area
                      type="monotone"
                      dataKey="drawdownP50"
                      name="Median Drawdown (P50)"
                      stroke="#F59E0B"
                      fill="#F59E0B"
                      fillOpacity={0.18}
                    />
                    <Area
                      type="monotone"
                      dataKey="drawdownP95"
                      name="Worst-Case Drawdown (P95)"
                      stroke="#EF4444"
                      fill="#EF4444"
                      fillOpacity={0.22}
                    />
                  </AreaChart>
                </ResponsiveContainer>
              </div>
            </div>
          </div>

          {/* Parameter Stability Table */}
          <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5 overflow-x-auto">
            <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 mb-3">
              Parameter Stability Indicators
            </h3>
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400">
                  <th className="py-2 pr-4 font-medium">Parameter</th>
                  <th className="py-2 px-3 font-medium">Optimal Plateau</th>
                  <th className="py-2 px-3 font-medium">Sensitivity</th>
                  <th className="py-2 pl-3 font-medium text-right">Stability Score</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800/70">
                {result.robustness.parameterStability.map((p) => (
                  <tr key={p.parameterName}>
                    <td className="py-2.5 pr-4 font-medium text-slate-800 dark:text-slate-200">{p.parameterName}</td>
                    <td className="py-2.5 px-3 font-mono text-slate-600 dark:text-slate-300">{p.optimalRange}</td>
                    <td className="py-2.5 px-3">
                      <span
                        className={`font-medium ${
                          p.sensitivity === 'Low'
                            ? 'text-emerald-600 dark:text-emerald-400'
                            : p.sensitivity === 'Moderate'
                            ? 'text-amber-600 dark:text-amber-400'
                            : 'text-red-600 dark:text-red-400'
                        }`}
                      >
                        {p.sensitivity}
                      </span>
                    </td>
                    <td className="py-2.5 pl-3 text-right font-mono tabular-nums text-slate-900 dark:text-slate-100">
                      {p.stabilityScore} / 100
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {activeTab === 'trades' && (
        <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
                Simulated Backtest Trades ({result.trades.length})
              </h3>
              <p className="text-xs text-slate-500 dark:text-slate-400">
                Chronologically ordered simulated fills including spread, commission, and slippage. Select a row to inspect its candles and recorded details.
              </p>
            </div>
            <button
              type="button"
              onClick={() =>
                exportTradesToCsv(result.trades, `${result.id}-trades.csv`)
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3.5 py-2 text-xs font-medium text-slate-800 hover:bg-slate-100 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100 dark:hover:bg-slate-700 whitespace-nowrap"
            >
              <Download className="h-3.5 w-3.5" />
              Export Simulated Trades
            </button>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead>
                <tr className="border-b border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400 whitespace-nowrap">
                  <th className="py-2 pr-3 font-medium">Opened</th>
                  <th className="py-2 px-2.5 font-medium">Pair</th>
                  <th className="py-2 px-2.5 font-medium">Dir</th>
                  <th className="py-2 px-2.5 font-medium">Grade</th>
                  <th className="py-2 px-2.5 font-medium text-right">Entry</th>
                  <th className="py-2 px-2.5 font-medium text-right">Exit</th>
                  <th className="py-2 px-2.5 font-medium text-right">Lots</th>
                  <th className="py-2 px-2.5 font-medium text-right">P/L</th>
                  <th className="py-2 px-2.5 font-medium text-right">R</th>
                  <th className="py-2 pl-2.5 font-medium text-right">Duration</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-200 dark:divide-slate-800/70">
                {result.trades.slice((tradePage - 1) * 20, tradePage * 20).map((t) => (
                  <tr
                    key={t.id}
                    onClick={() => setSelectedTradeId(t.id)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault();
                        setSelectedTradeId(t.id);
                      }
                    }}
                    tabIndex={0}
                    aria-label={`Inspect ${t.direction === 'BUY' ? 'buy' : 'sell'} trade in ${t.pair}, opened ${formatDateTime(t.openedAt)}`}
                    aria-selected={selectedTradeId === t.id}
                    className={`cursor-pointer hover:bg-slate-100 focus:outline-hidden focus:ring-2 focus:ring-inset focus:ring-blue-500 dark:hover:bg-slate-800/35 ${
                      selectedTradeId === t.id ? 'bg-blue-50 dark:bg-blue-950/30' : ''
                    }`}
                  >
                    <td className="py-2 pr-3 font-mono text-[11px] text-slate-600 dark:text-slate-300 tabular-nums whitespace-nowrap">
                      {formatDateTime(t.openedAt)}
                    </td>
                    <td className="py-2 px-2.5 font-mono font-semibold text-slate-900 dark:text-slate-100">
                      {t.pair}
                    </td>
                    <td className="py-2 px-2.5 font-mono text-[11px] font-semibold">
                      <span
                        className={
                          t.direction === 'BUY'
                            ? 'text-emerald-600 dark:text-emerald-400'
                            : 'text-red-600 dark:text-red-400'
                        }
                      >
                        {t.direction}
                      </span>
                    </td>
                    <td className="py-2 px-2.5">
                      <GradeBadge grade={t.setupGrade} />
                    </td>
                    <td className="py-2 px-2.5 text-right font-mono tabular-nums text-slate-800 dark:text-slate-200">
                      {formatPairPrice(t.entryPrice, t.pair)}
                    </td>
                    <td className="py-2 px-2.5 text-right font-mono tabular-nums text-slate-800 dark:text-slate-200">
                      {formatPairPrice(t.exitPrice, t.pair)}
                    </td>
                    <td className="py-2 px-2.5 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">
                      {t.sizeLots.toFixed(2)}
                    </td>
                    <td
                      className={`py-2 px-2.5 text-right font-mono font-semibold tabular-nums ${
                        t.pnl >= 0
                          ? 'text-emerald-600 dark:text-emerald-400'
                          : 'text-red-600 dark:text-red-400'
                      }`}
                    >
                      {formatCurrency(t.pnl, t.currency, { signed: true })}
                    </td>
                    <td
                      className={`py-2 px-2.5 text-right font-mono tabular-nums ${
                        t.rMultiple >= 0
                          ? 'text-emerald-600 dark:text-emerald-400'
                          : 'text-red-600 dark:text-red-400'
                      }`}
                    >
                      {t.rMultiple >= 0 ? '+' : ''}
                      {t.rMultiple.toFixed(2)}R
                    </td>
                    <td className="py-2 pl-2.5 text-right font-mono text-slate-500 dark:text-slate-400 tabular-nums">
                      {formatDuration(t.durationMinutes)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {selectedTrade && selectedTradeIndex >= 0 && (
            <TradeInspector
              result={result}
              trade={selectedTrade}
              tradeIndex={selectedTradeIndex}
              tradeCount={result.trades.length}
              onSelectTrade={setSelectedTradeId}
              onClose={() => setSelectedTradeId(null)}
            />
          )}

          <div className="flex items-center justify-between pt-2 text-xs text-slate-500 dark:text-slate-400">
            <span>
              Page {tradePage} of {Math.max(1, Math.ceil(result.trades.length / 20))}
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={tradePage <= 1}
                onClick={() => setTradePage((p) => Math.max(1, p - 1))}
                className="rounded-md border border-slate-300 bg-white px-3 py-1 text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 disabled:opacity-40"
              >
                Prev
              </button>
              <button
                type="button"
                disabled={tradePage >= Math.ceil(result.trades.length / 20)}
                onClick={() => setTradePage((p) => p + 1)}
                className="rounded-md border border-slate-300 bg-white px-3 py-1 text-slate-700 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 disabled:opacity-40"
              >
                Next
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
});

function AcsFactorPanel({
  analysis,
}: {
  analysis: BacktestResult['acsFactorRecommendation'];
}) {
  if (!analysis) {
    return (
      <div className="rounded-xl border border-blue-200 bg-white p-5 dark:border-slate-800/90 dark:bg-[#0B0F17]">
        <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
          ACS stop/target factor recommendation
        </h3>
        <p className="mt-1 text-[10px] text-slate-500 dark:text-slate-400">
          No ACS-factor analysis is saved for this older result.
        </p>
      </div>
    );
  }

  return (
    <div className="rounded-xl border border-blue-200 bg-white p-5 dark:border-slate-800/90 dark:bg-[#0B0F17]">
      <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
        ACS stop/target factor recommendation
      </h3>
      <p className="mt-1 text-[10px] text-slate-500 dark:text-slate-400">
        ACS means average candle range (high minus low). Each factor is a multiple of that range,
        not pips. The first 70% of trades chooses settings; the final 30% is a separate check.
      </p>
      <p className="mt-3 text-xs font-semibold text-slate-800 dark:text-slate-100">
        {analysis.recommendationSentence}
      </p>
      <p className="mt-1 text-[10px] text-slate-500 dark:text-slate-400">
        {analysis.confidenceNote}
      </p>
      {analysis.recommendation && (
        <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="rounded-lg bg-slate-100 p-3 dark:bg-[#111824]">
            <p className="text-[10px] text-slate-500 dark:text-slate-400">
              Suggested stop factor · distance from entry in ACS units
            </p>
            <p className="font-mono text-sm font-semibold text-slate-900 dark:text-slate-100">
              {analysis.recommendation.stopFactor.toFixed(2)} ACS
            </p>
          </div>
          <div className="rounded-lg bg-slate-100 p-3 dark:bg-[#111824]">
            <p className="text-[10px] text-slate-500 dark:text-slate-400">
              Suggested target factor · distance from entry in ACS units
            </p>
            <p className="font-mono text-sm font-semibold text-slate-900 dark:text-slate-100">
              {analysis.recommendation.targetFactor.toFixed(2)} ACS
            </p>
          </div>
        </div>
      )}
      <div className="mt-4 overflow-x-auto">
        <table className="w-full border-collapse text-[10px]">
          <thead>
            <tr className="text-left text-slate-600 dark:text-slate-300">
              <th className="p-2">Stop / target<span className="block font-normal text-slate-400">ACS factors</span></th>
              <th className="p-2 text-right">Choose expectancy<span className="block font-normal text-slate-400">first 70%, average R</span></th>
              <th className="p-2 text-right">Choose return<span className="block font-normal text-slate-400">first 70%, summed risk %</span></th>
              <th className="p-2 text-right">Choose trades<span className="block font-normal text-slate-400">usable results</span></th>
              <th className="p-2 text-right">Check expectancy<span className="block font-normal text-slate-400">last 30%, average R</span></th>
              <th className="p-2 text-right">Check return<span className="block font-normal text-slate-400">last 30%, summed risk %</span></th>
              <th className="p-2 text-right">Check trades<span className="block font-normal text-slate-400">usable results</span></th>
              <th className="p-2 text-right">Stable neighbours<span className="block font-normal text-slate-400">nearby pairs positive in both</span></th>
            </tr>
          </thead>
          <tbody>
            {analysis.cells.map((cell) => {
              const selected =
                analysis.recommendation?.stopFactor === cell.stopFactor &&
                analysis.recommendation?.targetFactor === cell.targetFactor;
              return (
                <tr
                  key={`${cell.stopFactor}-${cell.targetFactor}`}
                  className={`border-t border-slate-200 dark:border-slate-800 ${
                    selected ? 'bg-blue-100/70 dark:bg-blue-900/20' : ''
                  }`}
                >
                  <td className="p-2 font-mono">{cell.stopFactor.toFixed(2)} / {cell.targetFactor.toFixed(2)}</td>
                  <td className="p-2 text-right font-mono">{cell.choose ? `${cell.choose.expectancyR.toFixed(2)}R` : '—'}</td>
                  <td className="p-2 text-right font-mono">{cell.choose ? `${cell.choose.netReturnPercent.toFixed(2)}%` : '—'}</td>
                  <td className="p-2 text-right font-mono">{cell.choose?.trades ?? '—'}</td>
                  <td className="p-2 text-right font-mono">{cell.check ? `${cell.check.expectancyR.toFixed(2)}R` : '—'}</td>
                  <td className="p-2 text-right font-mono">{cell.check ? `${cell.check.netReturnPercent.toFixed(2)}%` : '—'}</td>
                  <td className="p-2 text-right font-mono">{cell.check?.trades ?? '—'}</td>
                  <td className="p-2 text-right font-mono">{cell.stableNeighbourCount}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="mt-2 text-[10px] text-slate-500 dark:text-slate-400">
        A factor pair needs positive results in both periods, at least{' '}
        {analysis.minimumCheckTrades ?? 30} check trades, and two nearby pairs that also pass.
        These are replay estimates, not proven results.
      </p>
    </div>
  );
}

function MarketConditionsTab({
  items,
  dimension,
  onChangeDimension,
  currency,
  chartPalette,
}: {
  items: ConditionBreakdownItem[];
  dimension: ConditionDimension;
  onChangeDimension: (d: ConditionDimension) => void;
  currency: BacktestResult['config']['currency'];
  chartPalette: {
    grid: string;
    axisStroke: string;
    tickFill: string;
    tooltipBg: string;
    tooltipBorder: string;
    tooltipText: string;
  };
}) {
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-slate-200 bg-slate-100 dark:border-slate-800/90 dark:bg-[#0B0F17] p-2">
        {CONDITION_DIMENSIONS.map((d) => (
          <button
            key={d.key}
            type="button"
            onClick={() => onChangeDimension(d.key)}
            className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors whitespace-nowrap ${
              dimension === d.key
                ? 'bg-white text-slate-900 shadow-xs dark:bg-slate-800 dark:text-slate-100'
                : 'text-slate-600 hover:text-slate-900 dark:text-slate-400 dark:hover:text-slate-200'
            }`}
          >
            {d.label}
          </button>
        ))}
      </div>

      <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5">
        <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100 mb-4">
          Expectancy (R) &amp; Net Profit by{' '}
          {CONDITION_DIMENSIONS.find((d) => d.key === dimension)?.label}
        </h3>
        <div className="h-72 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={items} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
              <CartesianGrid stroke={chartPalette.grid} strokeDasharray="3 3" vertical={false} />
              <XAxis dataKey="bucket" stroke={chartPalette.axisStroke} tick={{ fill: chartPalette.tickFill, fontSize: 11 }} />
              <YAxis
                stroke={chartPalette.axisStroke}
                tick={{ fill: chartPalette.tickFill, fontSize: 11 }}
                tickFormatter={(v) => `${v}R`}
              />
              <Tooltip
                contentStyle={{
                  backgroundColor: chartPalette.tooltipBg,
                  borderColor: chartPalette.tooltipBorder,
                  color: chartPalette.tooltipText,
                  borderRadius: '8px',
                  fontSize: '12px',
                }}
                formatter={(val) => [`${Number(val ?? 0).toFixed(2)}R`, 'Expectancy']}
              />
              <Bar dataKey="expectancyR" name="Expectancy (R)" radius={[4, 4, 0, 0]}>
                {items.map((item) => (
                  <Cell
                    key={item.bucket}
                    fill={item.expectancyR >= 0 ? '#10B981' : '#EF4444'}
                  />
                ))}
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>

      <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] p-5 overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr className="border-b border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400">
              <th className="py-2 pr-4 font-medium">Bucket</th>
              <th className="py-2 px-3 font-medium text-right">Trades</th>
              <th className="py-2 px-3 font-medium text-right">Win Rate</th>
              <th className="py-2 px-3 font-medium text-right">Expectancy (R)</th>
              <th className="py-2 px-3 font-medium text-right">Profit Factor</th>
              <th className="py-2 pl-3 font-medium text-right">Net Profit</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-200 dark:divide-slate-800/70">
            {items.map((row) => (
              <tr key={row.bucket}>
                <td className="py-2.5 pr-4 font-medium text-slate-900 dark:text-slate-100">{row.bucket}</td>
                <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-800 dark:text-slate-200">
                  <span className="inline-flex items-center gap-1.5">
                    {row.lowSampleWarning && (
                      <span
                        className="inline-flex items-center gap-1 text-[11px] text-amber-500 dark:text-amber-400"
                        title="Sample size under 20 trades — treat with caution"
                      >
                        <AlertTriangle className="h-3.5 w-3.5" />
                      </span>
                    )}
                    {row.trades}
                  </span>
                </td>
                <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-600 dark:text-slate-300">
                  {row.winRate.toFixed(1)}%
                </td>
                <td
                  className={`py-2.5 px-3 text-right font-mono font-semibold tabular-nums ${
                    row.expectancyR >= 0
                      ? 'text-emerald-600 dark:text-emerald-400'
                      : 'text-red-600 dark:text-red-400'
                  }`}
                >
                  {row.expectancyR >= 0 ? '+' : ''}
                  {row.expectancyR.toFixed(2)}R
                </td>
                <td className="py-2.5 px-3 text-right font-mono tabular-nums text-slate-800 dark:text-slate-200">
                  {row.profitFactor.toFixed(2)}
                </td>
                <td
                  className={`py-2.5 pl-3 text-right font-mono font-semibold tabular-nums ${
                    row.netProfit >= 0
                      ? 'text-emerald-600 dark:text-emerald-400'
                      : 'text-red-600 dark:text-red-400'
                  }`}
                >
                  {formatCurrency(row.netProfit, currency, { signed: true })}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function MetricBox({
  label,
  value,
  subtext,
  tone = 'neutral',
}: {
  label: string;
  value: string;
  subtext?: string;
  tone?: 'neutral' | 'profit' | 'loss';
}) {
  const color =
    tone === 'profit'
      ? 'text-emerald-600 dark:text-emerald-400'
      : tone === 'loss'
      ? 'text-red-600 dark:text-red-400'
      : 'text-slate-900 dark:text-slate-100';

  return (
    <div className="rounded-xl border border-slate-200 bg-slate-50 dark:border-slate-800/90 dark:bg-[#0B0F17] px-3.5 py-3">
      <p className="text-[11px] text-slate-500 dark:text-slate-400">{label}</p>
      <p className={`mt-1 font-mono text-sm font-bold tabular-nums ${color}`}>{value}</p>
      {subtext && <p className="mt-0.5 font-mono text-[11px] text-slate-500">{subtext}</p>}
    </div>
  );
}

type PooledResultsTab =
  | 'overview'
  | 'conditions'
  | 'sltp'
  | 'maemfe'
  | 'grades'
  | 'robustness'
  | 'trades';

const POOLED_TABS: Array<{ id: PooledResultsTab; label: string }> = [
  { id: 'overview', label: 'Overview' },
  { id: 'conditions', label: 'Market Conditions' },
  { id: 'sltp', label: 'SL/TP Optimizer' },
  { id: 'maemfe', label: 'MAE/MFE' },
  { id: 'grades', label: 'Setup Grades' },
  { id: 'robustness', label: 'Robustness' },
  { id: 'trades', label: 'Trades' },
];

export function PooledBacktestResultsView({
  result,
}: {
  result: PooledBacktestResult;
}) {
  const [activeTab, setActiveTab] = useState<PooledResultsTab>('overview');
  const [heatmapMetric, setHeatmapMetric] = useState<
    'expectancyR' | 'netReturnPercent' | 'profitFactor'
  >('expectancyR');
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportMessage, setExportMessage] = useState<string | null>(null);

  const cellsByStop = new Map<number, typeof result.slTpOptimizer.cells>();
  for (const cell of result.slTpOptimizer.cells) {
    const row = cellsByStop.get(cell.slAtrMultiple) ?? [];
    row.push(cell);
    cellsByStop.set(cell.slAtrMultiple, row);
  }

  const onExportFullJson = async () => {
    setExportError(null);
    setExportMessage(null);
    try {
      const fullExport = await api.getFullBacktestExport(result.id);
      const parts = downloadFullBacktestJson(fullExport, result.id);
      setExportMessage(
        parts > 1
          ? `The full export exceeded 8 MB and was downloaded as ${parts} numbered parts. Keep them together.`
          : 'Full JSON export downloaded. It includes analysis and trades, but not candles.'
      );
    } catch (error) {
      setExportError(
        error instanceof Error ? error.message : 'Could not download the full JSON export.'
      );
    }
  };

  return (
    <div className="space-y-5">
      <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">{result.name}</h2>
            <p className="mt-1 text-xs text-slate-600 dark:text-slate-300">
              Pooled analysis of successful instrument runs. Prototype results are unverified.
            </p>
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              {result.batchData.pooledCurveMethod} This is an approximation, not a simultaneous portfolio simulation.
            </p>
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              onClick={() => {
                setExportError(null);
                const reportWindow = window.open('', '_blank');
                if (!reportWindow) {
                  setExportError('The report window was blocked. Allow pop-ups and try again.');
                  return;
                }
                void api.getFullBacktestExport(result.id).then((fullExport) => {
                  printBacktestReport(result, fullExport.fullRunSettings, reportWindow);
                }).catch((error) => {
                  reportWindow.close();
                  setExportError(error instanceof Error ? error.message : 'Could not prepare the PDF report.');
                });
              }}
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
            >
              Export PDF
            </button>
            <button
              type="button"
              onClick={() => void onExportFullJson()}
              className="rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs font-medium text-slate-800 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-100"
            >
              Export full JSON
            </button>
          </div>
        </div>
        {exportError && <p role="alert" className="mt-2 text-xs text-red-600">{exportError}</p>}
        {exportMessage && <p role="status" className="mt-2 text-xs text-slate-500">{exportMessage}</p>}
        <details className="mt-3 text-xs">
          <summary className="cursor-pointer font-medium text-slate-700 dark:text-slate-300">
            Exact settings, conversion details, and run warnings
          </summary>
          <p className="my-2 text-slate-500">
            Instrument-specific contract sizes and conversion choices can differ; this report preserves each successful run’s settings and warnings.
          </p>
          <pre className="max-h-80 overflow-auto rounded bg-white p-3 text-[11px] text-slate-700 dark:bg-slate-900 dark:text-slate-300">
            {JSON.stringify({
              sharedSettings: result.config,
              instrumentSettings: result.batchData.instrumentSettings,
              failures: result.batchData.failures,
              warnings: result.assumptions,
            }, null, 2)}
          </pre>
        </details>
      </div>

      <div className="flex flex-wrap gap-1.5 rounded-xl border border-slate-200 bg-slate-100 p-2 dark:border-slate-800 dark:bg-[#0B0F17]">
        {POOLED_TABS.map((tab) => (
          <button
            key={tab.id}
            type="button"
            onClick={() => setActiveTab(tab.id)}
            className={`rounded-lg px-3 py-1.5 text-xs font-medium ${
              activeTab === tab.id
                ? 'bg-white text-slate-900 shadow-sm dark:bg-slate-800 dark:text-slate-100'
                : 'text-slate-600 dark:text-slate-400'
            }`}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {activeTab === 'overview' && (
        <div className="space-y-5">
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Trade count is the number pooled; win rate is winning trades; expectancy and profit factor are measured in R; return and drawdown use the normalized index.
          </p>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <MetricBox label="Pooled trades" value={String(result.overview.totalTrades)} subtext="Number of trades from successful instruments." />
            <MetricBox label="Win rate" value={`${result.overview.winRate.toFixed(1)}%`} subtext="Share of pooled trades with positive R." />
            <MetricBox label="Expectancy" value={`${result.overview.expectancyR.toFixed(2)}R`} subtext="Average R result per trade." />
            <MetricBox label="Profit factor in R" value={result.overview.profitFactorR.toFixed(2)} subtext="Winning R divided by losing R." />
            <MetricBox label="Normalized return" value={`${result.overview.netReturnPercent >= 0 ? '+' : ''}${result.overview.netReturnPercent.toFixed(2)}%`} subtext="Change in the approximate index starting at 100." />
            <MetricBox label="Maximum drawdown" value={`${result.overview.maxDrawdownPercent.toFixed(2)}%`} subtext="Largest peak-to-trough drop in that index." tone="loss" />
          </div>

          <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
            <h3 className="text-sm font-semibold">Normalized equity and drawdown</h3>
            <p className="my-2 text-xs text-slate-500">
              Index starts at 100. Each trade is applied in entry-time order using R × configured risk percent; overlapping trades are not run together.
            </p>
            <div className="h-64">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={result.overview.equityCurve}>
                  <CartesianGrid stroke="#CBD5E1" strokeDasharray="3 3" />
                  <XAxis dataKey="date" tick={{ fontSize: 10 }} />
                  <YAxis tick={{ fontSize: 10 }} />
                  <Tooltip />
                  <Legend />
                  <Area type="monotone" dataKey="equityIndex" name="Normalized index (starts at 100)" stroke="#2563EB" fill="#60A5FA" fillOpacity={0.2} />
                </AreaChart>
              </ResponsiveContainer>
            </div>
            <p className="mt-2 text-[11px] text-slate-500">
              Each plotted point is the index after one pooled trade; the exact index and drawdown values are in the full JSON export.
            </p>
          </section>

          <section className="space-y-2 rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
            <h3 className="text-sm font-semibold">Per-instrument results</h3>
            <p className="text-xs text-slate-500">
              Profit factor is calculated from R, drawdown is that instrument’s own percent drawdown, and “last 30% positive” means the final 30% of its trades had positive total R. The stored date is the latest local M1 candle.
            </p>
            <PooledTable
              rows={result.batchData.instrumentRows}
              columns={[
                { key: 'instrument', label: 'Instrument' },
                { key: 'trades', label: 'Trades' },
                { key: 'winRate', label: 'Win rate %' },
                { key: 'expectancyR', label: 'Expectancy R' },
                { key: 'profitFactorR', label: 'Profit factor R' },
                { key: 'maxDrawdownPercent', label: 'Max drawdown %' },
                { key: 'last30NetR', label: 'Last 30% net R' },
                { key: 'last30Positive', label: 'Last 30% positive' },
                { key: 'lastStoredCandleTime', label: 'Last stored candle' },
                { key: 'dataStartTime', label: 'Run data start' },
                { key: 'dataEndTime', label: 'Run data end' },
              ]}
            />
            <p className="text-xs text-slate-700 dark:text-slate-300">{result.batchData.patternConsistencySentence}</p>
            <p className="text-xs text-slate-500">{result.batchData.confidenceNote}</p>
          </section>

          {result.batchData.failures.length > 0 && (
            <section className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4">
              <h3 className="text-sm font-semibold">Instrument runs that were skipped</h3>
              <p className="my-2 text-xs text-slate-500">The exact error is shown; other instruments continued.</p>
              <PooledTable rows={result.batchData.failures} columns={[
                { key: 'instrument', label: 'Instrument' },
                { key: 'reason', label: 'Exact reason' },
                { key: 'lastStoredCandleTime', label: 'Last stored candle' },
              ]} />
            </section>
          )}
        </div>
      )}

      {activeTab === 'conditions' && (
        <div className="space-y-5">
          <p className="text-xs text-slate-500">
            Each row groups pooled trades by the label shown; wins, win rate, expectancy, net R, and profit factor use R rather than dollars.
          </p>
          {Object.entries(result.marketConditions).map(([name, rows]) => (
            <section key={name} className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
              <h3 className="text-sm font-semibold">{name.replace(/^by/, 'By ')}</h3>
              <PooledTable rows={rows} columns={[
                { key: 'bucket', label: 'Group' },
                { key: 'trades', label: 'Trades' },
                { key: 'wins', label: 'Wins' },
                { key: 'winRate', label: 'Win rate %' },
                { key: 'expectancyR', label: 'Expectancy R' },
                { key: 'netR', label: 'Net R' },
                { key: 'profitFactor', label: 'Profit factor R' },
                { key: 'lowSampleWarning', label: 'Under 20 trades' },
              ]} />
            </section>
          ))}
        </div>
      )}

      {activeTab === 'sltp' && (
        <div className="space-y-5">
          <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
            <h3 className="text-sm font-semibold">Stop/target heatmap</h3>
            <p className="my-2 text-xs text-slate-500">
              Rows are stop ATR factors and columns are target ATR factors. Choose a view below; every cell includes trade count, win rate, and the selected unit-free measure.
            </p>
            <div className="mb-3 flex flex-wrap gap-2">
              {([
                ['expectancyR', 'Expectancy (R)'],
                ['netReturnPercent', 'Return percent'],
                ['profitFactor', 'Profit factor (R)'],
              ] as const).map(([metric, label]) => (
                <button key={metric} type="button" onClick={() => setHeatmapMetric(metric)}
                  className={`rounded px-3 py-1.5 text-xs ${heatmapMetric === metric ? 'bg-blue-600 text-white' : 'bg-slate-200 text-slate-700 dark:bg-slate-800 dark:text-slate-200'}`}>
                  {label}
                </button>
              ))}
            </div>
            <div className="overflow-auto">
              <table className="w-full border-collapse text-xs">
                <thead><tr><th className="border p-2">Stop \ Target</th>
                  {result.slTpOptimizer.tpMultiples.map((factor) => <th key={factor} className="border p-2">{factor} ATR</th>)}
                </tr></thead>
                <tbody>{result.slTpOptimizer.slMultiples.map((stop) => (
                  <tr key={stop}><th className="border p-2">{stop} ATR</th>
                    {result.slTpOptimizer.tpMultiples.map((target) => {
                      const cell = cellsByStop.get(stop)?.find((item) => item.tpAtrMultiple === target);
                      const value = cell ? cell[heatmapMetric] : null;
                      return <td key={target} title={cell ? `${cell.trades} trades; ${cell.winRate}% wins` : 'No replay data'} className="border p-2 text-center font-mono">
                        {value === null ? '—' : Number(value).toFixed(2)}
                      </td>;
                    })}
                  </tr>
                ))}</tbody>
              </table>
            </div>
          </section>
          <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
            <h3 className="text-sm font-semibold">Best factors by volatility</h3>
            <p className="my-2 text-xs text-slate-500">This table shows the best heatmap cell inside each volatility group; sample size is the number of replayed pooled trades.</p>
            <PooledTable rows={result.slTpOptimizer.optimalByVolatility} columns={[
              { key: 'volatilityRegime', label: 'Volatility' },
              { key: 'bestSlAtr', label: 'Stop ATR' },
              { key: 'bestTpAtr', label: 'Target ATR' },
              { key: 'expectancyR', label: 'Expectancy R' },
              { key: 'winRate', label: 'Win rate %' },
              { key: 'netReturnPercent', label: 'Return %' },
              { key: 'trades', label: 'Trades' },
            ]} />
          </section>
          <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
            <h3 className="text-sm font-semibold">ACS stop/target recommendation</h3>
            <p className="my-2 text-xs text-slate-500">Choose uses the first 70% of all pooled trades by entry time; Check uses the final 30%. Positive means expectancy R is above zero, and stable neighbours are nearby factor pairs that also passed.</p>
            <p className="text-sm font-medium">{result.acsFactorRecommendation.recommendationSentence}</p>
            <p className="mb-3 text-xs text-slate-500">{result.acsFactorRecommendation.confidenceNote}</p>
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr>{['Stop ACS', 'Target ACS', 'Choose trades', 'Choose expectancy R', 'Choose return %', 'Choose win rate %', 'Choose PF in R', 'Check trades', 'Check expectancy R', 'Check return %', 'Check win rate %', 'Check PF in R', 'Stable neighbours'].map((label) => (
                    <th key={label} className="border-b border-slate-300 px-2 py-2 text-slate-600 dark:border-slate-700 dark:text-slate-400">{label}</th>
                  ))}</tr>
                </thead>
                <tbody>
                  {result.acsFactorRecommendation.cells.map((cell) => (
                    <tr key={`${cell.stopFactor}-${cell.targetFactor}`} className="border-b border-slate-200 dark:border-slate-800">
                      <td className="px-2 py-2">{cell.stopFactor}</td>
                      <td className="px-2 py-2">{cell.targetFactor}</td>
                      <td className="px-2 py-2">{cell.choose?.trades ?? '—'}</td>
                      <td className="px-2 py-2">{cell.choose?.expectancyR ?? '—'}</td>
                      <td className="px-2 py-2">{cell.choose?.netReturnPercent ?? '—'}</td>
                      <td className="px-2 py-2">{cell.choose?.winRate ?? '—'}</td>
                      <td className="px-2 py-2">{cell.choose?.profitFactor ?? '—'}</td>
                      <td className="px-2 py-2">{cell.check?.trades ?? '—'}</td>
                      <td className="px-2 py-2">{cell.check?.expectancyR ?? '—'}</td>
                      <td className="px-2 py-2">{cell.check?.netReturnPercent ?? '—'}</td>
                      <td className="px-2 py-2">{cell.check?.winRate ?? '—'}</td>
                      <td className="px-2 py-2">{cell.check?.profitFactor ?? '—'}</td>
                      <td className="px-2 py-2">{cell.stableNeighbourCount}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}

      {activeTab === 'maemfe' && (
        <div className="space-y-5">
          <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
            <h3 className="text-sm font-semibold">MAE/MFE by trade</h3>
            <p className="my-2 text-xs text-slate-500">MAE is the largest move against the trade; MFE is the largest move in its favour. Both are measured in stop-distance R units.</p>
            <PooledTable rows={result.maeMfe} columns={[
              { key: 'tradeId', label: 'Trade ID' },
              { key: 'pair', label: 'Instrument' },
              { key: 'outcome', label: 'Outcome' },
              { key: 'maeR', label: 'MAE R' },
              { key: 'mfeR', label: 'MFE R' },
              { key: 'rMultiple', label: 'Trade result R' },
              { key: 'setupGrade', label: 'Setup grade' },
            ]} />
          </section>
          <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
            <h3 className="text-sm font-semibold">Hindsight after exit (display only)</h3>
            <p className="my-2 text-xs text-slate-500">This looks only at candles after each exit and never changes trades. The reversal column says whether a stopped trade later touched its original target.</p>
            <PooledTable rows={result.afterExitAnalysis} columns={[
              { key: 'tradeId', label: 'Trade ID' },
              { key: 'pair', label: 'Instrument' },
              { key: 'exitReason', label: 'Exit reason' },
              { key: 'candlesRequested', label: 'Candles requested' },
              { key: 'candlesObserved', label: 'Candles observed' },
              { key: 'originalTargetReachedAfterStop', label: 'Target later reached' },
              { key: 'favorableMoveAcs', label: 'Favourable move ACS' },
            ]} />
          </section>
        </div>
      )}

      {activeTab === 'grades' && (
        <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
          <h3 className="text-sm font-semibold">Results by setup grade</h3>
          <p className="my-2 text-xs text-slate-500">Each grade groups only pooled trades that had a recorded signal. Net result and profit factor use R, not dollars.</p>
          <PooledTable rows={result.setupGrades} columns={[
            { key: 'grade', label: 'Grade' },
            { key: 'trades', label: 'Trades' },
            { key: 'wins', label: 'Wins' },
            { key: 'winRate', label: 'Win rate %' },
            { key: 'expectancyR', label: 'Expectancy R' },
            { key: 'profitFactor', label: 'Profit factor R' },
            { key: 'netR', label: 'Net R' },
          ]} />
        </section>
      )}

      {activeTab === 'robustness' && (
        <div className="space-y-5">
          <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
            <h3 className="text-sm font-semibold">Walk-forward checks</h3>
            <p className="my-2 text-xs text-slate-500">Time blocks stay in order; returns are simple R × risk-percent sums, not dollars.</p>
            <PooledTable rows={result.robustness.walkForwardFolds} columns={[
              { key: 'fold', label: 'Fold' },
              { key: 'inSamplePeriod', label: 'Earlier period' },
              { key: 'outOfSamplePeriod', label: 'Later period' },
              { key: 'inSampleReturnPercent', label: 'Earlier return %' },
              { key: 'outOfSampleReturnPercent', label: 'Later return %' },
              { key: 'inSampleExpectancyR', label: 'Earlier expectancy R' },
              { key: 'outOfSampleExpectancyR', label: 'Later expectancy R' },
              { key: 'efficiencyRatio', label: 'Efficiency ratio' },
            ]} />
          </section>
          <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
            <h3 className="text-sm font-semibold">Monte Carlo checks</h3>
            <p className="my-2 text-xs text-slate-500">Pooled R outcomes are shuffled to show possible index paths; this is a simulation, not observed performance.</p>
            <p className="text-xs">Stability: {result.robustness.overallStabilityLabel}; 95th-percentile drawdown: {result.robustness.monteCarloMaxDd95Percent}%.</p>
            <PooledTable rows={result.robustness.monteCarloDistribution} columns={[
              { key: 'tradeIndex', label: 'Trade step' },
              { key: 'p5', label: '5th percentile' },
              { key: 'p25', label: '25th percentile' },
              { key: 'p50', label: 'Median' },
              { key: 'p75', label: '75th percentile' },
              { key: 'p95', label: '95th percentile' },
              { key: 'drawdownP50', label: 'Median drawdown %' },
              { key: 'drawdownP95', label: '95th drawdown %' },
            ]} />
          </section>
        </div>
      )}

      {activeTab === 'trades' && (
        <section className="rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
          <h3 className="text-sm font-semibold">All pooled trades</h3>
          <p className="my-2 text-xs text-slate-500">Profit is shown only for that individual instrument trade; it is never summed across instruments. Sweep status is “not recorded” unless captured in the original result.</p>
          <PooledTable rows={result.trades} columns={[
            { key: 'id', label: 'Trade ID' },
            { key: 'pair', label: 'Instrument' },
            { key: 'direction', label: 'Direction' },
            { key: 'signalTime', label: 'Signal time' },
            { key: 'openedAt', label: 'Entry time' },
            { key: 'entryPrice', label: 'Entry price' },
            { key: 'stopLoss', label: 'Stop' },
            { key: 'takeProfit', label: 'Target' },
            { key: 'closedAt', label: 'Exit time' },
            { key: 'exitPrice', label: 'Exit price' },
            { key: 'exitReason', label: 'Exit reason' },
            { key: 'sizeLots', label: 'Lots' },
            { key: 'pnl', label: 'Individual profit' },
            { key: 'rMultiple', label: 'R' },
            { key: 'setupGrade', label: 'Grade' },
            { key: 'signalReason', label: 'Why it fired' },
            { key: 'sweepFoundBeforeEntry', label: 'Sweep recorded' },
            { key: 'maeR', label: 'MAE R' },
            { key: 'mfeR', label: 'MFE R' },
          ]} />
        </section>
      )}
    </div>
  );
}

function PooledTable<T extends object>({
  rows,
  columns,
}: {
  rows: T[];
  columns: Array<{ key: keyof T; label: string }>;
}) {
  const display = (value: unknown) => {
    if (value === null || value === undefined || value === '') return 'Not recorded';
    if (typeof value === 'boolean') return value ? 'Yes' : 'No';
    if (typeof value === 'object') return JSON.stringify(value);
    return String(value);
  };
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-left text-xs">
        <thead>
          <tr>{columns.map((column) => (
            <th key={String(column.key)} className="border-b border-slate-300 px-2 py-2 text-slate-600 dark:border-slate-700 dark:text-slate-400">
              {column.label}
            </th>
          ))}</tr>
        </thead>
        <tbody>
          {rows.map((row, rowIndex) => (
            <tr key={rowIndex} className="border-b border-slate-200 dark:border-slate-800">
              {columns.map((column) => (
                <td key={String(column.key)} className="max-w-[360px] whitespace-pre-wrap break-words px-2 py-2 font-mono text-slate-800 dark:text-slate-200">
                  {display(row[column.key])}
                </td>
              ))}
            </tr>
          ))}
          {rows.length === 0 && <tr><td className="px-2 py-3 text-slate-500" colSpan={columns.length}>No data available.</td></tr>}
        </tbody>
      </table>
    </div>
  );
}
