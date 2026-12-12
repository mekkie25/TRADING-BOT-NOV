import { useEffect, useState, type FormEvent } from 'react';
import { CalendarDays, FlaskConical, History, Play, Square, TrendingUp } from 'lucide-react';
import { Link } from 'react-router-dom';
import { api } from '../services/api';
import { researchApi, type AiStudyJob, type AiStudyRequest, type StudyMetrics, type StudyTrial } from '../services/researchApi';
import type { SavedBacktestSummary, Strategy } from '../types';
import { formatDateTime } from '../utils/formatters';

const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday'];
const PANEL = 'rounded-xl border border-slate-200 bg-white dark:border-slate-800 dark:bg-[#111824]';
const CONTROL = 'mt-1.5 w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-blue-500 disabled:opacity-50 dark:border-slate-700 dark:bg-[#0B0F17]';
const PRIMARY = 'inline-flex items-center justify-center gap-2 rounded-md bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-500 disabled:opacity-50';

function active(job: AiStudyJob) {
  return job.status === 'running' || job.status === 'cancelling';
}

function signed(value: number | null, unit: string) {
  return value === null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}${unit}`;
}

function tone(value: number | null) {
  if (value === null || value === 0) return '';
  return value > 0 ? 'text-emerald-700 dark:text-emerald-400' : 'text-rose-700 dark:text-rose-400';
}

function trialSettings(trial: StudyTrial, fixedPriceUnit?: number) {
  if (trial.stop === null) return 'Original exit settings';
  const show = (multiple: number) => trial.basis === 'fixed' && fixedPriceUnit !== undefined
    ? Number((multiple * fixedPriceUnit).toPrecision(5)).toString()
    : `${multiple}×`;
  return `Stop ${show(trial.stop)} · ${trial.target === null ? 'original target' : `target ${show(trial.target)}`}${trial.basis === 'fixed' ? ' in price units' : ' candle range'}`;
}

function StudyResults({ job, name, replayDay, running }: { job: AiStudyJob; name: string; replayDay: (day: number) => void; running: boolean }) {
  const result = job.result;
  if (!result) return null;
  const rows: Array<{ label: string; settings?: string; train: StudyMetrics; check: StudyMetrics; selected?: boolean }> = [
    { label: 'Original', ...result.baseline },
    ...result.variants.map((trial) => ({
      ...trial, settings: trialSettings(trial, result.fixedPriceUnit),
      selected: job.request.kind === 'exits' && trial.basis === result.selectedBasis,
    })),
  ];
  return (
    <div className="space-y-4">
      <section className={`${PANEL} p-4 sm:p-5`} aria-labelledby="ai-findings">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <h2 id="ai-findings" className="font-display text-lg font-bold">Study findings</h2>
            <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">{name} · {job.timeframe}</p>
          </div>
          <span className="rounded-md bg-slate-100 px-2.5 py-1 text-xs text-slate-600 dark:bg-slate-800 dark:text-slate-300">
            Check {result.checkStart.slice(0, 10)} to {result.lastTime.slice(0, 10)}
          </span>
        </div>
        <div className="mt-4 grid gap-3 lg:grid-cols-2">
          {result.findings.map((finding) => (
            <div key={finding.title} className={`rounded-lg border px-4 py-3 ${finding.tone === 'positive'
              ? 'border-emerald-600/30 bg-emerald-500/10 dark:border-emerald-400/25'
              : 'border-slate-200 bg-slate-50 dark:border-slate-800 dark:bg-[#0B0F17]'}`}>
              <h3 className="text-sm font-semibold">{finding.title}</h3>
              <p className="mt-1 text-sm text-slate-700 dark:text-slate-300">{finding.detail}</p>
            </div>
          ))}
        </div>
      </section>

      <section className={`${PANEL} p-4 sm:p-5`} aria-labelledby="ai-comparison">
        <h2 id="ai-comparison" className="font-display text-base font-bold">Variant comparison</h2>
        <p className="mt-1 text-xs text-slate-600 dark:text-slate-400">The first 70% of stored candles is the training period. The latest 30% checks the settings selected on training data. Returns include saved trading costs.</p>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-sm tabular-nums">
            <thead className="border-b border-slate-200 text-xs text-slate-600 dark:border-slate-800 dark:text-slate-400">
              <tr><th scope="col" className="py-2 pr-4">Variant</th><th scope="col" className="px-2 py-2">Train return</th><th scope="col" className="px-2 py-2">Check return</th><th scope="col" className="px-2 py-2">Check trades</th><th scope="col" className="px-2 py-2">Check avg. R</th><th scope="col" className="px-2 py-2">Check drawdown</th></tr>
            </thead>
            <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
              {rows.map((row) => (
                <tr key={row.label} className={row.selected ? 'bg-blue-500/5 dark:bg-blue-400/5' : ''}>
                  <th scope="row" className="min-w-40 py-2.5 pr-4 font-medium">
                    {row.label}
                    {row.settings && <span className="mt-0.5 block text-xs font-normal text-slate-600 dark:text-slate-400">{row.settings}</span>}
                    {row.selected && <span className="mt-0.5 block text-xs text-blue-700 dark:text-blue-300">Selected on training</span>}
                  </th>
                  <td className={`whitespace-nowrap px-2 ${tone(row.train.netReturnPercent)}`}>{signed(row.train.netReturnPercent, '%')}</td>
                  <td className={`whitespace-nowrap px-2 font-semibold ${tone(row.check.netReturnPercent)}`}>{signed(row.check.netReturnPercent, '%')}</td>
                  <td className="px-2">{row.check.trades}</td>
                  <td className={`whitespace-nowrap px-2 ${tone(row.check.expectancyR)}`}>{signed(row.check.expectancyR, ' R')}</td>
                  <td className="whitespace-nowrap px-2">{row.check.maxDrawdownPercent.toFixed(2)}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {result.trainingTrials && (
          <details className="mt-3 border-t border-slate-200 pt-3 text-sm dark:border-slate-800">
            <summary className="cursor-pointer font-medium text-blue-700 dark:text-blue-300">View all training trials</summary>
            <ul className="mt-2 divide-y divide-slate-100 text-xs dark:divide-slate-800">
              {result.trainingTrials.map((trial) => (
                <li key={`${trial.basis}-${trial.stop}-${trial.target}`} className="flex flex-wrap justify-between gap-x-3 gap-y-1 py-2">
                  <span>{trial.label} · {trialSettings(trial, result.fixedPriceUnit)}</span>
                  <span className="tabular-nums">{signed(trial.train.netReturnPercent, '%')} · {trial.train.trades} trades</span>
                </li>
              ))}
            </ul>
          </details>
        )}
      </section>

      <section className={`${PANEL} p-4 sm:p-5`} aria-labelledby="ai-weekdays">
        <h2 id="ai-weekdays" className="font-display text-base font-bold">Original results by entry day</h2>
        <p className="mt-1 text-xs text-slate-600 dark:text-slate-400">Johannesburg time. A day is flagged when average R is negative in both periods with at least 15 trades in each.</p>
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-sm tabular-nums">
            <thead className="border-b border-slate-200 text-xs text-slate-600 dark:border-slate-800 dark:text-slate-400">
              <tr><th scope="col" className="py-2 pr-4">Entry day</th><th scope="col" className="px-2">Train avg. R</th><th scope="col" className="px-2">Check avg. R</th><th scope="col" className="px-2">Check winners</th><th scope="col" className="px-2"><span className="sr-only">Replay actions</span></th></tr>
            </thead>
            <tbody className="divide-y divide-slate-200 dark:divide-slate-800">
              {result.weekdays.filter((day) => day.weekday < 5 || day.train.trades + day.check.trades > 0).map((day) => (
                <tr key={day.weekday}>
                  <th scope="row" className="py-2.5 pr-4 font-medium">{day.label}{day.negativeBoth && <span className="block text-xs text-rose-700 dark:text-rose-400">Negative in both</span>}</th>
                  <td className={`whitespace-nowrap px-2 ${tone(day.train.expectancyR)}`}>{signed(day.train.expectancyR, ' R')} <span className="text-xs text-slate-600 dark:text-slate-400">({day.train.trades})</span></td>
                  <td className={`whitespace-nowrap px-2 ${tone(day.check.expectancyR)}`}>{signed(day.check.expectancyR, ' R')} <span className="text-xs text-slate-600 dark:text-slate-400">({day.check.trades})</span></td>
                  <td className="whitespace-nowrap px-2">{day.check.wins}/{day.check.trades}</td>
                  <td className="px-2 text-right">
                    <button type="button" aria-label={`Replay without ${day.label}`} disabled={running || day.train.trades + day.check.trades === 0} onClick={() => replayDay(day.weekday)} className="whitespace-nowrap text-xs font-semibold text-blue-700 hover:underline disabled:opacity-40 dark:text-blue-300">Test skip</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  );
}

export function AIResearchPanel({ profiles }: { profiles: Strategy[] }) {
  const [saved, setSaved] = useState<SavedBacktestSummary[]>([]);
  const [studies, setStudies] = useState<AiStudyJob[]>([]);
  const [resultId, setResultId] = useState('');
  const [selectedId, setSelectedId] = useState('');
  const [kind, setKind] = useState<AiStudyRequest['kind']>('exits');
  const [exitStyle, setExitStyle] = useState<NonNullable<AiStudyRequest['exitStyle']>>('managed');
  const [weekday, setWeekday] = useState(3);
  const [custom, setCustom] = useState(false);
  const [stop, setStop] = useState(3);
  const [target, setTarget] = useState(6);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const running = studies.find(active);
  const runningId = running?.jobId;
  const selected = studies.find((study) => study.jobId === selectedId);
  const baseline = saved.find((run) => run.id === resultId);

  function displayName(name: string) {
    const prefix = name.split(' · ')[0];
    const profile = profiles.find((strategy) => strategy.id === prefix);
    return profile ? `${profile.name}${name.slice(prefix.length)}` : name;
  }

  useEffect(() => {
    let disposed = false;
    void Promise.all([api.getSavedBacktests(), researchApi.getAiStudies()]).then(([runs, history]) => {
      if (disposed) return;
      const eligible = runs.filter((run) => run.kind !== 'pooled' && run.pairs?.length === 1 && run.strategyId !== 'validation_trivial');
      const latest = history.studies[0];
      setSaved(eligible);
      setStudies(history.studies);
      setSelectedId(latest?.jobId ?? '');
      setResultId(eligible.some((run) => run.id === latest?.request.resultId) ? latest.request.resultId : eligible[0]?.id ?? '');
    }).catch((err: unknown) => {
      if (!disposed) setError(err instanceof Error ? err.message : 'AI Research could not load.');
    }).finally(() => {
      if (!disposed) setLoading(false);
    });
    return () => { disposed = true; };
  }, []);

  useEffect(() => {
    if (!runningId) return;
    let disposed = false;
    let timer: number;
    const poll = async () => {
      try {
        const update = await researchApi.getAiStudy(runningId);
        if (disposed) return;
        setStudies((current) => current.map((study) => study.jobId === runningId ? update : study));
        if (!active(update)) return;
      } catch {
        try {
          const history = await researchApi.getAiStudies();
          if (disposed) return;
          if (!history.studies.some((study) => study.jobId === runningId)) {
            setStudies(history.studies);
            setError('The study was interrupted. Start it again to complete the comparison.');
            return;
          }
        } catch {
          // The local API may still be restarting.
        }
      }
      if (!disposed) timer = window.setTimeout(poll, document.hidden ? 6000 : 1500);
    };
    timer = window.setTimeout(poll, 1500);
    return () => { disposed = true; window.clearTimeout(timer); };
  }, [runningId]);

  async function start(request: AiStudyRequest) {
    setSubmitting(true);
    setError('');
    try {
      const job = await researchApi.startAiStudy(request);
      setStudies((current) => [job, ...current]);
      setSelectedId(job.jobId);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not start the study.');
    } finally {
      setSubmitting(false);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void start({ resultId, kind, exitStyle, weekday, ...(kind === 'exits' && custom ? { multipliers: { stop, target } } : {}) });
  }

  async function cancel() {
    if (!runningId) return;
    try {
      const update = await researchApi.cancelAiStudy(runningId);
      setStudies((current) => current.map((study) => study.jobId === runningId ? update : study));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not cancel the study.');
    }
  }

  const disabled = loading || submitting || Boolean(running);
  return (
    <div className="space-y-4" aria-label="AI Research studies">
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(240px,0.6fr)]">
        <section className={`${PANEL} p-4 sm:p-5`} aria-labelledby="ai-study-title">
          <div className="flex items-start gap-3">
            <FlaskConical aria-hidden="true" className="mt-0.5 size-5 shrink-0 text-blue-600 dark:text-blue-400" />
            <div>
              <h2 id="ai-study-title" className="font-display text-lg font-bold">Test a trading hypothesis</h2>
              <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">Replay a saved backtest with different stops and targets or test skipping an entry day.</p>
            </div>
          </div>
          <form className="mt-4 space-y-3" onSubmit={submit}>
            <label className="block text-sm font-medium">
              Saved backtest
              <select className={CONTROL} value={resultId} onChange={(e) => setResultId(e.target.value)} disabled={disabled} required>
                <option value="" disabled>{loading ? 'Loading saved runs…' : 'Select a single-instrument run'}</option>
                {saved.map((run) => <option key={run.id} value={run.id}>{displayName(run.name)} · {run.timeframe} · {formatDateTime(run.createdAt)}</option>)}
              </select>
            </label>
            {!loading && !saved.length && <p className="text-sm text-slate-600 dark:text-slate-400">Run a simulation in the <Link to="/backtester" className="font-medium text-blue-700 underline dark:text-blue-300">Backtester</Link> to create a baseline.</p>}
            {baseline && <p className="text-xs text-slate-600 dark:text-slate-400">{baseline.timeframe} · {baseline.historyLength} · {baseline.totalTrades} original trades · {signed(baseline.netReturnPercent, '%')} full-run return</p>}
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="text-sm font-medium">Experiment
                <select className={CONTROL} value={kind} onChange={(e) => setKind(e.target.value as AiStudyRequest['kind'])} disabled={disabled}>
                  <option value="exits">Fixed vs volatility-scaled exits</option>
                  <option value="weekday">Skip a weekday</option>
                </select>
              </label>
              {kind === 'exits' ? (
                <label className="text-sm font-medium">Exit rules
                  <select className={CONTROL} value={exitStyle} onChange={(e) => setExitStyle(e.target.value as typeof exitStyle)} disabled={disabled}>
                    <option value="managed">Change distances, keep management</option>
                    <option value="stop_only">Change the initial stop only</option>
                    <option value="bracket">Use standalone stop and target</option>
                  </select>
                </label>
              ) : (
                <label className="text-sm font-medium">Exclude entries on
                  <select className={CONTROL} value={weekday} onChange={(e) => setWeekday(Number(e.target.value))} disabled={disabled}>
                    {DAYS.map((day, index) => <option key={day} value={index}>{day}</option>)}
                  </select>
                </label>
              )}
            </div>
            {kind === 'exits' && exitStyle === 'stop_only' && (
              <p className="text-xs text-slate-600 dark:text-slate-400">Targets expressed as multiples of risk move with the stop.</p>
            )}
            {kind === 'exits' && (
              <details className="text-sm">
                <summary className="cursor-pointer font-medium text-blue-700 dark:text-blue-300">Customize multipliers</summary>
                <label className="mt-2 flex items-center gap-2"><input type="checkbox" checked={custom} onChange={(e) => setCustom(e.target.checked)} disabled={disabled} /> Use one set of multipliers across all three methods</label>
                {custom && (
                  <div className="mt-2 grid gap-3 sm:grid-cols-2">
                    <label>Stop multiple<input type="number" className={CONTROL} min={0.1} max={20} step={0.1} value={stop} onChange={(e) => setStop(Number(e.target.value))} disabled={disabled} required /></label>
                    {exitStyle !== 'stop_only' && <label>Target multiple<input type="number" className={CONTROL} min={0.1} max={40} step={0.1} value={target} onChange={(e) => setTarget(Number(e.target.value))} disabled={disabled} required /></label>}
                  </div>
                )}
              </details>
            )}
            <button type="submit" disabled={disabled || !resultId} className={PRIMARY}><Play aria-hidden="true" className="size-4" />{submitting ? 'Starting…' : 'Run study'}</button>
          </form>
        </section>

        <section className={`${PANEL} p-4 sm:p-5`} aria-labelledby="ai-history">
          <h2 id="ai-history" className="flex items-center gap-2 font-display text-base font-bold"><History aria-hidden="true" className="size-4 text-blue-600 dark:text-blue-400" /> Recent studies</h2>
          {studies.length ? (
            <ul className="mt-3 max-h-60 space-y-1 overflow-y-auto">
              {studies.map((study) => (
                <li key={study.jobId}>
                  <button type="button" onClick={() => setSelectedId(study.jobId)} aria-current={study.jobId === selectedId || undefined} className={`flex w-full items-start gap-2 rounded-md px-2.5 py-2 text-left text-sm ${study.jobId === selectedId ? 'bg-blue-500/10' : 'hover:bg-slate-100 dark:hover:bg-slate-800'}`}>
                    {study.request.kind === 'weekday' ? <CalendarDays aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-slate-500" /> : <TrendingUp aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-slate-500" />}
                    <span className="min-w-0"><span className="block truncate font-medium">{displayName(study.name)}</span><span className="text-xs text-slate-600 dark:text-slate-400">{study.request.kind === 'weekday' ? `Skip ${DAYS[study.request.weekday ?? 3]}` : 'Exit comparison'} · {study.status}</span></span>
                  </button>
                </li>
              ))}
            </ul>
          ) : <p className="mt-3 text-sm text-slate-600 dark:text-slate-400">{loading ? 'Loading studies…' : 'Completed studies will appear here.'}</p>}
        </section>
      </div>

      {error && <p role="alert" className="rounded-md border border-rose-500/30 bg-rose-500/10 p-3 text-sm text-rose-700 dark:text-rose-300">{error}</p>}
      {running && (
        <div className={`${PANEL} p-4`}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div role="status"><p className="font-semibold">{displayName(running.name)}</p><p className="text-sm text-slate-600 dark:text-slate-400">{running.currentStep}</p></div>
            <button type="button" disabled={running.status === 'cancelling'} onClick={() => void cancel()} className="inline-flex items-center gap-1.5 rounded border border-slate-300 px-2.5 py-1.5 text-sm disabled:opacity-50 dark:border-slate-700"><Square aria-hidden="true" className="size-3.5" /> Cancel</button>
          </div>
          <progress aria-label="Study progress" value={running.progressPercent} max={100} className="mt-2 h-2 w-full accent-blue-600" />
        </div>
      )}
      {selected?.error && selected.status === 'failed' && <p role="alert" className="rounded-md border border-rose-500/30 bg-rose-500/10 p-3 text-sm text-rose-700 dark:text-rose-300">{selected.error}</p>}
      {selected?.status === 'cancelled' && <p role="status" className="text-sm text-slate-600 dark:text-slate-400">Study cancelled.</p>}
      {selected?.status === 'completed' && (
        <StudyResults job={selected} name={displayName(selected.name)} running={disabled} replayDay={(day) => {
          setKind('weekday');
          setWeekday(day);
          setResultId(selected.request.resultId);
          void start({ resultId: selected.request.resultId, kind: 'weekday', weekday: day });
        }} />
      )}
    </div>
  );
}
