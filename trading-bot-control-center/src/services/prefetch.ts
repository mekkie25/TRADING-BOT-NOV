import { api } from './api';
import { getStrategySettings } from './backtestSettings';

// Loading everything the screens ask for, in one parallel batch, when the app opens.
// Every call is independent: one failing panel never stops the rest.

function inBackground(work: Promise<unknown>): void {
  void work.catch(() => undefined);
}

export function prefetchAllData(): void {
  const batch = [
    api.getBotStatus(),
    api.getAccountSummary(),
    api.getSettings(),
    api.getEquityCurve('1M'),
    api.getOpenPositions(),
    api.getActivityLog(),
    api.getErrorLogs(),
    api.getTradeAuditLogs(),
    api.getSystemStatus(),
    api.getJournalTrades(),
    api.getCapitalTransactions(),
    api.getIndicators(),
    api.getDatasets(),
    api.getPortfolioExposure(),
    api.getNewsEvents(),
    api.getNewsFilterSettings(),
    api.getPairToggles(),
    api.getAutoPauseRules(),
    api.getRiskSettings(),
    api.getSecuritySettings(),
    api.getAvailablePairs(),
  ];
  inBackground(Promise.allSettled(batch));

  // The backtester needs the strategy list first, then the settings of each strategy
  // and the result of the newest saved run.
  inBackground(
    api.getStrategies().then((strategies) =>
      Promise.allSettled(strategies.map((strategy) => getStrategySettings(strategy.id)))
    )
  );
  inBackground(
    api
      .getSavedBacktests()
      .then((runs) => (runs.length > 0 ? api.getBacktestResult(runs[0].id) : null))
  );
}
