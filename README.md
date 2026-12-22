# dtaostats native backend

This backend follows your own subtensor node and writes one JSON file for every finalized block: the
chain's numbers for every started subnet, the next block, and a forecast 1 day, 1 week and 4 weeks
ahead in two selling scenarios. One forecast of all 139 subnets, both scenarios, 4 weeks ahead, takes
11.0 s on 2 cores (21.3 s on one), so the forecast in a block's file is 1 or 2 blocks old.

**Chain rules: runtime 601**, checked live against the main network on 22 December 2026. The binary
links subtensor's own runtime crates of that release and calls their code.

## Start in 3 steps

You need a Linux host with Docker 20.10 or later, Compose v2, about 8 GB of free memory for the
build, and a subtensor node, full or archive.

1. **Node.** The default address is `ws://host.docker.internal:9944`: port 9944 on the Docker host.
   Start the node with `--rpc-external` and keep port 9944 closed to the outside. If the host runs
   ufw, it also drops what comes from Docker's own networks; let them in with
   `sudo ufw allow from 172.16.0.0/12 to any port 9944 proto tcp`. For another address, change the
   one `NODE_URL` line in `docker-compose.yml`.
2. **Start.** In the checkout:
   ```sh
   docker compose up -d --build
   ```
   Keep `--build` every time, also after a `git pull`. If `id -u` does not print 1000, run
   `sudo chown -R 1000:1000 ./data` once before it: the service runs as uid 1000, and when it
   cannot write, one `ERROR STOP DATA_NOT_WRITABLE` line names this fix.
3. **Look.** One command prints the state in one line:
   ```sh
   docker compose exec native status
   ```
   ```text
   HEALTHY block 9778824, file 7 s old; forecast from block 9778822, 2 blocks old; rules of runtime 601; next-block check 139 of 139 subnets equal
   ```
   The files are in `./data`: `dtaostats.json` (the latest block, with the keys the official
   page reads), `dtaostats.csv`, `dtaostats-v2.json` (the short form, no null) and `blocks/` (the
   newest 7,200 block files). One subnet over the last ten blocks:
   ```sh
   ls data/blocks/dtaostats-*.json | tail -10 | xargs jq -r '[.block, .sn58.price, .sn58.yield_4wpct] | @tsv'
   ```

| Measured on this version | |
|---|---|
| First build | 11 minutes with 4 compile jobs, the base images already pulled, the download of the crates included |
| Hosts the build downloads from | registry-1.docker.io, production.cloudfront.docker.com and auth.docker.io (the two base images, each pinned by its digest); github.com (the git dependencies named in `Cargo.lock`); index.crates.io and static.crates.io (the crates). After the build the service talks to your node only. |
| First complete file | 12.5 s after `docker compose up -d` on 2 cores, 22.8 s on one core, the image already built |
| Node use | 12 requests and 10.5 MB per block. A public node may refuse after about 200 requests in ten minutes: the service then writes one `ERROR` line and sends nothing more until you restart it. A node you run yourself has no such limit unless you set one. |

## One block with one command

```sh
docker compose run --rm native --block 9778824
```

It reads block 9,778,824 at its own hash, makes the forecast from it, writes `dtaostats.json`,
`dtaostats-v2.json` and `dtaostats.csv` into `./data/block-9778824` and ends: 12.3 s in our run.
The last line it prints names the file. A running service keeps its own files, so both can run
side by side. The node must still hold that block's state: a full node does for the newest blocks,
an archive node for all. A block made by the rules of another runtime is refused in one line that
names both runtimes, and no file is written. More: [One block](docs/install.md#one-block).

## The 4-week estimate, next to the site's

The command above gives these numbers for block 9,778,824: `yield_4wpct` in the rows `sn58`, `sn64`
and `sn4`. Beside them, the file that dtaostats.io published one block later.

| | 4-week estimate, this backend | 4-week estimate, the site's file | TAO a block the chain paid the subnet | TAO a block in the site's file |
|---|---|---|---|---|
| SN58 | -30.24 | -18.91 | 0.004518 | 0.005536 |
| SN64 | 4.12 | 4.70 | 0.035582 | 0.037849 |
| SN4 | 4.34 | 4.75 | 0.031953 | 0.033935 |

The plain chain values are the same in both files. The forecasts differ through one input, the TAO
a subnet gets each block: the site's file still cuts a subnet's share by its miner burn (the chain
stopped doing that with runtime 505) and does not cut it by recent buying (the chain does since
runtime 509). This backend runs the chain's own code, and the chain stores what it paid, the third
column (`SubnetTaoInEmission` plus `SubnetExcessTao`). The long version, with the test build that
gives the site's numbers: [Why our numbers differ](docs/files.md#why-our-numbers-differ).
At block 9,693,197 of 11 December 2026, under the rules of that day and with steps of 360 blocks,
this backend gave SN58 -33.23.

## How we know it is right

| Check | Result |
|---|---|
| The next block against the chain, live | 119 of 119 steps over 120 finalized blocks in a row (9,778,640 to 9,778,759): all 13 counters bit-equal on all 139 subnets, 91 epoch payouts among them. The running service repeats the check at every block: `meter=139/139` in the log, and in the status line. |
| The fast engine against the exact engine | The largest gap on any of the 139 subnets at block 9,778,360: price drop 0.006 points at 1 day, 0.021 at 1 week, 0.088 at 4 weeks. The 4-week figure is measured against steps of 20 blocks, which are within 0.01 points of the exact engine at 1 day and at 1 week. Tables: [Fast and exact](docs/forecast.md#fast-and-exact). |
| Steady numbers | Forecasts from 16 blocks in a row: where nothing happened to a subnet between two blocks (no payout, no trade), its 4-week estimate moved by 0.00002 points in the median and by 0.035 at most. A larger move has a cause on the chain. Measured with steps of `20:7200,60:50400,360` and `ROOT_SELL_RULE=all`. |
| The official page | The page of 16 December 2026 with this backend's file behind it fills every column it shows. It hides one column, `tao_dereg_excess`: no chain rule defines that number, so the key is left out rather than written as a guess. See [The official page's keys](docs/files.md#the-official-pages-keys). |
| Tests | 425 Python and shell tests with the network cut and 79 Rust tests, all pass. How to run them: [Tests](docs/checks.md#tests). |

All checks: [docs/checks.md](docs/checks.md). All measurements: [docs/measurements.md](docs/measurements.md).

## Moving to a new runtime

This version moved the backend from runtime 502 to 601. Two checks of `tools/bump.sh`, run one by
one, named what had changed before any file of ours was touched: 0 problems in the storage
declarations, and 11 of the 17 subtensor functions that the fast engine rebuilds had changed, none
was gone. From the first look at the 601 source it took 25 minutes to the first build that replayed
a 601 block right, and 1 hour 28 minutes to 119 of 119 live blocks. Without the recorded test data
and a vendored crate that 601 no longer needs, the change is 45 files, 9 of them Rust: 2,886 lines
in, 2,398 out. The steps, and the drill for a node that moves first: [docs/upgrade.md](docs/upgrade.md).

## Limits

- A forecast holds fixed what it cannot know: no outside buying or selling, no lending trades, and
  every chain setting (the flow ranking switch, the discount for recent buying, the pool tax) as it
  is at the start block.
- No backtest yet: the forecast has not been compared over days with what the chain did next.
- Root sells its whole dividend: the part that the validators keep, about 8.4 %, is not taken off.
- The fast engine takes steps of 60 to 1,800 blocks; `FORECAST_STEP=1` runs the exact engine instead.
- When the node moves to a new runtime, files keep coming under the old rules, each flagged
  `meta.native_spec_mismatch`, and the log names the fix: update and rebuild (step 2).

The full list: [Known limits](docs/operations.md#known-limits).

## More

- [docs/install.md](docs/install.md): node, port, build downloads, the one-block command, every setting.
- [docs/files.md](docs/files.md): every key of the three files, the official page's keys, why numbers differ.
- [docs/forecast.md](docs/forecast.md): the two scenarios, both engines, every assumption.
- [docs/checks.md](docs/checks.md): the checks against the chain, and the tests.
- [docs/measurements.md](docs/measurements.md): timings, node use, memory.
- [docs/upgrade.md](docs/upgrade.md): `tools/bump.sh` step by step, and the drill.
- [docs/operations.md](docs/operations.md): what you see and when, logs and faults, limits, next steps.
- [docs/design.md](docs/design.md): how a block is calculated, and why it is built this way.
