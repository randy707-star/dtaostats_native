# How it is checked

Part of the [dtaostats native backend](../README.md).

## How we check it against the chain

- **The next block.** `next` comes from running subtensor's own block-start code on the finalized state of H. Six
  recorded pairs from the main network, each a block and its child, all of 22 December 2026, are replayed by
  `tests/run.sh <binary>`: blocks 9,778,319, 9,778,360 and 9,778,362 at spec 601, and 9,781,144, 9,781,199 and
  9,781,200 at spec 602. Block 9,781,144 is the one in which the chain changed from 601 to 602. The check compares the
  raw bytes of the 13 counters (emissions, pending payouts, the price gate's bar, moving price and root proportion)
  and skips a value that is absent or zero on both sides. All 139 subnets are bit-equal on each pair, and every pin
  holds (the candidate's bytes, the emission terms and the runtime log). The child blocks pay out 7 subnet epochs, so
  the pairs also test the payout rules, and two of them, 9,778,320 and 9,781,200, move the price gate's bar. On a
  subnet whose epoch ran in the block, the root proportion follows from the epoch's payout per neuron, which our light
  state does not hold: there `tools/verify/verify.py` prints that one value and does not count it. The replay uses the
  parent's stored price feed and a fixed stand-in block author.
- **Live blocks in a row.** On 22 December 2026 the engine was fixed first, and then 120 finalized
  blocks in a row were recorded at the head of the chain, 9,778,640 to 9,778,759. The engine stepped
  each of the first 119 once, with the network cut, and `tools/verify/verify.py` compared the result
  with the next block: all 139 subnets bit-equal on the 13 counters, all 119 times. The steps pay out
  91 epochs of 90 subnets, and one of them, to block 9,778,680, moves the price gate's bar. The binary of
  this version gives the same bytes on all 119 as the one fixed before the recording. The 120 files are
  not in this repository; the meter below repeats the check on every block you run.
- **389 blocks in a row, across the change to runtime 602.** Every finalized block from 9,781,142 to 9,781,530
  was recorded at the head of the chain on 22 December 2026. The service of this version then ran over the recording
  alone, without forecasts. (Four items that only the forecast reads, for the interest of open longs, were not
  recorded and count as absent.) It wrote a file for each of the 389, also for 9,781,144, the block of the change. Of
  the 388 comparisons with the next block, 383 were equal on all 139 subnets. In the 388 blocks 137 of the 139 subnets
  paid out, 141 times in all (SN19 and SN38 have longer tempos, 7,200 and 1,440 blocks, and paid out nothing in that
  time). The other five comparisons:
  - *9,781,267, one value of SN44.* Its owner set a new split of the subnet's alpha in that block. With that the
    chain gave what was waiting in `PendingGammaEmission` to the old receivers, so it was 0 at the end of the
    block. Nobody can know this one block before.
  - *9,781,394, 9,781,404, 9,781,457 and 9,781,466, the root proportion only:* of SN134, of 49 subnets, of SN134
    again, and of SN18 and SN108. In each block the chain takes the waiting root dividends of one validator
    and puts them into the validator's basket. What cannot be kept there, for example because the validator
    has no root stake left, it recycles instead, just before it computes the root proportion. The start state
    does not hold these rows per validator, so our value was lower, by 0.0011 % at most. With the recycled alpha
    taken off, all 53 values come out to the last digit. The `root_prop` in the file is not touched by this: it
    is read from the chain.
- **Whole blocks, with their transactions.** The checks above step the state of a block without the transactions of
  the next. `tools/loop/follow.py` leaves nothing out: this program runs a finalized block as the chain ran it, with
  every transaction in it, and must end with the chain's own block header. That header holds the state root, a hash
  over every value the chain stores, so an equal header means that every value is equal, not only the 13 counters. As
  a second look each value that the block wrote is read from the node and compared. From the second block on the run
  starts from the state it has computed itself. The state is too large to load: the program asks the node for the
  pieces of the state tree that a block touches, and each piece proves itself by its hash. So the check needs no copy
  of the chain, about 80 MB of memory and about a second for a block of 12. Try it on your node, on its last hundred
  blocks; it only reads:

  ```sh
  docker compose run --rm --entrypoint python3 native tools/loop/follow.py --from -99 --blocks 100
  ```

  A block ends with one line such as
  `block=9783987 same=yes extrinsics=8 values_written=4453 values_differ=0 own_state=yes ms=765`. The parts of the
  forecast that rebuild a chain function (the fast engine) are not in this check: those are held against the exact
  engine, below.
- **What we wrote ourselves, against the chain's own code.** Both engines take the sale of root's alpha, the miners'
  sale and the payout of an epoch from our code, so a comparison of the two shows nothing about these. Three Rust
  tests do, each from one recorded block of the main network. Our sale of root's alpha runs beside a claim by the chain,
  and our miners' sale beside the chain's `remove_stake`: the same TAO comes out, and every recorded value is the same
  afterwards, but for the stake itself. The third runs the chain's payout of an epoch and holds what it withholds of
  the miners' alpha for the subnet's owner against the part that our code takes.
- **Every block the loop reads.** For consecutive blocks the loop processes, the meter compares the 13
  counters predicted at the earlier block with the values the finalized child holds, which can
  include later writes in that block. There is no comparison for the first block processed, after a
  gap, or when the parent hash differs. The result is in `meta.native_meter`, running totals in
  `meta.native_meter_total`, and the log line shows `meter=<subnets equal>/<subnets compared>`. The
  root proportion of a subnet whose epoch ran in the block, named above, is not counted: it stands in
  `meta.native_meter.not_counted`, with our value and the chain's. So `meter=139/139` is the normal
  reading, with or without a payout in the block.

- **The fast engine against the exact one.** The exact engine ran both scenarios block by block over the
  whole four weeks from block 9,781,145, one block after the chain changed to runtime 602; the gaps are under
  [Fast and exact](forecast.md#fast-and-exact). It ran with the program (its sha256 begins with
  `29c5eedc543a`) that has all the rules of this version and the chain's code of 602. One thing has changed
  since, and it moves no number of a forecast: this version also takes the one block in which the chain
  changes its code. From the same block it gives the same first 720 blocks with the exact engine and the same
  four weeks with the fast one, in both scenarios, to the last digit on all 139 subnets. So the exact runs
  count for this version.

The forecast (`sim`) is a model, not a measurement, and no backtest has checked it yet.
[docs/design.md](design.md) says what it assumes, what "exact" covers and how restarts work.

## Cross-check with the Python program

An earlier build of this program, at runtime 497, was compared with the Python program: both
forecast four weeks from block 9,631,888 with nobody selling, each with its own code. The yields were
bit-equal on 126 of 128 subnets at 1 day, 1 week and 4 weeks (by the rule both used then: all payouts over the
alpha staked at the start block), and the price drops agreed on all 128
within 0.0000000000001 percentage points. The two subnets that differed, 74 and 90, are the ones where the
chain recycles the withheld miner share; this program recycles it as the chain does, the Python
program burned it. The comparison has not been repeated since: the chain's rules have
changed (the price gate, the discount for recent buying, the pool tax), and so has our yield, so those
figures say nothing about today's numbers.

## The site's rules, side by side

[Why our numbers differ](files.md#why-our-numbers-differ) names two rules by which the file of dtaostats.io
counts. This command counts one block by them, next to the program as shipped:

```sh
docker compose run --rm --entrypoint python3 native tools/loop/compare.py --block <N> \
  --rules old-sharing,validators-keep:8.94 --out /data/compare --site /data/site.json
```

Save the site's `dtaostats.json` as `data/site.json` first. N is the block that it names: a usual node still has
it for about 50 minutes. For our pair of 22 December 2026, block 9,781,490 in both files, it printed:

```
The 4-week estimate (yield_4wpct) at block 9781490, in points
against the site's file /data/site.json (block 9781490):
  as this program ships it: median 0.916, largest 26.32 (SN80), 73 of 139 subnets within 1 point
  by old-sharing,validators-keep:8.94: median 0.038, largest 7.21 (SN70), 136 of 139 subnets within 1 point
every subnet: /data/compare/comparison.csv
```

The three subnets outside 1 point in the last line but one are SN44, SN70 and SN118: their owners had just set a
new split, which the site's file did not have yet ([the proof](files.md#why-our-numbers-differ)). The four pairs we
have of 22 December 2026, each as median, largest, and subnets within 1 point:

| Our block | The site's file, block | Runtime | As this program ships it | By the two rules |
|---|---|---|---|---|
| 9,778,360 | 9,778,411 | 601 | 0.78, 26.22 (SN80), 79 | 0.027, 0.49 (SN130), 139 |
| 9,778,824 | 9,778,825 | 601 | 0.80, 26.19 (SN80), 78 | 0.033, 0.20 (SN103), 139 |
| 9,781,083 | 9,781,083 | 601 | 0.84, 26.86 (SN80), 79 | 0.035, 0.21 (SN16), 139 |
| 9,781,490 | 9,781,490 | 602 | 0.92, 26.32 (SN80), 73 | 0.038, 7.21 (SN70), 136 |

The first pair is 51 blocks apart, so it holds more trading. The first three blocks were made by the rules of
runtime 601, and this version holds those of 602: with `--block` it refuses them in one line, because a count by
the wrong rules would look like a right one. Their rows come from the same engine, started by hand on the states
we had kept (`NATIVE_NODE_SPEC=601`; the forecasts of the two builds are the same from the same block).

The rules:

- **`old-sharing`**: a subnet's share of the TAO is its moving price times (1 - its miner burn), over the sum of all
  subnets, with no cut for recent buying. Then the price gate, share / (1 + (bar / share)^3), around a bar that
  starts at the chain's stored one and becomes the 48th largest of these shares every 360 blocks. Then a subnet
  whose emission is switched off gets nothing.
- **`validators-keep:8.94`**: validators keep 8.94 % of every root payout, on every subnet. The number was read out
  of the site's numbers, the site has not told it to us. The chain does not know it, so it stands on the command
  line and is no default.
- **`--site`** can be left out: the two counts are then laid against each other.

It is a comparison, and it cannot reach the file that the service serves:

- `--out` must name a new folder. The service's own folder and the ones it keeps in it are refused, and so is any
  folder that is there already. A run that does not get to its end removes the folder that it made, so the same
  command can be run again.
- Delete the folder when you have read it: a web server that serves the whole data folder would serve it too.
- The service has no option and no setting for it.
- Every result counted this way says in its `meta.comparison` that it is no forecast of this program, and names the
  rules. The forecast and the loop refuse a result with that key.
- Without the option not one byte of a result changes. A test holds this at block 9,778,360 in both scenarios
  (`tests/simulate_fast.rs`); at block 9,781,490 we checked it by hand.

## Tests

```sh
tests/run.sh [<binary>]
cargo fetch --locked
SKIP_WASM_BUILD=1 cargo test --release --locked
```

`tests/run.sh` runs the offline Python and shell suites with the network cut (`unshare -rn`, or
inside a namespace that has only loopback; where neither is possible it runs nothing and exits 2),
and with a binary also the six recorded pairs: 12 suites and 487 tests. The binary can be the
image's (`/app/bin/dtaostats-native-s3`) copied out, or one built on the host. Without a binary the recorded
pairs and the tests that run the binary are skipped. `SKIP_SUITES="<name> <name>"` leaves suites out.

The Rust tests run separately: 100 with `cargo test` (76 unit tests in `src/`; those in `tests/`
run the finished program: the fast engine, the refusals, the root scenarios). They need the Rust toolchain
of the pinned build image and the network for the crates. `cargo fetch --locked` comes first, for a fresh
machine: one test reads the package list of all platforms without the network, and a build fetches only the
packages of its own platform. `SKIP_WASM_BUILD=1` skips the runtime's WebAssembly blob, which the binary does
not use, as the Dockerfile and `tools/bump.sh` do.

`tools/upgrade.sh` runs them all in containers, but for the two suites that check files you may have changed
(`compose` and `no-node-address`). It must know which failures a new rule of the chain explains, so a unit test
that replays a recorded block has a name that ends in `_on_a_recorded_block`, and one that runs the chain's payout of an
epoch a name that ends in `_in_the_chains_own_payout`; a test holds that too. The version drill
([Rehearse a node that moves first](upgrade.md#rehearse-a-node-that-moves-first)) runs against a prebuilt image.
The stand-in never renews the TAO/USD price feed, so on it a forecast refuses to start once the
recorded feed is older than the chain's limit of 300 blocks; the drill stays shorter than that.
