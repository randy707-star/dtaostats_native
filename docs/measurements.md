# Measurements

Part of the [dtaostats native backend](../README.md).

## Measured

Measured on this version, on a rented server with 8 cores at 2 GHz and 16 GB of memory, with a node of the main
network on the same machine, runtime 602.

| Measured | Result |
|---|---|
| Next block, live | 119 of 119 steps over 120 finalized blocks in a row (9,778,640 to 9,778,759, 22 December 2026): all 13 counters bit-equal on all 139 subnets, 91 epoch payouts among them; one value, the root proportion of a subnet that paid out in that block, is shown and not counted |
| Whole blocks, with their transactions | 1,350 finalized blocks in a row (9,784,639 to 9,785,988), in two runs one after the other (900 and 450), with all their 24,865 transactions: every one ends in the state root of the chain's own header. |
| Next block, in the running service | 606 blocks in a row (9,785,391 to 9,785,996), 2.0 hours beside a live node, none left out, no restart: all 13 counters equal on all 139 subnets in 597 of 606 blocks; in the other 9 only the root proportion of some subnets, by at most 1.9 parts in a million |
| The version before this one, 13.9 hours beside the same node, from 00:07 UTC on 23 December 2026 | 4,169 blocks in a row (9,781,664 to 9,785,832), none left out, no restart, healthy at each of 833 looks, one a minute, and at most 222 MB of memory at a look; at most 18.1 s between two files. Next block equal on all 139 subnets in 4,129 of 4,168. In 38 of the others only the root proportion of some subnets, by at most 0.0004 %; in one, 9,781,675, what was waiting in `PendingGammaEmission` of SN118 was 0 at the end of the block. Both kinds stand under [How we check it](checks.md#how-we-check-it-against-the-chain) |
| Next block, recorded | 6 of 6 recorded pairs of blocks, at runtimes 601 and 602 and at the change between them: all 13 counters bit-equal on all 139 subnets, 7 epoch payouts among them; one value, the root proportion of a subnet that paid out in that block, is shown and not counted |
| Fast engine against the exact engine | From 6 start blocks, both scenarios, all 139 subnets: at most 0.008 points apart after a day, 0.013 after a week, 0.053 after four weeks; half of the four-week numbers within 0.0025 (tables under [Fast and exact](forecast.md#fast-and-exact)) |
| One forecast on 2 cores, side by side | 7.2 s |
| One forecast on one core, one after the other | 13.9 s |
| From reading a block to its file, with the forecast of that block | 8.5 s in the median on 2 cores, 12.6 s at 95 of 100 |
| Exact engine, both scenarios to 4 weeks, side by side on 2 cores | 27 to 31 minutes |
| Start to the first complete file, image already built | 9.3 s after `docker compose up -d` on 2 cores, 15.6 s on one core: almost all of it is the first forecast |
| A move from runtime 601 to 602, one command | In service after 15 minutes, the build of all crates included; 39 minutes to the end of the four-week comparison: [What it takes](upgrade.md#one-command) |
| Node use | 12 HTTP posts for a block, one more when a forecast starts; 10.5 MB a block |
| Cold build, base images already pulled | 8 to 10 minutes, the download of the crates included |
| Tests | 487 Python and shell tests with the network cut, 100 Rust tests, all pass |
| One day against the chain, 139 subnets | TAO at another subnet than foretold: 0.45 % of all, against 0.94 % for the guess that all stays as it was. The day's yield and price: no better than that guess ([the whole day](checks.md#one-day-against-the-chain)) |
| Interest of the open longs against the chain's own charges | 25 charges on 15 subnets: the TAO burned equal to 1 rao ([how](checks.md#how-we-check-it-against-the-chain)) |
| Steady numbers | The two hours of service above: 599 pairs of forecasts from one block and the next, 83,261 changes of a subnet's 4-week estimate (`yield_4wpct`). With no trade on that subnet and no payout in between, 81,032 of them: 0.0001 percentage points in the median, 0.0018 at 9 of 10, 0.019 at 99 of 100. With a trade on that subnet, 1,972 of them: 0.0004 in the median, 0.027 at 9 of 10, 2.6 at most, after a sale of 7.8 % of the pool (SN16). With a payout, 257 of them: 0.0019 in the median, 0.065 at 9 of 10, 1.3 at most (SN108, which withheld another part of its miners' alpha than at the payout before). A trade on one subnet moves the others too, for the chain gives less to a subnet that was just bought, and the others get it: a purchase of 3,000 TAO on SN51 (block 9,785,580) moved the estimate of SN57 by 1.4 points, the most that any subnet moved without a trade or a payout of its own |
| Build from a clean checkout on a second server, 4 cores, the base images already there (the version before this one) | The names it asked the resolver for: github.com, index.crates.io, static.crates.io, registry-1.docker.io and auth.docker.io. The binary came out byte-equal to the first server's. The first file came 15.7 s after the start; the first forecast took 14.7 s beside another build. |
| An earlier commit of this backend, the rules of that day | Block 9,693,197 (10 December 2026), steps of 360 blocks: 4-week estimate of SN58 -33.23 |

Not in this version:

- A comparison of the forecast with what the chain did over more than a day.
- Outside buying and selling, and new lending positions: see **What is held fixed** under [The
  forecast](forecast.md#the-forecast).
- A bundled node: the loop reads a full or archive node that you run or can reach.

## Resources and node use

Measured with a stand-in node serving recorded main-network storage, unless the row says otherwise.
A post is one HTTP round trip and can carry several JSON-RPC requests.

| What | Measured | How |
|---|---|---|
| One block at the head | 12 posts, 10.5 MB; 13 when the block starts a forecast (the gamma post, below) | 22 December 2026, 139 subnets. In general 2 + R + S posts: the head read, the block information, R key-page posts and S storage posts. R = the pages of the longest paged map, less 1 (today 8: `AlphaDividendsPerSubnet`, 8,774 keys, 1,000 a page); S = the storage values, 500 keys a request and 32 requests a post (`BATCH_REQUESTS`; today 2) |
| The first block after a start | the same posts; the block information has 1 request less (no request for a block hash yet) | From the code |
| A missed block within the catch-up limit | 1 + R + S posts (no head read); 1 more post of 1 request only when the block's own hash was not carried | From the code: each block read at its own hash; the first missed block's hash comes in the head's block-information post |
| A block that starts a forecast | one more post with one request | From the code: the gamma add-on, when the start state has gamma targets |
| A poll with no new block | 1 post | From the code: the finalized head read again |
| One forecast, default steps | 7.2 s on 2 cores; 13.9 s on one core | Both scenarios to 4 weeks |
| One forecast, `FORECAST_STEP=1800` | 5.2 s on one core | The same |
| One forecast, exact engine | 27 to 31 minutes on 2 cores | `FORECAST_STEP=1`, both scenarios to 4 weeks |
| Memory of the running service | up to 244 MB | The highest reading of `docker stats` in all our runs of this version: on one core, after 1,175 blocks. In an hour of readings, with the names of 7,200 block files in the folder, it was at most 226 MB on 2 cores and 163 MB on one. The programs hold 36 MB between two forecasts and up to 197 MB while one runs. The rest is what the kernel keeps for the files. It gives that back when memory is short, and it can be more when other programs read the block files again and again. README rounds up to 300 MB |

Compose limits the service's memory to `2g`; the in-memory `/tmp` can use `256m` of it. The
container runs as a non-root user, with a read-only root filesystem, no capabilities and no new
privileges; the loop writes only to `/data` (and the in-memory `/tmp`).
