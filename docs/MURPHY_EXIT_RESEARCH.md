# Murphy exit and span research

The private evaluation shards contain `isolated_exit_research_v1` and
`isolated_span_observations_v1`. Each exit variant starts from the existing
confirmation ID, plan and simulated M5 entry. A variant can continue after the
control exits. A variant's state never controls subsequent confirmations.
Tracking starts with new confirmations after installation. Historical shards
retain their original hashes.

## Public references

| Source | Observation used in the research |
| --- | --- |
| [Span Auto Trader](https://www.xfine.info/satrader/) | The description shows user-configured entry and exit conditions, profit-taking, stops and reason codes. The product description supplies no comparison cohort or numerical exit specification. |
| [Span Auto Signal](https://www.xfine.info/sauto/) | Blue/red crossings identify change windows. The background shows red-span orientation. The developer explains price and time together and distinguishes acceleration and reversal. |
| [Chikou Span Attacker](https://www.xfine.info/cspan/) and [public usage notes, pp. 10–11](https://www.span-model.com/chikouspan/s_katsuyou.pdf#page=11) | Closing-price lines for the strong, cruising and gradual cases, confirmed lagging-span reversal for the underlying trend, and a touch of the 2–3σ area in a mature trend. |
| [Trading Tester PLUS](https://www.xfine.info/ttplus/) | Multi-timeframe practice and repeatable replay of an observed market interval using SB, Span Model and supported tools. |
| Developer's public examples [SB market phases](https://real-int.jp/articles/902), [red span](https://real-int.jp/articles/895), [span signals](https://real-int.jp/articles/503), [SB lines](https://real-int.jp/articles/2589) | Examples illustrate identifying the dominant direction, red-span turns, grace-period highs/lows, and the speed and direction of a trend. They are qualitative references and chart examples. |

## Public video follow-up — 2026-12-04

Toshihiko Masaki (Murphy) used an EUR/USD H1 replay to illustrate MACD as a
supplement to Super Bollinger, Span Model and time analysis. The timestamps
below refer to the public transcript. The replay illustrates decision-making.
It does not establish fills, the indicator's smoothing settings, or
cost-adjusted performance across pairs. [Public video](https://www.youtube.com/watch?v=RS0O-8Mt9FQ)

| Time | Explanation in the video | Use in existing Monitor evaluation |
| --- | --- | --- |
| [1:40–4:32](https://www.youtube.com/watch?v=RS0O-8Mt9FQ&t=100s), [6:31–7:19](https://www.youtube.com/watch?v=RS0O-8Mt9FQ&t=391s) | The blue bars' position relative to zero gives a slower directional reading. Their relation to the red signal line gives a shorter-term reading on the same H1 chart. The two-line display illustrates the crossing. | The display comparison suggests that the blue bars represent the MACD line. Track a MACD-line zero crossing separately from a line/signal crossing. The latter corresponds to a zero crossing of the Monitor histogram (line minus signal) for the same input and settings. The video's smoothing settings are unverified. |
| [16:23–19:40](https://www.youtube.com/watch?v=RS0O-8Mt9FQ&t=983s) | A prior-bar-low trail was reached by a wick while the closing-price +1σ condition still allowed the long to continue. Murphy explains his preference for closing-price decisions. | In the four existing initial-stop comparisons, look for same-ID cases where a stop is touched before confirmed trend withdrawal. Use observable price evidence to check subsequent continuation. Preserve each model's gap and intrabar ordering rules. |
| [17:22–19:40](https://www.youtube.com/watch?v=RS0O-8Mt9FQ&t=1042s), [27:09–28:23](https://www.youtube.com/watch?v=RS0O-8Mt9FQ&t=1629s) | The +1σ example illustrates keeping exposure through a pullback until a closing-price departure. In a later short example Murphy prioritizes Super Bollinger when the signals are hard to read. | Compare the existing directional 1σ exit with the two controls and other tracked exits on the same IDs. Review giveback, trend capture and cost-adjusted outcomes. |
| [16:48–16:56](https://www.youtube.com/watch?v=RS0O-8Mt9FQ&t=1008s), [31:03–31:19](https://www.youtube.com/watch?v=RS0O-8Mt9FQ&t=1863s) | Murphy discusses splitting management between stops and illustrates taking part of the profit while managing the remainder at +1σ. | Use this as context for interpreting existing profit-protection results. The example supplies no performance estimate for a split exit. |
| [30:02–30:44](https://www.youtube.com/watch?v=RS0O-8Mt9FQ&t=1802s) | Murphy first discusses closing a short after a close above the referenced line, then considers a long separately as the setup develops. | Record withdrawal and any subsequent opposite-direction confirmation as separate events. Attribute an opposite entry only where contemporaneous evidence supports it. |

Apply these observations when reviewing the four existing initial-stop methods
and seven existing exit models. Compare matched signal IDs at a common cutoff
and use the cost sensitivity and acceptance criteria below. This follow-up
documents observations for review within the existing models.

## Exit definitions, version 1

| Public principle | Separate Monitor variant |
| --- | --- |
| Strong trend ending at the directional 2σ line | A completed main bar crosses back through its 2σ line compared with the preceding completed bar and its own line. |
| Cruising trend ending at the directional 1σ line | The same confirmed departure using 1σ. |
| Gradual trend ending at the centre line | The same confirmed departure using the centre line. |
| Underlying direction ends when the lagging span reverses | The completed SB lagging span first finishes on the fully opposite side of the corresponding past candle's high/low range. An overlap alone remains undecided. The existing SB lag displacement is 21. |
| Mature trend and a price touch in the directional 2–3σ area | At least eight successive main-frame closes strictly beyond their 1σ lines, with the latest SB lag and price relative to the blue span aligned. The isolated variant selects 2σ as the edge of the area. The observed price level remains in force until another verified main-frame observation replaces or clears it. |

For the first four variants, an observed close triggers an exit from the next
available M5 open after the observation. The use of the previous side to
establish a crossing, eight consecutive **closes**, the maturity alignment
and selection of the 2σ edge are Monitor research conventions. The mature
target becomes eligible after observation, with the initial stop taking
priority on ambiguous OHLC bars. A stop gap uses the adverse open. A confirmed
opening exit uses that opening price and excludes the remainder of that bar
from its excursions. Intrabar price observations remain simulated.

The two existing controls retain their current behavior. The existing
protection candidate can tighten using the lower-frame blue span and can
schedule withdrawal after a main-frame close beyond both the centre and blue
span. New variants use the original stop and existing objective, when present.
Holding, protective action, price-target profit-taking and trend withdrawal
are distinguishable in the evidence. Continuation requires no exit event.

| Strategy | Background | Main-frame regime and exits | Timing and existing protection |
| --- | --- | --- | --- |
| Swing | W1 and D1 | H4 | H1 and M15 |
| Day trade | D1 and H4 | H1 | M15 and M5 |

Use the existing SB expanding, cruising and gradual labels for subgroup
analysis when the main-frame lag and blue span support the trade. Keep
maturity and the one-bar upper and lower 3σ slopes as observations. A wider
band or 2σ excursion can also indicate acceleration. Compare the individual
variants before considering a combination. For a subsequent phase-specific
comparison, freeze the previous confirmed main-frame phase and map expanding
to 2σ, cruising to 1σ, gradual to centre. Only a demonstrated individual
advantage in held-out data makes its branch eligible. Lag reversal and the
maturity touch likewise require individual evidence before use in a combined
rule.

## Span signal observations

Use the 9/26/52 blue/red relationship and the first confirmed directional
point following a different relationship as a lighting event. Record the
point's close relative to the zone. Record a new 52-high or 52-low against the
preceding 52 completed bars, excluding the candidate bar. A red-span
direction update requires a new extreme and movement of the midpoint in the
corresponding direction. A rolling extreme can expire and move the midpoint
without a fresh extreme.

The developer gives five bars for H1 and above, eight for M5 and six to seven
for M15. The Monitor keeps M15 at seven. For reproducibility count the lighting
bar as the first bar, fix both excursions at the end of the window and compare
subsequent closes strictly against the directional extreme. Wick-only
breakouts and equality are recorded separately. A breakout or a lighting bar
outside the aligned 2σ line is acceleration evidence. A close on the other
side of the grace extreme is a reversal watch, with zone/price context needed
to interpret an actual turn. Counting and equality conventions are specific
to this research. One snapshot may skip several short-frame closes, so the
evidence measures observed bars.

## Forward acceptance

The development period ends on 2026-12-02 JST. Use only new eligible IDs after
the research revision is installed. Analyze matched cohorts through the same
observation cutoff, carry open marks and mark missing or censored cases
explicitly. Separate pre-entry invalidation. Charge 0.5, 1 and 2 pips per
formed trade for sensitivity. Report pips and initial-risk units, realised
and marked P/L, exit categories, MFE/MAE, giveback, duration, exposure and
drawdown by strategy and regime. Use signed base and quote exposures for
directional concentration. Drawdown from snapshot marks is sampled and does
not represent an account balance.

A research decision may be made after at least 20 eligible trading days and
100 matched formed trades, including at least 20 rule exits in any subgroup
proposed for adoption. These are fixed research review thresholds. Require
positive paired marked expectancy improvement over both controls at 1 pip
with a day-block 95% interval above zero and a positive point estimate at 2
pips. Require no worsening in 1-pip marked drawdown or peak directional
concentration versus the baseline, report trend-capture giveback and
strategy/session concentration, and verify the result with a common
contemporaneous receipt eligible lens. Too few receipt-eligible marks or
unresolved material underlying gaps defer the decision. A rule that passes
these checks still requires owner approval for the live judgment profile.

## Evaluation revision boundary

Evidence marked `opening_priority_v3` recognizes an executable opening stop or
target before an opening market exit and before an unknown intrabar sequence.
A gapped stop uses the opening price. A target keeps its limit price. When the
opening price exits a model, only that opening can extend that model's excursion.
An unresolved stop/target sequence after the open keeps the existing stop-first
convention. Costs remain assumptions, with the same initial-risk denominator.

Keep the historical hash chain. Compare the new revision on cohorts first
confirmed under it. Trades already in flight at cutover remain visible with
their original signal IDs for continuity and are excluded from the new-revision
acceptance cohort. Preserve the acceptance thresholds above. Recovered Span
event bars carry both their close and observation times. They do not establish
contemporaneous receipt or change strategy decisions.
