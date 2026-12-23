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
- **Every block the loop reads.** For consecutive blocks the loop processes, the meter compares the 13
  counters predicted at the earlier block with the values the finalized child holds, which can
  include later writes in that block. There is no comparison for the first block processed, after a
  gap, or when the parent hash differs. The result is in `meta.native_meter`, running totals in
  `meta.native_meter_total`, and the log line shows `meter=<subnets equal>/<subnets compared>`. The
  root proportion of a subnet whose epoch ran in the block, named above, is not counted: it stands in
  `meta.native_meter.not_counted`, with our value and the chain's. So `meter=139/139` is the normal
  reading, with or without a payout in the block.

The forecast (`sim`) is a model, not a measurement, and no backtest has checked it yet.
[docs/design.md](design.md) says what it assumes, what "exact" covers and how restarts work.

## Cross-check with the Python program

An earlier build of this program, at runtime 497, was compared with the Python program: both
forecast four weeks from block 9,631,888 with nobody selling, each with its own code. The yields were
bit-equal on 126 of 128 subnets at 1 day, 1 week and 4 weeks, and the price drops agreed on all 128
within 0.0000000000001 percentage points. The two subnets that differed, 74 and 90, are the ones where the
chain recycles the withheld miner share; this program recycles it as the chain does, the Python
program burned it. The comparison has not been repeated on runtime 601: the chain's rules have
changed since (the price gate, the discount for recent buying, the pool tax), so those figures say
nothing about today's numbers.

## Tests

```sh
tests/run.sh [<binary>]
SKIP_WASM_BUILD=1 cargo test --release --locked
```

`tests/run.sh` runs the offline Python and shell suites with the network cut (`unshare -rn`, or
inside a namespace that has only loopback; where neither is possible it runs nothing and exits 2),
and with a binary also the six recorded pairs: 9 suites and 435 tests. The binary can be the
image's (`/app/bin/dtaostats-native-s3`) copied out, or one built on the host. Without a binary the recorded pairs and the tests that run the
binary are skipped. The Rust tests run separately: 83 with `cargo test` (63 unit
tests; in `tests/`, 4 for the fast engine, 10 refusals, 3 for the root scenarios, 1 for the basket
scenario and 2 for the root sell flag off); they need the Rust toolchain of the pinned build image and the network for the
crates. `SKIP_WASM_BUILD=1` skips the runtime's WebAssembly blob, which the binary does
not use, as the Dockerfile and `tools/bump.sh` do. The version drill
([Update for new chain logic](upgrade.md#update-for-new-chain-logic)) runs against a prebuilt image.
The stand-in never renews the TAO/USD price feed, so on it a forecast refuses to start once the
recorded feed is older than the chain's limit of 300 blocks; the drill stays shorter than that.
