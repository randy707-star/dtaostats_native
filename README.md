# dtaostats native backend

dtaostats publishes statistics for the Bittensor subnets. This backend computes them from your own
subtensor node. A Python loop follows the node's finalized blocks and writes one JSON file per
block, with a CSV beside it: one row for every started subnet. A Rust binary that links subtensor's
own runtime (spec 601) replays the next block and forecasts 1 day, 1 week and 4 weeks ahead under
two selling scenarios. Each row keeps the Python program's keys, in its order, and ends with the flat
keys that the official page reads (see [The official page's keys](#the-official-pages-keys)).

## Start here

| | |
|---|---|
| Node | `ws://host.docker.internal:9944`: your subtensor node's RPC port on the Docker host. The container has its own network; `extra_hosts` in `docker-compose.yml` maps `host.docker.internal` to the host's gateway. The node must listen where the container reaches it, not on 127.0.0.1 only: for a subtensor node, `--rpc-external`, with port 9944 closed to the outside by your firewall. `0:9944` works: the tool tries it, then your server through `host.docker.internal`. Use your own node: it is the default. The main network's public entrypoint or archive host cannot keep up with the chain: the loop waits 2 s between posts to it, a block takes 12 or 13 posts, and it refuses after a number of reads. See **Keeping up** under [For the owners](#for-the-owners-refresh-node-use-install-logs). |
| Port | 9944, in one place: the `NODE_URL` line of `docker-compose.yml` (that line also takes `NODE_URL` from your shell or from an `.env` file beside it, when set). It takes `host:port` or an http, https, ws or wss address. The service publishes no port. |
| Build downloads | A first build downloads the two base images from Docker Hub (registry-1.docker.io, production.cloudfront.docker.com and auth.docker.io): `rust` (1,538 MB) and `python:3.12-slim` (120 MB), each pinned by its digest in the `Dockerfile`. The build then downloads the git dependencies from github.com (named in `Cargo.lock`) and the crates from index.crates.io and static.crates.io, cargo's default registry. |
| Needs | A Linux host with Docker 20.10 or later (for `host-gateway`) and Compose v2. Keep about 8 GB of memory free for the build. The running service is limited to 2 GiB and used up to 146 MB in our runs. |
| Run | `docker compose up -d --build`. Use `--build` every time, also after a `git pull`: a plain `docker compose up -d` keeps the image it built before, with the old binary and the old loop. |
| One block | `docker compose run --rm native --block <N>` reads block N, makes the forecast from it, writes the files into `./data/block-<N>`, prints one line with the path and ends: 12.3 s in our run. A running service keeps its own files. See [One block](#one-block). |
| Files | In `./data` beside `docker-compose.yml`, mounted at `/data`: `dtaostats-v2.json` (the new shape: per subnet the 4-week estimated yield `est_yield_w4_pct` and its price impact, no null; see [The v2 file](#the-v2-file-dtaostats-v2json)), `dtaostats.json`, `dtaostats.csv` and `blocks/`. The service runs as uid 1000, gid 1000: run `sudo chown -R 1000:1000 ./data` once after the clone. |
| After the build | The loop sends requests only to `NODE_URL`. The binary has no network code. At start the node must answer within 60 s and serve the first block, else one `ERROR STOP` line names the fix and the service exits (code 2). Later, a lost node gives one `WARN NODE_UNREACHABLE` line, retries with a backoff of at most 60 s, and one `INFO NODE_BACK` line when blocks come again. |
| Forecast | The fast engine, both scenarios, with small steps near the start: 60 blocks for the first day, 240 up to day 12, then 1,800 (`FORECAST_STEP`). One forecast takes 11 s on 2 cores and 21 s on one core, beside the block reads, so the forecast in a block's file is 1 or 2 blocks old. Steps of 60 for the whole run, `FORECAST_STEP=60`, come closer to the exact engine and take four times as long: see [Fast and exact](#fast-and-exact). The first file waits for the first complete forecast. |
| Verify | `FORECAST_STEP=1 docker compose up -d` runs the exact engine instead: every block through the runtime's whole block hook. `SKIP_WASM_BUILD=1 cargo test --release --locked --test simulate_fast` checks the fast engine at step 1 against the exact engine over 720 blocks, for both scenarios: price drop within 0.05 percentage points, alpha yield within 0.001 % relative. This pins a tolerance, not bytes. |

Measured on this version, on a rented server with 8 cores at 2 GHz. The timings use a stand-in node on the
same machine that serves a recorded block of the main network, one block every 12 s.

| Measured | Result |
|---|---|
| Next block, live | 119 of 119 steps over 120 finalized blocks in a row (9,778,640 to 9,778,759, 22 December 2026): all 13 counters bit-equal on all 139 subnets, 91 epoch payouts among them |
| Next block, in the running service | 9 of 9 comparisons on ten live blocks (9,778,815 to 9,778,824): `meter=139/139` each time |
| Next block, recorded | 3 of 3 recorded pairs of blocks: all 13 counters bit-equal on all 139 subnets, 4 epoch payouts among them |
| Fast engine against the exact engine | The largest gap on any of the 139 subnets, block 9,778,360: price drop 0.006 percentage points at 1 day, 0.021 at 1 week, 0.088 at 4 weeks (tables under [Fast and exact](#fast-and-exact)) |
| One forecast on 2 cores, side by side | 11.0 s |
| One forecast on one core, one after the other | 21.3 s |
| Exact engine, one scenario to 4 weeks | 1 h 48 min on one core |
| Start to the first complete file, image already built | 12.5 s after `docker compose up -d` on 2 cores, 22.8 s on one core: almost all of it is the first forecast |
| Node use | 12 HTTP posts for a block, one more when a forecast starts; 10.5 MB a block |
| Cold build, base images already pulled | 11 minutes with 4 compile jobs, the download of the crates included |
| Tests | 425 Python and shell tests with the network cut, 79 Rust tests, all pass |

Not in this version:

- A backtest of the forecast over several days against what the chain did.
- Outside buying and selling, and lending: see **What is held fixed** under [The forecast](#the-forecast).
- The part of root's dividends that the validators keep: see [Why our numbers differ](#why-our-numbers-differ).
- A bundled node: the loop reads a full or archive node that you run or can reach.

## What you see, and when

| When | What appears |
|---|---|
| At start | The loop reads the newest finalized block, then runs the first forecast from it before it writes any file, so the first file is complete: every row carries both scenarios at every horizon. The log says `block <H>: computing the forecast before the file (FORECAST_STEP=<k>)`, then `block <H>: the forecast finished in <s> s`. Measured: 12.5 s from `docker compose up -d` to the first `data/dtaostats.json` on 2 cores, 22.8 s on one core. If that run fails or passes `SIM_MAX_SECONDS`, the file is written without `sim` (`meta.model_pending` lists `sim`), with one `WARN` line, and the next block that starts a forecast waits for it the same way. |
| Every finalized block the loop reads (the chain makes one about every 12 s; whether the loop keeps up depends on the node: see **Keeping up** under [For the owners](#for-the-owners-refresh-node-use-install-logs)) | A new `blocks/dtaostats-<block>.json`, `dtaostats.json` and `dtaostats.csv`, then `dtaostats-v2.json` once a forecast is carried. Everything that describes the current state (the 14 original keys, `observed`, `next`, the top-level keys, `meta`) is new in each file. |
| After the first complete forecast | A new forecast starts from the block being read when the previous one ends, or from the next block if that block has already passed its start decision; it runs from that block's state, in the background. Block files never wait for it again, only for the one gamma add-on read of a block that starts one. Rows keep the last complete forecast until the next one is complete; `meta.sim_age_blocks` says how old it is. |
| After a restart | The saved complete forecast is published at once if it was made at the same `FORECAST_STEP` and `ROOT_SELL_RULE` and is at most 7,200 blocks old, and the first file does not wait. A saved forecast of another step or rule (for example a fast one when you start the verify mode, `FORECAST_STEP=1`, on the same volume), or one that names no rule (saved before this update), is not carried: the first file waits for a new forecast, with one `INFO` line. |
| With `FORECAST_STEP=1` | The same, with the exact engine. The first file waits for both exact scenarios to 4 weeks, side by side on 2 or more usable cores, else one after the other (`FORECAST_PARALLEL`; one scenario takes 1 h 48 min on one core). On a new volume the health check fails until that file is written. On a volume with files from an earlier run, the old `dtaostats.json` and `dtaostats.csv` stay the latest files until then, unmarked, and the health check passes until the old `dtaostats.json` is 300 s old. If both together need more than 6 h on your machine, raise `SIM_MAX_SECONDS`. |

## The forecast

With `SIM_CMD` empty (the default) the loop's forecast is `tools/loop/forecast.py`. It runs the
binary's `simulate` twice, from the same block and the same seed: side by side when the container
has 2 or more usable cores, else one after the other (`FORECAST_PARALLEL`, under **Side by side** below):

| In the file | `simulate` scenario | Sales at each epoch drain |
|---|---|---|
| `sim.miners_hold` | `--scenario root` | Root sells every dividend the chain pays it into the subnet's pool, fee-free, as the root claim sells. Validators and miners keep their alpha. |
| `sim.miners_sell` | `--scenario root-miner` | Root sells as above. Then the miners' held alpha is sold as `remove_stake` sells it: one swap with the swap fee, per subnet and drain. Validators keep their alpha. |

In both scenarios the validators keep setting weights: no validator goes inactive (see the activity cutoff
under [What is in the file](#what-is-in-the-file)).

**The sale model.** Root's lot is sold fee-free, in chunks, at the drain that credits it (rule 13 under
[Default projection](#default-projection)). In `miners_sell` the miners' lot follows as one swap with
the swap fee per subnet and drain, after the withheld share is recycled or burned (rule 11). In the
4-week runs from block 9,778,360 every lot was sold: none was carried to a later drain.

**When the chain stops paying root.** The chain pays root only while the moving prices of the subnets
that receive emissions add up to more than 1. At 1 or less it takes root's alpha back, and nobody can
sell it. In `miners_hold` the sum stays above 1 for the whole four weeks. In `miners_sell` the prices
fall, and in the run from block 9,778,360 the sum reaches 1 after about 9 days: from there root is paid
nothing and sells nothing. `ROOT_SELL_RULE` (below) follows the chain in this by default.

**What is held fixed.** Held fixed in every forecast: no outside buying or selling, no lending
position opens, closes or expires, and every chain setting stays as it is at the start block. The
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
- **Side by side.** `FORECAST_PARALLEL` (default `auto`) decides how the two runs share the
  machine. `auto` runs them side by side when the container has 2 or more usable cores (the CPUs it
  may run on, capped by its CPU quota: `docker run --cpus` and `--cpuset-cpus` both count), and one
  after the other on 1. The quota is read at the cgroup root the process sees, which inside a
  container is the container's own; outside a container, a CPU quota on a service (`CPUQuota`) is
  not seen and only the CPUs it may run on count, so set `on` or `off` there. `on` is always side
  by side, `off` always one after the other. The start line prints the setting
  (`forecast_parallel=`), and the first finished forecast logs one INFO line saying how it ran and
  the usable cores it counted, and again whenever a later one runs another way. If one run
  fails, the other is stopped at once and the forecast fails, naming the run that failed; if the
  forecast itself is stopped, it stops both runs first. The merged result
  that `forecast.py` hands to the loop also records `parallel` (true or false), `cores` (the usable
  cores counted), each run's own `seconds` and the update's `wall_seconds`; side by side or not,
  the published `meta.forecast` has the same keys (its `seconds` is the whole update).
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
  `horizons`. Three optional keys follow: `root_sell_rule` (`all` or `chain-flag`: the
  `ROOT_SELL_RULE` both scenarios sold by), `chain_settings` (the settings above, as they were at
  `base_block`) and `step_plan` (`FORECAST_STEP`, when it has finer steps near the start).
- **Yield after the price change.** The last horizon of each scenario adds one key:
  `net_yield_pct` in `miners_hold`, `est_yield_pct` in `miners_sell`, each
  `(100 + observed.yield_per_4week) x (1 - price_drop_pct / 100) - 100`. The observed 4-week yield
  is the row's own, at this file's block; the price drop is the scenario's.
- **`yield_4wpct`.** Filled from the 4-week (201,600-block) cell by one rule:
  `sim.miners_sell.w4.est_yield_pct` (root sells in both scenarios, the miners in
  `miners_sell`). It is left out when the row has no such value: no forecast carried, 201600 not the
  last horizon, or no observed 4-week yield. `meta.model_pending` lists `yield_4wpct` while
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
  ends at every horizon. Per step:
  1. The per-block terms, once, by the chain's own functions: the block emission, its split across
     subnets (each subnet's moving price, cut by the discount for recent buying, then by the price
     gate) and each subnet's TAO in, alpha in, alpha out and excess TAO.
     Each is scaled by the blocks it covers. The terms are read at the first block of the step that
     lies on the emission gate bar's grid (a multiple of 360), or at the step's first block when it
     holds none, so the shares refresh the gate bar as the chain does. `meta.fast.gate_bar_reads`
     counts those steps (`meta.fast` is in the file `simulate` writes, not in `dtaostats.json`).
  2. Per subnet, the accrual of those blocks: the chain's own injection and chain buy, then the
     alpha-out split into burn, recycle, owner, validator, miner, root and gamma.
  3. The epoch, once per step per subnet: a subnet whose epoch blocks fall in the step
     is drained once, at the last of them, on all that is pending up to it. The drain is the exact
     engine's drain, with its corrections and sales.
  4. The moving prices in closed form for the step's blocks, at the step-start spot price; then the
     root proportion and the oracle feed, once.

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
subnets of that block are within 0.017 percentage points of price drop at 1 day and 1 week and within 0.09
at 4 weeks, and within 0.35 % relative of alpha yield.

**The step-1 pin.** `tests/simulate_fast.rs` runs both scenarios from recorded block 9,778,360
for 720 blocks with both engines, the fast one at step 1, and requires every cell at 360 and 720
blocks to agree within 0.05 percentage points of price drop and 0.001 % relative alpha yield. This
is a tolerance, not a byte match.

**The default steps.** `60:7200,240:86400,1800`: steps of 60 blocks for the first day, of 240 up to
day 12, then of 1,800. A long step goes wrong in two places. When a price has just moved, the chain's
moving price is far behind it, and the emissions follow the moving price: so the first day has the
shortest steps. And when all miners sell, the chain stops paying root on one day of the run (day 9 today):
a long step puts that day wrong, and with it the 4-week price of a few small subnets, by up to 0.77 points
at `1800`. So the steps stay short up to day 12. After that a long step costs little. The default is the
most exact choice we found that finishes within one block time on 2 cores. The table gives the cost of each
choice and its distance from the
exact engine, over all 139 subnets, from block 9,778,360 in `miners_sell`. Price is the gap in
percentage points of `price_drop_pct`, yield the relative gap of `alpha_yield_pct`; each cell is the
median and the largest.

| `FORECAST_STEP` | Time, one scenario, one core | 1 day: price | 1 week: price | 4 weeks: price | 1 day: yield, % | 1 week: yield, % | 4 weeks: yield, % |
|---|---|---|---|---|---|---|---|
| `1800` | 3.2 s | 0.0003 / 0.071 | 0.0044 / 0.245 | 0.022 / 0.770 | 0.0005 / 3.59 | 0.0005 / 2.22 | 0.0006 / 0.684 |
| `360` | 14.8 s | 0.0001 / 0.0056 | 0.0008 / 0.034 | 0.0041 / 0.197 | 0.0001 / 0.941 | 0.0001 / 0.475 | 0.0001 / 0.129 |
| `60:7200,240:86400,1800` (default) | 11.0 s | 0.0001 / 0.0064 | 0.0006 / 0.021 | 0.0036 / 0.088 | 0.0000 / 0.169 | 0.0001 / 0.323 | 0.0004 / 0.168 |
| `60` | 45.6 s | 0.0001 / 0.0064 | 0.0007 / 0.011 | 0.0006 / 0.025 | 0.0000 / 0.169 | 0.0000 / 0.095 | 0.0000 / 0.015 |
| `20` | 118.3 s | 0.0001 / 0.0070 | 0.0008 / 0.0095 | - | 0.0000 / 0.050 | 0.0000 / 0.028 | - |

The two 4-week columns, and the last line of the table further below, are measured against steps of 20 blocks,
which are within 0.01 percentage points of the exact engine at 1 day and at 1 week.

A crash shows it best. Block 9,632,036 was recorded 148 blocks after subnet 35 had lost 71 % of its
price (at runtime 497; the 601 runtime runs it here). The price drop of that subnet in `miners_hold`,
in percent; a negative drop is a rise:

| Subnet 35 after the crash | Exact engine | `1800` | `360` | `60` | The default steps |
|---|---|---|---|---|---|
| 1 day later | -3.39 | -7.18 | -4.29 | -3.52 | -3.52 |
| 1 week later | 43.00 | 40.48 | 42.49 | 42.92 | 42.85 |

On every other subnet of that block the default steps are within 0.045 percentage points of the
exact engine over the week.

The default steps against the exact engine, both scenarios, block 9,778,360, 139 subnets (max is the
largest gap; the 4-week yield is `net_yield_pct` for `miners_hold` and `est_yield_pct` for `miners_sell`):

| Scenario | Horizon | Price drop, percentage points: median / max (subnet) | Alpha yield, % relative: median / max (subnet) | 4-week yield, percentage points: median / max (subnet) |
|---|---|---|---|---|
| `miners_hold` | 1 day | 0.0000 / 0.0008 (SN141) | 0.0000 / 0.171 (SN66) |  |
| `miners_hold` | 1 week | 0.0001 / 0.0095 (SN136) | 0.0001 / 0.345 (SN3) |  |
| `miners_hold` | 4 weeks | 0.0009 / 0.088 (SN110) | 0.0003 / 0.244 (SN3) | 0.0009 / 0.090 (SN110) |
| `miners_sell` | 1 day | 0.0001 / 0.0064 (SN141) | 0.0000 / 0.169 (SN66) |  |
| `miners_sell` | 1 week | 0.0006 / 0.021 (SN130) | 0.0001 / 0.323 (SN3) |  |
| `miners_sell` | 4 weeks | 0.0036 / 0.088 (SN116) | 0.0004 / 0.168 (SN3) | 0.0038 / 0.091 (SN116) |

From one block to the next the numbers hold still: from blocks 9,778,360 and 9,778,362 the price drops of
`miners_sell` differ by at most 0.015 percentage points at 1 day, 0.032 at 1 week and 0.019 at 4 weeks, on one
subnet, and by less than 0.007 on every other one.

The steps keep to the gate's grid: the chain moves the price gate's bar every 360 blocks, and a step
that holds such a block reads its terms there.

## For the owners: refresh, node use, install, logs

**Update frequency.** The current-state fields refresh with every finalized block the loop reads
(in order; it can fall behind the chain: see **Keeping up** below). The forecast
refreshes when a run ends; the next run starts from the block being read then, or from the next block if
that block has already passed its start decision. One run takes both
scenarios to the largest horizon: 11 s on 2 cores, side by side, and 21 s on one core, one after
the other. So the forecast in a block's file is 1 or 2 blocks old on 2 cores and 2 or 3 on one
(`sim_age` in the block's log line). With `FORECAST_STEP=1` a run takes over an hour.

**A faster or slower refresh.** `FORECAST_STEP` trades time for accuracy: larger steps are faster
and further from the exact engine (see the table above). `HORIZONS` (default `7200,50400,201600`, in
blocks) sets the horizons; a run goes to the largest one, so leaving out a smaller one saves no
time. For more exact numbers set `FORECAST_STEP=60`, which takes four times as long;
for the fastest refresh `FORECAST_STEP=1800`: 6.7 s for both scenarios on one core. `yield_4wpct`,
`net_yield_pct` and `est_yield_pct` need 201600 as the last horizon. `SIM_CMD=off` turns the forecast
off.

**Node use.** Only the loop talks to the node; the binary has no network code. Per new block at
the head, with the default batching, the loop sends HTTP posts for the finalized head, the block
information (which also carries the first key pages of the paged maps), the next key pages (one
post a round, for every map whose last page was full, so the longest map sets the count) and
the storage values, all read at that one block hash. On a block of 22 December 2026 (139 subnets) that
is 12 posts and 10.5 MB (the loop's `calls=` and `MB=` lines): the head, the block information, 8 rounds
of key pages and 2 posts of storage values. Most of it is the two maps of the last
epoch's dividends (8,774 and 6,538 keys), which tell whether a subnet's epoch paid only root. A block that
starts a forecast adds one post with one request when it has gamma targets (the gamma add-on). A
poll that finds no new block is one post.
There is no node lock in the code: one loop process sends one post at a time, spaced by
`REQUEST_SPACING`, at most `MAX_CALLS_PER_BLOCK` per block and `MAX_CALLS` per run, and nothing
stops a second loop from reading the same node.

**Keeping up.** The chain makes a block about every 12 s, and the loop reads every finalized block in
order. It keeps up only while reading one block (`read_s` in the log) stays under the block time less
the loop's other work on that block (`compute_s`, median 0.6 s in our runs; the forecast runs beside it):
about 11 s. The read time depends on the node:

- Your own node (the default, no wait between posts): the node's time to answer the block's 12 posts
  (10.5 MB), plus the loop's own share, 0.2 s against a stand-in node that answers from memory. We
  have not measured your node.
- The main network's public entrypoint or archive host: it cannot keep up. The loop waits 2 s
  between posts to it, so a block takes at least 24 s, twice the block time. It also limits what one
  address may read: on 22 December 2026 the archive host answered 203 posts in nine minutes, 16 blocks,
  and then refused with HTTP 429. It is good for a look at one block, not for a service.

When the loop is slower than the chain, it reads each missed block in order, each at its own hash,
up to `CATCHUP_MAX_BLOCKS` (100) behind; at 24 s a block it falls one more block behind for every
block it reads. Further behind, it jumps to the head with one `WARN`, and the blocks it skipped are
never read. So the newest file can be up to about 20 minutes (100 blocks) old.

On your own node, the loop's own lines show whether it keeps up. Each block's `INFO` line gives `s=`,
the block's whole time, which must stay under 12; for example:
`block=9778816 rows=139 calls=13 MB=10.493 s=0.695 read_s=0.141 compute_s=0.555 sim_age=1 meter=139/139 flags=lending_active,sim_started`.
A block read in catch-up has `catch_up` in `flags=`, after one `INFO` line `catching up: blocks <first>
to <last> (<n> blocks) before the head`. A jump is one `WARN` line `gap: blocks <first> to <last> were
not read (<n> blocks, more than CATCHUP_MAX_BLOCKS=100 behind); jumping to block <H>`, and that block's
`flags=` has `gap`. When `<n>` is 1, the text reads `1 block`.

**Install.** `docker compose up -d --build` builds one image from the `Dockerfile`, in two stages from two
base images pinned by digest: `rust` (`rust@sha256:948f9b08a66e...`, the build) and
`python:3.12-slim` (`python:3.12-slim@sha256:5e2bdb1b0d54...`, the image that runs). Compose gives
the image no registry name, so it never pulls it, and a plain `docker compose up -d` reuses the
image it built before: after a `git pull`, add `--build`. `Cargo.toml` pins subtensor's commit
(its `v601` tag); the Substrate crates come from subtensor's own repo at that tag; `Cargo.lock` pins
every package.
`cargo fetch --locked` is the build's only download step after the base images; the build itself
runs offline. The loop and its health check use only the Python standard library: there is no pip
step and no requirements file.

**Logging.** One `INFO` line per block, for example
`block=<H> rows=<subnets> calls=<posts> MB=<sent + received> s=<seconds> read_s=<reading the node>
compute_s=<the rest> sim_age=<blocks since the forecast's start block> meter=<equal>/<compared>
flags=<gap, catch_up, sim_started, sim_finished, sim_updated, spec_mismatch>` (`-` where there is no value).
At start there is one `start` line with the node, the request spacing, the output folder, the
retention, the horizons, whether the forecast is on and the six modelling choices, with the
loop's version, the binary's runtime spec and its sha12 (the forecast's step is in the `computing
the forecast before the file` line when the first file waits for a forecast, and in `meta.step` of
every file that carries a forecast); with the forecast on, the two lines of the first forecast; then one
`first file written ... s after start (block ...)` line. `WARN` and `ERROR` lines say what
happened, and some also name the setting or the command that fixes it; `LOG_LEVEL=DEBUG` adds the
stage timings.

## Run it

On the machine that runs your subtensor node, from a checkout of this repository:

```sh
docker compose up -d --build
docker compose logs -f native
```

Start with `--build` every time, also after a `git pull`: a plain `docker compose up -d` starts the
image it built before, so a newer checkout would not run. The `start` line in the log names the
version and the binary that run (`version=`, `bin_sha12=`).

The first run builds the image, and the build needs the network (the domains under Start here).
After that the loop talks only to your node: by default its RPC port 9944 on the Docker host
(`host.docker.internal`). Without a node on this machine, `NODE_URL` can name any full or archive node you can reach, but a
remote node may not keep up, and the main network's public entrypoint or archive host cannot (see
**Keeping up** under [For the owners](#for-the-owners-refresh-node-use-install-logs)).

The log then shows the `start` line, the first forecast's lines, the `first file written` line
and one line per new finalized block. From our run on 2 cores, on ten blocks of 22 December 2026 whose
answers we had kept from a node of the main network (the node's address replaced by `<node>`):

```text
2026-12-22T15:37:03Z INFO start version=0.1.0 node=<node> spacing_s=0 spec_version=601 bin_sha12=aae7d1c381af out_dir=/data retention_blocks=7200 horizons=7200,50400,201600 sim=on forecast_parallel=auto root_sell_rule=chain-flag choices=ALPHA_OUT=chain,ALPHA_HELD=site,ALPHA_BURNED=site,ROOT_PROP=site,BURN_PCT=site,YIELD_BASE=site
2026-12-22T15:37:03Z WARN LENDING_ACTIVE: IsShortingEnabled, IsBuyLongingEnabled, TotalPositions above 0: the forecast leaves out lending trades (shorts, longs) that this chain makes
2026-12-22T15:37:04Z INFO block 9778815: computing the forecast before the file (FORECAST_STEP=60:7200,240:86400,1800)
2026-12-22T15:37:16Z INFO chain settings at block 9778815, held through the forecast: price_gate=on price_gate_rank=48 flow_ranking=off recent_buying_discount=1.0 pool_tax_pct_per_year=18.0
2026-12-22T15:37:16Z INFO block 9778815: the forecast finished in 11.8 s
2026-12-22T15:37:16Z INFO first file written 12.581 s after start (block 9778815)
2026-12-22T15:37:31Z INFO block=9778816 rows=139 calls=13 MB=10.493 s=0.695 read_s=0.141 compute_s=0.555 sim_age=1 meter=139/139 flags=lending_active,sim_started
2026-12-22T15:37:41Z INFO block=9778817 rows=139 calls=12 MB=10.479 s=1.078 read_s=0.253 compute_s=0.825 sim_age=2 meter=139/139 flags=lending_active
2026-12-22T15:37:54Z INFO block=9778818 rows=139 calls=13 MB=10.493 s=0.711 read_s=0.142 compute_s=0.569 sim_age=2 meter=139/139 flags=sim_finished,lending_active,sim_started
```

`docker compose ps` shows the service `healthy` after the first file is written. One command prints
its state in one line:

```sh
docker compose exec native status
```

```text
HEALTHY block 9778824, file 7 s old; forecast from block 9778822, 2 blocks old; rules of runtime 601; next-block check 139 of 139 subnets equal
```

The files are in `./data` beside `docker-compose.yml`, mounted at `/data` in the container.
`dtaostats.json` and `dtaostats.csv` are the latest block, and `blocks/` keeps the newest 7,200
block files (`dtaostats-<block>.json`); a block the loop skipped has no file. Each file is written
whole under a temporary name, then renamed into place.

### One block

```sh
docker compose run --rm native --block 9778824
```

This reads that one block at its own hash, makes the forecast from it and writes `dtaostats.json`,
`dtaostats-v2.json` and `dtaostats.csv` into `./data/block-9778824`. Then it ends, 12.3 s after
the command in our run on 8 cores. The numbers are the ones the service writes for that block. The last line
names the file:

```text
2026-12-22T15:41:23Z INFO block 9778824 is written: /data/block-9778824/dtaostats.json (11.4 s from start)
```

It uses the image that is there: after a `git pull`, run `docker compose build` first. It never touches the
files of a running service, so both can run side by side. The node must still hold
the state of that block: a full node does for the newest blocks, an archive node for all. A block made by
the rules of another runtime is refused with one line that names both, and no file is written:
`ERROR STOP OTHER_RULES: block <N> was made by the rules of runtime <A>, this build holds the rules of
runtime <B>`. The exit code is 0 when the file is written, 3 when the node did not give the block, 2 for a
setting or a block this build cannot take.

## How we check it against the chain

- **The next block.** `next` comes from running subtensor's own block-start code on the finalized
  state of H. Three recorded pairs from the main network, each a block and its child, are replayed by
  `tests/run.sh <binary>`: blocks 9,778,319, 9,778,360 and 9,778,362, recorded on 22 December 2026 at
  spec 601. The check compares the raw bytes of the 13 counters (emissions, pending payouts, the
  price gate's bar, moving price and root proportion) and skips a value that is absent or zero on
  both sides. All 139 subnets are bit-equal on each pair, and every pin holds (the candidate's bytes, the
  emission terms and the runtime log). The child blocks pay out 4 subnet epochs, so the pairs also test
  the payout rules, and one of them, 9,778,320, moves the price gate's bar. On a subnet whose epoch ran in the block, the root proportion follows from the
  epoch's payout per neuron, which our light state does not hold: there `tools/verify/verify.py`
  prints that one value and does not count it. The replay uses the parent's stored price feed and a
  fixed stand-in block author.
- **Live blocks in a row.** On 22 December 2026 the engine was fixed first, and then 120 finalized
  blocks in a row were recorded at the head of the chain, 9,778,640 to 9,778,759. The engine stepped
  each of the first 119 once, with the network cut, and `tools/verify/verify.py` compared the result
  with the next block: all 139 subnets bit-equal on the 13 counters, all 119 times. The steps pay out
  91 epochs of 90 subnets, and one of them, to block 9,778,680, moves the price gate's bar. The binary of
  this version gives the same bytes on all 119 as the one fixed before the recording. The 120 files are
  not in this repository; the meter below repeats the check on every block you run.
- **Every block the loop reads.** For consecutive blocks the loop processes, the meter compares the 13
  counters predicted at the earlier block with the values the finalized child holds, which can
  include later writes in that block. There is no comparison for the first block processed, after a
  gap, or when the parent hash differs. The result is in `meta.native_meter`, running totals in
  `meta.native_meter_total`, and the log line shows `meter=<subnets equal>/<subnets compared>`. The
  root proportion of a subnet whose epoch ran in the block, named above, is not counted: it stands in
  `meta.native_meter.not_counted`, with our value and the chain's. So `meter=139/139` is the normal
  reading, with or without a payout in the block.

The forecast (`sim`) is a model, not a measurement, and no backtest has checked it yet.
[docs/design.md](docs/design.md) says what it assumes, what "exact" covers and how restarts work.

## Cross-check with the Python program

An earlier build of this program, at runtime 497, was compared with the Python program: both
forecast four weeks from block 9,631,888 with nobody selling, each with its own code. The yields were
bit-equal on 126 of 128 subnets at 1 day, 1 week and 4 weeks, and the price drops agreed on all 128
within 0.0000000000001 percentage points. The two subnets that differed, 74 and 90, are the ones where the
chain recycles the withheld miner share; this program recycles it as the chain does, the Python
program burned it. The comparison has not been repeated on runtime 601: the chain's rules have
changed since (the price gate, the discount for recent buying, the pool tax), so those figures say
nothing about today's numbers.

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
| `price` | `tao_in / alpha_in` |
| `trading_price` | The pool's spot price as the chain computes it: (1 - w) / w x TAO reserve / alpha reserve, w = the pool's quote weight; 1.0 on a subnet whose mechanism is not 1 |
| `low_price` | `tao_in x alpha_in / (alpha_in + alpha_held - alpha_protocol)^2`: a constant-product estimate of the price once every holder but the protocol has sold (real swaps also follow the pool's weights and fees) |
| `tao_in`, `alpha_in` | The pool's reserves, `SubnetTAO` and `SubnetAlphaIn` |
| `alpha_out` | `SubnetAlphaOut` (setting `ALPHA_OUT`) |
| `alpha_held`, `alpha_burned` | As the settings `ALPHA_HELD` and `ALPHA_BURNED` say |
| `alpha_ratio` | `alpha_in / alpha_held` |
| `tao_locked` | `tao_in x alpha_in / (alpha_in + alpha_held - alpha_protocol)` |
| `liq_price` | `tao_in / alpha_held` for a subnet registered at or before `TaoInRefundDeploymentBlock`, else `tao_in / (alpha_in + alpha_held)` |
| `root_prop` | As the setting `ROOT_PROP` says |
| `yield_4wpct` | The forecast's 4-week yield after the price change: `sim.miners_sell.w4.est_yield_pct` (see [The forecast](#the-forecast)); the same value as `est_yield_w4_pct` in `dtaostats-v2.json` |
| `burnpct` | A miner share x `MinerBurned` (setting `BURN_PCT`) |
| `observed` | The pool and subnet at block H: raw rao amounts and fixed-point bits as decimal strings (`*_rao`, `*_bits`), values made from them, and the emission terms of H+1 listed below the table. A value the build does not compute or could not check is left out, with its reason in `meta.native_null_reasons.observed`. |
| `drain_note` | Only on a subnet whose epoch consensus is Null: the warning that a drain goes to miners, not validators, if no UID holds stake |
| `next` | The 12 per-subnet counters after the next block's start hook, including any epoch payout in it, as decimal strings |
| `sim.miners_hold.<h>`, `sim.miners_sell.<h>` | The forecast's `price_drop_pct` and `alpha_yield_pct` at horizon `<h>` (`d1`, `w1` and `w4` by default); the last horizon adds `net_yield_pct` (`miners_hold`) or `est_yield_pct` (`miners_sell`). Where a value is left out, `reason` says why. Absent until the first forecast result exists. |
| top level | `emission_per_block`, `chain_buy_per_block` and `tao_injected_per_block` (the official page's top line), `dereg_next` and `totals`; `totals` holds the Python program's three sums and this program's own raw numbers, which were top-level keys in earlier versions: `emission_gate_bar` (and `_bits`), `emission_bar_rank`, `block_emission` (and `_rao`); `next` holds the gate bar of H+1; `meta` says how the file was made, with the forecast's start block (`sim_block`), its age (`sim_age_blocks`), `forecast` (above), the settings in force (`choices`) and the stale fields |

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
  `alpha_burned_pct`: 100 x 7200 x a x days / S0 for 1, 7, 28 and 365.25 days. a is the validator
  alpha that the hook of H+1 adds to `PendingValidatorEmission` (runtime public-function output,
  checked against the hook's lines), and S0 is the staked alpha base at H.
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

- **Yield base.** `alpha_yield_pct` divides by the opening staked alpha base: `SubnetAlphaOut` less
  protocol alpha, burned alpha, the five pending amounts and the unconverted gamma the subnet owes,
  at the start block. `YIELD_BASE` is recorded only; it sets the base of the Python program's CSV
  yield columns, which this file does not have.
- **Which miners sell.** `miners_hold`: none. `miners_sell`: all of them, at each drain: the
  miners' alpha held after the withheld share, as one unstake per subnet and drain (one swap with
  the swap fee). There is no split between individual miners.
- **Root-sell timing.** In both scenarios root's dividends are sold at each drain, whole,
  through the runtime's own fee-free root-claim sale, as the Python program's root mode does; no
  hotkey's root stake changes. The binary's other scenarios hold it (`none`) or pay it into baskets
  (`root-basket`); the loop runs neither.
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
  `meta.root_only` lists it. The first miss: a root-earned child take is merged into the alpha dividend,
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
here (see [The forecast](#the-forecast)).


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
| `yield_per_year` | `yield_per_4week` times 365.25 / 28, not compounded: no run goes further than four weeks |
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
- `est_yield_pct` at each horizon is `(100 + y) x (1 - d / 100) - 100`, with `y` the row's observed
  yield of that horizon and `d` the scenario's price drop; at `w4` it equals the 4-week cell of
  `dtaostats.json`, and the loop refuses to write the file when it does not.
- Every cell has a number, and no key starts with a digit. Where `dtaostats.json` leaves a value out,
  the v2 row holds the value of the rule that covers it and names the rule in `flags`: `no_price` (a start price of 0
  or below: price drop 0), `no_stake_base` (an alpha base not above 0: that cell's alpha yield, or
  the row's observed yield, 0), `not_emitting` (the forecast has no result for the subnet: zeros).
  A subnet that has not started has no row in `dtaostats.json`;
  in the v2 file it gets a row of zeros, its site keys 0 too, flagged `not_emitting`, so the v2 file
  can list more subnets than `dtaostats.json`.
- A subnet whose numbers have no defined value is left out of `subnets` and named in `omitted` with
  one reason word, never guessed: `dissolving` (no price drop with a start price above 0: no pool
  price at that horizon), `vanished` (the same with no start price: the subnet left the price table)
  or `no_terms_row` (no observed yield because the step's emission-terms file has no row for
  the subnet). A terms file that fails as a whole (none, or a bad file) is not a row case: the
  block is refused, as in the next item.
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
  [Next steps](#next-steps)).

`dtaostats.json` keeps its shape (less `tao_dereg_excess`), with a key left out only where a reason is
named.

## Default projection

Both forecast scenarios run subtensor's own code on the selected starting storage. Nobody stakes,
unstakes, swaps or calls `claim_root`; the only sales are the scenario's (above). The loop runs
them with the start block's price feed kept up and with the epoch corrections below. The chain's
own trades still run: the protocol's buy with any excess TAO each block
(`coinbase/run_coinbase.rs`, `inject_and_maybe_swap`), and gamma conversion at an epoch, which sells and buys
through the pools (`subnets/gamma.rs`, `mint_gamma_emission`). So does the pool tax, which takes the same
small share of both sides of every pool in every block (`coinbase/pool_liquidity_tax.rs`). The exact engine also runs queued clean-up
work already in storage.

- A subnet's root alpha accrues as pending root dividends while the total moving price of the
  subnets that receive emissions is above 1, and is recycled otherwise (`coinbase/run_coinbase.rs`,
  `emit_to_subnets`; the price test is `root_sell_flag_for_total_price`).
- On the chain, a root dividend goes to the validator's basket and is sold when a staker calls
  `claim_root`; the sale is recorded in `SubnetRootSellTao` (`staking/claim_root.rs`). The forecast
  sells root's dividends at each drain instead, as that claim sells: an upper bound on root sales.

The paths are under `pallets/subtensor/src/` at the subtensor commit pinned in `Cargo.toml`.

Run by hand, the exact engine lists what it assumes in `meta.assumptions` of the file `simulate`
writes (in `root-miner`, that list's line on the block author's share of the alpha fee, "burned",
holds for the fast engine only; the exact engine pays that share to its stand-in author, as item 3
below says), and its corrections in `meta.corrections`; the fast engine lists what it leaves out in
`meta.fast.left_out`. The loop publishes only the numbers. In plain words, with the feed kept up
and the corrections on, as the loop runs it:

1. Every value names its phase: start prices are read on the starting state before any block runs,
   a horizon's prices after that block's (or step's) chain code and the forecast's own writes.
2. The only sales are the scenario's: root's bucket at each drain, and under `miners_sell` the
   miners' held alpha after it. Validators keep their alpha.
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
13. The root bucket is sold into the subnet's pool, fee-free, at the swap's minimum price, in
    chunks of at most 1000 x the pool's alpha reserve on a dynamic subnet; the TAO goes to the root subnet's reserves.
    A `ReservesTooLow` failure writes the lot off (burned); any other failure carries it to the next
    drain.
14. After a drain correction, the stored root proportion is recomputed from the corrected alpha
    outstanding.
15. Validator alpha that the epoch with no neuron state credits to nobody stays outstanding, as real
    stake would.

### The six model settings

They are six of the Python program's eight settings, with its names, values and defaults (the site's
meaning, except `ALPHA_OUT`, which defaults to the chain's `SubnetAlphaOut`). Each is an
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
| `BURN_PCT` | `site`: 0.41 x `MinerBurned` | `burnpct` | `slot`: the subnet's own miner slot of `SubnetEmissionWeights` x `MinerBurned` |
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

## Settings

The loop reads these environment variables at start. Compose passes each one from the shell, or
from an `.env` file next to `docker-compose.yml`, when it is set; an unset one takes the default
below; so does one set to an empty value or to spaces only. A value the loop cannot use stops it at
start with one line, `ERROR STOP BAD_SETTING: <the setting> ...`, and exit code 2. Compose's restart policy (`unless-stopped`) then starts it again, so `docker compose ps`
shows it restarting and the line repeats until the value is fixed.

| Variable | Default | Meaning |
|---|---|---|
| `NODE_URL` | port 9944 on the Docker host (`host.docker.internal`) | The node's RPC address: `host:port`, or an http, https, ws or wss address (ws is read as http on the same port). The container has its own network: 127.0.0.1 there is the container itself, and `host.docker.internal` is the host (`extra_hosts`). The `NODE_URL` line of `docker-compose.yml` is the one place to change it. |
| `REQUEST_SPACING` | `0` | Minimum seconds between two HTTP posts. Against the main network's public entrypoint or archive host, a lower value is raised to 2 s, with one `WARN` line. A block takes 12 or 13 posts, so there the loop needs at least 24 s a block and falls behind the chain (see **Keeping up** under [For the owners](#for-the-owners-refresh-node-use-install-logs)). |
| `RETENTION_BLOCKS` | `7200` | Keep this many block files, the newest; older ones are removed. |
| `HORIZONS` | `7200,50400,201600` | Forecast horizons in blocks (1 day, 1 week, 4 weeks), positive and strictly increasing. The forecast runs to the largest one, and takes each as a 32-bit block count: the start block plus the largest horizon must stay below 2^32. `yield_4wpct` needs 201600 as the last one. |
| `OUT_DIR` | `/data` | Where every file goes, temporary files included. Under Compose keep `/data` or a folder in it: the root filesystem is read-only and only `/data` is kept. The health check reads `OUT_DIR` as given, so do not set it to spaces only. |
| `BIN` | `/usr/local/bin/dtaostats-native-s3` | The native binary. The image and compose set `/app/bin/dtaostats-native-s3`. |
| `SIM_CMD` | empty | Empty: the forecast, both scenarios (`tools/loop/forecast.py`). `off`: no forecast and no read for it. Any other value: that command prefix is run instead, with the arguments of one `simulate` run and `--scenario none` (for tests and checks; no `meta.forecast`). |
| `FORECAST_STEP` | `60:7200,240:86400,1800` | The forecast's step in blocks. The default has finer steps near the start: 60 blocks up to block 7,200 of the forecast, 240 up to block 86,400, then 1,800. One number is one step for the whole run: `60` comes closer to the exact engine and takes four times as long, `1800` is the fastest we measured. `1` = the exact engine, the verify mode. The times and the errors are under [Fast and exact](#fast-and-exact). |
| `FORECAST_PARALLEL` | `auto` | How the forecast runs its two scenarios. `auto`: side by side when the container has 2 or more usable cores (the CPUs it may run on, capped by its CPU quota), else one after the other. `on`: always side by side. `off`: always one after the other. Any other value stops the start with one `BAD_SETTING` line. See **Side by side** under [The forecast](#the-forecast). |
| `ROOT_SELL_RULE` | `chain-flag` | Which root alpha the forecast's two scenarios sell at each drain. `chain-flag`: what the chain pays root, nothing while its root sell flag is off. `all`: root's alpha dividends whatever that flag. Given to the forecast only (`forecast.py --root-sell`), never to a `SIM_CMD` that is not the forecast. Any other value stops the start with one `BAD_SETTING` line. Not one of the removed `ROOT_SELL` and `MINER_SELL`. See **Root sell rule** under [The forecast](#the-forecast). |
| `SIM_MAX_SECONDS` | `21600` | A forecast run (both scenarios) found still going after this many seconds is stopped and counts as failed. |
| `POLL_SECONDS` | `3` | Seconds to wait before reading the finalized head again when there was no new block; after a written block the loop reads again at once. |
| `MAX_CALLS_PER_BLOCK` | `30` | HTTP posts allowed for one block. The default is twice the most posts one block took in our measurements (14), rounded up to the next 10. A block that needs more is skipped, with one line that names this setting, its value and the fix: a `WARN` line `<what>: call cap <N> reached; the block is skipped: MAX_CALLS_PER_BLOCK is <N>, raise it`, where `<what>` names the read, for example `the seed of block <B>`. If only the gamma add-on read hits the cap, the block file is still written and the forecast starts without the add-on. |
| `CATCHUP_MAX_BLOCKS` | `100` | Missed blocks up to this distance are read in order, each at its own hash; further behind, the loop jumps to the head with one `WARN`. 0 and 1 always jump. |
| `BATCH_REQUESTS` | `32` | At most this many JSON-RPC requests in one storage post or key-page post. The block-information post is always one post: 11 requests with today's item list (6 fixed reads, the Lending read and the first key page of each of the 4 paged maps), 12 when it also asks for the next block's hash. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARN` or `ERROR`. |
| `MAX_BLOCKS` | `0` | Stop after this many block files; 0 = no limit. Under Compose the restart policy starts the loop again, so this is for runs by hand. |
| `MAX_CALLS` | `0` | A cap on the HTTP posts of the whole run; the loop stops before passing it (exit code 4). 0 = no limit. Under Compose the restart policy starts the loop again, so this is for runs by hand. |

`--block N` is an option of the loop, not a variable: that one block, then the end (see
[One block](#one-block)). Run by hand (`python3 tools/loop/loop.py`), `--max-blocks`, `--max-calls` and
`--no-sim` win over the environment. `CARGO_JOBS`, set in the shell, limits the parallel compile jobs of the build.

The loop also reads the six model settings `ALPHA_OUT`, `ALPHA_HELD`, `ALPHA_BURNED`,
`ROOT_PROP`, `BURN_PCT` and `YIELD_BASE`, described above. Compose passes them the same way. Run
by hand, the options `--alpha-out` to `--yield-base` win over the environment. `ROOT_SELL` and
`MINER_SELL` are no longer read: set, they stop the start (see
[The six model settings](#the-six-model-settings)).

## Resources and node use

Measured with a stand-in node serving recorded main-network storage, unless the row says otherwise.
A post is one HTTP round trip and can carry several JSON-RPC requests.

| What | Measured | How |
|---|---|---|
| One block at the head | 12 posts, 10.5 MB; 13 when the block starts a forecast (the gamma post, below) | 22 December 2026, 139 subnets. In general 2 + R + S posts: the head read, the block information, R key-page posts and S storage posts. R = the pages of the longest paged map, less 1 (today 8: `AlphaDividendsPerSubnet`, 8,774 keys, 1,000 a page); S = the storage values, 500 keys a request and 32 requests a post (`BATCH_REQUESTS`; today 2) |
| The first block after a start | the same posts; the block information has 1 request less (no request for a block hash yet) | From the code |
| A missed block within the catch-up limit | 1 + R + S posts (no head read); 1 more post of 1 request only when the block's own hash was not carried | From the code: each block read at its own hash; the first missed block's hash comes in the head's block-information post |
| A block that starts a forecast | one more post with one request | From the code: the gamma add-on, when the start state has gamma targets |
| A poll with no new block | 1 post | From the code: the finalized head read again |
| One forecast, default steps | 11.0 s on 2 cores; 21.3 s on one core | Both scenarios to 4 weeks, beside the block reads |
| One forecast, `FORECAST_STEP=1800` | 6.7 s on one core | The same |
| One forecast, exact engine | 1 h 48 min for one scenario on one core | `FORECAST_STEP=1`, block 9,778,360 to 4 weeks |
| Memory | 146 MB on 2 cores, 99 MB on one | The whole service while a forecast runs |

Compose limits the service's memory to `2g`; the in-memory `/tmp` can use `256m` of it. The
container runs as a non-root user, with a read-only root filesystem, no capabilities and no new
privileges; the loop writes only to `/data` (and the in-memory `/tmp`).

## Why our numbers differ

Compared with the file that dtaostats.io publishes, one block apart, on all 139 started subnets:

- **The plain chain values are the same:** prices, pool reserves, alpha held and burned, the moving
  price, the miner burn.
- **The forecasts differ, and one input explains nearly all of it: how much TAO a subnet gets each
  block.** The two files count that share by two versions of the chain's rule.

| | This backend | The site's file (`emission_share`, `tao_emission`) |
|---|---|---|
| The share starts from | the subnet's moving price | the subnet's moving price |
| Cut by the subnet's miner burn | no: the chain stopped doing this with runtime 505 | yes |
| Cut by the part of the pool that was bought recently | yes: the chain does this since runtime 509, at full strength today | no |

So in the site's file a subnet that burns its miners' emission gets less TAO than the chain pays
it, and every other subnet gets more. You can check it in a minute: the chain stores what it paid
each subnet in the last block in `SubtensorModule.SubnetTaoInEmission` (TAO put into the pool) and
`SubtensorModule.SubnetExcessTao` (TAO it bought alpha with).

| Subnet | The chain paid, TAO a block (the two stored values at block 9,778,824) | The site's file, TAO a block (block 9,778,825) | Miner burn |
|---|---|---|---|
| SN58 | 0.004518 | 0.005536 | 0.02 % |
| SN64 | 0.035582 | 0.037849 | 0 |
| SN4 | 0.031953 | 0.033935 | 0 |
| SN74 | 0.002575 | 0 | 100 % |

This file shows the chain's number as `observed.tao_emission` on each row.

The TAO a pool receives holds its price up, so the difference shows most in a small pool. SN58's
pool holds 2,556 TAO; 0.001 TAO a block is 205 TAO in four weeks, 8 % of the pool.

| 4-week estimate at that block, in percent | This backend | The site's file |
|---|---|---|
| SN58 | -30.24 | -18.91 |
| SN64 | 4.12 | 4.70 |
| SN4 | 4.34 | 4.75 |

The command `docker compose run --rm native --block 9778824` gives the three numbers of this backend: they are
`yield_4wpct` of `sn58`, `sn64` and `sn4` in its `dtaostats.json`.

With the site's sharing rule and its validators' take put into a test build, our engine gives the site's
numbers: over all 139 subnets the median gap is 0.04 points on the 4-week price drop and 0.09 points on
the 4-week estimate. The program as shipped follows the chain.

Two smaller points:

- **Root.** Root sells every dividend the chain pays it. If all miners sell too, the subnet prices
  add up to 1 or less from about day 9. From there the chain takes root's alpha back instead of
  paying it, and the forecast follows the chain (`ROOT_SELL_RULE`, default `chain-flag`).
- **The validators' take.** The validators keep about 8.4 % of root's dividends (read from the chain on
  22 December 2026 for eight subnets, weighted by their dividends; the site counts 8.9 %). This version
  lets root sell the whole dividend, about 9 % more than on the chain. That makes the 4-week price drop
  larger by 0.1 points in the median and by up to 3.0 on a small subnet when the miners hold, and by 0.01
  and up to 1.2 when they sell.

For the 14 original keys at the default settings, this program ports the Python program's
formulas, and `yield_4wpct` comes from this program's own forecast. For the native keys:

| Key | How to read the native value |
|---|---|
| `next` | Balances after the next block's start hook, including any epoch payout. A pending balance can shrink on a block that also accrues new emissions. |
| `sim.<scenario>.<horizon>.alpha_yield_pct` | Validator alpha drained during the horizon, as a percentage of the opening staked alpha base. The site's four-week alpha yield is 28 times its opening day rate; the native four-week value follows the simulated epochs. |
| `sim.<scenario>.<horizon>.price_drop_pct` | The fall of the pool's spot price, in percent; a negative drop is a rise. In both scenarios root sells every dividend the chain pays it at each drain, an upper bound on root sales; `miners_sell` adds every miner's sale. Protocol buys and gamma conversions also move the price. |
| `drain_note` | Set on every subnet with Null epoch consensus: there, if no UID holds stake, the drain goes to miners. The note does not check the stake itself. This matters when a drained balance is read as validator yield. |

A worked example, from a 720-block exact forecast run by hand, scenario `none`, that starts at block
9,631,888, for subnet 17:

- `alpha_yield_pct`: the opening staked base is 2,323,145,544,962,832 rao (`SubnetAlphaOut`
  2,956,684,214,504,077 less protocol alpha, burned alpha and the five pending amounts; this
  subnet owes no unconverted gamma). Two
  validator drains in the 720 blocks total 256,177,146,779 rao, and 100 x 256,177,146,779 /
  2,323,145,544,962,832 = 0.011027 %, the value `simulate` writes.
- `price_drop_pct`: the pool's spot price (its TAO and alpha reserves, weighted by the pool's weight,
  close to 0.5) goes from 0.0057136275 to 0.0057143148 TAO per alpha, so 100 x (1 - 0.0057143148 /
  0.0057136275) = -0.0120 %, the value `simulate` writes.

This checks the arithmetic of the published numbers, not the model behind them. The two forecast
scenarios use the same read-out.

## Update for new chain logic

**Where the chain logic is.** The binary links subtensor's own runtime crates at the commit pinned
in `Cargo.toml` and calls the runtime's code; it does not patch subtensor. Our code around it is
in one module per job. Where a piece of runtime code is private to its crate, we rebuild it, and
those rebuilds are what to review against the new source:

| Module | What it runs | Rebuilt runtime code to review |
|---|---|---|
| `src/main.rs` (`step`) | The next-block replay: the runtime's block-start hook on the seed | none |
| `src/drain.rs` | The drain observer: reads each epoch's drained pending emission from the runtime's own writes | the write order of `run_coinbase` and `drain_pending` it relies on (`coinbase/run_coinbase.rs`), which the exact engine's drain corrections use |
| `tools/verify/verify.py` | The offline check of a replayed block against the chain's record, on the 13 counters | the emit-set and drained-set rules (`coinbase/subnet_emissions.rs`, `coinbase/run_coinbase.rs`), written from the spec-497 source and compared line by line with 601; `tools/bump.sh` lists the lines that name the spec |
| `src/terms.rs` | The emission terms of H+1, from the runtime's public functions | `mod port`: a line-for-line port of the private share and gate code (`coinbase/subnet_emissions.rs`) |
| `src/emission.rs` | The split of the block emission in the forecast, from the chain's own public answer about every subnet's share and gate (`get_all_emission_gate_info`); it also names the chain's settings in the output | the write of the gate's bar, which that answer reads but does not store |
| `src/sim.rs` | The exact engine: the whole block hook every block, the forecast corrections and the root and miner sales | the miner sale's author fee settlement (`settle_alpha_fee_to_author`); the root sale's credit of the root reserves (`SubnetRootSellTao`, root's `SubnetTAO` and `SubnetAlphaOut`, `TotalStake`); the drain corrections: the undo of the root recycle and the `MinerBurned` write |
| `src/ff.rs` | The fast engine: the chain's coinbase pieces once per step | the alpha-out split of `emit_to_subnets` (`coinbase/run_coinbase.rs`); the pool tax (`coinbase/pool_liquidity_tax.rs`); the epoch bookkeeping writes (`LastEpochBlock`, `LastMechansimStepBlock`, `PendingEpochAt`, `BlocksSinceLastStep`); the root sale's credit of the root reserves (the same writes as in `src/sim.rs`); the gamma conversion (`subnets/gamma.rs`); the gate bar's grid read; the closed-form moving price (`staking/stake_utils.rs`); the recycle of a root-only epoch's validator alpha (`distribute_emission`, `coinbase/run_coinbase.rs`) |

**The bump.** `tools/bump.sh` moves this crate to a new subtensor release, and
`tools/drill/version-change.sh` rehearses what the service does when the node moves first.

```sh
tools/bump.sh <subtensor commit, 40 hex>                      # fetches that one commit: needs the network
tools/bump.sh <subtensor commit> --src <local subtensor clone>  # reads your clone, never fetches into it
tools/bump.sh <subtensor commit> --src <clone> --offline      # containers with no network, cargo offline
tools/bump.sh <runtime spec N, e.g. 601>                      # subtensor's tag vN: needs the network
tools/bump.sh <spec N> --src <clone> --offline                # the tag vN of your clone
docker compose up -d --build                                  # then rebuild and restart the service
```

A runtime spec number N (1 to 6 digits) names subtensor's official tag `vN`, read from the `--src`
clone, or without it listed from subtensor's git repo. With no such tag the bump stops at once
(`no tag vN in subtensor; pass the commit instead`); a tag whose `runtime/src/lib.rs` says another
`spec_version` stops at step a, before any file of ours changes.

`tools/bump.sh` runs cargo in the pinned Rust image, so it needs Docker. `--offline` needs the
pinned Rust image and the crates already on this machine (Docker would otherwise try to pull the
image). Its steps, each printed as one `STEP <x> ok` line:

- a. It reads subtensor's `Cargo.toml`, `Cargo.lock`, the manifests of its vendored patch crates
  and the runtime and pallet sources at that commit, and the new runtime's spec version. For each
  crate we vendor (none at 601) it names the source subtensor's `Cargo.lock` gives it
  (`vendor/<name>/VENDORED.md`, its `lock source:` line), and stops if that source changed or the
  crate is gone.
- b. It re-derives, from those sources, the storage declarations of every item listed in the golden
  fixtures' decls files and the recorder's item lists (these include every item of the loop's own
  decls files), and stops if an item changed its kind, hasher or key type, or is gone. This runs
  before any file of ours changes. System, Balances and Scheduler items and lines marked SKIP are
  listed as unchecked; the gamma add-on's keys, which the loop builds in code, are not checked.
  Then it hashes, at the new commit, each subtensor function that `src/ff.rs` rebuilds (every piece
  its row in the table above names; the list, with each body's sha12 at the pinned release and
  where our code mirrors it, is `tools/bump/mirror.txt`), and stops if one changed or is gone. The
  list includes the 2 per-block drivers, `block_step` and `run_coinbase_weighing_null_epochs`:
  `src/ff.rs` calls neither but re-creates their order of a block, so a step a release adds to a
  block, or a new order, stops the bump too. A comment, a blank line or an indent changes no hash;
  any change to the code does. Exit 0 counts only with the summary `changed 0 gone 0`. A list or
  source it cannot read stops the bump too (`tools/bump/mirror.py check` exit 2).
- c. It rewrites `Cargo.toml`: every subtensor revision becomes the new commit, the polkadot-sdk
  fork and revision follow subtensor's, and the `[patch]` tables are regenerated from subtensor's.
  A `[patch]` of our own sits above them and stays as it is (none at 601).
- d. It rebuilds `Cargo.lock` from subtensor's own lock file, pruned by cargo to our graph, and
  stops if unused patch entries remain.
- e. It builds the binary and stops if `version` reports another spec version than the runtime
  source. An older binary with no `version` command passes, and the bump prints that this check was
  skipped.
- f. It runs the Rust tests (`cargo test --release --locked`, which include the step-1 pin of the
  fast engine) and `tests/run.sh` with the new binary. The newest spec a golden pair was recorded
  at decides: when the new runtime is that spec, the pairs run, and a pair of an older spec is
  replayed with `NATIVE_NODE_SPEC=<its spec>`; when it is not, the pairs no longer apply and
  `tests/run.sh` runs without the binary, so they are skipped.
- g. When the spec changed, it lists the source lines that name the old spec, for review, and
  prints the one command that records a new pair on your own node (`tools/bump/record-golden.sh`);
  it never runs it.
- h. It ends with `BUMP_SUMMARY` and what changed and what is left to do.

**The pins that must pass after a bump.**

- `tests/run.sh <binary>`: each golden pair's candidate bytes and its emission-terms and runtime-log
  pins (`tests/golden.sh`), and the terms suite's pins (`tests/test_terms.py`).
- `SKIP_WASM_BUILD=1 cargo test --release --locked`: the fast engine at step 1 within tolerance of
  the exact engine, both scenarios, 720 blocks from block 9,778,360, and its gate bar reads
  (`tests/simulate_fast.rs`); the scenario and refusal tests.
- When the spec changed: record a new pair at a block of the new spec with
  `tools/bump/record-golden.sh` on your own node, then run both again.
- At each spec move: check the Lending pallet's name and its 4 items (3 switches and
  `TotalPositions`), which the loop reads at every block (see [Known limits](#known-limits)).

The pins reach only as far as the recorded blocks (4 epoch payouts among them) and the 720-block
comparison. Review the rebuilt code in the table above against the new source.

Then rebuild and restart the service: `docker compose up -d --build`. A plain `docker compose up -d`
keeps the image with the old binary. The rebuild needs the network even after an `--offline` bump,
unless Docker already holds a layer built from the same `Cargo.lock`: a new lock file makes Docker
fetch the crates again.

The first problem stops the bump with one line, `BUMP STOP at step <x>: <what to check>`, and exit
code 1; a wrong command line exits 2 before anything changes. Once a step has changed `Cargo.toml`
and `Cargo.lock`, a stop, Ctrl-C, TERM, HUP or a reader of its output that quits first tries to put
them back byte for byte, and says whether it could; the copies stay in
`target/bump/<sha12>/before/` (a KILL cannot be caught: restore from there, or with
`git checkout -- Cargo.toml Cargo.lock`). A re-run to the same commit first moves the earlier run's work files
into one new folder `target/bump/<sha12>/earlier-<UTC time>-<pid>/` beside `before/`; a person clears
`earlier-*/` by hand when wanted: the tool never removes a file. Run at the pin it already had, on an
earlier version, it changed nothing: both Cargo files, the declaration files and the binary came out byte-equal (64 s
with a warm cache). Started with `&` from a script (a shell that is not interactive), it inherits
SIGINT ignored, so an interrupt does not stop it; TERM and HUP do.

The drill needs Docker and an image named `coldev-p3-drill-native`:

```sh
docker build -t coldev-p3-drill-native .   # the base images and crates need the network unless Docker has them cached
tools/drill/version-change.sh
```

It makes an internal Docker network of its own (`coldev-p3-drill-net`, no route out of it) and
starts a stand-in node in a container of its own on it (`coldev-p3-drill-node`, from the same image)
that serves the golden-2 fixture as a chain, one block every 12 s, reporting this build's runtime spec
(the fixture was recorded at spec 497). Then it starts the compose service with no build and no pull,
on that network only, pointed at the node by the container's name, with a data folder of its own in
the drill's temp folder (never `./data`); `docker compose config` must show all three first, or the
drill refuses. It waits for the first file and
a healthy service, then makes the node report the next runtime spec (this build's + 1), as after an
upgrade: it checks that new block files keep coming, each flagged with `meta.native_spec_mismatch`,
that the service stays healthy and that it is not restarted. Then the node reports this build's
spec again, and it checks that the flag clears, still with no restart. At the end it removes only
what it made: the service's containers (`docker compose down`, no `-v`), the node's container (by its
label), the network and its temp folder. It refuses to start when one of them is already there, and
exits 0 when every check passed.

## Logs, and when something goes wrong

`docker compose logs -f native` shows the loop's lines (the per-block line is under "For the
owners" above).

At start, a fault the run cannot get past stops it: one line `ERROR STOP <CODE>: <what>; fix: <how>`
and exit code 2, as a bad setting does (compose then starts it again, and the line repeats until the
cause is fixed). Once the node has served a block nothing stops the loop: faults give `WARN` lines.

| At start | Line, and the fix it names |
|---|---|
| No answer from the node within 60 s | `ERROR STOP NODE_UNREACHABLE`: start the node or set `NODE_URL`. A loopback `NODE_URL` (`0:9944`, `127.0.0.1`, `localhost`) is tried first, then the same port on `host.docker.internal`; one `INFO` line names the address that answered, used from then on. If neither answers, the line says the node must listen beyond 127.0.0.1 (`--rpc-external`) and the firewall must let the Docker bridge reach the port. |
| The node does not serve the first block (still syncing, or pruned) | `ERROR STOP MISSING_BLOCK`: use an archive node, or a synced node. |
| `/data` cannot be written | `ERROR STOP DATA_NOT_WRITABLE`: `sudo chown -R 1000:1000 ./data` on the host. |
| `--block N` with a block made by another runtime's rules | `ERROR STOP OTHER_RULES`: use a build of that runtime, an earlier or later commit of this repository. |
| `--block N` with a block that is not final yet | `ERROR STOP BLOCK_NOT_FINAL`: ask for a block up to the finalized head, which the line names. |
| The binary is given a seed of another runtime spec (by hand: the loop sets `NATIVE_NODE_SPEC` itself) | `ERROR STOP SPEC_MISMATCH` from the binary, exit 2: set `NATIVE_NODE_SPEC` to the seed's spec to replay it with this build's rules, or `tools/bump.sh N` with that spec as N, then rebuild. |

In three cases the loop marks the latest file stale (`meta.stale`, with `stale_reason`,
`stale_since` and `stale_fix`); the health check then fails and the process stays up. With no
readable latest file there is nothing to mark: the loop logs one `WARN`, and the health check fails
on the missing file. A runtime upgrade of the chain is not one of them: see the last row.

| Cause | What the loop does |
|---|---|
| The node refuses with HTTP 403 or 429, or answers a request with an RPC error that names a rate limit (as a public archive node does for reads of old blocks, with HTTP 200) | One `ERROR`; it sends no more requests. Fix the node's rate limit, then `docker compose restart native`. |
| The binary gives no usable `version` answer | One `ERROR`; it asks again at every poll and logs one `INFO` line when the binary answers. |
| The node is lost after a block was read | One `WARN NODE_UNREACHABLE: <url> lost after block B; retrying`; a backoff that doubles up to 60 s; one `INFO NODE_BACK at block B` when blocks come again, and the files are current from then on. |
| Reading a block needs more HTTP posts than `MAX_CALLS_PER_BLOCK` | Not stale: that block is skipped, with one `WARN <what>: call cap <N> reached; the block is skipped: MAX_CALLS_PER_BLOCK is <N>, raise it`, where `<what>` names the read, for example `the seed of block <B>`. If every block needs more, no file is written, and the health check fails on the file's age (300 s). Raise `MAX_CALLS_PER_BLOCK` (see **Settings**, which also gives the gamma add-on case). |
| The node runs another runtime spec (the chain upgraded) | Not stale: the files keep coming. One `ERROR SPEC_MISMATCH: node spec N, build spec M (first block B); output continues with the spec M rules; fix: the image is older than this kit or the chain moved: git pull, then docker compose up -d --build` (not a stop; again only when the node's spec changes); every block file carries `meta.native_spec_mismatch` (the node's spec, this build's, the block since when) and the flag `spec_mismatch` in the log line. This build's runtime replays the newer state, and `meta.native_meter` shows, block by block, whether its next values still equal the chain's. The health check stays healthy and names both specs. One `INFO` line when the node runs this build's spec again. If the new runtime dropped a runtime API the loop reads, those blocks are skipped with a `WARN` each, and the health check fails on the file's age. |

A stop signal (`docker compose stop`) ends the loop between two blocks. The block being read is finished
first, and its posts keep their spacing (`REQUEST_SPACING`, or the 2 s floor of a public endpoint): a
stop never makes the loop send faster. At that spacing a block can take longer than Docker's 10 s
grace time; the container is then killed, which loses nothing: every file is written whole or not at all.

After a refusal or a binary fault, blocks finalized while the file is stale are never filled in afterwards;
after a lost node, the missed blocks are read in order when it is back (up to `CATCHUP_MAX_BLOCKS`).

A block that fails 3 times is skipped with one `WARN`; a block the node no longer serves gives one
`WARN MISSING_BLOCK: block B skipped after 3 tries` with the count of the run. Requests go straight to
`NODE_URL`: no proxy from the environment, no redirect. A forecast run that fails logs one `WARN`;
the next one waits 60 s, doubling after each further failure up to 1 h.

## Tests

```sh
tests/run.sh [<binary>]
SKIP_WASM_BUILD=1 cargo test --release --locked
```

`tests/run.sh` runs the offline Python and shell suites with the network cut (`unshare -rn`, or
inside a namespace that has only loopback; where neither is possible it runs nothing and exits 2),
and with a binary also the three recorded pairs: 9 suites and 425 tests. The binary can be the
image's (`/app/bin/dtaostats-native-s3`) copied out, or one built on the host. Without a binary the recorded pairs and the tests that run the
binary are skipped. The Rust tests run separately: 79 with `cargo test` (59 unit
tests; in `tests/`, 4 for the fast engine, 10 refusals, 3 for the root scenarios, 1 for the basket
scenario and 2 for the root sell flag off); they need the Rust toolchain of the pinned build image and the network for the
crates. `SKIP_WASM_BUILD=1` skips the runtime's WebAssembly blob, which the binary does
not use, as the Dockerfile and `tools/bump.sh` do. The drill above runs against a prebuilt image.
The stand-in never renews the TAO/USD price feed, so on it a forecast refuses to start once the
recorded feed is older than the chain's limit of 300 blocks; the drill stays shorter than that.

## Dependencies

The binary links subtensor (no patches inside it). Its Substrate crates come from subtensor's own
repo at its `v601` tag, with the `[patch]` entries of subtensor's
`Cargo.toml` that our graph uses; `Cargo.lock` pins every package. Beyond subtensor's crates,
`Cargo.toml` names 6 crates: `parity-scale-codec`,
`scale-info`, `substrate-fixed`, `serde_json`, `hex` and `log`. The loop adds 0 packages. The
Dockerfile fetches the locked crates in its only download step, builds offline and copies the
binary into a Python image. Both base images are pinned by digest. The loop and its health check use
only the Python standard library; the image adds to the Python base image only the user
`dtaostats` (uid 1000, gid 1000), the binary and the loop's own files.

## Known limits

- The container has its own network and reaches the node through `host.docker.internal`, so the
  node's RPC port must listen beyond 127.0.0.1. Inside the container `unshare -rn` is not
  permitted (no capabilities), so the replay and the forecast run without a network namespace of
  their own; the binary has no network code, and one `INFO` line at start says so. The test suites
  run with the network cut on the host.
- The fast engine has no consensus branch and no per-block epoch cap (see
  [Fast and exact](#fast-and-exact)). Its gamma conversion
  leaves out the sale floor, the purchase ceiling and the author fee settlement.
- The step-1 pin is a tolerance (0.05 percentage points, 0.001 % relative), not a byte match.
- The default steps are not the exact engine: the tables under [Fast and exact](#fast-and-exact) show
  the distance, also for a subnet right after a crash. The comparison covers one start block with
  both scenarios and one crash block with one.
- A forecast starts from what the chain stores at one block. Every setting is held as it is there,
  although the owners of the chain change them: between runtime 502 and 601 the flow ranking, the
  discount for recent buying and the pool tax came in.
- Validators keep setting weights in every forecast: a validator that stops setting weights and goes
  inactive (the activity cutoff) is not modelled.
- Yields count aggregate drains: individual validator payouts, changes in activity and user trades
  can make a realized return differ. The miners' sale is one lot per subnet and drain, not one per
  miner.
- Root's dividends are sold whole: the part that the validators keep, about 8.4 %, is not taken off
  first (see [Why our numbers differ](#why-our-numbers-differ)).
- Every positive root drain in the forecast goes to the root bucket (correction 10 undoes the
  epoch's recycle), and is then sold. The chain recycles a subnet's root share when no root earner
  qualifies (`coinbase/run_coinbase.rs`, `distribute_emission`); the forecast has no rule for a subnet that
  really has none. That is future work.
- The loop's seed does not read the basket queue, so a forecast starts with it empty; the basket
  recycle check could reject a correct block if a starting state held basket entries.
- Lending is not in the forecast: no position opens, closes or expires. The loop reads the Lending
  pallet's three switches and `TotalPositions` at every block (absent = off); when any is on, one `WARN LENDING_ACTIVE` line and `meta.lending_active: true`.
- A restart publishes the last complete forecast it saved if it was made at the same
  `FORECAST_STEP` and `ROOT_SELL_RULE` and is at most 7,200 blocks old; rows
  stop showing a forecast more than 21,600 blocks old, even while new runs keep failing.
- After an outage the loop reads the missed blocks in order (up to `CATCHUP_MAX_BLOCKS`; further
  behind, it jumps to the head), and each forecast run starts from the block being read when the
  previous one ends. So after a long outage, run after run starts from an older block until the
  loop reaches the head; nothing bounds that lag. The `CatchUp` tests in `tests/test_loop.py` pin
  the catch-up.
- A plain `docker compose up -d` after a `git pull` starts the image built before, with the old
  binary and loop: nothing inside the image can see that the checkout is newer. Start with
  `docker compose up -d --build`. When the node runs another runtime spec than the image, the log
  names the same fix (see [Logs](#logs-and-when-something-goes-wrong)).

## Next steps

- A backtest: forecasts from past blocks compared with what the chain did next.
- The validators' take from root's dividends, read from the chain.
- A consensus branch in the fast engine (the chain's non-Yuma epoch rules) and the per-block epoch
  cap.
- Lending positions in the forecast.
- A rehearsal of moving down one subtensor release.
- Faster cold starts: prefix reads on the owner's own node, and a seed of the full state.
- The payee side (who receives each payout).
- A rule for subnets with no eligible root earner in the forecast.
- The binary's own flags (a dead pool, the price floor, no root earner, a dissolving subnet, a
  flag flip, breaches) in `dtaostats-v2.json`.
