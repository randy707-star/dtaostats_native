# The files and their keys

Part of the [dtaostats native backend](../README.md).

## What is in the file

Each subnet is one row, `sn<netuid>`, in ascending `price`. Amounts in the 14 original keys are in
TAO or alpha (rao / 10^9); a ratio that is undefined on a row is 0.0 there, as in today's file, and
the loop names it in one `WARN` line and in `meta.native_null_reasons`. The Python program's
fifteenth key, `tao_dereg_excess`, is not written: no chain rule defines a deregistration excess,
so the key is left out rather than written as a guess.

No key starts with a digit and no value is null. The three horizons are `d1`, `w1` and `w4` (7,200, 50,400
and 201,600 blocks: a day, a week, four weeks); any other horizon is `b<blocks>`, for example `b720`. A
value the program does not have is left out, and `meta.native_null_reasons` says why (for a forecast cell,
the `reason` beside it).

| Key | Meaning in this file |
|---|---|
| `price` | The pool's spot price as the chain computes it, the price the forecast starts from: (1 - w) / w x TAO reserve / alpha reserve, w = the pool's quote weight; 1.0 on a subnet whose mechanism is not 1 |
| `trading_price` | The same number |
| `low_price` | `tao_in x alpha_in / (alpha_in + alpha_held - alpha_protocol)^2`: a constant-product estimate of the price once every holder but the protocol has sold (real swaps also follow the pool's weights and fees) |
| `tao_in`, `alpha_in` | The pool's reserves, `SubnetTAO` and `SubnetAlphaIn` |
| `alpha_out` | `SubnetAlphaOut` (setting `ALPHA_OUT`) |
| `alpha_held`, `alpha_burned` | As the settings `ALPHA_HELD` and `ALPHA_BURNED` say |
| `alpha_ratio` | `alpha_in / alpha_held` |
| `tao_locked` | `tao_in x alpha_in / (alpha_in + alpha_held - alpha_protocol)` |
| `liq_price` | `tao_in / alpha_held` for a subnet registered at or before `TaoInRefundDeploymentBlock`, else `tao_in / (alpha_in + alpha_held)` |
| `root_prop` | As the setting `ROOT_PROP` says |
| `yield_4wpct` | The forecast's 4-week yield after the price change: `sim.miners_sell.w4.est_yield_pct` (see [The forecast](forecast.md#the-forecast)); the same value as `est_yield_w4_pct` in `dtaostats-v2.json` |
| `burnpct` | The part of the subnet's emission that its miners' burn takes: the miners' share of the emission x `MinerBurned`. The miners' share is the subnet's own setting (`SubnetEmissionWeights`), and 0.41 where the subnet has set none (setting `BURN_PCT`). A fraction, not a percent: 0.41 on such a subnet when it burns all of its miners' emission, where `miner_burn` is 100.0 |
| `observed` | The pool and subnet at block H: raw rao amounts and fixed-point bits as decimal strings (`*_rao`, `*_bits`), values made from them, and the emission terms of H+1 listed below the table. A value the build does not compute or could not check is left out, with its reason in `meta.native_null_reasons.observed`. |
| `drain_note` | Only on a subnet whose epoch consensus is Null: the warning that a drain goes to miners, not validators, if no UID holds stake |
| `next` | The 12 per-subnet counters after the next block's start hook, including any epoch payout in it, as decimal strings |
| `sim.miners_hold.<h>`, `sim.miners_sell.<h>` | The forecast's `price_drop_pct` and `alpha_yield_pct` at horizon `<h>` (`d1`, `w1` and `w4` by default); the last horizon adds `net_yield_pct` (`miners_hold`) or `est_yield_pct` (`miners_sell`). Where a value is left out, `reason` says why. Absent until the first forecast result exists. |
| top level | `emission_per_block`, `chain_buy_per_block` and `tao_injected_per_block` (the official page's top line), `dereg_next` and `totals`; `totals` holds the Python program's three sums and this program's own raw numbers, which were top-level keys in earlier versions: `emission_gate_bar` (and `_bits`), `emission_bar_rank`, `block_emission` (and `_rao`); `next` holds the gate bar of H+1; `meta` says how the file was made, with the forecast's start block (`sim_block`), its age (`sim_age_blocks`), `forecast` (see [The forecast](forecast.md#the-forecast)), the settings in force (`choices`) and the stale fields |

`meta.model_pending` names what this program does not model: `sell_scenario` always (the shared
schema's fixed object, written as the Python program writes it), `totals.root_sell_tao_per_block`
(left out), `yield_4wpct` while some row lacks it, and `sim` while no forecast is carried.

The emission terms of H+1 in `observed`, and how each one is checked:

- `tao_emission` and `tao_emission_rao`: the subnet's TAO emission of H+1, output of the runtime's
  public functions on the state at H, checked against the emission lines of the block-start hook
  the step replays.
- `etao`: the split of the subnet's `alpha_out` of H+1 into burn, recycle, owner, validator, miner
  and gamma, in alpha and as `<part>_rao`, from the same functions. The owner, validator and miner
  parts are checked against the hook's own lines; burn, recycle and gamma only through the subnet's
  total alpha emission.
- `yield_per_day`, `yield_per_week`, `yield_per_4week` and `yield_per_year`, placed after
  `alpha_burned_pct`: 100 x 7200 x a x days / S0 for 1, 7, 28 and 365 days. a is the validator
  alpha that the hook of H+1 adds to `PendingValidatorEmission` (runtime public-function output,
  checked against the hook's lines), and S0 is the alpha on stake at H (`TotalAlphaStaked`).
- `emission_share` and `emission_share_bits`: the subnet's share of the block emission of H+1, after
  the gate and the enable switch. A line-for-line port of the runtime's private share code
  (`subnet_emissions.rs`), checked against the hook's own shares line.
- `gate` and `gate_bits`: the subnet's gate factor in H+1, from the same port, checked only
  indirectly, through the gated shares.

When a check or guard fails, the field is left out and `meta.native_null_reasons.observed` gives the
reason; so are the yields on a row whose S0 is not above 0. A row with a zero demand share
has no gate keys, as in the Python program's file; in a block whose gate bar is 0 no row has them,
with that reason.

Definitions that differ between teams, and this program's choice:

- **The yield.** `alpha_yield_pct` is the validators' alpha per alpha on stake over the horizon, as
  the site counts it: at each payout, the alpha paid over the alpha staked just before it, compounded.
  In a formula: y' = y + (paid / S) x (1 + y), with S = all alpha on stake: at the start block the chain's
  own total, `TotalAlphaStaked`, and from then on that total and what the forecast adds. S grows, because the
  owner's and the miners' new alpha is staked too, so a later payout of the same size is a smaller
  share. An example: 1,000 alpha are staked and 100 are paid, 10 %. Then new alpha brings the stake to
  2,000, and the next 100 are 5 %. The yield is 1.10 x 1.05 - 1 = 15.5 %. It is an average over all
  staked alpha, before any validator's take: who stakes with a validator gets more than this
  where much alpha lies on keys that earn no dividends, and less by that validator's take.
  `YIELD_BASE` is recorded only; it sets the base of the Python program's CSV yield columns, which this
  file does not have.
- **Alpha on no stake.** Not all alpha outside the pool is staked. An open long position of the chain's
  lending holds alpha, its collateral and what it lifted out of the pool, and the chain keeps that on no stake,
  so it gets no part of a payout and is not in S. At block 9,781,083, 24 such positions on 21 subnets held
  up to 59 % of the alpha outside the pool (SN97; SN13 41 %, SN3 31 %). The rest on no stake is one thing:
  root's dividends that wait to be put into the validators' baskets (`PendingBasketDeposits`). Alpha on
  stake, the lending positions and this waiting alpha together are the whole, to the last unit on all 139
  subnets ([how it is counted](#3-which-alpha-a-payout-is-divided-by)). The waiting part was under 1 % on every
  subnet but one (SN134, 3.2 %).
- **Which miners sell.** `miners_hold`: none. `miners_sell`: all of them, at each drain: the
  miners' alpha held after the withheld share, as one unstake per subnet and drain (one swap with
  the swap fee). There is no split between individual miners.
- **Root-sell timing.** In both scenarios root's dividends, all that the chain gives root's stakers, are sold at each
  drain, through the runtime's own fee-free root-claim sale, as the Python program's root mode does; no hotkey's root
  stake changes. What validators keep of a root payout stays staked (see [What validators keep of a root
  payout](#2-what-validators-keep-of-a-root-payout)). The binary's other scenarios hold it (`none`) or pay it into
  baskets (`root-basket`); the loop runs neither.
- **Shares frozen or moving.** Moving: the exact engine runs the runtime every block, and the fast
  engine recomputes moving prices, emission shares and the root proportion once per step by the
  chain's own code and its closed form.
- **The recycle rule.** The runtime's own: while the moving prices of the subnets that receive
  emissions sum to more than 1, root alpha accrues as pending root dividends; at 1 or less it is
  recycled. The forecast follows it (`ROOT_SELL_RULE`, default `chain-flag`).
- **The basket queue.** The loop's scenarios sell each root dividend at the drain, before it reaches
  a basket. Optional scenario `root-basket` (exact engine only; run the binary's `simulate` with
  `--scenario root-basket`, on a seed that holds the basket items listed in docs/design.md; the
  loop and compose never run it): root dividends are paid by the runtime's own payout code. Each
  validator's take is staked, the rest is queued, and the chain's own per-block flush (one
  validator per block; credits worth under 0.0005 TAO at the fast price stay queued) moves them
  into the validator's basket with no pool trade. The one assumption is the split between
  validators, taken from the start block's record. On an earlier build, in a 7,200-block run from block 9,631,888 it
  paid 2,563 root drains into baskets and the queue went from 5,480 to 3,279 credits; yields moved
  by at most 0.0000045 percentage points against `none` on the same inputs.
- **The activity cutoff** (validators go inactive when nobody sets weights). This program's choice:
  validators keep setting weights, so no validator goes inactive. The seed carries no neuron state
  (no keys, weights or last-update blocks) and nothing in this program writes any. Its yield counts
  the validator share that the runtime drains each epoch.
- **Root-only subnets.** Subtensor recycles the whole validator alpha of a subnet whose
  epoch is root-only (`coinbase/run_coinbase.rs`, `distribute_emission`). The rule: a netuid is
  root-only when, at its last epoch as the seed stores it, `AlphaDividendsPerSubnet(netuid, *)` sums
  to 0 and `RootAlphaDividendsPerSubnet(netuid, *)` sums above 0; its four observed yields are 0, the
  fast engine recycles its validator alpha at each drain (the exact engine does not), and
  `meta.root_only` lists it. At block 9,781,200 that is one subnet, SN3: its validators' part is set so low
  that root takes all of it. The first miss: a root-earned child take is merged into the alpha dividend,
  so a root-only subnet with one reads not root-only and its yield stays too high.
  The second miss: in a root-only epoch whose incentive sum is 0, subtensor also recycles the
  miners' (server) pending alpha; the fast engine keeps it as the
  miners' alpha, so on such a subnet `miners_sell`'s price drop reads too high. A rare false flag:
  the alpha map holds only nominator shares above 0 after the take, so an epoch whose alpha
  dividends all round down to 0 after the take, with a root share, reads root-only although the
  chain does not treat it so; it needs a very small alpha stake.
  The assumption: the last epoch's state holds over the forecast. The rule is read only when the
  seed marks both maps as read in full (its `paged_prefixes`, written by the seeder and the recorder
  after paging each map to a short page). An older seed has no mark. The loop's seeder
  leaves both maps out of the mark at a block of another runtime spec than this build's (a later
  runtime may move or rename a map) or when `AlphaDividendsPerSubnet` holds no key: then
  `meta.root_only.state` is `unknown` and the numbers are as before. A known limit: a node that ends
  a key page early (fewer than 1000 keys before the end of a map) cuts the map with no sign, and the
  map then reads as complete; every paged map shares that rule. The reason text for `unknown` in
  the output (`ROOT_ONLY_UNKNOWN`, `src/terms.rs`) is older than these rules: where it
  says that a map that is missing or cut short is not marked, the rules above hold instead (a page
  the node cuts short reads as the map's end, and the seeder's two rules are further causes of
  `unknown`).

Legacy columns. At its default settings the Python program's price-drop columns and its net yield
use its `root` scenario, and `yield_4wpct` and its estimated yield use `root_miner`. Here the same
quantities, as the shared format defines them, are `sim.miners_hold.<h>.price_drop_pct`,
`sim.miners_hold.w4.net_yield_pct` and `sim.miners_sell.w4.est_yield_pct`, and
`yield_4wpct` is always the last of these: the Python program's two selling settings are not taken
here (see [The forecast](forecast.md#the-forecast)).


### The official page's keys

The official page reads every per-subnet value as a flat key of the row, so each row ends with the
values it looks for, under its names. They repeat numbers the row already holds in `observed` and
`sim`; nothing new is computed for them but the one scaling of `yield_per_year`. A key is written
only when its value is a number (before the first forecast, the forecast keys are absent): the page
shows an absent key as a blank cell.

| Flat key | What it is |
|---|---|
| `moving_price`, `registered_at`, `alpha_protocol` | The same keys of `observed` |
| `yield_per_day` | `observed.yield_per_day`: the validator alpha of one day at the rate of block H, over the alpha staked, in percent |
| `yield_per_week`, `yield_per_4week` | The forecast's alpha yield after one week and after four weeks (`sim.miners_hold.<h>.alpha_yield_pct`): simulated, not the day's rate times 7 or 28 |
| `yield_per_year` | `yield_per_4week` times 365 / 28, as the page scales its own, not compounded: no run goes further than four weeks |
| `price_drop_one_day`, `price_drop_one_week`, `price_drop_four_weeks` | `sim.miners_hold.<h>.price_drop_pct`, in percent, positive when the price falls: root sells, the miners keep their alpha |
| `net_yield_per_4week` | `sim.miners_hold.w4.net_yield_pct` |
| `miner_burn` | `SubtensorModule.MinerBurned` at H, in percent from 0 to 100 |

The page's `est_yield_per_4week` is `yield_4wpct`, which it also reads under that name. The page
works out four more columns itself from keys the row has (low %, eq price, burn % of alpha out,
liq ratio), and the age and immunity marks from `registered_at`.

At the top level the page's bold line gets `emission_per_block` (the block emission),
`chain_buy_per_block` (`SubnetExcessTao` at H summed over the rows) and `tao_injected_per_block`
(`SubnetTaoInEmission` at H summed over the rows), each in TAO, and `dereg_next`.

Not written, because no chain value at H gives them without a rule of our own: `dereg_rank`,
`immune`, `immune_days_left`, `dereg_unfavorable`, `takeover_possible`, `age_days`, `underwater`
and `tao_dereg_excess` on the rows (the page then uses its own rules for age, immunity and the
order of deregistration), the two `..._no_root_sell` columns (the forecast has no scenario without
root selling), and `root_selling_per_block`, `burned_per_block`, `locked_increase_per_block`,
`root_claims_sold_last_block` and `alpha_burned_total` at the top level.

### The v2 file: dtaostats-v2.json

Beside `dtaostats.json` the loop writes `dtaostats-v2.json`, from the same block and the same
forecast, right after it. It holds the new shape, with one number per subnet first:

- Top level, in this order: `schema` (`dtaostats-v2`), `block`, `hash`, `time`, `spec_version`,
  `run_id` (the forecast's), `subnets`: one row `sn<netuid>` per subnet, in ascending netuid (not
  by price), and `omitted` (below; `{}` when none).
- A row: `netuid`; 13 site keys with the values of `dtaostats.json` (its 14 original keys, less
  `yield_4wpct`, which follows); `est_yield_w4_pct`, the 4-week estimated yield of `miners_sell`,
  which is the number to read first; `yield_4wpct`, the site's key, with the same value;
  `price_impact_w4_pct`, the 4-week price drop of `miners_sell` beside it; `s0` (= `miners_hold`)
  and `s1` (= `miners_sell`), each at `d1`, `w1` and `w4` (7,200, 50,400 and 201,600 blocks) with
  `est_yield_pct`, `price_drop_pct` and `alpha_yield_pct`; and `flags`.
- `est_yield_pct` at each horizon is `(100 + y) x (1 - d / 100) - 100`, with `y` the cell's own
  `alpha_yield_pct` and `d` its `price_drop_pct`, so the three numbers of a cell add up; at `w4` it
  equals the 4-week cell of `dtaostats.json`, and the loop refuses to write the file when it does not.
- Every cell has a number, and no key starts with a digit. Where `dtaostats.json` leaves a value out,
  the v2 row holds the value of the rule that covers it and names the rule in `flags`: `no_price` (a start price of 0
  or below: price drop 0), `no_stake_base` (no alpha is staked at the start block or at a payout: that
  cell's alpha yield 0), `not_emitting` (the forecast has no result for the subnet: zeros).
  A subnet that has not started has no row in `dtaostats.json`;
  in the v2 file it gets a row of zeros, its site keys 0 too, flagged `not_emitting`, so the v2 file
  can list more subnets than `dtaostats.json`.
- A subnet whose numbers have no defined value is left out of `subnets` and named in `omitted` with
  one reason word, never guessed: `dissolving` (no price drop with a start price above 0: no pool
  price at that horizon) or `vanished` (the same with no start price: the subnet left the price
  table).
- Any other missing value, a value that is not a finite number, or a key that does not match: the file is not
  written for that block, the previous `dtaostats-v2.json` stays, and one WARN line in the log says
  why. It is not written either, with one INFO line, while no forecast is carried, while the carried
  forecast has not yet reached every horizon (a checkpoint before its first complete result), or
  with `HORIZONS` other than the three defaults. Either line comes again only when its reason
  changes (`DEBUG` in between), and the next file written after it logs one `INFO` line,
  `block B: dtaostats-v2.json written again`.
- It has no stale mark, and the health check does not read it: a kept v2 file shows its age by its
  `block` and `time` only. The binary's own flags (a dead pool, the price floor, no root earner, a
  dissolving subnet, a flag flip, breaches) are not in it: today's cells do not carry them (see
  [Next steps](operations.md#next-steps)).

`dtaostats.json` keeps its shape (less `tao_dereg_excess`), with a key left out only where a reason is
named.

## Why our numbers differ

Compared with the file that dtaostats.io publishes, at the same block, on all 139 started subnets:

- **The plain chain values are the same:** prices, pool reserves, alpha held and burned, the moving
  price, the miner burn.
- **The forecasts differ, because the site counts two things by rules of its own.** Put in one after
  the other, the two rules bring this engine to the site's numbers on 136 of the 139
  subnets; on the other three the site's file still had an older setting (under the table). The program as
  shipped follows the chain.
- **On a third point the site was right and we were wrong** until 22 December 2026: the alpha that a payout
  is divided by (3, below).

The distance to the site's file in points, median / largest over the 139 subnets, block 9,781,490 in both
files (22 December 2026, runtime 602):

| Distance in | As we ship it | 1. With the site's sharing rule | 2. And its one share for validators |
|---|---|---|---|
| Price drop, 1 day | 0.016 / 1.43 (SN136) | 0.0004 / 1.29 (SN133) | 0.0001 / 0.068 (SN118) |
| Price drop, 1 week | 0.12 / 7.22 (SN136) | 0.005 / 4.90 (SN133) | 0.003 / 0.48 (SN118) |
| Price drop, 4 weeks | 0.51 / 28.29 (SN80) | 0.049 / 5.63 (SN133) | 0.048 / 1.88 (SN118) |
| Alpha yield, 4 weeks | 0.002 / 9.18 (SN70) | 0.002 / 9.20 (SN70) | 0.002 / 9.20 (SN70) |
| 4-week estimate | 0.94 / 26.40 (SN80) | 0.042 / 7.32 (SN70) | 0.040 / 7.14 (SN70) |
| Subnets within 1 point on the estimate | 72 | 134 | 136 |

The price drops and the yield are those of `miners_hold`; the estimate is `yield_4wpct`, in which all miners
sell. The open longs pay their interest in our columns. The state we had kept of this block does not hold them, so
we took them from block 9,783,469 and left out those opened after this block. Both rules were read out of the site's
own numbers and tested on all 139 subnets. This program can make the
last column for any block: [The site's rules, side by side](checks.md#the-sites-rules-side-by-side).

**The three subnets that stay outside 1 point** are SN44, SN70 and SN118. Their owners set a new split of the
subnet's alpha in the blocks 9,781,267, 9,781,441 and 9,781,284: `SubnetEmissionWeights`, what the owner, the
validators, the miners and the burn get, and on SN44 and SN118 also `SubnetGammaEmission`, the parts that go to
other subnets. No other subnet changed one of the two between block 9,781,083 and this one.
This engine reads the split at the block itself; the site's file still had the old one. You can see it in the
site's file without a forecast: its `burnpct` of SN70 is 0.41, the old miners' share, and the chain had
0.5285 by then. With nothing but the old values of these two put back on the three, all 139 subnets are within
0.27 points, the median is 0.037.

### 1. How the TAO is shared

This rule weighs most. It sets the TAO a subnet gets in each block:

| What | This backend, by the chain's own code | The site's file (`emission_share`, `tao_emission`) |
|---|---|---|
| The share starts from | the subnet's moving price | the subnet's moving price |
| Cut by the subnet's miner burn | no: the chain stopped doing this with runtime 505 | yes |
| Cut by the part of the pool that was bought recently | yes: the rule came with runtime 509, switched off; the owners of the chain switched it on later, and it is at full strength today | no |
| The bar of the price gate | the 48th largest share, set anew every 360 blocks | the same rule, from the site's own shares |

So the site's file gives 45 subnets less TAO than the chain pays them, all of them with a miner burn, and 91
subnets more. You can check it in a minute: the chain stores what it paid each subnet in the last block in
`SubtensorModule.SubnetTaoInEmission` (TAO put into the pool) and `SubtensorModule.SubnetExcessTao` (TAO it
bought alpha with).

| Subnet | The chain paid, TAO a block (the two stored values at block 9,781,490) | The site's file, TAO a block (the same block) | Miner burn |
|---|---|---|---|
| SN58 | 0.004602 | 0.005588 | 0.02 % |
| SN64 | 0.035452 | 0.037718 | 0 |
| SN4 | 0.031178 | 0.033113 | 0 |
| SN80 | 0.005759 | 0.002043 | 50 % |
| SN74 | 0.002578 | 0 | 100 % |

This file shows the chain's number as `observed.tao_emission` on each row.

The TAO a pool receives holds its price up. SN80 shows it best: with the miners holding, its price after four
weeks is 21.8 % higher here and 6.5 % lower in the site's file. With the site's sharing rule alone, this
engine gives 6.5 % lower too. And the difference shows most in a small pool: SN58's holds 2,572 TAO, and
0.001 TAO a block is 202 TAO in four weeks, 8 % of the pool.

| 4-week estimate at that block, in percent | This backend | The site's file |
|---|---|---|
| SN58 | -30.13 | -18.69 |
| SN64 | 4.27 | 4.64 |
| SN4 | 4.31 | 4.67 |

The command `docker compose run --rm native --block 9781490` gives the three numbers of this backend: they are
`yield_4wpct` of `sn58`, `sn64` and `sn4` in its `dtaostats.json`. That block needs an archive node by now.

### 2. What validators keep of a root payout

The site takes 8.94 % on every subnet. This backend takes each subnet's own part from the chain's books.

The chain pays root through the validators, and they keep a part of each payout as stake: each validator
its own take (0 to 18 %; most have 0, 9 or 18), and before that a child key that validates for another
owner its take, up to 18 %. This keeps the owner's rule of 11 December, assume all root dividends are sold:
what validators keep is no root dividend, and dtaostats.io leaves it unsold too. So root sells every root
dividend here, and the validators' share stays staked, where it earns in the payouts after it.

We take the share subnet by subnet: what root's stakers got of the last payout
(`RootAlphaDividendsPerSubnet`), out of what the chain had set aside for root in that epoch. At block
9,778,824 it was 10.4 % over all 139 subnets, 9.4 % as own take and 1.1 % through child keys: between 8 and
11 % on 119 of them, 6.4 % at the least (SN43) and 25.4 % at the most (SN133).

- It matters on a few subnets: if root sold the validators' share too, the 4-week price drop would be
  larger by 0.10 points in the median and by 7.5 at most (SN133) when the miners hold, by 0.02 and 5.1
  (SN136) when they sell.
- The chain does not store what it had set aside, so we compute it by the chain's own rule. On 90 payouts
  where it is known, the computed amount is right to 0.02 %.
- A subnet's own payout counts once two full tempos have passed since its first emission, because its first
  epoch can be a short one. Until then, and with no such payout on record, a subnet gets the share of all
  the others together.
- When no root payout on record can be used at all, the share is not known, and it is never written as a
  0: `meta.forecast.validators_keep_pct` is left out, and `meta.native_null_reasons.meta` says why under the
  same name. Root then sells its whole payout, and one `WARN` line in the log and the status line say so.
- The share is held for the four weeks. From one payout to the next it moved by 0.17 points in the median
  and by 0.64 at most (139 subnets, blocks 9,778,360 and 9,778,824). That moves a 4-week price drop by 0.05
  points at most.

### 3. Which alpha a payout is divided by

On this point the site was right and we were wrong until 22 December 2026. The yield divides each
payout by the alpha on stake just before it (**The yield**, above). We took all alpha outside the pool, less what
the protocol holds, what was burned and what still waits to be paid out. But alpha outside the pool can be on no
stake: a long position of the chain's lending holds its collateral and the alpha it lifted out of the pool, and
gets no part of a payout. The chain keeps a total of the alpha on stake, `TotalAlphaStaked`. This version divides
by it.

- At block 9,781,083, 24 such positions were open on 21 subnets. They held 59 % of that alpha on SN97, 41 % on
  SN13 and 31 % on SN3.
- On SN97, at block 9,781,490, our version of 22 December gave a 4-week yield of 5.43 %. This version gives 11.88 %,
  and the site's file of the same block has 11.89 %.
- All of the alpha is accounted for. At block 9,781,083 the alpha on stake, the alpha in lending positions and
  the alpha that waits in `PendingBasketDeposits` to be staked add up to the whole, to the last unit, on each of
  the 139 subnets.
- The chain has a measured yield of its own (`coinbase/staker_yield.rs`), and it divides by the same total. It is
  another number: it takes the highest total of the tempo, counts after the validator's take and smooths over
  seven days.

### Root, once the prices have fallen

Root sells every dividend the chain gives its stakers. If all miners sell too, the subnet prices add up to 1
or less after about 9.3 days (from block 9,783,529). From there the chain takes root's alpha back instead of paying it, and
the forecast follows the chain (`ROOT_SELL_RULE`, default `chain-flag`).

### How to read a key

For the 14 original keys at the default settings, this program ports the Python program's
formulas, and `yield_4wpct` comes from this program's own forecast. For the native keys:

| Key | How to read the native value |
|---|---|
| `next` | Balances after the next block's start hook, including any epoch payout. A pending balance can shrink on a block that also accrues new emissions. |
| `sim.<scenario>.<horizon>.alpha_yield_pct` | The validators' alpha per alpha on stake, as the site counts it: at each simulated payout, the alpha paid over the alpha staked just before it, compounded (**The yield**, above). The site's is not simply 28 times its day's rate either: in its file of block 9,778,825 the two differ by more than 0.1 points on 49 of 139 subnets, by up to 9.9. |
| `sim.<scenario>.<horizon>.price_drop_pct` | The fall of the pool's spot price, in percent; a negative drop is a rise. In both scenarios root sells every dividend the chain gives its stakers at each drain, an upper bound on root sales; the validators' share of a root payout stays staked; `miners_sell` adds every miner's sale. Protocol buys and gamma conversions also move the price. |
| `drain_note` | Set on every subnet with Null epoch consensus: there, if no UID holds stake, the drain goes to miners. The note does not check the stake itself. This matters when a drained balance is read as validator yield. |

A worked example, from a 720-block exact forecast run by hand, scenario `none` (nobody sells), from block
9,778,360 (`tests/fixtures/golden601a`), for subnet 17, which pays out twice in it:

- `alpha_yield_pct`: the payout of block 9,778,410 is 128,076,620,833 rao, and just before it
  2,046,823,777,075,274 rao are on stake, the `TotalAlphaStaked` of the start block: 0.0062573 %. In the 360
  blocks to the next payout 360 new alpha are staked. The payout of block 9,778,770 is 128,056,427,643 rao on
  2,047,183,777,075,274 rao: 0.0062552 %. Compounded: 100 x (1.000062573 x 1.000062552 - 1) = 0.0125130 %,
  the value `simulate` writes.
- `price_drop_pct`: the pool's spot price (its TAO and alpha reserves, weighted by the pool's weight,
  close to 0.5) goes from 0.005664539676 to 0.005664902332 TAO per alpha, so 100 x (1 - 0.005664902332 /
  0.005664539676) = -0.0064022 %, the value `simulate` writes.

This checks the arithmetic of the published numbers, not the model behind them. The two forecast
scenarios use the same read-out.
