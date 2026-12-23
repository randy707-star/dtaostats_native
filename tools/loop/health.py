"""Health check of the block loop, for a container healthcheck. Standard library only, no network.

Exit 1 when OUT_DIR/dtaostats.json is missing, is older than MAX_AGE_SECONDS (by its mtime), cannot be
read as JSON, or has meta.stale true (the node refused requests, or was lost after a block, or the
binary does not answer); else
0. A node on another runtime spec than this build is healthy while the files keep coming: the line
names both specs and the fix (meta.native_spec_mismatch). OUT_DIR comes from the environment, with the default of
config.py. Prints one line: the newest block and its age, the forecast in the file with its age (and
whether the exact engine made it, and that root sells its whole payout in it, when its start block had no
root payout it can use), the runtime whose rules this build runs, and how many subnets the last next-block check found equal.
Run: python3 tools/loop/health.py; in the running container: docker compose exec native status
"""
import json
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import config  # noqa: E402

MAX_AGE_SECONDS = 300
LATEST = "dtaostats.json"


def forecast_words(meta):
    """The forecast part of the line: its start block and age, or that the file carries none; the exact engine, when
    that made it; and that root sells its whole payout in it, when what validators keep was not known (simrunner's
    WARN line)."""
    left_out = (meta.get("native_null_reasons") or {}).get("meta") or {}
    if meta.get("sim_block") is None:
        return "; no forecast in the file" if "sim_block" in left_out else ""
    age = meta.get("sim_age_blocks")
    whole = (", in which root sells its whole payout: no root payout on record can be used"
             if "validators_keep_pct" in left_out else "")
    when = "this block" if age == 0 else f"block {meta['sim_block']}, {age} block{'' if age == 1 else 's'} old"
    by = ", by the exact engine" if (meta.get("forecast") or {}).get("mode") == "exact" else ""
    return f"; forecast from {when}{by}{whole}"


def check(out_dir, now=None):
    """(exit code, one line)."""
    path = os.path.join(out_dir, LATEST)
    try:
        age = (time.time() if now is None else now) - os.stat(path).st_mtime
    except OSError:
        return 1, f"UNHEALTHY {path} is missing"
    if age > MAX_AGE_SECONDS:
        return 1, f"UNHEALTHY {path} is {age:.0f} s old (limit {MAX_AGE_SECONDS} s)"
    try:
        with open(path, "rb") as f:
            meta = json.loads(f.read()).get("meta") or {}
    except (OSError, ValueError, AttributeError):
        return 1, f"UNHEALTHY {path} is not a JSON object"
    if meta.get("stale") is True:
        return 1, f"UNHEALTHY stale since block {meta.get('stale_since')}: {meta.get('stale_reason')}"
    line = f"HEALTHY block {meta.get('block')}, file {age:.0f} s old{forecast_words(meta)}"
    mismatch = meta.get("native_spec_mismatch")
    if isinstance(mismatch, dict):
        # "since" only when the service read the block before the change too; else the change may be older
        since = "since" if mismatch.get("change_seen") is True else "first seen at"
        line += (f"; the node runs runtime spec {mismatch.get('node_spec')}, {since} block {mismatch.get('since_block')}; "
                 f"this build has spec {mismatch.get('build_spec')}; fix: {mismatch.get('fix')}")
    elif "spec_version" in meta:
        line += f"; rules of runtime {meta['spec_version']}"
    meter = meta.get("native_meter")
    if isinstance(meter, dict):
        line += f"; next-block check {meter.get('equal')} of {meter.get('subnets')} subnets equal"
    return 0, line


def main():
    code, line = check(os.environ.get("OUT_DIR", config.DEFAULTS["OUT_DIR"]))
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
