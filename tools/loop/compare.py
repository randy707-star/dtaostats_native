"""One block, counted twice: as this program ships it, and by two rules of the file of dtaostats.io.

  docker compose run --rm --entrypoint python3 native tools/loop/compare.py --block 9778824 \\
      --rules old-sharing,validators-keep:8.94 --out /data/compare --site /data/site.json

This lays the two files side by side (docs/checks.md). It is not a forecast of this program, and it cannot reach the
files that the service serves:
- --out must be named, and it is a new folder, made here. A folder that is there already is refused, and so are the
  folder of the service (OUT_DIR) and the folders the service keeps in it (blocks, sim, tmp). A run that does not
  get to its end removes the folder again.
- The service has no such option. A result made by these rules says so (meta.comparison), and neither the forecast
  (forecast.py) nor the loop (simrunner.py) takes a result with that key.

--rules are the engine's (src/compare.rs): old-sharing, validators-keep:<percent>, or both with a comma between.
--site is a dtaostats.json of the site, from about the same block. Without it the two counts are laid side by side.

It leaves in --out:
  block-<N>/                    the files of the block as loop.py --block N writes them: the program as shipped
  miners_hold/, miners_sell/    the engine's files of the two scenarios by the rules given
  comparison.csv                yield_4wpct of every subnet: as shipped, by the rules, and in the site's file
and prints how far the estimates are apart.
"""
import argparse
import csv
import json
import os
import re
import shutil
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

RULE = re.compile(r"old-sharing|validators-keep:\d{1,2}(\.\d+)?")
KEPT_BY_THE_SERVICE = (document.BLOCKS_DIR, "sim", "tmp")  # its own folders in OUT_DIR
CSV_NAME = "comparison.csv"


class Refused(Exception):
    """An argument this program does not take. Nothing was read or written."""


class Block(loop.Loop):
    """loop.py --block N, which also leaves at `state` the state file its forecast started from."""

    def __init__(self, cfg, state, **kw):
        super().__init__(cfg, **kw)
        self.state = state

    def _own_forecast(self, sim_seed, *how):
        shutil.copyfile(sim_seed, self.state)
        return super()._own_forecast(sim_seed, *how)


def check_rules(text):
    parts = text.split(",")
    if not all(RULE.fullmatch(x) for x in parts) or len({x.split(":")[0] for x in parts}) != len(parts):
        raise Refused(f"--rules takes old-sharing and validators-keep:<percent>, each once, with a comma between, not {text!r}")
    return text


def new_folder(path, service):
    """Make the folder that --out names, and give its full path."""
    here, home = os.path.realpath(path), os.path.realpath(service)
    kept = [os.path.join(home, d) for d in KEPT_BY_THE_SERVICE]
    if here == home or any(here == d or here.startswith(d + os.sep) for d in kept):
        raise Refused(f"--out {path} is a folder of the service (OUT_DIR={service}): name a new one, such as "
                      f"{os.path.join(service, 'compare')}")
    if os.path.lexists(here):
        raise Refused(f"--out {path} is there already: name a new folder")
    try:
        os.makedirs(here)
    except OSError as e:
        raise Refused(f"--out {path} cannot be made: {e.strerror or e}")
    return here


def site_estimates(path):
    """(the block of a dtaostats.json of the site, {netuid: its yield_4wpct})."""
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        found = {int(k[2:]): float(v["yield_4wpct"]) for k, v in doc.items()
                 if re.fullmatch(r"sn\d+", k) and v.get("yield_4wpct") is not None}
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as e:
        raise Refused(f"--site {path} is not a dtaostats.json with yield_4wpct: {e}")
    if not found:
        raise Refused(f"--site {path} has no yield_4wpct")
    return doc.get("block"), found


def as_shipped(folder):
    """{netuid: yield_4wpct} of the block's own file."""
    with open(os.path.join(folder, document.LATEST), encoding="utf-8") as f:
        doc = json.load(f)
    return {int(k[2:]): v["yield_4wpct"] for k, v in doc.items() if re.fullmatch(r"sn\d+", k) and v["yield_4wpct"] is not None}


def by_the_rules(out, label, block, horizons):
    """{netuid: yield_4wpct} of the engine's two result files, by the published file's own formula."""
    subnets = {}
    for name, _ in forecast.SCENARIOS:
        with open(os.path.join(out, name, f"sim-{label}.json"), encoding="utf-8") as f:
            doc = json.load(f)
        if not doc["meta"].get("comparison"):
            raise ValueError(f"{name}: the engine's result does not name the rules")
        for n, per in doc["subnets"].items():
            subnets.setdefault(n, {}).update(per)
    groups, _ = document.sim_groups({"sim_block": block, "subnets": subnets}, [int(n) for n in subnets], horizons, block)
    found = {n: document.yield_4wpct(g) for n, g in groups.items()}
    return {n: x for n, x in found.items() if x is not None}


def distance(name, a, b):
    """One line: how far the estimates a and b are apart, over the subnets that have both."""
    d = sorted((abs(a[n] - b[n]), n) for n in a if n in b)
    if not d:
        return f"  {name}: no subnet has both"
    near = sum(x <= 1 for x, _ in d)
    return (f"  {name}: median {statistics.median(x for x, _ in d):.3f}, largest {d[-1][0]:.2f} (SN{d[-1][1]}), "
            f"{near} of {len(d)} subnets within 1 point")


def write_csv(path, columns):
    """Every subnet's estimates, one column each; empty where a file has none."""
    with open(path, "x", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["netuid", *columns])
        for n in sorted(set().union(*columns.values())):
            w.writerow([n, *("" if n not in c else f"{c[n]:.6f}" for c in columns.values())])


def compare(args, env, **kw):
    """The whole run; the exit code."""
    rules = check_rules(args.rules)
    site_block, site = site_estimates(args.site) if args.site else (None, None)
    cfg = loop.settings(["--block", str(args.block)], env)
    if not cfg.forecast or cfg.forecast_step == "1" or document.horizon_key(cfg.horizons[-1]) != document.FOUR_WEEKS:
        raise Refused("this needs the forecast (SIM_CMD not set), its fast engine (FORECAST_STEP not 1) and four weeks "
                      "as its last horizon (HORIZONS ending in 201600)")
    out = new_folder(args.out, os.path.dirname(cfg.out_dir))
    state = os.path.join(out, "start-state.json")
    done = False
    try:
        cfg = loop.settings(["--block", str(args.block)], {**env, "OUT_DIR": out})
        loop.setup_logging(cfg.log_level)
        block = Block(cfg, state, **kw)
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, block.request_stop)
        code = block.run_block()
        if code != loop.EXIT_STOPPED or not os.path.exists(state):
            return code or loop.EXIT_NO_FILE
        signal.signal(signal.SIGTERM, forecast.on_term)  # from here a stop ends the engine's runs too
        signal.signal(signal.SIGINT, signal.default_int_handler)
        label, last = f"compare-{args.block}", str(cfg.horizons[-1])
        loop.log.info("block %d once more, by %s: a comparison, not a forecast of this program", args.block, rules)
        failed, _ = forecast.run_scenarios(
            cfg.bin, state, seeder.DECLS, out,
            ["--label", label, "--blocks", last, "--horizons", ",".join(map(str, cfg.horizons)), "--oracle", "maintained",
             "--corrections", "on"],
            ["--root-sell", cfg.root_sell_rule, "--engine", "fast", "--step", cfg.forecast_step, "--compare", rules],
            cfg.forecast_parallel == "on" or (cfg.forecast_parallel == "auto" and forecast.usable_cores() >= 2))
        if failed:
            print(f"compare: {failed}", file=sys.stderr)
            return 1
        os.unlink(state)
        ours, ruled = as_shipped(cfg.out_dir), by_the_rules(out, label, args.block, cfg.horizons)
        columns = {"as_shipped": ours, "by_the_rules": ruled}
        print(f"\nThe 4-week estimate (yield_4wpct) at block {args.block}, in points")
        if site is None:
            print(distance(f"by {rules}, against the program as shipped", ruled, ours))
        else:
            columns["site"] = site
            print(f"against the site's file {args.site} (block {site_block}):")
            print(distance("as this program ships it", ours, site))
            print(distance(f"by {rules}", ruled, site))
        write_csv(os.path.join(out, CSV_NAME), columns)
        print(f"every subnet: {os.path.join(out, CSV_NAME)}", flush=True)
        done = True
        return 0
    finally:
        if not done:  # nothing to compare: the same command can be run again
            shutil.rmtree(out, ignore_errors=True)


def main(argv=None, env=None, **kw):
    ap = argparse.ArgumentParser(description="One block, counted as this program ships it and by two rules of the file "
                                             "of dtaostats.io. A comparison: it cannot reach the files of the service.")
    ap.add_argument("--block", type=int, required=True, metavar="N", help="the finalized block to read")
    ap.add_argument("--rules", required=True, help="old-sharing, validators-keep:<percent>, or both with a comma between")
    ap.add_argument("--out", required=True, metavar="FOLDER", help="a new folder for the results, never that of the service")
    ap.add_argument("--site", metavar="FILE", help="a dtaostats.json of the site from about that block")
    args = ap.parse_args(argv)
    try:
        return compare(args, dict(os.environ if env is None else env), **kw)
    except (Refused, config.ConfigError) as e:
        print(f"compare: {e}", file=sys.stderr)
        return loop.EXIT_SETUP


if __name__ == "__main__":
    sys.exit(main())
