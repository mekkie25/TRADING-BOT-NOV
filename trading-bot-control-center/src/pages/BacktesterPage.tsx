import { memo, useCallback, useEffect, useRef, useState } from 'react';
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  Columns2,
  FolderOpen,
  Play,
  RotateCcw,
  ShieldCheck,
  Square,
  Trash2,
  X,
} from 'lucide-react';
import { api } from '../services/api';
import {
  EMPTY_COST_SETTINGS,
  costInputValue,
  parseCostInput,
} from '../services/backtestCosts';
import {
  getStrategySettings,
  settingToText,
} from '../services/backtestSettings';
import type {
  DataPart,
  RunExtras,
  StrategySetting,
  StrategySettingsInfo,
} from '../services/backtestSettings';
import type {
  BacktestConfig,
  BacktestJobStatus,
  BacktestResult,
  PooledBacktestResult,
  BacktestSymbolCheckResult,
  BrokerAccountType,
  CurrencyCode,
  ForexPair,
  HistoryLength,
  SavedBacktestSummary,
  Strategy,
  Timeframe,
} from '../types';
import {
  BacktestResultsView,
  PooledBacktestResultsView,
} from '../components/BacktestResultsView';
import { PanelShell } from '../components/DataState';
import { ConfirmDialog } from '../components/ConfirmDialog';
import { useAppContext } from '../components/AppContext';
import { formatCurrency, formatDateTime } from '../utils/formatters';

const TIMEFRAMES: Timeframe[] = ['M5', 'M15', 'M30', 'H1', 'H4', 'D1'];
const HISTORY_LENGTHS: HistoryLength[] = ['1y', '2y', '5y', '10y', 'Max available'];
const CURRENCIES: CurrencyCode[] = ['ZAR', 'USD', 'EUR', 'GBP'];
const LEVERAGES = [10, 30, 50, 100, 200, 500];
const ACCOUNT_TYPES: BrokerAccountType[] = [
  'Raw Spread / ECN',
  'Standard',
  'Zero Commission',
];
const BACKTEST_INSTRUMENTS: ForexPair[] = [
  'EURUSD',
  'GBPUSD',
  'USDJPY',
  'XAUUSD',
  'BTCUSD',
  'DAX',
  'US30',
  'NAS100',
];

// Shows run time as "5.2 s" under a minute, then "2:07 min".
function formatElapsed(ms: number): string {
  const seconds = Math.max(0, ms) / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  const minutes = Math.floor(seconds / 60);
  const rest = Math.floor(seconds % 60);
  return `${minutes}:${String(rest).padStart(2, '0')} min`;
}

const BacktestElapsedTimer = memo(function BacktestElapsedTimer({
  startedAt,
  stoppedAt,
}: {
  startedAt: number;
  stoppedAt: number | null;
}) {
  const [now, setNow] = useState(Date.now);

  useEffect(() => {
    if (stoppedAt !== null) return;
    const timer = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [stoppedAt]);

  return (
    <span className="font-mono font-semibold text-slate-800 dark:text-slate-100 tabular-nums">
      {formatElapsed((stoppedAt ?? now) - startedAt)}
    </span>
  );
});

// Text shown for the settings a saved run changed, for example "fixed_stop=20, sl_mode=fixed".
function describeSettings(extras: RunExtras): string {
  const entries = Object.entries(extras.parameters ?? {});
  if (entries.length === 0) return 'Defaults';
  return entries
    .map(([key, value]) => `${key}=${Array.isArray(value) ? value.join('/') : String(value)}`)
    .join(', ');
}

function describeDataPart(extras: RunExtras): string {
  if (extras.dataPart === 'tuning') return `Tuning part (first ${100 - (extras.finalCheckPercent ?? 20)}%)`;
  if (extras.dataPart === 'final_check') return `FINAL CHECK (last ${extras.finalCheckPercent ?? 20}%)`;
  return 'Whole period';
}

export function BacktesterPage() {
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [availablePairs, setAvailablePairs] = useState<ForexPair[]>(BACKTEST_INSTRUMENTS);
  const [savedRuns, setSavedRuns] = useState<SavedBacktestSummary[]>([]);
  const [savedLoading, setSavedLoading] = useState(true);
  const [savedError, setSavedError] = useState<string | null>(null);

  const [activeResult, setActiveResult] = useState<
    BacktestResult | PooledBacktestResult | null
  >(null);
  const [resultLoading, setResultLoading] = useState(true);
  const [resultError, setResultError] = useState<string | null>(null);

  const [compareIds, setCompareIds] = useState<string[]>([]);
  const [compareResults, setCompareResults] = useState<[BacktestResult, BacktestResult] | null>(null);
  const [comparing, setComparing] = useState(false);

  const [deleteTargetId, setDeleteTargetId] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const [config, setConfig] = useState<BacktestConfig>({
    name: '',
    strategyId: '',
    exitMode: 'strategy',
    acsLookbackDays: 0,
    afterExitCandles: 24,
    pairs: ['EURUSD'],
    timeframe: 'H1',
    historyLength: '1y',
    startingBalance: 10000,
    currency: 'USD',
    leverage: 100,
    riskPerTradePercent: 2.0,
    brokerAccountType: 'Standard',
    applyLiveRiskRules: true,
    costs: { ...EMPTY_COST_SETTINGS },
  });
  const [formError, setFormError] = useState<string | null>(null);

  // Strategy settings the person can change, the variant, and which part of the data to use.
  const [settingsInfo, setSettingsInfo] = useState<StrategySettingsInfo | null>(null);
  const [settingsError, setSettingsError] = useState<string | null>(null);
  const strategyPicker = useRef<HTMLDialogElement>(null);
  const resultRequest = useRef(0);
  const requestedResultId = useRef<string | null>(null);
  const resultsPanel = useRef<HTMLElement>(null);
  const [settingValues, setSettingValues] = useState<Record<string, string>>({});
  const [variant, setVariant] = useState<string>('');
  const [dataPart, setDataPart] = useState<DataPart>('all');
  const [finalCheckPercent, setFinalCheckPercent] = useState(20);

  const [job, setJob] = useState<BacktestJobStatus | null>(null);
  const [useStoredData, setUseStoredData] = useState(true);
  const [symbolCheck, setSymbolCheck] = useState<BacktestSymbolCheckResult | null>(null);
  const [symbolCheckLoading, setSymbolCheckLoading] = useState(false);
  const [symbolCheckError, setSymbolCheckError] = useState<string | null>(null);
  const pollTimerRef = useRef<number | null>(null);

  const [runTiming, setRunTiming] = useState<{
    startedAt: number;
    stoppedAt: number | null;
  } | null>(null);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const startClock = useCallback(() => {
    setRunTiming({ startedAt: Date.now(), stoppedAt: null });
  }, []);

  const stopClock = useCallback(() => {
    setRunTiming((timing) =>
      timing && timing.stoppedAt === null
        ? { ...timing, stoppedAt: Date.now() }
        : timing
    );
  }, []);

  useEffect(() => {
    return stopPolling;
  }, [stopPolling]);

  const openResult = useCallback(async (id: string) => {
    const request = ++resultRequest.current;
    requestedResultId.current = id;
    setResultLoading(true);
    setResultError(null);
    try {
      const result = await api.getBacktestResult(id, true);
      if (request === resultRequest.current) setActiveResult(result);
    } catch (err) {
      if (request === resultRequest.current) {
        setResultError(err instanceof Error ? err.message : 'Failed to load backtest result');
      }
    } finally {
      if (request === resultRequest.current) setResultLoading(false);
    }
  }, []);

  const loadInitialData = useCallback(async () => {
    const request = ++resultRequest.current;
    requestedResultId.current = null;
    setAvailablePairs(BACKTEST_INSTRUMENTS);
    setSavedLoading(true);
    setSavedError(null);
    setResultLoading(true);
    setResultError(null);
    const strategiesRead = api.getStrategies().then((list) => {
      setStrategies(list);
      if (list.length) {
        setConfig((previous) => ({
          ...previous,
          strategyId: previous.strategyId || list[0].id,
        }));
      }
    }).catch((err: unknown) => {
      setFormError(err instanceof Error ? err.message : 'Failed to load strategies');
    });
    const historyRead = api.getSavedBacktests().then((saved) => {
      setSavedRuns(saved);
      if (request !== resultRequest.current) return;
      if (saved[0]) void openResult(saved[0].id);
      else setActiveResult(null);
    }).catch((err: unknown) => {
      setSavedError(err instanceof Error ? err.message : 'Failed to load saved backtests');
    }).finally(() => {
      setSavedLoading(false);
      if (request === resultRequest.current) setResultLoading(false);
    });
    await Promise.all([strategiesRead, historyRead]);
  }, [openResult]);

  useEffect(() => {
    void loadInitialData();
  }, [loadInitialData]);

  // Load the changeable settings whenever a different strategy is chosen.
  useEffect(() => {
    if (!config.strategyId) return;
    let stale = false;
    setSettingValues({});
    setVariant('');
    setSettingsError(null);
    getStrategySettings(config.strategyId)
      .then((info) => {
        if (stale) return;
        setSettingsInfo(info);
        setVariant(info.defaultVariant ?? '');
      })
      .catch((err) => {
        if (stale) return;
        setSettingsInfo(null);
        setSettingsError(err instanceof Error ? err.message : 'Could not load strategy settings.');
      });
    return () => {
      stale = true;
    };
  }, [config.strategyId]);

  const handleOpenSaved = (id: string) => {
    setCompareResults(null);
    resultsPanel.current?.focus({ preventScroll: true });
    resultsPanel.current?.scrollIntoView({ block: 'start' });
    void openResult(id);
  };

  const handleToggleCompareSelection = (id: string) => {
    if (savedRuns.find((run) => run.id === id)?.kind === 'pooled') return;
    setCompareIds((prev) => {
      if (prev.includes(id)) return prev.filter((x) => x !== id);
      if (prev.length >= 2) return [prev[1], id];
      return [...prev, id];
    });
  };

  const handleCompareSelected = async () => {
    if (compareIds.length !== 2) return;
    const request = resultRequest.current;
    setComparing(true);
    try {
      const [r1, r2] = await Promise.all([
        api.getBacktestResult(compareIds[0]),
        api.getBacktestResult(compareIds[1]),
      ]);
      if (request !== resultRequest.current) return;
      if (r1.kind === 'pooled' || r2.kind === 'pooled') {
        throw new Error('Pooled results cannot be compared as single-instrument runs.');
      }
      setCompareResults([r1, r2]);
    } catch (err) {
      if (request === resultRequest.current) {
        setResultError(err instanceof Error ? err.message : 'Failed to compare backtests');
      }
    } finally {
      setComparing(false);
    }
  };

  const handleDeleteBacktest = async () => {
    const id = deleteTargetId;
    if (!id) return;
    const runToRestore = savedRuns.find((run) => run.id === id);
    const resultToRestore = activeResult?.id === id ? activeResult : null;
    const compareResultToRestore = compareResults?.some((result) => result.id === id)
      ? compareResults
      : null;
    const wasSelectedForCompare = compareIds.includes(id);
    setDeleteTargetId(null);
    setDeleteError(null);
    setSavedRuns((prev) => prev.filter((run) => run.id !== id));
    setCompareIds((prev) => prev.filter((selectedId) => selectedId !== id));
    if (resultToRestore) setActiveResult(null);
    if (compareResults?.some((result) => result.id === id)) {
      setCompareResults(null);
    }

    try {
      await api.deleteBacktest(id);
    } catch (err) {
      if (runToRestore) {
        setSavedRuns((prev) =>
          prev.some((run) => run.id === id)
            ? prev
            : [...prev, runToRestore].sort(
                (a, b) => new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime()
              )
        );
      }
      if (resultToRestore) {
        setActiveResult((current) => current ?? resultToRestore);
      }
      if (compareResultToRestore) {
        setCompareResults((current) => current ?? compareResultToRestore);
      }
      if (wasSelectedForCompare) {
        setCompareIds((current) =>
          current.includes(id) || current.length >= 2 ? current : [...current, id]
        );
      }
      setDeleteError(
        err instanceof Error ? `Could not delete backtest: ${err.message}` : 'Could not delete backtest.'
      );
    }
  };

  const togglePair = (pair: ForexPair) => {
    setConfig((prev) => ({ ...prev, pairs: [pair] }));
  };

  // --- Strategy settings helpers ---
  const active2gs = strategies.find(({ id, strategyGroup }) => id === config.strategyId && strategyGroup === '2GS');
  const pairChoices = active2gs?.primaryPair
    ? active2gs.assignedPairs.filter((pair) => availablePairs.includes(pair))
    : availablePairs.filter((pair) => !active2gs || active2gs.assignedPairs.includes(pair));
  const selectedStrategy = config.strategyId;
  const twoGsOptions = strategies.filter(({ strategyGroup }) => strategyGroup === '2GS');
  const strategyGroups = [
    {
      label: '2GS Strategies',
      options: twoGsOptions,
    },
    {
      label: 'Existing strategies',
      options: strategies.filter(({ strategyGroup }) => strategyGroup !== '2GS'),
    },
  ];
  const selectedStrategyName = strategyGroups.flatMap(({ options }) => options)
    .find(({ id }) => id === selectedStrategy)?.name;

  const chooseStrategy = (selected: string) => {
    if (selected !== selectedStrategy) {
      const profile = twoGsOptions.find(({ id }) => id === selected);
      if (profile) setFinalCheckPercent(30);
      setSettingValues({});
      setConfig((current) => ({
        ...current,
        strategyId: selected,
        ...(profile ? {
          exitMode: 'strategy' as const,
          timeframe: profile.supportedTimeframes?.includes('M5') ? 'M5' : profile.supportedTimeframes?.[0] ?? 'M5',
          pairs: [profile.primaryPair ?? current.pairs.find((pair) => profile.assignedPairs.includes(pair))
            ?? (profile.assignedPairs.includes('US30') ? 'US30' : profile.assignedPairs[0])],
        } : active2gs ? { timeframe: 'M5' as const } : {}),
      }));
    }
    strategyPicker.current?.close();
  };
  const timeframeChoices: Timeframe[] = active2gs?.supportedTimeframes ?? TIMEFRAMES;
  const settingList: StrategySetting[] = settingsInfo?.settings ?? [];
  const valueOf = (setting: StrategySetting): string =>
    settingValues[setting.key] ?? settingToText(setting.default);
  const isChanged = (setting: StrategySetting): boolean =>
    settingValues[setting.key] !== undefined &&
    settingValues[setting.key].trim() !== settingToText(setting.default).trim();
  const changedCount = settingList.filter(isChanged).length;

  const setSettingValue = (key: string, value: string) =>
    setSettingValues((prev) => ({ ...prev, [key]: value }));

  // Turns the typed values into the settings that differ from the defaults.
  const buildParameters = (): {
    parameters: NonNullable<RunExtras['parameters']>;
    error: string | null;
  } => {
    const parameters: NonNullable<RunExtras['parameters']> = {};
    for (const setting of settingList) {
      if (!isChanged(setting)) continue;
      const raw = settingValues[setting.key].trim();
      if (setting.type === 'boolean') {
        parameters[setting.key] = raw === 'true';
      } else if (setting.type === 'integer' || setting.type === 'number') {
        const num = Number(raw);
        if (raw === '' || !Number.isFinite(num)) {
          return { parameters, error: `${setting.key} must be a number.` };
        }
        if (setting.type === 'integer' && !Number.isInteger(num)) {
          return { parameters, error: `${setting.key} must be a whole number.` };
        }
        parameters[setting.key] = num;
      } else if (setting.type === 'list') {
        const items = raw.split(',').map((item) => item.trim()).filter(Boolean);
        if (items.length === 0) {
          return { parameters, error: `${setting.key} needs at least one value.` };
        }
        parameters[setting.key] = items;
      } else {
        if (raw === '') {
          return { parameters, error: `${setting.key} cannot be empty.` };
        }
        parameters[setting.key] = raw;
      }
    }
    return { parameters, error: null };
  };

  const handleStartBacktest = async (runAllInstruments: boolean) => {
    setFormError(null);
    if (!config.strategyId) {
      setFormError('Please select a strategy.');
      return;
    }
    if (config.pairs.length === 0) {
      setFormError('Select an instrument.');
      return;
    }
    if (!Number.isFinite(config.startingBalance) || config.startingBalance < 100) {
      setFormError('Starting balance must be at least 100.');
      return;
    }
    const built = buildParameters();
    if (built.error) {
      setFormError(built.error);
      return;
    }

    const payload: BacktestConfig & RunExtras = {
      ...config,
      variant: variant || undefined,
      parameters: built.parameters,
      dataPart,
      finalCheckPercent,
    };

    stopPolling();
    startClock();
    try {
      const initialJob = runAllInstruments
        ? await api.startAllBacktests(payload, useStoredData)
        : await api.startBacktest(payload);
      setJob(initialJob);

      const pollStatus = async () => {
        if (pollTimerRef.current === null) return;
        try {
          const updated = await api.getBacktestJobStatus(initialJob.jobId);
          if (pollTimerRef.current === null) return;
          setJob((current) =>
            current &&
            current.jobId === updated.jobId &&
            current.status === updated.status &&
            current.progressPercent === updated.progressPercent &&
            current.currentStep === updated.currentStep &&
            current.resultId === updated.resultId
              ? current
              : updated
          );
          if (updated.status === 'completed' && updated.resultId) {
            stopPolling();
            stopClock();
            setCompareResults(null);
            await Promise.all([
              openResult(updated.resultId),
              api.getSavedBacktests(true).then(setSavedRuns),
            ]);
          } else if (updated.status === 'cancelled' || updated.status === 'failed') {
            stopPolling();
            stopClock();
          } else {
            pollTimerRef.current = window.setTimeout(() => {
              void pollStatus();
            }, 450);
          }
        } catch (err) {
          if (pollTimerRef.current === null) return;
          stopPolling();
          stopClock();
          setFormError(err instanceof Error ? err.message : 'Backtest polling error');
        }
      };
      pollTimerRef.current = window.setTimeout(() => {
        void pollStatus();
      }, 450);
    } catch (err) {
      stopClock();
      setFormError(err instanceof Error ? err.message : 'Failed to start backtest');
    }
  };

  const handleRunBacktest = () => handleStartBacktest(false);
  const handleRunAllBacktests = () => handleStartBacktest(true);

  const handleCheckBrokerSymbols = async () => {
    setSymbolCheckLoading(true);
    setSymbolCheckError(null);
    try {
      setSymbolCheck(await api.getBacktestSymbolCheck());
    } catch (err) {
      setSymbolCheckError(
        err instanceof Error ? err.message : 'Could not check broker symbols.'
      );
    } finally {
      setSymbolCheckLoading(false);
    }
  };

  const handleCancelBacktest = async () => {
    if (!job) return;
    stopPolling();
    stopClock();
    try {
      const cancelled = await api.cancelBacktestJob(job.jobId);
      setJob(cancelled);
    } catch {
      setJob(null);
    }
  };

  const isRunning = job?.status === 'running' || job?.status === 'queued';

  const timerLabel =
    job?.status === 'completed'
      ? 'Finished in'
      : job?.status === 'cancelled'
      ? 'Cancelled after'
      : job?.status === 'failed'
      ? 'Failed after'
      : 'Elapsed time';

  const inputClass =
    'w-full rounded-lg border border-slate-300 bg-slate-50 dark:border-slate-700/80 dark:bg-[#0B0F17] px-3 py-2 text-xs text-slate-900 dark:text-slate-100 focus:border-blue-500 focus:outline-none';

  const renderSetting = (setting: StrategySetting) => {
    const changed = isChanged(setting);
    const current = valueOf(setting);
    const fieldClass = `${inputClass} font-mono py-1.5 px-2.5 ${
      changed ? 'border-amber-500 dark:border-amber-500' : ''
    }`;
    return (
      <div key={setting.key}>
        <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
          <span className="font-mono text-slate-700 dark:text-slate-300">{setting.key}</span>{' '}
          <span className="text-slate-400 dark:text-slate-500">
            (default {settingToText(setting.default)})
          </span>
        </label>
        {setting.type === 'boolean' ? (
          <select
            value={current === 'true' ? 'true' : 'false'}
            onChange={(e) => setSettingValue(setting.key, e.target.value)}
            className={fieldClass}
          >
            <option value="true">on</option>
            <option value="false">off</option>
          </select>
        ) : setting.choices && setting.choices.length > 0 ? (
          <select
            value={current}
            onChange={(e) => setSettingValue(setting.key, e.target.value)}
            className={fieldClass}
          >
            {setting.choices.map((choice) => (
              <option key={choice} value={choice}>
                {choice}
              </option>
            ))}
          </select>
        ) : (
          <input
            type={setting.type === 'integer' || setting.type === 'number' ? 'number' : 'text'}
            step={setting.type === 'integer' ? 1 : 'any'}
            value={current}
            onChange={(e) => setSettingValue(setting.key, e.target.value)}
            className={fieldClass}
          />
        )}
        {setting.type === 'list' && (
          <p className="mt-0.5 text-[10px] text-slate-400 dark:text-slate-500">
            Separate values with commas.
          </p>
        )}
        {setting.hint && (
          <p className="mt-0.5 text-[10px] text-slate-400 dark:text-slate-500">{setting.hint}</p>
        )}
      </div>
    );
  };

  const ownSettings = settingList.filter((s) => s.group === 'strategy');
  const sharedSettings = settingList.filter((s) => s.group === 'shared');

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-bold tracking-tight text-slate-900 dark:text-slate-100">
            Strategy Backtester
          </h1>
          <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
            Configure historical simulation parameters, execution costs, and analyze multi-dimensional robustness.
          </p>
        </div>

        <div className="inline-flex items-center gap-2 rounded-lg border border-blue-500/30 bg-blue-500/10 px-3.5 py-2 text-xs font-medium text-blue-700 dark:text-blue-200">
          <ShieldCheck className="h-4 w-4 text-blue-600 dark:text-blue-400 shrink-0" />
          <span>Simulation must never use future data.</span>
        </div>
      </div>

      {/* Top Grid: Configuration (8 cols) + Saved Runs (4 cols) */}
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
        {/* Configuration Panel */}
        <section className="xl:col-span-8 rounded-xl border border-slate-200 bg-white dark:border-slate-800/90 dark:bg-[#111824] p-5 space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 dark:border-slate-800 pb-3">
            <h2 className="text-sm font-semibold text-slate-900 dark:text-slate-100">
              Simulation Configuration
            </h2>
            <span className="text-[11px] text-slate-500 dark:text-slate-400">
              Executed in Python FastAPI engine (strict bar-by-bar causal evaluation)
            </span>
          </div>
          <p className="text-[11px] text-slate-500 dark:text-slate-400">
            Each run refreshes the selected instrument's cTrader candle history incrementally. Starting balance,
            spread, commission and slippage remain run assumptions; variable historical costs and swaps are not available.
          </p>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
            {/* Strategy */}
            <div className="sm:col-span-2 lg:col-span-1">
              <label htmlFor="backtest-strategy-picker" className="block text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1">
                Strategy
              </label>
              <button
                id="backtest-strategy-picker"
                type="button"
                aria-haspopup="dialog"
                aria-controls="backtest-strategy-dialog"
                disabled={strategies.length === 0}
                className={`${inputClass} flex items-center justify-between gap-2 text-left disabled:opacity-60`}
                onClick={() => {
                  const dialog = strategyPicker.current;
                  if (!dialog) return;
                  dialog.showModal();
                  dialog.querySelector<HTMLButtonElement>('button[aria-current="true"]')?.focus();
                }}
              >
                <span className="truncate">{selectedStrategyName ?? 'Select a strategy'}</span>
                <span aria-hidden="true">▾</span>
              </button>
              <dialog
                ref={strategyPicker}
                id="backtest-strategy-dialog"
                aria-labelledby="backtest-strategy-title"
                className="m-auto w-[92vw] max-w-md max-h-[85dvh] overflow-hidden rounded-xl border border-slate-300 bg-white text-slate-900 shadow-xl backdrop:bg-slate-950/60 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-100"
                onClick={(event) => {
                  if (event.target === event.currentTarget) event.currentTarget.close();
                }}
              >
                <div className="flex max-h-[85dvh] flex-col">
                  <div className="flex shrink-0 items-center justify-between gap-3 border-b border-slate-200 px-4 py-3 dark:border-slate-700">
                    <h3 id="backtest-strategy-title" className="text-sm font-semibold">Select a strategy</h3>
                    <button
                      type="button"
                      onClick={() => strategyPicker.current?.close()}
                      className="rounded px-2 py-1 text-sm hover:bg-slate-100 dark:hover:bg-slate-800"
                    >
                      Close
                    </button>
                  </div>
                  <div className="min-h-0 overflow-y-auto overscroll-contain p-2">
                    {strategyGroups.filter(({ options }) => options.length > 0).map(({ label, options }) => (
                      <div key={label} role="group" aria-label={label}>
                        <div className="px-2 pt-2 pb-1 text-xs font-semibold text-slate-500 dark:text-slate-400">{label}</div>
                        {options.map(({ id, name }) => (
                          <button
                            key={id}
                            type="button"
                            aria-current={id === selectedStrategy ? 'true' : undefined}
                            onClick={() => chooseStrategy(id)}
                            className={`block w-full rounded px-2 py-2 text-left text-sm hover:bg-slate-100 focus-visible:outline-blue-500 dark:hover:bg-slate-800 ${id === selectedStrategy ? 'font-semibold text-blue-700 dark:text-blue-300' : ''}`}
                          >
                            {name}
                          </button>
                        ))}
                      </div>
                    ))}
                  </div>
                </div>
              </dialog>
            </div>

            {/* Run Label */}
            <div className="sm:col-span-2 lg:col-span-2">
              <label className="block text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1">
                Run Name (optional, otherwise it names itself from the settings)
              </label>
              <input
                type="text"
                value={config.name ?? ''}
                onChange={(e) => setConfig((c) => ({ ...c, name: e.target.value }))}
                placeholder="e.g. London Breakout · 2Y ZAR Stress Test"
                className={`${inputClass} placeholder:text-slate-400 dark:placeholder:text-slate-500`}
              />
            </div>

            {/* Pairs Multi-select */}
            <div className="sm:col-span-2 lg:col-span-3">
              <label className="block text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1.5">
                Instrument (select one per run)
              </label>
              <div className="flex flex-wrap gap-2">
                {pairChoices.map((pair) => {
                  const selected = config.pairs.includes(pair);
                  return (
                    <button
                      key={pair}
                      type="button"
                      onClick={() => togglePair(pair)}
                      aria-pressed={selected}
                      className={`rounded-md border px-3 py-1.5 font-mono text-xs font-medium transition-colors whitespace-nowrap ${
                        selected
                          ? 'border-blue-500 bg-blue-600/15 text-blue-700 dark:bg-blue-600/20 dark:text-blue-200'
                          : 'border-slate-300 bg-slate-50 text-slate-600 hover:text-slate-900 dark:border-slate-700/80 dark:bg-[#0B0F17] dark:text-slate-400 dark:hover:text-slate-200'
                      }`}
                    >
                      {pair}{pair === active2gs?.primaryPair ? ' · Primary' : ''}
                    </button>
                  );
                })}
              </div>
            </div>

            {/* Timeframe */}
            <div>
              <label className="block text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1">
                Timeframe
              </label>
              <select
                value={config.timeframe}
                onChange={(e) =>
                  setConfig((c) => ({ ...c, timeframe: e.target.value as Timeframe }))
                }
                className={inputClass}
              >
                {timeframeChoices.map((tf) => (
                  <option key={tf} value={tf}>
                    {tf}
                  </option>
                ))}
              </select>
            </div>

            {/* History Length */}
            <div>
              <label className="block text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1">
                History Length
              </label>
              <select
                value={config.historyLength}
                onChange={(e) =>
                  setConfig((c) => ({
                    ...c,
                    historyLength: e.target.value as HistoryLength,
                  }))
                }
                className={inputClass}
              >
                {HISTORY_LENGTHS.map((hl) => (
                  <option key={hl} value={hl}>
                    {hl}
                  </option>
                ))}
              </select>
            </div>

            {/* Broker / Account Type */}
            <div>
              <label className="block text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1">
                Broker / Account Type
              </label>
              <select
                value={config.brokerAccountType}
                onChange={(e) =>
                  setConfig((c) => ({
                    ...c,
                    brokerAccountType: e.target.value as BrokerAccountType,
                  }))
                }
                className={inputClass}
              >
                {ACCOUNT_TYPES.map((at) => (
                  <option key={at} value={at}>
                    {at}
                  </option>
                ))}
              </select>
            </div>

            {/* Starting Balance + Currency */}
            <div>
              <label className="block text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1">
                Starting Balance (min 100)
              </label>
              <div className="flex gap-2">
                <input
                  type="number"
                  min={100}
                  step={100}
                  value={config.startingBalance}
                  onChange={(e) =>
                    setConfig((c) => ({
                      ...c,
                      startingBalance: Number(e.target.value),
                    }))
                  }
                  className={`${inputClass} font-mono`}
                />
                <select
                  value={config.currency}
                  onChange={(e) =>
                    setConfig((c) => ({
                      ...c,
                      currency: e.target.value as CurrencyCode,
                    }))
                  }
                  aria-label="Account currency"
                  className="rounded-lg border border-slate-300 bg-slate-50 dark:border-slate-700/80 dark:bg-[#0B0F17] px-2.5 py-2 font-mono text-xs text-slate-900 dark:text-slate-100 focus:border-blue-500 focus:outline-none"
                >
                  {CURRENCIES.map((cur) => (
                    <option key={cur} value={cur}>
                      {cur}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {/* Leverage */}
            <div>
              <label className="block text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1">
                Leverage
              </label>
              <select
                value={config.leverage}
                onChange={(e) =>
                  setConfig((c) => ({ ...c, leverage: Number(e.target.value) }))
                }
                className={`${inputClass} font-mono`}
              >
                {LEVERAGES.map((lev) => (
                  <option key={lev} value={lev}>
                    1:{lev}
                  </option>
                ))}
              </select>
            </div>

            {/* Risk per trade % */}
            <div>
              <label className="block text-[11px] font-medium text-slate-500 dark:text-slate-400 mb-1">
                Risk Per Trade (%)
              </label>
              <input
                type="number"
                min={0.1}
                max={active2gs ? 1 : 10}
                step={0.1}
                value={config.riskPerTradePercent}
                onChange={(e) =>
                  setConfig((c) => ({
                    ...c,
                    riskPerTradePercent: Number(e.target.value),
                  }))
                }
                className={`${inputClass} font-mono`}
              />
              <p className="mt-1 text-[10px] text-slate-400 dark:text-slate-500">
                {active2gs ? '2GS uses this risk setting up to 1% per trade.' : config.applyLiveRiskRules
                  ? 'Ignored while live risk rules are on: the balance tier sets the risk %.'
                  : 'Used for every trade when live risk rules are off.'}
              </p>
            </div>

            {/* Live risk rules */}
            <div className="flex items-start gap-2 sm:col-span-2">
              <input
                id="applyLiveRiskRules"
                type="checkbox"
                checked={config.applyLiveRiskRules ?? true}
                onChange={(e) =>
                  setConfig((c) => ({ ...c, applyLiveRiskRules: e.target.checked }))
                }
                className="mt-0.5 h-3.5 w-3.5 rounded border-slate-300 dark:border-slate-700"
              />
              <label
                htmlFor="applyLiveRiskRules"
                className="text-[11px] text-slate-600 dark:text-slate-300"
              >
                {active2gs ? 'Apply 2GS session and daily limits' : 'Apply live risk rules'}
                <span className="block text-[10px] text-slate-400 dark:text-slate-500">
                  {active2gs
                    ? 'Up to two trades per session. Stop after the session loss limit or two losses in one day.'
                    : 'Balance-based risk tiers, at most two trades a day, and the daily loss stop.'}
                </span>
              </label>
            </div>
          </div>

          {/* Strategy variant and which part of the data to use */}
          <div className="border-t border-slate-200 dark:border-slate-800/80 pt-4 space-y-3">
            <p className="text-[11px] font-semibold text-slate-700 dark:text-slate-300">
              Test Setup
            </p>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <div>
                <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                  Stop / target model
                </label>
                <select
                  value={config.exitMode ?? 'strategy'}
                  onChange={(e) =>
                    setConfig((c) => ({
                      ...c,
                      exitMode: e.target.value as BacktestConfig['exitMode'],
                    }))
                  }
                  className={`${inputClass} py-1.5 px-2.5`}
                >
                  <option value="strategy">Strategy fixed / structural / ACS</option>
                  <option value="atr_comparison">ATR(14) comparison</option>
                </select>
                <p className="mt-1 text-[10px] text-slate-400 dark:text-slate-500">
                  Strategy mode uses the selected strategy's own exit rules. ATR comparison overrides them.
                </p>
              </div>
              {settingsInfo && settingsInfo.variants.length > 0 && (
                <div>
                  <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                    Strategy variant
                  </label>
                  <select
                    value={variant}
                    onChange={(e) => setVariant(e.target.value)}
                    className={`${inputClass} font-mono py-1.5 px-2.5`}
                  >
                    {settingsInfo.variants.map((v) => (
                      <option key={v} value={v}>
                        {v}
                        {v === settingsInfo.defaultVariant ? ' (default)' : ''}
                      </option>
                    ))}
                  </select>
                </div>
              )}
              <div>
                <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                  Data used
                </label>
                <select
                  value={dataPart}
                  onChange={(e) => setDataPart(e.target.value as DataPart)}
                  className={`${inputClass} py-1.5 px-2.5`}
                >
                  <option value="all">Whole period</option>
                  <option value="tuning">Tuning part (first {100 - finalCheckPercent}%)</option>
                  <option value="final_check">Final check (last {finalCheckPercent}%)</option>
                </select>
              </div>
              {dataPart !== 'all' && (
                <div>
                  <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                    Kept for the final check (%)
                  </label>
                  <input
                    type="number"
                    min={5}
                    max={50}
                    step={5}
                    value={finalCheckPercent}
                    onChange={(e) => setFinalCheckPercent(Number(e.target.value))}
                    className={`${inputClass} font-mono py-1.5 px-2.5`}
                  />
                </div>
              )}
            </div>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div>
                <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                  ACS lookback (trading days)
                </label>
                <input
                  type="number"
                  min={0}
                  max={365}
                  step={1}
                  value={config.acsLookbackDays ?? 0}
                  onChange={(e) =>
                    setConfig((c) => ({ ...c, acsLookbackDays: Number(e.target.value) }))
                  }
                  className={`${inputClass} font-mono py-1.5 px-2.5`}
                />
                <p className="mt-1 text-[10px] text-slate-400 dark:text-slate-500">
                  0 keeps today’s exact average of up to 20 closed candles. Enter 1 or more to average
                  candle ranges from that many recent UTC dates with market candles.
                </p>
              </div>
            </div>
            {dataPart === 'tuning' && (
              <p className="rounded-lg border border-blue-500/30 bg-blue-500/10 px-3 py-2 text-[11px] text-blue-700 dark:text-blue-200">
                Try your settings on this part only. The last {finalCheckPercent}% of the candles stays
                untouched for one final check, so the settings are not just fitted to what you have already seen.
              </p>
            )}
            {dataPart === 'final_check' && (
              <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-[11px] text-amber-800 dark:text-amber-200">
                Use the final check sparingly. Once you change settings because of what you see here, it
                is no longer a fair test. Use the same History Length as when tuning.
              </p>
            )}
          </div>

          {/* Strategy settings */}
          <details className="border-t border-slate-200 dark:border-slate-800/80 pt-4">
            <summary className="cursor-pointer text-[11px] font-semibold text-slate-700 dark:text-slate-300">
              Strategy settings{' '}
              <span className="font-normal text-slate-500 dark:text-slate-400">
                ({changedCount > 0 ? `${changedCount} changed` : 'all at defaults'})
              </span>
            </summary>
            <div className="mt-3 space-y-4">
              {settingsError && (
                <p className="text-xs text-red-600 dark:text-red-400">{settingsError}</p>
              )}
              {!settingsError && settingList.length === 0 && (
                <p className="text-[11px] text-slate-500 dark:text-slate-400">
                  No changeable settings were found for this strategy.
                </p>
              )}
              {ownSettings.length > 0 && (
                <div className="space-y-2">
                  <p className="text-[11px] font-medium text-slate-600 dark:text-slate-300">
                    This strategy
                  </p>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {ownSettings.map(renderSetting)}
                  </div>
                </div>
              )}
              {sharedSettings.length > 0 && (
                <div className="space-y-2">
                  <p className="text-[11px] font-medium text-slate-600 dark:text-slate-300">
                    Stops, targets and filters shared by all strategies
                  </p>
                  <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                    {sharedSettings.map(renderSetting)}
                  </div>
                </div>
              )}
              {changedCount > 0 && (
                <button
                  type="button"
                  onClick={() => setSettingValues({})}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-slate-100 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-200 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  Reset all to defaults
                </button>
              )}
            </div>
          </details>

          {/* Execution Cost Settings */}
          <div className="border-t border-slate-200 dark:border-slate-800/80 pt-4">
            <p className="text-[11px] font-semibold text-slate-700 dark:text-slate-300 mb-3">
              Transaction Cost Assumptions
            </p>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <div>
                <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                  Spread (pips)
                </label>
                <input
                  type="number"
                  min={0}
                  step={0.1}
                  placeholder="Auto (instrument default)"
                  value={costInputValue(config.costs.spreadPips)}
                  onChange={(e) =>
                    setConfig((c) => ({
                      ...c,
                      costs: { ...c.costs, spreadPips: parseCostInput(e.target.value) },
                    }))
                  }
                  className={`${inputClass} font-mono py-1.5 px-2.5`}
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                  Commission / Lot / Side ({config.currency})
                </label>
                <input
                  type="number"
                  min={0}
                  step={5}
                  placeholder="Auto (instrument default)"
                  value={costInputValue(config.costs.commissionPerLot)}
                  onChange={(e) =>
                    setConfig((c) => ({
                      ...c,
                      costs: {
                        ...c.costs,
                        commissionPerLot: parseCostInput(e.target.value),
                      },
                    }))
                  }
                  className={`${inputClass} font-mono py-1.5 px-2.5`}
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                  Slippage (pips)
                </label>
                <input
                  type="number"
                  min={0}
                  step={0.05}
                  placeholder="Auto (instrument default)"
                  value={costInputValue(config.costs.slippagePips)}
                  onChange={(e) =>
                    setConfig((c) => ({
                      ...c,
                      costs: { ...c.costs, slippagePips: parseCostInput(e.target.value) },
                    }))
                  }
                  className={`${inputClass} font-mono py-1.5 px-2.5`}
                />
              </div>
              <div>
                <label className="block text-[11px] text-slate-500 dark:text-slate-400 mb-1">
                  Swap / Night ({config.currency}) - not modeled
                </label>
                <input
                  type="number"
                  disabled
                  step={1}
                  value={config.costs.swapPerNight}
                  className={`${inputClass} font-mono py-1.5 px-2.5 opacity-60`}
                />
              </div>
            </div>
          </div>

          {formError && (
            <p className="text-xs text-red-600 dark:text-red-400">{formError}</p>
          )}

          {/* Action & Progress Bar */}
          <div className="flex flex-wrap items-center justify-between gap-4 border-t border-slate-200 dark:border-slate-800/80 pt-4">
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                onClick={handleRunBacktest}
                disabled={isRunning}
                className="inline-flex items-center gap-2 rounded-lg bg-blue-600 px-5 py-2.5 text-xs font-semibold text-white hover:bg-blue-500 disabled:opacity-50 transition-colors whitespace-nowrap"
              >
                <Play className="h-3.5 w-3.5" />
                {isRunning ? 'Simulation Running...' : 'Run Backtest'}
              </button>
              <button
                type="button"
                onClick={handleRunAllBacktests}
                disabled={isRunning}
                className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-4 py-2.5 text-xs font-semibold text-white hover:bg-indigo-500 disabled:opacity-50 transition-colors whitespace-nowrap"
              >
                <Play className="h-3.5 w-3.5" />
                Run all instruments
              </button>
              <button
                type="button"
                onClick={handleCheckBrokerSymbols}
                disabled={symbolCheckLoading}
                className="inline-flex items-center gap-2 rounded-lg border border-slate-300 px-4 py-2.5 text-xs font-semibold text-slate-700 hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800 transition-colors whitespace-nowrap"
              >
                <ShieldCheck className="h-3.5 w-3.5" />
                {symbolCheckLoading ? 'Checking...' : 'Check broker symbols'}
              </button>
              <label className="inline-flex items-center gap-2 text-xs text-slate-700 dark:text-slate-300">
                <input
                  type="checkbox"
                  checked={useStoredData}
                  disabled={isRunning}
                  onChange={(event) => setUseStoredData(event.target.checked)}
                  className="rounded border-slate-400 text-blue-600"
                />
                Use stored data (skip the cTrader refresh)
              </label>

              {isRunning && (
                <button
                  type="button"
                  onClick={handleCancelBacktest}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-red-500/40 bg-red-500/15 px-3.5 py-2.5 text-xs font-medium text-red-700 dark:text-red-300 hover:bg-red-500/25 transition-colors whitespace-nowrap"
                >
                  <Square className="h-3.5 w-3.5" />
                  Cancel
                </button>
              )}
              <p className="basis-full text-[11px] text-slate-500 dark:text-slate-400">
                When checked, each batch run uses candles already stored on this computer. The pooled report shows the last stored candle date for each instrument. Current broker specifications and any required currency conversion may still be needed.
              </p>
            </div>

            {job && (
              <div className="flex-1 min-w-[240px] max-w-md space-y-1.5">
                <div className="flex items-center justify-between text-[11px]">
                  <span className="text-slate-600 dark:text-slate-300 truncate">{job.currentStep}</span>
                  <span className="font-mono text-slate-800 dark:text-slate-200 tabular-nums ml-2">
                    {job.progressPercent}%
                  </span>
                </div>
                <div className="h-2 w-full overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
                  <div
                    className={`h-full transition-all duration-300 ${
                      job.status === 'cancelled'
                        ? 'bg-amber-500'
                        : job.status === 'completed'
                        ? 'bg-emerald-500'
                        : 'bg-blue-500'
                    }`}
                    style={{ width: `${job.progressPercent}%` }}
                  />
                </div>
                <div className="flex items-center justify-between text-[11px]">
                  <span className="text-slate-500 dark:text-slate-400">{timerLabel}</span>
                  {runTiming && (
                    <BacktestElapsedTimer
                      key={runTiming.startedAt}
                      startedAt={runTiming.startedAt}
                      stoppedAt={runTiming.stoppedAt}
                    />
                  )}
                </div>
              </div>
            )}
          </div>

          {(symbolCheckError || symbolCheck) && (
            <section className="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-[#0B0F17]">
              <h3 className="text-xs font-semibold text-slate-800 dark:text-slate-100">
                cTrader symbol check (read-only)
              </h3>
              <p className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
                Shows live broker values only. Volume fields are in hundredths and are divided by 100 for display. Backtests compare quote asset IDs with live EURUSD IDs and skip mismatches; this check never places orders.
              </p>
              {symbolCheckError && (
                <p role="alert" className="mt-2 text-xs text-red-600 dark:text-red-400">
                  {symbolCheckError}
                </p>
              )}
              {symbolCheck && (
                <>
                  <p className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
                    Checked {new Date(symbolCheck.checkedAt).toLocaleString()}. {symbolCheck.note}
                  </p>
                  <div className="mt-2 overflow-x-auto">
                    <table className="min-w-[1400px] w-full text-left text-[11px]">
                      <thead className="text-slate-500 dark:text-slate-400">
                        <tr className="border-b border-slate-200 dark:border-slate-800">
                          <th className="px-2 py-1.5">Instrument / feed</th>
                          <th className="px-2 py-1.5">Broker symbol / DAX match</th>
                          <th className="px-2 py-1.5">Base asset ID</th>
                          <th className="px-2 py-1.5">Quote asset ID</th>
                          <th className="px-2 py-1.5">lotSize</th>
                          <th className="px-2 py-1.5">minVolume</th>
                          <th className="px-2 py-1.5">stepVolume</th>
                          <th className="px-2 py-1.5">maxVolume</th>
                          <th className="px-2 py-1.5">Pip position</th>
                          <th className="px-2 py-1.5">Quote currency</th>
                          <th className="px-2 py-1.5">Missing fields</th>
                        </tr>
                      </thead>
                      <tbody className="text-slate-700 dark:text-slate-300">
                        {symbolCheck.instruments.map((item) => {
                          const formatVolume = (
                            raw: number | null,
                            units: number | null
                          ) =>
                            raw === null
                              ? 'Not returned'
                              : `${raw.toLocaleString()} (${units === null ? 'unit conversion unavailable' : `${units.toLocaleString()} units`})`;
                          return (
                            <tr
                              key={item.instrument}
                              className="border-b border-slate-200/70 dark:border-slate-800/70"
                            >
                              <td className="px-2 py-1.5">
                                <span className="font-medium">{item.instrument}</span>
                                <span className="block text-slate-500 dark:text-slate-400">
                                  {item.connectionState}: {item.connectionMessage}
                                </span>
                              </td>
                              <td className="px-2 py-1.5">
                                {item.brokerSymbolName ?? 'Not received'}
                                {item.instrument === 'DAX' && (
                                  <span className="block text-slate-500 dark:text-slate-400">
                                    Matched alias: {item.matchedAlias ?? 'none'}; fallback candidates: {item.daxAliasCandidates.join(', ')}
                                  </span>
                                )}
                              </td>
                              <td className="px-2 py-1.5 font-mono">
                                {item.baseAssetId ?? 'Not returned'}
                              </td>
                              <td className="px-2 py-1.5 font-mono">
                                {item.quoteAssetId ?? 'Not returned'}
                              </td>
                              <td className="px-2 py-1.5 font-mono">
                                {formatVolume(item.lotSize, item.volumeUnitsFromCents.lotSize)}
                              </td>
                              <td className="px-2 py-1.5 font-mono">
                                {formatVolume(item.minVolume, item.volumeUnitsFromCents.minVolume)}
                              </td>
                              <td className="px-2 py-1.5 font-mono">
                                {formatVolume(item.stepVolume, item.volumeUnitsFromCents.stepVolume)}
                              </td>
                              <td className="px-2 py-1.5 font-mono">
                                {formatVolume(item.maxVolume, item.volumeUnitsFromCents.maxVolume)}
                              </td>
                              <td className="px-2 py-1.5 font-mono">
                                {item.pipPosition ?? 'Not returned'}
                              </td>
                              <td className="px-2 py-1.5">
                                {item.quoteCurrency ?? item.quoteCurrencyNote}
                              </td>
                              <td className="px-2 py-1.5">
                                {item.missingFields.length > 0
                                  ? item.missingFields.join(', ')
                                  : 'None'}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </>
              )}
            </section>
          )}
        </section>

        {/* Saved Backtests List (4 cols) */}
        <PanelShell
          className="xl:col-span-4"
          title="Saved Backtests"
          subtitle="Reopen or select 2 to compare"
          isLoading={savedLoading}
          error={savedError}
          isEmpty={savedRuns.length === 0}
          emptyTitle="No saved backtests"
          emptyDescription="Run a simulation to store results for reopening and side-by-side comparison."
          onRetry={loadInitialData}
          skeletonRows={4}
          headerRight={
            compareIds.length === 2 ? (
              <button
                type="button"
                onClick={handleCompareSelected}
                disabled={comparing}
                className="inline-flex items-center gap-1.5 rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-500 whitespace-nowrap"
              >
                <Columns2 className="h-3.5 w-3.5" />
                {comparing ? 'Loading...' : 'Compare (2)'}
              </button>
            ) : (
              <span className="text-[11px] text-slate-500">
                {compareIds.length}/2 selected
              </span>
            )
          }
        >
          {deleteError && (
            <p role="alert" className="mb-3 text-xs text-red-600 dark:text-red-400">
              {deleteError}
            </p>
          )}
          <div className="max-h-[420px] overflow-y-auto space-y-2.5 pr-1">
            {savedRuns.map((run) => {
              const isSelected = activeResult?.id === run.id && !compareResults;
              const isChecked = compareIds.includes(run.id);
              return (
                <div
                  key={run.id}
                  className={`rounded-lg border p-3 transition-colors ${
                    isSelected
                      ? 'border-blue-500/50 bg-blue-500/10'
                      : 'border-slate-200 bg-slate-50 hover:border-slate-300 dark:border-slate-800 dark:bg-[#0B0F17] dark:hover:border-slate-700'
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-start gap-2.5 min-w-0">
                      <input
                        type="checkbox"
                        checked={isChecked}
                        disabled={run.kind === 'pooled'}
                        onChange={() => handleToggleCompareSelection(run.id)}
                        aria-label={
                          run.kind === 'pooled'
                            ? `${run.name} cannot be compared as a single-instrument run`
                            : `Select ${run.name} for comparison`
                        }
                        className="mt-1 rounded border-slate-400 dark:border-slate-600 bg-white dark:bg-slate-900 text-blue-600"
                      />
                      <div className="min-w-0">
                        <button
                          type="button"
                          title={run.name}
                          onClick={() => handleOpenSaved(run.id)}
                          aria-controls="backtest-results"
                          aria-current={isSelected || undefined}
                          className="block max-w-full truncate text-left text-xs font-semibold text-slate-900 hover:underline dark:text-slate-100"
                        >
                          {run.name}
                        </button>
                        <p className="mt-0.5 text-[11px] text-slate-500 dark:text-slate-400">
                          {run.timeframe} · {run.historyLength} · {formatDateTime(run.createdAt)}
                        </p>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={() => {
                        setDeleteError(null);
                        setDeleteTargetId(run.id);
                      }}
                      className="rounded p-1 text-slate-400 hover:bg-slate-200 hover:text-red-600 dark:text-slate-500 dark:hover:bg-slate-800 dark:hover:text-red-400 transition-colors"
                      aria-label={`Delete ${run.name}`}
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  </div>

                  <div className="mt-2.5 flex items-center justify-between border-t border-slate-200 dark:border-slate-800/70 pt-2 text-[11px]">
                    <div className="flex items-center gap-3 font-mono tabular-nums">
                      <span
                        className={
                          run.netProfit === null || run.netProfit >= 0
                            ? 'text-emerald-600 dark:text-emerald-400 font-semibold'
                            : 'text-red-600 dark:text-red-400 font-semibold'
                        }
                      >
                        {run.netReturnPercent >= 0 ? '+' : ''}
                        {run.netReturnPercent.toFixed(1)}%
                      </span>
                      <span className="text-slate-500 dark:text-slate-400">WR {run.winRate.toFixed(1)}%</span>
                      <span className="text-slate-500 dark:text-slate-400">PF {run.profitFactor.toFixed(2)}</span>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleOpenSaved(run.id)}
                      aria-controls="backtest-results"
                      aria-label={`Open ${run.name}`}
                      className="inline-flex items-center gap-1 font-medium text-blue-600 hover:text-blue-500 dark:text-blue-400 dark:hover:text-blue-300 whitespace-nowrap"
                    >
                      <FolderOpen className="h-3 w-3" />
                      Open
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </PanelShell>
      </div>

      {/* Side-by-Side Comparison View OR Active Single Backtest Results */}
      <section
        id="backtest-results"
        ref={resultsPanel}
        aria-label="Backtest results"
        aria-busy={resultLoading && !compareResults}
        tabIndex={-1}
        className="scroll-mt-24"
      >
        {compareResults ? (
          <ComparisonPanel
            runs={compareResults}
            onClose={() => setCompareResults(null)}
          />
        ) : (
          <PanelShell
            title="Simulation Results"
            subtitle="Detailed analytics across performance, market conditions, SL/TP grid, MAE/MFE, grades, and robustness"
            isLoading={resultLoading}
            error={resultError}
            isEmpty={!activeResult}
            emptyTitle="No backtest result loaded"
            emptyDescription="Run a new backtest above or select a saved simulation from the Saved Backtests panel."
            onRetry={() => {
              const id = requestedResultId.current;
              if (id) void openResult(id);
              else void loadInitialData();
            }}
            skeletonHeightClass="h-96"
          >
            {activeResult && (
              activeResult.kind === 'pooled'
                ? <PooledBacktestResultsView result={activeResult} />
                : <BacktestResultsView result={activeResult} />
            )}
          </PanelShell>
        )}
      </section>

      <ConfirmDialog
        open={Boolean(deleteTargetId)}
        title="Delete Saved Backtest?"
        description="This removes the saved simulation snapshot from your history. It does not affect live trades or strategies."
        confirmLabel="Delete"
        variant="danger"
        onConfirm={handleDeleteBacktest}
        onCancel={() => setDeleteTargetId(null)}
      />
    </div>
  );
}

function ComparisonPanel({
  runs,
  onClose,
}: {
  runs: [BacktestResult, BacktestResult];
  onClose: () => void;
}) {
  const { theme } = useAppContext();
  const isDark = theme === 'dark';
  const [a, b] = runs;
  const extrasA = a.config as BacktestConfig & RunExtras;
  const extrasB = b.config as BacktestConfig & RunExtras;

  const maxLen = Math.max(a.overview.equityCurve.length, b.overview.equityCurve.length);
  const chartData = Array.from({ length: maxLen }).map((_, i) => {
    const ptA = a.overview.equityCurve[Math.min(i, a.overview.equityCurve.length - 1)];
    const ptB = b.overview.equityCurve[Math.min(i, b.overview.equityCurve.length - 1)];
    const retA =
      ((ptA.equity - a.config.startingBalance) / a.config.startingBalance) * 100;
    const retB =
      ((ptB.equity - b.config.startingBalance) / b.config.startingBalance) * 100;
    return {
      step: i,
      date: ptA.date,
      runA: Math.round(retA * 100) / 100,
      runB: Math.round(retB * 100) / 100,
    };
  });

  const rows: Array<{
    metric: string;
    valA: string;
    valB: string;
  }> = [
    { metric: 'Strategy', valA: a.strategyName, valB: b.strategyName },
    { metric: 'Variant', valA: extrasA.variant ?? 'n/a', valB: extrasB.variant ?? 'n/a' },
    { metric: 'Settings changed', valA: describeSettings(extrasA), valB: describeSettings(extrasB) },
    { metric: 'Data used', valA: describeDataPart(extrasA), valB: describeDataPart(extrasB) },
    { metric: 'Pairs', valA: a.config.pairs.join(', '), valB: b.config.pairs.join(', ') },
    { metric: 'Timeframe / History', valA: `${a.config.timeframe} · ${a.config.historyLength}`, valB: `${b.config.timeframe} · ${b.config.historyLength}` },
    {
      metric: 'Net Profit',
      valA: `${formatCurrency(a.overview.netProfit, a.config.currency, { signed: true })} (${a.overview.netReturnPercent.toFixed(1)}%)`,
      valB: `${formatCurrency(b.overview.netProfit, b.config.currency, { signed: true })} (${b.overview.netReturnPercent.toFixed(1)}%)`,
    },
    { metric: 'Win Rate', valA: `${a.overview.winRate.toFixed(1)}%`, valB: `${b.overview.winRate.toFixed(1)}%` },
    { metric: 'Expectancy (R)', valA: `${a.overview.expectancyR.toFixed(2)}R`, valB: `${b.overview.expectancyR.toFixed(2)}R` },
    { metric: 'Profit Factor', valA: a.overview.profitFactor.toFixed(2), valB: b.overview.profitFactor.toFixed(2) },
    { metric: 'Max Drawdown', valA: `-${a.overview.maxDrawdownPercent.toFixed(2)}%`, valB: `-${b.overview.maxDrawdownPercent.toFixed(2)}%` },
    { metric: 'Longest Losing Streak', valA: `${a.overview.longestLosingStreak}`, valB: `${b.overview.longestLosingStreak}` },
    { metric: 'Sharpe Ratio', valA: a.overview.sharpeRatio.toFixed(2), valB: b.overview.sharpeRatio.toFixed(2) },
  ];

  return (
    <section className="rounded-xl border border-blue-500/40 bg-white dark:bg-[#111824] p-5 space-y-6">
      <div className="flex items-center justify-between gap-4 border-b border-slate-200 dark:border-slate-800 pb-3">
        <div>
          <h2 className="text-base font-bold text-slate-900 dark:text-slate-100">
            Side-by-Side Backtest Comparison
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Comparing cumulative return (%) and statistical metrics across two saved runs.
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-slate-100 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-200 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700"
        >
          <X className="h-3.5 w-3.5" />
          Exit Comparison
        </button>
      </div>

      <div className="h-72 w-full">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={chartData} margin={{ top: 8, right: 16, left: 0, bottom: 0 }}>
            <CartesianGrid stroke={isDark ? '#1E293B' : '#E2E8F0'} strokeDasharray="3 3" vertical={false} />
            <XAxis
              dataKey="date"
              stroke={isDark ? '#64748B' : '#94A3B8'}
              tick={{ fill: isDark ? '#94A3B8' : '#475569', fontSize: 11 }}
              minTickGap={24}
            />
            <YAxis
              stroke={isDark ? '#64748B' : '#94A3B8'}
              tick={{ fill: isDark ? '#94A3B8' : '#475569', fontSize: 11 }}
              tickFormatter={(v) => `${v}%`}
            />
            <Tooltip
              contentStyle={{
                backgroundColor: isDark ? '#0E141F' : '#FFFFFF',
                borderColor: isDark ? '#334155' : '#CBD5E1',
                color: isDark ? '#F1F5F9' : '#0F172A',
                borderRadius: '8px',
                fontSize: '12px',
              }}
              formatter={(v) => [`${Number(v ?? 0).toFixed(2)}%`]}
            />
            <Legend />
            <Line type="monotone" dataKey="runA" name={a.name} stroke="#10B981" strokeWidth={2} dot={false} />
            <Line type="monotone" dataKey="runB" name={b.name} stroke="#3B82F6" strokeWidth={2} dot={false} />
          </LineChart>
        </ResponsiveContainer>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr className="border-b border-slate-200 dark:border-slate-800 text-slate-500 dark:text-slate-400">
              <th className="py-2 pr-4 font-medium">Metric</th>
              <th className="py-2 px-4 font-medium text-emerald-700 dark:text-emerald-300">{a.name}</th>
              <th className="py-2 pl-4 font-medium text-blue-700 dark:text-blue-300">{b.name}</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-200 dark:divide-slate-800/70">
            {rows.map((r) => (
              <tr key={r.metric}>
                <td className="py-2.5 pr-4 font-medium text-slate-500 dark:text-slate-400">{r.metric}</td>
                <td className="py-2.5 px-4 font-mono tabular-nums break-words text-slate-900 dark:text-slate-100">{r.valA}</td>
                <td className="py-2.5 pl-4 font-mono tabular-nums break-words text-slate-900 dark:text-slate-100">{r.valB}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
