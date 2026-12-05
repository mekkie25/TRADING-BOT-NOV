# ACS study - status

Everything here is **Prototype - unverified**. Nothing in the study changes strategy signals, the simulator, or live execution.

Last updated: 2026-12-05.

## Done

- **M15 study finished** on 2026-12-04 15:44. All 152 pair files are in `trading-engine/reports/acs_partial` (19 strategies × 8 instruments; the 8 DAX entries are recorded as skipped because DAX has no per-lot specification). Sharing is resumable: a finished pair is never re-run.
- **M15 summary written** with `trading-engine/analysis/summarize_acs_partials.py` (defaults: partial dir `reports/acs_partial`, output `reports/acs_summary.md` / `.json`). Result: 152 files read, 115 complete, 37 failed / timed out / unreadable, **17 pairs with a stable plateau**.
- **Docs cleaned and pushed to `acs-study`**: `docs/DECISIONS.md` (2026-12-05 reformat commit), `AGENTS.md` (heading, backtest description, test folder list), `docs/CONTRACTS.md` (confirmed candle columns, MN1 limit). Also committed earlier: one file per strategy and balance-based risk tiers replacing the 2% cap.
- **Laptop kept awake on mains power**: `powercfg -change -standby-timeout-ac 0` (AC standby index now 0).

## Running

- **M5 study**, started 2026-12-05 in its own PowerShell window (PID 15636), so it keeps running if the chat session ends:
  `.\venv\Scripts\python.exe trading-engine\analysis\run_acs_remaining.py --timeframe M5`
  - results: `trading-engine/reports/acs_partial_M5` (each finished pair is saved, so restarting continues instead of repeating)
  - console log: `trading-engine/reports/m5_run.log`
  - per-pair timeout 30 minutes; lookbacks 14 / 20 / 50 candles; all 18 strategies; 8 instruments (DAX skipped)
  - free disk at start: about 8.7 GB
  - **how to tell it is working (added 2026-12-05 10:55):** the main process stays almost idle by design; the work is done by `engine.facts_worker` helper processes. Do not judge progress by the main process or by the study folder alone, which stays empty until a whole pair finishes. Instead watch the market-facts cache: `trading-engine/data/store/facts_cache/EURUSD_M5_2016` reached 49 part files / 72 MB at 10:55 and kept growing. While those part files grow, the run is working and only slow - never restart it then.

## Next

1. When M5 has all 152 pair files (or the process has exited), run:
   `.\venv\Scripts\python.exe trading-engine\analysis\summarize_acs_partials.py --partial-dir trading-engine\reports\acs_partial_M5 --out-dir trading-engine\reports\summary_M5`
   (a separate output folder, so the M15 summary is never overwritten).
2. Compare M15 and M5: does any strategy keep a positive result on the check period (the data it never saw) on both timeframes?
3. Report in plain English, with one recommendation. If nothing holds up, the proposed next idea is to set targets from the distance to the next level (for example R1) instead of a multiple of the average candle range. **Not built - needs the user's approval first.**

## Notes for a new session

- Do not start a study while another one is running; check with
  `powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Select-Object ProcessId,CommandLine"`.
- Never commit anything inside `trading-engine/reports/` or `trading-engine/data/store/`.
- M15 results are untrusted: the backtester and every strategy rule are still unverified, and the study's own sizing metadata comes from the cached specifications.
