# Research Report — BingX SMS/Breakout Bot

**Date:** 2026-12-21  
**Universe:** 1155 pairs with local CSV (USDT-M; includes NCSK pairs that already had files)  
**Backtest:** $200 fixed, fee 0.05% RT, slip 0.1%, `--entry-delay 1 --limit-entry`, pivot 10/1, `--sms-only` unless noted  
**Code:** `тест стратегии/backtest.py` was not changed. Live bot and VPS were not changed.

This is a research / anti-overfitting log. Four filter ideas were tested on the same data and the same baseline. None improved the strategy across timeframes. Defaults were left as they were.

## Executive Summary

Baseline SMS, no extra filter:

| TF | Variant | Trades | WR | Expectancy | P&L |
|----|---------|-------:|---:|-----------:|----:|
| 1h | SMS | 4723 | 50.31% | 0.382 R | $4986.10 |
| 4h | SMS | 1525 | 48.59% | 0.337 R | $3012.97 |
| 1d | SMS | 362 | 57.18% | 0.487 R | $1908.70 |
| 1h | sniper SMS | 286 | 49.65% | 0.371 R | $102.80 |
| 4h | sniper SMS | 348 | 55.75% | 0.511 R | $1353.68 |

Four experiments were tested and rejected: S/R zone, 1W trend filter, wick strong-only, and pivot left 10–15.

**Conclusion:** on these 1155 pairs the core strategy does not need an extra filter. No tested filter improved win rate, expectancy, and P&L together on 1h, 4h, and 1d. Defaults were not refit to the best local slice.

## Methodology

- **Data:** local BingX candles already in `data/`. Signal timeframes: 1h, 4h, 1d. Extra downloads for later tests: 5m (837 CSV) and 1W (836 CSV). Missing files: 280 paused NCSK pairs and 39 symbols BingX no longer lists (`BadSymbol`).
- **Entry:** SMS only, alert one bar after the signal, limit fill at the bot Entry. Same loop as `backtest.py`. A rejected signal does not block a later signal on the same pair.
- **Expectancy:** mean R, `pnl / (|entry − stop| × qty)`.
- **Filter tests:** same baseline, same pairs, one change at a time. S/R, 1W, and wick tests used SMS, not sniper. Pivot sweep also re-ran sniper on 1h and 4h.
- **What the baseline does not include:** live TP barriers and the live wick skip. Those stay in the bot. The research baseline isolates the SMS entry/exit rules in `backtest.py`.
- **Wick in the live bot:** SMS with wick `< 20%` is skipped. The alert shows the wick percent. `20–40%` is tagged weak and still passes. `≥ 40%` is tagged strong. An API miss (`n/a`) does not drop the alert.

## Baseline Results

| TF | Variant | Trades | WR | Expectancy | P&L |
|----|---------|-------:|---:|-----------:|----:|
| 1h | SMS | 4723 | 50.31% | 0.382 | $4986.10 |
| 4h | SMS | 1525 | 48.59% | 0.337 | $3012.97 |
| 1d | SMS | 362 | 57.18% | 0.487 | $1908.70 |
| 1h | sniper | 286 | 49.65% | 0.371 | $102.80 |
| 4h | sniper | 348 | 55.75% | 0.511 | $1353.68 |

On 1d, sniper is not used: there is no higher timeframe filter.

## Experiments (all rejected)

### 1. S/R entry zone — Rejected

Long only if Entry was within 0.3% of a 1D/4H low pivot or EQL. Short only if Entry was within 0.3% of a high pivot or EQH. Levels used closed bars only, pivots 10/1.

| TF | Trades | WR | Expectancy | P&L | Rejected |
|----|-------:|---:|-----------:|----:|---------:|
| 1h | 988 | 49.19% | 0.298 | $552.12 | 79.5% |
| 4h | 260 | 47.31% | 0.267 | $281.82 | 83.3% |
| 1d | 64 | 51.56% | 0.337 | $57.57 | 82.7% |

The filter removed about 80% of SMS candidates that reached the entry check. WR, expectancy, and P&L all fell versus baseline. **Rejected.**

### 2. 1W trend filter — Rejected

Weekly trend used pivots 2/1 on closed weeks only. Bullish: last HH > previous HH and last HL > previous HL. Bearish: last HH < previous HH and last HL < previous HL. Fewer than 10 closed weeks, or fewer than two high/low pivots, or a mixed structure: `n/a`, and `n/a` did not reject the signal. Long passed only on bullish 1W; short only on bearish 1W. SMS only. Baseline for this test had no wick filter.

| TF | Trades | WR | Expectancy | P&L | Rejected |
|----|-------:|---:|-----------:|----:|---------:|
| 1h | 3641 | 50.70% | 0.398 | $4111.01 | 23.3% |
| 4h | 1170 | 47.95% | 0.327 | $2539.95 | 23.7% |
| 1d | 252 | 52.78% | 0.378 | $1123.21 | 31.1% |

On 1h, WR and expectancy rose slightly, but P&L fell from $4986.10 to $4111.01. On 4h and 1d, WR, expectancy, and P&L all fell. **Rejected.**

### 3. Wick strong-only — Rejected

Wick percent used the same rule as the bot: shadow of the pivot candle, first 12 five-minute bars, volume in the shadow divided by the pivot-candle volume. Because the bot requests only 12 five-minute bars, a 4h or 1d signal still measures only the first hour against the full candle volume.

| TF | Variant | Trades | WR | Expectancy | P&L | Rejected |
|----|---------|-------:|---:|-----------:|----:|---------:|
| 1h | ≥20% | 4284 | 49.21% | 0.356 | $4519.97 | 9.5% |
| 1h | ≥40% | 3764 | 48.46% | 0.335 | $3929.63 | 20.9% |
| 1h | ≥50% | 3454 | 47.92% | 0.315 | $3486.80 | 27.5% |
| 1h | ≥60% | 3081 | 47.74% | 0.310 | $2939.68 | 35.4% |
| 4h | ≥20% | 429 | 44.06% | 0.152 | $731.07 | 72.3% |
| 4h | ≥40% | 249 | 46.18% | 0.194 | $586.97 | 84.0% |
| 4h | ≥50% | 213 | 46.95% | 0.224 | $590.01 | 86.3% |
| 4h | ≥60% | 190 | 47.89% | 0.236 | $630.74 | 87.8% |
| 1d | ≥20/40/50/60% | 205 | 52.20% | 0.354 | $737.34 | 43.4% |

On 1h, even ≥20% was worse than the no-wick baseline, and ≥40/50/60 made WR, expectancy, and P&L worse again. On 4h, ≥20% cut P&L from $3012.97 to $731.07. On 1d, every computed wick was below 20% (max 16.4%), so ≥20/40/50/60 produced the same table. BingX 5m history covered about 44 days, from 2026-11-07. **Rejected.** Live wick skip stays at ≥20%.

### 4. Pivot left 10–15 — Rejected as a new default

Right stayed 1. Same entry rules. Full sweep was local; key rows:

| TF | Variant | Pivot | Trades | WR | Expectancy | P&L |
|----|---------|-------|-------:|---:|-----------:|----:|
| 1h | SMS | 10/1 | 4723 | 50.31% | 0.382 | $4986 |
| 1h | SMS | 11/1 | 4565 | 50.67% | 0.397 | $4847 |
| 1h | SMS | 12/1 | 4429 | 50.51% | 0.394 | $4717 |
| 1h | SMS | 13/1 | 4285 | 49.59% | 0.367 | $4059 |
| 1h | SMS | 15/1 | 3971 | 49.56% | 0.365 | $3417 |
| 4h | SMS | 10/1 | 1525 | 48.59% | 0.337 | $3013 |
| 4h | SMS | 13/1 | 1317 | 51.94% | 0.442 | $3384 |
| 4h | SMS | 15/1 | 1278 | 53.60% | 0.491 | $3230 |
| 1d | SMS | 10/1 | 362 | 57.18% | 0.487 | $1909 |
| 1d | SMS | 14/1 | 251 | 58.96% | 0.452 | $1734 |
| 1h | sniper | 10/1 | 286 | 49.65% | 0.371 | $103 |
| 1h | sniper | 14/1 | 186 | 56.99% | 0.569 | $244 |
| 1h | sniper | 15/1 | 168 | 50.60% | 0.381 | $71 |
| 4h | sniper | 10/1 | 348 | 55.75% | 0.511 | $1354 |
| 4h | sniper | 15/1 | 215 | 57.67% | 0.565 | $775 |

There is no single pivot that wins on every timeframe. 13/1 is a local P&L high for 4h SMS. 14/1 is a local P&L high for 1h sniper. Neither is universal. On 1h SMS, the largest trade set, 10/1 still has the best P&L. **Rejected** as a replacement for 10/1.

## What We Kept

- Pivot **10/1**.
- Wick **≥20%** remains the live SMS filter: below 20% the signal is skipped, and the alert shows the percent. Strong-only was not adopted.
- S/R zone is not used.
- 1W trend filter is not used.
- No change to live VPS settings, signal defaults, or `backtest.py`.

## What This Means for Buyers

- The published defaults were not chosen by keeping the best slice of these four tests.
- Extra filters were measured on 1155 pairs and then left out, including cases where one metric improved and P&L did not.
- Methodology, universe, costs, baseline, and rejected results are in this file. Raw trade lists stay local and are not required to read the conclusion.

## Appendix

Local only, not in git:

- `тест стратегии/backtest_results*` and `тест стратегии/backtest_trades*`
- experiment scripts: `тест стратегии/sr_backtest_experiment.py`, `тест стратегии/wick_backtest_experiment.py`, `тест стратегии/weekly_filter_backtest_experiment.py`
- download helpers: `download_all_data.py`, `download_5m_data.py`, `download_1w_data.py`
- candle CSV under `data/`

Unit tests at the time of this report: `pytest -q` → 341 passed.
