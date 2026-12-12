# Testing Conditions

2GS backtest record through 11 December 2026. Results below are from offline historical replay. Full trade and variant records are linked under each study.

## Test coverage and settings

- **34 strategy–pair combinations** across **14 2GS strategies**. XAUUSD accounts for 12, NAS100 for 11, US30 for 10, and DAX for 1.
- **92 supported M5 configurations** after expanding the named variants and previously tested parameter alternatives. The DAX VWAP ORB variant runs on DAX. US30 is the primary Grabber instrument, with NAS100 and XAUUSD also selectable.
- The baseline used $10,000 USD starting equity, a 1% risk setting, strategy exits, and stored cTrader candles. The optional live risk rules were off in all 34 saved runs. M5 signals used closed candles, with entries at the next candle open. Each strategy–pair replay held at most one position at a time.
- Spread, commission, and slippage were fixed per run. Cost stress increased all three by 50% together. Overnight swap, margin and leverage limits, and simultaneous positions across instruments were outside the simulation. DAX used the latest available completed EURUSD M1 candle for EUR-to-USD conversion.
- The offline studies report the full period and a January 2026 onward check where applicable. The 2026 sample has already been used to compare variants. Research Lab's separate AI Research view uses a 70/30 chronological split for its saved-run studies.

| Pair | Saved M5 history, UTC dates | M5 candles | Spread, pips | Commission, USD per lot per side | Slippage, pips per fill |
|---|---|---:|---:|---:|---:|
| XAUUSD | 8 Dec 2023 to 8 Dec 2026 | 212,446 | 30 | 3.50 | 10 |
| NAS100 | 23 Nov 2023 to 23 Nov 2026 | 211,923 | 150 | 0.00 | 50 |
| US30 | 1 Dec 2023 to 1 Dec 2026 | 211,992 | 200 | 0.00 | 50 |
| DAX | 23 Nov 2023 to 23 Nov 2026 | 182,654 | 200 | 0.00 | 50 |

[Saved matrix](../trading-engine/data/strategy_matrix_runs/9625bfc0-e7c8-43fc-8f48-a134dfbe84e8.json) · [Backtest contract](CONTRACTS.md#current-prototype-limits)

## Strategy–pair baseline results

Each cell shows **full-period net return / trade count / win rate** for the saved configuration. **14** of the 34 configurations had positive returns, **15** had negative returns, and **5** recorded zero trades.

| Strategy | Saved variant | XAUUSD | NAS100 | US30 | DAX | Configurations tested |
|---|---|---|---|---|---|---:|
| Grabber | Standard | **+4.39%** / 8 / 62.5% | **+0.25%** / 5 / 40.0% | **+2.43%** / 2 / 50.0% | — | 12 |
| Asia Sweep-and-Fade | Sweep reclaim | −44.31% / 647 / 14.8% | −3.29% / 312 / 29.2% | **+60.19%** / 247 / 26.3% | — | 6 |
| Asia First-Break Continuation | Close and volume | −3.83% / 47 / 25.5% | −7.26% / 13 / 15.4% | −1.33% / 4 / 25.0% | — | 9 |
| Power Ranger | Retest | — | **+43.75%** / 159 / 23.9% | **+2.02%** / 51 / 17.6% | — | 4 |
| Intra-Range Fade | Next-candle rejection | — | −5.15% / 60 / 23.3% | **+15.58%** / 92 / 32.6% | — | 2 |
| First 5-Minute Candle Fade | Touch | −96.20% / 1,188 / 37.0% | — | — | — | 2 |
| $5 Grids | Grid hold | −71.30% / 1,094 / 52.9% | — | — | — | 2 |
| 513 ADR Scale-In | ADR target | −0.68% / 14 / 50.0% | **+7.35%** / 26 / 69.2% | 0 trades | — | 15 |
| The Flip | 2GS v1.1 | 0 trades, DXY unavailable | **+0.17%** / 26 / 57.7% | **+0.07%** / 23 / 60.9% | — | 9 |
| The Ride | 2GS v1.1 | **+3.66%** / 18 / 22.2% | −15.08% / 89 / 25.8% | −20.92% / 93 / 25.8% | — | 3 |
| The Rubber Band | 2GS v1.1 | 0 trades | 0 trades | 0 trades | — | 6 |
| Pre-Market ORB | 30-minute range | −76.95% / 1,371 / 26.5% | **+1.39%** / 1,008 / 31.7% | — | −40.84% / 920 / 30.9% | 10 |
| Pivot Break-and-Retest | Daily break-and-retest | −37.77% / 106 / 15.1% | **+4.66%** / 199 / 39.7% | **+8.58%** / 209 / 35.9% | — | 9 |
| First Pullback | Impulse hold | −15.89% / 94 / 46.8% | — | — | — | 3 |

US30 Grabber took 2 standard trades, 1 reverse kick, 8 continuation trades, and 3 A-tier trades. The Gold Flip's three entry settings lacked the DXY candle history required for the wider-market check. The saved US30 Asia Sweep-and-Fade result used target sorting that could place the previous-day midpoint beyond the opposite Asia boundary. Using the opposite boundary as the final target gave **+14.74%** with the same **26.3%** win rate. [Target-order audit](DECISIONS.md)

## 10 December · Fixed exits, volatility-scaled exits, and entry filters

- **Fixed and dynamic brackets.** Compared fixed price distances, the average range of the latest 20 completed M5 candles, and the trailing seven-day average M5 range. Brackets were selected before 2026 and replayed through the 2026 check. Two pairs passed the study's return and sample criteria. NAS100 Pre-Market ORB improved from **+0.38% to +3.80%** in the check, with **+0.80%** at higher costs. NAS100 Pivot Break-and-Retest improved from **−5.78% to +6.87%**, with **+6.75%** at higher costs, in the simplified bracket replay. Restoring its original management reduced the bracket result to **+0.21%** at saved costs. [Exit study](../trading-engine/reports/two_gs_m5_exit_study_2026-12-10.json) · [Cost stress](../trading-engine/reports/two_gs_m5_cost_stress_2026-12-10.json)
- **Initial stop only.** Compared 2× and 3× the recent or weekly M5 ranges on six pairs using the original management logic. NAS100 ORB's 3× weekly stop improved the 2026 result from **+0.38% to +4.22%**. The other cases either stayed negative or lagged their original run. [Stop-only study](../trading-engine/reports/two_gs_m5_managed_stops_2026-12-10.json)
- **Weekdays, trade direction, and entry variants.** Screened the 34 saved pairs for weekday or direction exclusions and replayed selected existing variants. NAS100 Power Ranger's Thursday exclusion left **17** check trades and returned **+5.90%**. NAS100 Pivot Break-and-Retest's Thursday exclusion returned **−3.02%**. Skipping Fridays on NAS100 ORB returned **+2.78%** at saved costs and **−5.91%** at higher costs. Separate Grabber continuation and Rubber Band trend-day runs covered XAUUSD, NAS100, and US30. [Weekday, direction, and variant study](../trading-engine/reports/two_gs_m5_profitability_2026-12-10.json) · [Entry alternatives](../trading-engine/reports/two_gs_m5_entry_alternatives_2026-12-10.json)

## 11 December · Break-even and partial profit protection

The study replayed all **34** saved pairs. **23** had trades with an executable target. Progress was measured from the filled entry to TP. Stops moved after the trigger candle, and entry-price break-even still incurred trading costs.

| Rule | Eligible pairs with a positive return change in both the full period and 2026 |
|---|---:|
| Move to break-even at 70% of the way to TP | 5 |
| Move to break-even at 75% | 5 |
| Move to break-even at 80% | 6 |
| Break-even at 70%, then close 10% of position at 80% | 7 |
| Break-even at 70%, then lock in 10% of the entry-to-TP distance at 80% | 7 |

These counts use any positive change versus baseline. One gain for the partial-close rule and two for the profit-lock rule were under 0.01 percentage points in the 2026 check.

[Pair-level CSV](../trading-engine/reports/two_gs_m5_profit_protection_2026-12-11.csv) · [Full report](../trading-engine/reports/two_gs_m5_profit_protection_2026-12-11.json)

## 11 December · 60- and 120-minute Exit Review

The batch covered all **92** configurations. It recorded **442** actual replays and **110** protection cases without an eligible target. The summary contains **1,104** rows across both windows, with **92,316** per-trade observations. The review reproduced all **204** previously recorded saved-pair and management outcomes.

- **After TP**, measure the furthest move past the target before the first retouch of entry.
- **After SL**, measure how far price moved past the original stop and whether it reached the original target.
- **Before exit**, measure how close stopped trades came to TP and how far target winners moved against entry first.

The clock starts at the recorded exit, which is the replay candle close for intrabar fills. The review stops at the first M1 history gap. A minute that contains both an extreme and the level ending the observation can leave the order uncertain. **1R** is the distance between the actual entry and original stop. The measurements describe what price did around the recorded trade. A separate replay tests any proposed exit change with position sizing and costs.

| Saved configuration | Selected finding |
|---|---|
| US30 Asia Sweep-and-Fade | The original TP was reached after SL in **21/169** measurable cases within 60 minutes and **32/169** within 120 minutes. The median extra move after TP was **1.73R** within 60 minutes, from 51 measurable target exits. |
| NAS100 Asia Sweep-and-Fade | The original TP was reached after SL in **17/172** measurable cases within 60 minutes and **32/172** within 120 minutes. |
| XAUUSD First 5-Minute Candle Fade, Touch | The original TP was reached after SL in **363/684** measurable cases within 60 minutes and **433/683** within 120 minutes. Recoveries with measurable overshoot went a median **0.60R** past the stop first within the 60-minute window. |
| XAUUSD First Pullback, Impulse Hold | The median closest approach before SL was **0.52R** short of TP across 36 measurable stops. |

[Summary CSV](../trading-engine/reports/two_gs_m5_timed_exit_review_2026-12-11.csv) · [Per-trade CSV, compressed](../trading-engine/reports/two_gs_m5_timed_exit_review_2026-12-11_trades.csv.gz) · [Full report](../trading-engine/reports/two_gs_m5_timed_exit_review_2026-12-11.json)

## 11 December · Three targeted follow-up replays

| Setup and change | Full-period return at saved costs | With 50% higher costs |
|---|---:|---:|
| NAS100 Pre-Market ORB — initial stop at 3× the trailing seven-day mean M5 candle range | +1.39% → **+10.67%** | −21.68% → **−12.49%** |
| US30 Asia Sweep-and-Fade — at the opposite Asia boundary, leave up to 20% of the position for a target 0.5R farther | +14.74% → **+16.61%** | +2.97% → **+3.18%** |
| XAUUSD First 5-Minute Candle Fade — wait for a close back inside the opening range with the candle body in the trade direction | −96.20% → **−66.42%** | −97.37% → **−73.69%** |

The Asia runner took its boundary partial on 61 trades. A Gold close back inside on its own returned **−81.69%** at saved costs and **−89.10%** at higher costs. Adding the directional body requirement reduced the trade count from **1,188** on the original entry to **783** at saved costs. [Results CSV](../trading-engine/reports/two_gs_exit_followup_2026-12-11.csv) · [Full report](../trading-engine/reports/two_gs_exit_followup_2026-12-11.json)

## 11 December · Volatility targets and daily M5 stops

The 34 replays compared a fixed **1R** target with **1R** in Low, Normal, or Unknown volatility, **2R** in High, and **3R** in Extreme. The volatility indicator ranked the latest 20-candle mean range against up to 500 completed candles through the signal close. The stop rule stayed fixed within each target comparison.

| Target comparison | Fixed 1R, full period | Volatility target, full period | Volatility target at higher costs, full period | Reference exit at saved costs |
|---|---:|---:|---:|---:|
| NAS100 Pre-Market ORB, weekly 3× stop | −41.54% | −28.19% | −43.13% | +10.67%, open target with original management |
| US30 Asia Sweep-and-Fade, Asia boundary setup | −28.52% | −18.25% | −29.95% | +14.74%, exit at the boundary |
| XAUUSD First 5-Minute Candle Fade, directional reclaim | −66.42% | −64.17% | −72.02% | −66.42%, original 1R exit |

The ORB stop comparison used the average high–low range of completed M5 candles. “Today” is the UTC date of the signal candle. “Two dates” pools today's available candles with all candles on the previous UTC date with data.

| NAS100 ORB initial stop | Full period | Full period, higher costs | 2026 check | 2026 check, higher costs |
|---|---:|---:|---:|---:|
| Original | +1.39% | −21.68% | +0.38% | −8.86% |
| 3× trailing seven days | **+10.67%** | −12.49% | +4.22% | +0.02% |
| 1× today | −68.26% | −86.11% | −16.31% | −41.08% |
| 3× today | −7.42% | −29.70% | **+9.95%** | **+4.91%** |
| 1× two dates | −63.18% | −79.45% | +2.02% | −7.57% |
| 3× two dates | −23.40% | −38.94% | −5.14% | −8.39% |

The weekly 3× stop led the full-period comparison. The 3× today-only stop led the 2026 check, including at higher costs. The adaptive target improved on fixed 1R across the three full-period runs, and all three adaptive-target returns were negative. [Results CSV](../trading-engine/reports/two_gs_m5_volatility_targets_daily_stops_2026-12-11.csv) · [Full report](../trading-engine/reports/two_gs_m5_volatility_targets_daily_stops_2026-12-11.json) · [Replay code](../trading-engine/analysis/two_gs_exit_followup.py)

## 11 December · Gold Pre-Market ORB deep dive

Replay XAUUSD on the saved M5 candles with 30-, 15-, and 5-minute boxes, second-close confirmation, and an opposite-edge initial stop. Screen session, direction, signal timing, volatility, body size, and weekday. Compare the saved stop, fixed 80 strategy pips plus the Gold buffer, recent candle size, and one or three times the average completed M5 range from today, today plus the previous trading date, or the trailing seven days. Compare open and fixed-R targets, the 1R/2R/3R volatility target, bracket-only management, and the five existing profit-protection rules.

Rank before 2026 and compare the shortlist at saved costs and at 50% higher spread, slippage, and commission. Audit weekday, month part, volatility, duration, matched US news, and M1 paths, including the 60- and 120-minute exit windows. The weekday follow-ups use the weakest days that had negative expectancy in both training periods. [Pair findings](Best%20Strategy%20Conditions.md#xauusd--pre-market-orb--m5) · [Full report](../trading-engine/reports/gold_orb_study_2026-12-11.json) · [Comparison CSV](../trading-engine/reports/gold_orb_study_2026-12-11.csv) · [Per-trade CSV](../trading-engine/reports/gold_orb_study_2026-12-11_trades.csv)

## 11 December · Gold $5 Grids

Compare the two saved exit variants and research settings requiring one or three closed M5 candles to hold the level. Screen sessions, direction, and entry timing. Compare grid-level stops with fixed and completed-candle-range stops, original grid targets with fixed-R and volatility-based targets, and the five profit-protection rules. Audit the shortlist with holding-time, weekday, month, volatility, news, and M1 exit-path checks.

The Grids loss audit measures the confirmed entry's distance from the rejected line, the net reward available to the next grid line, and grid spacing relative to recent M5 candle range. Replay filters for near-grid entries, minimum reward, and minimum spacing, plus experimental $7.50 and $10 grid intervals. Calculate entry filters with data available at the signal close and the saved cost model. The full replay uses the next open for fills and compares saved costs with 50% higher costs. [Pair findings](Best%20Strategy%20Conditions.md#xauusd--5-grids--m5) · [Replay report](../trading-engine/reports/gold_grids_study_2026-12-11.json) · [Loss audit](../trading-engine/reports/gold_grids_loss_audit_2026-12-11.json) · [Baseline trade CSV](../trading-engine/reports/gold_grids_loss_audit_2026-12-11_trades.csv)

The 12 December follow-up tested closing stalled trades after 15 or 30 minutes, widening the original structural stop distance by 25% or 50% with the target unchanged, and combining the three-candle hold with $7.50 spacing. Each comparison used saved and 50% higher costs. The three Grids reports contain 283 replays in total. [Loss follow-up](../trading-engine/reports/gold_grids_loss_followup_2026-12-12.json)

A separate 12-run comparison crossed the original grid target, fixed 2R, and fixed 3R with all entries and entries after the first 30 minutes of London or New York. It retained the original structural stop and the same two cost assumptions. The first allowed M5 close for the late-entry variants was minute 35. [Session and target report](../trading-engine/reports/gold_grids_late_entry_targets_2026-12-12.json)

The win audit reviewed all 579 winners and used a 10-minute threshold for fast wins. It ranked pre-entry patterns by the weaker fast-win advantage across the two periods before 2026, with sample checks, and replayed the shortlisted entry rules. The follow-up compared a directional second close with session, timing, and rejection filters, then replayed adjacent target sizes. A research candidate needed at least 30 trades and positive return and expectancy in both the pre-2026 and 2026 slices, at saved costs and 50% higher costs. [Pair findings](Best%20Strategy%20Conditions.md#ten-fast-win-patterns-and-the-a-entry-test) · [Win audit](../trading-engine/reports/gold_grids_win_audit_2026-12-12.json)

The late New York A++ loss audit replayed entry-time filters for session timing, week of the month, volatility, grid-line type, confirmed directional structure breaks, and consolidation. A directional break uses a confirmed M15 swing known before the M5 break candle. Round levels are whole $100 lines, half levels are $50 lines, and quarter levels are $25 or $75 lines within each $100 interval. The 01:00 SAST and 16:00 New York tests close open trades at those times on the replay clock.

For future daily trade selection, retain eligible signals with decision-time features, passing checks, and reference outcomes. The quality score uses condition families with a positive expectancy advantage in both periods before 2026, with at least ten trades on either side of each comparison. Test first-eligible and quality-threshold policies with one, two, and four entries per UTC day. The Gold study covers one pair. The later comparison across strategy–pair combinations needs a shared account replay and a score validated across those pairs. [Loss and selection report](../trading-engine/reports/gold_grids_selection_2026-12-12.json) · [Signal evidence](../trading-engine/reports/gold_grids_selection_2026-12-12_signals.csv)

## 12 December · Gold Pivot Break-and-Retest

Reproduce the M5 London daily pivot replay. Compare one, two, and three confirming closes and the existing weekly and monthly bounce variants. Measure the pivot retested, distance from the pivot, confirmation progress and candle body, stop width, room to target, and 200 EMA, VWAP, and daily-open confluence using information available at the signal close.

Screen entry and bracket variants in the two pre-2026 periods, then compare the shortlist at saved costs and 50% higher costs. Test the saved, fixed, and candle-range stops, fixed-R and volatility targets, close-back management, profit protection, holding-time limits, weekday and volatility conditions, and the 60- and 120-minute exit paths. Preserve timestamped signals and reference outcomes for later comparison across pairs. [Study report](../trading-engine/reports/gold_pivot_retest_study_2026-12-12.json) · [Signal evidence](../trading-engine/reports/gold_pivot_retest_study_2026-12-12_signals.csv)

The follow-up tested R1/S1 and an advancing confirmation separately and together on the original two-close entry. Keep these tests in the same study archive. The 201 replays include 16 loss-pattern follow-ups, and the evidence CSV records 254 source signals for the training lead's entry profile with pass/fail and fill status. [Pair findings](Best%20Strategy%20Conditions.md#xauusd--pivot-break-and-retest--m5)

The registered `daily_confirmed_first_pivot` variant was replayed through its standard entry point in 20 comparisons at saved and 50% higher costs. Test the High-volatility and days 1–20 filters independently and together, and compare the original structural stop, the completed M5 range stop from the signal's UTC date, and the range pooled with the previous active UTC date. Test one and two confirming closes with the full filter. The matched original and the native variant use the same candles, fill model, and 1% risk setting. [Native variant backtest](../trading-engine/reports/gold_pivot_confirmed_variant_2026-12-12.json)

## 12 December · Consolidation detector check on Gold M5

Scan 4,000 stored XAUUSD M5 candles from 17 November 2026 at 19:05 UTC through the 8 December 2026 close at 12:55 UTC. Keep 6, 12, 24 and 48 candle windows and compare horizontal boundaries only. Count a terminal breakout once per closing timestamp and direction. Count it as confirmed if at least one range at that timestamp and direction completed a retest and later confirmation. Near retests include terminal outcomes that subsequently failed or expired.

| Boundary and candle-size method | Terminal breakouts | Confirmed | Near retest | Pause of at least five candles |
| --- | ---: | ---: | ---: | ---: |
| Full wicks, median size | 306 | 85 | 112 | 13 |
| Trimmed wicks, median size | 442 | 122 | 148 | 22 |
| Bodies, median size | 400 | 111 | 138 | 21 |
| Median band with 1.0× half-width | 325 | 101 | 126 | 10 |
| Median band with 1.5× half-width | 179 | 43 | 63 | 9 |
| Median band with 2.0× half-width | 83 | 22 | 32 | 2 |
| Trimmed wicks, mean size | 450 | 130 | 166 | 23 |

The comparison measures detection frequency and subsequent price action. It contains no simulated trades. Use trimmed wicks and median candle size as the initial observation settings. Test each boundary against the same timestamped Pivot Break-and-Retest signals and run matched replays before choosing a strategy filter. [Detector](../trading-engine/knowledge/consolidation.py)

### Gold Pivot Break-and-Retest replay with consolidation

Use the saved roughly three-year XAUUSD M5 history, starting balance, sizing, stops, targets and exit rules. Compare the original two-close profile and the native stricter profile. Link a detected range to a pivot setup if it breaks in the same direction within three M5 candles of the original pivot crossing and the breakout edge is within one typical M5 candle range of the pivot. Compare a break, a retest and a later confirmation known at the original signal close. Compare the four boundary methods and the median band widths, mean versus median candle size, fixed versus projected retest reference, wider near-touch tolerance, and clearing both the retest area and breakout wick. Keep the default 12-bar retest and confirmation windows.

The delayed version allows up to six additional closed M5 candles after an original signal. It rechecks London entry eligibility, the original pivot hold, confluence and room to the original target at the confirmation close. Keep the original structural stop and target prices and resize from the new entry. Run matched replays at saved costs and with spread, slippage and commission 50% higher. Keep every source pivot opportunity in the signal export, including those filtered out. [Replay code](../trading-engine/analysis/gold_pivot_consolidation_study.py)

The 54 reported comparisons use 212,446 candles and reproduce both earlier profiles. Requiring confirmation from the all-shapes trimmed-wick detector reduces the original from 106 to 26 fills. The 26 include six signals blocked in the baseline, so comparing the original filled trades alone would miss part of the effect. The delayed version fills 11 genuinely shifted signals. The report includes the confirmation times, annual returns, and saved and stressed results. [Replay results](../trading-engine/reports/gold_pivot_consolidation_study_2026-12-12.json) · [Signal evidence](../trading-engine/reports/gold_pivot_consolidation_study_2026-12-12_signals.csv)

### Gold pivot calendar, session and volatility combinations

Start from the earlier one-close R1/S1 shortlist. Use days 1–20 in Johannesburg, a stop of three times the current UTC day's completed M5 mean range, a 2R target, the pivot close-back exit and the saved 70% breakeven and 80% profit lock. Compare each weekday exclusion, opening half-hour windows of the London session, month-end, volatility bands, the advancing close, weekly pivot space, the conditional 45-minute exit and the volatility target. The volatility target uses 1R, 2R or 3R based on the volatility observed at the signal close and keeps the same protection. The weekly space check projects the 2R target from the signal close and uses levels from the completed prior broker week.

Compare requiring a linked range break, retest or later confirmation, including combinations with time, volatility and other context. For the combined weekday rule, a day must have negative expectancy with at least four trades in each of the two periods before 2026 and ten trades total to qualify for exclusion. Run against the same three years of M5 candles, separately at saved and 50% higher costs. [Replay code](../trading-engine/analysis/gold_pivot_combined_study.py)

The study ran 64 comparisons and reproduced the 67-trade benchmark at both costs. The saved-cost evidence includes every one of the 177 first-pivot signals for each of 32 settings. No weekday qualified for exclusion in both training slices. [Replay results](../trading-engine/reports/gold_pivot_combined_study_2026-12-12.json) · [Signal evidence](../trading-engine/reports/gold_pivot_combined_study_2026-12-12_signals.csv) · [Pair findings](Best%20Strategy%20Conditions.md#consolidation-with-the-month-london-session-and-volatility-settings)

Carry forward the user's shared consolidation, confirmation and portfolio instructions for each remaining strategy–pair. The cumulative results and pair decisions are recorded with their underlying research exports. Broker account caches, raw candle stores, and app-generated saved runs are local inputs. [Shared research instructions](Best%20Strategy%20Conditions.md#shared-research-instructions-for-the-remaining-strategypair-reviews)
