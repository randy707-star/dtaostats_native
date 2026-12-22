# Measurements

Part of the [dtaostats native backend](../README.md).

## Measured

Measured on this version, on a rented server with 8 cores at 2 GHz. The timings use a stand-in node on the
same machine that serves a recorded block of the main network, one block every 12 s.

| Measured | Result |
|---|---|
| Next block, live | 119 of 119 steps over 120 finalized blocks in a row (9,778,640 to 9,778,759, 22 December 2026): all 13 counters bit-equal on all 139 subnets, 91 epoch payouts among them; one value, the root proportion of a subnet that paid out in that block, is shown and not counted |
| Next block, in the running service | 9 of 9 comparisons on ten live blocks (9,778,815 to 9,778,824): `meter=139/139` each time |
| Next block, recorded | 3 of 3 recorded pairs of blocks: all 13 counters bit-equal on all 139 subnets, 4 epoch payouts among them; one value, the root proportion of a subnet that paid out in that block, is shown and not counted |
| Fast engine against the exact engine | The largest gap on any of the 139 subnets, block 9,778,360: price drop 0.006 percentage points at 1 day, 0.021 at 1 week, 0.099 at 4 weeks (tables under [Fast and exact](forecast.md#fast-and-exact)) |
| One forecast on 2 cores, side by side | 11.0 s |
| One forecast on one core, one after the other | 21.3 s |
| Exact engine, one scenario to 4 weeks | 1 h 48 min on one core |
| Start to the first complete file, image already built | 12.5 s after `docker compose up -d` on 2 cores, 22.8 s on one core: almost all of it is the first forecast |
| Node use | 12 HTTP posts for a block, one more when a forecast starts; 10.5 MB a block |
| Cold build, base images already pulled | 11 minutes with 4 compile jobs, the download of the crates included |
| Tests | 427 Python and shell tests with the network cut, 79 Rust tests, all pass |
| Steady numbers | A forecast from each of 15 blocks in a row (9,778,809 to 9,778,823), replayed from kept answers of a main-network node, one block every 30 s, default settings, 2 cores: 14 pairs of forecasts one block apart, 1,946 changes of a subnet's 4-week estimate (`yield_4wpct`). With no payout and no trade in between, 1,751 of them: 0.00003 percentage points in the median, 0.00087 at 9 of 10, 0.12 at most. With a trade in the subnet's pool, 195 of them: 0.00017 in the median, 0.20 at most, after a trade of 1 % of the pool. |
| Build from a clean checkout on a second server, 4 cores, the base images already there | The names it asked the resolver for: github.com, index.crates.io, static.crates.io, registry-1.docker.io and auth.docker.io. The binary came out byte-equal to the first server's. The first file came 15.7 s after the start; the first forecast took 14.7 s beside another build. |
| An earlier commit of this backend, the rules of that day | Block 9,693,197 (10 December 2026), steps of 360 blocks: 4-week estimate of SN58 -33.23 |

Not in this version:

- A backtest of the forecast over several days against what the chain did.
- Outside buying and selling, and lending: see **What is held fixed** under [The forecast](forecast.md#the-forecast).
- The part of root's dividends that the validators keep: see [Why our numbers differ](files.md#why-our-numbers-differ).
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
| One forecast, default steps | 11.0 s on 2 cores; 21.3 s on one core | Both scenarios to 4 weeks, beside the block reads |
| One forecast, `FORECAST_STEP=1800` | 6.7 s on one core | The same |
| One forecast, exact engine | 1 h 48 min for one scenario on one core | `FORECAST_STEP=1`, block 9,778,360 to 4 weeks |
| Memory | 146 MB on 2 cores, 99 MB on one | The whole service while a forecast runs |

Compose limits the service's memory to `2g`; the in-memory `/tmp` can use `256m` of it. The
container runs as a non-root user, with a read-only root filesystem, no capabilities and no new
privileges; the loop writes only to `/data` (and the in-memory `/tmp`).
