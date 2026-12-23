# Moving to a new runtime

Part of the [dtaostats native backend](../README.md).

## One command

```sh
tools/upgrade.sh 603                                  # subtensor's tag v603
tools/upgrade.sh <subtensor commit, 40 hex>           # a release without a tag
tools/upgrade.sh 603 --src <local subtensor clone>    # reads your clone instead of the network
```

Run it in the folder from which `docker compose up -d` runs the service, as the same user. It needs Docker 23 or
later with Compose and buildx, bash, git and python3 (any from 3.8 on), about 8 GB of free memory, 7 GB of disk, and the
hosts of a first build ([Start here](install.md#start-here)). No service has to run yet: from a fresh clone it does the
first install too.

| Part | What it does | It stops when |
|---|---|---|
| sources | Reads the release's source. Every storage item we read must still be declared the same. Each chain function that our code rebuilds (`tools/bump/mirror.txt`) is compared with ours, and those that changed are named. Then `Cargo.toml` and `Cargo.lock` go to the new release. | a storage item is gone or has another type; there is no such tag |
| build | Builds the image, beside the one in service. | the program does not compile, or names another runtime |
| checks | Runs the tests with the new program, with the network cut. At the same time both engines forecast your node's newest block, and a table shows how far they are apart a day ahead. And the new program runs your node's last three finalized blocks with every transaction in them, which must end in the chain's own state root. | a test fails, unless it replays a block recorded at an older runtime; a whole block comes out differently; the node does not answer |
| service | Puts the image into service, with the fast engine, or with the exact one when the two differ. Then it waits for a new file with a forecast, and for the check of its block against the chain. | that does not come within 10 minutes: the old image is started again, and the new service's log is kept |
| weeks | Both engines go on to one week and four weeks, beside the new service. Then the fast engine is in service if they are the same, and the exact one if not. So a rule that moves the four-week numbers is found also when no list of ours names it. | one of the engines breaks off: the old image is started again |

The last line is `READY` and what is in service, or `STOP`, the part and the reason. Until the part `service` the old
service runs on. After a `STOP`, after Ctrl-C and when the terminal is gone, `Cargo.toml`, `Cargo.lock` and `.env` are as
they were. All logs and tables are in `target/upgrade/<time>/`.

Both moves, tried from a clean checkout on a server with 8 cores at 2 GHz and 16 GB of memory, with 5 compile jobs (`CARGO_JOBS=5`), beside a node of the
main network and other services. Nothing of the build was cached. The compilers used 3.3 GB of memory at most. Minutes and seconds:

| Part | 601 to 602 | A made-up release: 602 with one rule changed |
|---|---|---|
| sources | 0:57 | 0:48 |
| build | 10:10 | 10:24 |
| checks | 3:30 | 3:20 |
| service | 0:18 | 2:09 |
| **the new runtime in service after** | **14:55** | **16:42** |
| weeks | 24:32, beside the new service | not needed: they differ after one day |
| `READY` after | 39:27, with the fast engine | 16:43, with the exact engine |

An hour and a half before, with less other work on the machine, the first of the two took 8:06 for the build, 11:55 to the new
runtime in service and 36:12 to `READY`.

### What it prints

From 601 to 602, the first of the two:

```text
0:00 sources: what runtime 602 changes for us
functions of subtensor that changed and that our code rebuilds: root_claim_for_hotkey_into sell_basket_alpha_for_root_tao (target/upgrade/20261223T121725Z/changed.diff)
0:57 build: the image with runtime 602
11:07 checks: all tests, whole blocks of the chain, and the fast engine against the exact one
the fast engine's distance from the exact one, from block 9785369, both scenarios:
  in points    largest   (limit)    median   (limit)   above its limit
  1 day         0.0080    (0.05)    0.0001   (0.001)   0 of 139 subnets: the same
13:42 whole blocks of the chain, run by the new program: blocks=3 same=3 values_written=15755
14:36 tests: 100 in Rust and 440 others, failed: none
14:37 service: with the fast engine
14:55 HEALTHY block 9785388, file 3 s old; forecast from block 9785387, 1 block old; rules of runtime 602; next-block check 139 of 139 subnets equal
14:55 weeks: runtime 602 is in service. Both engines go on to four weeks
  1 week        0.0090     (0.1)    0.0008   (0.005)   0 of 139 subnets: the same
  4 weeks       0.0465    (0.15)    0.0025    (0.01)   0 of 139 subnets: the same
to read: root_claim_for_hotkey_into sell_basket_alpha_for_root_tao, each against our copy, which tools/bump/mirror.txt names (target/upgrade/20261223T121725Z/changed.diff); then: python3 -I -B tools/bump/mirror.py accept --tree target/bump/2b776f21d01e/tree
READY after 39:27: runtime 602 with the fast engine, in service since 14:55. Cargo.toml and Cargo.lock now name it: commit them. (logs: target/upgrade/20261223T121725Z)
```

The tests of `docker-compose.yml` and of the texts of this repository are not among those it ran: they check files that you
may have changed.

### After READY

Commit `Cargo.toml` and `Cargo.lock`. That is all, unless there are lines that begin with `to read` or `to do`:

- **A function that we rebuild has changed.** `changed.diff` shows the old and the new text of each, and
  `tools/bump/mirror.txt` where our copy of it stands. Two cases:
  - *The fast engine is in service.* Over four weeks it gave the same as the chain's own code on your node's newest
    block, within the limits of the table, so the change has no effect there today. Read it all the same: it may act
    only when a setting is on.
  - *The exact engine is in service.* The new rule moves the numbers, and our copy does not have it yet. The exact
    engine runs the chain's own block hook in every block, so it has the rule already: the numbers are right. A
    forecast takes it 27 to 31 minutes on 2 cores, so the forecast in a file is up to 310 blocks old
    (`meta.sim_age_blocks`). Everything else in the file is new in every block, as before. The table, and the line above
    `FORECAST_STEP=1` in `.env`, name the subnets in which the fast engine differs. Change our copy, then run
    `tools/upgrade.sh 603` again: when the two engines agree over four weeks, the fast one is back. With the made-up
    release that took 39:20 from the command to `READY`, on the same machine.

  When you have read it, one command, which the line names, writes the new sums into `tools/bump/mirror.txt`, and the
  next upgrade starts from there.
- **`to read first`: a function that the exact engine copies too has changed.** `tools/bump/mirror.txt` marks them with
  `[exact engine]`. Most of them belong to the payout of an epoch, for which the chain reads the stake of every single
  account, to the count of the alpha outside the pool, or to the work of the lending pallet. So the comparison cannot
  show all that changed there. Read them before you trust the four-week numbers. The next block does not depend on them.
  A test whose name begins with `sim::` can stand here too: it holds our copy of a sale or of a payout, which both
  engines use, against the chain's own code.
- **The chain still runs the runtime before.** Then no whole block could be held against it yet. The line names the
  command to run once the chain has moved.
- **The chain's own code reads what our start state does not hold.** Both engines start from the storage items in
  `tools/loop/decls.txt`. When a new rule reads another one, both take it as empty, and no comparison between them
  shows it. So the exact engine also logs every such read for a day of blocks. `tools/loop/unread.txt` names those
  that move no number, each with its reason; any other is named here, and belongs into one of the two files.
- **The check against the chain stayed below all subnets.** The new service held at least a minute of blocks against
  its own next-block values, and some subnets came out differently each time. `meta.native_meter` in the file names
  them. When the node still runs the old runtime, this is how a new rule looks before it is live.
- **Tests that replay blocks recorded at an older runtime came out differently.** A new rule can do that, so each names a
  rule to look at. `tools/bump/record-golden.sh` records a new pair of blocks on your own node. Every other test must pass.

`FORECAST_STEP=1` in `.env`, under a line that names `tools/upgrade.sh`, is what puts the exact engine into service.
The next upgrade takes both lines out again when the engines agree.

### After STOP

Nothing is broken: the service from before runs, and `Cargo.toml`, `Cargo.lock` and `.env` are as they were. The last
line names the part and the reason, and the logs are in `target/upgrade/<time>/`.

| What stopped it | What to do |
|---|---|
| The node, the network, the disk or the memory; Ctrl-C | Put it right and give the command again. An image that is built already is not built again. |
| There is no such tag | The number is wrong, or subtensor has not set the tag yet: give the commit instead. |
| A storage item is gone or has another type | `tools/loop/decls.txt` names every item we read. A person must look at what the new release does with this one, and change its line and the code that reads it. |
| The image does not build | A function or a type of the runtime that we use has changed. `build.log` has the compiler's message, and the table [below](#where-the-chain-logic-is) says what each module uses. |
| A test fails, or a whole block comes out differently | The new program is wrong somewhere, so it must not go into service. The line names the test or the block. |
| The engines were not compared, or the service is not healthy after 10 minutes | The log of that part says why. Most often the node was away, or busy. |

Meanwhile the old service goes on. Once the chain has moved, each of its files is marked:

### When the node moves first

The service keeps writing a file for every block, by the rules it has. Each file carries `meta.native_spec_mismatch`,
the status line and one `ERROR` line in the log name the command to run, and the check of every block shows whether
the old rules still give the chain's numbers. At the move from 601 to 602, on 22 December 2026, they did: the
service of 601 logged the change after 33 seconds and was right on all 139 subnets again 57 seconds after it. After
the upgrade the marks are gone.

### Going back

`target/upgrade/<time>/before/` holds the files from before the upgrade, `.env` too if there was one. (If there was
none, take the exact engine's two lines out of `.env`.)

```sh
cp target/upgrade/<time>/before/Cargo.* .
docker compose up -d --build
```

Docker still has the layers of the build before, so this takes seconds.

## Where the chain logic is

The binary links subtensor's own runtime crates at the commit pinned
in `Cargo.toml` and calls the runtime's code; it does not patch subtensor. Our code around it is
in one module per job. Where a piece of runtime code is private to its crate, we rebuild it, and
those rebuilds are what to review against the new source:

| Module | What it runs | Rebuilt runtime code to review |
|---|---|---|
| `src/main.rs` (`step`) | The next-block replay: the runtime's block-start hook on the seed | none |
| `src/drain.rs` | The drain observer: reads each epoch's drained pending emission from the runtime's own writes | the write order of `run_coinbase` and `drain_pending` it relies on (`coinbase/run_coinbase.rs`), which the exact engine's drain corrections use |
| `tools/verify/verify.py` | The offline check of a replayed block against the chain's record, on the 13 counters | the emit-set and drained-set rules (`coinbase/subnet_emissions.rs`, `coinbase/run_coinbase.rs`), written from the spec-497 source and compared line by line with 601; at 602 those files are the same, byte for byte. `tools/bump.sh` lists the lines that name the spec |
| `src/terms.rs` | The emission terms of H+1, from the runtime's public functions | `mod port`: a line-for-line port of the private share and gate code (`coinbase/subnet_emissions.rs`); `alpha_outside`: who holds a subnet's alpha outside the pool (the chain's own count: `live_claims_per_subnet`) |
| `src/emission.rs` | The split of the block emission in the forecast, from the chain's own public answer about every subnet's share and gate (`get_all_emission_gate_info`); it also names the chain's settings in the output | the write of the gate's bar, which that answer reads but does not store |
| `src/sim.rs` | The exact engine: the whole block hook every block, the forecast corrections and the root and miner sales | the miners' sale (`miner_sell`: a removal of stake, with `settle_alpha_fee_to_author`, `staking/stake_utils.rs`; a Rust test holds it against the chain's own `remove_stake`, on every fifth subnet); the root claim's sale and its booking (`root_sell`; both engines use it, and a Rust test holds it against a claim by the chain's own code, on every fifth subnet); the payout of an epoch (`coinbase/run_coinbase.rs`): the undo of the recycle, what is withheld of the miners' alpha, the `MinerBurned` write; what validators keep of root's payout (`root_parts`) |
| `src/ff.rs` | The fast engine: the chain's coinbase pieces once per step | the alpha-out split of `emit_to_subnets` (`coinbase/run_coinbase.rs`); the pool tax (`coinbase/pool_liquidity_tax.rs`); the epoch bookkeeping writes (`LastEpochBlock`, `LastMechansimStepBlock`, `PendingEpochAt`, `BlocksSinceLastStep`); the gamma conversion (`subnets/gamma.rs`); the gate bar's grid read; the moving prices in closed form, and which of them move (`staking/stake_utils.rs`, `coinbase/block_step.rs`); an epoch every tempo blocks; the recycle of a root-only epoch's validator alpha (`distribute_emission`, `coinbase/run_coinbase.rs`) |
| `src/longs.rs` | The interest of open longs, in both engines, from the lending pallet's public functions | the order of the steps of `settle_long_interest` and `sell_and_burn` (`pallets/lending/src/longs.rs`), and the rate of a block (`interest.rs`) |
| `tools/loop` (`document.py`, `legacy.py`, `seeder.py`) | The file's rows from the stored values of the block, and the state that a forecast starts from | the price of a pool and its fee rate (`pallets/swap`); the value of a dissolved subnet (`staking/remove_stake.rs`); a subnet's split of its emission (`subnets/emission_weights.rs`); the accounts that hold the pools' TAO (`get_subnet_account_id`) |
| `src/follow.rs` | Whole finalized blocks as the chain ran them, on the state that the node proves | none: a header that is not the chain's is an error |
| `src/flat.rs` | The store in memory on which the forecasts run | none: no chain rule. It keeps no trie and gives no state root, so `src/follow.rs` does not use it |

## The part that reads the release: tools/bump.sh

`tools/upgrade.sh` runs its steps a to d. It also works alone, step by step to h, for a release that needs work on our
code first:

```sh
tools/bump.sh <runtime spec N, or a subtensor commit>    # needs the network
tools/bump.sh <N or commit> --src <local clone> --offline   # reads your clone; containers and cargo without network
```

It runs cargo in the pinned Rust image. `--offline` needs that image and the crates on this machine already. Each step is
one `STEP <x> ok` line:

- a. It reads subtensor's `Cargo.toml`, `Cargo.lock`, the manifests of its vendored patch crates
  and the runtime and pallet sources at that commit, and the new runtime's spec version. For each
  crate we vendor (`vendor/wasm-opt`, a stand-in) it names the source subtensor's `Cargo.lock` gives it
  (`vendor/<name>/VENDORED.md`, its `lock source:` line), and stops if that source changed or the
  crate is gone.
- b. It re-derives, from those sources, the storage declarations of every item in the loop's own decls
  files, the golden fixtures' decls files and the recorder's item lists, and stops if an item changed its
  kind, hasher or key type, or is gone. This runs
  before any file of ours changes. System, Balances and Scheduler items and lines marked SKIP are
  listed as unchecked. The items whose keys the loop builds from their names (the switches of lending, the
  gamma add-on) are held against the runtime by a Rust test (`src/items.rs`).
  Then it hashes, at the new commit, each subtensor function whose rule our code holds (every piece
  the table above names; the list, with each body's sha12 at the pinned release and
  where our code mirrors it, is `tools/bump/mirror.txt`), and stops if one changed or is gone
  (`tools/upgrade.sh` goes on, and holds the two engines against each other). The
  list includes the 2 per-block drivers, `block_step_for` and `run_coinbase_for`:
  `src/ff.rs` calls neither but re-creates their order of a block, so a step a release adds to a
  block, or a new order, stops the bump too. A comment, a blank line or an indent changes no hash;
  any change to the code does. A function that subtensor builds only for its own tests counts as gone. Exit 0 counts only with the summary `changed 0 gone 0`. A list or
  source it cannot read stops the bump too (`tools/bump/mirror.py check` exit 2).
- c. It rewrites `Cargo.toml`: every subtensor revision becomes the new commit, the polkadot-sdk
  fork and revision follow subtensor's, and the `[patch]` tables are regenerated from subtensor's.
  An entry of our own, with a path in `vendor/`, stays.
- d. It rebuilds `Cargo.lock` from subtensor's own lock file, pruned by cargo to our graph, and
  stops if unused patch entries remain.
- e. to h. Alone, it also builds the binary, runs all tests, lists the source lines that name the old runtime, prints the
  command that records a new pair of blocks (`tools/bump/record-golden.sh`), and ends with `BUMP_SUMMARY`. A pair of
  blocks recorded at an older runtime is replayed with `NATIVE_NODE_SPEC=<its spec>`.

The first problem stops the bump with one line, `BUMP STOP at step <x>: <what to check>`, and exit
code 1; a wrong command line exits 2 before anything changes. Once a step has changed `Cargo.toml`
and `Cargo.lock`, a stop, Ctrl-C, TERM, HUP or a reader of its output that quits first tries to put
them back byte for byte, and says whether it could; the copies stay in
`target/bump/<sha12>/before/` (a KILL cannot be caught: restore from there, or with
`git checkout -- Cargo.toml Cargo.lock`). A re-run to the same commit moves
the earlier run's work files into a folder `target/bump/<sha12>/earlier-<UTC time>-<pid>/`; the tool removes nothing.

## Rehearse a node that moves first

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

## What earlier moves took

From 502 to 601, before there was one command: 11 of the 17 functions that we then rebuilt had changed. It took 25 minutes
from the first look at the source to the first build that replayed a block of 601 right, and 1 hour 28 minutes to 119 of
119 live blocks. 45 files changed, 9 of them Rust.

From 601 to 602: no storage declaration changed, and of the functions on our list only the sale of root's alpha
had changed, in what happens around the sale. The program built on the source of 602, 19 minutes after the change, gave the same bytes as the
one of 601 on the same blocks.

## Block files from before an update

They stay as they are. A kept file in `data/blocks` holds the numbers of the program that wrote it, so a
series over many blocks can jump at the block of an update. `meta.version` tells the programs apart.

The files of version `0.1.0` have `price` as the plain ratio of the two reserves, `burnpct` with one fixed
miner share for every subnet (at block 9,778,824, 59 of the 139 set their own; on 18 of them the column was
wrong, by up to 0.17), yields that divide every payout by the alpha staked at the start block, a year of
365.25 days in `observed.yield_per_year`, and price drops in which root also sells the validators' share of
its payouts. From `0.2.0` on they are as
[The files and their keys](files.md) says.
