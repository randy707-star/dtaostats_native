"""The emission terms of H+1 that the step writes beside its candidate (s3-terms-<label>.json), as
keys of each row's observed group, in the Python program's form:
  tao_emission      the subnet's TAO emission of H+1, in TAO (tao_emission_rao / 10^9);
  tao_emission_rao  the same in rao, a decimal string;
  etao              the split of the subnet's alpha_out of H+1: burn, recycle, owner, validator
                    (the whole slot, before root's part), miner and gamma, in alpha, then the
                    same six in rao as decimal strings (<part>_rao);
  yield_per_day     percent: 100 x 7200 x a / S0, where a is the validator alpha that the block-start
                    hook of H+1 adds to PendingValidatorEmission (after root's part) and S0 the
                    staked alpha base at H (the step's validator_pending_rao and stake_base_rao);
  yield_per_week    100 x 7200 x a x 7 / S0 (7 days);
  yield_per_4week   100 x 7200 x a x 28 / S0 (28 days);
  yield_per_year    100 x 7200 x a x 365.25 / S0 (365.25 days).
Each is computed from a and S0 on its own, in that order (see yields): those float steps give the
Python program's numbers on all 128 rows of the golden-2 block, and 7 x the day's float does not.
  emission_share    the subnet's share of H+1's block emission after the gate and the enable switch
                    (emission_share_bits / 2^64), from the step's port of the runtime's private
                    share code, checked against the hook's own shares line;
  emission_share_bits  its U64F64 bits, a decimal string;
  gate              the subnet's Hill gate factor in H+1 (gate_bits / 2^64); absent, with gate_bits, on
                    a row the hook gates nothing on (its share is 0 before the gate);
  gate_bits         its U64F64 bits, a decimal string.
The four yields go after alpha_burned_pct, the Python program's place for them. They are null on a
row whose S0 is 0 or below.
Root-only subnets: the file's root_only_last_epoch (true, false or null) says
whether the subnet's last epoch, as the seed at H stores it, was root-only (ROOT_ONLY_RULE); the chain
then recycles its whole validator alpha (run_coinbase.rs distribute_emission), so on a row flagged true a is 0
and the four yields are 0. Null (the seed does not mark both dividend maps as read in full in its
paged_prefixes: a seed recorded before 4b; or the seeder's rule, a block of another runtime spec than
this build's or an alpha dividend map with no key, seeder.read_seed) or false: as before. The flag
itself is not a row key: the output names the flagged subnets only in meta.root_only (root_only below).
The step computes the values with the runtime's own functions on the state at H and checks them
against the hook it replays; a value it could not check is null in the file with its reason. Here a
key that stays null on a row (no file, a bad file, the file's own null, or S0 not above 0) gets that
reason in meta.native_null_reasons.observed.
"""
import json
import re

RAO = 10**9
U64_MAX = (1 << 64) - 1
ETAO_PARTS = ("burn", "recycle", "owner", "validator", "miner", "gamma")
YIELD_DAYS = {"yield_per_day": 1, "yield_per_week": 7, "yield_per_4week": 28, "yield_per_year": 365.25}
YIELDS = tuple(YIELD_DAYS)
FRAC64 = 1 << 64  # U64F64 fraction bits
SHARE_KEYS = ("emission_share", "emission_share_bits", "gate", "gate_bits")
KEYS = ("tao_emission", "tao_emission_rao", "etao") + YIELDS + SHARE_KEYS
YIELDS_AFTER = "alpha_burned_pct"
# the file's key each output key comes from (its reason, when the file nulls it)
_SOURCE = {"tao_emission": "tao_emission_rao", "tao_emission_rao": "tao_emission_rao", "etao": "etao_rao",
           "emission_share": "emission_share_bits", "emission_share_bits": "emission_share_bits",
           "gate": "gate_bits", "gate_bits": "gate_bits"}
_DIGITS = re.compile(r"(0|[1-9][0-9]{0,19})")
_SIGNED = re.compile(r"(0|-?[1-9][0-9]{0,39})")
_BITS = re.compile(r"(0|[1-9][0-9]{0,38})")
ROOT_ONLY = "root_only_last_epoch"  # the file's flag
ROOT_ONLY_RULE = ("a subnet is root-only when, at its last epoch as the seed at H stores it, "
                  "AlphaDividendsPerSubnet(netuid, *) sums to 0 and RootAlphaDividendsPerSubnet(netuid, *) "
                  "sums above 0; the chain recycles the whole validator alpha of a root-only epoch "
                  "(run_coinbase.rs distribute_emission), so its four observed yields are 0")
_FILE_KEYS = ("tao_emission_rao", "etao_rao", "validator_pending_rao", "stake_base_rao", "emission_share_bits",
              "gate_bits", ROOT_ONLY)
# null reasons that come from the data, not from a failure: the loop logs no WARN for them
NO_GATE = "no gate factor"  # the start of the step's reason for a gate it did not make
DATA_NULLS = (NO_GATE, "the staked alpha base S0 is not above 0")
# fill's cause of one null key on one row (its causes argument; dtaostats.json keeps one reason a key)
CAUSE_NO_ROW = "no_terms_row"  # the file has rows, but none for this subnet
CAUSE_S0 = "no_stake_base"  # a yield: the staked alpha base S0 is not above 0
CAUSE_OTHER = "no_value"  # the file gives no value (no file, a bad file, a null of its own)


def _rao(value):
    """A rao amount: a decimal string of a u64. None for anything else."""
    if isinstance(value, str) and _DIGITS.fullmatch(value) and int(value) <= U64_MAX:
        return int(value)
    return None


def _signed(value):
    """A signed rao count: a decimal string, '-' allowed. None for anything else."""
    if isinstance(value, str) and _SIGNED.fullmatch(value):
        return int(value)
    return None


def _bits(value):
    """U64F64 bits: a decimal string of a u128. None for anything else."""
    if isinstance(value, str) and _BITS.fullmatch(value) and int(value) < (1 << 128):
        return int(value)
    return None


def observed_order(keys):
    """The observed group's keys with the four yields after alpha_burned_pct (or at the end)."""
    keys = [k for k in keys if k not in YIELDS]
    at = keys.index(YIELDS_AFTER) + 1 if YIELDS_AFTER in keys else len(keys)
    return tuple(keys[:at]) + YIELDS + tuple(keys[at:])


def load(path):
    """({netuid: {file key: int, {part: int} or None}}, {file key: reason}) from the step's terms
    file. A missing or malformed file gives ({}, reason for every file key)."""
    try:
        with open(path) as f:
            doc = json.load(f)
    except OSError as e:
        why = f"the step wrote no emission-terms file ({type(e).__name__})"
        return {}, dict.fromkeys(_FILE_KEYS, why)
    except ValueError:
        why = "the step's emission-terms file is not JSON"
        return {}, dict.fromkeys(_FILE_KEYS, why)
    try:
        reasons = {k: str(v) for k, v in doc["null_reasons"].items()}
        rows = {}
        for n, row in doc["per_netuid"].items():
            etao = row["etao_rao"]
            etao_v = None
            if etao is not None:
                if sorted(etao) != sorted(ETAO_PARTS):
                    raise ValueError(f"sn{n} etao parts {sorted(etao)}")
                etao_v = {p: _rao(etao[p]) for p in ETAO_PARTS}
                if None in etao_v.values():
                    raise ValueError(f"sn{n} etao is not rao")
            got = {"etao_rao": etao_v}
            for key, parse in (("tao_emission_rao", _rao), ("validator_pending_rao", _rao), ("stake_base_rao", _signed),
                               ("emission_share_bits", _bits), ("gate_bits", _bits)):
                raw = row[key]
                got[key] = None if raw is None else parse(raw)
                if raw is not None and got[key] is None:
                    raise ValueError(f"sn{n} {key} is not a rao count")
            flag = row.get(ROOT_ONLY)  # absent in a file of a step before 4b: unknown
            if flag is not None and not isinstance(flag, bool):
                raise ValueError(f"sn{n} {ROOT_ONLY} is not true, false or null")
            got[ROOT_ONLY] = flag
            rows[int(n)] = got
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        why = f"the step's emission-terms file is malformed ({e})"
        return {}, dict.fromkeys(_FILE_KEYS, why)
    return rows, reasons


def yields(a, s0):
    """The four observed yields, in percent, from a and S0 in rao (S0 above 0): each one is
    100 x 7200 x a x days / S0 on its own, in that order (Python integers, so the day, week and
    4-week values are the exact quotient rounded once; the year's 365.25 makes it a float before
    the division). Taking the week as 7 x the day's float instead differs in the last bit on some rows."""
    return {key: 100 * 7200 * a * days / s0 for key, days in YIELD_DAYS.items()}


def validator_alpha(row):
    """a of one row of the file: 0 on a row flagged root-only (its validator alpha is recycled, none goes
    to its stakers), else the file's validator_pending_rao (None when the file gives none)."""
    return 0 if row.get(ROOT_ONLY) is True else row.get("validator_pending_rao")


def observed(row):
    """The KEYS of one row of the file, as the Python program writes them; a key the file does not
    give (or a yield on a row whose S0 is not above 0) is None."""
    tao, etao = row.get("tao_emission_rao"), row.get("etao_rao")
    out = {"tao_emission": None if tao is None else tao / RAO,
           "tao_emission_rao": None if tao is None else str(tao),
           "etao": None}
    if etao is not None:
        out["etao"] = {p: etao[p] / RAO for p in ETAO_PARTS}
        out["etao"].update((f"{p}_rao", str(etao[p])) for p in ETAO_PARTS)
    a, s0 = validator_alpha(row), row.get("stake_base_rao")
    out.update(yields(a, s0) if a is not None and s0 is not None and s0 > 0 else dict.fromkeys(YIELDS))
    for key in ("emission_share", "gate"):
        bits = row.get(f"{key}_bits")
        out[key] = None if bits is None else bits / FRAC64
        out[f"{key}_bits"] = None if bits is None else str(bits)
    return out


def fill(parts, path, causes=None):
    """Put the terms file's values into each row's observed group (parts[n]["observed"], the row
    parts of document.rows_at_h), the yields after alpha_burned_pct, and return {key: reason} for
    each of KEYS left null on some row. When causes is a dict, it also gets {netuid: {key: cause}} for
    each null key of each row, one cause each (CAUSE_NO_ROW, CAUSE_S0, CAUSE_OTHER): the reason of a
    key names its first cause only. The rows and the return value are the same with or without it."""
    rows, reasons = load(path)
    missing = "the step's emission-terms file has no row for this subnet"
    out, not_above_0 = {}, {}
    cause_of = {} if causes is None else causes
    for n in sorted(parts):
        row = rows.get(n, {})
        group = parts[n]["observed"]
        # A row the hook gates nothing on (its share is 0 before the gate, as on a new subnet whose whole
        # price is discounted for recent buying) has no gate keys: the step's own answer, over the state's.
        if row.get("gate_bits") is None and row.get("emission_share_bits") == 0 \
                and str(reasons.get("gate_bits")).startswith(NO_GATE):
            group.pop("gate", None)
            group.pop("gate_bits", None)
        # only the keys the row has: a row with a zero share at H already has no gate keys
        values = {k: v for k, v in observed(row).items() if k in group}
        group.update(values)
        ordered = {k: group[k] for k in observed_order(group)}
        group.clear()  # the same dict, in the new order
        group.update(ordered)
        for key, value in values.items():
            if value is not None:
                continue
            cause = CAUSE_OTHER
            if rows and n not in rows:
                why, cause = missing, CAUSE_NO_ROW
            elif key not in YIELDS:
                why = reasons.get(_SOURCE[key])
            elif validator_alpha(row) is None:
                why = reasons.get("validator_pending_rao")
            elif row.get("stake_base_rao") is None:
                why = reasons.get("stake_base_rao")
            else:
                not_above_0.setdefault(key, []).append(f"sn{n} S0 {row['stake_base_rao']}")
                cause_of.setdefault(n, {})[key] = CAUSE_S0
                continue
            cause_of.setdefault(n, {})[key] = cause
            out.setdefault(key, why or "the step's emission-terms file gives no value and no reason")
    for key, where in not_above_0.items():
        out.setdefault(key, "the staked alpha base S0 is not above 0 on these rows: " + "; ".join(where))
    return out


def root_only(path, netuids):
    """meta.root_only from the step's terms file for the rows `netuids`: {"rule", "netuids" (the rows
    flagged root-only, whose four yields fill sets to 0, ascending), "count", "state", "reason"}, only
    strings and integers, never null. state is "known" when the file gives the flag, true or false, on
    every row, else "unknown" with the reason (a seed that does not mark both dividend maps as read in
    full, such as one recorded before 4b, makes the step write a null flag on every row: today's yields)."""
    rows, reasons = load(path)
    flags = {n: rows.get(n, {}).get(ROOT_ONLY) for n in sorted(netuids)}
    flagged = [n for n, f in flags.items() if f is True]
    unknown = [n for n, f in flags.items() if f is None]
    if not flags:
        state, why = "unknown", "this file has no subnet rows"
    elif not unknown:
        state, why = "known", ("the seed at H marks the last epoch's dividend maps as read in full: the flag "
                               "is read on every row; the subnets in netuids have their four yields at 0")
    else:
        state = "unknown"
        absent = [n for n in unknown if rows and n not in rows]
        if absent and len(absent) == len(unknown):
            why = "the step's emission-terms file has no row for these subnets: " + ", ".join(f"sn{n}" for n in absent)
        else:
            why = reasons.get(ROOT_ONLY) or "the step's emission-terms file gives no root-only flag and no reason"
    return {"rule": ROOT_ONLY_RULE, "netuids": flagged, "count": len(flagged), "state": state, "reason": str(why)}


def unknown_root_only(reason):
    """meta.root_only where no terms file is read for the file (a stale or fallback meta)."""
    return {"rule": ROOT_ONLY_RULE, "netuids": [], "count": 0, "state": "unknown", "reason": reason}


def failed_keys(reasons):
    """The keys of fill's {key: reason} whose null comes from a failure (no file, a bad file, a failed
    guard, a panic) rather than from the data (a row the hook does not gate, an S0 not above 0), sorted."""
    return sorted(k for k, why in reasons.items() if not why.startswith(DATA_NULLS))
