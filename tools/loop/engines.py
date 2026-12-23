"""The two engines on one block: how far is the fast forecast from the exact one?

  docker compose run --rm --entrypoint python3 native tools/loop/engines.py --out /data/engines [--days 28]

The exact engine runs the chain's own block hook in every block. The fast one, which the service uses, rebuilds parts of
it (tools/bump/mirror.txt), and a new release of the chain can change those. So tools/upgrade.sh asks this for every new
runtime. Both engines forecast the same block here, in both selling scenarios, with the settings of the service; only the
fast one's steps are always the default ones, for which LIMITS were measured. The distance of a subnet at a horizon is the
largest one between any two numbers that the file would show for it there, in points. The engines differ when one subnet,
or the median of all, is above LIMITS: a changed rule can move one subnet far, or every subnet a little.

One row per horizon, printed when the exact engine gets there. At the first one where they differ it ends, and names each
subnet above the limit.

Both start from the same state, so what is missing in it is missing in both. Beside them one more run of the exact engine,
a day long, logs each storage item that the chain reads and the state does not hold. unread.txt names those that move no
number; any other one is printed, as something to read.

The block is the newest final one of the node, read as the service reads it, or with --seed a recorded one.
--days is how far ahead: 1 (the default), 7 or 28. --out is a new folder: fast/ and exact/ with the engines' files, reads/,
and engines.csv with every subnet's distances.
Exit 0: they give the same. 3: they differ. 1: no answer, the last line says why. 2: a wrong argument.
"""
import argparse
import csv
import json
import os
import signal
import statistics
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import config  # noqa: E402
import document  # noqa: E402
import forecast  # noqa: E402
import loop  # noqa: E402
import seeder  # noqa: E402

# Horizon: the distance in points above which the engines differ, for one subnet and for the median of all. On runtime 602
# (block 9,783,529) the largest are 0.008, 0.011 and 0.049, the medians 0.0001, 0.0008 and 0.0024.
LIMITS = {7200: (0.05, 0.001), 50400: (0.1, 0.005), 201600: (0.15, 0.01)}
WORDS = {7200: "1 day", 50400: "1 week", 201600: "4 weeks"}
UNREAD = os.path.join(_HERE, "unread.txt")


def newest_state(cfg, **kw):
    """The file of the state at the finalized head, read and written by the service's own code."""
    service = loop.Loop(cfg, **kw)
    service.rpc.new_block()
    info = seeder.read_info(service.rpc, service._read_head(), service.decls)
    seed = seeder.read_seed(service.rpc, info, service.decls, service.endpoint)
    path = service._sim_seed(seed, cfg.out_dir, info["block"])
    if path is None:
        raise seeder.NodeError(f"the node did not serve the whole state of block {info['block']}")
    return path


def run(cfg, step, seed, out, horizons, at_horizon=lambda h: None):
    """One forecast into the new folder out; False when it failed. at_horizon(h): the exact engine is at h."""
    os.mkdir(out)
    # side by side also on one core: only so the exact engine hands out a horizon before its end
    return not forecast.main(["--parallel", "on", "--root-sell", cfg.root_sell_rule, cfg.bin, step, seed, seeder.DECLS,
                              out, "--label", "e", "--blocks", str(horizons[-1]), "--horizons", ",".join(map(str, horizons)),
                              "--oracle", "maintained", "--corrections", "on"], at_horizon)


def numbers(out, horizons, upto=None):
    """The published numbers in the folder of a run, {netuid: {scenario: {horizon key: cell}}}; upto: at that horizon."""
    with open(os.path.join(out, forecast.result_name("e", upto)), encoding="utf-8") as f:
        doc = json.load(f)
    return document.sim_groups(doc | {"sim_block": 0}, sorted(map(int, doc["subnets"])), horizons, 0)[0]


def distances(a, b, h):
    """{netuid: the largest distance at horizon h}, without the subnets that have no number in either; a number that only
    one of the two has is infinitely far."""
    key, far = document.horizon_key(h), {}
    for n in b:
        pairs = [(a[n][s][key].get(k), b[n][s][key].get(k)) for s in b[n] for k in (a[n][s][key].keys() | b[n][s][key].keys()) - {"reason"}]
        for u, v in pairs:
            if u is not None or v is not None:
                far[n] = max(far.get(n, 0.0), float("inf") if u is None or v is None else abs(u - v))
    if not far:
        raise ValueError(f"neither engine has a number at {WORDS[h]}")
    return far


HEAD = f"  {'in points':<10}{'largest':>10}{'(limit)':>10}{'median':>10}{'(limit)':>10}   above its limit"


def row(h, far):
    """(the lines of horizon h, do the engines differ there)."""
    one, middle = LIMITS[h]
    median = statistics.median(far.values())
    over = sorted((n for n in far if far[n] > one), key=lambda n: -far[n])
    differ = bool(over) or median > middle
    lines = [f"  {WORDS[h]:<10}{max(far.values()):>10.4f}{f'({one:g})':>10}{median:>10.4f}{f'({middle:g})':>10}   "
             f"{len(over)} of {len(far)} subnets: {'they differ' if differ else 'the same'}"]
    for i in range(0, len(over), 6):
        lines.append("    " + "  ".join(f"SN{n} {far[n]:.4f}" for n in over[i:i + 6]))
    return lines, differ


class Differ(Exception):
    """The engines differ at a horizon: nothing after it can make them the same."""


def start_reads(cfg, seed, out):
    """The run that logs the reads of what the state does not hold, into out/reads.txt."""
    return forecast.launch(cfg.bin, seed, seeder.DECLS, out, ["--label", "r", "--blocks", "7200", "--horizons", "7200", "--oracle",
                           "maintained", "--corrections", "on", "--unseeded-log", os.path.join(out, "reads.txt")],
                           "root-miner", ["--root-sell", cfg.root_sell_rule])


def new_reads(log):
    """The storage items of such a log that are neither in our state (decls.txt) nor in unread.txt."""
    with open(UNREAD, encoding="utf-8") as f, open(seeder.DECLS, encoding="utf-8") as d:
        known = {ln.split()[0] for ln in f if ln.strip() and not ln.startswith("#")} | {".".join(ln.split()[:2]) for ln in d}
    with open(log, encoding="utf-8") as f:
        return sorted({ln.split()[1] for ln in f if ln.startswith("ITEM ")} - known)


def main(argv=None, env=None, **kw):
    ap = argparse.ArgumentParser(description="The fast engine against the exact one on one block.")
    ap.add_argument("--out", required=True, metavar="FOLDER", help="a new folder for the results")
    ap.add_argument("--seed", metavar="FILE", help="a recorded block with the whole state of a forecast (default: the node's newest)")
    ap.add_argument("--days", type=int, choices=[h // 7200 for h in LIMITS], default=1, help="how far ahead (default 1)")
    args = ap.parse_args(argv)
    cfg = config.load({**(os.environ if env is None else env), "SIM_CMD": "", "OUT_DIR": args.out})
    horizons = [h for h in LIMITS if h <= args.days * 7200]
    try:
        os.mkdir(args.out)
        path = args.seed or newest_state(cfg, **kw)
        with open(path, encoding="utf-8") as f:
            seed = json.load(f)
    except (OSError, ValueError, seeder.NodeError, seeder.NodeRefused) as e:
        print(f"engines: no state to start from: {e}")
        return 1
    os.environ["NATIVE_NODE_SPEC"] = str(seed["spec_version"])  # the chain may still run the runtime before this build's
    signal.signal(signal.SIGTERM, forecast.on_term)
    out, reads = {name: os.path.join(args.out, name) for name in ("fast", "exact")}, os.path.join(args.out, "reads")
    far, differ = {}, False

    def compare(h, upto=None):
        far[h] = distances(numbers(out["fast"], horizons), numbers(out["exact"], horizons, upto), h)
        lines, found = row(h, far[h])
        print(*lines, sep="\n", flush=True)
        if found:
            raise Differ

    logging = start_reads(cfg, path, reads)
    try:
        if not run(cfg, config.DEFAULTS["FORECAST_STEP"], path, out["fast"], horizons):
            print("engines: the fast engine gave no result")
            return 1
        print(f"the fast engine's distance from the exact one, from block {seed['block']}, both scenarios:", HEAD, sep="\n", flush=True)
        try:
            if not run(cfg, "1", path, out["exact"], horizons, lambda h: compare(h, h)):
                print("engines: the exact engine gave no result")
                return 1
            for h in horizons:
                if h not in far:
                    compare(h)
        except Differ:
            differ = True
        except ValueError as e:
            print(f"engines: {e}")
            return 1
        if logging.wait():
            print(f"engines: the run that logs the reads failed: {forecast.tail(os.path.join(reads, 'stderr.log'))}")
            return 1
    finally:
        forecast.stop([logging])
    with open(os.path.join(args.out, "engines.csv"), "x", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["netuid", *(WORDS[h] for h in far)])
        w.writerows([n, *(f"{far[h][n]:.6f}" if n in far[h] else "" for h in far)] for n in sorted(set().union(*far.values())))
    unknown = new_reads(os.path.join(reads, "reads.txt"))
    if unknown:
        print(f"to read: the chain's own code reads what our start state does not hold: {', '.join(unknown)}; it belongs into "
              "tools/loop/decls.txt, or into tools/loop/unread.txt when it moves no number")
    return 3 if differ else 0


if __name__ == "__main__":
    sys.exit(main())
