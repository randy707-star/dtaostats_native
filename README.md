# dtaostats native backend

This makes the data file behind a page like dtaostats.io, from your own subtensor node and nothing else. For every
finalized block it writes one JSON file: the chain's numbers for every started subnet, the next block, and a forecast
1 day, 1 week and 4 weeks ahead (the lengths are [a setting](docs/install.md#settings)) in two selling scenarios
(`miners_hold`: only root sells its alpha; `miners_sell`: root and all miners sell). The program links subtensor's own
runtime crates and calls their code.
**Chain rules: runtime 602.**

| What counts | What we measured |
|---|---|
| **Accuracy** | Four weeks ahead, no price drop and no yield is more than 0.053 percentage points away from what the chain's own code gives when it runs all 201,600 blocks under the same assumptions. The next block, foretold one block before, is equal on all 139 subnets in 597 of 606 live blocks; in the other 9 one value is off by less than 0.0002 %, the root proportion of some subnets ([why](docs/checks.md#how-we-check-it-against-the-chain)). And 1,350 finalized blocks in a row, run with all their transactions, end in the state root that the chain wrote into each header. [Check it on your node](docs/checks.md#how-we-check-it-against-the-chain). |
| **Update frequency** | Every finalized block has a file with a forecast: 139 subnets, both scenarios, 4 weeks. On 2 cores the file is there 8.4 s after the block is read, 37 s after the chain made the block: about 30 s pass until a block is final. 2.0 hours beside a live node: 606 blocks, none left out, no restart, and 99.5 % of the files hold the forecast that starts from their very own block. |
| **Subtensor upgrades** | One command: `tools/upgrade.sh 603`. It ends with `READY` and the new runtime in service, or with `STOP`, the reason, and the old service running on. From 601 to 602 the new runtime was in service after 15 minutes, on 8 cores. The next block always comes from the chain's own code. The four weeks take a shortcut, the fast engine; when a release changes a rule in it, the command shows which subnets differ and by how much, and the chain's own code makes that forecast too. |

## Start in 3 steps

You need a Linux host with Docker 20.10 or later and Compose v2, and a subtensor node (full or archive). The build needs
the internet, 8 GB of free memory and 7 GB of disk. The running service needs 2 cores (on average it uses 1.3) and
200 MB of memory; the 7,200 block files that it keeps take 3.5 GB.

1. **Node.** Start it with `--rpc-external` and keep port 9944 closed to the outside. The service looks for it at
   port 9944 of the Docker host. A host with ufw needs
   `sudo ufw allow from 172.16.0.0/12 to any port 9944 proto tcp`. For a node on another machine write
   `NODE_URL=ws://host.docker.internal:9944` into a file `.env` here, with that machine's address in place of
   `host.docker.internal`, and start the node with `--rpc-cors=all` too.
2. **Start**, in the folder of this repository. The service runs as uid 1000: if `id -u` prints another number, first
   run `sudo chown 1000:1000 data` once.
   ```sh
   docker compose up -d --build
   ```
   The first build takes 8 to 10 minutes on 8 cores. Keep `--build` every time, also after a `git pull`.
   After a reboot the service starts by itself. A second copy on the same host needs its own name,
   `COMPOSE_PROJECT_NAME=<name>` in its `.env`: without one it takes the place of the first.
3. **Look.**
   ```sh
   docker compose exec native status
   ```
   ```text
   HEALTHY block 9785995, file 0 s old; forecast from this block; rules of runtime 602; next-block check 139 of 139 subnets equal
   ```
   The first file comes about 9 s after the start; until then the line says `UNHEALTHY`. If that stays,
   `docker compose logs native` names the cause and the fix.

## The files

They are in `./data`: `dtaostats.json` (the newest block, with the keys the official page reads), `dtaostats.csv`,
`dtaostats-v2.json` (the short form) and `blocks/`, one file for each block. A page gets them from your own web server:
the service opens no port. The numbers most people look for, here for SN64 at block 9,785,990:

| | Key in `dtaostats.json` | SN64 |
|---|---|---|
| Price in TAO | `sn64.price` | 0.05519 |
| TAO it gets in the next block | `sn64.observed.tao_emission` | 0.03595 |
| In 4 weeks, miners hold | `sn64.sim.miners_hold.w4` | `price_drop_pct` -6.10, so it rises; `alpha_yield_pct` 2.76; both together `net_yield_pct` 9.02 |
| In 4 weeks, miners sell | `sn64.sim.miners_sell.w4` | `price_drop_pct` -1.48; `alpha_yield_pct` 2.80; both together `est_yield_pct` 4.32, which is `sn64.yield_4wpct` too, the page's 4-week estimate |

[Every key](docs/files.md). The newest file has the block's own numbers at once, beside the forecast from the block
before (then the status line says `1 block old`), and is written again when its own forecast is there, about
7 s later.

One block of your choice: `docker compose run --rm native --block <N>` writes its files into `./data/block-<N>` and
ends. A full node holds about the newest 250 blocks, an archive node all of them.

## A new subtensor release

```sh
tools/upgrade.sh 603        # the number of the new runtime: subtensor's tag v603
```

It needs Docker 23 or later, git and python3. Run it when the status line asks for it; earlier is fine too. This is what
it printed for the move from 601 to 602, with some lines left out ([all of them](docs/upgrade.md#what-it-prints)):

```text
0:00 sources: what runtime 602 changes for us
0:57 build: the image with runtime 602
11:07 checks: all tests, whole blocks of the chain, and the fast engine against the exact one
the fast engine's distance from the exact one, from block 9785369, both scenarios:
  in points    largest   (limit)    median   (limit)   above its limit
  1 day         0.0080    (0.05)    0.0001   (0.001)   0 of 139 subnets: the same
13:42 whole blocks of the chain, run by the new program: blocks=3 same=3 values_written=15755
14:36 tests: 100 in Rust and 440 others, failed: none
14:55 HEALTHY block 9785388, file 3 s old; forecast from block 9785387, 1 block old; rules of runtime 602; next-block check 139 of 139 subnets equal
  4 weeks       0.0465    (0.15)    0.0025    (0.01)   0 of 139 subnets: the same
READY after 39:27: runtime 602 with the fast engine, in service since 14:55. Cargo.toml and Cargo.lock now name it: commit them. (logs: target/upgrade/20261223T121725Z)
```

The command reads the new source and names every rebuilt function that changed; builds the image beside the old one;
runs the tests, whole blocks of your node, and both engines from the same live block; changes the service over and
waits for its first files; and lets both engines go on to four weeks beside it. Whatever stops it before `READY`, Ctrl-C
or a lost connection too, the old service and the files are back as they were. After a `STOP`:
[what to do](docs/upgrade.md#after-stop). After `READY` commit `Cargo.toml` and `Cargo.lock`, and you are done.

The exact engine runs the chain's own block hook in every block, so a new rule is in it as soon as it is built. When
the fast engine no longer gives the same, the exact one makes the forecast: the numbers are right, a new one
comes about every half hour instead of every block, and `target/upgrade/` holds the change to read. More: [Moving
to a new runtime](docs/upgrade.md).

## How we know it is right

| Check | Result |
|---|---|
| Fast engine against exact | From 6 start blocks, both scenarios, all 139 subnets: at most 0.008 points apart after a day, 0.013 after a week, 0.053 after four weeks; half of the four-week numbers within 0.0025. [Fast and exact](docs/forecast.md#fast-and-exact) |
| The sales, which both engines take from our own code | From the same recorded block, our sale of root's alpha gives the same TAO and leaves the same values as the chain's own claim, and our miners' sale as the chain's own `remove_stake`. [More](docs/checks.md#how-we-check-it-against-the-chain) |
| Steady numbers | 599 pairs of forecasts, each from one block and the next: where nobody traded on a subnet and it paid out nothing, its 4-week estimate moved by 0.0001 points in the median and by less than 0.02 in 99 of 100 cases. What moves the numbers is trading, also on other subnets: a purchase of 3,000 TAO on SN51 moved the estimate of SN57 by 1.4 points, by a rule of the chain. [More](docs/measurements.md#measured) |
| No other connection | In three hours behind a firewall that passed only the node's port, it sent no packet anywhere else and looked up no name. |
| Tests | 487 Python and shell tests and 100 Rust tests, with the network cut, all pass. [How to run them](docs/checks.md#tests). |

Our 4-week estimate differs from the one on dtaostats.io: by less than a point on half of the subnets, by much more on a
few. That file counts two things by rules of its own. We show which two, and one command counts any block both ways:
[Why our numbers differ](docs/files.md#why-our-numbers-differ).

## Limits

- A forecast says what the chain's rules make of today's state, not what the market will do. It holds fixed what it
  cannot know: no outside buying or selling, no lending position that opens or closes (the open longs do pay their
  interest), and every chain setting as it is at the start block. Rules that can act within four weeks and are not in
  it are listed, each with its size.
- One day against the chain, 22 to 23 December 2026: the forecast had 0.45 % of all TAO at the wrong subnet, the guess
  that all stays as it was 0.94 %. For the yield and the price of a single day it was no better than that guess: a day
  moves the yield little, and the price goes by trades. [The whole day](docs/checks.md#one-day-against-the-chain).
- Validators keep a part of each root payout as stake, about 10 %. The forecast takes that part from each subnet's
  last payout and holds it for the four weeks.
- When the node moves to a new runtime first, files keep coming under the old rules, each flagged
  `meta.native_spec_mismatch`, and the status line names the command to run.

The full list: [Known limits](docs/operations.md#known-limits).

## Stop, and remove everything

```sh
docker compose stop         # docker compose up -d --build starts it again
```

To remove everything, empty `./data` too (its files belong to uid 1000):

```sh
docker compose stop
docker compose run --rm --entrypoint sh native -c 'find /data -mindepth 1 -delete'
docker compose down --rmi local
```

Docker still keeps what it built with, about 6 GB. `docker builder prune` and `docker image prune -a` remove that, and what
your other projects do not use at the moment too.

## More

- [docs/install.md](docs/install.md): node, port, downloads, the one-block command, every setting.
- [docs/files.md](docs/files.md): every key of the three files, and why numbers differ from the site's.
- [docs/forecast.md](docs/forecast.md), [docs/design.md](docs/design.md): the scenarios, both engines, every assumption.
- [docs/checks.md](docs/checks.md), [docs/measurements.md](docs/measurements.md): checks, tests, timings, node use.
- [docs/upgrade.md](docs/upgrade.md), [docs/operations.md](docs/operations.md): a new runtime; logs, faults, limits.
