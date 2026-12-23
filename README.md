# dtaostats native backend

This backend follows your own subtensor node and writes one JSON file for every finalized block: the
chain's numbers for every started subnet, the next block, and a forecast 1 day, 1 week and 4 weeks
ahead in two selling scenarios: in `miners_hold` only root sells its alpha, in `miners_sell` root and
all miners sell. One forecast of all 139 subnets, both scenarios, 4 weeks ahead, takes 11.2 s on 2
cores (21.9 s on one), so the forecast in a block's file is 1 or 2 blocks old on 2 cores, mostly 2 or 3 on one.

**Chain rules: runtime 602**, checked live against the main network on 22 December 2026. The binary
links subtensor's own runtime crates of that release and calls their code.

## Start in 3 steps

You need a Linux host with Docker 20.10 or later, Compose v2, a subtensor node (full or archive),
about 8 GB of free memory and 7 GB of disk for the build, and 3.5 GB of disk for the 7,200 block
files that are kept (480 KB each). `jq` is needed only for the example in step 3.

1. **Node.** The default address is `ws://host.docker.internal:9944`: port 9944 on the Docker host.
   Start the node with `--rpc-external` and keep port 9944 closed to the outside. A node under any
   other address, also another container by its name, needs `--rpc-cors=all` too: without that flag
   a subtensor node takes only requests addressed to localhost. For the default name the service
   takes care of this: it addresses the node as localhost. If the host runs ufw, it also drops what
   comes from Docker's own networks; let them in with `sudo ufw allow from 172.16.0.0/12 to any port 9944 proto tcp`.
   For another address, change the one `NODE_URL` line in `docker-compose.yml`. The value `0:9944`
   works too: the service tries it as it is, then the Docker host.
2. **Start.** In the checkout. If `id -u` does not print 1000, first run `chmod a+rwx data` once:
   the service runs as uid 1000 and must write there.
   ```sh
   docker compose up -d --build
   ```
   Keep `--build` every time, also after a `git pull`.
3. **Look.** One command prints the state in one line; `docker compose logs native` shows the log.
   ```sh
   docker compose exec native status
   ```
   ```text
   HEALTHY block 9781490, file 5 s old; forecast from block 9781489, 1 block old; rules of runtime 602; next-block check 139 of 139 subnets equal
   ```
   The first file takes about 13 s on 2 cores, 23 s on one; until then the line is `UNHEALTHY /data/dtaostats.json is missing`.
   The files are in `./data`: `dtaostats.json` (the latest block, with the keys the official
   page reads), `dtaostats.csv`, `dtaostats-v2.json` (the short form, no null) and `blocks/` (the
   newest 7,200 block files). One subnet over the last ten blocks:
   ```sh
   ls data/blocks/dtaostats-*.json | tail -10 | xargs jq -r '[.block, .sn58.price, .sn58.yield_4wpct] | @tsv'
   ```

| Measured on this version | On a rented server with 8 cores at 2 GHz; the node was a stand-in on the same machine that serves recorded blocks of the main network |
|---|---|
| First build | 11 minutes with 4 compile jobs, the base images already pulled, the download of the crates included |
| Hosts the build downloads from | github.com (the git dependencies named in `Cargo.lock`), index.crates.io and static.crates.io (the crates), registry-1.docker.io and auth.docker.io (the two base images, each pinned by its digest): these are the names a build from a clean checkout asked the resolver for, with the base images already on the machine. A first pull from Docker Hub also asks for production.cloudfront.docker.com (seen at the pull of a small official image). After the build the service talks to your node only. |
| First complete file | 12.6 s after `docker compose up -d` on 2 cores, 23.4 s on one core, the image already built |
| Node use | 12 requests and 10.5 MB per block. A public node may refuse after about 200 requests in ten minutes: the service then writes one `ERROR` line and sends nothing more until you restart it. A node you run yourself has no such limit unless you set one. |

## One block with one command

```sh
docker compose run --rm native --block <N>
```

Take N from the status line: a full node holds the state of the newest blocks only, an archive
node of all. The command reads block N at its own hash, makes the forecast from it, writes
`dtaostats.json`, `dtaostats-v2.json` and `dtaostats.csv` into `./data/block-<N>` and ends: 12.6 s
in our run on 8 cores. The last line it prints names the file. A running service keeps its own
files, so both can run side by side. A block made by the rules of another runtime is refused in one
line that names both runtimes, and no file is written. More: [One block](docs/install.md#one-block).

## The 4-week estimate, next to the site's

`yield_4wpct` is the yield of four weeks after the price change, in percent, when root and all miners
sell. The file that dtaostats.io publishes has the same number, so the two can be laid side by side. The
plain chain values are the same in both files. The estimates differ, because the site counts two things
by rules of its own: how the TAO is shared between the subnets, and what validators keep of a root payout.
The distance between the two in points, over all 139 subnets, as we ship this engine and counted by those two
rules:

| This engine | Median | Largest | Subnets within 1 point |
|---|---|---|---|
| As we ship it: the chain's own rules | 0.92 | 26.32 (SN80) | 73 of 139 |
| By the site's two rules | 0.038 | 7.21 (SN70) | 136 of 139 |

Block 9,781,490 in both files, 22 December 2026, runtime 602. This command made both rows. On four pairs of
files of that day the median was 0.78 to 0.92 as shipped, and 0.027 to 0.038 by the two rules. For a fresh pair,
save the site's file as `data/site.json` and take for N the block that it names
([how](docs/checks.md#the-sites-rules-side-by-side)):

```sh
docker compose run --rm --entrypoint python3 native tools/loop/compare.py --block <N> \
  --rules old-sharing,validators-keep:8.94 --out /data/compare --site /data/site.json
```
Delete `data/compare` when you have read it: a web server that serves all of `data` would serve it too.

The three subnets that stay outside 1 point by the site's rules are SN44, SN70 and SN118. Their owners had
set a new split of the subnet's alpha (between the owner, the validators, the miners and the burn; on SN44 and
SN118 also the parts that go to other subnets) 49 to 223 blocks before. This engine reads the split at the block
itself; the site's file still had the old one. With nothing but the old split of these three put back, all 139
subnets are within 0.21 points.

Both rules were read out of the site's own numbers and tested on all 139 subnets.

The sharing rule weighs most: it sets the TAO a subnet gets in each block. This backend runs the chain's
own code for it. The chain stopped cutting a subnet's share by its miner burn with runtime 505; the site's
file still cuts it. The chain cuts it for recent buying: that rule came with runtime 509, switched off,
the owners of the chain switched it on later, and it is at full strength today; the site's file does not
cut for it.

**On a third point the site was right and we were wrong.** The version before this one divided a payout by
alpha that is on no stake and gets nothing of it: the alpha held in long positions of the chain's lending. So
its yields were too low where such positions are open, most of all on SN97: at block 9,781,490 it gave
5.43 % over four weeks, where
11.88 % is right and the site has 11.89 %. This version divides by the chain's own total of the alpha
on stake.

The rules, the full table and a check by hand: [Why our numbers differ](docs/files.md#why-our-numbers-differ).

## How we know it is right

| Check | Result |
|---|---|
| The next block against the chain, live | 119 of 119 steps over 120 finalized blocks in a row (9,778,640 to 9,778,759): all 13 counters bit-equal on all 139 subnets, 91 epoch payouts among them. One value, the root proportion of a subnet that paid out in that block, is shown and not counted. On runtime 602, and across the change to it, the service of this version took 389 blocks in a row (9,781,142 to 9,781,530) and left none out: 383 of the 388 comparisons were equal on all 139 subnets, and 137 subnets paid out in that time, 141 times in all. The other five have two causes, both named in [How we check it](docs/checks.md#how-we-check-it-against-the-chain). The running service repeats the check at every block: `meter=139/139` in the log, and in the status line. |
| The fast engine against the exact engine | The largest gap on any of the 139 subnets at block 9,781,145, runtime 602: price drop 0.008 points at 1 day, 0.023 at 1 week, 0.138 at 4 weeks, against the exact engine itself. Tables: [Fast and exact](docs/forecast.md#fast-and-exact). |
| Steady numbers | A forecast from each of 15 blocks in a row (9,781,476 to 9,781,490), default settings, all 139 subnets: where a subnet had no trade and no payout between two blocks, its 4-week estimate moved by 0.00001 points in the median, by less than 0.0002 in 9 of 10 cases and by 0.008 at most. With a trade in between it moved by 0.005 at most, and at the one payout in these blocks, of SN139, by 0.016. |
| The official page | The page of 16 December 2026 with this backend's file behind it fills every column it shows. It hides one column, `tao_dereg_excess`: no chain rule defines that number, so the key is left out rather than written as a guess. The two `..._no_root_sell` values are not written either: root always sells in this forecast. The list: [The official page's keys](docs/files.md#the-official-pages-keys). |
| Tests | 442 Python and shell tests with the network cut and 88 Rust tests, all pass. How to run them: [Tests](docs/checks.md#tests). |

## Moving to a new runtime

The version before this one moved the backend from runtime 502 to 601. Two checks of `tools/bump.sh`, run one by one, named what had changed before any file of ours was touched: 0 problems in the storage declarations, and 11 of the 17 subtensor functions that the fast engine rebuilds had changed, none was gone. From the first look at the 601 source it took 25 minutes to the first build that replayed a 601 block right, and 1 hour 28 minutes to 119 of 119 live blocks. Without the recorded test data and a vendored crate that 601 no longer needs, the change is 45 files, 9 of them Rust: 2,886 lines in, 2,398 out. The steps, and the drill for a node that moves first: [docs/upgrade.md](docs/upgrade.md).

Runtime 602 went live on 22 December 2026 at 22:23:00 UTC, in block 9,781,144, while a service with the rules of 601 was following the chain. It logged the change 33 seconds later and kept writing files. Its next-block check was right again on all 139 subnets at block 9,781,146, 57 seconds after the change; the block of the change itself had no file, and this version writes that one too. Then `tools/bump.sh 602` found that no rule used here had changed: every storage declaration that this program reads is the same, and 2 of the 28 rebuilt functions differ only in what happens around a sale of root's alpha. The program built on the 602 source, 19 minutes after the change, gives the same bytes as the one of 601 on the same blocks.

## Limits

- A forecast holds fixed what it cannot know: no outside buying or selling, no lending trades, and every chain setting (the flow ranking switch, the discount for recent buying, the pool tax) as it is at the start block.
- No backtest yet: the forecast has not been compared over days with what the chain did next.
- Validators keep a part of each root payout as stake, about 10 %. The forecast takes that part from each subnet's last payout and holds it for the four weeks. From one payout to the next it moved by less than 0.2 points in the median and by 0.6 at most.
- The fast engine takes steps of 60 to 1,800 blocks; `FORECAST_STEP=1` runs the exact engine instead.
- When the node moves to a new runtime, files keep coming under the old rules, each flagged `meta.native_spec_mismatch`, and the log names the fix: update and rebuild (step 2). The full list: [Known limits](docs/operations.md#known-limits).

## Stop, and remove everything

```sh
docker compose stop                 # docker compose up -d --build starts it again
```
To remove everything: stop, empty `./data` (its files belong to uid 1000), then remove the container, its network and its image.
```sh
docker compose stop
docker compose run --rm --entrypoint sh native -c 'find /data -mindepth 1 -delete'
docker compose down --rmi local
```

## More

- [docs/install.md](docs/install.md): node, port, build downloads, the one-block command, every setting.
- [docs/files.md](docs/files.md): every key of the three files, the official page's keys, why numbers differ.
- [docs/forecast.md](docs/forecast.md), [docs/design.md](docs/design.md): the two scenarios, both engines, every assumption; how a block is calculated.
- [docs/checks.md](docs/checks.md), [docs/measurements.md](docs/measurements.md): checks against the chain, tests, timings, node use.
- [docs/upgrade.md](docs/upgrade.md), [docs/operations.md](docs/operations.md): a new runtime step by step; what you see and when, logs and faults, limits.
