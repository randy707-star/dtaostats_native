# Moving to a new runtime

Part of the [dtaostats native backend](../README.md).

## Update for new chain logic

**Where the chain logic is.** The binary links subtensor's own runtime crates at the commit pinned
in `Cargo.toml` and calls the runtime's code; it does not patch subtensor. Our code around it is
in one module per job. Where a piece of runtime code is private to its crate, we rebuild it, and
those rebuilds are what to review against the new source:

| Module | What it runs | Rebuilt runtime code to review |
|---|---|---|
| `src/main.rs` (`step`) | The next-block replay: the runtime's block-start hook on the seed | none |
| `src/drain.rs` | The drain observer: reads each epoch's drained pending emission from the runtime's own writes | the write order of `run_coinbase` and `drain_pending` it relies on (`coinbase/run_coinbase.rs`), which the exact engine's drain corrections use |
| `tools/verify/verify.py` | The offline check of a replayed block against the chain's record, on the 13 counters | the emit-set and drained-set rules (`coinbase/subnet_emissions.rs`, `coinbase/run_coinbase.rs`), written from the spec-497 source and compared line by line with 601; at 602 those files are the same, byte for byte. `tools/bump.sh` lists the lines that name the spec |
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
tools/bump.sh <runtime spec N, e.g. 602>                      # subtensor's tag vN: needs the network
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
  crate we vendor (none at 602) it names the source subtensor's `Cargo.lock` gives it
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
  A `[patch]` of our own sits above them and stays as it is (none at 602).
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
- `cargo fetch --locked`, then `SKIP_WASM_BUILD=1 cargo test --release --locked`: the fast engine at step 1 within tolerance of
  the exact engine, both scenarios, 720 blocks from block 9,778,360, and its gate bar reads
  (`tests/simulate_fast.rs`); the scenario and refusal tests.
- When the spec changed: record a new pair at a block of the new spec with
  `tools/bump/record-golden.sh` on your own node, then run both again.
- At each spec move: check the Lending pallet's name and its 4 items (3 switches and
  `TotalPositions`), which the loop reads at every block (see [Known limits](operations.md#known-limits)). The four
  items the forecast reads (the longs' totals, the lending settings) are in `tools/loop/decls.txt` and checked with
  the rest.

The pins reach only as far as the recorded blocks (7 epoch payouts among them) and the 720-block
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

## Block files from before an update

They stay as they are. A kept file in `data/blocks` holds the numbers of the program that wrote it, so a
series over many blocks can jump at the block of an update. `meta.version` tells the programs apart.

The files of version `0.1.0` have `price` as the plain ratio of the two reserves, `burnpct` with one fixed
miner share for every subnet (at block 9,778,824, 59 of the 139 set their own; on 18 of them the column was
wrong, by up to 0.17), yields that divide every payout by the alpha staked at the start block, a year of
365.25 days in `observed.yield_per_year`, and price drops in which root also sells the validators' share of
its payouts. From `0.2.0` on they are as
[The files and their keys](files.md) says.
