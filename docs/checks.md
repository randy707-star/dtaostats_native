# How it is checked

Part of the [dtaostats native backend](../README.md).

## How we check it against the chain

- **The next block.** `next` comes from running subtensor's own block-start code on the finalized
  state of H. Six recorded pairs from the main network, each a block and its child, all of 22 December
  2026, are replayed by `tests/run.sh <binary>`: blocks 9,778,319, 9,778,360 and 9,778,362 at spec 601,
  and 9,781,144, 9,781,199 and 9,781,200 at spec 602. Block 9,781,144 is the one in which the chain changed
  from 601 to 602. The check compares the raw bytes of the 13 counters (emissions, pending payouts, the
  price gate's bar, moving price and root proportion) and skips a value that is absent or zero on
  both sides. All 139 subnets are bit-equal on each pair, and every pin holds (the candidate's bytes, the
  emission terms and the runtime log). The child blocks pay out 7 subnet epochs, so the pairs also test
  the payout rules, and two of them, 9,778,320 and 9,781,200, move the price gate's bar. On a subnet whose epoch ran in the block, the root proportion follows from the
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
- **389 blocks in a row, across the change to runtime 602.** Every finalized block from 9,781,142 to 9,781,530
  was recorded at the head of the chain on 22 December 2026. The service of this version then ran over them with
  the network cut. It wrote a file for each of the 389, also for 9,781,144, the block of the change. Of the 388
  comparisons with the next block, 383 were equal on all 139 subnets. In the 388 blocks 137 of the 139 subnets paid
  out, 141 times in all (SN19 and SN38 have longer tempos, 7,200 and 1,440 blocks, and paid out nothing in that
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

## Tests

```sh
tests/run.sh [<binary>]
cargo fetch --locked
SKIP_WASM_BUILD=1 cargo test --release --locked
```

`tests/run.sh` runs the offline Python and shell suites with the network cut (`unshare -rn`, or
inside a namespace that has only loopback; where neither is possible it runs nothing and exits 2),
and with a binary also the six recorded pairs: 9 suites and 435 tests. The binary can be the
image's (`/app/bin/dtaostats-native-s3`) copied out, or one built on the host. Without a binary the recorded pairs and the tests that run the
binary are skipped. The Rust tests run separately: 83 with `cargo test` (63 unit
tests; in `tests/`, 4 for the fast engine, 10 refusals, 3 for the root scenarios, 1 for the basket
scenario and 2 for the root sell flag off); they need the Rust toolchain of the pinned build image and the network for the
crates. `cargo fetch --locked` comes first, for a fresh machine: one test reads the package list of all
platforms without the network, and a build fetches only the packages of its own platform.
`SKIP_WASM_BUILD=1` skips the runtime's WebAssembly blob, which the binary does
not use, as the Dockerfile and `tools/bump.sh` do. The version drill
([Update for new chain logic](upgrade.md#update-for-new-chain-logic)) runs against a prebuilt image.
The stand-in never renews the TAO/USD price feed, so on it a forecast refuses to start once the
recorded feed is older than the chain's limit of 300 blocks; the drill stays shorter than that.
