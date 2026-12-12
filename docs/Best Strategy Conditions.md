# Best Strategy Conditions

This file records the strongest tested conditions for each strategy and pair as they are reviewed. Each entry gives the setup, evidence, and decision. [Testing Conditions](Testing%20Conditions.md) holds the source matrix and earlier studies.

## XAUUSD · First 5-Minute Candle Fade · M5

Baseline history runs from 8 December 2023 to 8 December 2026. The current replay marks the first M5 candle at the London or New York open, looks for the first side taken, and enters in the opposite direction after the selected signal candle closes. The saved Touch version used a structural stop beyond the excursion and a 1R target. It returned **−96.20%** across **1,188** trades. The directional reclaim previously improved that to **−66.42%** across **783** trades. [Prior replay](../trading-engine/reports/two_gs_exit_followup_2026-12-11.json)

The study treats close-back-inside as a research entry variant. The master file also lists closing back inside as a cancellation condition and says the mentor's two OES entry criteria were unavailable. This limits what can be attributed to the mentor. [Master strategy file](MASTER_STRATEGY_FILE_v1_9.md)

The saved Touch data had no local historical news events available for its filter. In that saved run, London shorts averaged **−0.39R** before 2025, **−0.37R** in 2025, and **+0.05R** across 87 trades in 2026. These are subsets of the original trade list. The study replays session or direction restrictions so the next trade and position sizing can respond to the change. [Saved Touch run](../trading-engine/data/saved_backtests/bt-matrix-cc720407-9b82-482d-8d44-41e270a37aad.json)

### How conditions are compared

- Screen entry conditions for the Touch, Close Back Inside, and Directional Reclaim versions. Compare session, direction, entry timing, weekday, volatility, and signal candle or stop geometry.
- Rank candidates using the weaker expectancy across two historical periods ending before January 2026. Give priority to configurations with at least 30 trades in each period. Compare stop and target settings for the two leading entries and unfiltered Directional Reclaim.
- Compare fixed targets with an 80% break-even trigger and volatility-based targets on the leading bracket. Replay the selected settings and controls at saved costs and with spread, commission, and slippage raised 50%.
- Use the 2026 period as a chronological comparison. The 2026 data has already informed earlier studies, so independent validation requires fresh data.

### Reference setup for forward validation

**Research candidate for forward validation.** Fade the first side taken when a candle closes back inside the opening range with its body in the trade direction. Take signals **30–60 minutes after the London or New York open**. Use an initial stop at **2× the mean high–low range of the 20 completed M5 candles preceding the signal candle** and a fixed **0.75R** target. The original close-based invalidation at the excursion extreme still applies.

| Setup | Full-period trades | Full return | 2026 return | Full return, higher costs | 2026 return, higher costs |
|---|---:|---:|---:|---:|---:|
| Original Touch | 1,188 | −96.20% | −30.50% | −97.37% | −30.45% |
| Directional reclaim, any entry time | 783 | −66.42% | −27.67% | −73.69% | −29.07% |
| Directional reclaim, late entry, structural stop and 1R target | 141 | +6.94% | −2.58% | +4.09% | −1.96% |
| Directional reclaim, late entry, 3× weekly range and 0.75R target | 141 | +8.84% | −2.39% | +0.94% | −5.49% |
| **Directional reclaim, late entry, 2× recent range and 0.75R target** | **141** | **+12.08%** | **+1.04%** | **+8.12%** | **+0.44%** |

The late entry window produced the two leading pre-2026 entry configurations. The 3× weekly stop ranked first in training, then lost money in 2026. The 2× recent range was on the training shortlist and held up better in the subsequent comparisons. It had **52 trades** in 2026, with a profit factor of **1.05** at saved costs and **1.02** at higher costs. These margins make it a candidate for a forward test.

### Sensitivity around the reference setup

Each row changed one setting. This comparison followed the 2026 review and reused that same data.

| Change | Full return | 2026 return | Full return, higher costs | 2026 return, higher costs |
|---|---:|---:|---:|---:|
| Entry starts after 25 minutes | −4.01% | −1.29% | −8.86% | −1.63% |
| Entry starts after 35 minutes | +12.20% | −0.80% | +9.16% | −0.85% |
| Initial stop at 1.75× recent M5 range | +11.98% | +1.64% | +10.08% | +1.52% |
| Initial stop at 2.25× recent M5 range | +5.25% | +0.05% | +0.86% | −1.80% |
| Target at 0.65R | +12.60% | +2.29% | +5.65% | −1.16% |
| Target at 0.85R | +10.56% | +2.13% | +6.70% | +0.08% |
| Move to entry after 80% of the way to TP | +15.10% | +1.86% | +8.16% | +1.41% |

The reference late-entry window held up better in 2026 than either nearby cutoff. The **1.75× stop** and **80% break-even** are separate alternatives for forward comparison. The study completed **119 training replays**, **20 full-history comparisons**, and **14 sensitivity replays**.

[Screen and replay CSV](../trading-engine/reports/gold_first_five_conditions_2026-12-11.csv) · [Full report](../trading-engine/reports/gold_first_five_conditions_2026-12-11.json) · [Research replay](../trading-engine/analysis/gold_first_five_conditions.py)

### Trade conditions and holding time

The timing change alone improved directional reclaim from **−66.42% to +6.94%** with its structural stop and 1R target. The 2× recent-range stop and 0.75R target brought the replay to **+12.08%**. This review uses the 141 trades from that final setup and changes one rule at a time in the timer replays.

| Condition | Weakest over the full history | Weakest in 2026 |
|---|---|---|
| Weekday | Monday, **−0.063R** per trade across 32 trades | Thursday, **−0.178R** across 11 |
| Part of month | Days 1–10, **+0.048R** across 41 trades | Days 1–10, **−0.123R** across 16 |
| Volatility | Normal, **+0.001R** across 59 trades | Normal, **−0.220R** across 21 |

Monday was positive in 2025 and 2026, and Thursday was positive in both earlier periods. Days 1–10 and normal volatility were also positive in both earlier periods. The calendar screen required negative expectancy in both periods before 2026, with at least 5 trades per period and 12 combined. None of the weekday, month-part, or volatility buckets met that criterion. The full weekday, month-part, volatility, session, and direction breakdowns are in the report.

Winners lasted a median **25 minutes**, while losers lasted **45 minutes**. Of **52** losing trades with a measurable pre-exit M1 path, **25** moved against the entry mid-price by the first observed M1 close, **37** were net negative after modeled costs at that close, and **46** showed an opportunity for net profit at some point before the exit minute. At 30 minutes, **68** trades were still open and **34** eventually won. Of the **42** that were at breakeven or worse at that point, **24** eventually lost and **18** eventually won. The path review excludes the minute that first touches the exit level when the order within that minute is unknown.

#### Time-exit replays

| Rule | Full return | Full max drawdown | 2026 return | Full return, higher costs | 2026 return, higher costs |
|---|---:|---:|---:|---:|---:|
| Reference | +12.08% | 7.73% | +1.04% | +8.12% | +0.44% |
| 15-minute cap | +3.81% | 4.61% | +1.74% | −1.76% | +0.68% |
| 30-minute cap | +11.62% | 4.30% | +5.50% | +6.39% | +4.79% |
| 45-minute cap | +9.98% | 6.26% | +2.82% | +4.79% | +2.14% |
| 60-minute cap | +14.97% | 5.90% | +4.24% | +9.69% | +3.19% |
| Close at 30 minutes only if net P&L is zero or negative | +8.41% | 4.93% | +5.05% | +1.22% | +3.84% |

The **60-minute cap** is the forward-test candidate for raising full-period return, including at higher costs. The **30-minute cap** is the alternative for lower drawdown and the strongest result in the 2026 comparison. The replay timer gives existing stop and target fills priority and closes the remaining trade at the due M5 close, or at the first observed open when history gaps across the deadline.

#### Economic releases

The audit tagged official US CPI, Employment Situation, and scheduled FOMC policy statements. Of the 141 trades, **19** shared an Eastern calendar date with one of those releases, and **14** of those 19 won. None of the three tracked releases fell within 30 minutes of any entry or while a reference trade was open. This coverage supports a same-date comparison for those three series. The bot's broader local historical calendar was unavailable, and a trade without a tracked match can still have been on a day with other news. [BLS CPI archive](https://www.bls.gov/bls/news-release/cpi.htm) · [BLS jobs archive](https://www.bls.gov/bls/news-release/empsit.htm) · [Federal Reserve calendar](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm)

[Trade and time-exit report](../trading-engine/reports/gold_first_five_trade_review_2026-12-11.json) · [Per-trade CSV](../trading-engine/reports/gold_first_five_trade_review_2026-12-11_trades.csv) · [Release dates used](../trading-engine/reports/gold_first_five_us_releases_2026-12-11.json)

#### Monday and Thursday exclusions

Sixteen replays compared both weekdays separately and together, under the existing exits and the 60-minute cap, with saved costs and 50% higher costs. The weekday filter uses the Johannesburg date of the closed signal candle.

| Exit | Weekdays | Trades | Full return | 2026 return | Max drawdown | Full return, higher costs | 2026 return, higher costs |
|---|---|---:|---:|---:|---:|---:|---:|
| No time cap | All | 141 | +12.08% | +1.04% | 7.73% | +8.12% | +0.44% |
| No time cap | Skip Monday | 109 | +14.08% | +0.13% | 6.92% | +12.60% | +0.24% |
| No time cap | Skip Thursday | 112 | +10.50% | +2.60% | 6.28% | +7.67% | +2.35% |
| No time cap | Skip Monday and Thursday | 80 | +12.97% | +2.26% | 5.22% | +11.57% | +1.70% |
| 60-minute cap | All | 141 | +14.97% | +4.24% | 5.90% | +9.69% | +3.19% |
| 60-minute cap | Skip Monday | 109 | +14.53% | +2.88% | 5.15% | +11.75% | +1.91% |
| 60-minute cap | Skip Thursday | 112 | +11.27% | +4.89% | 4.32% | +6.93% | +4.14% |
| 60-minute cap | Skip Monday and Thursday | 80 | +10.52% | +3.52% | 3.57% | +9.04% | +2.95% |

**Forward comparison candidates.** Keep all weekdays with the 60-minute cap as the lead. Skipping both days with no time cap is a separate candidate. Against its uncapped baseline, it improved full-period expectancy from **+0.085R to +0.161R**, and from **+0.059R to +0.148R** at higher costs. Its 2026 comparison had 33 trades. With the 60-minute cap, skipping both days reduced return over the full period and in 2026, at both cost levels.

The weekdays were identified using the same history used in this comparison. Local M1 Gold coverage ends on 8 December 2026, so independent confirmation is pending. [Weekday replay report](../trading-engine/reports/gold_first_five_weekday_study_2026-12-11.json)

## XAUUSD · Asia Sweep-and-Fade · M5

The original sweep-reclaim run reproduced **−44.31% over 647 trades**. The study screened entry profiles, sessions, long and short signals, signal timing, weekdays, and volatility. It then compared fixed, structural, and candle-range stops, fixed R targets and structural targets, breakeven, and a boundary runner. Rankings came from the two pre-2026 periods, with the 2026 slice used for comparison. The 211 replays include 151 screening runs, 24 full-period evaluations, 28 holding-time and calendar comparisons, and 8 neighboring-setting checks.

The training shortlist led with **second-candle confirmation, long entries only, a fixed 50-pip stop plus the strategy's Gold buffer, and a 1.5R target**. The unfiltered version of that setup is the reference for the holding-time and calendar checks.

| Replay | Full trades | Full return | 2026 return | Full return, higher costs | 2026 return, higher costs |
|---|---:|---:|---:|---:|---:|
| Original sweep reclaim | 647 | −44.31% | −28.19% | −49.49% | −29.04% |
| Second-candle confirmation, saved exits | 370 | −24.37% | −8.67% | −28.73% | −9.90% |
| Training-selected reference | 174 | −8.02% | −6.78% | −19.37% | −11.88% |
| Reference entry and stop, 20% Asia boundary runner | 172 | +3.40% | −6.78% | −22.81% | −21.37% |
| Reference, skip Tuesday and Wednesday | 89 | +3.99% | +3.91% | −4.54% | −1.44% |
| Reference, skip Tuesday and Wednesday, 60-minute cap | 89 | +2.79% | +5.06% | −5.77% | +0.89% |

Wednesday was the weakest weekday across the full reference history at **−0.288R** per trade. Tuesday was weakest in 2026 at **−0.559R**. Normal volatility produced **−0.146R** across 83 trades. London outperformed New York in the full replay, but both sessions had negative expectancy in 2026. The two weekday exclusions were chosen after reviewing the replay, so the reduced sample of 29 trades in 2026 is a diagnostic comparison.

Reference winners lasted a median **45 minutes**, and losers lasted **15 minutes**. Among the 117 losers, 113 had measurable pre-exit M1 paths. Of those, 93 were net negative at the first M1 close, and 83 showed a chance to exit in net profit later. After 30 minutes, 20 of the 25 trades that remained open at breakeven or worse eventually lost. Closing only those trades after 30 minutes reduced the full-period loss from **−8.02% to −7.60%**, which remained negative at both cost levels.

Twenty-two reference trades shared a date with an archived US CPI, jobs, or Fed rate release. Four won. One tracked release occurred while a trade was open, and that trade lost. The release archive covers those three announcement types. [Release dates used](../trading-engine/reports/gold_first_five_us_releases_2026-12-11.json)

**Research decision.** No variant earned promotion. The weekday-filtered version improved on the original, but it lost money over the full period at 50% higher costs. Nearby changes to the selected stop and target also produced full-period losses at both cost levels. [Full replay report](../trading-engine/reports/gold_asia_fade_study_2026-12-11.json) · [Comparison CSV](../trading-engine/reports/gold_asia_fade_study_2026-12-11.csv) · [Per-trade CSV](../trading-engine/reports/gold_asia_fade_study_2026-12-11_trades.csv)

## XAUUSD · Pre-Market ORB · M5

**Lead research candidate.** Trade New York shorts only. Use the 30-minute box and wait for two consecutive M5 closes below its low. Use the SuperTrend initial stop, a fixed 2R final target, and the existing trailer, close-back-inside exit, and low-volume exit. Skip signals in Extreme volatility, defined as the 95th percentile or higher of the rolling M5 candle-range indicator. Use all weekdays and the existing uncapped management.

The original replay reproduced **−76.95% across 1,371 trades**. The study ran 268 comparisons from December 2023 through 8 December 2026, with entry, bracket, and management ranking on the two pre-2026 periods. The 2026 slice had already been reviewed. A 30-minute box with confirmation alone still returned **−72.74%**. The 15- and 5-minute boxes also trailed the original full-period return.

| Replay | Trades | Full return | 2026 return | Max drawdown | Full return, higher costs | 2026 return, higher costs |
|---|---:|---:|---:|---:|---:|---:|
| Original, all entries | 1,371 | −76.95% | −33.82% | 77.62% | −83.79% | −31.75% |
| Second close, New York shorts, open target | 361 | −8.50% | +3.90% | 20.15% | −19.15% | +1.88% |
| Same entry, fixed 2R and original management | 361 | −2.36% | +7.87% | 15.58% | −16.27% | +4.97% |
| Same entry, volatility target of 1R/2R/3R | 361 | −6.19% | +4.47% | 16.42% | −18.98% | +2.60% |
| Same entry, fixed 2R with bracket only | 358 | −27.60% | −4.57% | 39.27% | −36.88% | −7.40% |
| Fixed 2R, skip Wednesday and Tuesday, 60-minute cap | 202 | +7.07% | +8.59% | 7.48% | +1.10% | +7.33% |
| **Fixed 2R, skip Extreme volatility** | **215** | **+13.01%** | **+7.06%** | **6.92%** | **+5.45%** | **+6.29%** |

At saved costs the lead returned **+0.08%** in partial December 2023, **+4.75%** in 2024, **+0.69%** in 2025, and **+7.06%** in 2026 through 8 December. With 50% higher costs, the lead returned **−0.79%** before 2026 and **+6.29%** in 2026 across 84 trades. Keep it for a fresh-data comparison. Tuesday and Wednesday exclusions improved the reference together with a 60-minute cap, but Tuesday had positive expectancy in 2026.

### What the trades showed

- **Volatility and calendar.** The unfiltered 2R setup averaged **−0.103R** on 147 Extreme trades and **+0.083R** on 178 High-volatility trades. High volatility was positive in each period. Wednesday was negative in each period and averaged **−0.128R** across 79 trades. Days 11–20 were the weakest month segment across the full replay at **−0.095R**, but were positive in 2026. The mid-month exclusion was essentially flat at higher costs across the full period.
- **Time and drawdown.** The unfiltered winners lasted a median **30 minutes**, and losers **12.5 minutes**. Of 252 losers with measurable M1 paths, 179 were net negative on the first M1 close and 201 showed a chance to exit in net profit later. Ten of the 12 trades still open and net flat or negative after 30 minutes eventually lost. Closing only those trades improved the full replay from **−2.36% to −1.84%**. The 15- and 30-minute hard caps both cut full-period returns.
- **Stop and target.** Of 361 unfiltered trades, 45 hit the 2R target and four hit the original stop. Target hits continued a median **0.75R** past 2R within 60 minutes before a return to entry, with the same median at 120 minutes. None of the four original stops reached 2R within either window. The fixed 80-pip and recent, daily, two-date, and weekly candle-range stops all underperformed the SuperTrend initial stop with the same entries and 2R target in training. The nearby 1.9R and 2.1R targets both lost money over the full history on the unfiltered setup. The three breakeven thresholds left its results unchanged, and the 10% profit-taking and profit-lock versions changed results only slightly.
- **News.** Thirty-seven unfiltered trades shared a date with an archived US CPI, jobs, or Fed rate announcement. Eight won and the group averaged **−0.110R**. None opened within 30 minutes of a tracked announcement or overlapped it, so the archive supports a day-level comparison. [Release dates used](../trading-engine/reports/gold_first_five_us_releases_2026-12-11.json)

The results apply to the saved Pre-Market ORB implementation. The master document also describes switching to Intra-Range Fade on a wide box, which is outside this replay. [Strategy spec](MASTER_STRATEGY_FILE_v1_9.md#34-orb--pre-orb-supertrend-box) · [Full report](../trading-engine/reports/gold_orb_study_2026-12-11.json) · [Comparison CSV](../trading-engine/reports/gold_orb_study_2026-12-11.csv) · [Unfiltered 2R trade CSV](../trading-engine/reports/gold_orb_study_2026-12-11_trades.csv)

## XAUUSD · $5 Grids · M5

The original Grid Hold replay reproduced **−71.30% across 1,094 trades** from December 2023 through 8 December 2026. The strategy spec gives a stop up to $2.50, a target at the next $5 line, and a 1:1 reward-to-risk description. The study kept both existing interpretations selectable and compared them with other research settings. [Strategy spec](MASTER_STRATEGY_FILE_v1_9.md#319-5-grids-gold)

### What went wrong in the original trades

- **The average loss was larger than the average win.** The win rate was **52.9%**. The 579 winners averaged **+0.60R** and the 515 losers averaged **−0.94R**. Thirty-four targets were hit for gross profit but closed at a net loss. Across the recorded fills, gross P&L was **−$1,426** and net P&L was **−$7,130**. Modeled round-trip costs were a median **0.086R**.
- **The trades that stopped rarely reached the original target soon after.** Within 60 minutes, **117 of 477** measurable stops reached the original target. Those recoveries went a median **0.42R** past the stop first. Within 120 minutes, **173 of 474** measurable stops reached the original target. On the way to the stop, trades were a median **0.64R** short of the target.
- **A tighter entry near the line selected weaker trades.** Of the original trades, 108 signaled within 15% of the grid line and averaged **−0.393R**. Trades signaling more than 25% from the line averaged **−0.090R**. Requiring at least 1R of estimated net room to the next grid also hurt. The 74 trades meeting that threshold averaged **−0.469R**, and the filter continued to lose in replay.
- **A red first minute was common among losers, but most measurable losers bounced.** Of 450 measurable losing paths, 344 were net negative at the first M1 close and 336 showed a chance to exit in net profit later. At 15 minutes, **188 of 312** trades still open and net flat or negative eventually lost. Both winners and losers lasted a median **15 minutes** in the original replay.
- **The news labels gave a weak day-level signal.** The 151 trades that shared a date with a tracked US CPI, jobs, or Fed release averaged **−0.180R**, versus **−0.111R** on other days. Only two trades overlapped a tracked release.

### Replay comparisons

| Replay | Trades | Full return | 2026 return | Full return, higher costs |
|---|---:|---:|---:|---:|
| Original Grid Hold | 1,094 | −71.30% | −38.98% | −81.41% |
| Original entry, fixed $5 stop and $5 target | 1,146 | −79.07% | −58.47% | −86.33% |
| Three-candle hold, saved exits | 865 | −49.50% | −25.79% | −63.21% |
| Three-candle hold, setup stop at least 2 recent candle ranges | 312 | −3.12% | +10.86% | −13.15% |
| $7.50 grid with a two-candle hold | 826 | −51.44% | −24.78% | −61.42% |
| London buys, weekly 3× M5 range stop, fixed 2R target | 211 | −12.52% | −16.43% | −12.96% |
| Same London setup, skip days 11–20 | 134 | +7.02% | −1.68% | +5.58% |

The pre-2026 screen selected London buys with the weekly stop and fixed 2R. Its adaptive target, profit protection, and time limits failed to turn the full run positive. Skipping the middle third of the month improved that London variant at both cost levels across the full replay. Its 2026 comparison still lost **1.68%**, or **1.61%** at higher costs, across 61 trades. Its saved-cost annual returns were **+4.67% in 2024**, **+3.99% in 2025**, and **−1.68% through 8 December 2026**. [Replay report](../trading-engine/reports/gold_grids_study_2026-12-11.json) · [Loss audit](../trading-engine/reports/gold_grids_loss_audit_2026-12-11.json) · [Baseline trade CSV](../trading-engine/reports/gold_grids_loss_audit_2026-12-11_trades.csv)

The original setup's 15- and 30-minute exits for trades at breakeven or worse deepened the full loss to **−77.29%** and **−74.65%**. Widening the original stop distance by 50% while keeping the same grid target improved it to **−47.53%** at saved costs and **−58.84%** at higher costs. Combining the $7.50 grid with the three-candle hold improved the full result to **−19.55%**, or **−34.94%** at higher costs. The same combination with a minimum stop of two recent candle ranges returned **+10.74% in 2026** but **−9.24%** over the full period. [Loss follow-up](../trading-engine/reports/gold_grids_loss_followup_2026-12-12.json)

**Research decision.** Park Gold Grids after 283 replays. Wider stops helped, but most stopped trades did not recover within the first hour. The profitable full-period calendar variant lost money in 2026, and the three-candle variants with a positive 2026 comparison remained negative across the full history at both cost levels.

### Ten loss patterns in the original Grid Hold replay

Compare all 515 losses with the 579 winners. Rank distinct patterns by the increase in loss rate against the other eligible trades. The M1 comparisons use complete measurable paths, and the checkpoint comparisons use trades still open with a recorded mark at that time. Counts overlap and the observed relationships are descriptive.

| Rank | Pattern | Losses / trades with pattern | Loss rate | Other eligible trades | Gap |
|---:|---|---:|---:|---:|---:|
| 1 | No net-positive move recorded before the exit trigger | 114 / 131 | 87.0% | 41.2% | +45.8 pp |
| 2 | Still flat or losing after 60 minutes | 66 / 107 | 61.7% | 16.4% | +45.3 pp |
| 3 | Down 0.25R or more after 15 minutes | 128 / 181 | 70.7% | 37.5% | +33.2 pp |
| 4 | Signal closed within 15% of the $5 grid interval from the rejected line | 77 / 108 | 71.3% | 44.4% | +26.9 pp |
| 5 | First M1 close moved against the trade before costs | 266 / 484 | 55.0% | 39.8% | +15.1 pp |
| 6 | Entered in the first 30 minutes of London or New York | 235 / 455 | 51.6% | 43.8% | +7.8 pp |
| 7 | Entered on Tuesday | 114 / 222 | 51.4% | 46.0% | +5.4 pp |
| 8 | Paid 0.10R or more in realized round-trip costs | 210 / 419 | 50.1% | 45.2% | +4.9 pp |
| 9 | Sold during New York | 158 / 313 | 50.5% | 45.7% | +4.8 pp |
| 10 | Entered in Normal volatility | 189 / 383 | 49.3% | 45.8% | +3.6 pp |

The pre-entry pattern with the largest gap was a signal within **$0.75** of the line. All 74 trades with at least 1R of estimated net reward to the next line also fell into that group, so the reward estimate describes much of the same pattern. The near-line group had a higher loss rate in each of the three chronological slices. The cost and Normal-volatility comparisons reversed in 2026. The first 30 minutes of the session had a higher loss rate in 2025 and 2026.

The first five rows include several points on the same trade trajectory. At 30 minutes the loss rate was **62.4%** among trades still flat or red and **25.0%** among those in net profit. The completed follow-up replay showed that closing flat or losing trades on a 15- or 30-minute timer deepened the total loss. The time marks are useful diagnostics when reviewing paths. [Trade-level loss audit](../trading-engine/reports/gold_grids_loss_audit_2026-12-11_trades.csv) · [Timed-exit follow-up](../trading-engine/reports/gold_grids_loss_followup_2026-12-12.json)

### Skip the opening 30 minutes and extend the target

Replay Grid Hold with the saved structural stop and the original grid target, a fixed 2R target, and a fixed 3R target. The late-entry variant skips signals through minute 30 after the exchange-local London or New York open. Its first eligible M5 close is at minute 35. Target distances are multiples of the filled entry's distance to the original stop, before exit costs.

| Entry timing | Target | Trades | Win rate | Full return | 2026 return | Max drawdown | Full return, higher costs |
|---|---|---:|---:|---:|---:|---:|---:|
| All entries | Saved grid target | 1,094 | 52.93% | −71.30% | −38.98% | 71.94% | −81.41% |
| All entries | 2R | 969 | 30.86% | −62.32% | −44.36% | 64.68% | −73.50% |
| All entries | 3R | 919 | 23.72% | −54.99% | −20.56% | 59.53% | −68.36% |
| After minute 30 | Saved grid target | 688 | 55.09% | −44.41% | −17.71% | 46.45% | −57.23% |
| After minute 30 | 2R | 624 | 32.05% | −37.06% | −18.31% | 46.16% | −50.59% |
| After minute 30 | 3R | 603 | 24.05% | −36.16% | −4.55% | 56.96% | −44.15% |

Skipping the opening improved full-period returns at all three targets and both cost levels. The later 3R version led on return, but its drawdown was 10.80 percentage points deeper than the later 2R version. It lost **33.11% before 2026** at saved costs and **8.88% in 2026** at higher costs. Keep the setup parked. The trade export records the filtered 2R and 3R runs, with the first eligible fill at minute 35 in both and target distances verified against the stops. [Full report](../trading-engine/reports/gold_grids_late_entry_targets_2026-12-12.json) · [Comparison CSV](../trading-engine/reports/gold_grids_late_entry_targets_2026-12-12.csv) · [Trade CSV](../trading-engine/reports/gold_grids_late_entry_targets_2026-12-12_trades.csv)

### Ten fast-win patterns and the A++ entry test

A fast win closed net positive within 10 minutes. The original run had **280 fast wins among 579 winners**. The fastest 199 closed within five minutes. Fast winners averaged **+0.43R**, and slower winners averaged **+0.77R**. Counting losses as well, trades that finished within 10 minutes averaged **−0.137R**, versus **−0.106R** for longer trades. At the later entry settings, there were only **9 fast wins out of 200 winners at 2R** and **3 out of 145 at 3R**.

Early progress and early exit gave different information. Among trades with a measurable first M1 close, those already net positive won **177 of 283** and averaged **+0.094R**. Those still flat or negative won **319 of 663** and averaged **−0.211R**. The first-minute mark describes an open trade after entry.

The table ranks distinct entry characteristics by their weakest fast-win-rate advantage in the two pre-2026 periods. Each side of each comparison had at least 20 trades in those periods. Full-period rates are per trade, including losses. In 2026 the fast-win advantage persisted for the first two rows, the first 30 minutes, the long rejection wick, and days 11–20, although the month effect was weak.

| Rank | Known at the signal close | Wins | Fast wins / trades | Fast win rate | Other trades' fast win rate |
|---:|---|---:|---:|---:|---:|
| 1 | Confirmation close had traveled more than 35% and less than 100% of the grid interval | 271 | 195 / 419 | 46.5% | 12.6% |
| 2 | Original target stayed at the next grid line | 392 | 241 / 702 | 34.3% | 9.9% |
| 3 | New York session | 336 | 165 / 639 | 25.8% | 25.3% |
| 4 | Confirmation close advanced past the rejection candle's close in the trade direction | 401 | 174 / 710 | 24.5% | 27.6% |
| 5 | First 30 minutes of the session | 220 | 126 / 455 | 27.7% | 24.1% |
| 6 | Extreme volatility | 159 | 67 / 287 | 23.3% | 26.4% |
| 7 | Monday | 106 | 51 / 208 | 24.5% | 25.8% |
| 8 | Rejection wick was at least 65% of the first candle's range | 239 | 116 / 435 | 26.7% | 24.9% |
| 9 | Days 11–20 of the month | 198 | 102 / 375 | 27.2% | 24.8% |
| 10 | Long entry | 309 | 140 / 557 | 25.1% | 26.1% |

The first two rows largely describe the same original target geometry. The first row means price had moved more than $1.75 from the rejected line and was still short of the next $5 line. The short remaining distance helps explain the faster exits. The confirmation actually advancing in the trade direction was the stronger profitability lead. With a 3R target and the original structural stop, it returned **+20.15% across 641 trades**, including **+16.59% before 2026** and **+3.05% in 2026**. At higher costs it returned **−8.65%** over the whole run. [Win audit](../trading-engine/reports/gold_grids_win_audit_2026-12-12.json) · [Per-trade evidence](../trading-engine/reports/gold_grids_win_audit_2026-12-12_trades.csv)

**A++ research candidate.** Use the original $5 grid rejection and two-candle hold in New York. For a long, require the second M5 close to be higher than the rejection candle's close. For a short, require it to be lower. Enter on the next replay open with the original structural stop and a 3R target. Compare the original New York entry window with the narrower version starting at minute 35.

| Advancing confirmation and 3R | Trades | Full return | 2026 return | Max drawdown | Full return, higher costs | 2026 return, higher costs |
|---|---:|---:|---:|---:|---:|---:|
| New York, original window | 370 | +51.50% | +14.49% | 19.89% | +33.07% | +8.21% |
| New York, after minute 30 | 257 | +33.89% | +19.90% | 28.42% | +30.91% | +18.76% |
| Both sessions, rejection wick at least 65% | 303 | +23.25% | +4.21% | 18.15% | +10.54% | +3.73% |

The broad New York window had the stronger full-period return and lower drawdown of the two New York versions. The narrower window led in 2026 at both cost levels. Both were identified in exploratory follow-up on the same historical data, and need a fresh-data comparison.

| New York target check | Full return, saved costs | Full return, higher costs | 2026 return, higher costs |
|---|---:|---:|---:|
| Original window, 2.75R | +17.33% | +9.87% | −2.10% |
| Original window, 3.25R | +57.20% | +37.85% | +9.68% |
| After minute 30, 2.75R | +22.69% | +11.00% | +10.20% |
| After minute 30, 3.25R | +41.19% | +33.55% | +20.62% |

After minute 30, all three targets were positive before 2026 and during 2026 under both cost assumptions. In the original New York window, 3R had lower full-period drawdown than 3.25R, and 2.75R lost money in 2026. Keep 3R as the reference target for both variants.

Only **one winner** in each 3R candidate closed within 10 minutes. Median winner duration was **310 minutes** in both. In the original New York window, among trades with a measurable first M1 close, those already net positive averaged **+0.334R** and those still flat or negative averaged **−0.405R**. The early mark may help review an open trade. The entry grade comes from the closed M5 setup and its replay results. [Complete comparison of 70 replays](../trading-engine/reports/gold_grids_win_audit_2026-12-12.csv)

### Reducing losses and preserving a daily trade slot

The audit reproduced **257 late New York trades, 75 wins and 182 losses**. All entries filled within the allowed New York window and between 16:00 and 17:59 SAST. Sixty-six positions remained open past 01:00 SAST. A timed exit at 01:00 lowered drawdown but returned **+28.92%** at higher costs, compared with **+30.91%** for the baseline. A 16:00 New York close returned **+31.24%** at higher costs, with a weaker 2026 result of **+14.58%** compared with the baseline's **+18.76%**.

| Condition checked | Reference trade evidence | Replay finding |
|---|---|---|
| Week of month | Days 1–7 lost **52 of 67** and averaged **−0.124R**. Days 15–21 averaged **+0.409R** and were positive in all three slices. | Skipping days 1–7 returned **+50.34%** at saved costs and **+44.49%** at higher costs over 190 and 191 trades respectively. |
| Volatility | Normal lost **16 of 20** and averaged **−0.216R**. Extreme averaged **+0.241R** across 127 trades. | Extreme only returned **+32.04%** at saved costs and **+28.03%** at higher costs, with **11.51%** drawdown at saved costs. |
| Round levels | Half hundreds averaged **+0.712R** on 16 trades, whole hundreds **+0.067R** on 11 trades, and quarter hundreds **−0.153R** on 27 trades. Other $10 lines averaged **+0.243R**, and other $5 lines averaged **+0.046R**. | Whole or half only had 31 replay trades, 13 in 2026. Quarter-only returned **−9.74%**, or **−10.41%** at higher costs. |
| Directional structure break | A confirmed M15 break in the previous 30 minutes averaged **+0.094R** on 39 reference trades, compared with **+0.154R** on 218 trades without that prior break. | Requiring the prior break returned **+3.10%** over the full replay and lost **3.28%** before 2026 at saved costs. |
| Consolidation | Trending lost **23 of 27** and averaged **−0.420R**. Ranging averaged **+0.207R** across 221 trades. | Ranging only returned **+46.35%**, or **+41.55%** at higher costs. The separate last-hour consolidation filter returned **+39.79%** and **+36.28%** respectively. |

The three checks learned from the two pre-2026 slices were **entry after the first hour, Extreme volatility, and a ranging market**. The quality policy waits for the first eligible signal that passes at least two checks and uses at most one trade per UTC day. The $5 grid rejection, advancing M5 confirmation, original stop and 3R target are prerequisites.

| Policy | Trades | Wins | Losses | Net return | Drawdown | Return, higher costs |
|---|---:|---:|---:|---:|---:|---:|
| Late New York A++ reference | 257 | 75 | 182 | +33.89% | 28.42% | +30.91% |
| First eligible, cap one | 244 | 72 | 172 | +36.73% | 24.54% | +32.98% |
| First eligible, cap two or four | 257 | 75 | 182 | +33.89% | 28.42% | +30.91% |
| After the first hour | 131 | 43 | 88 | +41.64% | 14.76% | +37.72% |
| Skip days 1–7 | 190 | 60 | 130 | +50.34% | 18.29% | +44.49% |
| **At least two checks, cap one** | **177** | **57** | **120** | **+53.28%** | **14.36%** | **+50.46%** |
| At least two checks, cap two or four | 181 | 58 | 123 | +52.43% | 14.57% | +49.07% |
| All three checks | 49 | 18 | 31 | +22.61% | 8.45% | +21.85% |

The two-check, one-slot policy cut **62 losses and 18 wins**. It made **$5,327.94** from $10,000 at saved costs and **$5,045.67** at higher costs. It returned **+20.07% in 2026** and **−1.30% in 2025** at saved costs. The all-three version produced a smaller sample with 17 trades in 2026. Requiring at least two checks is the main candidate for a fresh-data comparison.

The score export contains **330 eligible signal timestamps**, including 73 without a fill in the reference, with the pair, direction, context, passing checks, and separate reference outcomes. This replay used one strategy–pair. A shared daily limit will require comparing simultaneous candidates across pairs, using each score's tested after-cost expectancy, sample size, and uncertainty before deployment. [Full 68-replay report](../trading-engine/reports/gold_grids_selection_2026-12-12.json) · [Trade audit CSV](../trading-engine/reports/gold_grids_selection_2026-12-12_trades.csv) · [Signal evidence CSV](../trading-engine/reports/gold_grids_selection_2026-12-12_signals.csv)

## XAUUSD · Pivot Break-and-Retest · M5

The saved London daily pivot replay reproduced **−37.77% across 106 trades** from 8 December 2023 through 8 December 2026. It had 16 winners and 90 losers, with 69 initial stop-outs and 21 closes back through the pivot. At 50% higher costs it returned **−39.36%**.

### Why the original lost

- **The first daily pivots carried all the winners.** R1 and S1 produced 16 wins from 78 trades. R2, R3 and S2 produced **28 trades and zero winners**.
- **The retest often stalled.** All **37 trades** whose confirmation close failed to advance in the trade direction lost. Advancing closes produced all 16 wins across 69 trades, with full-period expectancy still **−0.179R** in that group.
- **The next pivot was usually far away at the stop.** The 69 original stop-outs were a median **4.51R short of the target** before exit. Only **4 of 69** reached it within an hour after the stop, and **6 of 69** within two hours. The 16 target winners continued a median **1.27R** beyond target within an hour before an entry retouch.
- **Holding time differed from the winners.** Winners lasted a median **155 minutes** and losers **20 minutes**. Of 87 measurable losers, 64 were net negative on the first M1 close, while 65 showed a chance to exit in net profit later. Seven reference trades shared a date with a tracked US inflation, jobs, or Fed release, too few for a release filter.

### Earlier-period shortlist

| Replay | Trades | Full return | 2026 return | Full return, higher costs |
|---|---:|---:|---:|---:|
| Original daily retest, two closes | 106 | −37.77% | −11.99% | −39.36% |
| Daily retest, one close, R1 and S1 only, original exits | 109 | −15.96% | +7.92% | −21.24% |
| One close, R1/S1, 3× today's M5 range stop, 2R, original close-back exit | 104 | +2.03% | −0.88% | −2.19% |
| Same entry and stop, volatility target of 1R/2R/3R | 104 | +3.82% | +2.74% | −0.51% |
| Training lead, 2R with breakeven and profit lock | 104 | +4.25% | −0.61% | +0.23% |
| Training lead, skip days 21–end | 67 | +9.50% | +1.03% | +6.99% |
| Weekly pivot bounce | 34 | −14.21% | −0.33% | −15.30% |
| Monthly S1/R1 bounce | 4 | −2.92% | −0.58% | −3.10% |

The training lead moves the stop to breakeven at 70% of the way to target. At 80% of the way it locks 10% of the target distance. Skipping the last third of the month produced a positive return in each split at both cost levels, with only **18 trades in 2026**. At 45 minutes, all seven trades still open and net flat or negative eventually lost, but the blanket 45-minute cap worsened the full replay. [Study and exit-path results](../trading-engine/reports/gold_pivot_retest_study_2026-12-12.json) · [Timestamped signal evidence](../trading-engine/reports/gold_pivot_retest_study_2026-12-12_signals.csv)

### Follow-up on the two dominant loss patterns

On the original two-close trigger, requiring **R1 or S1 and an advancing confirmation** retained all 16 wins and cut losses from 90 to 40. This replay returned **−1.10%** with original exits and **−2.76%** at higher costs. Switching that filter to a fixed **2R** target returned **+3.62%**, or **−2.43%** at higher costs. The 2026 checks in this follow-up ranged from 14 to 16 trades.

**Research decision.** Park Gold Pivot Break-and-Retest after **201 replays**. Retain the one-close R1/S1 configuration with the 3× daily M5 stop, 2R profit protection, and month-end exclusion for research. It made **$949.61** at saved costs and **$698.78** at higher costs from $10,000, with an 18-trade 2026 comparison. The native monthly variant uses S1 for longs and R1 for shorts. The master file describes a monthly S1 test. [Strategy spec](MASTER_STRATEGY_FILE_v1_9.md#312-pivot-break-and-retest-conditional-standalone-needs-other-confluence) · [Comparison CSV](../trading-engine/reports/gold_pivot_retest_study_2026-12-12.csv)

### What separated winners from losers

Compare the 16 winners and 90 losers in the original replay with the 21 winners and 83 losers in the 104-trade one-close R1/S1 shortlist before the month-end filter. The stop and target measurements for the original use the actual entry fill.

| Original daily pivot | Winners | Losers |
|---|---:|---:|
| Median distance from entry to the initial stop, in Gold price | $5.55 | $3.64 |
| Median distance from entry to the next-pivot target, in Gold price | $10.05 | $18.14 |
| Median target distance in units of initial stop distance | 2.16R | 5.14R |
| Median holding time | 155 minutes | 20 minutes |

In the one-close shortlist, an advancing close won **16 of 60** and averaged **+0.168R**, versus **5 wins in 44** and **−0.117R** when the close stalled or moved back. High volatility won **9 of 27** and averaged **+0.319R**, with positive expectancy in all three periods and only seven trades in 2026. Normal volatility won **12 of 69** and averaged **−0.016R**. Days 1–20 won **15 of 67** and averaged **+0.142R**. Days 21–end won **6 of 37** and averaged **−0.123R**, with negative expectancy in each period.

With the wider stop, **81 of 83 shortlist losses** came from a close back through R1 or S1. Only one was an initial stop-out. Median winners lasted **185 minutes** and median losers **15 minutes**. The first measurable M1 close was net positive for **9 of 20 winners** and **12 of 83 losers**. Sixty-six losers briefly had a net-profitable exit available, but the median best observed gain among all losers was only **0.123R**. The recorded 45-minute signal of seven losses in seven flat or red positions is a small observation. The completed blanket 45-minute exit reduced returns at both cost levels.

Advancing confirmation together with High volatility in the first 20 days averaged **+0.838R** in the shortlisted trade list, with only **nine trades and one in 2026**. The combination is a descriptive subgroup of the replay. [Original saved trades](../trading-engine/data/saved_backtests/bt-matrix-00950523-6b88-4f74-a293-a33bbafc593a.json) · [Shortlist trade evidence](../trading-engine/reports/gold_pivot_retest_study_2026-12-12_trades.csv)

### Registered confirmed first-pivot variant

The selectable `daily_confirmed_first_pivot` variant requires the original daily break and retest at R1 or S1, existing confluence, and a final M5 close that advances in the trade direction. The next pivot must still be ahead on the signal close. It retains the close-back invalidation. Its research defaults are two confirming closes, the High volatility band, days 1–20 in Johannesburg, a stop three times the mean range of completed M5 candles on the active UTC date, and a fixed 2R target. Confirmation length, day and volatility filters, stops, and targets are tunable. The original daily and macro variants remain selectable.

| Native replay | Trades | Wins | Losses | Full return | Full return, higher costs | 2026 trades, saved costs |
|---|---:|---:|---:|---:|---:|---:|
| Original daily retest | 106 | 16 | 90 | −37.77% | −39.36% | 32 |
| R1/S1 and advancing close, original bracket | 56 | 16 | 40 | −1.10% | −2.76% | 14 |
| R1/S1 and advancing close, daily range stop and 2R | 57 | 14 | 43 | −0.51% | −4.00% | 15 |
| Same daily stop and target, High only | 20 | 7 | 13 | +3.32% | −0.07% | 5 |
| Same daily stop and target, days 1–20 only | 36 | 11 | 25 | +5.82% | +2.72% | 9 |
| **Full variant, High and days 1–20** | **12** | **6** | **6** | **+6.44%** | **+3.40%** | **2** |
| Full variant, use one confirming close | 12 | 6 | 6 | +7.89% | +7.65% | 2 |

The default variant returned **+$643.98** on $10,000 at saved costs and **+$340.35** at higher costs. Its higher-cost replay lost **0.41% before 2026**, then gained **3.83% in 2026** on two trades. The month filter alone had a larger sample and positive returns in both periods at either cost level. Keep the settings available for research and retain the existing decision to park the pair pending more evidence. [Native replay report](../trading-engine/reports/gold_pivot_confirmed_variant_2026-12-12.json) · [Signal evidence](../trading-engine/reports/gold_pivot_confirmed_variant_2026-12-12_signals.csv)

### User design · Higher-timeframe context and an M5 trigger

Use market structure, volatility, higher-timeframe pivots, and indicators to build a directional case. Use the M5 daily pivot break, retest, and confirmation to time the entry. The setup can occur at the central pivot P, R1, S1, or another daily pivot. A break above and hold above suggests a long setup. A break below and hold below suggests a short setup. The level's name does not determine the trade direction.

| Chart used | Pivot levels on that chart | Input period |
|---|---|---|
| M5 | Daily pivots | Previous completed broker day |
| H4 | Weekly pivots | Previous completed broker week |
| D1 | Monthly pivots | Previous completed broker month |
| W1 | Yearly pivots | Previous completed broker year |

- **Directional case.** Use completed H4 candles to assess a break above or below a weekly pivot, a retest, and continuation. A bullish hold above weekly P can put weekly R1 in view. A bearish hold below weekly P can put weekly S1 in view. Record the monthly and yearly map alongside it. This is directional context for a separate M5 trigger. The tests must distinguish a confirmed H4 sequence from the price simply sitting on one side of weekly P.
- **Approach to the level.** Measure whether price approached the daily pivot in a one-way extended move or consolidated nearby before breaking. Check consolidation within adjacent intervals such as P–R1, P–S1, and S1–S2. Record extension, consolidation, and volatility at the time of the break so later replays can compare them before setting any thresholds for entries.
- **M5 confirmation.** Keep the original breakout candle and the retest area. After a break and a hold, require the confirming candle to push through the retest area and beyond the original breakout candle in the trade direction. For a long, the confirmation should be higher, and for a short it should be lower. Compare closes beyond the original breakout candle's close and beyond its high or low before choosing the final reference. Use completed candles to confirm an entry.
- **Room to target.** Before entry, map any weekly, monthly, or yearly pivot between the planned entry and the next daily pivot or risk-based target. Record the nearest obstacle and the available distance in units of initial risk. For example, a weekly pivot between daily P and S1 could cause a rejection before the daily S1 target. Compare the effect of this obstacle before setting a skip rule or alternate target.
- **200 EMA evidence.** Record price alignment with the 200 EMA and distinguish it from a break, retest, and continuation sequence. For a bullish example, price breaks above the 200 EMA, retests it, and then closes above the original break area. Mirror that for shorts. Record the EMA timeframe so the M5 trigger and higher-timeframe context can be evaluated separately.

The current Gold M5 daily variants use the previous broker day's pivots and can count price above or below the M5 EMA 200, the daily open, VWAP, and proximity to the opposite previous-day extreme. The advancing confirmation in `daily_confirmed_first_pivot` compares against the immediately preceding M5 close. The macro bounces use weekly and monthly data as separate entries. Their existing calculator calls use different chart labels from the mapping above, but the prices come from the weekly and monthly aggregates and the Traditional formula is the same. The current daily entry does not use H4 breakout bias, higher-timeframe obstacles, or an EMA break-and-retest sequence. [Master spec](MASTER_STRATEGY_FILE_v1_9.md#312-pivot-break-and-retest-conditional-standalone-needs-other-confluence) · [Pivot indicator contract](CONTRACTS.md#indicators)

#### Context measured on the existing trades

Reproduced and annotated 106 original trades and 12 trades from the stricter confirmed variant. These are comparisons of filled trades. The higher-timeframe levels came from completed broker-date periods, with a clipped first period and unobserved prior periods excluded.

| Context in the original replay | Trades with condition | Other measured trades |
|---|---|---|
| Weekly pivot between the fill and the planned target | 2 wins in 41, **−0.830R** average | 14 wins in 65, **−0.214R** average |
| Price on the trade side of weekly P | 15 wins in 89, **−0.386R** average | 1 win in 17, **−0.802R** average |
| Confirmation closed beyond the retest area's far edge | 10 wins in 39, **−0.131R** average | 6 wins in 67, **−0.639R** average |
| Confirmation closed beyond the original breakout candle's high or low | 13 wins in 71, **−0.398R** average | 3 wins in 35, **−0.564R** average |
| Consolidating hour before the break | 8 wins in 65, **−0.519R** average | 8 wins in 41, **−0.347R** average |
| Extended approach before the break | 6 wins in 22, **−0.299R** average | 10 wins in 84, **−0.493R** average |

The weekly obstacle coincided with longer targets. Median target distance was **5.29R** with an obstacle and **3.46R** without one. Within the **above 3R through 6R** band, the obstacle group still won **0 of 14** versus **5 of 19** with a clear path. In the 12-trade stricter variant, each group went **3 wins and 3 losses**. Monthly obstacles appeared in 13 original trades and yearly obstacles in four. The clipped starting history left yearly levels unavailable for 37 original trades.

The approach measure uses a contiguous hour of M5 candles *before* the original breakout. Consolidation means net travel was 30% or less of the sum of all close-to-close moves. Extension means travel toward the pivot was at least two average candle ranges with efficiency above 30%. These diagnoses describe the tests and do not set entry rules. This sample gave no clear reason to exclude extended moves. The EMA alignment flag was present on every annotated original and stricter fill, so it could not separate winners from losers. The EMA retest sequence, causal H4 breakout bias, and any rule about target obstacles remain distinct research tests. [Context audit](../trading-engine/reports/gold_pivot_context_study_2026-12-12.json) · [Trade annotations](../trading-engine/reports/gold_pivot_context_study_2026-12-12_trades.csv)

### Consolidation and delayed confirmation replay

| Condition on the original Gold daily pivot | Wins / losses | Full return | Full return at higher costs | 2026 return (trades) | Max drawdown |
| --- | ---: | ---: | ---: | ---: | ---: |
| Baseline | 16 / 90 | −37.77% | −39.36% | −11.99% (32) | 42.09% |
| Linked range break | 10 / 51 | −19.17% | −20.26% | −8.83% (24) | 24.30% |
| Linked range retest | 7 / 33 | −12.05% | −13.55% | −6.57% (14) | 13.43% |
| Confirmed range, trimmed wicks, all shapes | 5 / 21 | −6.73% | −7.41% | −2.05% (9) | 7.24% |
| Allow up to 30 more minutes for confirmation | 7 / 24 | −8.07% | −8.88% | −2.95% (10) | 9.57% |
| Confirmed 1.5× median band, flat only | 2 / 3 | +3.99% | +3.78% | −2.55% (3) | 2.75% |

The trimmed-wick confirmation improves simulated expectancy from −0.452R to −0.260R per trade. Its annual returns were −1.47% in 2024, −3.36% in 2025 and −2.05% in the covered part of 2026. The separate median bands with 1.5× and 2× half-width made money across the full replay with five and three trades, respectively. Both lost money in 2026. Requiring a confirmed trimmed-wick range on the stricter profile cut its earlier +6.44% from 12 trades to approximately flat on three trades, with zero fills in 2026. Keep Gold Pivot parked and use these detector outputs as research evidence. [Replay results](../trading-engine/reports/gold_pivot_consolidation_study_2026-12-12.json) · [Signal evidence](../trading-engine/reports/gold_pivot_consolidation_study_2026-12-12_signals.csv)

### Consolidation with the month, London session and volatility settings

| Change to the earlier days 1–20 shortlist | Wins / losses | Full return | Full return at higher costs | 2026 return (trades) | Max drawdown |
| --- | ---: | ---: | ---: | ---: | ---: |
| Earlier shortlist | 15 / 52 | +9.50% | +6.99% | +1.03% (18) | 4.85% |
| Advancing confirmation close | 13 / 32 | +13.11% | +11.77% | +1.69% (13) | 4.65% |
| Skip the first 30 minutes | 11 / 31 | +9.82% | +8.68% | +0.74% (12) | 5.00% |
| Exclude Low volatility | 15 / 49 | +10.36% | +7.87% | +1.83% (15) | 4.07% |
| Require a clear weekly pivot path | 11 / 33 | +8.41% | +7.02% | +2.51% (14) | 2.99% |
| Range retest after the first 30 minutes | 6 / 10 | +7.56% | +7.12% | +0.82% (5) | 1.44% |
| Advancing close, High volatility and late entry, with a confirmed range | 1 / 2 | +0.69% | +0.68% | No trades | 1.00% |

Advancing confirmation is the strongest full-period candidate of the 32 settings. It returned +7.02% in 2024, +3.93% in 2025 and +1.69% over the covered part of 2026. It produced 13 wins, including 12 of the original winners, and reduced losses from 52 to 32. Requiring a range retest after the first 30 minutes reduced drawdown further, with five trades in the 2026 comparison. Keep consolidation as shared market evidence and retain both candidates for research. Both candidates have small 2026 samples.

No weekday qualified for exclusion across both earlier periods. Thursday averaged +0.142R in the baseline fills. The first 30 minutes alone lost 1.83%, and requiring High volatility alone left two trades in 2026. All 14 baseline fills where a linked range had broken but was still awaiting a retest lost. This subgroup was observed after the replay and needs a separate filter comparison. [Replay results](../trading-engine/reports/gold_pivot_combined_study_2026-12-12.json) · [Signal evidence](../trading-engine/reports/gold_pivot_combined_study_2026-12-12_signals.csv)

## Shared research instructions for the remaining strategy–pair reviews

- Keep consolidation, breakouts and retests together as market observations shared across instruments and setups. Keep each strategy's own entry rules available, and compare a proposed filter against its original replay.
- Check bounded and sloping ranges across several lengths. Compare full wick extremes, trimmed wick extremes, candle-body extremes and median-based bands. Record the formation before the break and keep the relevant edge fixed for later comparisons. A stray wick can belong to an otherwise valid consolidation.
- Track a closed-candle break, any pause, a near or exact retest, and the later confirmation separately. A pause can last two, five, ten or more candles within the configured window. A retest can come close to the breakout edge without touching it. Compare confirmation beyond the retest area, the breakout candle and both references. Record failed breaks and expired setups.
- Examine winning and losing trades by weekday, month or week, session timing, volatility, structure, relevant news, early movement, and holding time. Use the trade's own context and compare practical stop, target, protection and time-limit variants. Measure what happened after TP and SL within set windows such as 60 and 120 minutes. Retain counts, after-cost results, and all eligible signal timestamps, including skipped signals.
- For future portfolio research, compare taking the first eligible signal with waiting for stronger evidence under shared limits of one, two and four trades per day. Allow unused slots and select using evidence available at the time.

Use Gold Asia First-Break Continuation as the next pair review. It shares the Asia-session context of the completed Gold sweep-and-fade study and tests how the shared range evidence behaves on a continuation entry. [Testing Conditions](Testing%20Conditions.md)
