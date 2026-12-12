import { useEffect, useState } from 'react';
import { api } from '../services/api';
import type { ExitReview, ExitReviewMove, ExitReviewTrade } from '../types';

const PAGE_SIZE = 15;
const metrics = [
  ['targetExtension', 'Extra move beyond TP'],
  ['recoveredStopOvershoot', 'Move past SL on trades that recovered'],
  ['targetShortfall', 'Distance still needed to hit TP before SL'],
  ['targetTradeAdverseMove', 'Move against entry on trades that hit TP'],
] as const;

function formatR(value: number | null) {
  return value === null ? '—' : `${value.toFixed(2)}R`;
}

function formatMove(move: ExitReviewMove | null) {
  return move ? `${move.price} price units${move.r === null ? '' : ` · ${formatR(move.r)}`}` : '—';
}

function formatMinute(minute: number) {
  return minute === 0 ? 'At exit' : `By minute ${minute}`;
}

function tradeReviewCells(point: ExitReviewTrade) {
  const stopped = point.kind === 'stop';
  const barrier = stopped ? 'Original TP' : 'Back to entry';
  let outcome = 'Unavailable';
  if (stopped && !point.hasTarget) outcome = 'No original TP';
  else if (point.barrierMinute !== null) outcome = formatMinute(point.barrierMinute);
  else if (point.status === 'window') outcome = 'No touch in window';
  else if (point.status === 'gap') outcome = 'Unknown after gap';

  const notes = [];
  if (point.status === 'gap') notes.push('M1 history ends or has a gap');
  if (point.status === 'ambiguous') notes.push('Touch order unclear within one minute');
  if (point.status === 'unavailable') notes.push('Target or saved spread details unavailable');
  if (point.exitBarBothTouched) notes.push('Replay candle touched SL and TP');
  if (point.beforeExitMove && !point.beforeExitComplete) notes.push('Partial pre-exit range');

  return [
    [stopped ? 'Past SL' : 'Beyond TP',
      `${formatMove(point.moveBeyondExit)}${point.moveMinute === null ? '' : ` · ${formatMinute(point.moveMinute)}`}`],
    [barrier, outcome],
    [stopped ? 'Short of TP before SL' : 'Against entry before TP', formatMove(point.beforeExitMove)],
    ['Coverage', [`${point.minutesObserved} M1 candles`, ...notes].join(' · ')],
  ];
}

export function ExitReviewPanel({
  backtestId, tradeId, initialMinutes = 60, onInspect,
}: {
  backtestId: string;
  tradeId?: string;
  initialMinutes?: 60 | 120;
  onInspect?: (tradeId: string, minutes: 60 | 120) => void;
}) {
  const [minutes, setMinutes] = useState(initialMinutes);
  const [page, setPage] = useState(1);
  const [review, setReview] = useState<ExitReview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let active = true;
    setReview(null);
    setError(null);
    setPage(1);
    api.getBacktestExitReview(backtestId, minutes, tradeId).then(
      (data) => { if (active) setReview(data); },
      (err: unknown) => {
        if (active) setError(err instanceof Error ? err.message : 'Exit review could not load.');
      },
    );
    return () => { active = false; };
  }, [backtestId, minutes, tradeId, retry]);

  const pageCount = Math.max(1, Math.ceil((review?.trades.length ?? 0) / PAGE_SIZE));
  return (
    <section className="space-y-4 rounded-xl border border-slate-200 bg-slate-50 p-4 dark:border-slate-800 dark:bg-[#0B0F17]">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-semibold text-slate-900 dark:text-slate-100">Exit Review</h3>
        <label className="flex items-center gap-2 text-xs">
          Time after exit
          <select
            value={minutes}
            onChange={(event) => setMinutes(event.target.value === '120' ? 120 : 60)}
            className="rounded-md border border-slate-300 bg-white px-2 py-1.5 dark:border-slate-700 dark:bg-slate-900"
          >
            <option value={60}>60 minutes</option>
            <option value={120}>120 minutes</option>
          </select>
        </label>
      </div>
      {!tradeId && (
        <p className="text-xs text-slate-600 dark:text-slate-400">
          The clock starts at the recorded exit. Intrabar exits use the replay candle’s close.
          Uses stored 1-minute candles and the saved spread. After TP, the review ends at the first return to entry.
          After SL, it ends at the original TP. Both end at the selected time limit or the first gap.
          Pre-exit distances use the observed range up to the trigger minute’s open. One R is the distance from entry to the original stop.
        </p>
      )}
      {error && (
        <div role="alert" className="flex items-center gap-3 text-xs text-red-700 dark:text-red-300">
          {error}
          <button type="button" className="underline" onClick={() => setRetry((value) => value + 1)}>Retry</button>
        </div>
      )}
      {!error && !review && <p role="status" className="text-xs text-slate-500">Checking stored 1-minute candles…</p>}
      {review && !review.trades.length && (
        <p className="text-xs text-slate-500">No recorded original-stop or final-target exits to review.</p>
      )}
      {review && !tradeId && review.groups.map((group) => (
        <div key={group.pair} className="space-y-2 rounded-lg border border-slate-200 p-3 dark:border-slate-800">
          <div className="flex flex-wrap justify-between gap-2 text-xs">
            <h4 className="font-semibold">{group.pair}{group.strategyName ? ` · ${group.strategyName}` : ''}</h4>
            <span className="text-slate-600 dark:text-slate-400">
              Original TP reached after SL in {group.stopsRecovered} of {group.stopsCheckedForRecovery} measurable cases
            </span>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500 dark:text-slate-400">
                <tr>
                  <th className="p-2">Measurement</th>
                  <th className="p-2 text-right">Trades</th>
                  <th className="p-2 text-right">Median</th>
                  <th className="p-2 text-right">75th percentile</th>
                  <th className="p-2 text-right">90th percentile</th>
                </tr>
              </thead>
              <tbody>
                {metrics.map(([key, label]) => (
                  <tr key={key} className="border-t border-slate-200 dark:border-slate-800">
                    <th scope="row" className="p-2 font-normal">{label}</th>
                    <td className="p-2 text-right">{group[key].count}</td>
                    <td className="p-2 text-right tabular-nums">{formatR(group[key].medianR)}</td>
                    <td className="p-2 text-right tabular-nums">{formatR(group[key].p75R)}</td>
                    <td className="p-2 text-right tabular-nums">{formatR(group[key].p90R)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            {group.targetExits} target exits · {group.originalStopExits} original stops
            {' · '}{group.gaps} with gaps · {group.ambiguous} with ambiguous touches
            {group.unavailable > 0 && ` · ${group.unavailable} unavailable`}
          </p>
        </div>
      ))}
      {review && !tradeId && review.trades.length > 0 && (
        <div className="space-y-2">
          <h4 className="text-xs font-semibold">Trade measurements</h4>
          <p className="text-xs text-slate-500 dark:text-slate-400">
            Percentiles use measurable samples. Distances on rows with gaps or uncertain touch order can be partial.
            {review.otherExits > 0 && ` ${review.otherExits} exits fall outside the original SL and final TP review.`}
          </p>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-slate-500 dark:text-slate-400">
                <tr>
                  {['Trade', 'Exit', 'Move past exit level', 'Following touch', 'Before exit', 'Coverage'].map((heading) => (
                    <th key={heading} className="p-2">{heading}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {review.trades.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE).map((point) => (
                  <tr key={point.tradeId} className="border-t border-slate-200 dark:border-slate-800">
                    <td className="p-2 whitespace-nowrap">
                      {onInspect ? (
                        <button type="button" className="text-blue-600 underline dark:text-blue-400" onClick={() => onInspect(point.tradeId, review.windowMinutes)}>
                          {point.pair} · {point.tradeId}
                        </button>
                      ) : `${point.pair} · ${point.tradeId}`}
                    </td>
                    <td className="p-2 whitespace-nowrap">{point.kind === 'stop' ? 'SL' : 'TP'}</td>
                    {tradeReviewCells(point).map(([label, value], index) => (
                      <td key={label} className="p-2">
                        {index < 3 && <span className="block text-slate-500">{label}</span>}
                        {value}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="flex items-center gap-3 text-xs">
            <button type="button" className="underline disabled:opacity-40" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
            <span>Page {page} of {pageCount}</span>
            <button type="button" className="underline disabled:opacity-40" disabled={page >= pageCount} onClick={() => setPage(page + 1)}>Next</button>
          </div>
        </div>
      )}
      {review && tradeId && review.trades.length > 0 && (
        <dl className="grid gap-3 text-xs sm:grid-cols-2">
          {tradeReviewCells(review.trades[0]).map(([label, value]) => (
            <div key={label}>
              <dt className="text-slate-500 dark:text-slate-400">{label}</dt>
              <dd className="mt-0.5">{value}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}
