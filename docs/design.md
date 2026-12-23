# How the native backend calculates a block

The loop reads one finalized block, identified by its hash. Call that block H. The native binary
loads the storage values it needs into memory and runs subtensor's own next-block step. A separate
forecast starts from a finalized block B and advances the same network: one block at a time (the
exact engine), or k blocks per step (the fast engine, the loop's default; see
[Fast and exact](forecast.md#fast-and-exact)). A file
written at H can carry an older forecast, so read its base block (`meta.sim_block`) before comparing
results.

## Why use the runtime and a small set of storage reads?

| Choice | Reason and consequence |
|---|---|
| Link the pinned runtime | Coinbase, epoch scheduling, pool swaps, rounding and fees follow subtensor's own code and production constants. Each release needs a matching binary. |
| Read selected storage at one hash | Reading pools, emission settings, pendings, clocks and prices lets the service start without copying the whole node. It repeats these reads for each block it follows. A recorded block of spec 601 holds about 29,500 keys, keys recorded as absent included; about 15,300 of them are the two maps of the last epoch's dividends. |
| Run blocks in local memory | The forecast carries writes forward to the next simulated block. It uses a store of our own (`src/flat.rs`): keys and values in memory, no trie, so it is fast and gives no state root. The check of whole blocks needs that root and does not use it. `run --store trie` steps the same blocks on Substrate's own store, for a comparison key by key. Chain amounts use integer rao and the runtime's fixed-point prices and shares. |
| Keep the loop outside the runtime | Python handles node access, file publication and process restarts. Rust handles state transitions. After the first complete forecast, the loop keeps publishing new blocks while a forecast runs. |

The starting storage includes subnet totals and clocks. It leaves out the per-neuron hotkeys,
stakes, weights and last-update blocks needed to rebuild who earned a payment. A read of a key the
start did not include gets the storage item's default or absent value; `simulate --unseeded-log
<file>` lists such reads by item. `tools/loop/unread.txt` names them, each group with the reason why it moves no
number, and every upgrade looks for new ones ([Moving to a new runtime](upgrade.md)). This matters most when an
epoch distributes or clears the alpha held for payout, an operation called a drain.

The replay commands are `step`, `dump`, `roundtrip`, `run` and `rawkeys`. To follow the chain and
forecast, the loop needs the binary's `version` and `simulate` commands.

## What "exact" covers

| Point in the block | What the file or comparison means |
|---|---|
| End of H | Each `sn<netuid>.observed` group describes the pool and subnet at H: raw chain values (rao amounts and fixed-point bits as decimal strings) and values derived from them. The emission terms of H+1 are the exception: `tao_emission`, `tao_emission_rao`, `etao`, the four `yield_per_*` keys, `emission_share`, `emission_share_bits`, `gate` and `gate_bits`, which the replay step computes and checks, left out with a reason when it could not check them. |
| H+1 before epoch drains | Coinbase applies the gate, allocates emissions and accrues the pending amounts. This is an intermediate point inside the replay. |
| H+1 after drains | A due epoch can clear or distribute those pendings. A later balance alone cannot tell how much accrued earlier in that block. |
| H+1 after subtensor's block step | The replay's `next` balances include any epoch drain, basket flush, moving-price and root-proportion updates. `meta.native_drained` lists the subnets whose epoch drained at H+1 in the replay; their next `RootProp` depends on epoch inputs the starting state does not hold. |
| End of H+1 | The node now shows the finalized child state. Later initialization hooks, user transactions and idle work may have changed a pool since the replay's comparison point. |

The recorded comparison covers `SubnetTaoInEmission`, `SubnetExcessTao`, `SubnetAlphaInEmission`,
`SubnetAlphaOutEmission`, `SubnetProtocolAlpha` and the network-wide `EmissionGateBar`. The pending
counters are `PendingOwnerCut`, `PendingServerEmission`, `PendingValidatorEmission`,
`PendingRootAlphaDivs` and `PendingGammaEmission`. The moving price and root proportion complete
the 13.

For consecutive blocks the loop processes, the live meter compares the prediction made at H with
the values read at the end of H+1. There is no comparison for the first block processed, after a
gap, or when H+1's parent hash is not H's. A subnet matches when its 12 counters and the global gate
bar agree. The root proportion of a subnet whose epoch ran in H+1 is listed apart and not counted: it
follows the payout per neuron, which the seed does not hold. It also follows what the chain recycles of waiting
root dividends at the start of a block, and the seed does not hold those rows either: such a block, 38 of 4,168 in
our longest row, counts as a mismatch ([How we check it](checks.md#how-we-check-it-against-the-chain)). The
README gives the live result. A
reading of the finalized child cannot recover an intermediate balance overwritten later in that
block, so a later hook or transaction can make a correct prediction show as a mismatch, and the meter
alone cannot tell which part of the block changed a counter.

The six recorded pairs are blocks 9,778,319, 9,778,360 and 9,778,362 at spec 601 and blocks 9,781,144, 9,781,199 and
9,781,200 at spec 602, each with its child. One epoch drained in each of the child blocks 9,778,320, 9,778,361 and
9,781,200, two in 9,778,363 and in 9,781,201, and none in 9,781,145. So the pairs prove the 13 counters on blocks with
and without a payout for a given subnet. The gate's bar moves every 360 blocks; 9,778,320 and 9,781,200 are two of
those, so the pairs cover that too. The replay uses the parent's stored price feed and a fixed stand-in block author
(a synthetic Aura digest for slot H+1 and one stand-in authority), for the recorded pairs as for live blocks; it does
not read the real child's author.

## What the forecast assumes

The native forecast accepts the scenarios `none` (the binary's default), `root-basket`, `root` and `root-miner`;
another scenario name is refused with exit code 2. The loop's forecast runs `root` (filed as `miners_hold`) and
`root-miner` (filed as `miners_sell`). Under `none` nobody sells or claims: miners keep their alpha, and with the
corrections on the root share is held as alpha before it reaches a basket. The chain's own trades still run: protocol
buys, gamma conversion (which pays the pool fee) and queued clean-up work can still change pool prices.

| Selling scenario | Assumption |
|---|---|
| `none` (available) | No discretionary root or miner sales during the horizon. |
| `root-basket` (available, off by default) | No sales either. At each drain of a subnet that has a `RootAlphaDividendsPerSubnet` record at the start block, the runtime's own `distribute_dividends_and_incentives` pays the drain's root alpha: each validator's take is staked and the rest is queued for its basket, which the chain's per-block flush deposits as a stake move to the escrow coldkey, with no pool trade. The one assumption beyond the runtime is the split: the chain derives it from each epoch; the forecast takes it from that record at the start block, in fixed proportions of each amount grossed up by the hotkey's take. A subnet with no record keeps its root alpha held. `meta.basket` gives the escrow alpha of the basket hotkeys and the queued deposits at the latest horizon, and the result files each subnet's cells under the key `root-basket` in place of `none`. The seed must hold the basket items (see below). |
| `root` (run by the loop as `miners_hold`) | At each drain, sell the root alpha that the chain gives root's stakers (the drain's root alpha less what validators keep of it, plus any lot carried from that subnet's earlier drain) into the subnet's pool, as our Python backend's root mode does and as the root claim sells basket alpha: the runtime's own `swap_alpha_for_tao`, fee-free, at the swap's minimum price, in chunks of at most 1000 times the pool's alpha reserve. The TAO moves from the subnet account to the root subnet account, the protocol outflow and `SubnetRootSellTao` are recorded, and the root reserves are credited (`SubnetTAO`, `SubnetAlphaOut` and `TotalStake` of root); no hotkey's root stake changes. A `ReservesTooLow` failure writes the lot off (burned); any other failure rolls the sale back and carries the lot to the next drain. This is an upper bound on claims. While the chain's root sell flag is off, the chain recycles root's alpha instead of paying it, and nothing is sold (`--root-sell chain-flag`, the loop's default; `--root-sell all`, the binary's own default, undoes that recycle and sells it all the same). Higher root reserves can change the next injection cap across the network. `meta.root_sell` gives the lots and the alpha sold, the TAO received (and per block), the lots written off and carried, and the carry errors; the cells are filed under the key `root`, and the loop files them as `miners_hold`. |
| `root-miner` (run by the loop as `miners_sell`) | Root sells as in `root`. Then, at the same drain, the miners' server alpha that is held (the server bucket less the withheld share), with any lot carried from the subnet's earlier drain, is sold into the subnet's pool as `remove_stake` sells it: one swap with the swap fee, at the swap's minimum price, for all miners of the subnet together. The TAO leaves the subnet to a stand-in miner account and is recorded as a TAO outflow; the block author's share of the alpha fee goes to the stand-in block author in the exact engine (sold for TAO); the fast engine starts no block and has no author, so it burns that share, as the chain does when a block has no author. Alpha the price limit leaves unsold, and any lot whose sale fails, is carried to the next drain. `--engine fast` runs `root`, `root-miner` and `none`, not `root-basket`. |

The site's one-day, one-week and four-week price drops and its net four-week yield assume the `root`
scenario at the default settings, as the site describes its model. As the shared format defines
them, they are `sim.miners_hold.<h>.price_drop_pct` at `d1`, `w1` and `w4` (7,200, 50,400 and 201,600
blocks) and `sim.miners_hold.w4.net_yield_pct` = `(100 + y) x (1 - d / 100) - 100`, with `y` that
cell's `alpha_yield_pct` and `d` its price drop; `sim.miners_sell.w4.est_yield_pct` is
the same with `miners_sell`'s two numbers. Selling all that root's stakers are paid at every epoch is an upper
bound on claims. The site's four-week alpha yield is not simply 28 times its day's rate, and neither is
ours: it follows the stake as it grows (below). The original
key `yield_4wpct` (the site's estimated four-week return) is filled from the forecast by one
rule: `est_yield_pct` of `miners_sell` (the Python program's default pick); its two selling settings
are not taken. `meta.model_pending` names it while some row lacks it. In `dtaostats-v2.json` the
same number is `est_yield_w4_pct`.

In the selling scenarios (`root` and `root-miner`), a failed sale rolls back and the unsold lot
carries to the next drain, except that root's lot is written off (burned) on a `ReservesTooLow`
failure.

**Prices and fees.** The forecast resubmits the starting TAO/USD feed value after each block step.
That keeps the feed fresh while the accepted price follows the runtime's gradual adjustment. A run
with a frozen feed keeps the starting record and timestamp; once it expires, gamma conversion can
fail. The file records the policy in `meta.oracle`. The loop has no setting to select a frozen
feed. With the feed maintained, a run refuses to start when the starting feed is missing or already
stale; a valid feed alone does not guarantee that a conversion succeeds. In the exact engine a fixed stand-in block
author receives fees when a fee transfer succeeds. The fast engine starts no block and has no
author, so the author's share of the miner sale's alpha fee is burned there.

**Parameters and calls.** The run holds the runtime, the chain's own settings and each subnet's
settings as they are at B: the price gate and its rank, the ranking by flow, the discount for recent
buying, the pool tax, and each subnet's emission split, tempo and burn-or-recycle policy. The settings
that weigh most are named in the file (`meta.forecast.chain_settings`). No lending position opens,
closes or ends; the open longs pay their interest ([how](forecast.md#the-forecast)). No user stakes, unstakes,
swaps, claims, registrations, weight submissions or gamma deposits arrive. No governance, sudo or
owner call is made, no new Drand pulse arrives, the oracle changes only as the chosen feed policy
says, and the runtime is not upgraded inside the horizon. Work that the chain's own code starts by
itself still runs as chain code, including any migration already in progress in storage.

**Work already in storage.** Each simulated block runs subtensor's start and idle hooks. Existing
epoch deferrals, queued dissolutions or registrations, and matured weight commits can run against
the state available. Idle work has the block weight left after initialization. The simulator leaves
out scheduled calls and encrypted transactions waiting for dispatch. A queue that is not empty at
the starting block limits what can be claimed about end-of-block fields. The model also leaves out
individual payee splits and new validator activity. Because the seed holds no neuron state, the
forecast does not model validators going inactive at the activity cutoff
(see the activity cutoff under [What is in the file](files.md#what-is-in-the-file)).

## What happens at a simulated epoch

In the exact engine the runtime chooses the due subnets, including deferrals and priority for null
consensus. The fast engine drains each subnet once per step, at the last of its epoch blocks in the
step, by its tempo alone: no per-block cap, no deferral and no consensus priority. With
incomplete neuron state an epoch can see no earners, recycle the entire root allocation or reset
the miner-withholding ratio. The forecast makes the following adjustments to subnet totals. A
one-block verification replay runs without these adjustments.

| Amount | Forecast treatment |
|---|---|
| Miner incentives | Set aside accrued server alpha. At the drain, apply `MinerBurned` as it stood before this drain (its opening value until the first drain) to the server amount, round down, and recycle or burn it according to `RecycleOrBurn`. The remainder is held alpha. Then write `MinerBurned` as the chain's drain does: the withheld share over the server amount, rounded down. |
| Root dividends | Set aside the root pending every block. While the chain's root sell flag is off there is none: the chain has recycled it, and that stays (see `--root-sell` above). At each drain, the root amount that the epoch took goes to the root bucket and the chain's recycle of it (an epoch with no neuron state finds no root earner) is undone; the bucket is held alpha. In the selling scenarios the part of it that validators keep stays outstanding as their stake and the rest is sold: the part is that of the subnet's last payout before the start block, the sum of `RootAlphaDividendsPerSubnet` against what the chain had set aside for root in that epoch (`root_parts` in `src/sim.rs`). So every positive root drain is held (under `root-basket`, a subnet with a record at the start block has it paid as described above). The forecast has no rule for a subnet that really has no eligible root earner, which the chain would recycle; the match of a recycle to a drain rests on equal amounts, not on its cause. Both are assumptions, and the no-earner rule is future work. |
| Validator dividends | Subtensor 601 recycles drained validator alpha that has no recipient. With no neuron state that would be all of it, so the forecast undoes that recycle exactly, and the alpha stays outstanding, as it does on the chain with real validators. The yield counts aggregate validator alpha drained after root's share. The amount an individual validator receives depends on the epoch's payouts. |
| Owner cut and gamma | The owner cut stays outstanding. The runtime attempts gamma conversion using the seeded arrears, limits, fees and feed. A failed conversion can leave alpha for a later epoch. |

`alpha_yield_pct` is the validators' alpha per alpha on stake, as the site counts it: at each drain, the
validator alpha it pays over the alpha on stake just before it, compounded over the horizon. At the start
block that is `TotalAlphaStaked`, the chain's own total over all hotkeys. During the forecast it is that total
and what the forecast adds to the alpha outside the pool (`SubnetAlphaOut` less protocol holdings, burned
alpha, the pending emissions, unconverted gamma owed by the subnet and the collateral of open longs, which falls
as they pay their interest). The alpha of open long positions is
outside the pool and on no stake: it gets no payout, on the chain as in the forecast. For `price_drop_pct`, the
percentage fall in pool spot price is `100 x (1 - final / opening)`; a fall is positive. For
example, `sn<netuid>.sim.miners_hold.d1.price_drop_pct` is the drop at 7,200 blocks. The horizon keys are
`d1`, `w1` and `w4` for 7,200, 50,400 and 201,600 blocks, and `b<blocks>` for any other horizon.

Under null consensus with no staked UID, a validator drain goes to miners. With zero total
dividends it can pay no one. With zero total incentive, validators can also receive the server
share. Counting drained validator alpha alone misses these payee-level effects. The basket recycle
check can also reject a correct block if the starting state contains basket entries. The loop's seed does
not read the basket queue, so a forecast starts with it empty. A seed that also reads the queue, the
basket and deferred maps, and the basket hotkeys' stake and share epochs by key (as `root-basket`
needs) lets the chain's own flush deposit the queued credits under `none` too, which moves the root
proportion, the drains and the yields slightly. The flush can also recycle a queued credit (one
whose hotkey is not on root and has no deferred rate). In the 7,200-block `none` run with the queue
seeded (an earlier build), `AlphaRecycled` ended 7.58 alpha higher on 16 subnets than without it; that total also
carries the knock-on changes in the drains, so it is not a count of recycled credits alone.
`DeferredBasketConversions` is not read: only claims, dissolution and hotkey swaps read it.

Under `root-basket` there is a one-block lag: the chain enqueues a root dividend inside the coinbase
and flushes in the same block (`block_step.rs`), but the harness pays the drain after the
block's hook, so each credit's first flush chance comes one block later. The extra
`distribute_dividends_and_incentives` call also writes `MinerBurned`, which the harness writes again
right after, and clears `AlphaDividendsPerSubnet[netuid]` (`run_coinbase.rs`); this
is harmless on seeds without neuron state.

In a 720-block run from recorded state with the feed maintained (an earlier build), the runtime processed 263 epochs,
with 257 nonzero server drains and 257 nonzero root drains, and gamma converted 19 times.

## Publication, checkpoints and restarts

The loop catches up missed finalized blocks one by one, reading each at its own hash. If the gap
exceeds `CATCHUP_MAX_BLOCKS`, it reports the gap and resumes at the head. It writes each JSON file
in full before renaming it into place.

**The forecast of the block itself.** The file of a block waits up to 18 s for the forecast that starts from
it, so everything in the file is of one block. `dtaostats.json` and `dtaostats.csv` get the chain's numbers of
the new block at once, beside the last forecast, and are written again when the new forecast is there. The
chain makes a block every 12 s. When forecasts take a little longer, on one core or on a busy machine, the loop
falls behind and makes it up with a block that does not wait: its file carries the forecast before. When one
takes more than 18 s, as with the exact engine, it runs beside the blocks: no file waits, and each carries the
newest complete forecast with its age. The first file of a cold start waits for the fast engine as long as it
takes, so it carries every forecast cell.

At most one forecast run goes at a time, from the block where it starts. One run serves all
configured horizons. As it passes each horizon it saves a checkpoint, and it saves none once a
check has failed. Its end checks (drains against epochs, bucket conservation) come after the last checkpoint;
a run that fails them leaves no final result.

- The fast forecast writes no checkpoint: it is published only complete. The rest of this list applies
  to the exact engine (`FORECAST_STEP=1`) and to a `simulate` command given in `SIM_CMD`.
- At a cold start, with no complete result held, rows have no `sim` until the first checkpoint.
  Each horizon is then published from the running forecast's checkpoint in the next block file
  after it is reached (files already written are not changed); a horizon not reached yet has no values,
  only the reason "not reached yet".
- Once a complete result is held, it stays published until the next complete result replaces it.
  The checkpoints of later runs are not read, so a horizon never goes blank.
- When a run whose checkpoints were published fails, what was published before it is put back; at
  a cold start that means no values in any cell, only a reason naming the failed end checks.

Only a complete result is saved (`sim/latest.json` under `OUT_DIR`). A restart publishes it again if
it was made by the same build of the engine at the same `FORECAST_STEP` and `ROOT_SELL_RULE` and is at
most 7,200 blocks old. So after an update no file mixes a forecast made by the old rules with rows made by
the new ones. `meta.sim_block` is the
starting block of the published forecast and `meta.sim_age_blocks` is the file's block minus that
starting block. Rows stop showing a forecast more than 21,600 blocks old.

`SIM_MAX_SECONDS` bounds one forecast run: a run found still going after it is stopped and counts
as failed. After a failed run, the loop waits 60 s before starting
the next one. Further failures double the wait up to 1 h. A finished run resets the wait.

## When the latest file is stale

The loop sets `meta.stale` on the last good file in three cases. Its health check fails and the
process stays alive. `meta.stale_reason` gives the cause and `meta.stale_fix` the fix.

| Cause | What happens next |
|---|---|
| The node refuses access (HTTP 403 or 429). | The loop stops sending node requests. Restore access and restart the service to resume. |
| The binary's `version` answer is missing or broken. | No block is read. The loop asks the binary again at every poll and logs one recovery line when it gets a usable answer. |
| The node gives no usable answer after a block was read. | The loop asks again, at growing intervals of at most 60 s. When the node is back, the missed blocks are read in order and the files are current again. |

A runtime spec change on the chain is not a stale case: the loop keeps writing files, each flagged
with `meta.native_spec_mismatch`, and logs one ERROR line naming the fix: `tools/upgrade.sh` with the new
number, or nothing when this build is the newer one (see
[Logs, and when something goes wrong](operations.md#logs-and-when-something-goes-wrong)).

**The block of the change.** When the chain changes its code in block H, the node names the new spec for H,
but the state of H still names the one before: the new code writes its own at the start of H+1, and makes
its one-time changes to stored values there too. The loop writes H like any other block, and its file
carries `meta.version_change` with both numbers. The one-time changes are not in the replay, so the check of
H+1 can differ for that reason, and its `native_meter` says so in a `note`. In block 9,781,144, where the
chain went from 601 to 602, there was nothing of that kind: all 139 subnets of the next block are right.
That block is one of the recorded pairs. An earlier version of this program left such a block out.

`dtaostats-v2.json` carries no stale mark: a kept v2 file shows its age by its `block` and `time`.

For the release procedure, see [Moving to a new runtime](upgrade.md).
