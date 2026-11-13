# Q1 — Is the edge real? Random-baseline significance, trial counting, live significance

Status: contract for stage Q1 (decision B64). Inspired by the *idea* (not code) in Andrea
Berdondini, *The theory of quantitative trading*: a result is only information once it is shown
it was unlikely to come from chance, and every configuration tried counts against the winner.
Q1 adds a **measurement**, never an automatic action: nothing in Q1 places, blocks, pauses or
promotes anything by itself, and no agent/LLM tool can change Q1 data or settings.

All money and ratios are `Decimal` (architecture rule: no float in finance modules). Random
numbers come from `random.Random(seed).randrange` (integers only). Same input ⇒ same output.

## 1. Core: `taos.eval.significance` (pure, no I/O)

### 1.1 Input

```python
@dataclass(frozen=True)
class SigTrade:
    symbol: str
    side: Literal["long", "short"]
    entry_at: datetime          # aware UTC
    exit_at: datetime           # closed trades only; open trades are excluded by callers
    ret: Decimal                # net return of the trade as a fraction of entry notional,
                                #  after fees/slippage (0.012 = +1.2 %)
    cost: Decimal               # round-trip cost fraction charged to the trade (fees+slippage)

@dataclass(frozen=True)
class PriceSeries:              # one per symbol, closed candles of ONE timeframe, ascending
    opened_at: tuple[datetime, ...]
    close: tuple[Decimal, ...]
```

`significance(trades, prices, *, runs=1000, seed, trials=1) -> Significance`.

### 1.2 Observed statistic

`observed = sum(t.ret for t in trades)` (sum of per-trade returns: size-independent, so position
sizing can neither help nor hurt the test; sizing is risk management, not edge).

### 1.3 Null model: random entries with the same exposure ("same trader, no information")

For each simulation and each trade `t`:
- `h` = holding length in candles: number of candles from the candle containing `entry_at` to the
  candle containing `exit_at` (minimum 1).
- pick a uniform random start index `j` in `[0, len(close) - 1 - h]` of `t.symbol`'s series,
  restricted to the evaluated period (callers pass only that period's candles);
- `raw = close[j+h] / close[j] - 1`; for `short`, `raw = -raw`;
- `ret_null = raw - t.cost`.

Same symbol, same side, same holding length, same cost, same number of trades. Because the side is
kept, a random long in a rising market also profits: the test measures timing skill *beyond* the
market's drift, which fixes the "p = 50 %" weakness of a plain coin-flip baseline.

`sim_total = sum(ret_null)`; repeat `runs` times. Trades whose symbol has fewer than `h + 2`
candles are dropped from both sides and counted in `excluded`.

### 1.4 Output

```python
@dataclass(frozen=True)
class Significance:
    status: Literal["insufficient", "strong", "suggestive", "random_like"]
    trades: int                 # trades used
    excluded: int
    episodes: int               # §1.5
    runs: int
    observed_pct: Decimal       # observed * 100
    random_median_pct: Decimal  # median sim_total * 100
    random_p95_pct: Decimal     # 95th percentile sim_total * 100
    p_value: Decimal | None     # (1 + #{sim_total >= observed}) / (runs + 1)
    trials: int                 # configurations tried for this strategy (§2), >= 1
    p_adjusted: Decimal | None  # 1 - (1 - p_value) ** trials   (Šidák)
    seed: int
    notes: tuple[str, ...]
```

- `status = "insufficient"` when `episodes < MIN_EPISODES (= 20)`; then `p_value` and
  `p_adjusted` are still computed if `trades >= 1` but must be rendered as "not enough data".
- otherwise by `p_adjusted`: `< 0.01` strong, `< 0.05` suggestive, else random_like.
- `runs` in `[100, 10000]`; default 1000. `seed` default: first 8 bytes of
  `sha256(strategy|version|from|to|trades)` as int; always reported.
- Quantize displayed pct to 2 places, p to 4 significant places (ROUND_HALF_EVEN), JSON as strings.

### 1.5 Episodes (clustered trades are one bet)

Trades sorted by `entry_at`; trade `b` joins the episode of the previous trade `a` on the same
symbol when `b.side == a.side` and `b.entry_at - a.exit_at <= a.exit_at - a.entry_at`. `episodes`
is the count of groups. Note added when `episodes * 2 < trades`: "many trades repeat the same market
move; the effective sample is the episode count".

### 1.6 Notes (English, short)

- `insufficient`: "fewer than 20 independent episodes; the result is not evidence either way"
- `trials > 1`: "p adjusted for N configurations tried for this strategy"
- excluded > 0: "N trades excluded (not enough candles)".

## 2. Trial registry (state.db, migration `0019_strategy_trials.sql`)

```sql
CREATE TABLE strategy_trials (
    id         TEXT PRIMARY KEY,
    strategy   TEXT NOT NULL,
    spec_sha   TEXT NOT NULL,   -- sha256 of the SKILL.md text actually backtested
    grid_key   TEXT NOT NULL,   -- '' for run; canonical sorted grid string for sweep/walkforward
    configs    INTEGER NOT NULL CHECK (configs >= 1),
    kind       TEXT NOT NULL CHECK (kind IN ('run','sweep','walkforward')),
    source     TEXT NOT NULL CHECK (source IN ('cli','web')),
    period     TEXT NOT NULL,   -- 'from/to'
    at         TEXT NOT NULL
) STRICT;
CREATE INDEX idx_strategy_trials_strategy ON strategy_trials (strategy);
```

- `trials(strategy)` = sum of `configs` over **distinct** `(spec_sha, grid_key)` (re-running the
  same thing is not a new hypothesis), minimum 1. The registry is append-only (no delete/update
  API).
- Recorded by: the CLI (`taos backtest run|sweep|walkforward`) after a successful run, unless
  `--no-record`; the **daemon** for web jobs (the child gets `--no-record`; the daemon records from
  the child's JSON `trial` block when the job succeeds). The child never writes state.db.
- Backtest output reads `trials` *before* its own record, plus its own configs if new, so the
  reported `p_adjusted` already counts the current attempt.
- Backtest JSON gains `"trial": {"spec_sha", "grid_key", "configs", "kind"}` and
  `"significance": {...}` (§1.4 as strings/ints). For walkforward the significance is computed on
  **out-of-sample stitched trades only**, with the walk-forward's `configs` = grid combinations.
  Sweep (in-sample) gets **no** significance block (selection makes it meaningless) but is recorded.
- `taos backtest trials --profile P [--strategy S] [--json]` lists rows and the per-strategy total.
- CLI text output adds one line, e.g.
  `Edge vs random: p=0.0123 (adjusted for 7 configs: 0.0830) → random_like · 34 trades / 22 episodes`.

## 3. Live significance (paper / shadow / live journal)

`taos.eval.live_significance.evaluate(profile, strategy, *, since, now, prices_source)`:
- closed trades of the strategy from `trades.db` (`trades` + entry order fills + intent side):
  `ret = realized_pnl / entry_notional`, `cost = fees of the trade's orders / entry_notional`
  (fees in quote; spot base-asset fees valued at fill price, same rule as `eval.journal.fees`);
- prices: closed candles of the strategy's timeframe from the profile market cache
  (`market.duckdb`), period `[first entry, now)`; missing candles ⇒ trades excluded, never fetched
  from the network by the dashboard;
- two windows: `all` (since `since`, default 180 days) and `recent` (last 30 closed trades).
- `trials` from the registry.

Exposed:
1. `taos report` (text + `--json`): per-strategy line as in §2.
2. `promote_eval` per-strategy evaluation: adds the significance and, when status is
   `random_like` with `episodes >= 20`, the **warning** "results so far are indistinguishable from
   random entries (p_adj=…); consider more paper time before promoting". Warnings stay warnings:
   promotion rules and the U5 checklist gates are unchanged (FR-EVAL-04).
3. Dashboard API `GET /api/v1/strategies/{name}/significance` (read-only, U1 envelope, profile
   scoped): `{ "all": Significance|null, "recent": Significance|null, "trials": int,
   "computed_at": iso }`. Computed in the dashboard process from read-only DBs; cached per
   `(profile, strategy, last closed trade id, trials)`; CPU budget: runs fixed at 1000.
4. When `recent.status == "random_like"` and `recent.episodes >= 20`, the strategy view shows an
   advisory "consider pausing" banner. No automatic pause (the book's auto-lock is deliberately
   left to the operator).

### 3.1 Refinements (as built)

- **Trades.** Side from the entry order's intent (`buy` = long, `sell` = short). Entry notional =
  Σ qty·price of the entry order's fills (fallback `filled_qty · avg_price`; neither ⇒ the trade is
  skipped with a note). `realized_pnl` from the OMS is already net of quote/base fees, so
  `ret = realized_pnl / entry_notional` is the after-cost return. "The trade's orders" (review M3) =
  the entry order, its child orders (`parent_order_id`: stop/take-profit), and fills on the trade's
  venue+symbol between `opened_at` and `closed_at` whose intent is the trade's own strategy or has
  no strategy (operator/guardian closes). A fill of ANOTHER strategy in that window makes the
  attribution ambiguous (the position is shared per venue+symbol) and the trade uses the assumed
  fee. A fee in an asset that is neither base nor quote (e.g. BNB), or a trade without
  any such fill, uses the venue's paper taker fee (`runtime.paper_fee_bps`) for both legs and the
  window gets the note "N trades use the assumed fee (X bps per fill); their own fees could not
  be valued". At most 5000 most recent closed trades are read (`MAX_TRADES`; with the core's
  `MAX_DRAWS` the runs drop to 400 at that size); a closed trade with a NULL `realized_pnl` is
  skipped.
- **Windows.** `all` = trades closed at or after `since` (default `now − 180 days`); `recent` =
  the last 30 closed trades regardless of `since`. Each window's candles start at the candle
  containing its own first entry (§1.3 "evaluated period"). Seed =
  `default_seed(strategy, "live", <window's first entry ISO>, <UTC day of now>, <trades>)`, so the
  result is stable within a day.
- **Prices** (`taos.eval.live_prices`), never from an exchange: `market.duckdb` read-only; inside
  the daemon process itself (web promotion evaluation) the existing DuckDB instance is reused for
  SELECTs only; while another process (the daemon) holds the cache, the daemon's read-only RPC
  `candles` is paged backwards with its new `end` parameter (≤ 30 pages of 1000 candles).
  Unreadable prices add "prices for S unavailable (…); its trades are excluded" and the result is
  cached for only 60 s (`INCOMPLETE_TTL_S`, review M4).
- **Report.** One line per window and strategy:
  `Edge vs random · <strategy> · all (180 days): p=0.0123 (adjusted for 7 configs: 0.0830) →
  random_like · 34 trades / 22 episodes`, then `recent (last 30 trades)`; `insufficient` prints
  "insufficient: not enough data · N trades / M episodes" without p. `--json` gains
  `"significance": {"<strategy>": {all, recent, trials, computed_at} | null}`. `all` follows
  `--since` when given.
- **Promotion.** The warning uses the `all` window (180-day Q1 default, not the FR-EVAL-04 metric
  period: shadow's 7 days rarely reach 20 episodes; `recent` drives the pause advisory of §3.4).
  The daemon (`ui.promotion`, promote actions) caches results like the dashboard (LRU 64, key
  `(profile root, strategy, last closed trade id, trials, UTC day)`, one computation at a time);
  any error in Q1 becomes a note and `significance: null`, never a failed assessment or report.
  Text: "<strategy>: results so far are indistinguishable from random entries (p_adj=…); consider
  more paper time before promoting." U5 payload: `significance` and `significance_warning` per
  strategy (U5 §2.2), the warning also in `warnings`.
- **Dashboard.** Path `GET /api/v1/profiles/{p}/strategies/{name}/significance`, same guards and
  `not_found` as `strategies/{name}`. Cache key `(profile, strategy, last closed trade id, trials,
  UTC day)` (the day keeps the seed and the 180-day window consistent), LRU of 64 results, one
  computation at a time, rate-limited per peer (`significance_read`, 30/min). Fixture: `tests/fixtures/ui_api/q1/strategy_significance.json`.
- `seed` is a 64-bit integer serialized as a decimal string in JSON (review M6: a JSON number
  above 2^53 loses precision in JavaScript); `--seed` accepts the same digits (0..2^64-1).

## 4. Web UI

- Backtest job result: a "Edge vs random" panel: observed vs random median/p95, p, p_adjusted,
  trials, episodes, status chip (strong/suggestive/random-like/insufficient) with an Indonesian
  one-sentence explanation; seed shown small.
- Strategy view: live significance card (all + recent), advisory banner per §3.4.
- Promotion view: the new warning appears with the other per-strategy evaluation warnings.
- i18n Indonesian; decimal strings via big.js; no new dependencies.

## 5. Out of scope

Automatic demotion/pausing, using significance as a blocking promotion gate, Binomial Evolution
Function (its binarisation discards payoff size; we use return-based Monte Carlo instead),
scheduled walk-forward (separate proposal).
