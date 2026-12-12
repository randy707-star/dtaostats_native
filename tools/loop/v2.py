"""dtaostats-v2.json: the new shape (SPEC-B section 2, FILE 1), built from the same document as dtaostats.json.

The loop writes it right after the latest file, from the same document (build_doc), by the same atomic
replace (document.replace_file), in the same folder. dtaostats.json, the block files and the CSV are not
changed by it. Layout (keys in this order):
  schema        "dtaostats-v2"
  block         the document's own
  hash          meta.hash
  time          the document's own (when the file was written, seconds since 1970)
  spec_version  meta.spec_version
  run_id        meta.forecast.run_id
  subnets       {"sn<netuid>": row}, ascending netuid (dtaostats.json orders its rows by price)
  omitted       {"sn<netuid>": one reason word}, ascending netuid: the subnets left out of this file
                (OMIT below); {} when none
A row:
  netuid
  SITE_KEYS     the row's values in dtaostats.json (legacy.LEGACY_KEYS less yield_4wpct)
  est_yield_w4_pct    = s1.w4.est_yield_pct (THE number); yield_4wpct, the site's key, the same value
  price_impact_w4_pct = s1.w4.price_drop_pct
  s0, s1        {d1, w1, w4: {est_yield_pct, price_drop_pct, alpha_yield_pct}}: s0 = the forecast's
                miners_hold, s1 = miners_sell; d1 / w1 / w4 = the horizons 7200 / 50400 / 201600.
                price_drop_pct and alpha_yield_pct are the dtaostats.json cells; est_yield_pct =
                document.forecast_yield with the row's observed yield of that horizon (yield_per_day,
                yield_per_week, yield_per_4week = 100 x y(h)), so at w4 it is dtaostats.json's
                net_yield_pct (s0) and est_yield_pct (s1) cell
  flags         the O-rule flags of the row, sorted; [] when none
NO-NULL RULE: no null anywhere and every number finite. A null of dtaostats.json gets the value of the
O-rule that covers it, and the rule's flag on the row:
  O2 no_price       a cell's price_drop_pct null because the start price is not above 0 (the
                    simulation's reason, src/sim.rs readout): price_drop_pct 0, est = the alpha part only
  O4 no_stake_base  a cell's alpha_yield_pct null because the outstanding alpha base S0 is not positive
                    (the simulation's reason): alpha_yield_pct 0; a row's observed yield null because the
                    staked alpha base S0 is not above 0 (terms.fill's cause for that row): that yield 0,
                    est = the price part only
  O8 not_emitting   a row the forecast has no result for (outside its emit set at the base block:
                    document.sim_groups' reason on every cell), and a netuid of meta.not_started (no row
                    in dtaostats.json): every cell, est and price impact 0; the not-started row's site
                    keys 0 too
OMIT (cm 00:26Z OPEN-A and OPEN-B): a subnet whose numbers have no defined value is left out of
"subnets" and named in "omitted", never guessed:
  dissolving        a cell's price_drop_pct null with a start price above 0 in the simulation's reason:
                    the subnet has no pool price at that horizon
  vanished          the same with no start price (NaN): the subnet left the price table
  no_terms_row      a row's observed yield null because the step's emission-terms file has no row for
                    it (terms.fill's cause for that row)
terms.fill's cause of each null on each row comes from the loop (write's causes); dtaostats.json keeps one
reason a key, so a document read back (no causes) can name an S0 row only through that reason's text, and
a yield null with any other cause refuses the file.
Any other null, a value that is not a finite number, a key that does not match, or a w4 est that is not
dtaostats.json's own value: the file is REFUSED for this block (Refused), the previous v2 file stays.
Not written either, the previous file stays, with an INFO line (a state of the run, not a fault of the
data): no forecast carried (meta.forecast null: SIM_CMD not the forecast, no run finished yet, or a stale
one); a carried checkpoint before the forecast's first complete result (a cell "not reached yet");
HORIZONS other than 7200,50400,201600.
write() never raises: a refusal or any failure logs one line (again only when the reason changes) and
returns False; dtaostats.json is written before it is called.
"""
import logging
import math
import os
import re

import document
import terms

LATEST = "dtaostats-v2.json"
SCHEMA = "dtaostats-v2"
# The site's keys of a row, as SPEC-B FILE 1 orders them: legacy.LEGACY_KEYS less yield_4wpct.
SITE_KEYS = ("price", "trading_price", "tao_in", "alpha_in", "alpha_out", "alpha_held", "alpha_burned", "root_prop",
             "burnpct", "low_price", "alpha_ratio", "tao_locked", "liq_price")
# (name, blocks, the row's observed yield of that horizon = 100 x y(h))
HORIZONS = (("d1", 7200, "yield_per_day"), ("w1", 50400, "yield_per_week"), ("w4", 201600, "yield_per_4week"))
# (name, the forecast's name in dtaostats.json)
SCENARIOS = (("s0", "miners_hold"), ("s1", "miners_sell"))
CELL_KEYS = ("est_yield_pct", "price_drop_pct", "alpha_yield_pct")
KEY = re.compile(r"[a-z][a-z0-9_]*\Z")
SUBNET_KEY = re.compile(r"sn(0|[1-9][0-9]*)\Z")
NO_PRICE, NO_STAKE_BASE, NOT_EMITTING = "no_price", "no_stake_base", "not_emitting"
DISSOLVING, VANISHED, NO_TERMS_ROW = "dissolving", "vanished", terms.CAUSE_NO_ROW  # the omitted reason words
# The texts of the nulls the O-rules cover, as their writers word them:
NO_RESULT = "the simulation from block {block} has no result for this subnet"  # document.sim_groups
SIM_NO_S0 = "alpha_yield_pct: the outstanding alpha base at the start block is not positive"  # src/sim.rs readout
SIM_NO_PRICE = re.compile(r"price_drop_pct: no positive pool price at the start block \(price ([^)]*)\)")  # same
TERMS_NO_S0 = "the staked alpha base S0 is not above 0 on these rows: "  # terms.fill
TERMS_NO_S0_ROW = re.compile(r"(?:^|; )sn([0-9]+) S0 ")
NO_FORECAST = ("no forecast is carried (meta.forecast is null: SIM_CMD is not the forecast, no forecast run has "
               "finished yet, or the carried one is stale)")
NOT_REACHED = ("the carried forecast has not reached every horizon yet (a checkpoint before its first complete "
               "result)")

_last = {}  # out dir -> the reason of the last refusal logged there (one line per change of reason)


class Refused(Exception):
    """The v2 file is not written for this block (the previous one stays). quiet: an INFO line, not a WARN
    (no forecast, a checkpoint not complete yet, or HORIZONS not the three: a state of the run, not a fault
    of the data)."""

    def __init__(self, reason, quiet=False):
        super().__init__(reason)
        self.reason, self.quiet = reason, quiet


class Omitted(Exception):
    """This subnet is left out of the file and named in "omitted" with the reason word."""

    def __init__(self, word):
        super().__init__(word)
        self.word = word


def _number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _float(text):
    try:
        return float(text)
    except ValueError:
        return None


def _zero_groups():
    return {s: {h: dict.fromkeys(CELL_KEYS, 0.0) for h, _, _ in HORIZONS} for s, _ in SCENARIOS}


def _not_emitting_row(netuid, site=None):
    """An O8 row: the site keys (dtaostats.json's values, or 0 for a subnet with no row there), zeros elsewhere."""
    row = {"netuid": netuid}
    row.update(site or dict.fromkeys(SITE_KEYS, 0.0))
    row.update(est_yield_w4_pct=0.0, yield_4wpct=0.0, price_impact_w4_pct=0.0, **_zero_groups(), flags=[NOT_EMITTING])
    return row


def _no_result(sim, missing):
    """Whether every cell of both scenarios is the forecast's "no result for this subnet" null."""
    for _, name in SCENARIOS:
        cells = sim.get(name)
        if not isinstance(cells, dict):
            return False
        for _, h, _ in HORIZONS:
            c = cells.get(str(h))
            if not (isinstance(c, dict) and c.get("reason") == missing
                    and c.get("alpha_yield_pct") is None and c.get("price_drop_pct") is None):
                return False
    return True


def _s0_rows(why):
    """The netuids terms.fill names in its "S0 is not above 0" reason; empty for any other reason."""
    if not isinstance(why, str) or not why.startswith(TERMS_NO_S0):
        return set()
    return {int(n) for n in TERMS_NO_S0_ROW.findall(why[len(TERMS_NO_S0):])}


def _cell(where, cell, name, observed_y, y_cause, last, flags):
    """One v2 cell from a dtaostats.json cell and the row's observed yield of its horizon. y_cause: terms.fill's
    cause of that yield's null on this row (None when not known)."""
    if not isinstance(cell, dict):
        raise Refused(f"{where}: dtaostats.json has no such cell")
    reason = cell.get("reason") if isinstance(cell.get("reason"), str) else ""
    if reason == document.NOT_REACHED:
        raise Refused(NOT_REACHED, quiet=True)
    ay, pd, y = cell.get("alpha_yield_pct"), cell.get("price_drop_pct"), observed_y
    filled = False
    if pd is None:
        m = SIM_NO_PRICE.search(reason)
        p = _float(m.group(1)) if m else None
        if p is not None and math.isnan(p):
            raise Omitted(VANISHED)
        if p is not None and math.isfinite(p) and p > 0:
            raise Omitted(DISSOLVING)
        if p is None or not math.isfinite(p):
            raise Refused(f"{where}: price_drop_pct is null and no O-rule covers it ({reason or 'no reason'})")
        pd, filled = 0.0, True
        flags.add(NO_PRICE)
    if ay is None:
        if SIM_NO_S0 not in reason:
            raise Refused(f"{where}: alpha_yield_pct is null and no O-rule covers it ({reason or 'no reason'})")
        ay = 0.0
        flags.add(NO_STAKE_BASE)
    if y is None:
        if y_cause == terms.CAUSE_NO_ROW:
            raise Omitted(NO_TERMS_ROW)
        if y_cause != terms.CAUSE_S0:
            raise Refused(f"{where}: the row's observed yield is null and no O-rule covers it"
                          + (f" (terms.fill's cause: {y_cause})" if y_cause else ""))
        y, filled = 0.0, True
        flags.add(NO_STAKE_BASE)
    for key, x in (("price_drop_pct", pd), ("alpha_yield_pct", ay), ("observed yield", y)):
        if not _number(x):
            raise Refused(f"{where}: {key} is not a finite number ({x!r})")
    est = document.forecast_yield({"price_drop_pct": pd}, "est_yield_pct", y)["est_yield_pct"]
    if last:  # G2 in the writer: the w4 est is dtaostats.json's own cell when no O-rule filled an input
        key = document.FORECAST_YIELD[name]
        v1 = cell.get(key)
        if (v1 is not None) if filled else (v1 != est):
            raise Refused(f"{where}: est_yield_pct {est!r} is not dtaostats.json's {key} {v1!r}")
    return {"est_yield_pct": est, "price_drop_pct": pd, "alpha_yield_pct": ay}


def _row(n, row, missing, observed_reasons, causes):
    name = f"sn{n}"
    sim = row.get("sim")
    if not isinstance(sim, dict):
        raise Refused(f"{name} carries no forecast group while meta.forecast is set")
    site = {}
    for k in SITE_KEYS:
        if not _number(row.get(k)):
            raise Refused(f"{name}.{k} is not a finite number ({row.get(k)!r})")
        site[k] = row[k]
    if _no_result(sim, missing):
        return _not_emitting_row(n, site)
    observed = row.get("observed")
    if not isinstance(observed, dict):
        raise Refused(f"{name} has no observed group")
    flags = set()
    out = {"netuid": n, **site}
    groups = {}
    for s, fname in SCENARIOS:
        cells = sim.get(fname)
        if not isinstance(cells, dict):
            raise Refused(f"{name} has no forecast group {fname}")
        groups[s] = {}
        for h, blocks, ykey in HORIZONS:
            if causes is None:  # a document read back: only the S0 reason's text names its rows
                y_cause = terms.CAUSE_S0 if n in _s0_rows(observed_reasons.get(ykey)) else None
            else:
                y_cause = (causes.get(n) or {}).get(ykey)
            groups[s][h] = _cell(f"{name}.{s}.{h}", cells.get(str(blocks)), fname, observed.get(ykey), y_cause,
                                 blocks == HORIZONS[-1][1], flags)
    w4 = groups["s1"]["w4"]
    out.update(est_yield_w4_pct=w4["est_yield_pct"], yield_4wpct=w4["est_yield_pct"],
               price_impact_w4_pct=w4["price_drop_pct"], s0=groups["s0"], s1=groups["s1"], flags=sorted(flags))
    return out


def check(obj, path="", subnets=False):
    """Refused unless every key matches KEY (the subnets' keys SUBNET_KEY), no value is null, every number is
    finite, and every value is an object, a list, text or a number."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not (isinstance(k, str) and (SUBNET_KEY if subnets else KEY).match(k)):
                raise Refused(f"the key {k!r} at {path or 'top'} does not match")
            check(v, f"{path}.{k}" if path else k, subnets=(path == "" and k in ("subnets", "omitted")))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            check(v, f"{path}[{i}]")
    elif obj is None:
        raise Refused(f"{path} is null")
    elif isinstance(obj, bool) or not isinstance(obj, (str, int, float)):
        raise Refused(f"{path} is a {type(obj).__name__}, not text or a number")
    elif isinstance(obj, float) and not math.isfinite(obj):
        raise Refused(f"{path} is not finite ({obj!r})")


def build(doc, causes=None):
    """The v2 file as an ordered dict, from a document built by document.build_doc (or a dtaostats.json read
    back); Refused with the reason when it is not written for this block. causes: terms.fill's
    {netuid: {key: cause}} of the same block (the loop's), or None for a document read back. doc is not
    changed."""
    meta = doc.get("meta")
    if not isinstance(meta, dict):
        raise Refused("the document has no meta")
    fc = meta.get("forecast")
    if not isinstance(fc, dict):
        raise Refused(NO_FORECAST, quiet=True)
    hs = meta.get("horizons")
    if hs != [blocks for _, blocks, _ in HORIZONS]:
        raise Refused(f"HORIZONS is {hs!r}: the v2 shape names d1, w1 and w4 = 7200, 50400 and 201600 only",
                      quiet=True)
    if fc.get("scenarios") != [name for _, name in SCENARIOS]:
        raise Refused(f"the forecast's scenarios are {fc.get('scenarios')!r}, not miners_hold and miners_sell")
    missing = NO_RESULT.format(block=meta.get("sim_block"))
    observed_reasons = (meta.get("native_null_reasons") or {}).get("observed") or {}
    rows, omitted = {}, {}
    for k, row in doc.items():
        if SUBNET_KEY.match(k) and isinstance(row, dict):
            try:
                rows[int(k[2:])] = _row(int(k[2:]), row, missing, observed_reasons, causes)
            except Omitted as e:
                omitted[int(k[2:])] = e.word
    not_started = meta.get("not_started")
    if not (isinstance(not_started, list) and all(isinstance(n, int) and not isinstance(n, bool) and n > 0
                                                  for n in not_started)):
        raise Refused(f"meta.not_started is not a list of netuids ({not_started!r})")
    for n in not_started:
        if n in rows or n in omitted:
            raise Refused(f"sn{n} is both a row and in meta.not_started")
        rows[n] = _not_emitting_row(n)
    out = {"schema": SCHEMA, "block": doc.get("block"), "hash": meta.get("hash"), "time": doc.get("time"),
           "spec_version": meta.get("spec_version"), "run_id": fc.get("run_id"),
           "subnets": {f"sn{n}": rows[n] for n in sorted(rows)},
           "omitted": {f"sn{n}": omitted[n] for n in sorted(omitted)}}
    check(out)
    return out


def render(v2):
    """The file bytes, as document.render writes dtaostats.json: compact, in order, no NaN or infinity."""
    return document.render(v2)


def write(out_dir, doc, log, causes=None):
    """Build, check and write <out_dir>/dtaostats-v2.json from doc (atomic replace); causes as build's.
    Never raises: a refusal or a failure logs one line (WARN; INFO for a quiet refusal), again only when the
    reason changes (DEBUG in between), keeps the previous file and returns False. After a logged refusal, the
    next file written logs one INFO line. True when written."""
    key = os.path.abspath(out_dir)
    block = doc.get("block") if isinstance(doc, dict) else None
    try:
        data = render(build(doc, causes))
        document.replace_file(os.path.join(out_dir, LATEST), data)
    except Exception as e:  # noqa: BLE001  (a bug here must not stop the loop: dtaostats.json is written)
        quiet = isinstance(e, Refused) and e.quiet
        reason = e.reason if isinstance(e, Refused) else f"{type(e).__name__}: {e}"
        level = logging.DEBUG if _last.get(key) == reason else (logging.INFO if quiet else logging.WARNING)
        log.log(level, "block %s: %s not written, the previous one is kept: %s (this line comes again only when "
                "the reason changes)", block, LATEST, reason)
        _last[key] = reason
        return False
    if _last.pop(key, None) is not None:
        log.info("block %s: %s written again", block, LATEST)
    return True
