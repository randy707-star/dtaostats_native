"""The forecast of one update: both sell scenarios from one seed, as one simulation result.

simrunner.py runs this when SIM_CMD is empty (the default), with the arguments it gives a simulate
command, behind the side-by-side setting, the root sell rule, the binary and the step:
  forecast.py [--parallel auto|on|off] [--root-sell all|chain-flag] <BIN> <step> <seed.json> <decls.txt>
              <out_dir> --label L --blocks N --horizons h1,h2,... --scenario <any>
              [the other simulate options, passed on as they are]
It runs "<BIN> simulate" once per scenario, each into its own folder, with the given --scenario
replaced. --root-sell (ROOT_SELL_RULE) goes to both runs as simulate --root-sell, in place of any
given after the step, and each run's meta.root_sell_rule must then name that rule; absent, a
--root-sell after the step goes on as given, unchecked (with none, simulate's default: all). Each
leading option is given at most once. --parallel (FORECAST_PARALLEL; auto when absent) decides how:
on = both runs at once, side by side; off = one after the other; auto = side by side when the process
has 2 or more usable cores (usable_cores: the CPUs it may run on, capped by the cgroup's CPU quota),
else one after the other.
Side by side the two runs overlap in time; on one core they would only share it (and hold both runs
in memory at once), so auto keeps them one after the other there, but for the exact engine: it hands out
a horizon before its end only side by side. docs/measurements.md gives the measured times.
  miners_hold = --scenario root        root sells its alpha dividends at each epoch drain, less what
                                       validators keep of them as stake; the validators keep their
                                       weights; the miners keep their alpha
  miners_sell = --scenario root-miner  the same, and the miners sell their alpha at each drain
and with --engine fast --step <step> unless the step is 1 (step 1 = the exact engine: the
runtime's whole block hook every block, the verify mode). <step> = FORECAST_STEP: one step in blocks,
or finer steps near the start (step_plan below). Each run must exit 0 and leave a final
file whose meta.complete is true. Then one file is written, under a temporary name first and then
renamed into place: <out_dir>/sim-<L>.json =
  {"meta": {"sim_block", "complete": true, "horizons", "blocks_run",
            "forecast": {"step_k" (the step at the end of the run), "mode": "fast" or "exact",
                         "scenarios": ["miners_hold", "miners_sell"],
                         "seconds": {"miners_hold": s, "miners_sell": s}, "wall_seconds": s,
                         "parallel": true or false, "cores": n, "root_sell_rule": the rule or null,
                         "validators_keep_pct" (or "validators_keep_reason", why it is not known) and
                         "chain_settings": the runs' own, when they give one (both must give the same),
                         "step_plan": <step>, only when it has finer steps near the start}}},
   "subnets": {"<netuid>": {"root": {<h>: cell}, "root-miner": {<h>: cell}}}}
with each scenario's cells as simulate wrote them; seconds = each run's own time from its start,
wall_seconds = the update's, cores = usable_cores(). A failure of either run: one line on stderr
naming the scenario, the run's exit code and the end of its error output; exit 1; no file. Side by
side, the first run seen to fail stops the other (SIGKILL), which is then not named.
The exact engine takes minutes: side by side, as soon as both of its runs have passed a horizon h,
their checkpoints are merged the same way into <out_dir>/sim-<L>.upto-<h>.json, with "complete"
false and "horizons" the ones reached (simrunner.py carries it while it holds no complete result).
"""
import json
import os
import signal
import subprocess
import sys
import time

SCENARIOS = (("miners_hold", "root"), ("miners_sell", "root-miner"))
PARALLEL = ("auto", "on", "off")
ROOT_SELL = ("all", "chain-flag")  # simulate --root-sell (commit 27)
LEADING = {"--parallel": PARALLEL, "--root-sell": ROOT_SELL}  # the options before <BIN>, each at most once
# What both runs take from the start block, so it must be the same in both; it goes into meta.forecast as it is.
FROM_THE_START_BLOCK = {"validators_keep_pct": "validators_keep_pct is not that",
                        "validators_keep_reason": "validators_keep_reason is not that",
                        "chain_settings": "chain settings are not those"}


def step_plan(text):
    """FORECAST_STEP as (its plain form, the step at the end of the run): one step in blocks ("360"; "1" =
    the exact engine), or finer steps near the start ("60:7200,240:86400,1800" = steps of 60 blocks up to
    block 7,200 of the forecast, of 240 up to block 86,400, then of 1,800). Anything else: ValueError."""
    *early, last = text.split(",")
    pairs = [x.split(":") for x in early]
    numbers = [n for pair in pairs for n in pair] + [last]
    if not all(len(pair) == 2 for pair in pairs) or not all(n.isascii() and n.isdigit() and int(n) >= 1 for n in numbers):
        raise ValueError("is not a positive block count, nor finer steps near the start such as 60:7200,240:86400,1800")
    ends = [int(until) for _, until in pairs]
    if any(b <= a for a, b in zip(ends, ends[1:])):
        raise ValueError("has finer steps whose ends do not increase")
    return ",".join([f"{int(k)}:{int(until)}" for k, until in pairs] + [str(int(last))]), int(last)


def usable_cores(cgroup="/sys/fs/cgroup"):
    """The CPUs this process may run on (its affinity set), capped by the cgroup's CPU quota
    (cgroup v2 cpu.max, else v1 cpu.cfs_quota_us / cpu.cfs_period_us), rounded down; at least 1.
    docker run --cpus 2 sets that quota (cpu.max "200000 100000"), --cpuset-cpus the affinity set.
    os.cpu_count() alone would count the whole machine inside a container. The quota is read at the
    cgroup mount root only: inside a container that is the container's own cgroup; outside one, a
    quota on the process's own cgroup or a parent (a service's CPUQuota) is not seen, and only the
    affinity set counts."""
    try:
        n = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        n = os.cpu_count() or 1
    quota = None
    try:
        with open(os.path.join(cgroup, "cpu.max")) as f:
            q, p = f.read().split()[:2]
        if q != "max":
            quota = int(q) / int(p)
    except (OSError, ValueError, ZeroDivisionError):
        try:
            with open(os.path.join(cgroup, "cpu", "cpu.cfs_quota_us")) as f:
                q = int(f.read())
            with open(os.path.join(cgroup, "cpu", "cpu.cfs_period_us")) as f:
                p = int(f.read())
            if q > 0 and p > 0:
                quota = q / p
        except (OSError, ValueError):
            pass
    if quota is not None:
        n = min(n, int(quota))
    return max(1, n)


def fail(text):
    print(f"forecast: {text}", file=sys.stderr)
    return 1


def option(args, name):
    """The value after `name` in args; None when absent."""
    for i, a in enumerate(args[:-1]):
        if a == name:
            return args[i + 1]
    return None


def without(args, name):
    """args less `name` and its value."""
    out, i = [], 0
    while i < len(args):
        if args[i] == name and i + 1 < len(args):
            i += 2
            continue
        out.append(args[i])
        i += 1
    return out


def tail(path, chars=300):
    try:
        with open(path, "rb") as f:
            text = f.read()[-4096:].decode("utf-8", "replace")
    except OSError:
        return "(no error output)"
    return " | ".join(ln.strip() for ln in text.strip().splitlines()[-3:])[-chars:] or "(no error output)"


def launch(binary, seed, decls, d, rest, scenario, engine):
    """Start one "<BIN> simulate" run into folder d, its output in d/stdout.log and d/stderr.log."""
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "stdout.log"), "wb") as o, open(os.path.join(d, "stderr.log"), "wb") as e:
        return subprocess.Popen([binary, "simulate", seed, decls, d, *rest, "--scenario", scenario, *engine],
                                stdin=subprocess.DEVNULL, stdout=o, stderr=e)


def stop(procs):
    """Kill (SIGKILL) every run still going and wait for each, so no run outlives the forecast."""
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait()


def run_scenarios(binary, seed, decls, out_dir, rest, engine, parallel, at_each_look=lambda: None):
    """Each scenario's run: (None, {name: seconds}) when every one exited 0, else (the failure line, {}).
    However it ends (a return, a failed launch, SIGTERM or Ctrl-C raised in the wait), every run
    still going is killed and waited for first (stop). Side by side, at_each_look is called while they run."""
    seconds, procs = {}, []
    try:
        if not parallel:
            for name, scenario in SCENARIOS:
                d = os.path.join(out_dir, name)
                t0 = time.monotonic()
                procs.append(launch(binary, seed, decls, d, rest, scenario, engine))
                rc = procs[-1].wait()
                seconds[name] = round(time.monotonic() - t0, 3)
                if rc != 0:
                    return f"{name} (--scenario {scenario}) exited {rc}: {tail(os.path.join(d, 'stderr.log'))}", {}
            return None, seconds
        t0 = time.monotonic()
        runs = []
        for name, scenario in SCENARIOS:
            procs.append(launch(binary, seed, decls, os.path.join(out_dir, name), rest, scenario, engine))
            runs.append((name, scenario, procs[-1]))
        failed = None
        while len(seconds) < len(runs) and failed is None:
            for name, scenario, p in runs:  # in SCENARIOS order, so two failures seen in one pass name the first
                if name in seconds:
                    continue
                rc = p.poll()
                if rc is None:
                    continue
                seconds[name] = round(time.monotonic() - t0, 3)
                if rc != 0:
                    err = os.path.join(out_dir, name, "stderr.log")
                    failed = f"{name} (--scenario {scenario}) exited {rc}: {tail(err)}"
                    break
            else:
                at_each_look()
                time.sleep(0.02)
        return (failed, {}) if failed is not None else (None, {name: seconds[name] for name, _, _ in runs})
    finally:
        stop(procs)


class Unusable(Exception):
    """What is wrong with a run's result: the line the forecast fails with."""


def merge(out_dir, label, plan, step, rule, how, upto=None):
    """The results of both runs as one (the module text), from their final files, or with `upto` from their
    checkpoints at that horizon; Unusable when one is not what this forecast asked for. how: seconds,
    wall_seconds, parallel and cores."""
    merged, meta0 = {}, None
    finer = plan != str(step)  # finer steps near the start
    for name, scenario in SCENARIOS:
        what = "final file" if upto is None else f"checkpoint at {upto}"
        try:
            with open(os.path.join(out_dir, name, result_name(label, upto)), "rb") as f:
                doc = json.loads(f.read().decode("utf-8"))
        except (OSError, ValueError) as x:
            raise Unusable(f"{name} (--scenario {scenario}) left no usable {what}: {x}")
        meta = doc.get("meta") if isinstance(doc, dict) else None
        if not isinstance(meta, dict) or meta.get("complete") is not (upto is None) or not isinstance(doc.get("subnets"), dict):
            raise Unusable(f"{name} (--scenario {scenario}): its {what} is not complete")
        if "comparison" in meta:
            raise Unusable(f"{name} (--scenario {scenario}): its result is a comparison (--compare), never a forecast")
        if meta0 is not None and meta.get("sim_block") != meta0.get("sim_block"):
            raise Unusable(f"{name}: sim_block {meta.get('sim_block')} is not {meta0.get('sim_block')}")
        if rule is not None and meta.get("root_sell_rule") != rule:
            got = meta.get("root_sell_rule")
            raise Unusable(f"{name} (--scenario {scenario}): root_sell_rule {got!r} is not {rule!r}")
        if finer and meta.get("step_plan") != plan:
            raise Unusable(f"{name} (--scenario {scenario}): step_plan {meta.get('step_plan')!r} is not {plan!r}")
        for key, told in FROM_THE_START_BLOCK.items():
            if meta0 is not None and meta.get(key) != meta0.get(key):
                raise Unusable(f"{name}: its {told} of the other scenario")
        meta0 = meta0 or meta
        for n, per in doc["subnets"].items():
            cells = per.get(scenario) if isinstance(per, dict) else None
            if not isinstance(cells, dict):
                raise Unusable(f"{name}: subnet {n[:12]} has no {scenario} cells")
            merged.setdefault(n, {})[scenario] = cells
    settings = {k: meta0[k] for k in FROM_THE_START_BLOCK if meta0.get(k) is not None}  # an older engine names none
    if finer:
        settings["step_plan"] = plan
    pending = {} if upto is None else {"run_checks_pending": meta0.get("run_checks_pending") or []}
    return {"meta": {"sim_block": meta0.get("sim_block"), "complete": upto is None, "horizons": meta0.get("horizons"),
                     "blocks_run": meta0.get("blocks_run"), **pending,
                     "forecast": {"step_k": step, "mode": "fast" if plan != "1" else "exact",
                                  "scenarios": [name for name, _ in SCENARIOS], **how,
                                  "root_sell_rule": rule, **settings}},
            "subnets": merged}


def result_name(label, upto=None):
    return f"sim-{label}.json" if upto is None else f"sim-{label}.upto-{upto}.json"


def put(path, doc):
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(doc, f, allow_nan=False)
    os.replace(tmp, path)


def main(argv, at_checkpoint=lambda h: None):
    """The exit code. at_checkpoint(h) is called after the file of a horizon h that both runs have passed."""
    given = {}
    while argv[:1] and argv[0] in LEADING:
        name, allowed = argv[0], LEADING[argv[0]]
        if name in given:
            return fail(f"{name} is given twice")
        if len(argv) < 2 or argv[1] not in allowed:
            return fail(f"{name} takes {'|'.join(allowed)}, not {argv[1] if len(argv) > 1 else 'nothing'!r}")
        given[name], argv = argv[1], argv[2:]
    mode, rule = given.get("--parallel", "auto"), given.get("--root-sell")
    if len(argv) < 5:
        return fail("usage: forecast.py [--parallel auto|on|off] [--root-sell all|chain-flag] <BIN> <step> "
                    "<seed.json> <decls.txt> <out_dir> --label L ...")
    binary, step_text, seed, decls, out_dir, rest = argv[0], argv[1], argv[2], argv[3], argv[4], argv[5:]
    try:
        plan, step = step_plan(step_text)
    except ValueError as x:
        return fail(f"the step {step_text!r} {x}")
    label = option(rest, "--label")
    if not label:
        return fail("no --label")
    rest = without(rest, "--scenario")
    sell = []
    if rule is not None:  # ours replaces any --root-sell given after the step
        rest, sell = without(rest, "--root-sell"), ["--root-sell", rule]
    engine = sell + (["--engine", "fast", "--step", plan] if plan != "1" else [])  # each run's own options
    cores = usable_cores()
    parallel = mode == "on" or (mode == "auto" and (cores >= 2 or plan == "1"))
    t0 = time.monotonic()

    def one(seconds, upto=None):
        how = {"seconds": seconds, "wall_seconds": round(time.monotonic() - t0, 3), "parallel": parallel, "cores": cores}
        put(os.path.join(out_dir, result_name(label, upto)), merge(out_dir, label, plan, step, rule, how, upto))

    to_reach = (option(rest, "--horizons") or "").split(",") if plan == "1" else []

    def reached():
        while to_reach and all(os.path.exists(os.path.join(out_dir, name, result_name(label, to_reach[0]))) for name, _ in SCENARIOS):
            passed, h = round(time.monotonic() - t0, 3), to_reach.pop(0)
            one({name: passed for name, _ in SCENARIOS}, h)
            at_checkpoint(int(h))

    try:
        failed, seconds = run_scenarios(binary, seed, decls, out_dir, rest, engine, parallel, reached)
        if failed is not None:
            return fail(failed)
        one(seconds)
    except Unusable as x:
        return fail(x)
    return 0


def on_term(signum, frame):
    """SIGTERM (a timeout or a kill of this process alone): raise, so run_scenarios stops its runs. A
    second SIGTERM is ignored from here, so it cannot cut that stop short."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, on_term)
    sys.exit(main(sys.argv[1:]))
