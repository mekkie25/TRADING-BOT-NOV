import { useEffect, useState } from 'react';
import { X } from 'lucide-react';
import type {
  BacktestCandle,
  BacktestResult,
  BacktestTradeCandles,
  JournalTrade,
  TradeKeyLevelId,
} from '../types';
import { api } from '../services/api';
import { formatCurrency, formatPairPrice } from '../utils/formatters';
import { ExitReviewPanel } from './ExitReviewPanel';

interface TradeInspectorProps {
  result: BacktestResult;
  trade: JournalTrade;
  tradeIndex: number;
  tradeCount: number;
  initialReviewMinutes?: 60 | 120;
  onSelectTrade: (tradeId: string) => void;
  onClose: () => void;
}

export function TradeInspector({
  result,
  trade,
  tradeIndex,
  tradeCount,
  initialReviewMinutes,
  onSelectTrade,
  onClose,
}: TradeInspectorProps) {
  const [candleData, setCandleData] = useState<BacktestTradeCandles | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setCandleData(null);
    setError(null);
    setLoading(true);

    api.getBacktestTradeCandles(result.id, trade.id).then(
      (response) => {
        if (!active) return;
        setCandleData(response);
        setLoading(false);
      },
      (requestError: unknown) => {
        if (!active) return;
        setError(
          requestError instanceof Error
            ? requestError.message
            : 'The trade candles could not be loaded.'
        );
        setLoading(false);
      }
    );

    return () => {
      active = false;
    };
  }, [result.id, trade.id]);

  const isWin = trade.pnl > 0;
  const isLoss = trade.pnl < 0;
  const outcome = isWin ? 'Win' : isLoss ? 'Loss' : 'Break-even';
  const outcomeColor = isWin
    ? 'text-emerald-700 dark:text-emerald-300'
    : isLoss
      ? 'text-red-700 dark:text-red-300'
      : 'text-slate-700 dark:text-slate-300';
  const signalReason = trade.signalReason?.trim() || 'No reason recorded for this signal';

  return (
    <section
      aria-labelledby="trade-inspector-title"
      className="rounded-xl border border-blue-500/40 bg-white p-4 shadow-sm dark:bg-[#0B0F17] sm:p-5"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h4
            id="trade-inspector-title"
            className="text-sm font-bold text-slate-900 dark:text-slate-100"
          >
            Trade Inspector
          </h4>
          <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
            Review this trade against the stored {result.config.timeframe} candles and its recorded result.
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Close trade inspector"
          className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-900 dark:hover:bg-slate-800 dark:hover:text-slate-100"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
        <div className={`text-xs font-semibold ${outcomeColor}`}>
          {outcome}
          <span className="ml-2 font-normal text-slate-500 dark:text-slate-400">
            Trade {tradeIndex + 1} of {tradeCount}
          </span>
          <p className="mt-0.5 font-normal text-slate-500 dark:text-slate-400">
            Win, loss, or break-even is based on the saved profit or loss after simulated costs.
          </p>
        </div>
        <div className="flex gap-2">
          <button
            type="button"
            disabled={tradeIndex <= 0}
            onClick={() => onSelectTrade(result.trades[tradeIndex - 1].id)}
            className="rounded-md border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-40 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
          >
            Previous trade
            <span className="ml-1 block text-[10px] font-normal text-slate-500 dark:text-slate-400">
              Move to the trade before this one
            </span>
          </button>
          <button
            type="button"
            disabled={tradeIndex >= tradeCount - 1}
            onClick={() => onSelectTrade(result.trades[tradeIndex + 1].id)}
            className="rounded-md border border-slate-300 px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-40 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-800"
          >
            Next trade
            <span className="ml-1 block text-[10px] font-normal text-slate-500 dark:text-slate-400">
              Move to the trade after this one
            </span>
          </button>
        </div>
      </div>

      {!!trade.exitFills?.length && (
        <section aria-label="Exit fills" className="mt-4 text-xs">
          <h5 className="font-semibold">Exit fills</h5>
          <ul className="mt-1 space-y-1">
            {trade.exitFills.map((fill) => (
              <li key={fill.reason}>
                {describeExitReason(fill.reason)} ? {fill.sizeLots} lots ? {formatPairPrice(fill.price, trade.pair)}
                {' ? '}{formatCurrency(fill.pnl, trade.currency, { signed: true })}
                {' ? '}{formatUtc(fill.time)}
              </li>
            ))}
          </ul>
        </section>
      )}

      {loading && (
        <p role="status" className="mt-4 rounded-lg bg-slate-100 px-3 py-2 text-xs text-slate-600 dark:bg-slate-900 dark:text-slate-300">
          Loading candles from the backtest data store…
        </p>
      )}
      {error && (
        <p role="alert" className="mt-4 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-700 dark:text-red-300">
          Could not load this trade&apos;s candles. {error}
        </p>
      )}
      {!loading && !error && candleData?.candles.length === 0 && (
        <p role="alert" className="mt-4 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-800 dark:text-amber-200">
          No candles were returned for this trade. The local history may not contain this time period.
        </p>
      )}
      {!loading && !error && candleData && candleData.candles.length > 0 && (
        <TradeCandleChart
          data={candleData}
          timeframe={result.config.timeframe}
          trade={trade}
        />
      )}

      <div className="mt-4">
        <ExitReviewPanel backtestId={result.id} tradeId={trade.id} initialMinutes={initialReviewMinutes} />
      </div>

      <div className="mt-4 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
        <TradeDetail
          label="Strategy"
          value={trade.strategyName || result.strategyName}
          description="The strategy that produced this simulated trade."
        />
        <TradeDetail
          label="Side"
          value={trade.direction === 'BUY' ? 'Buy' : 'Sell'}
          description="Buy seeks a price rise; sell seeks a price fall."
        />
        <TradeDetail
          label="Entry time (UTC)"
          value={formatUtc(trade.openedAt)}
          description="The recorded UTC time when the simulator opened the trade."
        />
        <TradeDetail
          label={trade.entryFills && trade.entryFills.length > 1 ? 'Average entry price' : 'Entry price'}
          value={formatPairPrice(trade.entryPrice, trade.pair)}
          description="The recorded price used to open the simulated trade."
        />
        <TradeDetail
          label="Stop loss"
          value={formatPairPrice(trade.stopLoss, trade.pair)}
          description="The price where the simulator would close the trade to limit loss."
        />
        <TradeDetail
          label="Take-profit target"
          value={trade.takeProfit == null ? 'Open target' : formatPairPrice(trade.takeProfit, trade.pair)}
          description="The planned price where the simulator would take profit."
        />
        <TradeDetail
          label="Exit time (UTC)"
          value={formatUtc(trade.closedAt)}
          description="The recorded UTC time when the simulator closed the trade."
        />
        <TradeDetail
          label="Exit price"
          value={formatPairPrice(trade.exitPrice, trade.pair)}
          description="The recorded price used to close the simulated trade."
        />
        <TradeDetail
          label="Why it exited"
          value={describeExitReason(trade.exitReason ?? trade.notes)}
          description="This says whether the stop, target, or end of available data closed it."
        />
        <TradeDetail
          label="Profit or loss"
          value={formatCurrency(trade.pnl, trade.currency, { signed: true })}
          description="Money gained or lost after the costs included in this backtest."
          valueClassName={isWin ? 'text-emerald-700 dark:text-emerald-300' : isLoss ? 'text-red-700 dark:text-red-300' : undefined}
        />
        <TradeDetail
          label="Result in R"
          value={`${trade.rMultiple > 0 ? '+' : ''}${trade.rMultiple.toFixed(2)}R`}
          description="R compares the result with the amount initially at risk; +2R is twice that risk."
          valueClassName={isWin ? 'text-emerald-700 dark:text-emerald-300' : isLoss ? 'text-red-700 dark:text-red-300' : undefined}
        />
      </div>

      {trade.entryFills && trade.entryFills.length > 1 && (
        <ul className="mt-3 space-y-1 text-xs text-slate-700 dark:text-slate-200" aria-label="Entry fills">
          {trade.entryFills.map((fill, index) => (
            <li key={fill.time}>
              Entry {index + 1} · {formatPairPrice(fill.price, trade.pair)} · {fill.sizeLots} lots · {formatUtc(fill.time)}
            </li>
          ))}
        </ul>
      )}
      <div className="mt-3 rounded-lg border border-slate-200 bg-slate-50 p-3 dark:border-slate-800 dark:bg-slate-900/60">
        <p className="text-xs font-semibold text-slate-800 dark:text-slate-200">
          Why the strategy fired
        </p>
        <p className="mt-1 text-sm text-slate-900 dark:text-slate-100">{signalReason}</p>
        <p className="mt-1 text-[11px] text-slate-500 dark:text-slate-400">
          This uses only the signal&apos;s saved confluence notes. No reason is guessed when none was recorded.
        </p>
      </div>
    </section>
  );
}

function TradeDetail({
  label,
  value,
  description,
  valueClassName,
}: {
  label: string;
  value: string;
  description: string;
  valueClassName?: string;
}) {
  return (
    <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 dark:border-slate-800 dark:bg-slate-900/60">
      <p className="text-[11px] font-medium text-slate-500 dark:text-slate-400">{label}</p>
      <p className={`mt-0.5 break-words font-mono text-sm font-semibold text-slate-900 dark:text-slate-100 ${valueClassName ?? ''}`}>
        {value}
      </p>
      <p className="mt-1 text-[10px] leading-4 text-slate-500 dark:text-slate-400">{description}</p>
    </div>
  );
}

function TradeCandleChart({
  data,
  timeframe,
  trade,
}: {
  data: BacktestTradeCandles;
  timeframe: BacktestResult['config']['timeframe'];
  trade: JournalTrade;
}) {
  const {
    candles,
    keyLevels,
    asiaRange,
    missingLevels,
    sweepMarkers,
    sweepNote,
  } = data;
  const width = 1000;
  const height = 410;
  const left = 82;
  const right = 22;
  const top = 34;
  const bottom = 54;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const outcomeColor = trade.pnl > 0 ? '#16a34a' : trade.pnl < 0 ? '#dc2626' : '#64748b';
  const tradeLevels = [
    ...(trade.takeProfit == null ? [] : [{ label: 'Target', value: trade.takeProfit, color: '#16a34a', dash: '6 4' }]),
    { label: 'Stop', value: trade.stopLoss, color: '#dc2626', dash: '6 4' },
    { label: 'Entry', value: trade.entryPrice, color: '#2563eb', dash: '3 3' },
    { label: 'Exit', value: trade.exitPrice, color: outcomeColor, dash: '2 3' },
  ].filter((level) => Number.isFinite(level.value));
    // Only calculate price range from a reasonable subset of candles to avoid expensive Math.min/max on huge arrays  const priceSampleSize = Math.min(candles.length, 200);  const sampleCandles = candles.length > priceSampleSize ? candles.slice(0, priceSampleSize) : candles;  const allPrices = [...sampleCandles.flatMap((candle) => [candle.high, candle.low]),    ...tradeLevels.map((level) => level.value),    ...keyLevels.map((level) => level.price),    ...(asiaRange ? [asiaRange.high, asiaRange.low] : []),    ...sweepMarkers.flatMap((marker) => [marker.sweepPrice, marker.reclaimPrice]),  ];  const rawMin = Math.min(...allPrices);  const rawMax = Math.max(...allPrices);  const rawRange = rawMax - rawMin || Math.max(Math.abs(rawMin) * 0.01, 1);  const minPrice = rawMin - rawRange * 0.08;  const maxPrice = rawMax + rawRange * 0.08;  const priceRange = maxPrice - minPrice;  const xForIndex = (index: number) =>    left + (candles.length <= 1 ? plotWidth / 2 : (index / (candles.length - 1)) * plotWidth);  const yForPrice = (price: number) => top + ((maxPrice - price) / priceRange) * plotHeight;  const entryIndex = findCandleIndex(candles, trade.openedAt, false);  const exitIndex = findCandleIndex(candles, trade.closedAt, true);  // Reduce candle width for very large datasets to maintain SVG performance  const candleWidth = Math.max(2, Math.min(12, (plotWidth / Math.max(1, candles.length)) * 0.58));  // Reduce tick count for large datasets to avoid clutter and slow rendering  const tickCount = candles.length > 200 ? 3 : 5;  const ticks = Array.from({ length: tickCount }, (_, index) => maxPrice - (priceRange * index) / (tickCount - 1));
  const levelColors: Record<TradeKeyLevelId, string> = {
    asia_high: '#0f766e',
    asia_low: '#0891b2',
    previous_day_high: '#7c3aed',
    previous_day_low: '#a21caf',
    previous_day_equilibrium: '#475569',
  };

  return (
    <div className="mt-4 rounded-lg border border-slate-200 bg-slate-50 p-2 dark:border-slate-800 dark:bg-slate-900/50 sm:p-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2 px-2">
        <h5 className="text-xs font-semibold text-slate-800 dark:text-slate-200">
          {trade.pair} · {timeframe} trade candles
        </h5>
        <p className="text-[10px] text-slate-500 dark:text-slate-400">
          Price is vertical; candle open times are horizontal and shown in UTC.
        </p>
      </div>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label={`${trade.pair} ${timeframe} candles with trade levels, strategy key levels, sweep markers, and trade times`}
        className="mt-2 h-auto w-full"
      >
        {ticks.map((price, index) => {
          const y = yForPrice(price);
          return (
            <g key={`grid-${index}`}>
              <line x1={left} x2={width - right} y1={y} y2={y} stroke="#94a3b8" strokeOpacity="0.28" />
              <text x={left - 8} y={y + 4} textAnchor="end" fill="#64748b" fontSize="11">
                {formatPairPrice(price, trade.pair)}
              </text>
            </g>
          );
        })}
        {asiaRange && asiaRange.high > asiaRange.low && (
          <g>
            <rect
              x={left}
              y={yForPrice(asiaRange.high)}
              width={plotWidth}
              height={yForPrice(asiaRange.low) - yForPrice(asiaRange.high)}
              fill="#14b8a6"
              fillOpacity="0.08"
            />
            <text
              x={left + 8}
              y={yForPrice(asiaRange.high) + 14}
              fill="#0f766e"
              fontSize="10"
              fontWeight="600"
            >
              Asia range
            </text>
          </g>
        )}
        <line x1={left} x2={left} y1={top} y2={height - bottom} stroke="#94a3b8" />
        <line x1={left} x2={width - right} y1={height - bottom} y2={height - bottom} stroke="#94a3b8" />

                {candles.map((candle, index) => {          const x = xForIndex(index);          const rising = candle.close >= candle.open;          const candleColor = rising ? '#16a34a' : '#dc2626';          const bodyTop = yForPrice(Math.max(candle.open, candle.close));          const bodyBottom = yForPrice(Math.min(candle.open, candle.close));          const bodyHeight = Math.max(1, bodyBottom - bodyTop);          return (            <g key={`${candle.time}-${index}`}>              <title>                {`${formatUtc(candle.time)} · O ${formatPairPrice(candle.open, trade.pair)} · H ${formatPairPrice(candle.high, trade.pair)} · L ${formatPairPrice(candle.low, trade.pair)} · C ${formatPairPrice(candle.close, trade.pair)}`}              </title>              <line                x1={x}                x2={x}                y1={yForPrice(candle.high)}                y2={yForPrice(candle.low)}                stroke={candleColor}                strokeWidth="1.5"              />              <rect                x={x - candleWidth / 2}                y={bodyTop}                width={candleWidth}                height={bodyHeight}                fill={candleColor}                stroke={candleColor}                rx="0.5"                />
            </g>          );        })}

        {keyLevels.map((level) => {
          const color = levelColors[level.id];
          const y = yForPrice(level.price);
          return (
            <g key={level.id}>
              <line
                x1={left}
                x2={width - right}
                y1={y}
                y2={y}
                stroke={color}
                strokeWidth="1"
                strokeDasharray="2 4"
              />
              <text
                x={width - right - 4}
                y={y - 4}
                textAnchor="end"
                fill={color}
                fontSize="10"
                fontWeight="600"
              >
                {level.shortLabel}
              </text>
            </g>
          );
        })}

        {tradeLevels.map((level) => {
          const y = yForPrice(level.value);
          return (
            <g key={level.label}>
              <line
                x1={left}
                x2={width - right}
                y1={y}
                y2={y}
                stroke={level.color}
                strokeWidth="1.5"
                strokeDasharray={level.dash}
              />
              <text
                x={width - right - 4}
                y={y - 4}
                textAnchor="end"
                fill={level.color}
                fontSize="10"
                fontWeight="600"
              >
                {level.label}
              </text>
            </g>
          );
        })}

        {sweepMarkers.map((marker, index) => {
          const candleIndex = findCandleIndex(candles, marker.sweepTime, false);
          const x = xForIndex(candleIndex);
          const sweepY = yForPrice(marker.sweepPrice);
          const reclaimY = yForPrice(marker.reclaimPrice);
          const labelX = Math.min(width - right - 100, Math.max(left + 4, x + 7));
          return (
            <g key={`${marker.boundary}-${marker.sweepTime}-${index}`}>
              <title>
                {`${marker.label} sweep at ${formatUtc(marker.sweepTime)}; the candle closed back inside at ${formatUtc(marker.reclaimTime)}.`}
              </title>
              <line
                x1={x}
                x2={x}
                y1={sweepY}
                y2={reclaimY}
                stroke="#ea580c"
                strokeWidth="1.5"
                strokeDasharray="3 3"
              />
              <path
                d={`M ${x} ${sweepY - 5} l 5 5 l -5 5 l -5 -5 z`}
                fill="#ea580c"
              />
              <circle cx={x} cy={reclaimY} r="3.5" fill="#fff7ed" stroke="#ea580c" strokeWidth="2" />
              <text x={labelX} y={Math.max(top + 13, sweepY - 7)} fill="#c2410c" fontSize="10" fontWeight="600">
                Sweep
              </text>
              <text x={labelX} y={Math.min(height - bottom - 3, reclaimY + 13)} fill="#c2410c" fontSize="10" fontWeight="600">
                Back inside
              </text>
            </g>
          );
        })}

        {[
          { label: 'Entry time', index: entryIndex, price: trade.entryPrice },
          { label: 'Exit time', index: exitIndex, price: trade.exitPrice },
        ].map((marker) => {
          const x = xForIndex(marker.index);
          return (
            <g key={marker.label}>
              <line
                x1={x}
                x2={x}
                y1={top}
                y2={height - bottom}
                stroke={outcomeColor}
                strokeWidth="1.5"
                strokeDasharray="4 4"
              />
              <circle cx={x} cy={yForPrice(marker.price)} r="4" fill={outcomeColor} />
              <text
                x={Math.min(width - right - 4, Math.max(left + 4, x + 5))}
                y={top + 13}
                fill={outcomeColor}
                fontSize="10"
                fontWeight="600"
              >
                {marker.label}
              </text>
            </g>
          );
        })}

        {Array.from({ length: 5 }, (_, index) => {
          const candleIndex = Math.round((index / 4) * (candles.length - 1));
          const candle = candles[candleIndex];
          return (
            <text
              key={`time-${index}`}
              x={xForIndex(candleIndex)}
              y={height - bottom + 19}
              textAnchor={index === 0 ? 'start' : index === 4 ? 'end' : 'middle'}
              fill="#64748b"
              fontSize="10"
            >
              {formatUtcTick(candle.time)}
            </text>
          );
        })}
      </svg>

      <div className="grid grid-cols-1 gap-2 px-2 pb-1 text-[10px] sm:grid-cols-2 lg:grid-cols-4">
        {tradeLevels.map((level) => (
          <div key={`legend-${level.label}`} className="flex items-start gap-2">
            <span className="mt-1 h-0.5 w-4 shrink-0" style={{ backgroundColor: level.color }} />
            <p className="text-slate-700 dark:text-slate-300">
              <span className="font-semibold">{level.label}: {formatPairPrice(level.value, trade.pair)}.</span>{' '}
              {level.label === 'Entry'
                ? 'Price where the simulated trade opened.'
                : level.label === 'Stop'
                  ? 'Price set to limit the loss.'
                  : level.label === 'Target'
                    ? 'Price set to take profit.'
                    : 'Price where the simulated trade closed.'}
            </p>
          </div>
        ))}
        {keyLevels.map((level) => (
          <div key={`legend-${level.id}`} className="flex items-start gap-2">
            <span
              className="mt-1 h-0 w-4 shrink-0 border-t border-dotted"
              style={{ borderColor: levelColors[level.id] }}
            />
            <p className="text-slate-700 dark:text-slate-300">
              <span className="font-semibold">
                {level.label}: {formatPairPrice(level.price, trade.pair)}.
              </span>{' '}
              {level.description}
            </p>
          </div>
        ))}
        {asiaRange && (
          <div className="flex items-start gap-2">
            <span className="mt-0.5 h-3 w-4 shrink-0 rounded-sm border border-teal-600 bg-teal-500/10" />
            <p className="text-slate-700 dark:text-slate-300">
              <span className="font-semibold">Asia range.</span>{' '}
              The shaded area between the strategy&apos;s Asia high and Asia low.
            </p>
          </div>
        )}
        {sweepMarkers.length > 0 && (
          <div className="flex items-start gap-2">
            <span className="mt-1 h-0.5 w-4 shrink-0 bg-orange-600" />
            <p className="text-slate-700 dark:text-slate-300">
              <span className="font-semibold">Sweep and return.</span>{' '}
              The candle wick crossed the Asia boundary and its close returned inside, using the strategy&apos;s sweep rule.
            </p>
          </div>
        )}
        <p className="text-slate-500 dark:text-slate-400 sm:col-span-2 lg:col-span-4">
          Green candles closed above their open; red candles closed below their open. The trade result color marks its entry and exit.
        </p>
        {missingLevels.length > 0 && (
          <p className="text-amber-700 dark:text-amber-300 sm:col-span-2 lg:col-span-4">
            Missing levels: {missingLevels.join(', ')} could not be calculated from the available candles.
          </p>
        )}
        {sweepNote && (
          <p className="text-slate-600 dark:text-slate-300 sm:col-span-2 lg:col-span-4">
            {sweepNote}
          </p>
        )}
      </div>
    </div>
  );
}

function findCandleIndex(candles: BacktestCandle[], time: string, exit: boolean): number {
  const target = new Date(time).getTime();
  let selected = 0;
  let selectedDistance = Number.POSITIVE_INFINITY;
  candles.forEach((candle, index) => {
    const candleTime = new Date(candle.time).getTime();
    const distance = exit && candleTime <= target
      ? target - candleTime
      : Math.abs(target - candleTime);
    if (distance < selectedDistance) {
      selected = index;
      selectedDistance = distance;
    }
  });
  return selected;
}

function formatUtc(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return 'Time unavailable';
  return `${date.toISOString().replace('T', ' ').replace(/\.\d{3}Z$/, ' UTC')}`;
}

function formatUtcTick(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return `${date.toISOString().slice(5, 16).replace('T', ' ')}`;
}

function describeExitReason(reason: string | undefined): string {
  switch (reason) {
    case 'take_profit':
    case 'take_profit_gap':
      return 'Target hit';
    case 'stop_loss':
    case 'stop_loss_gap':
      return 'Stop hit';
    case 'stop_loss_both_touched':
      return 'Stop hit; both stop and target were touched, and the simulator counts the stop first';
    case 'partial_1':
      return 'First partial';
    case 'partial_2':
      return 'Second partial';
    case 'runner':
      return 'Runner target';
    case 'break_even_stop':
      return 'Break-even stop';
    case 'trailing_stop':
      return 'Trailing stop';
    case 'orb_low_volume':
      return 'ORB low volume';
    case 'setup_invalidated':
      return 'Candle closed through the setup boundary';
    case 'ema_close':
      return 'Body closed through the 9 EMA';
    case 'end_of_data':
      return 'End of available data';
    default:
      return 'Exit reason not recorded';
  }
}
