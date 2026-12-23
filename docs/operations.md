# Running it

Part of the [dtaostats native backend](../README.md).

## What you see, and when

| When | What appears |
|---|---|
| At start | The loop reads the newest finalized block, then runs the first forecast from it before it writes any file, so the first file is complete: every row carries both scenarios at every horizon. The log says `block <H>: computing the forecast before the file (FORECAST_STEP=<k>)`, then `block <H>: the forecast finished in <s> s`. Measured: 9.3 s from `docker compose up -d` to the first `data/dtaostats.json` on 2 cores, 15.6 s on one core. If that run fails or passes `SIM_MAX_SECONDS`, the file is written without `sim` (`meta.model_pending` lists `sim`), with one `WARN` line, and the next block that starts a forecast waits for it the same way. |
| Every finalized block the loop reads (the chain makes one about every 12 s; whether the loop keeps up depends on the node: see **Keeping up** under [For the owners](#for-the-owners-refresh-node-use-install-logs)) | A new `blocks/dtaostats-<block>.json`, `dtaostats.json` and `dtaostats.csv`, then `dtaostats-v2.json` once a forecast is carried. Everything that describes the current state (the 14 original keys, `observed`, `next`, the top-level keys, `meta`) is new in each file. |
| After the first complete forecast | The file of each block waits up to 18 s for the forecast that starts from it: `meta.sim_age_blocks` is 0. `dtaostats.json` and `dtaostats.csv` have the block's own numbers at once, beside the last forecast, and are written again when the new one is there. When forecasts take longer than the 12 s of a block (one core, a busy machine), the loop falls behind a little and makes it up with a block that does not wait: that file carries the forecast before, age 1. When one takes more than 18 s (the exact engine), it runs beside the blocks and each file carries the newest complete one with its age. |
| After a restart | The saved complete forecast is published at once if it was made by the same build of the engine at the same `FORECAST_STEP` and `ROOT_SELL_RULE` and is at most 7,200 blocks old, and the first file does not wait. Any other saved forecast (one from before an update, or a fast one when you start the verify mode, `FORECAST_STEP=1`, on the same volume) is not carried: the first file waits for a new forecast, with one `INFO` line. |
| With `FORECAST_STEP=1` | The exact engine, beside the blocks: no file waits for it. A run takes 27 to 31 minutes to 4 weeks with both scenarios side by side on 2 cores (`FORECAST_PARALLEL`), twice that on one. At a cold start the horizons come one by one, 1 day after about a minute, 1 week after about 7 minutes; from then on each file carries the last complete run, and the status line says `by the exact engine`. If a run needs more than 6 h on your machine, raise `SIM_MAX_SECONDS`. |

## For the owners: refresh, node use, install, logs

**Update frequency.** Everything is new in every finalized block the loop reads (in order; it can fall
behind the chain: see **Keeping up** below), the forecast included. One forecast takes both scenarios to the
largest horizon: 7.2 s on 2 cores, side by side. That is less than the chain needs for a block, so the
file of a block waits for the forecast that starts from it, and is written 8.5 s after the block is read.
On one core a forecast takes 13.9 s, a little more than a block: 76 % of the files carry their own, the others
the one before (`sim_age` in the block's log line). With `FORECAST_STEP=1` it takes 27 to 31 minutes on 2 cores.

**A faster or slower refresh.** `FORECAST_STEP` trades time for accuracy: larger steps are faster and further from the
exact engine (see [Fast and exact](forecast.md#fast-and-exact)). `HORIZONS` (default `7200,50400,201600`, in blocks)
sets the horizons; a run goes to the largest one, so leaving out a smaller one saves no time. For more exact numbers
set `FORECAST_STEP=60`, which takes four times as long; for the forecast of every block on one core
`FORECAST_STEP=1800`: 5.2 s for both scenarios. `yield_4wpct`, `net_yield_pct` and `est_yield_pct` need 201600
as the last horizon. `SIM_CMD=off` turns the forecast off.

**Node use.** Only the loop talks to the node; the binary has no network code. Per new block at
the head, with the default batching, the loop sends HTTP posts for the finalized head, the block
information (which also carries the first key pages of the paged maps), the next key pages (one
post a round, for every map whose last page was full, so the longest map sets the count) and
the storage values, all read at that one block hash. On a block of 22 December 2026 (139 subnets) that
is 12 posts and 10.5 MB (the loop's `calls=` and `MB=` lines): the head, the block information, 8 rounds
of key pages and 2 posts of storage values. Most of it is the two maps of the last
epoch's dividends (8,774 and 6,538 keys), which tell whether a subnet's epoch paid only root. A block that
starts a forecast adds one post with one request when it has gamma targets (the gamma add-on). When
that read fails, the forecast starts without it and only the log says so, in one `WARN` line; at
block 9,778,824 the forecast gave the same numbers with and without it. A
poll that finds no new block is one post.
There is no node lock in the code: one loop process sends one post at a time, spaced by
`REQUEST_SPACING`, at most `MAX_CALLS_PER_BLOCK` per block and `MAX_CALLS` per run, and nothing
stops a second loop from reading the same node.

**Keeping up.** The chain makes a block about every 12 s, and the loop reads every finalized block in
order. It keeps up only while reading one block (`read_s` in the log) stays under the block time less
the loop's other work on that block, 0.6 s: about 11 s. When reading and forecast together take more than 18 s,
the forecast runs beside the blocks. The read time depends on the node:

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

On your own node, the loop's own lines show whether it keeps up. Each block's `INFO` line gives `read_s=`, the time
for reading the block, `s=`, the time to its file with the wait for its forecast, and `sim_age=0` when that forecast
is its own; for example: `block=9785693 rows=139 calls=13 MB=10.734 s=9.464 read_s=0.252 compute_s=9.212 sim_age=0 meter=139/139 flags=lending_active`. A block read in catch-up has `catch_up` in `flags=`, after one `INFO` line `catching up: blocks <first> to <last> (<n> blocks) before the head`. A jump is one
`WARN` line `gap: blocks <first> to <last> were not read (<n> blocks, more than CATCHUP_MAX_BLOCKS=100 behind);
jumping to block <H>`, and that block's `flags=` has `gap`. When `<n>` is 1, the text reads `1 block`.

**Install.** `docker compose up -d --build` builds one image from the `Dockerfile`, in two stages from two
base images pinned by digest: `rust` (`rust@sha256:948f9b08a66e...`, the build) and
`python:3.12-slim` (`python:3.12-slim@sha256:5e2bdb1b0d54...`, the image that runs). Compose gives
the image no registry name, so it never pulls it, and a plain `docker compose up -d` reuses the
image it built before: after a `git pull`, add `--build`. `Cargo.toml` pins subtensor's commit
(its `v602` tag); the Substrate crates come from subtensor's own repo at that tag; `Cargo.lock` pins
every package.
`cargo fetch --locked` is the build's only download step after the base images; the build itself
runs offline. The loop and its health check use only the Python standard library: there is no pip
step and no requirements file.

**Logging.** One `INFO` line per block, for example
`block=<H> rows=<subnets> calls=<posts> MB=<sent + received> s=<seconds> read_s=<reading the node>
compute_s=<the rest> sim_age=<blocks since the forecast's start block> meter=<equal>/<compared>
flags=<gap, catch_up, sim_started, sim_finished, sim_updated, spec_mismatch>` (`-` where there is no value).
Now and then one block has a lower `meter`, and the next one is whole again: 9 of 606 in our last run.
Something happened in that block that the block before does not show: the chain recycled a part of one validator's
waiting root dividends, or a subnet's owner changed a setting. The file is right all the same: it holds the chain's
values of its own block. The two causes we have seen:
[How we check it](checks.md#how-we-check-it-against-the-chain). `meta.native_meter.mismatch` names the subnet and the value.
At start there is one `start` line with the node, the request spacing, the output folder, the
retention, the horizons, whether the forecast is on and the six modelling choices, with the
loop's version, the binary's runtime spec and its sha12 (the forecast's step is in the `computing
the forecast before the file` line when the first file waits for a forecast, and in `meta.step` of
every file that carries a forecast); with the forecast on, the two lines of the first forecast; then one
`first file written ... s after start (block ...)` line. `WARN` and `ERROR` lines say what
happened, and some also name the setting or the command that fixes it; `LOG_LEVEL=DEBUG` adds the
stage timings.

## Logs, and when something goes wrong

`docker compose logs -f native` shows the loop's lines (the per-block line is under "For the
owners" above).

At start, a fault the run cannot get past stops it: one line `ERROR STOP <CODE>: <what>; fix: <how>`
and exit code 2, as a bad setting does (compose then starts it again, and the line repeats until the
cause is fixed). Once the node has served a block nothing stops the loop: faults give `WARN` lines.

| At start | Line, and the fix it names |
|---|---|
| No answer from the node within 60 s | `ERROR STOP NODE_UNREACHABLE`: start the node with `--rpc-external` and let the firewall pass its port to Docker, or set `NODE_URL`. A loopback `NODE_URL` (`0:9944`, `127.0.0.1`, `localhost`) is tried first, then the same port on `host.docker.internal`; one `INFO` line names the address that answered, used from then on. If neither answers, the line says the node must listen beyond 127.0.0.1 (`--rpc-external`) and the firewall must let the Docker bridge reach the port. |
| The node does not serve the first block (still syncing, or pruned) | `ERROR STOP MISSING_BLOCK`: use an archive node, or a synced node. |
| `/data` cannot be written | `ERROR STOP DATA_NOT_WRITABLE`: `chmod a+rwx ./data` on the host, or `sudo chown -R 1000:1000 ./data`, the stricter way. |
| `--block N` with a block made by another runtime's rules | `ERROR STOP OTHER_RULES`: use a build of that runtime, an earlier or later commit of this repository. |
| `--block N` with a block that is not final yet | `ERROR STOP BLOCK_NOT_FINAL`: ask for a block up to the finalized head, which the line names. |
| The binary is given a seed of another runtime spec (by hand: the loop sets `NATIVE_NODE_SPEC` itself) | `ERROR STOP SPEC_MISMATCH` from the binary, exit 2: set `NATIVE_NODE_SPEC` to the seed's spec to replay it with this build's rules, or move to that runtime: `tools/upgrade.sh N`. |

In three cases the loop marks the latest file stale (`meta.stale`, with `stale_reason`,
`stale_since` and `stale_fix`); the health check then fails and the process stays up. With no
readable latest file there is nothing to mark: the loop logs one `WARN`, and the health check fails
on the missing file. A runtime upgrade of the chain is not one of them: see the last row.

| Cause | What the loop does |
|---|---|
| The node refuses with HTTP 403 or 429, or answers a request with an RPC error that names a rate limit (as a public archive node does for reads of old blocks, with HTTP 200) | One `ERROR` that names the fix; it sends no more requests. HTTP 403: if the node is yours, start it with `--rpc-cors=all` too (without that flag a subtensor node takes only requests addressed to localhost). HTTP 429 or a rate limit named in the answer: check the node's rate limit. Then `docker compose restart native`. |
| The binary gives no usable `version` answer | One `ERROR`; it asks again at every poll and logs one `INFO` line when the binary answers. |
| The node is lost after a block was read | One `WARN NODE_UNREACHABLE: <url> lost after block B; retrying`; the latest file is marked stale; a backoff that doubles up to 60 s; one `INFO NODE_BACK at block B` when blocks come again, and the files are current from then on. |
| Reading a block needs more HTTP posts than `MAX_CALLS_PER_BLOCK` | Not stale: that block is skipped, with one `WARN <what>: call cap <N> reached; the block is skipped: MAX_CALLS_PER_BLOCK is <N>, raise it`, where `<what>` names the read, for example `the seed of block <B>`. If every block needs more, no file is written, and the health check fails on the file's age (300 s). Raise `MAX_CALLS_PER_BLOCK` (see **Settings**, which also gives the gamma add-on case). |
| A forecast finds no usable root payout on record at its start block, so what validators keep of one is not known | Not stale: root sells its whole payout in that forecast. `meta.forecast.validators_keep_pct` is left out, never written as 0, and `meta.native_null_reasons.meta` says why under the same name. The status line says it, and there is one `WARN ROOT_PAYOUTS_MISSING` line with the reason. Nothing to do while the chain pays root nothing (its root sell flag is off): it ends within about 72 minutes after the chain pays root again, with one `INFO` line. If it stays while the chain pays root, a new release may have moved that record: `git pull`, then `docker compose up -d --build`. |
| The node runs another runtime spec (the chain upgraded) | Not stale: the files keep coming. One `ERROR SPEC_MISMATCH: node spec N, build spec M (since block B); output continues with the spec M rules; fix: ...` with the command to run: `tools/upgrade.sh N` when the chain moved ahead, a rebuild when the image is older than this checkout (not a stop; again only when the node's spec changes); `since` is the block of the change; a service that starts later, or missed blocks, says `first seen at` instead. Every block file carries `meta.native_spec_mismatch` (the node's spec, this build's, that block, and `change_seen`) and the flag `spec_mismatch` in the log line. This build's runtime replays the newer state, and `meta.native_meter` shows, block by block, whether its next values still equal the chain's. The health check stays healthy and names both specs. One `INFO` line when the node runs this build's spec again. If the new runtime dropped a runtime API the loop reads, those blocks are skipped with a `WARN` each, and the health check fails on the file's age. |

A stop signal (`docker compose stop`) ends the loop between two blocks. The block being read is finished
first, and its posts keep their spacing (`REQUEST_SPACING`, or the 2 s floor of a public endpoint): a
stop never makes the loop send faster. At that spacing a block can take longer than Docker's 10 s
grace time; the container is then killed, which loses nothing: every file is written whole or not at all.

After a restart, `status` and the health check judge the last file that is there until the first new
one is written: with a node that does not answer they can say HEALTHY for up to 300 s, the age at
which a file counts as stale.

The compose project has a fixed name, `coldev-p3`. A second checkout started on the same host replaces
the first service without a warning, unless `COMPOSE_PROJECT_NAME` gives it another name.

After a refusal or a binary fault, blocks finalized while the file is stale are never filled in afterwards;
after a lost node, the missed blocks are read in order when it is back (up to `CATCHUP_MAX_BLOCKS`).

A block that fails 3 times is skipped with one `WARN`; a block the node no longer serves gives one
`WARN MISSING_BLOCK: block B skipped after 3 tries` with the count of the run. Requests go straight to
`NODE_URL`: no proxy from the environment, no redirect. A forecast run that fails logs one `WARN`;
the next one waits 60 s, doubling after each further failure up to 1 h.

## Known limits

- The container has its own network and reaches the node through `host.docker.internal`, so the
  node's RPC port must listen beyond 127.0.0.1. Inside the container `unshare -rn` is not
  permitted (no capabilities), so the replay and the forecast run without a network namespace of
  their own; the binary has no network code, and one `INFO` line at start says so. The test suites
  run with the network cut on the host.
- The fast engine has no consensus branch and no per-block epoch cap (see
  [Fast and exact](forecast.md#fast-and-exact)). Its gamma conversion
  leaves out the sale floor, the purchase ceiling and the author fee settlement.
- The step-1 pin is a tolerance (0.05 percentage points, 0.001 % relative), not a byte match.
- The default steps are not the exact engine: the tables under [Fast and exact](forecast.md#fast-and-exact) show
  the distance, also for a subnet right after a crash. The comparison covers 6 start blocks
  with both scenarios, and one right after a crash with `miners_hold`.
- A forecast starts from what the chain stores at one block. Every setting is held as it is there,
  although the owners of the chain change them: between runtime 502 and 601 the flow ranking, the
  discount for recent buying and the pool tax came in.
- Validators keep setting weights in every forecast: a validator that stops setting weights and goes
  inactive (the activity cutoff) is not modelled. It moves a payout from one validator to the others and not the
  sum that a subnet's validators get, unless none is left; on 23 December 2026 no subnet was without one.
- Both scenarios sell all that root gets, `miners_sell` all that the miners get too. People sell less: root sold about a
  fifth of it on the [day we compared](checks.md#one-day-against-the-chain). So the price drops are those of a full sale.
- Yields count aggregate drains: individual validator payouts, changes in activity and user trades
  can make a realized return differ. The miners' sale is one lot per subnet and drain, not one per
  miner.
- What validators keep of root's payouts is the part they kept of each subnet's last one, held for the
  whole forecast (see [Why our numbers differ](files.md#why-our-numbers-differ)). A validator that
  changes its take, or a new child key, shows in the first forecast after the subnet's next payout.
- Every positive root drain in the forecast goes to the root bucket (correction 10 undoes the epoch's recycle), and is
  then sold, less what validators keep. The chain recycles a subnet's root share when no root earner qualifies
  (`coinbase/run_coinbase.rs`, `distribute_emission`); the forecast has no rule for a subnet that really has none.
  That is future work; on 23 December 2026 all 139 had one.
- The loop's seed does not read the basket queue, so a forecast starts with it empty; the basket
  recycle check could reject a correct block if a starting state held basket entries.
- Of the chain's lending only the interest of the open longs is in the forecast ([how](forecast.md#the-forecast)).
  No position opens or closes. None reaches its end within the forecast: of those open on 23 December 2026 the
  first ends in 357 days. The interest of shorts trades in no pool. The loop reads the Lending pallet's three
  switches and `TotalPositions` at every block (absent = off); when any is on, one `WARN LENDING_ACTIVE` line and
  `meta.lending_active: true`.
- Rules of the chain that can act within four weeks and are not in the forecast. We went through all that the chain
  runs by itself at the start of a block and in an epoch, and read what each would move today (23 December 2026,
  block 9,783,529):
  - *A new owner by conviction.* A subnet that is a year old goes to another holder whose locks reach 18 % of its
    alpha. 90 subnets are old enough. None is near: the highest of them, SN43, stands at 1.7 % and comes to 9.6 % in
    four weeks if nobody changes a lock.
  - *New subnets.* 6 came in the 11 days before, and 142 of the 160 places are taken. A new one shares in the TAO of
    all. At that pace the places last for more than four weeks, so no subnet is removed to make room.
  - *Shorts, the collateral of miners, leases, planned calls and waiting queues* moved no pool and no payout: no
    position ends, nothing is left to take, or none is there.
- A restart publishes the last complete forecast it saved if it was made by the same build of the engine
  at the same `FORECAST_STEP` and `ROOT_SELL_RULE` and is at most 7,200 blocks old; rows
  stop showing a forecast more than 21,600 blocks old, even while new runs keep failing.
- After an outage the loop reads the missed blocks in order (up to `CATCHUP_MAX_BLOCKS`; further
  behind, it jumps to the head), and each forecast run starts from the block being read when the
  previous one ends. So after a long outage, run after run starts from an older block until the
  loop is near the head. The last 15 missed blocks start none, so the newest block gets its own. The
  `CatchUp` tests in `tests/test_loop.py` pin the catch-up.
- A plain `docker compose up -d` after a `git pull` starts the image built before, with the old
  binary and loop: nothing inside the image can see that the checkout is newer. Start with
  `docker compose up -d --build`.

## Next steps

- A longer comparison with what the chain did: weeks instead of the [one day](checks.md#one-day-against-the-chain).
- A consensus branch in the fast engine (the chain's non-Yuma epoch rules) and the per-block epoch
  cap.
- A rehearsal of moving down one subtensor release.
- Faster cold starts: prefix reads on the owner's own node, and a seed of the full state.
- The payee side (who receives each payout).
- A rule for subnets with no eligible root earner in the forecast.
- The binary's own flags (a dead pool, the price floor, no root earner, a dissolving subnet, a
  flag flip, breaches) in `dtaostats-v2.json`.
