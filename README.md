# dtaostats native backend

dtaostats publishes statistics for the Bittensor subnets. This backend computes them from your own
subtensor node. A Python loop follows the node's finalized blocks and writes one JSON file per
block, with a CSV beside it: one row for every started subnet. A Rust binary that links subtensor's
own runtime (spec 502) replays the next block and forecasts 1 day, 1 week and 4 weeks ahead under
two selling scenarios. Each row keeps the Python program's keys, in its order, and ends with the flat
keys that the official page reads (see [The official page's keys](#the-official-pages-keys)).

## Start here

| | |
|---|---|
| Node | `ws://host.docker.internal:9944`: your subtensor node's RPC port on the Docker host. The container has its own network; `extra_hosts` in `docker-compose.yml` maps `host.docker.internal` to the host's gateway. The node must listen where the container reaches it, not on 127.0.0.1 only: for a subtensor node, `--rpc-external`, with port 9944 closed to the outside by your firewall. `0:9944` works: the tool tries it, then your server through `host.docker.internal`. Use your own node: it is the default. The main network's public entrypoint or archive host cannot keep up with the chain (the loop waits 2 s between posts to it, and a block of today's chain takes 13 or 14 posts at the head, 12 for a missed block read in catch-up); whether your own node keeps up is not measured. See **Keeping up** under [For the owners](#for-the-owners-refresh-node-use-install-logs). |
| Port | 9944, in one place: the `NODE_URL` line of `docker-compose.yml` (that line also takes `NODE_URL` from your shell or from an `.env` file beside it, when set). It takes `host:port` or an http, https, ws or wss address. The service publishes no port. |
| Build downloads | A first build downloads from these hosts, each named with its source (no traffic was captured): the 2 base images from Docker Hub, registry-1.docker.io and production.cloudfront.docker.com, with auth.docker.io for the Docker Hub token, which the build client fetches (`docker` on your host) (`rust` and `python:3.12-slim`, each pinned by its digest in the `Dockerfile`; 1,538.4 MB and 119.5 MB as Docker stores them; receipt 46e0b3430f5b); the build steps' downloads: github.com for the git dependencies (the `git+https://github.com/` source lines of `Cargo.lock`, the first at :916), and index.crates.io and static.crates.io for the crates: cargo's default registry, which no file here sets; the build log names only the crates.io index, not its hosts (J3's cold build on commit 23: 564 download lines; the one host its log names: github.com; receipts 76c7119f47b4 (J3 run 1) and 1adf5a00e19f (its re-gate)). |
| Needs | A Linux host with Docker 20.10 or later (for `host-gateway`) and Compose v2. In J3's cold build on 32 cores, the host's memory in use rose by up to 8,030 MiB above its level before the build, in once-a-second reads (MemTotal minus MemAvailable in `/proc/meminfo`; a spike between two reads is not seen; receipts 76c7119f47b4 (J3 run 1) and 1adf5a00e19f (its re-gate)); the running service is limited to 2 GiB. |
| Run | `docker compose up -d --build`. Use `--build` every time, also after a `git pull`: a plain `docker compose up -d` keeps the image it built before, with the old binary and the old loop. |
| Files | In `./data` beside `docker-compose.yml`, mounted at `/data`: `dtaostats-v2.json` (the new shape: per subnet the 4-week estimated yield `est_yield_w4_pct` and its price impact, no null; see [The v2 file](#the-v2-file-dtaostats-v2json)), `dtaostats.json`, `dtaostats.csv` and `blocks/`. The service runs as uid 1000, gid 1000: run `sudo chown -R 1000:1000 ./data` once after the clone. |
| After the build | The loop sends requests only to `NODE_URL`. The binary has no network code. At start the node must answer within 60 s and serve the first block, else one `ERROR STOP` line names the fix and the service exits (code 2). Later, a lost node gives one `WARN NODE_UNREACHABLE` line, retries with a backoff of at most 60 s, and one `INFO NODE_BACK` line when blocks come again. |
| Forecast | The fast engine at `FORECAST_STEP=1800` blocks per step (the default since this update; it was 360), both scenarios. The build of record (binary `4176e0e1198f`): per-run median 6.393 to 6.396 s an update on one core, max 6.859 s, beside the block reads, and every block's file after the first had a forecast at most 1 block old (87 of 87; 3 runs of 30 blocks on a replay of the recording rec3, no node; receipt 5a2ad2cf1b14); on 2 cores see the table below. An older binary (`23ff59e419bd`, on the 12-12 test box) took about 10.8 s an update on one core (48 forecasts beside the reads: median 10.822 s, max 12.641 s, 2 of 48 over 12 s; a replay of the recording rec2b, no node; receipt 3ee98e2f0223); on that replay a new forecast was ready about every 2 blocks, often 2 or 3 blocks (24 to 36 s) old in a block's file (see **Update frequency** under [For the owners](#for-the-owners-refresh-node-use-install-logs)). The first file waits for the first complete forecast. |
| Verify | `FORECAST_STEP=1 docker compose up -d` runs the exact engine instead: every block through the runtime's whole block hook. `SKIP_WASM_BUILD=1 cargo test --release --locked --test simulate_fast` checks the fast engine at step 1 against the exact engine over 720 blocks, for both scenarios: price drop within 0.05 percentage points, alpha yield within 0.001 % relative. This pins a tolerance, not bytes. |

| Measured | Result |
|---|---|
| Cold build, no cache, base images already pulled | 639.3 s wall on 32 cores (`nproc` 32, cpuset 0-31; `date` read before and after `docker compose build --no-cache`; the 2 base images were pulled before and are not in the 639.3 s, run log cut 01269a2ada64 lines 13-14); peak memory 8,030 MiB above the host's level before the build, the highest of its once-a-second reads (`/proc/meminfo` MemTotal minus MemAvailable); binary `23ff59e419bd`; J3 on commit 23, receipts 76c7119f47b4 (J3 run 1) and 1adf5a00e19f (its re-gate) |
| One forecast update on one core (both scenarios, to 4 weeks, step 1800) | The build of record, binary `4176e0e1198f`: per-run median 6.393 to 6.396 s, max 6.859 s, 0 of 87 over 12 s (all complete forecasts, each run's first one, made before the first file, included); blocks whose file has a forecast at most 1 block old (after the first file): 87 of 87. 3 runs each of 30 blocks, one core (cpuset 2; `auto` runs the two scenarios one after the other there), beside the block reads, against a replay proxy on the host serving the recording rec3 a69d16e8e3f7 as the node (receipt 5a2ad2cf1b14). An older binary, `23ff59e419bd`, on the 12-12 test box: 10.822 s median, 12.641 s max, one core: 48 updates beside the block reads in 3 runs of 30 blocks on a replay of the recording rec2b, no node (each run's first forecast, made before the first file, not counted); 2 of the 48 over 12 s (receipt 3ee98e2f0223); per block in J3, the same binary: `s=` median 1.228 s, max 1.800 s over the 29 blocks after the first, one core (cpuset 2: the override line of J3's run log, cut 01269a2ada64), against a replay proxy on the host serving the recording rec2b 0beb5fdbb99c as the node (receipts 76c7119f47b4 (J3 run 1) and 1adf5a00e19f (its re-gate)). The build of record was not timed in the 12-12 conditions. On one box and recording it ran about 10 to 18 % slower than commit 24's binary, like for like; the cause is not read (commit 24's binary `23ff59e419bd` on the rec3 box: one core median 5.798 s, receipt 9e30b7fd1c93; 2 cores side by side median 3.236 s, commit 24's binary with commit 26's loop, receipt 2040c4c69c17). |
| One forecast update on 2 cores, side by side against one after the other (both scenarios, to 4 weeks, step 1800) | side by side (`FORECAST_PARALLEL=on`, set for these runs): per-run median 3.799 to 3.818 s, max 3.880 s, 0 of 87 over 12 s; one after the other (`off`): per-run median 6.429 to 6.490 s, max 6.697 s, 0 of 87 over 12 s (all complete forecasts, each run's first one, made before the first file, included). Blocks whose file has a forecast at most 1 block old (after the first file): 87 of 87 side by side, 87 of 87 one after the other. 3 runs each of 30 blocks, 2 cores (cpuset 2-3), binary `4176e0e1198f`, beside the block reads, against a replay proxy on the host serving the recording rec3 a69d16e8e3f7 as the node; your own node not measured (receipt 5a2ad2cf1b14). `auto`, the default, picks side by side on 2 or more usable cores by its code and tests; no timed run used `auto` on 2 cores. |
| Start to the first complete file, image already built | 14.0 s from `docker compose up -d` to the first `data/dtaostats.json`, the start line at 2.5 s (each polled about once a second); one core (cpuset 2, run log cut 01269a2ada64), the older binary `23ff59e419bd` (J3 on commit 23); a replay proxy on the host serving the recording rec2b 0beb5fdbb99c as the node; in the loop's own log (its own clock, from its start), the first forecast finished in 11.0 s and the first file was written 11.970 s after the start (loop log lines 4-5, receipt 245d29c2fe12); receipts 76c7119f47b4 (J3 run 1) and 1adf5a00e19f (its re-gate) |
| Exact engine (`FORECAST_STEP=1`), one scenario to 4 weeks | 1 h 46 min (6,375 s; block 9,631,888, the golden-2 fixture, `miners_hold`, on a shared test machine beside three other runs; `miners_sell` was not timed) |
| Step 1800 against step 360, 3 seeds, 2 scenarios, 1 day, 1 week and 4 weeks | NOT MET on the build of record (binary `4176e0e1198f`): 13 of 18 cells pass. All 5 fails are on the gate seed golden1 (block 9,632,036), each on one subnet, SN35, over the bar of 1 percentage point of price drop, the largest 3.515 (`miners_hold`, 1 day); the other two seeds, golden-2 (block 9,631,888) and block 9,650,300, pass 12 of 12, largest price drop gap 0.7355 percentage points (receipt 55639fc54ce9); see [Known limits](#known-limits). An earlier run on the older binary `23ff59e419bd`, with block 9,693,197 as its third seed in place of golden1, met the bar on all 18 cells (receipt 57ce82988dfb) |
| Step 1800 against the exact engine, 1 day | The build of record (binary `4176e0e1198f`): SN58 `miners_sell` price drop 2.887 against 2.879 percent, gap 0.008273 percentage points (bar 0.5): MET (golden1, block 9,632,036; receipt 648e55dd146e). The older binary `23ff59e419bd`: 3.043 against 3.031 percent, gap 0.01184: MET; all 134 subnets, `miners_sell`: price drop gap p90 0.01999, max 2.42 (SN136), alpha yield relative gap p90 0.4319 %, max 4.719 % (SN130) (block 9,693,197; receipt 9c17d6f18d9c) |
| Step 360 against exact, 4 weeks, worst cell (the spec-498 build, fast binary `b86442fee489`, 12-04) | price drop 0.239 percentage points (block 9,650,300, `miners_sell`, 4 weeks, SN57); yield 4.70 % relative (est_yield_pct, block 9,631,888 (golden-2), `miners_sell`, 4 weeks, SN83; 90th percentile 0.491 %) (table under [Fast and exact](#fast-and-exact)) |

## At a glance

More measurements, each with the build and the setup it came from.

| Measured | Result | Scope |
|---|---|---|
| First block file, forecast off | 9.3 s after `docker compose up`, healthy at 11.4 s | Live archive node, image already built; a spec-497 build, before the 12-04 move to spec 498 |
| Node use | 14 HTTP posts on every block (every block of the recording started a forecast, which adds one post), 13 of them to the node (the recording proxy answered the head read itself); about 10.39 MB a block (`MB=` median 10.387, max 10.389) | A recording of 30 consecutive finalized blocks of today's chain from block 9,702,809, read with `MAX_CALLS_PER_BLOCK` 30; the loop's `calls=` and `MB=` lines and the proxy's upstream posts; receipt 0beb5fdbb99c |
| Next block, replayed | all 13 counters equal to the chain's on 46,795 of 46,930 subnet-blocks | 361 consecutive live blocks with a gate block, on the spec-497 chain; a build from before the miner burned change |
| Recorded block pairs | 3 of 3 bit-equal on the 13 counters, all pins held | This version: two spec-497 pairs and one spec-498 pair, each replayed on the 502 runtime with `NATIVE_NODE_SPEC` set to its spec |
| Exact engine against the Python program, nobody sells | yields bit-equal on 126 of 128 subnets at 1 day, 1 week and 4 weeks | Scenario `none`: only by a hand run of the binary's `simulate` (its default scenario) or through `SIM_CMD` set to a command prefix (the loop adds `--scenario none`), never on the loop's defaults; golden block 2; an earlier build (see the cross-check) |
| Tests | 415 tests in 9 suites with the network cut, all pass; 73 Rust tests, all pass | `tests/run.sh <binary>` with binary `4176e0e1198f`; `cargo test` (S6b log 41de833bdcca) |

Not in this version:

- A backtest of the forecast over several days against what the chain did.
- A comparison of the fast forecast with the Python program's forecast.
- A bundled node: the loop reads a full or archive node that you run or can reach.

## What you see, and when

| When | What appears |
|---|---|
| At start | The loop reads the newest finalized block, then runs the first forecast from it before it writes any file, so the first file is complete: every row carries both scenarios at every horizon. The log says `block <H>: computing the forecast before the file (FORECAST_STEP=<k>)`, then `block <H>: the forecast finished in <s> s`. Measured: 14.0 s from `docker compose up -d` to the first `data/dtaostats.json` in J3 on commit 23, the older binary `23ff59e419bd` (the start line at 2.5 s; each polled about once a second; receipts 76c7119f47b4 (J3 run 1) and 1adf5a00e19f (its re-gate); in the loop's own log the first forecast finished in 11.0 s, receipt 245d29c2fe12). If that run fails or passes `SIM_MAX_SECONDS`, the file is written without `sim` (`meta.model_pending` lists `sim`), with one `WARN` line, and the next block that starts a forecast waits for it the same way. |
| Every finalized block the loop reads (the chain makes one about every 12 s; whether the loop keeps up depends on the node: see **Keeping up** under [For the owners](#for-the-owners-refresh-node-use-install-logs)) | A new `blocks/dtaostats-<block>.json`, `dtaostats.json` and `dtaostats.csv`, then `dtaostats-v2.json` once a forecast is carried. Everything that describes the current state (the 14 original keys, `observed`, `next`, the top-level keys, `meta`) is new in each file. |
| After the first complete forecast | A new forecast starts from the block being read when the previous one ends, or from the next block if that block has already passed its start decision; it runs from that block's state, in the background. Block files never wait for it again, only for the one gamma add-on read of a block that starts one. Rows keep the last complete forecast until the next one is complete; `meta.sim_age_blocks` says how old it is. |
| After a restart | The saved complete forecast is published at once if it was made at the same `FORECAST_STEP` and `ROOT_SELL_RULE` and is at most 7,200 blocks old, and the first file does not wait. A saved forecast of another step or rule (for example a fast one when you start the verify mode, `FORECAST_STEP=1`, on the same volume), or one that names no rule (saved before this update), is not carried: the first file waits for a new forecast, with one `INFO` line. |
| With `FORECAST_STEP=1` | The same, with the exact engine. The first file waits for both exact scenarios to 4 weeks, side by side on 2 or more usable cores, else one after the other (`FORECAST_PARALLEL`; one scenario, `miners_hold`, took 1 h 46 min on our test machine; `miners_sell` was not timed). On a new volume the health check fails until that file is written. On a volume with files from an earlier run, the old `dtaostats.json` and `dtaostats.csv` stay the latest files until then, unmarked, and the health check passes until the old `dtaostats.json` is 300 s old. If both together need more than 6 h on your machine, raise `SIM_MAX_SECONDS`. |

## The forecast

With `SIM_CMD` empty (the default) the loop's forecast is `tools/loop/forecast.py`. It runs the
binary's `simulate` twice, from the same block and the same seed: side by side when the container
has 2 or more usable cores, else one after the other (`FORECAST_PARALLEL`, under **Side by side** below):

| In the file | `simulate` scenario | Sales at each epoch drain |
|---|---|---|
| `sim.miners_hold` | `--scenario root` | Root sells its whole root dividend bucket into the subnet's pool, fee-free, as the root claim sells. Validators and miners keep their alpha. |
| `sim.miners_sell` | `--scenario root-miner` | Root sells as above. Then the miners' held alpha is sold as `remove_stake` sells it: one swap with the swap fee, per subnet and drain. Validators keep their alpha. |

In both scenarios the validators keep setting weights: no validator goes inactive (see the activity cutoff
under [What is in the file](#what-is-in-the-file)).

**The sale model as built.** Root's lot is sold fee-free, in chunks (rule 13 under
[Default projection](#default-projection)); in `miners_sell` the miners' lot is one swap with the swap
fee per subnet and drain, after the withheld share is recycled or burned (rule 11). A next step
(B5) sells the miners' lot by the same chunked, fee-free primitive as root's, each on its own
route; it changes the engine, so it needs a new build and is not in this version. Checks of the
model as built, from the G4 runs at step 1800 and on the exact engine (block 9,693,197; the older
binary `23ff59e419bd`, before the root sell rule below; receipt 9c17d6f18d9c), as run totals over
all subnets unless a subnet is named. A check with no field in
the output is stated as a code fact (file, line and test name), not as a measurement. SN58's price
drop in `miners_sell` is at least its drop in `miners_hold` at every horizon checked, 4 of 4 (step
1800: 3.043 against 0.5407 percent at 1 day, 16.87 against 2.584 at 1 week, 36.53 against 3.592 at
4 weeks; exact: 3.031 against 0.5265 at 1 day). Root's alpha sold, on the build of record (binary
`4176e0e1198f`) under the default root sell rule `all` (**Root sell rule** below), on one seed,
golden1 (block 9,632,036): `miners_sell`'s run total is within 2 % of `miners_hold`'s, 0.05613 %
apart at 4 weeks on the fast engine at step 1800 and 0.0005007 % at 1 day on the exact engine; each
of the 6 runs names rule `all` (printed lines, not gated; receipt 648e55dd146e). No miners'
alpha is left unsold in `miners_sell`: 0 lots carried at step 1800 to 4 weeks and on the exact
engine to 1 day, and the exact run ends with 0 alpha unsold (the same on the build of record,
receipt 648e55dd146e). The chain's buys are applied: at step
1800, 29,921 `inject_and_maybe_swap` calls in each scenario: one per subnet for each part of a
step, as a step is cut at the subnet's drain (`meta.fast.inject_calls`; `src/ff.rs` lines 478-486,
185-186); the exact engine has no such field, as it
runs the runtime's whole block hook, `on_initialize`, every block (a code fact: `src/sim.rs` line
1316; the exact engine is the default, at step 1, test `the_fast_engine_is_opt_in_and_only_it_steps`).
No validator basket is filled (a code fact): baskets exist only in the `root-basket` scenario
(`src/sim.rs` lines 181-191), which the fast engine refuses (`src/sim.rs` lines 305-306, the same
test) and the forecast never runs (it runs `root` and `root-miner` only, `tools/loop/forecast.py`
line 42); in both, root's lot is sold at each drain (`src/ff.rs` lines 277-303).

- **Engine.** Both runs use the fast engine at `FORECAST_STEP` blocks per step (default
  1800; 360 before this update). `FORECAST_STEP=1` runs the exact engine: the verify mode.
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
- **Root sell rule.** `ROOT_SELL_RULE` (default `all`) says which root alpha both scenarios sell
  at each drain. `all`: root's alpha dividends whatever the chain's root sell flag (in a block
  with the flag off the chain recycles them; the forecast undoes that recycle and sells them).
  `chain-flag`: only what the chain queues while the flag is on, as on chain. `forecast.py
  --root-sell` gives the rule to both runs (`simulate --root-sell`), and each run's own result must
  name the same rule (`meta.root_sell_rule`), or the forecast fails. The start line prints it
  (`root_sell_rule=`), and the published `meta.forecast` names it (`root_sell_rule`, below).
- **Complete or nothing.** Each run must exit 0 with a complete final file. Only then is one merged
  result written, and only a merged result is published. So every row carries every column, for
  both scenarios, at every horizon (a cell is null only with a `reason`).
- **`meta.forecast`.** `run_id` = `<base block>-<step>-<the first 12 hex of sha256 of the scenario
  names joined by commas>` (the same in every row, file and CSV line of one run), `base_block`
  (= `meta.sim_block`), `step_k`, `mode` (`fast` or `exact`), `seconds` (wall time of the run,
  both scenarios), `scenarios` and `horizons`, then `root_sell_rule` (`all` or `chain-flag`: the
  `ROOT_SELL_RULE` both scenarios sold by; optional, absent in a file from before this key).
- **Yield after the price change.** The last horizon of each scenario adds one key:
  `net_yield_pct` in `miners_hold`, `est_yield_pct` in `miners_sell`, each
  `(100 + observed.yield_per_4week) x (1 - price_drop_pct / 100) - 100`. The observed 4-week yield
  is the row's own, at this file's block; the price drop is the scenario's.
- **`yield_4wpct`.** Filled from the 4-week (201,600-block) cell by one rule:
  `sim.miners_sell.201600.est_yield_pct` (root sells in both scenarios, the miners in
  `miners_sell`). It is null when the row has no such value: no forecast carried, 201600 not the
  last horizon, or a null observed 4-week yield. `meta.model_pending` lists `yield_4wpct` while
  some row has it null. The Python program's two selling settings, `ROOT_SELL` and `MINER_SELL`,
  are not taken (see [The six model settings](#the-six-model-settings)).
- **The CSV.** `dtaostats.csv`, beside `dtaostats.json`, holds the same rows in the same order:
  `netuid`, the 14 original keys, the shared forecast columns, then `block` and `sim.run_id`. The
  forecast columns are named by their JSON path: scenario (`miners_hold`, `miners_sell`) x horizon
  x (`price_drop_pct`, `alpha_yield_pct`), then the last horizon's `net_yield_pct` and
  `est_yield_pct`; 14 columns for three horizons. One column spec serves both files
  (`csv_header` and `sim_columns` in `tools/loop/document.py`). A null is an empty cell.

## Fast and exact

The binary has two forecast engines (`simulate --engine exact|fast`).

- **Exact** (`FORECAST_STEP=1`): every block runs through the runtime's whole block hook
  (System::initialize, SubtensorModule's `on_initialize`, `on_idle`, the end of the block), with
  the named forecast writes under [Default projection](#default-projection). Four weeks are 201,600
  block steps per scenario.
- **Fast** (`src/ff.rs`, the default): the same chain state, stepped k blocks at a time. A step
  ends at every horizon. Per step:
  1. The per-block terms, once, by the chain's own functions: the block emission, its split across
     subnets (the moving-price shares) and each subnet's TAO in, alpha in, alpha out and excess TAO.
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
(registration prices, the basket flush, the root maps), which moves no forecast value.

One more difference, not in `meta.fast.left_out`: the fast engine starts no block, so it has no
block author. The block author's share of the miner sale's alpha fee is burned there, as the chain
burns it for a block with no author; the exact engine pays it to its stand-in author. The tables
below include this difference.

It also has no branch on the epoch consensus: a subnet whose `SubnetEpochConsensus` is Null is
drained by the same rule as a Yuma subnet, so the chain's non-Yuma epoch rules are not modelled
(`meta.fast.left_out` says so too). The Null rows below are the measured cost of that rule. Both
blocks have the same 7 Null-consensus subnets (24, 37, 42, 57, 58, 116, 120); at block 9,631,888
subnet 57 had not started and has no row, so 6 are compared there.

**The step-1 pin.** `tests/simulate_fast.rs` runs both scenarios from the recorded golden-2 block
for 720 blocks with both engines, the fast one at step 1, and requires every cell at 360 and 720
blocks to agree within 0.05 percentage points of price drop and 0.001 % relative alpha yield. This
is a tolerance, not a byte match.

**The default step.** The default is 1800 blocks (it was 360 before this update). The reason is
the block time (12 s): one forecast update at step 1800, both scenarios to 4 weeks, took 11.068 s
median and 12.777 s max on one core in J3 with the older binary `23ff59e419bd` (16 complete
forecasts, 1 of them above 12 s, at 12.777 s; receipt 76c7119f47b4, and 1adf5a00e19f, its re-gate,
for the count); the build of record (binary `4176e0e1198f`) took a per-run median of 6.393 to
6.396 s on one core on another box and recording (receipt 5a2ad2cf1b14; see the first table). At
360 it took about 49 s on an earlier build. What the larger step costs:

- Step 1800 against step 360, on the build of record (binary `4176e0e1198f`): NOT MET, 13 of 18
  cells (3 seeds, 2 scenarios, 1 day, 1 week and 4 weeks; receipt 55639fc54ce9). The bar, in every
  cell: no subnet over 1 percentage point of price drop, the price drop's 90th percentile within 0.5
  percentage points and the alpha yield's within 1 % relative; in each 4-week cell also a yield's
  90th percentile: `net_yield_pct` within 1 % relative in `miners_hold`, the estimated yield
  `est_yield_pct` within 0.5 percentage points in `miners_sell`. All 5 fails are on the gate seed
  golden1 (block 9,632,036), each on one subnet, SN35, over 1 percentage point of price drop:
  `miners_hold` at 1 day, 1 week and 4 weeks (3.515, 2.35 and 1.455) and `miners_sell` at 1 day and
  1 week (2.53 and 1.409). The other two seeds, golden-2 (block 9,631,888) and block 9,650,300, pass
  12 of 12 (largest price drop gap 0.7355 percentage points). See [Known limits](#known-limits).
- The same comparison on the older binary `23ff59e419bd`, with block 9,693,197 as its third seed in
  place of golden1, met that bar on all 18 cells (receipt 57ce82988dfb). To 4 weeks, the
  `miners_sell` estimated yield: per seed, the absolute gap's p90 and max are 0.15 and 0.7809
  percentage points (golden-2, block 9,631,888), 0.1526 and 0.8757 (block 9,650,300), 0.1246 and
  0.6495 (block 9,693,197); the relative gap, printed, not gated (near a yield of 0 any small gap is
  a large relative one): p90 2.78, 2.662 and 2.577 %, max 51.82, 28.8 and 17.87 %; the relative gap
  of `net_yield_pct` in the 3 `miners_hold` cells: p90 0.438, 0.4465 and 0.4639 %.
- Step 1800 against the exact engine, at 1 day: on the build of record, the SN58 `miners_sell`
  price drop is 2.887 percent at step 1800 and 2.879 on the exact engine, a gap of 0.008273
  percentage points (bar 0.5): MET (golden1, block 9,632,036; receipt 648e55dd146e). On the older
  binary `23ff59e419bd`: 3.043 against 3.031, a gap of 0.01184: MET (block 9,693,197; receipt
  9c17d6f18d9c); over all 134 subnets the price drop gap is p90 0.01999 and max 2.42 percentage
  points (SN136) in `miners_sell`, p90 0.01417 and max 1.251 (SN136) in `miners_hold`; the alpha
  yield's relative gap is p90 0.4319 and 0.4309 %, max 4.719 and 4.747 % (SN130).

No 4-week comparison of step 1800 with the exact engine was run on either binary, and the gaps
above are not added together. The older binary's comparisons used seeds that do not reach the fast
forecast's root-only recycle path (`src/ff.rs` lines 604-608); on golden1 the build of record's runs
print `root_only_state` unknown and no root-only subnet (receipt 648e55dd146e). The step error on
that path is not measured.
The tables below are the earlier measurements of step 360 against
the exact engine, on the spec-498 build (fast binary `b86442fee489`, 12-04), with the bar used then:
price drop within 0.5 percentage points at the 90th percentile and 2 percentage points at most,
and yields within 1 % relative at the 90th percentile; 360 passed it in all four cells (two
blocks, two scenarios).

The table compares the fast forecast with the exact engine, subnet by subnet, at 1 day, 1 week and
4 weeks, from two recorded blocks: golden-2 = block 9,631,888 (recorded at spec 497, run on the
spec-498 build's runtime, 12-04) and block 9,650,300 (recorded at spec 498). Each cell is over
every subnet with a forecast (none was left out): max is the largest and p90 the 90th percentile
(nearest rank) of |fast - exact|; "% rel." is |fast - exact| / |exact| x 100. The 4-week yield is
the scenario's own column: `net_yield_pct` for `miners_hold`, `est_yield_pct` for `miners_sell`.

| Block | Scenario | Horizon | Subnets | Price drop, pp: p90 / max (subnet) | Alpha yield, % rel.: p90 / max | 4-week net or est yield, % rel.: p90 / max (subnet) |
|---|---|---|---|---|---|---|
| 9,631,888 (golden-2) | `miners_hold` | 1 day | 128 | 0.000838 / 0.00863 (SN35) | 0.0499 / 1.26 |  |
| 9,631,888 (golden-2) | `miners_hold` | 1 week | 128 | 0.00315 / 0.0529 (SN35) | 0.0471 / 0.377 |  |
| 9,631,888 (golden-2) | `miners_hold` | 4 weeks | 128 | 0.00907 / 0.0888 (SN113) | 0.0349 / 0.17 | 0.071 / 0.385 (SN58) |
| 9,631,888 (golden-2) | `miners_sell` | 1 day | 128 | 0.00136 / 0.00603 (SN35) | 0.0499 / 1.26 |  |
| 9,631,888 (golden-2) | `miners_sell` | 1 week | 128 | 0.00592 / 0.137 (SN35) | 0.0493 / 0.377 |  |
| 9,631,888 (golden-2) | `miners_sell` | 4 weeks | 128 | 0.0346 / 0.148 (SN84) | 0.0624 / 0.282 | 0.491 / 4.70 (SN83) |
| 9,650,300 | `miners_hold` | 1 day | 132 | 0.00114 / 0.00338 (SN78) | 0.0827 / 0.531 |  |
| 9,650,300 | `miners_hold` | 1 week | 132 | 0.00551 / 0.0444 (SN84) | 0.0773 / 0.304 |  |
| 9,650,300 | `miners_hold` | 4 weeks | 132 | 0.00909 / 0.0918 (SN84) | 0.0489 / 0.194 | 0.0823 / 0.441 (SN31) |
| 9,650,300 | `miners_sell` | 1 day | 132 | 0.00219 / 0.00658 (SN132) | 0.0815 / 0.531 |  |
| 9,650,300 | `miners_sell` | 1 week | 132 | 0.00785 / 0.113 (SN35) | 0.0709 / 0.304 |  |
| 9,650,300 | `miners_sell` | 4 weeks | 132 | 0.0348 / 0.239 (SN57) | 0.118 / 0.373 | 0.547 / 4.27 (SN80) |

Worst cell: price drop 0.239 percentage points (block 9,650,300, `miners_sell`, 4 weeks, SN57); yield 4.70 % relative (est_yield_pct, block 9,631,888 (golden-2), `miners_sell`, 4 weeks, SN83; 90th percentile 0.491 %).

The bar limits the 90th percentile of the yield error, not its maximum, so k=360 is not within 1 %
on every subnet: the largest 4-week yield errors are 4.70 % relative on subnet 83 (block
9,631,888, `miners_sell`) and 4.27 % on subnet 80 (block 9,650,300, `miners_sell`).

The Null-consensus subnets, on their own rows:

| Block | Scenario | Null subnets compared | Price drop max, pp: 1 day / 1 week / 4 weeks | Alpha yield max, % rel., 4 weeks | 4-week net or est yield max, % rel. |
|---|---|---|---|---|---|
| 9,631,888 (golden-2) | `miners_hold` | 6 | 0.00236 / 0.0132 / 0.0413 | 0.0109 | 0.385 (SN58) |
| 9,631,888 (golden-2) | `miners_sell` | 6 | 0.0019 / 0.0393 / 0.0279 | 0.0165 | 0.0788 (SN58) |
| 9,650,300 | `miners_hold` | 7 | 0.00231 / 0.0119 / 0.0345 | 0.0778 | 0.177 (SN58) |
| 9,650,300 | `miners_sell` | 7 | 0.00219 / 0.033 / 0.239 | 0.192 | 0.559 (SN57) |

These rows compare the fast engine with the exact one, which runs the chain's own epoch rules, so
they hold the step and the epoch rule together: the two are not measured apart. At step 360
the largest price-drop gap of any subnet, block, scenario and horizon is on a Null subnet
(57, block 9,650,300, `miners_sell`, 4 weeks: 0.239 percentage points), within the bar.

Why the grid read matters: read at each step's first block instead, a forecast from a block off
the grid (golden-2's next block is 89 past a multiple of 360) kept the start value of the gate bar
for the whole run, while the chain moves it every 360 blocks. The 4-week price drop of
`miners_hold` from golden-2 was then up to 0.90 percentage points off the exact engine (90th
percentile 0.19) at both k=360 and k=1800, measured with the build before this fix.

## For the owners: refresh, node use, install, logs

**Update frequency.** The current-state fields refresh with every finalized block the loop reads
(in order; it can fall behind the chain: see **Keeping up** below). The forecast
refreshes when a run ends; the next run starts from the block being read then, or from the next block if
that block has already passed its start decision. One run takes both
scenarios to the largest horizon. With the fast engine at the default step 1800, the build of record
(binary `4176e0e1198f`) took a per-run median of 6.393 to 6.396 s on one core and 3.799 to 3.818 s
on 2 cores side by side, beside the block reads (receipt 5a2ad2cf1b14); an older binary
(`23ff59e419bd`) took about 10.8 s on one core on the 12-12 test box (48 forecasts beside the reads:
median 10.822 s, max 12.641 s, 2 of 48 over 12 s, in 3 replays of the recording under **Node use**,
no node; receipt 3ee98e2f0223; about 49 s at step 360 on an earlier build); with
`FORECAST_STEP=1`, the two scenarios side by side or one after the other as `FORECAST_PARALLEL` says
(`miners_hold` took 1 h 46 min on our test machine).
On the older binary's replay (rec2b), with a block every 12 s, a new forecast was ready about every 2 blocks, so the forecast in a
block's file was often 2 or 3 blocks (24 to 36 s) old (`sim_age` in the block's log line); on the build of record's runs (rec3)
every block's file after the first had a forecast at most 1 block old (87 of 87, one core; receipt 5a2ad2cf1b14). In the recording
itself, where reading a block took about 23.5 s (see **Keeping up**), the forecast in every block's file
after the first was 1 block old (loop log 676b50723cd5).

**A faster or slower refresh.** `FORECAST_STEP` trades time for accuracy: a larger step is faster
and further from the exact engine (see the bar above). `HORIZONS` (default `7200,50400,201600`, in
blocks) sets the horizons; a run goes to the largest one, so leaving out a smaller one saves no
time. `yield_4wpct`, `net_yield_pct` and `est_yield_pct` need 201600 as the last horizon.
`SIM_CMD=off` turns the forecast off.

**Node use.** Only the loop talks to the node; the binary has no network code. Per new block at
the head, with the default batching, the loop sends HTTP posts for the finalized head, the block
information (which also carries the first key pages of the paged maps), the next key pages (one
post a round, for every map whose last page was full, so the longest map sets the count) and
the storage values, all read at that one block hash. In a recording of 30
consecutive finalized blocks of today's chain (receipt 0beb5fdbb99c), that was 14 posts on every
block (every block of the recording started a forecast, which adds one post), 13 of them to the
node (the recording proxy answered the head read itself), and about 10.39 MB a block (the loop's
`calls=` and `MB=` lines; the proxy's upstream posts).
Earlier, on a live node with a spec-497 build and the
forecast off (3 posts per block then), measured over 5 minutes: 3.92 node calls per block (3 per
block plus empty head polls), 0.33 calls/s, with the loop's own 2 s spacing for public hosts;
over one tempo, 0.324 posts/s, every answer HTTP 200, and at least 1.999 s between
posts. A block that starts a forecast
adds one post with one request when it has gamma targets (the gamma add-on). A block starts one
whenever none is running, so when a forecast takes less than a block, every block adds that post.
A poll that finds no new block is one post.
There is no node lock in the code: one loop process sends one post at a time, spaced by
`REQUEST_SPACING`, at most `MAX_CALLS_PER_BLOCK` per block and `MAX_CALLS` per run, and nothing
stops a second loop from reading the same node.

**Keeping up.** The chain makes a block about every 12 s, and the loop reads every finalized block in
order. It keeps up only while reading one block (`read_s` in the log) stays under the block time less
the loop's other work on that block (`compute_s`, median 0.706 s, max 1.379 s on the replay below,
3 runs with the older binary `23ff59e419bd`; loop logs 483d1fe685b5, 2777ecd26c45 and 76ba74005099;
the forecast runs beside it): about 11 s. The read time depends on the node:

- Your own node (the default, no wait between posts): the node's time to answer the block's 12 read
  posts (about 10.4 MB), plus the loop's own share. The loop's own share, measured against an
  instant node (a replay of the recording below, no node and no wait): `read_s` median 0.302 s, max
  0.327 s (3 runs with the older binary `23ff59e419bd`, 29 blocks each after the first; receipt
  3ee98e2f0223).
  The node's share is not measured, so whether your
  own node keeps up is not measured either.
- The main network's public entrypoint or archive host: it cannot keep up. The loop waits 2 s
  between posts to it, and a block of today's chain takes 13 or 14 posts at the head, 12 for a
  missed block read in catch-up, so a block takes at least 24 s, twice the block time.
- The recording of 30 blocks under **Node use** (receipt 0beb5fdbb99c): `read_s` median 23.5 s, of
  which 22.0 s is the recording's own 2 s wait between its 12 read posts. It measures the recorder,
  not a node.

When the loop is slower than the chain, it reads each missed block in order, each at its own hash,
up to `CATCHUP_MAX_BLOCKS` (100) behind; at 24 s a block it falls one more block behind for every
block it reads. Further behind, it jumps to the head with one `WARN`, and the blocks it skipped are
never read. So the newest file can be up to about 20 minutes (100 blocks) old.

On your own node, the loop's own lines show whether it keeps up. Each block's `INFO` line gives `s=`,
the block's whole time, which must stay under 12; for example, a block of the recording above (so its
`read_s` holds the recording's wait):
`INFO block=9702811 rows=134 calls=14 MB=10.387 s=24.408 read_s=23.510 compute_s=0.899 sim_age=1 meter=134/134 flags=sim_finished,sim_started`.
A block read in catch-up has `catch_up` in `flags=`, after one `INFO` line `catching up: blocks <first>
to <last> (<n> blocks) before the head`. A jump is one `WARN` line `gap: blocks <first> to <last> were
not read (<n> blocks, more than CATCHUP_MAX_BLOCKS=100 behind); jumping to block <H>`, and that block's
`flags=` has `gap`. When `<n>` is 1, the text reads `1 block`.

**Install.** `docker compose up -d --build` builds one image from the `Dockerfile`, in two stages from two
base images pinned by digest: `rust` (`rust@sha256:948f9b08a66e...`, the build) and
`python:3.12-slim` (`python:3.12-slim@sha256:5e2bdb1b0d54...`, the image that runs). Compose gives
the image no registry name, so it never pulls it, and a plain `docker compose up -d` reuses the
image it built before: after a `git pull`, add `--build`. `Cargo.toml` pins subtensor's commit
(its `v502` tag); the Substrate crates come from subtensor's own repo at that tag (`Cargo.toml`
lines 26-37); `Cargo.lock` pins every package.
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
**Keeping up** under [For the owners](#for-the-owners-refresh-node-use-install-logs)). The rows marked as
live runs in this README used a remote archive node on earlier builds, with the loop's 2 s spacing; the start-up times on the first screen used a stand-in node on the host.

The log then shows the `start` line, the first forecast's two lines, the `first file written` line
and one line per new finalized block. From J3, the cold run on commit 23
on 2026-12-12 (receipt 76c7119f47b4; it printed 35 of 36 checks PASS: the J3-2 env count was our
check's error, 2 value-less compose names counted as set; the fixed check r6, on the same run's
files, printed `J3 MET 36 of 36 (run 1 j3.txt 76c7119f47b4: 35 PASS + j3 r6 J3-2 re-gate PASS; env mark 7efc07968c54, gates db2c240231c5)` (receipt
1adf5a00e19f)), the node's address replaced by `<node>`:

```text
2026-12-12T04:14:36Z INFO start version=0.1.0 node=<node> spacing_s=0 spec_version=502 bin_sha12=23ff59e419bd out_dir=/data retention_blocks=7200 horizons=7200,50400,201600 sim=on choices=ALPHA_OUT=chain,ALPHA_HELD=site,ALPHA_BURNED=site,ROOT_PROP=site,BURN_PCT=site,YIELD_BASE=site
2026-12-12T04:14:37Z INFO block 9702809: computing the forecast before the file (FORECAST_STEP=1800)
2026-12-12T04:14:48Z INFO block 9702809: the forecast finished in 11.0 s
2026-12-12T04:14:48Z INFO first file written 11.970 s after start (block 9702809)
2026-12-12T04:14:48Z INFO block=9702809 rows=134 calls=14 MB=10.386 s=11.927 read_s=0.246 compute_s=11.681 sim_age=0 meter=- flags=-
2026-12-12T04:14:52Z INFO block=9702810 rows=134 calls=14 MB=10.389 s=1.267 read_s=0.320 compute_s=0.947 sim_age=1 meter=133/134 flags=sim_started
2026-12-12T04:15:03Z INFO block=9702811 rows=134 calls=13 MB=10.371 s=1.565 read_s=0.298 compute_s=1.267 sim_age=2 meter=134/134 flags=-
```

`docker compose ps` shows the service `healthy` after the first file is written.

The files are in `./data` beside `docker-compose.yml`, mounted at `/data` in the container.
`dtaostats.json` and `dtaostats.csv` are the latest block, and `blocks/` keeps the newest 7,200
block files (`dtaostats-<block>.json`); a block the loop skipped has no file. Each file is written
whole under a temporary name, then renamed into place.

## How we check it against the chain

- **The next block.** `next` comes from running subtensor's own block-start code on the finalized
  state of H. Three recorded block pairs from the main network, each a block and its child, are
  replayed by `tests/run.sh <binary>`, comparing raw bytes of the 13 counters (emissions, pending
  payouts, the emission gate bar, moving price and root proportion) and skipping a value that is
  absent or zero on both sides:
  - golden1 (block 9,632,036) and golden2 (block 9,631,888), recorded at spec 497: this build
    replays them with `NATIVE_NODE_SPEC=497`, so its spec-502 runtime runs on their state; all 128
    subnets that receive emissions are bit-equal, and every pin holds (the candidate's bytes, the
    emission terms and the runtime log);
  - golden498 (block 9,650,300), recorded at spec 498 and replayed the same way with
    `NATIVE_NODE_SPEC=498`: 132 of 132 subnets bit-equal.

  No epoch drained in any of the three child blocks (drained 0), so the pairs do not test the
  drain rules. `tools/verify/verify.py` prints one `WARN` line for golden498: its emit and drain
  rules were written from the spec-497 source, and a person compares them with the 498 source.
  The golden498 fixture records the node it was read from as `archive-node-redacted`. The replay
  uses the parent's stored price feed and a fixed stand-in block author.
- **Every live block.** For consecutive blocks the loop processes, the meter compares the 13
  counters predicted at the earlier block with the values the finalized child holds, which can
  include later writes in that block. There is no comparison for the first block processed, after a
  gap, or when the parent hash differs. The result is in `meta.native_meter`, running totals in
  `meta.native_meter_total`, and the log line shows `meter=<subnets equal>/<subnets compared>`.
  On the spec-497 chain, with a spec-497 build and the forecast off: in a 5-minute live run the
  meter matched all 13 counters (its 12 own and the shared gate bar) on 3,112 of 3,120
  subnet-blocks (37,456 of 37,464 distinct values: 12 per subnet and the gate bar once per block);
  the 8 unequal values were all `RootProp` on the subnet whose epoch ran in that block, where the
  epoch payout needs neuron state the light seed does not hold (at most 1.25e-4 relative). Over
  one tempo, 361 consecutive live blocks (9,638,259 to 9,638,619, including the gate block
  9,638,280; built before the miner burned change), the meter matched all 13 counters on 46,795 of
  46,930 subnet-blocks. All 135 unequal values were `RootProp`: 131 on the subnet whose epoch ran
  in that block (at most 1.37e-4 relative) and 4 on subnets without an epoch in that block (at
  most 3.7e-7 relative, cause not established). The window held an epoch for 127 of the 130
  subnets. No live meter run has been made on a chain past spec 497 yet (as of 12-11).

The forecast (`sim`) is a model, not a measurement, and no backtest has checked it yet.
[docs/design.md](docs/design.md) says what it assumes, what "exact" covers and how restarts work.

## Cross-check with the Python program

This cross-check is of the exact engine, scenario `none` (nobody sells), on an earlier build. The
loop no longer runs `none`. The fast forecast has not been compared with the Python program's
forecast; of the two selling scenarios, only `miners_hold` was, over 1 day, on an earlier build
(at the end of this section).

The Python program forecasts the same case, nobody sells, with its own code. Both forecasts ran
four weeks from golden block 2 (the recorded fixture, block 9,631,888), scenario `none`, and were
compared subnet by subnet at each horizon. Integers must be equal; `alpha_yield_pct` must agree to
a relative 1e-13, and `price_drop_pct`, which can be close to 0, to 1e-13 percentage points plus a
relative 1e-13.

The start values, the opening staked alpha base and the start price bits, are equal on all 128
subnets. Each cell below gives the subnets equal within the tolerance, of 128, with the bit-equal
ones in brackets, then the largest difference: relative for the yield, as a fraction of the end
price for the price drop.

| Horizon | Yield | Price drop |
|---|---|---|
| 1 day | 126 (126), max rel 1.8e-4 | 128 (28), max 1.9e-16 of the end price |
| 1 week | 126 (126), max rel 1.3e-3 | 128 (32), max 2.1e-16 |
| 4 weeks | 126 (126), max rel 4.5e-3 | 128 (33), max 2.0e-16 |

On every subnet but 74 and 90 the yields are bit-equal at all three horizons, and so is the drained
validator alpha A. The largest price-drop difference is 1.7e-14 percentage points. Subnets 74 and
90 differ by up to 0.45 % in the 4-week yield (below). This program's yield is 100 x A / S0, where
A is the validator alpha that the pinned runtime's own block code drains over 201,600 blocks with no
transactions, under the assumptions below, and S0 is the same start-block formula in both programs.
So the agreement tests the drained amounts, not the yield formula, and it does not cover
`yield_4wpct` or the per-block share, gate and `yield_per_*` fields.

The one difference is on subnets 74 and 90. They are the only subnets in the start state that
recycle the withheld miner share (`RecycleOrBurn` set to recycle) and have a positive miner burned
ratio. This program recycles that share as the chain does (`coinbase/run_coinbase.rs` lines
840-847, `coinbase/alpha.rs` lines 39-49); the compare found that the Python program burns it.

To reproduce, run both forecasts from golden block 2, then compare the cells `sim.none.<h>` per
subnet at each horizon, with the tolerances above:

```sh
# This program:
dtaostats-native-s3 simulate <seed.json> <decls.txt> <out_dir> --label golden2 --blocks 201600 \
  --horizons 7200,50400,201600 --scenario none --oracle maintained --corrections on
# The Python program, from its own checkout (it reads golden block 2 from its recorded node):
python tools/cross_check.py --out <out_dir> --horizons 7200,50400,201600
```

The figures above came from a build with the miner burned change, made before its merge into this
version (binary sha12 `1f4b60ea7453`); they were not re-run on the build of this version.
Its seed was `tests/fixtures/golden2/seed-9631888.json` with the `kv` of
`tests/fixtures/gamma/golden2-gamma-9631888-arch.json` merged in, as the loop merges the add-on
(`tools/loop/gamma.py`, `merged`; our file had sha12 `7daa48f67ff7`), and its decls were
`tests/fixtures/golden2/decls.txt`. `<out_dir>` must exist.

One selling scenario was also compared, on an earlier build: over 1 day from block 9,635,978, the
exact engine's `root` scenario (the loop's `miners_hold`) agreed with the Python program's root
mode within 1 % on all 129 subnets in price drop, alpha yield and net yield (median ratio 1.0),
and the root sales took in 0.1187 TAO per block in both.

This shows where the two programs agree and why they differ; whether the model is right is for
the backtest (see Next steps).

### Against a published runtime reference

From the build this repository had before the 12-04 move to runtime 498 (spec 497); not re-run on this
version. Against a published runtime reference at block 9,635,978, scenario `none`, with both put on the
same all-staked yield base. The 1-day and 1-week counts are the same for both programs; the 4-week
figures are from the Python program's run, which this program's exact engine matches except on
subnets 74 and 90 (below).

- 1 day: median ratio 1.002; both programs are within 1 % on 118 of 129 subnets. 6 of the 11
  subnets outside 1 % are outside it for every other implementation in that comparison too.
- 1 week: this program's yield has median ratio 1.004 and 88 of 129 subnets within 1 %. The gap
  grows with how fast a subnet's stake grows, up to +46 % on young subnets (78, 130 and 7), because
  this program's yield divides by the stake at the start block and the reference by the growing
  stake.
- 4 weeks (201,600 blocks): the yield is within 5 % of the reference on 99 of 129 subnets and within
  1 % on 42, median ratio 1.013. Most of the excess is stake growth after the start block, which the
  fixed start-block divisor does not follow. With nobody trading, the 4-week price drop is within
  1 % on 104 of 129 subnets, median ratio 1.007, and within 1 % of two other public
  implementations on 128 of 129.

In that comparison the two programs' 4-week yields differ by 3.10e-2 percentage points on subnet 90
(4.7e-3 relative) and by 2.78e-3 percentage points on subnet 74; every other subnet is within 2.3e-9
relative.

## What is in the file

Each subnet is one row, `sn<netuid>`, in ascending `price`. Amounts in the 14 original keys are in
TAO or alpha (rao / 10^9); a ratio that is undefined on a row is 0.0 there, as in today's file, and
the loop names it in one `WARN` line and in `meta.native_null_reasons`. The Python program's
fifteenth key, `tao_dereg_excess`, is not written: no chain rule defines a deregistration excess,
so the key is left out rather than written as a guess.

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
| `yield_4wpct` | The forecast's 4-week yield after the price change: `sim.miners_sell.201600.est_yield_pct` (see [The forecast](#the-forecast)); the same value as `est_yield_w4_pct` in `dtaostats-v2.json` |
| `burnpct` | A miner share x `MinerBurned` (setting `BURN_PCT`) |
| `observed` | The pool and subnet at block H: raw rao amounts and fixed-point bits as decimal strings (`*_rao`, `*_bits`), values made from them, and the emission terms of H+1 listed below the table. A value the build does not compute or could not check is null, with its reason in `meta.native_null_reasons.observed`. |
| `drain_note` | On every subnet whose epoch consensus is Null, the warning that a drain goes to miners, not validators, if no UID holds stake; null on the others |
| `next` | The 12 per-subnet counters after the next block's start hook, including any epoch payout in it, as decimal strings |
| `sim.miners_hold.<h>`, `sim.miners_sell.<h>` | The forecast's `price_drop_pct` and `alpha_yield_pct` at horizon `<h>` (a block count as text: `7200`, `50400`, `201600` by default); the last horizon adds `net_yield_pct` (`miners_hold`) or `est_yield_pct` (`miners_sell`). A null value has a `reason`. Absent until the first forecast result exists. |
| top level | `emission_per_block`, `chain_buy_per_block` and `tao_injected_per_block` (the official page's top line), `dereg_next` and `totals`; `totals` holds the Python program's three sums and this program's own raw numbers, which were top-level keys up to commit 35: `emission_gate_bar` (and `_bits`), `emission_bar_rank`, `block_emission` (and `_rao`); `next` holds the gate bar of H+1; `meta` says how the file was made, with the forecast's start block (`sim_block`), its age (`sim_age_blocks`), `forecast` (above), the settings in force (`choices`) and the stale fields |

`meta.model_pending` names what this program does not model: `sell_scenario` always (the shared
schema's fixed object, written as the Python program writes it), `totals.root_sell_tao_per_block`
(null), `yield_4wpct` while some row has it null, and `sim` while no forecast is carried.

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

When a check or guard fails, the field is null and `meta.native_null_reasons.observed` gives the
reason; the yields are also null on a row whose S0 is not above 0. A row with a zero demand share
has no gate keys, as in the Python program's file; in a block whose gate bar is 0 the gate keys are
null, with that reason.

Definitions that differ between teams, and this program's choice:

- **Yield base.** `alpha_yield_pct` divides by the opening staked alpha base: `SubnetAlphaOut` less
  protocol alpha, burned alpha, the five pending amounts and the unconverted gamma the subnet owes,
  at the start block. `YIELD_BASE` is recorded only; it sets the base of the Python program's CSV
  yield columns, which this file does not have.
- **Which miners sell.** `miners_hold`: none. `miners_sell`: all of them, at each drain: the
  miners' alpha held after the withheld share, as one unstake per subnet and drain (one swap with
  the swap fee). There is no split between individual miners.
- **Root-sell timing.** In both scenarios the root dividend bucket is sold at each drain, whole,
  through the runtime's own fee-free root-claim sale, as the Python program's root mode does; no
  hotkey's root stake changes. The binary's other scenarios hold it (`none`) or pay it into baskets
  (`root-basket`); the loop runs neither.
- **Shares frozen or moving.** Moving: the exact engine runs the runtime every block, and the fast
  engine recomputes moving prices, emission shares and the root proportion once per step by the
  chain's own code and its closed form.
- **The recycle rule.** The runtime's own: while the moving prices of the subnets that receive
  emissions sum to more than 1, root alpha accrues as pending root dividends; at 1 or less it is
  recycled.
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
- **Root-only subnets** (4b). Subtensor 502 recycles the whole validator alpha of a subnet whose
  epoch is root-only (`coinbase/run_coinbase.rs` lines 970-982 at v502). The rule: a netuid is
  root-only when, at its last epoch as the seed stores it, `AlphaDividendsPerSubnet(netuid, *)` sums
  to 0 and `RootAlphaDividendsPerSubnet(netuid, *)` sums above 0; its four observed yields are 0, the
  fast engine recycles its validator alpha at each drain (the exact engine does not), and
  `meta.root_only` lists it. The first miss: a root-earned child take is merged into the alpha dividend
  (lines 880, 888), so a root-only subnet with one reads not root-only and its yield stays too high.
  The second miss: in a root-only epoch whose incentive sum is 0, subtensor 502 also recycles the
  miners' (server) pending alpha (lines 961-966 and 980-981); the fast engine keeps it as the
  miners' alpha, so on such a subnet `miners_sell`'s price drop reads too high. A rare false flag:
  the alpha map holds only nominator shares above 0 after the take, so an epoch whose alpha
  dividends all round down to 0 after the take, with a root share, reads root-only although the
  chain does not treat it so; it needs a very small alpha stake.
  The assumption: the last epoch's state holds over the forecast. The rule is read only when the
  seed marks both maps as read in full (its `paged_prefixes`, written by the seeder and the recorder
  after paging each map to a short page). A seed recorded before 4b has no mark. The loop's seeder
  leaves both maps out of the mark at a block of another runtime spec than this build's (a later
  runtime may move or rename a map) or when `AlphaDividendsPerSubnet` holds no key: then
  `meta.root_only.state` is `unknown` and the numbers are as before. A known limit: a node that ends
  a key page early (fewer than 1000 keys before the end of a map) cuts the map with no sign, and the
  map then reads as complete; every paged map shares that rule. The reason text for `unknown` in
  the output (`ROOT_ONLY_UNKNOWN`, `src/terms.rs` line 359) is older than these rules: where it
  says that a map that is missing or cut short is not marked, the rules above hold instead (a page
  the node cuts short reads as the map's end, and the seeder's two rules are further causes of
  `unknown`).

Legacy columns. At its default settings the Python program's price-drop columns and its net yield
use its `root` scenario, and `yield_4wpct` and its estimated yield use `root_miner`. Here the same
quantities, as the shared format defines them, are `sim.miners_hold.<h>.price_drop_pct`,
`sim.miners_hold.201600.net_yield_pct` and `sim.miners_sell.201600.est_yield_pct`, and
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
| `net_yield_per_4week` | `sim.miners_hold.201600.net_yield_pct` |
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
- No null and no key that starts with a digit. Where `dtaostats.json` has a null, the v2 row holds
  the value of the rule that covers it and names the rule in `flags`: `no_price` (a start price of 0
  or below: price drop 0), `no_stake_base` (an alpha base not above 0: that cell's alpha yield, or
  the row's observed yield, 0), `not_emitting` (the forecast has no result for the subnet: zeros).
  A subnet that has not started has no row in `dtaostats.json`;
  in the v2 file it gets a row of zeros, its site keys 0 too, flagged `not_emitting`, so the v2 file
  can list more subnets than `dtaostats.json`.
- A subnet whose numbers have no defined value is left out of `subnets` and named in `omitted` with
  one reason word, never guessed: `dissolving` (a price drop null with a start price above 0: no pool
  price at that horizon), `vanished` (the same with no start price: the subnet left the price table)
  or `no_terms_row` (an observed yield null because the step's emission-terms file has no row for
  the subnet). A terms file that fails as a whole (none, or a bad file) is not a row case: the
  block is refused, as in the next item.
- Any other null, a value that is not a finite number, or a key that does not match: the file is not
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

`dtaostats.json` keeps its shape (less `tao_dereg_excess`), with a null only where a reason is named.

## Default projection

Both forecast scenarios run subtensor's own code on the selected starting storage. Nobody stakes,
unstakes, swaps or calls `claim_root`; the only sales are the scenario's (above). The loop runs
them with the start block's price feed kept up and with the epoch corrections below. The chain's
own trades still run: the protocol's buy with any excess TAO each block
(`coinbase/run_coinbase.rs` lines 117-141), and gamma conversion at an epoch, which sells and buys
through the pools (`subnets/gamma.rs` lines 280-315). The exact engine also runs queued clean-up
work already in storage.

- A subnet's root alpha accrues as pending root dividends while the total moving price of the
  subnets that receive emissions is above 1, and is recycled otherwise (`coinbase/run_coinbase.rs`
  lines 398-406; the price test is at lines 581-590).
- On the chain, a root dividend goes to the validator's basket and is sold when a staker calls
  `claim_root`; the sale is recorded in `SubnetRootSellTao` (`staking/claim_root.rs` lines
  908-911). The forecast sells the whole root bucket at each drain instead, as that claim sells: an
  upper bound on root sales.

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
    the chain's recycle of the root amount is undone exactly. A run that cannot find that recycle
    as one exact write fails its checks.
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
| `REQUEST_SPACING` | `0` | Minimum seconds between two HTTP posts. Against the main network's public entrypoint or archive host, a lower value is raised to 2 s, with one `WARN` line. A block of today's chain takes 13 or 14 posts at the head, 12 for a missed block read in catch-up, so there the loop needs at least 24 s a block and falls behind the chain (see **Keeping up** under [For the owners](#for-the-owners-refresh-node-use-install-logs)). |
| `RETENTION_BLOCKS` | `7200` | Keep this many block files, the newest; older ones are removed. |
| `HORIZONS` | `7200,50400,201600` | Forecast horizons in blocks (1 day, 1 week, 4 weeks), positive and strictly increasing. The forecast runs to the largest one, and takes each as a 32-bit block count: the start block plus the largest horizon must stay below 2^32. `yield_4wpct` needs 201600 as the last one. |
| `OUT_DIR` | `/data` | Where every file goes, temporary files included. Under Compose keep `/data` or a folder in it: the root filesystem is read-only and only `/data` is kept. The health check reads `OUT_DIR` as given, so do not set it to spaces only. |
| `BIN` | `/usr/local/bin/dtaostats-native-s3` | The native binary. The image and compose set `/app/bin/dtaostats-native-s3`. |
| `SIM_CMD` | empty | Empty: the forecast, both scenarios (`tools/loop/forecast.py`). `off`: no forecast and no read for it. Any other value: that command prefix is run instead, with the arguments of one `simulate` run and `--scenario none` (for tests and checks; no `meta.forecast`). |
| `FORECAST_STEP` | `1800` | The forecast's step in blocks: the fast engine at that step. `1` = the exact engine, the verify mode. 1800 since this update (360 before); the reason and the cost are under [Fast and exact](#fast-and-exact). |
| `FORECAST_PARALLEL` | `auto` | How the forecast runs its two scenarios. `auto`: side by side when the container has 2 or more usable cores (the CPUs it may run on, capped by its CPU quota), else one after the other. `on`: always side by side. `off`: always one after the other. Any other value stops the start with one `BAD_SETTING` line. See **Side by side** under [The forecast](#the-forecast). |
| `ROOT_SELL_RULE` | `all` | Which root alpha the forecast's two scenarios sell at each drain. `all`: root's alpha dividends whatever the chain's root sell flag. `chain-flag`: only what the chain queues while that flag is on, as on chain. Given to the forecast only (`forecast.py --root-sell`), never to a `SIM_CMD` that is not the forecast. Any other value stops the start with one `BAD_SETTING` line. Not one of the removed `ROOT_SELL` and `MINER_SELL`. See **Root sell rule** under [The forecast](#the-forecast). |
| `SIM_MAX_SECONDS` | `21600` | A forecast run (both scenarios) found still going after this many seconds is stopped and counts as failed. |
| `POLL_SECONDS` | `3` | Seconds to wait before reading the finalized head again when there was no new block; after a written block the loop reads again at once. |
| `MAX_CALLS_PER_BLOCK` | `30` | HTTP posts allowed for one block. The default is twice the most posts one block took in the probe and the recording of today's chain, rounded up to the next 10 (the probe rec2a: 14, its RECSUM line on recording 4f7ea1067f74; the recording rec2b: 14, its RECSUM line on recording 0beb5fdbb99c): a block of today's chain needs more posts than before, because the root-only rule pages two dividend maps of several thousand keys each. A block that needs more is skipped, with one line that names this setting, its value and the fix: a `WARN` line `<what>: call cap <N> reached; the block is skipped: MAX_CALLS_PER_BLOCK is <N>, raise it`, where `<what>` names the read, for example `the seed of block <B>`. If only the gamma add-on read hits the cap, the block file is still written and the forecast starts without the add-on. |
| `CATCHUP_MAX_BLOCKS` | `100` | Missed blocks up to this distance are read in order, each at its own hash; further behind, the loop jumps to the head with one `WARN`. 0 and 1 always jump. |
| `BATCH_REQUESTS` | `32` | At most this many JSON-RPC requests in one storage post or key-page post. The block-information post is always one post: 11 requests with today's item list (6 fixed reads, the Lending read and the first key page of each of the 4 paged maps), 12 when it also asks for the next block's hash. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARN` or `ERROR`. |
| `MAX_BLOCKS` | `0` | Stop after this many block files; 0 = no limit. Under Compose the restart policy starts the loop again, so this is for runs by hand. |
| `MAX_CALLS` | `0` | A cap on the HTTP posts of the whole run; the loop stops before passing it (exit code 4). 0 = no limit. Under Compose the restart policy starts the loop again, so this is for runs by hand. |

Run by hand (`python3 tools/loop/loop.py`), `--max-blocks`, `--max-calls` and `--no-sim` win over
the environment. `CARGO_JOBS`, set in the shell, limits the parallel compile jobs of the build.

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
| One block at the head | 14 posts on every block of the recording, each of which started a forecast: 2 + R + S + 1, the 1 being the gamma post (below); a block that starts none takes 2 + R + S = 13. Of the 14, 13 reached the node (the recording proxy answered the head read itself); about 10.39 MB received (`MB=` median 10.387, max 10.389) | The recording above, 30 blocks (receipt 0beb5fdbb99c). From the code: 2 + R + S posts: the head read, the block information (12 requests, with the next block's hash), R key-page posts and S storage posts. R = the pages of the longest paged map, less 1; S = ceil(ceil(K / 500) / 32) for K storage keys (500 keys a request; 32 requests a post, the `BATCH_REQUESTS` default); today R = 9 (`AlphaDividendsPerSubnet`, 9,096 keys in 10 pages) and S = 2 (the recording's `calls=` 14, less 2, R and the gamma post) |
| The first block after a start | 2 + R + S posts; the block information has 11 requests (no request for a block hash yet) | From the code: the same reads as at the head |
| A missed block within the catch-up limit | 1 + R + S posts (no head read); the block information asks for the next block's hash (12 requests; 11 for the last missed block); 1 more post of 1 request only when the block's own hash was not carried | From the code: each block read at its own hash; the first missed block's hash comes in the head's block-information post |
| A block that starts a forecast | one more post with one request | From the code: the gamma add-on, when the start state has gamma targets |
| A poll with no new block | 1 post | From the code: the finalized head read again |
| One forecast, fast engine, default step (1800) | The build of record: per-run median 6.393 to 6.396 s, max 6.859 s; 87 forecasts in 3 runs (the first ones included), 0 over 12 s; blocks with a forecast at most 1 block old: 87 of 87 (receipt 5a2ad2cf1b14). An older binary (`23ff59e419bd`, 12-12 test box): 10.822 s median, 12.641 s max; 48 forecasts beside the block reads in 3 runs, 2 over 12 s (receipt 3ee98e2f0223) | Both scenarios to 4 weeks, one core, beside the block reads, on a replay of a recording (no node): the build of record, binary `4176e0e1198f`, cpuset 2, rec3; the older binary, rec2b |
| One forecast, fast engine, default step (1800), 2 cores | side by side (`on`): per-run median 3.799 to 3.818 s, max 3.880 s; one after the other (`off`): per-run median 6.429 to 6.490 s, max 6.697 s; 87 and 87 forecasts in 3 runs each (the first ones included), 0 and 0 over 12 s; blocks with a forecast at most 1 block old: 87 of 87 and 87 of 87; your own node not measured (receipt 5a2ad2cf1b14) | Both scenarios to 4 weeks, 2 cores (cpuset 2-3), beside the block reads, on a replay of the recording rec3 (no node); binary `4176e0e1198f` |
| One forecast, exact engine | 1 h 46 min for `miners_hold` (6,375 s); `miners_sell` not timed | `FORECAST_STEP=1`, golden-2 `miners_hold` to 4 weeks, a shared test machine |
| Exact engine, scenario `none`, to each horizon | 1 day: 3.5 min; 1 week: 27.3 min; 4 weeks: 2.2 h (7,894 s); peak memory 158.9 MiB | One run from recorded block 9,635,978, one core of a shared machine, a build from before the miner burned change (binary sha12 `275012d070e7`); scenario `none` runs only by a hand run of the binary's `simulate` (its default scenario) or through `SIM_CMD` set to a command prefix (the loop adds `--scenario none`), never on the loop's defaults |

Compose limits the service's memory to `2g`; the in-memory `/tmp` can use `256m` of it. The
container runs as a non-root user, with a read-only root filesystem, no capabilities and no new
privileges; the loop writes only to `/data` (and the in-memory `/tmp`).

## Why our numbers differ

For the 14 original keys at the default settings, this program ports the Python program's
formulas, and `yield_4wpct` comes from this program's own forecast. For the native keys:

| Key | How to read the native value |
|---|---|
| `next` | Balances after the next block's start hook, including any epoch payout. A pending balance can shrink on a block that also accrues new emissions. |
| `sim.<scenario>.<horizon>.alpha_yield_pct` | Validator alpha drained during the horizon, as a percentage of the opening staked alpha base. The site's four-week alpha yield is 28 times its opening day rate; the native four-week value follows the simulated epochs. |
| `sim.<scenario>.<horizon>.price_drop_pct` | The fall of the pool's spot price, in percent; a negative drop is a rise. Both scenarios sell all root alpha credited at each drain, an upper bound on root sales; `miners_sell` adds every miner's sale. Protocol buys and gamma conversions also move the price. |
| `drain_note` | Set on every subnet with Null epoch consensus: there, if no UID holds stake, the drain goes to miners. The note does not check the stake itself. This matters when a drained balance is read as validator yield. |

A worked example, from a saved 720-block exact forecast, scenario `none`, that starts at block
9,631,888, for subnet 17:

- `alpha_yield_pct`: the opening staked base is 2,323,145,544,962,832 rao (`SubnetAlphaOut`
  2,956,684,214,504,077 less protocol alpha, burned alpha and the five pending amounts; this
  subnet owes no unconverted gamma). Two
  validator drains in the 720 blocks total 256,177,146,779 rao, and 100 x 256,177,146,779 /
  2,323,145,544,962,832 = 0.011027 %, the value in `sim.none.720.alpha_yield_pct`.
- `price_drop_pct`: the pool's spot price (its TAO and alpha reserves, weighted by the pool's weight,
  close to 0.5) goes from 0.0057136275 to 0.0057143148 TAO per alpha, so 100 x (1 - 0.0057143148 /
  0.0057136275) = -0.0120 %, the value in `sim.none.720.price_drop_pct`.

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
| `tools/verify/verify.py` | The offline check of a replayed block against the chain's record, on the 13 counters | the emit-set and drained-set rules (`coinbase/subnet_emissions.rs`, `coinbase/run_coinbase.rs`), written from the spec-497 source; `tools/bump.sh` lists the lines that name the spec |
| `src/terms.rs` | The emission terms of H+1, from the runtime's public functions | `mod port`: a line-for-line port of the private share and gate code (`coinbase/subnet_emissions.rs`) |
| `src/sim.rs` | The exact engine: the whole block hook every block, the forecast corrections and the root and miner sales | the miner sale's author fee settlement (`settle_alpha_fee_to_author`); the root sale's credit of the root reserves (`SubnetRootSellTao`, root's `SubnetTAO` and `SubnetAlphaOut`, `TotalStake`); the drain corrections: the undo of the root recycle and the `MinerBurned` write |
| `src/ff.rs` | The fast engine: the chain's coinbase pieces once per step | the alpha-out split of `emit_to_subnets` (`coinbase/run_coinbase.rs` lines 289-410); the epoch bookkeeping writes (`LastEpochBlock`, `LastMechansimStepBlock`, `PendingEpochAt`, `BlocksSinceLastStep`); the root sale's credit of the root reserves (the same writes as in `src/sim.rs`); the gamma conversion (`subnets/gamma.rs`); the gate bar's grid read; the closed-form moving price (`staking/stake_utils.rs`); the recycle of a root-only epoch's validator alpha (`distribute_emission`, `coinbase/run_coinbase.rs` lines 980-981) |

**The bump.** `tools/bump.sh` moves this crate to a new subtensor release, and
`tools/drill/version-change.sh` rehearses what the service does when the node moves first.

```sh
tools/bump.sh <subtensor commit, 40 hex>                      # fetches that one commit: needs the network
tools/bump.sh <subtensor commit> --src <local subtensor clone>  # reads your clone, never fetches into it
tools/bump.sh <subtensor commit> --src <clone> --offline      # containers with no network, cargo offline
tools/bump.sh <runtime spec N, e.g. 502>                      # subtensor's tag vN: needs the network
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
  and the runtime and pallet sources at that commit, and the new runtime's spec version. It names
  the source subtensor's `Cargo.lock` gives each crate we vendor (`vendor/<name>/VENDORED.md`, its
  `lock source:` line), and stops if that source changed or the crate is gone.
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
  Our own `[patch]` for `vendor/safe-bigmath` sits above them and stays as it is.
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
  the exact engine, both scenarios, 720 blocks from golden-2, and its gate bar reads
  (`tests/simulate_fast.rs`); the scenario and refusal tests.
- When the spec changed: record a new pair at a block of the new spec with
  `tools/bump/record-golden.sh` on your own node, then run both again.
- At each spec move: check the Lending pallet's name and its 4 items (3 switches and
  `TotalPositions`), which the loop reads at every block (see [Known limits](#known-limits)).

The pins reach only as far as the recorded blocks and the 720-block comparison: no recorded pair
has an epoch drain. Review the rebuilt code in the table above against the new source.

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
and with a binary also the three recorded pairs: 9 suites and 415 tests. The binary can be the
image's (`/app/bin/dtaostats-native-s3`) copied out, or one built on the host. Without a binary the recorded pairs and the tests that run the
binary are skipped. The terms suite's comparison with the Python program's golden-2 file runs only
when `P2_GOLDEN2_JSON` names that file. The Rust tests run separately: 73 with `cargo test` (54 unit
tests; in `tests/`, 3 for the fast engine, 10 refusals, 3 for the root scenarios, 1 for the basket
scenario and 2 for the root sell flag off); they need the Rust toolchain of the pinned build image and the network for the
crates. `SKIP_WASM_BUILD=1` skips the runtime's WebAssembly blob, which the binary does
not use, as the Dockerfile and `tools/bump.sh` do. The drill above runs against a prebuilt image.
The stand-in never renews the TAO/USD price feed, so on it a forecast refuses to start once the
recorded feed is older than the chain's limit of 300 blocks; the drill stays shorter than that.

## Dependencies

The binary links subtensor (no patches inside it). Its Substrate crates come from subtensor's own
repo at its `v502` tag (`Cargo.toml` lines 26-37), with the `[patch]` entries of subtensor's
`Cargo.toml` that our graph uses; `Cargo.lock` pins every package. Beyond subtensor's crates,
`Cargo.toml` names 6 crates: `parity-scale-codec`,
`scale-info`, `substrate-fixed`, `serde_json`, `hex` and `log`. The loop adds 0 packages. The
Dockerfile fetches the locked crates in its only download step, builds offline and copies the
binary into a Python image. Both base images are pinned by digest. The loop and its health check use
only the Python standard library; the image adds to the Python base image only the user
`dtaostats` (uid 1000, gid 1000), the binary and the loop's own files.

vendor/safe-bigmath = upstream c37eadb + 3 exact speed patches + a test-only check block (bit-identical by test); MIT as declared upstream, see vendor/safe-bigmath/VENDORED.md

## Known limits

- The container has its own network and reaches the node through `host.docker.internal`, so the
  node's RPC port must listen beyond 127.0.0.1. Inside the container `unshare -rn` is not
  permitted (no capabilities), so the replay and the forecast run without a network namespace of
  their own; the binary has no network code, and one `INFO` line at start says so. The test suites
  run with the network cut on the host.
- The fast engine has no consensus branch and no per-block epoch cap (see
  [Fast and exact](#fast-and-exact)); the Null-consensus rows show the cost. Its gamma conversion
  leaves out the sale floor, the purchase ceiling and the author fee settlement.
- The step-1 pin is a tolerance (0.05 percentage points, 0.001 % relative), not a byte match.
- Step 1800 vs step 360: within 1 percentage point on blocks 9,631,888 and 9,650,300. On golden1,
  one subnet (SN35), caught 148 blocks after a 71 % price crash, moves up to 3.5 percentage points
  in `miners_hold` at 1 day, fading to 1.5 at 4 weeks. A smaller step would fix it only near 720, at
  about 2.4x the run time (one-core forecast about 26 s against the 12 s budget: 2.4 x the older binary's 10.8 s on the 12-12 box, not timed). A diagnostic sweep
  (not of record) on that seed gives 2.596 / 1.646 / 0.8398 percentage points at 1 day for step
  1440 / 1080 / 720.
- No recorded pair has an epoch drain, so the pairs do not test the drain rules; at any
  spec other than 497 `tools/verify/verify.py` warns that its emit and drain rules were written for
  spec 497.
- Validators keep setting weights in every forecast: a validator that stops setting weights and goes
  inactive (the activity cutoff) is not modelled.
- Yields count aggregate drains: individual validator payouts, changes in activity and user trades
  can make a realized return differ. The miners' sale is one lot per subnet and drain, not one per
  miner.
- Every positive root drain in the forecast goes to the root bucket (correction 10 undoes the
  chain's recycle), and is then sold. The chain recycles a subnet's root share when no root earner
  qualifies (`coinbase/run_coinbase.rs` lines 1075-1085); the forecast has no rule for a subnet that
  really has none. That is future work.
- The loop's seed does not read the basket queue, so a forecast starts with it empty; the basket
  recycle check could reject a correct block if a starting state held basket entries.
- Lending trades (shorts, longs) are not in the forecast. The loop reads the Lending pallet's three
  switches and `TotalPositions` at every block (absent = off; spec 502 has no Lending pallet); when
  any is on, one `WARN LENDING_ACTIVE` line and `meta.lending_active: true`.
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
- A comparison of the fast forecast with the Python program's forecast.
- A consensus branch in the fast engine (the chain's non-Yuma epoch rules) and the per-block epoch
  cap.
- A recorded pair with an epoch drain, at the build's spec.
- A rehearsal of moving down one subtensor release.
- Faster cold starts: prefix reads on the owner's own node, and a seed of the full state.
- The payee side (who receives each payout).
- A rule for subnets with no eligible root earner in the forecast.
- The sale rule B5: the miners' lot sold by the same chunked, fee-free primitive as root's, each on
  its own route (an engine change, so a new build).
- The binary's own flags (a dead pool, the price floor, no root earner, a dissolving subnet, a
  flag flip, breaches) in `dtaostats-v2.json`.
