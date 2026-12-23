# Install, run and settings

Part of the [dtaostats native backend](../README.md).

## Start here

| What | In short |
|---|---|
| Node | `host.docker.internal:9944` as a ws address (written out in step 1 of the [front page](../README.md#start-in-3-steps)): your subtensor node's RPC port on the Docker host. The container has its own network; `extra_hosts` in `docker-compose.yml` maps `host.docker.internal` to the host's gateway. The node must listen where the container reaches it, not on 127.0.0.1 only: for a subtensor node on the Docker host, `--rpc-external`, with port 9944 closed to the outside by your firewall. A node under any other address (another machine, another container by its name, or a port that Docker or a proxy maps onto the node's own port) also needs `--rpc-cors=all`: without that flag a subtensor node takes only requests addressed to localhost and answers the rest with HTTP 403. `0:9944` works: the tool tries it, then your server through `host.docker.internal`. Use your own node: it is the default. The main network's public entrypoint or archive host cannot keep up with the chain: the loop waits 2 s between posts to it, a block takes 12 or 13 posts, and it refuses after a number of reads. See **Keeping up** under [For the owners](operations.md#for-the-owners-refresh-node-use-install-logs). |
| Port | 9944, in one place: the `NODE_URL` line of `docker-compose.yml` (that line also takes `NODE_URL` from your shell or from an `.env` file beside it, when set). It takes `host:port` or an http, https, ws or wss address. The service publishes no port. |
| Build downloads | A first build downloads the two base images from Docker Hub (registry-1.docker.io, production.cloudfront.docker.com and auth.docker.io): `rust` (1,538 MB) and `python:3.12-slim` (120 MB), each pinned by its digest in the `Dockerfile`. The build then downloads the git dependencies from github.com (named in `Cargo.lock`) and the crates from index.crates.io and static.crates.io, cargo's default registry. |
| Needs | A Linux host with Docker 20.10 or later (for `host-gateway`) and Compose v2. Keep about 8 GB of memory free for the build. The running service is limited to 2 GiB. It used up to 244 MB in our runs, as `docker stats` counts it; keep 300 MB free for it ([Measured](measurements.md#measured)). |
| Run | `docker compose up -d --build`. Use `--build` every time, also after a `git pull`: a plain `docker compose up -d` keeps the image it built before, with the old binary and the old loop. For a new release of subtensor: `tools/upgrade.sh <N>` ([Moving to a new runtime](upgrade.md)). |
| One block | `docker compose run --rm native --block <N>` reads block N, makes the forecast from it, writes the files into `./data/block-<N>`, prints one line with the path and ends: 10 s in our run. A running service keeps its own files. See [One block](#one-block). |
| Files | In `./data` beside `docker-compose.yml`, mounted at `/data`: `dtaostats-v2.json` (the new shape: per subnet the 4-week estimated yield `est_yield_w4_pct` and its price impact, no null; see [The v2 file](files.md#the-v2-file-dtaostats-v2json)), `dtaostats.json`, `dtaostats.csv` and `blocks/`. The service runs as uid 1000, gid 1000: if `id -u` does not print 1000, run `chmod a+rwx ./data` once after the clone, or `sudo chown -R 1000:1000 ./data`, the stricter way. |
| After the build | The loop sends requests only to `NODE_URL`. The binary has no network code. At start the node must answer within 60 s and serve the first block, else one `ERROR STOP` line names the fix and the service exits (code 2). Later, a lost node gives one `WARN NODE_UNREACHABLE` line, retries with a backoff of at most 60 s, and one `INFO NODE_BACK` line when blocks come again. |
| Forecast | The fast engine, both scenarios, with small steps near the start: 60 blocks for the first day, 240 up to day 12, then 1,800 (`FORECAST_STEP`). One forecast takes 7.2 s on 2 cores: the file of a block waits for it, so it carries the forecast that starts from that very block. On one core it takes 13.9 s, a little longer than the chain needs for a block: 76 % of the files carry their own, the others the one before. The first file waits for the first complete forecast either way. Steps of 60 for the whole run, `FORECAST_STEP=60`, come closer to the exact engine and take four times as long: see [Fast and exact](forecast.md#fast-and-exact). |
| Verify | `FORECAST_STEP=1 docker compose up -d` runs the exact engine instead: every block through the runtime's whole block hook. `SKIP_WASM_BUILD=1 cargo test --release --locked --test simulate_fast` checks the fast engine at step 1 against the exact engine over 720 blocks, for both scenarios: price drop within 0.05 percentage points, alpha yield within 0.001 % relative. This pins a tolerance, not bytes. |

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
**Keeping up** under [For the owners](operations.md#for-the-owners-refresh-node-use-install-logs)).

The log then shows the `start` line, the first forecast's lines, the `first file written` line
and one line per new finalized block. From our run on 2 cores beside a node of the main network, 23 December 2026
(the node's address replaced by `<node>`):

```text
2026-12-23T10:30:04Z INFO unshare -rn is not permitted here: the step and the simulation run without a new network namespace (the binary has no network code)
2026-12-23T10:30:04Z INFO start version=0.2.0 node=<node> spacing_s=0 spec_version=602 bin_sha12=c2e6a85cb1a8 out_dir=/data retention_blocks=7200 horizons=7200,50400,201600 sim=on forecast_parallel=auto root_sell_rule=chain-flag choices=ALPHA_OUT=chain,ALPHA_HELD=site,ALPHA_BURNED=site,ROOT_PROP=site,BURN_PCT=slot,YIELD_BASE=site
2026-12-23T10:30:04Z WARN LENDING_ACTIVE: IsShortingEnabled, IsBuyLongingEnabled, TotalPositions above 0: the forecast opens and closes no position (shorts, longs), the open longs pay their interest in it
2026-12-23T10:30:04Z INFO block 9784777: computing the forecast before the file (FORECAST_STEP=60:7200,240:86400,1800)
2026-12-23T10:30:12Z INFO the forecast ran its two scenarios side by side (usable cores: 2, FORECAST_PARALLEL=auto)
2026-12-23T10:30:12Z INFO chain settings at block 9784777, held through the forecast: price_gate=on price_gate_rank=48 flow_ranking=off recent_buying_discount=1.0 pool_tax_pct_per_year=18.0
2026-12-23T10:30:12Z INFO block 9784777: the forecast finished in 7.6 s
2026-12-23T10:30:12Z INFO first file written 8.380 s after start (block 9784777)
2026-12-23T10:30:12Z INFO block=9784777 rows=139 calls=13 MB=10.520 s=8.343 read_s=0.290 compute_s=8.052 sim_age=0 meter=- flags=lending_active
2026-12-23T10:30:28Z INFO block=9784778 rows=139 calls=13 MB=10.520 s=9.582 read_s=0.371 compute_s=9.211 sim_age=0 meter=139/139 flags=lending_active
2026-12-23T10:30:36Z INFO block=9784779 rows=139 calls=13 MB=10.520 s=8.563 read_s=0.330 compute_s=8.233 sim_age=0 meter=139/139 flags=lending_active
```

`docker compose ps` shows the service `healthy` after the first file is written. One command prints
its state in one line:

```sh
docker compose exec native status
```

```text
HEALTHY block 9785995, file 0 s old; forecast from this block; rules of runtime 602; next-block check 139 of 139 subnets equal
```

The files are in `./data` beside `docker-compose.yml`, mounted at `/data` in the container.
`dtaostats.json` and `dtaostats.csv` are the latest block, and `blocks/` keeps the newest 7,200
block files (`dtaostats-<block>.json`); a block the loop skipped has no file. Each file is written
whole under a temporary name, then renamed into place.

### One block

```sh
docker compose run --rm native --block 9784982
```

This reads that one block at its own hash, makes the forecast from it and writes `dtaostats.json`,
`dtaostats-v2.json` and `dtaostats.csv` into `./data/block-9784982`. Then it ends, 10 s after
the command in our run on 8 cores. The numbers are the ones the service writes for that block. The last line
names the file:

```text
2026-12-23T11:12:04Z INFO block 9784982 is written: /data/block-9784982/dtaostats.json (8.6 s from start)
```

It uses the image that is there: after a `git pull`, run `docker compose build` first. It never touches the
files of a running service, so both can run side by side. The node must still hold
the state of that block: a full node does for the newest blocks, an archive node for all. A block made by
the rules of another runtime is refused with one line that names both, and no file is written:
`ERROR STOP OTHER_RULES: block <N> was made by the rules of runtime <A>, this build holds the rules of
runtime <B>`. The exit code is 0 when the file is written; 2 for a wrong setting, no answer from the node at the
start, a block the node does not hold, a block that is not final yet or a block of another runtime;
3 when the node refused or failed while the block was being read; 4 when `MAX_CALLS` was reached.

## Settings

The loop reads these environment variables at start. Compose passes each one from the shell, or from an `.env` file
next to `docker-compose.yml`, when it is set; an unset one takes the default below; so does one set to an empty value
or to spaces only. A value the loop cannot use stops it at start with one line, `ERROR STOP BAD_SETTING: <the setting>
...`, and exit code 2. Compose's restart policy (`unless-stopped`) then starts it again, so `docker compose ps` shows
it restarting and the line repeats until the value is fixed.

| Variable | Default | Meaning |
|---|---|---|
| `NODE_URL` | port 9944 on the Docker host (`host.docker.internal`) | The node's RPC address: `host:port`, or an http, https, ws or wss address (ws is read as http on the same port). The container has its own network: 127.0.0.1 there is the container itself, and `host.docker.internal` is the host (`extra_hosts`). The `NODE_URL` line of `docker-compose.yml` is the one place to change it. |
| `REQUEST_SPACING` | `0` | Minimum seconds between two HTTP posts. Against the main network's public entrypoint or archive host, a lower value is raised to 2 s, with one `WARN` line. A block takes 12 or 13 posts, so there the loop needs at least 24 s a block and falls behind the chain (see **Keeping up** under [For the owners](operations.md#for-the-owners-refresh-node-use-install-logs)). |
| `RETENTION_BLOCKS` | `7200` | Keep this many block files, the newest; older ones are removed. |
| `HORIZONS` | `7200,50400,201600` | Forecast horizons in blocks (1 day, 1 week, 4 weeks), positive and strictly increasing. The forecast runs to the largest one, and takes each as a 32-bit block count: the start block plus the largest horizon must stay below 2^32. `yield_4wpct` needs 201600 as the last one. |
| `OUT_DIR` | `/data` | Where every file goes, temporary files included. Under Compose keep `/data` or a folder in it: the root filesystem is read-only and only `/data` is kept. The health check reads `OUT_DIR` as given, so do not set it to spaces only. |
| `BIN` | `/usr/local/bin/dtaostats-native-s3` | The native binary. The image and compose set `/app/bin/dtaostats-native-s3`. |
| `SIM_CMD` | empty | Empty: the forecast, both scenarios (`tools/loop/forecast.py`). `off`: no forecast and no read for it. Any other value: that command prefix is run instead, with the arguments of one `simulate` run and `--scenario none` (for tests and checks; no `meta.forecast`). |
| `FORECAST_STEP` | `60:7200,240:86400,1800` | The forecast's step in blocks. The default has finer steps near the start: 60 blocks up to block 7,200 of the forecast, 240 up to block 86,400, then 1,800. One number is one step for the whole run: `60` comes closer to the exact engine and takes four times as long, `1800` is the fastest we measured. `1` = the exact engine, the verify mode. The times and the errors are under [Fast and exact](forecast.md#fast-and-exact). |
| `FORECAST_PARALLEL` | `auto` | How the forecast runs its two scenarios. `auto`: side by side when the container has 2 or more usable cores (the CPUs it may run on, capped by its CPU quota) and for the exact engine, else one after the other. `on`: always side by side. `off`: always one after the other. Any other value stops the start with one `BAD_SETTING` line. See **Side by side** under [The forecast](forecast.md#the-forecast). |
| `ROOT_SELL_RULE` | `chain-flag` | Which root alpha the forecast's two scenarios sell at each drain. `chain-flag`: what the chain pays root, nothing while its root sell flag is off. `all`: root's alpha dividends whatever that flag. Given to the forecast only (`forecast.py --root-sell`), never to a `SIM_CMD` that is not the forecast. Any other value stops the start with one `BAD_SETTING` line. Not one of the removed `ROOT_SELL` and `MINER_SELL`. See **Root sell rule** under [The forecast](forecast.md#the-forecast). |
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
`ROOT_PROP`, `BURN_PCT` and `YIELD_BASE`, each with its values under
[The six model settings](forecast.md#the-six-model-settings). Compose passes them the same way. Run
by hand, the options `--alpha-out` to `--yield-base` win over the environment. `ROOT_SELL` and
`MINER_SELL` are no longer read: set, they stop the start (see
[The six model settings](forecast.md#the-six-model-settings)).

## Dependencies

The binary links subtensor (no patches inside it). Its Substrate crates come from subtensor's own
repo at its `v602` tag, with the `[patch]` entries of subtensor's
`Cargo.toml` that our graph uses; `Cargo.lock` pins every package. Beyond subtensor's crates,
`Cargo.toml` names 6 crates: `parity-scale-codec`,
`scale-info`, `substrate-fixed`, `serde_json`, `hex` and `log`. One crate of the graph is ours: `vendor/wasm-opt`, 30
lines in place of a large C++ program that subtensor's build script names and this build never runs
([why](../vendor/wasm-opt/VENDORED.md)). The loop adds 0 packages. The
Dockerfile fetches the locked crates in its only download step, builds offline and copies the
binary into a Python image. Both base images are pinned by digest. The loop and its health check use
only the Python standard library; the image adds to the Python base image only the user
`dtaostats` (uid 1000, gid 1000), the binary and the loop's own files.
