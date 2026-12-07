# Strategy audit against the written descriptions

Date: 2026-12-06. Scope: every strategy in the backtester (the nineteen registered strategies plus the pivot break-and-retest folder) compared with the master strategy file, version 1.9. Read-only audit: no strategy code, setting, test or backtest was changed. Severity is ordered by how likely a finding is to change results:

- **High** – changes whether a strategy trades, how often, or in which direction.
- **Medium** – changes levels, sizes, windows or targets in a way that moves results.
- **Low** – documentation, management outside the strategy layer, or a cosmetic mismatch.

Legend: DIFFERS = code does something else; MISSING = a described rule is absent; EXTRA = code rule the description does not contain; SUSPICIOUS = looks mis-transcribed, contradictory, or unable to trigger.

## A. One row per strategy

| Spec | Strategy | Implemented | High / Medium / Low findings | The one thing most likely to change results |
|---|---|---|---|---|
| 3.1 | Grabber | Yes, 3 variants | 2 / 3 / 3 | Both Asia extremes swept gives a silent BUY instead of a skip |
| 3.2 | Asia sweep-and-fade | Yes, 2 variants | 1 / 2 / 2 | The "both extremes taken" filter scans all history and blocks nearly every fade |
| 3.3 | Asia breakout | Yes, 3 variants | 1 / 2 / 2 | Stop is the breakout candle's extreme, not beyond the range edge |
| 3.4 | ORB / Pre-ORB | Partly | 0 / 3 / 2 | Pre-ORB is the same box as ORB; SuperTrend stop and trail absent |
| 3.5 | Power Ranger | Yes | 1 / 1 / 1 | The box only exists during the active session hour |
| 3.6 | Cracker | Yes, 1 version | 2 / 2 / 2 | Needs inputs that the settings screen does not expose, so it cannot run |
| 3.7 | OES 5-minute fade | Yes, off by default | 1 / 2 / 1 | Disabled unless switched on; waits for a failed break the description does not require |
| 3.8 | OES 4-hour continuation | No | 1 / 0 / 0 | The 4-hour and inverse 4-hour versions return nothing |
| 3.9 | All-time high | Yes, 3 variants | 2 / 1 / 0 | ATH price is caller-supplied and not exposed; fade tolerance zero |
| 3.10 | Intra-Range | Yes, 2 variants | 1 / 1 / 1 | Only available during the session hour |
| 3.11 | Reversal family | Partly | 2 / 2 / 1 | ORB value reversal does almost none of its described rules |
| 3.12 | Pivot break-and-retest | Yes (folder) | 0 / 3 / 1 | Targets stop at S2/R2; macro pivot bounce absent |
| 3.13 | Value area | Yes, 2 variants | 1 / 2 / 1 | Profile is empty outside the session window, so it often cannot fire |
| 3.14 | VWAP | Yes, 2 variants | 1 / 3 / 2 | VWAP is anchored to the oldest candle in the window, not the day |
| 3.15 | First pullback | Yes | 0 / 3 / 2 | "Impulse" is a single candle; "first" is not enforced |
| 3.16 | 513 (both versions) | No | 1 / 0 / 0 | No strategy file exists |
| 3.17 | 5M 200 EMA pullback | Yes | 1 / 1 / 2 | The 100-pip ATR rule reads a setting that is never computed |
| 3.18 | IFVG | Yes | 0 / 1 / 2 | Displacement is not checked; any gap plus sweep qualifies |
| 3.19 | $5 Grids | Yes | 0 / 3 / 1 | On FX the grid lines are 0 and 5, so the strategy silently never fires |
| 3.20 | Fibonacci quadrants | No | 1 / 0 / 0 | No strategy file exists |
| 3.21 | Candlestick types 2–5 | No | 1 / 0 / 1 | No strategy file; types 3–5 need an on-close version because pending orders are banned |
| 3.22 | Trend line third touch | No | 1 / 0 / 0 | No strategy file; a trend-line knowledge module exists unused |

## B. Cross-strategy findings (these affect many rows)

| Impact | Type | Finding |
|---|---|---|
| High | DIFFERS | The shared exit helper defaults to a 1.5 average-candle stop and a 3 average-candle target. Every strategy that does not force its own mode therefore ignores the stop and target written in its description. This affects ORB, Grabber, Asia fade, Asia breakout, ATH, First pullback, Reversal, PDH/PDL, Session-low, Value area and ORB value reversal. |
| High | MISSING | Cracker and All-time high need inputs that are not plain defaults (call direction, two levels, New York open time; ATH price; weekly R1). The settings screen only lists plain defaults and the API refuses unknown settings, so neither strategy can be given its inputs from the control centre and neither can signal in a normal run. |
| High | DIFFERS | Opening-range strategies ask for the box using the session name at the current candle. Outside the three short session windows the name is "Off Session" and the box lookup returns nothing. ORB, Power Ranger, Intra-Range and OES therefore stop trading after the first hour of a session, although the described box should stand for the day. |
| High | DIFFERS | The volume profile used by Value area and ORB value reversal is built from the current session window only (Asia 01:00–06:00, London 08:00–10:00, New York 08:30–09:30 in their local clocks). Outside those windows the profile is empty, and inside London it covers only the first two hours, so the value area is not the day's value area. |
| Medium | DIFFERS | The "conditional" gate counts the current session being open as one reason. Any conditional strategy evaluated during a session passes with no independent second reason, so it is not enforcing the description's "needs another reason". |
| Medium | SUSPICIOUS | No strategy checks that its last candle is finished. The simulator and the replay worker only pass closed candles today, so backtests are safe, but a live caller that passes the forming candle would be traded on, and the market facts would disagree with the strategy's own candle checks because the facts are filtered to completed candles only. |
| Medium | MISSING | Four described strategies have no strategy file: 513 (five-level scale-in and the 5/13 EMA version), Fibonacci quadrants, Candlestick types 2–5, and Trend-line third touch. A trend-line knowledge module exists but nothing uses it. |

## C. Findings by strategy

Findings are listed High first, then Medium, then Low. One line per finding.

### 3.1 Grabber

| Impact | Type | Finding |
|---|---|---|
| High | SUSPICIOUS | When both Asia extremes were swept inside the lookback window, the direction falls through to BUY instead of skipping. The bearish check is only read when the bullish one is false, so a both-sided sweep produces a one-sided trade. |
| High | DIFFERS | In the reverse-kick variant the structural stop is the highest high of the last three candles, not beyond the rejection high at equilibrium. For a short after an Asia-low sweep this can put the stop at or below the entry, and the signal is then discarded, so the variant rarely fires in structural mode. |
| Medium | DIFFERS | The equilibrium-confirmation variant never looks at equilibrium. It fires on any candle that closes beyond the previous close in the sweep direction, so it is a generic continuation entry rather than the described "confirming close away from EQ". |
| Medium | DIFFERS | A sweep up to three candles old still counts, so the entry is not necessarily the reclaim candle; up to two candles can pass between the reclaim and the signal. |
| Medium | DIFFERS | The default stop and target are volatility-scaled rather than "beyond the sweep swing" and "Asia extreme". The described levels are only used when the structural mode is selected. |
| Low | MISSING | There is no skip for strong one-way trend days and no "price trades through EQ with no rejection" kill for the standard variant (the EQ hold check covers part of it). |
| Low | EXTRA | Optional chop skip, Asia-range equilibrium as an alternative source, and previous-day-high/pivot target fallbacks are code rules the description does not state. |
| Low | MATCHES | London/New York session filter, Asia-boundary sweep with a close back inside, EQ support/resistance entry, Asia-extreme target and the three named variants are all present. |

### 3.2 Asia sweep-and-fade

| Impact | Type | Finding |
|---|---|---|
| High | SUSPICIOUS | The "skip if both Asia extremes are already taken" check looks at every supplied candle, including previous days. Older highs and lows almost always sit beyond today's Asia range, so with the default filter on the fade is blocked nearly every time and may effectively never trade. |
| Medium | DIFFERS | The default stop is 1.5 average candles, not the described 5–10 pips beyond the wick. The structural stop (the window extreme) is available but is not the default. |
| Medium | DIFFERS | The sweep is searched over the last two candles rather than requiring the reclaim candle itself, so the entry can be one candle late. |
| Low | DIFFERS | The "second candle confirmation" variant only checks a higher or lower close, not a second candle that holds the reclaim. |
| Low | MISSING | "Exit at once if price closes back inside after the entry" is trade management and is not implemented (consistent with the project's lane split). |
| Low | MATCHES | London/New York filter, entry against the sweep, equilibrium target with opposite-extreme and pivot options, optional solid-body and 5–10 pip structural stop concept. |

### 3.3 Asia breakout continuation

| Impact | Type | Finding |
|---|---|---|
| High | DIFFERS | The structural stop is the breakout candle's own low or high, not "outside the breakout structure". Because the close is outside but the wick can be inside the range, the stop can sit inside the Asia range, and structural mode discards the signal when the candle extreme is on the wrong side. |
| Medium | MISSING | Only the daily R1/S1 target exists. The described R2, previous-day high and 75% of ADR targets are absent. |
| Medium | SUSPICIOUS | The fixed distance unit is hard-coded to points while every other strategy uses the instrument's own unit. Fixed stops therefore mean different distances per instrument. |
| Low | SUSPICIOUS | The "close back inside" guard re-tests a condition that was already required to be false, so it can never fire. It is dead code rather than a protection. |
| Low | MISSING | "With volume" is reduced to one candle's range and body; no consecutive-candle drive test is offered. |
| Low | MATCHES | Close outside with the previous close inside, the retest variant, the outside-inside-outside variant, volume on the breakout candle, the completed-Asia and not-Asia filters. |

### 3.4 ORB / Pre-ORB

| Impact | Type | Finding |
|---|---|---|
| Medium | DIFFERS | The "Pre-ORB 15m" variant is the same opening-range box as the ordinary 15-minute ORB. A pre-market range before the open is not built, so the variant name overstates what it tests. |
| Medium | MISSING | The SuperTrend stop and the SuperTrend trailing exit are absent (the spec itself leaves the period open). The stop is the opposite box edge only when structural mode is chosen. |
| Medium | MISSING | The kill-on-close-back-inside and the "no volume after the break" kill exist only as helpers; no signal or trade is actually cancelled by them in this layer. |
| Low | DIFFERS | Two bullets are recognised but the caller must state the bullet number and the first trade's direction; the "stop for the day" rule belongs to the risk layer and is not present. |
| Low | SUSPICIOUS | The wide-range switch is a cap that is off by default. The described 100-pip switch to the Intra-Range fade never happens automatically; a wide box is simply not traded. |
| Low | MATCHES | Box lengths 30/15/5/2 minutes, breakout on a close, no retest needed, optional two-close confirmation, opposite-edge stop, no 200 EMA filter. |

### 3.5 Power Ranger

| Impact | Type | Finding |
|---|---|---|
| High | DIFFERS | The 15-minute box is looked up using the session at the current candle. During New York that session ends at 09:30 New York time, so the box cannot be used after the first hour even though the described setup is the New York opening range for the day. The same limit applies in London and Asia. |
| Medium | DIFFERS | The box defaults to whichever session is active, so a run during London marks London's first 15 minutes, not the New York box the description centres on. Asia is selectable. |
| Low | MISSING | No news or holiday skip and no "price trapped inside the box" check. |
| Low | MATCHES | First-15-minutes box, close outside, next-candle retest closing in the breakout direction, entry on a confirming close beyond the retest extreme (the on-close substitute for the banned buy stop), 40/120 defaults, and the close-back-inside kill helper. |

### 3.6 Cracker

| Impact | Type | Finding |
|---|---|---|
| High | MISSING | The strategy needs a call direction, two price levels and a New York open time. None of these has a plain default, so the settings screen does not offer them and the API refuses them as unknown. In normal control-centre use the strategy can never signal. |
| High | SUSPICIOUS | The entry window is the five minutes after the open. On five-minute candles only the first candle can ever qualify (the next one closes after the window), so at most one candle per day is even considered; the description expects one-minute or five-minute closes through the level. |
| Medium | SUSPICIOUS | "Whichever level is tapped first" is implemented as the tapped level closest to the candle's open, not the level reached first in time. On a one-minute candle that spans both levels this chooses the wrong trigger. |
| Medium | DIFFERS | Friday entries are skipped outright. The description downgrades Friday calls ("pullbacks") and does not ban them. |
| Low | DIFFERS | Sells while price is below equilibrium are always skipped unless a manual flag is set. The description only says such a trade is in trouble if price gets back above equilibrium. |
| Low | MISSING | No end-of-month, CPI/NFP or bank-holiday skip (the file states these are intentionally absent). |
| Low | MATCHES | Call direction plus a close through the level, buy skip while under the Asia low, 60/60 defaults, 1:2 selectable, 90-second time limit, extended-edition switch, structural stop and equilibrium target options. |

### 3.7 OES 5-minute fade

| Impact | Type | Finding |
|---|---|---|
| High | MISSING | The strategy is switched off by default and returns nothing unless explicitly enabled, so it does not trade in any standard run. |
| Medium | DIFFERS | It waits for a failed break (a close back inside the box) before entering. The description says to trade the opposite of whichever side breaks first, and the code's wait is documented as an assumption, not a transcription. |
| Medium | MISSING | There is no default limit on how long after the open the first break may arrive, so a break hours later still qualifies; the description cancels when the box is not broken within the session window. |
| Low | DIFFERS | The structural stop is the extreme of the whole failed-break sequence, not a five-minute zone edge. |
| Low | MATCHES | First-five-minute box, opposite-side entry, 50/100 defaults, Gold spread adjustment through the fixed stop, per-session open clock. |

### 3.8 OES 4-hour continuation

| Impact | Type | Finding |
|---|---|---|
| High | MISSING | Both the 4-hour and inverse 4-hour variants return nothing. The specification describes the 4-hour break-hold-continuation as the closest match and says a 4-hour candle must close first; none of that is implemented. |

### 3.9 All-time high

| Impact | Type | Finding |
|---|---|---|
| High | MISSING | The all-time-high price must be supplied by the caller and is not detected from the data. Like the Cracker inputs it is not exposed, so the strategy cannot run from the control centre. |
| High | SUSPICIOUS | The rejection-fade variant requires the ATH price and weekly R1 to be exactly equal by default (zero tolerance). Two independently computed prices practically never match exactly, so this variant is effectively dead. |
| Medium | MISSING | The retest variant has no volume filter and the stop is the current candle's low, not "under the breakout structure" as described. |
| Low | MATCHES | Breakout requires a close above the level and above daily R3, with volume and a bullish candle; retest requires a break, a touch and a close back above; target R4 for longs; never shorts a plain ATH breakout. |

### 3.10 Intra-Range

| Impact | Type | Finding |
|---|---|---|
| High | DIFFERS | The opening range is looked up with the current session name, so the fade is only available while a session window is open. After the first hour the range disappears and no fade can be taken, although the range and the 100-pip test remain valid for the day. |
| Medium | DIFFERS | The literal variant requires the next candle to show a wick worth at least half its range at the edge. The description only says the next candle tests and rejects the top, so ordinary rejections without a long wick are missed. |
| Low | MISSING | The specification gives no stop; the code uses the setup candles' extreme. This is documented as an assumption, not a transcription. |
| Low | EXTRA | A second variant enters one candle earlier (close back inside after an outside close) and is not in the description. |
| Low | MATCHES | Minimum range size of 100 in the instrument's units, a break-and-close-back-inside followed by a rejection, target the other side of the range. |

### 3.11 Reversal family

| Impact | Type | Finding |
|---|---|---|
| High | DIFFERS | The ORB value reversal does almost none of its described rules. It has no 08:00–10:00 or 15:30–16:30 window, no 15-minute opening range, no sweep of an Asia, previous-day or opening-range extreme, no engulfing requirement, no absorption test, no 200 EMA, and no split into a POC first target and an opposite-edge second target. It is a plain one-candle value-edge rejection. |
| High | DIFFERS | The session-low reversal requires the same candle to both sweep the low and be a bullish engulfing. The description says price takes the low, then a bullish engulfing candle appears, which allows the engulfing to be the next candle; those setups are missed. |
| Medium | DIFFERS | "Session low" and "session high" are implemented as the Asia low and high in the standalone session-low strategy and in the reversal module's session variant. A London or New York session extreme is not used. |
| Medium | SUSPICIOUS | The PDH/PDL reversal exists twice: once in the reversal module with a minimum sweep depth and a London/New York filter, and once as its own strategy with neither. The looser copy is registered separately, so the same setup is counted twice and can fire at any hour. |
| Low | MISSING | No buyer/seller absorption or volume-injection check (the data for it is not available). |
| Low | MATCHES | Sweep of a previous-day extreme with a close back inside, optional engulfing confirmation, equilibrium as the default target, stop beyond the setup window, London/New York filter in the main module. |

### 3.12 Pivot break-and-retest

| Impact | Type | Finding |
|---|---|---|
| Medium | MISSING | Only the next pivot is targeted (S2 for a short, R2 for a long). The described continuation to S3 after S2 holds, and to R3/R4 after R2, is absent. |
| Medium | MISSING | The macro pivot bounce (weekly pivot or monthly S1 with a reversal candle) is absent. |
| Medium | MISSING | The stop is supplied by the caller; the described "beyond the retested pivot or swing" rule is checked when a stop is supplied but is not computed. |
| Low | EXTRA | The narrow-range block and the minimum confluence count are enforced as the stated ruling; both are extra relative to the older description but are required by it. |
| Low | MATCHES | S1 break, retest from below and close below; R1 break, retest from above and close above; all candles since the break must stay beyond the pivot; next-pivot target must be ahead; no order is placed. |
| Low | EXTRA | The strategy lives in its own folder, which contradicts the one-file-per-strategy build rule. No effect on results. |

### 3.13 Value area

| Impact | Type | Finding |
|---|---|---|
| High | DIFFERS | The value profile covers only the current session window. Off-session the profile is empty and the strategy cannot fire; in London it sees only 08:00–10:00, in New York only 08:30–09:30. The described value area is the day's, not the first hour's. |
| Medium | DIFFERS | The breakout-retest variant targets daily R1/R2 pivots instead of the next volume node or the opposite value-area edge described in the text. |
| Medium | MISSING | The conditional gate is off by default, so the strategy can trade the value edge alone even though the description says it needs another reason. When switched on, the gate can be satisfied by the session reason alone. |
| Low | MISSING | The "trade away from the POC after consolidation" variant is absent, and the fade has no two-stage target (POC first, then the opposite edge). |
| Low | MATCHES | VAL rejection with a close back inside for longs, VAH rejection for shorts, never entering on the POC, the no-entry band around the POC, stop at the rejection extreme. |

### 3.14 VWAP

| Impact | Type | Finding |
|---|---|---|
| High | DIFFERS | VWAP is anchored at the first candle of the supplied window (about seven days by default), not at the current day's open or the London open. As the window rolls forward the VWAP level drifts, so it is not the described current-day or London VWAP. |
| Medium | DIFFERS | Mean reversion has no "stretched from VWAP" distance test. Any bullish candle below VWAP buys, however close to VWAP it is, which is not a stretched-away reversal. |
| Medium | DIFFERS | The break-and-retest variant targets daily R1/S1 pivots instead of the session high, previous-day high or the opposite standard-deviation band. |
| Medium | EXTRA | A third mean-reversion branch buys a bounce off VWAP and targets away from VWAP (R1/S1), which reverses the described "enter toward VWAP" idea. |
| Low | MISSING | There is no definition of a "decisive" break or of VWAP holding beyond the one close. |
| Low | SUSPICIOUS | The strategy needs a volume column and returns nothing without one, so its result depends on the data feed rather than only on price. |
| Low | MATCHES | Break above VWAP, retest from above and close above; the mirror for shorts; stop at the test candle's extreme; 47-point fixed defaults for the DAX; London versus current-day VWAP is not offered. |

### 3.15 First pullback

| Impact | Type | Finding |
|---|---|---|
| Medium | DIFFERS | The impulse is a single candle (two candles back) and the 30–60% pullback is measured against that candle's own high-low range. The description's strong trend and impulse leg are not measured, so ordinary one-candle moves qualify. |
| Medium | MISSING | "First" pullback is not enforced: nothing checks that no earlier pullback has already happened. |
| Medium | MISSING | Targets are R1 for longs and S1 for shorts only. The described R2, session high and VAH targets are absent. |
| Low | MISSING | The Daily Flip use is absent. |
| Low | EXTRA | A 200 EMA agreement is required as a hard filter, though the description lists it only as suggested confluence. |
| Low | MATCHES | Pullback that holds support (the pullback low stays above the impulse structure), entry on a close that reclaims the pullback high, structural stop at the pullback extreme. |

### 3.16 513

| Impact | Type | Finding |
|---|---|---|
| High | MISSING | No strategy file exists. Version 1 (daily-candle bias, Daily Flip and POC and Asia levels and ADR boundaries, three scale-in entries, ADR stop and 75% ADR target) and version 2 (5/13 EMA cross with pivot, Daily Flip and 200 EMA confluence) are both absent. |

### 3.17 5M 200 EMA pullback

| Impact | Type | Finding |
|---|---|---|
| High | SUSPICIOUS | The "100-pip stop when ATR is above 4.0" rule reads an ATR value from the settings. No ATR is ever computed or supplied, so the value is always zero and the wider stop can never trigger. |
| Medium | MISSING | The pullback is tested only against the 200 EMA. The described Daily Flip and POC tests are absent. |
| Low | MISSING | The daily R1/R2 target option is absent. |
| Low | SUSPICIOUS | The 60% solid-body threshold is fixed in the code rather than tunable, and "clearly above or below" the EMA is not measured; any close on the right side counts. |
| Low | MATCHES | Price on one side of the 200 EMA, a test of the EMA within the last two candles, a solid close away from it, 50-pip default stop and target, and the 100-pip alternative when the ATR condition is met. |

### 3.18 IFVG

| Impact | Type | Finding |
|---|---|---|
| Medium | MISSING | The displacement that creates the gap is not checked. Any fair value gap that was later closed through qualifies, even without the described sweep-and-displace move. The sweep check that does exist only looks for a level being crossed near the gap. |
| Low | DIFFERS | The described two-minute entry chart is not enforced; the strategy runs on whatever timeframe is selected and does not say so in the signal. |
| Low | MISSING | The order block is not defined, so the stop uses the inverse-gap edge or the tap extreme. This is documented as an assumption. |
| Low | MATCHES | Sweep of an Asia or previous-day extreme, a gap that is later closed through, retest on a close (not a pending order), 1:2 target default with equilibrium and opposite-extreme options. |

### 3.19 $5 Grids

| Impact | Type | Finding |
|---|---|---|
| Medium | SUSPICIOUS | There is no Gold-only gate. On a pair priced near 1.10 the nearest lines are 0 and 5; the support line is rejected as invalid and price is never near the resistance line, so the strategy silently never fires instead of being blocked with a reason. |
| Medium | DIFFERS | Support and resistance are the nearest lines to the lowest low and highest high of the last two candles, not the grid line that price is actually attacking. A trade can be assigned to a line up to half an interval away from the price action. |
| Medium | SUSPICIOUS | The stop is half an interval (2.50 dollars) and the target is the next line (5 dollars), a 1:2 reward. The description also says 1:1 and gives a 25–35 pip stop with a 50 pip target. The specification contradicts itself; the code chose 1:2 and documented the conflict. |
| Low | DIFFERS | "Rejection and hold" is the generic two-close hold rule; there is no wick-rejection test, so a drifting close above the line counts as a rejection. |
| Low | MATCHES | Lines every 5 dollars, long when a line holds as support, short when it holds as resistance, stop on the far side of the interval midpoint, target the next line. |

### 3.20 Fibonacci quadrants

| Impact | Type | Finding |
|---|---|---|
| High | MISSING | No strategy file exists. The four equal-size entries at 0/25/50/75 percent, the single stop at the 100 percent line, the instrument stop distances and the POC/Asia/Flip/ADR targets are all absent. |

### 3.21 Candlestick types 2–5

| Impact | Type | Finding |
|---|---|---|
| High | MISSING | No strategy file exists for types 2, 3, 4 or 5. |
| Low | DIFFERS | If it is built as written, types 3, 4 and 5 place stop or pending orders at an extreme, which the project's no-pending-orders rule forbids; those entries will need the on-close version the rule requires. |

### 3.22 Trend line third touch

| Impact | Type | Finding |
|---|---|---|
| High | MISSING | No strategy file exists. The candidate trend-line knowledge module is never used by a strategy, so neither the third touch nor the counter-trend line break is implemented. |

## D. Completed-candle check

The current simulator and the replay signal worker pass only closed candles and set the current time to the candle's close, so no strategy can misfire on a forming candle in a backtest today. The strategy layer itself never verifies that the last row is closed; it uses the last row as the current candle. If a live caller ever passes the forming candle, every strategy below will trade on it.

| Strategy | Fires on an unfinished candle? |
|---|---|
| Grabber | Only if the caller passes one; no check in the strategy. |
| Asia fade | Only if the caller passes one; no check. |
| Asia breakout | No before 06:00 SAST even if the last row is unfinished, because it requires the Asia session to be complete. After that, no check. |
| ORB | The box only includes completed candles, but the breakout candle itself is not checked for completeness. |
| Power Ranger | Same as ORB: completed box, unchecked breakout and confirmation candles. |
| Cracker | No check; the New York open time is compared with the candle's close time, so an unfinished candle whose close time is in the window would be used. |
| OES | Completed box, unchecked failed-break candles. |
| All-time high | No check. |
| Intra-Range | Completed box, unchecked poke and rejection candles. |
| Reversal family | No check. |
| Pivot break-and-retest | Validates candle structure and ordering but not completeness; it would use an unfinished last candle. |
| Value area | No check; the profile it uses is built from completed candles only, so facts and candle checks can disagree. |
| VWAP | No check; the anchored calculation includes the last row whatever its state. |
| First pullback | No check. |
| 5M 200 EMA pullback | No check. |
| IFVG | No check; the inverse-gap report is built from the supplied rows. |
| Grids | No check. |

## E. Rules that can never trigger, or cannot trigger as written

1. Cracker needs a New York open time and two levels that the settings screen does not expose, so it cannot signal in a normal run; on five-minute candles only one candle a day is even eligible.
2. All-time high needs an ATH price that is not exposed; its rejection fade also requires exact equality with weekly R1 by default.
3. Asia fade's both-extremes filter scans the whole history, which blocks nearly every fade.
4. The 100-pip ATR stop in the 200 EMA pullback reads an ATR that is never computed.
5. OES is disabled by default, and both four-hour OES variants return nothing at all.
6. Grids never fires on instruments priced far below 5 dollars because its line calculation collapses to 0 and 5.
7. Asia breakout's close-back-inside guard is unreachable by construction.
8. ORB's automatic switch to the Intra-Range fade never happens because the wide-range cap is off by default.
9. Value area, VWAP and the value-edge reversal cannot fire outside the three short session windows because the volume profile is empty or the opening-range lookup fails there.
10. The four absent strategies (513, Fibonacci quadrants, candlestick types 2–5, trend-line third touch) have no rule that can trigger because they have no strategy file.

## F. Dossier-mode changes (STRATEGY_DOSSIER_PASS2.pdf, pass 2)

The dossier is a separate written source of strategy rules. Where the dossier gives a rule, this project is being changed to follow it when dossier mode is selected, while keeping the existing behaviour selectable and showing which version ran. Where the dossier does not give a rule, the existing behaviour is kept and the strategy is labelled so it is never mistaken for a dossier rule.

### Label scheme

- **"no dossier rules"** — the dossier never describes this strategy. These strategies must never show "looks real" in the strategy table or verdicts. They are VWAP (3.14), 200 EMA pullback (3.17), trend line third touch (3.22), Fibonacci quadrants (3.20), first pullback (3.15) and IFVG (3.18). The strategy verdict function now returns label "no_dossier_rules" / plainLabel "No dossier rules" for them.
- **"not in the dossier"** — the dossier names a strategy but not a specific rule used here. For 513: the Daily-Flip bias and the rejection-close entry rule used here are NOT in the dossier. For Intra-Range: the strategy's rules are from the master file, not in the dossier; the 30-pip fixed stop handed in dossier mode is an assumption, not a dossier rule.
- **"not stated in the dossier"** — a setting the dossier mentions by example (e.g. Power Ranger range length 5/15/60 minutes, opening session) but does not pin to one value; these are selectable, not forced to New York.

### What changed (this pass)

1. Grabber: default stop is a fixed 30 pips in dossier mode (stop_preset and fixed_stop really apply; sl_mode defaults to fixed rather than structural). "Structural beyond the sweep" stays selectable. Dossier target ladder in order: Asia opposite extreme, then daily pivot, then EQ, with 1:2 from the sweep extreme as the fallback. Old behaviour selectable; the running version is shown.
2. Intra-Range: the top-level `setdefault("sl_mode", "structural")` that blocked the dossier 30-pip fixed stop is removed. Dossier_rules=True now sets fixed mode. Label: "rules from the master file, not in the dossier".
3. 513: ADR lookback default is 20 days. Daily-Flip bias and rejection-close entry are marked "not in the dossier" in UI and docs. A clear note says scale-in is NOT modelled while the simulator holds one trade at a time.
4. Power Ranger: dossier mode enters on the retest candle's close back outside the range, with no extra third candle. NAS100 keeps two-candle confirmation (one gives direction, one confirms). Range length (5/15/60 minutes) and opening session are selectable and flagged "not stated in the dossier", not forced to New York.
5. Strategy table and verdicts: VWAP, 200 EMA pullback, trend line, Fibonacci quadrants, first pullback and IFVG are marked "no dossier rules" so they never show "looks real".

### What is solid

The parts that match their descriptions well are the market levels and the mechanical triggers: the Asia window and wick high/low, the previous-day high/low/pivots and equilibrium, the session clocks, the sweep-with-close-back-inside test, the outside-inside-outside pattern, the opening-range construction, the pivot break-and-retest trigger with its confluence and narrow-range checks, the inverse-gap retest, and the IFVG stop and 1:2 target. The weak points are the same across the set: the shared default exits override the described stops and targets, several required levels are caller inputs the screen cannot supply, the session gate quietly shortens many trading windows, and two strategies are unreachable from the control centre.

---

Read-only audit. No strategy file, setting, test or backtest was run or changed. `docs/DECISIONS.md` was not edited because this task forbids changing existing files.
