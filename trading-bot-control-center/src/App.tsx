import { useEffect, useState } from 'react';
import { LoaderCircle } from 'lucide-react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AppProvider, useAppContext } from './components/AppContext';
import { Layout } from './components/Layout';
import { DashboardPage } from './pages/DashboardPage';
import { JournalPage } from './pages/JournalPage';
import { BacktesterPage } from './pages/BacktesterPage';
import { LiveVsBacktestPage } from './pages/LiveVsBacktestPage';
import { StrategiesPage } from './pages/StrategiesPage';
import { StrategyDetailPage } from './pages/StrategyDetailPage';
import { IndicatorsPage } from './pages/IndicatorsPage';
import { PortfolioPage } from './pages/PortfolioPage';
import { RiskManagementPage } from './pages/RiskManagementPage';
import { DataManagerPage } from './pages/DataManagerPage';
import { LogsPage } from './pages/LogsPage';
import { SystemStatusPage } from './pages/SystemStatusPage';
import { SettingsPage } from './pages/SettingsPage';
import { LoginPage } from './pages/LoginPage';
import { EconomicCalendarPage } from './pages/EconomicCalendarPage';
import { ResearchLabPage } from './pages/ResearchLabPage';
import { getActiveApiBaseUrl, USE_MOCK } from './services/api';

const STARTUP_TIMEOUT_MS = 120_000;
const READY_RETRY_MS = 1_000;
const READY_REQUEST_TIMEOUT_MS = 2_000;

function AppRoutes() {
  const { isAuthenticated } = useAppContext();

  if (!isAuthenticated) {
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="*" element={<LoginPage />} />
      </Routes>
    );
  }

  return (
    <Layout>
      <Routes>
        <Route path="/" element={<DashboardPage />} />
        <Route path="/journal" element={<JournalPage />} />
        <Route path="/backtester" element={<BacktesterPage />} />
        <Route path="/research" element={<ResearchLabPage />} />
        <Route path="/live-vs-backtest" element={<LiveVsBacktestPage />} />
        <Route path="/strategies" element={<StrategiesPage />} />
        <Route path="/strategies/:strategyId" element={<StrategyDetailPage />} />
        <Route path="/indicators" element={<IndicatorsPage />} />
        <Route path="/portfolio" element={<PortfolioPage />} />
        <Route path="/risk" element={<RiskManagementPage />} />
        <Route path="/data-manager" element={<DataManagerPage />} />
        <Route path="/logs" element={<LogsPage />} />
        <Route path="/system-status" element={<SystemStatusPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="/economic-calendar" element={<EconomicCalendarPage />} />
        <Route path="/login" element={<LoginPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Layout>
  );
}

export default function App() {
  const [readiness, setReadiness] = useState<'loading' | 'ready' | 'failed'>(
    USE_MOCK ? 'ready' : 'loading',
  );

  useEffect(() => {
    if (readiness !== 'loading') return;

    const controller = new AbortController();
    const deadline = Date.now() + STARTUP_TIMEOUT_MS;
    const url = `${getActiveApiBaseUrl().replace(/\/+$/, '')}/api/ready`;
    let retryTimer: number | undefined;
    const deadlineTimer = window.setTimeout(() => {
      controller.abort();
      setReadiness('failed');
    }, STARTUP_TIMEOUT_MS);

    async function checkReadiness() {
      try {
        const response = await fetch(url, {
          cache: 'no-store',
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(READY_REQUEST_TIMEOUT_MS)]),
        });
        if (!controller.signal.aborted && response.status === 200 && Date.now() < deadline) {
          setReadiness('ready');
          return;
        }
      } catch {
        // The API may not be listening yet.
      }
      if (!controller.signal.aborted) {
        retryTimer = window.setTimeout(checkReadiness, READY_RETRY_MS);
      }
    }

    void checkReadiness();
    return () => {
      controller.abort();
      window.clearTimeout(retryTimer);
      window.clearTimeout(deadlineTimer);
    };
  }, [readiness]);

  if (readiness !== 'ready') {
    return (
      <main className="flex min-h-screen items-center justify-center bg-[#0B0F17] px-4 text-slate-100">
        <div className="w-full max-w-md space-y-4 rounded-xl border border-slate-800 bg-[#111824] p-8 text-center">
          {readiness === 'loading' ? (
            <div role="status" className="space-y-3">
              <LoaderCircle aria-hidden="true" className="mx-auto size-6 text-blue-400 motion-safe:animate-spin" />
              <h1 className="text-lg font-semibold">Starting the trading API</h1>
              <p className="text-sm text-slate-400">The control center will open when the API is ready.</p>
            </div>
          ) : (
            <>
              <div role="alert" className="space-y-3">
                <h1 className="text-lg font-semibold">The trading API is unavailable</h1>
                <p className="text-sm text-slate-400">Check the launcher for errors, then retry the connection.</p>
              </div>
              <button
                type="button"
                className="rounded-md bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-500"
                onClick={() => setReadiness('loading')}
              >
                Retry
              </button>
            </>
          )}
        </div>
      </main>
    );
  }

  return (
    <BrowserRouter>
      <AppProvider>
        <AppRoutes />
      </AppProvider>
    </BrowserRouter>
  );
}
