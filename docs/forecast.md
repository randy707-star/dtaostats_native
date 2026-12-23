# The forecast

Part of the [dtaostats native backend](../README.md).

## The forecast

With `SIM_CMD` empty (the default) the loop's forecast is `tools/loop/forecast.py`. It runs the
binary's `simulate` twice, from the same block and the same seed: side by side when the container
has 2 or more usable cores, else one after the other (`FORECAST_PARALLEL`, under **Side by side** below):

| In the file | `simulate` scenario | Sales at each epoch drain |
|---|---|---|
| `sim.miners_hold` | `--scenario root` | Root sells every dividend the chain gives its stakers into the subnet's pool, fee-free, as the root claim sells. Validators and miners keep their alpha, the validators' share of root's payouts included. |
| `sim.miners_sell` | `--scenario root-miner` | Root sells as above. Then the miners' held alpha is sold as `remove_stake` sells it: one swap with the swap fee, per subnet and drain. Validators keep their alpha. |

In both scenarios the validators keep setting weights: no validator goes inactive (see the activity cutoff
under [What is in the file](files.md#what-is-in-the-file)).

**The sale model.** Root's lot is root's payout less what validators keep of it (see [What validators keep of a root
payout](files.md#2-what-validators-keep-of-a-root-payout)). It is sold fee-free, in chunks, at the drain that credits
it (rule 13 under [Default projection](#default-projection)). In `miners_sell` the miners' lot follows as one swap
with the swap fee per subnet and drain, after the withheld share is recycled or burned (rule 11). In the 4-week runs
from block 9,783,529 every lot was sold: none was carried to a later drain.

**When the chain stops paying root.** The chain pays root only while the moving prices of the subnets
that receive emissions add up to more than 1. At 1 or less it takes root's alpha back, and nobody can
sell it. In `miners_hold` the sum stays above 1 for the whole four weeks. In `miners_sell` the prices
fall, and in the run from block 9,783,529 the sum reaches 1 after about 9.3 days: from there root is paid
nothing and sells nothing. `ROOT_SELL_RULE` (below) follows the chain in this by default.

**The interest of open longs.** An open long position of the chain's lending pays interest, 18 % a year on the
TAO it lifted out of the pool. The chain takes it in alpha: about four times a day it sells a little of the
position's collateral into the pool, with no swap fee, and burns the TAO. That lowers the price a little all the
time, with nobody trading, so it belongs in the forecast. At each drain of a subnet the forecast sells what its
longs owe since the last one, by the chain's own code (`src/longs.rs`). Over four weeks from block 9,783,529 it
lowers the price of 11 of the 139 subnets by 0.05 points or more, most on SN13 (0.25), SN22 (0.24), SN3 (0.23)
and SN17 (0.20), and burns 337 TAO in all. It moves no yield by more than 0.0002 points: the collateral is on no
stake.

**What is held fixed.** Held fixed in every forecast: no outside buying or selling, no lending
position opens, closes or ends, and every chain setting stays as it is at the start block. The
file names the settings that weigh most (`meta.forecast.chain_settings`), and one log line shows
them at the start and again whenever one has changed. On 22 December 2026, at block 9,778,360:

| Setting on the chain | Name in the file | Value |
|---|---|---|
| The price gate, which lowers the share of a low-priced subnet, and its rank | `price_gate`, `price_gate_rank` | on, 48 |
| The ranking by the TAO that flows in and out | `flow_ranking` | off |
| The discount on a price held up by recent buying | `recent_buying_discount` | 1.0 (full strength) |
| The tax on the pools, in percent a year | `pool_tax_pct_per_year` | 18.0 |

- **Engine.** Both runs use the fast engine with the steps of `FORECAST_STEP` (default
  `60:7200,240:86400,1800`: steps of 60 blocks up to block 7,200 of the forecast, of 240 up to block
  86,400, then of 1,800; one number is one step for the whole run). `FORECAST_STEP=1` runs the exact
  engine: the verify mode.
- **Side by side.** `FORECAST_PARALLEL` (default `auto`) decides how the two runs share the machine. `auto` runs them
  side by side for the exact engine, and when the container has 2 or more usable cores (the CPUs it may run on, capped
  by its CPU quota: `docker run --cpus` and `--cpuset-cpus` both count), and one after the other on 1. The quota is
  read at the cgroup root the process sees, which inside a container is the container's own; outside a container, a
  CPU quota on a service (`CPUQuota`) is not seen and only the CPUs it may run on count, so set `on` or `off` there.
  `on` is always side by side, `off` always one after the other. The start line prints the setting
  (`forecast_parallel=`), and the first finished forecast logs one INFO line saying how it ran and the usable cores it
  counted, and again whenever a later one runs another way. If one run fails, the other is stopped at once and the
  forecast fails, naming the run that failed; if the forecast itself is stopped, it stops both runs first. The merged
  result that `forecast.py` hands to the loop also records `parallel` (true or false), `cores` (the usable cores
  counted), each run's own `seconds` and the update's `wall_seconds`; side by side or not, the published
  `meta.forecast` has the same keys (its `seconds` is the whole update).
- **Root sell rule.** `ROOT_SELL_RULE` (default `chain-flag`) says which root alpha both scenarios
  sell at each drain. `chain-flag`: what the chain pays root, so nothing in a block where its root
  sell flag is off (the chain then recycles root's alpha). `all`: root's alpha dividends whatever the
  flag; the forecast undoes that recycle and sells alpha that the chain never pays out. `forecast.py
  --root-sell` gives the rule to both runs (`simulate --root-sell`; run by hand without the option,
  `simulate` takes `all`), and each run's own result must name the same rule (`meta.root_sell_rule`),
  or the forecast fails. The start line prints it (`root_sell_rule=`), and the published
  `meta.forecast` names it (`root_sell_rule`, below).
- **Complete or nothing.** Each run must exit 0 with a complete final file. Only then is one merged
  result written, and only a merged result is published. So every row carries every column, for
  both scenarios, at every horizon (a cell without a value is left out, and a `reason` in its place
  says why).
- **`meta.forecast`.** `run_id` = `<base block>-<step>-<the first 12 hex of sha256 of the scenario
  names, and the step plan when there is one, joined by commas>` (the same in every row, file and CSV
  line of one run), `base_block` (= `meta.sim_block`), `step_k` (the step at the end of the run),
  `mode` (`fast` or `exact`), `seconds` (wall time of the run, both scenarios), `scenarios` and
  `horizons`. Four optional keys follow: `root_sell_rule` (`all` or `chain-flag`: the
  `ROOT_SELL_RULE` both scenarios sold by), `validators_keep_pct` (what validators keep of root's
  payouts as stake, in percent over all subnets; when no such payout on record can be used it is not
  known: the key is left out, `meta.native_null_reasons.meta` says why under the same name, and root
  sells its whole payout), `chain_settings` (the settings above, as they were at `base_block`) and
  `step_plan` (`FORECAST_STEP`, when it has finer steps near the start).
- **Yield after the price change.** The last horizon of each scenario adds one key:
  `net_yield_pct` in `miners_hold`, `est_yield_pct` in `miners_sell`, each
  `(100 + alpha_yield_pct) x (1 - price_drop_pct / 100) - 100` with the cell's own two numbers. So
  the three numbers of a cell add up.
- **`yield_4wpct`.** Filled from the 4-week (201,600-block) cell by one rule:
  `sim.miners_sell.w4.est_yield_pct` (root sells in both scenarios, the miners in
  `miners_sell`). It is left out when the row has no such value: no forecast carried, 201600 not the
  last horizon, or a cell without a yield or a price drop. `meta.model_pending` lists `yield_4wpct` while
  some row lacks it. The Python program's two selling settings, `ROOT_SELL` and `MINER_SELL`,
  are not taken (see [The six model settings](#the-six-model-settings)).
- **The CSV.** `dtaostats.csv`, beside `dtaostats.json`, holds the same rows in the same order:
  `netuid`, the 14 original keys, the shared forecast columns, then `block` and `sim.run_id`. The
  forecast columns are named by their JSON path: scenario (`miners_hold`, `miners_sell`) x horizon
  (`d1`, `w1`, `w4`) x (`price_drop_pct`, `alpha_yield_pct`), then the last horizon's `net_yield_pct`
  and `est_yield_pct`; 14 columns for three horizons. One column spec serves both files
  (`csv_header` and `sim_columns` in `tools/loop/document.py`). A value that is left out of the JSON
  is an empty cell.

## Fast and exact

The binary has two forecast engines (`simulate --engine exact|fast`).

- **Exact** (`FORECAST_STEP=1`): every block runs through the runtime's whole block hook
  (System::initialize, SubtensorModule's `on_initialize`, `on_idle`, the end of the block), with
  the named forecast writes under [Default projection](#default-projection). Four weeks are 201,600
  block steps per scenario.
- **Fast** (`src/ff.rs`, the default): the same chain state, stepped k blocks at a time. A step
  ends at every horizon, and the steps are 20 blocks long around the block at which the chain stops paying
  root. Per step:
  1. The per-block terms, once, by the chain's own functions: the block emission, its split across
     subnets (each subnet's moving price, cut by the discount for recent buying, then by the price
     gate) and each subnet's TAO in, alpha in, alpha out and excess TAO.
     Each is scaled by the blocks it covers. The terms are read with the moving prices as they will stand
     half-way through the step, because they drift, and at the first block of the step that
     lies on the emission gate bar's grid (a multiple of 360), or at the step's first block when it
     holds none, so the shares refresh the gate bar as the chain does. `meta.fast.gate_bar_reads`
     counts those steps (`meta.fast` is in the file `simulate` writes, not in `dtaostats.json`).
  2. Per subnet, the accrual of those blocks: the chain's own injection and chain buy, then the
     alpha-out split into burn, recycle, owner, validator, miner, root and gamma.
  3. The epoch, once per step per subnet: a subnet whose epoch blocks fall in the step
     is drained once, at the last of them, on all that is pending up to it. The drain is the exact
     engine's drain, with its corrections and sales.
  4. The moving prices in closed form for the step's blocks, at the mean spot price of the step: the price
     before the drain and the one after it, each for its blocks; then the root proportion and the oracle feed, once.

What the fast engine leaves out, listed in `meta.fast.left_out`: the per-block cap on epochs (an
epoch the chain defers is drained at its scheduled block); in the gamma conversion, the sale floor,
the purchase ceiling and the author fee settlement; and the hook's other per-block work
(registration prices, the basket flush, the root maps), which moves no forecast value. The pool tax of
a step's blocks is taken by one formula; it leaves the price as it is.

One more difference, not in `meta.fast.left_out`: the fast engine starts no block, so it has no
block author. The block author's share of the miner sale's alpha fee is burned there, as the chain
burns it for a block with no author; the exact engine pays it to its stand-in author. The tables
below include this difference.

It also has no branch on the epoch consensus: a subnet whose `SubnetEpochConsensus` is Null is
drained by the same rule as a Yuma subnet, so the chain's non-Yuma epoch rules are not modelled
(`meta.fast.left_out` says so too). The tables below include that difference: the 11 Null-consensus
subnets are, from block 9,783,529, within 0.003 percentage points of price drop at 1 day and 1 week and within 0.04
at 4 weeks, and within 0.11 % relative of alpha yield.

**The step-1 pin.** `tests/simulate_fast.rs` runs both scenarios from recorded block 9,778,360
for 720 blocks with both engines, the fast one at step 1, and requires every cell at 360 and 720
blocks to agree within 0.05 percentage points of price drop and 0.001 % relative alpha yield. This
is a tolerance, not a byte match.

**The default steps.** `60:7200,240:86400,1800`: steps of 60 blocks for the first day, of 240 up to
day 12, then of 1,800. A long step goes wrong where a price has just moved: the chain's
moving price is far behind it, and the emissions follow the moving price. So the first day has the
shortest steps, and later ones cost less and less. The day on which the chain stops paying root needs no care here:
around it the steps are 20 blocks long with every choice. The default is the
most exact choice we found that finishes within one block time on 2 cores. The table gives the cost of each
choice and its distance from the
exact engine, over all 139 subnets, from block 9,783,529 (runtime 602) in `miners_sell`. Price is the gap in
percentage points of `price_drop_pct`, yield the relative gap of `alpha_yield_pct`; each cell is the
median and the largest. SN3 is left out of the yield columns, here and below: its validators' part is set
so low that root takes all of it at that block, so the fast engine gives its validators nothing for the four
weeks (**Root-only subnets** under [What is in the file](files.md#what-is-in-the-file)), and the exact engine
0.0043 % in all.

| `FORECAST_STEP` | Time, one scenario, one core | 1 day: price | 1 week: price | 4 weeks: price | 1 day: yield, % | 1 week: yield, % | 4 weeks: yield, % |
|---|---|---|---|---|---|---|---|
| `1800` | 3.3 s | 0.0005 / 0.124 | 0.0011 / 0.132 | 0.0020 / 0.084 | 0.010 / 1.10 | 0.010 / 0.851 | 0.0099 / 0.639 |
| `360` | 10.1 s | 0.0003 / 0.0080 | 0.0007 / 0.029 | 0.0028 / 0.044 | 0.0001 / 0.151 | 0.0001 / 0.103 | 0.0001 / 0.058 |
| `60:7200,240:86400,1800` (default) | 7.5 s | 0.0001 / 0.0080 | 0.0008 / 0.011 | 0.0020 / 0.038 | 0.0000 / 0.034 | 0.0001 / 0.101 | 0.0057 / 0.254 |
| `60` | 30.6 s | 0.0001 / 0.0080 | 0.0008 / 0.0090 | 0.0026 / 0.036 | 0.0000 / 0.034 | 0.0000 / 0.027 | 0.0000 / 0.018 |
| `20` | 79.9 s | 0.0001 / 0.0080 | 0.0008 / 0.0090 | 0.0027 / 0.035 | 0.0000 / 0.011 | 0.0000 / 0.0083 | 0.0000 / 0.016 |

A crash shows it best. Block 9,632,036 was recorded 148 blocks after subnet 35 had lost 71 % of its
price (at runtime 497; the 602 runtime runs it here). The price drop of that subnet in `miners_hold`,
in percent; a negative drop is a rise:

| Subnet 35 after the crash | Exact engine | `1800` | `360` | `60` | The default steps |
|---|---|---|---|---|---|
| 1 day later | -3.39 | -3.99 | -3.60 | -3.41 | -3.41 |
| 1 week later | 43.00 | 42.65 | 42.94 | 42.99 | 43.00 |

On every other subnet of that block the default steps are within 0.006 percentage points of the
exact engine over the week.

The default steps against the exact engine, both scenarios, block 9,783,529, 139 subnets (max is the
largest gap; the 4-week yield is `net_yield_pct` for `miners_hold` and `est_yield_pct` for `miners_sell`):

| Scenario | Horizon | Price drop, percentage points: median / max (subnet) | Alpha yield, % relative: median / max (subnet) | 4-week yield, percentage points: median / max (subnet) |
|---|---|---|---|---|
| `miners_hold` | 1 day | 0.0000 / 0.0004 (SN76) | 0.0000 / 0.034 (SN49) | (4 weeks only) |
| `miners_hold` | 1 week | 0.0000 / 0.0042 (SN136) | 0.0001 / 0.109 (SN66) | (4 weeks only) |
| `miners_hold` | 4 weeks | 0.0002 / 0.023 (SN116) | 0.011 / 0.212 (SN140) | 0.0006 / 0.032 (SN135) |
| `miners_sell` | 1 day | 0.0001 / 0.0080 (SN140) | 0.0000 / 0.034 (SN49) | (4 weeks only) |
| `miners_sell` | 1 week | 0.0008 / 0.011 (SN141) | 0.0001 / 0.101 (SN66) | (4 weeks only) |
| `miners_sell` | 4 weeks | 0.0020 / 0.038 (SN57) | 0.0057 / 0.254 (SN134) | 0.0021 / 0.044 (SN57) |

From one block to the next the numbers hold still as long as nobody trades: between 599 pairs of forecasts one block
apart (from blocks 9,785,391 to 9,785,996), on a subnet with no trade and no payout in between, the price drops of
`miners_sell` moved in 99 of 100 cases by at most 0.00005 percentage points at 1 day, 0.0009 at 1 week and 0.017 at 4
weeks. What the others moved by: **Steady numbers** under [Measured](measurements.md#measured).

The steps keep to the gate's grid: the chain moves the price gate's bar every 360 blocks, and a step
that holds such a block reads its terms there.

## Default projection

Both forecast scenarios run subtensor's own code on the selected starting storage. Nobody stakes, unstakes, swaps or
calls `claim_root` or `redeem_basket`; the only sales are the scenario's (above). The loop runs them with the start
block's price feed kept up and with the epoch corrections below. The chain's own trades still run: the protocol's buy
with any excess TAO each block (`coinbase/run_coinbase.rs`, `inject_and_maybe_swap`), and gamma conversion at an
epoch, which sells and buys through the pools (`subnets/gamma.rs`, `mint_gamma_emission`). So does the pool tax, which
takes the same small share of both sides of every pool in every block (`coinbase/pool_liquidity_tax.rs`). The exact
engine also runs queued clean-up work already in storage.

- A subnet's root alpha accrues as pending root dividends while the total moving price of the
  subnets that receive emissions is above 1, and is recycled otherwise (`coinbase/run_coinbase.rs`,
  `emit_to_subnets`; the price test is `root_sell_flag_for_total_price`).
- On the chain, a root dividend goes to the validator's basket and is sold when a staker calls `claim_root`, or since
  runtime 602 `redeem_basket`; the sale is recorded in `SubnetRootSellTao` (`staking/claim_root.rs`). The forecast
  sells root's dividends at each drain instead, as that claim sells: an upper bound on root sales. On 23 December 2026,
  over 1,847 blocks up to 9,785,955, the real sales brought in 0.027 TAO in a block; the forecast of that day sells for 0.13.

The paths are under `pallets/subtensor/src/` at the subtensor commit pinned in `Cargo.toml`.

Run by hand, the exact engine lists what it assumes in `meta.assumptions` of the file `simulate`
writes (in `root-miner`, that list's line on the block author's share of the alpha fee, "burned",
holds for the fast engine only; the exact engine pays that share to its stand-in author, as item 3
below says), and its corrections in `meta.corrections`; the fast engine lists what it leaves out in
`meta.fast.left_out`. The loop publishes only the numbers. In plain words, with the feed kept up
and the corrections on, as the loop runs it:

1. Every value names its phase: start prices are read on the starting state before any block runs,
   a horizon's prices after that block's (or step's) chain code and the forecast's own writes.
2. The only sales are the scenario's: root's bucket at each drain, less what validators keep of it, and
   under `miners_sell` the miners' held alpha after it. Validators keep their alpha.
3. The exact engine names a fixed stand-in block author (one Aura authority, a public key with no
   secret), which receives the block author's fees, the author's share of the miner sale's alpha
   fee included (sold for TAO). The fast engine starts no block, so it has no author: that share is
   burned there, as the chain burns it for a block with no author.
4. No user transactions, and no governance, sudo or owner call; queued scheduler and encrypted
   calls are logged, never run. Work the chain's own code starts by itself still runs.
5. The exact engine runs the chain's own epoch schedule as in the starting storage, with its
   per-block cap and deferral. The fast engine drains each subnet once per step, at the last of
   its epoch blocks in the step (see [Fast and exact](#fast-and-exact)).
6. Gamma conversion runs as chain code, on the starting inputs (in the fast engine without the
   sale floor, the purchase ceiling and the author fee settlement).
7. The runtime code is fixed at the compiled spec version; no upgrade inside the horizon.
8. The TAO/USD price feed is sent again with the start block's value: after every block's start
   hook in the exact engine, once per step in the fast engine. (Run by hand,
   `simulate --oracle frozen` keeps the start record instead, so it ages out.)

The rest are the epoch corrections, the same in both engines. The starting state holds no neuron
state, so on it the chain's own epoch would pay server alpha to nobody, recycle the whole root
share and set the miner burned ratio to 0. The forecast corrects the subnet totals with named
writes (run by hand, the exact engine's `simulate --corrections off` runs the chain's epoch as it
is):

9. Every block, after the hook, each subnet's server and root pending emission moves from the
   chain's pending counters into the forecast's own buckets; its alpha stays in `SubnetAlphaOut`.
10. At a drain, the server and root amounts that the block's epoch took go to the buckets too (they
    can include that block's accrual and, in the first block, the pending held at the start), and
    the epoch's recycle of the root amount is undone exactly. A run that cannot find that recycle
    as one exact write fails its checks. Root alpha that the chain recycles before an epoch, while its
    root sell flag is off, stays recycled (with `ROOT_SELL_RULE=all` that is undone too).
11. Of the server bucket, the miner burned ratio's share (rounded down) is recycled or burned as
    the subnet's `RecycleOrBurn` says (unset means burn), with the chain's own functions; the rest
    is the miners' alpha (sold under `miners_sell`, held under `miners_hold`). The ratio used is the
    one before this drain: its start-block value until the subnet's first drain.
12. The miner burned ratio is then written as the chain's drain writes it: the withheld share over
    the server bucket, rounded down (0 for an empty bucket).
13. What validators keep of the root bucket stays outstanding, as their stake: the part they kept of the
    subnet's last root payout before the start block (for a subnet without a usable one, the part of all the
    others together). The rest is sold into the subnet's pool, fee-free, at the swap's minimum price, in
    chunks of at most 1000 x the pool's alpha reserve on a dynamic subnet; the TAO goes to the root subnet's reserves.
    A `ReservesTooLow` failure writes the lot off (burned); any other failure carries it to the next
    drain.
14. After a drain correction, the stored root proportion is recomputed from the corrected alpha
    outstanding.
15. Validator alpha that the epoch with no neuron state credits to nobody stays outstanding, as real
    stake would.

### The six model settings

They are six of the Python program's eight settings, with its names and values. The defaults have the
site's meaning, except `ALPHA_OUT` and `BURN_PCT`, which take the chain's own number, as the site's
file does today. Each is an
environment variable and a command-line option of the loop, and the file records the values in
force in `meta.choices`. None of them changes `next` or the forecast runs. The first five pick how
the original keys are counted, and with them five `observed` keys, as in the Python program:
`alpha_held_rao`, `eq_price`, `low_ratio_pct`, `liq_ratio_pct` and `alpha_burned_pct`. Every other
`observed` key is the same whatever the settings say.

| Setting | Default | What it changes | How to turn it off |
|---|---|---|---|
| `ALPHA_OUT` | `chain`: the chain's `SubnetAlphaOut` | The original key `alpha_out` and every original key made from it | Nothing to turn off. `site` (opt-in) adds the site's fixed patch by netuid; the chain carries its own correction since runtime 446, so the patch would count it twice. |
| `ALPHA_HELD` | `site`: `TotalAlphaStaked` + `SubnetProtocolAlpha` | `alpha_held` and the keys made from it | `unburned`: `SubnetAlphaOut` minus `AlphaBurned` |
| `ALPHA_BURNED` | `site`: the selected `alpha_out` less (`TotalAlphaStaked` + `SubnetProtocolAlpha`), whatever `ALPHA_HELD` says | `alpha_burned` and the keys made from it | `counter`: the chain's `AlphaBurned` |
| `ROOT_PROP` | `site`: R w / (R w + alpha_in + alpha_out), with the selected `alpha_out`; R = root's `SubnetTAO` in TAO, w = `TaoWeight` / (2^64 - 1) | `root_prop` | `stored`: the chain's `RootProp` / 2^32 |
| `BURN_PCT` | `slot`: the subnet's own miner slot of `SubnetEmissionWeights` (0.41 where it has set none) x `MinerBurned` | `burnpct` | `site`: 0.41 x `MinerBurned` on every subnet, the Python program's default |
| `YIELD_BASE` | `site` | No key of this file (it is the base of the Python program's CSV yield columns) | Nothing to turn off |

The Python program's other two settings, `ROOT_SELL` and `MINER_SELL`, are not taken: the forecast
sells by one rule (root's alpha in both scenarios, the miners' alpha in `miners_sell`), always runs
both scenarios, and `yield_4wpct` is `miners_sell`'s 4-week estimated yield. Set to a value in the
container's environment (`docker run -e`, or an override file), either one stops the start with
one line, `ERROR STOP BAD_SETTING: ROOT_SELL was removed: the forecast sells by one rule (...);
unset ROOT_SELL` (or `MINER_SELL`), and exit code 2; an empty value counts as unset. A value left
in the `.env` file has no effect: compose no longer passes either name. Run by hand, `--root-sell`
and `--miner-sell` are refused as unknown options: argparse's usage text, then one line ending in
`error: unrecognized arguments: --root-sell all` (the flag as given), and exit code 2; nothing is
logged and the loop does not start.
So every choice beyond the chain's rules is opt-in (`ALPHA_OUT=site`) or named: the site's
formulas in `meta.choices`, and the forecast's assumptions above.
