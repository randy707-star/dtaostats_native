"""Key and value parity with the Python program's dtaostats.json (its writer at the commit the fixture names).

tests/fixtures/p2-keys.json holds the key names that program writes, read from its writer source by
tests/make_p2_keys.py, with the commit and the sha12 of that source. This file checks one output of the
block loop (the golden-2 fixture: two blocks, a simulation result carried) against it:
  - every row starts with today's keys, that program's 15 less tao_dereg_excess (legacy.DROPPED_KEYS, never
    written), in that program's order;
  - every row key and every meta key that program writes is here (but the two meta keys named in
    META_NOT_WRITTEN), the meta keys first and in its order, and every row's observed group has that
    program's observed keys, in its order; gate and gate_bits only on the rows that program gives them;
  - the file has no null: a key without a value is left out, with a stated reason (meta.native_null_reasons,
    meta.model_pending, or a reason beside it);
  - the values this build computes equal that program's own golden-2 file, at the default choices and at
    the six choices flipped (pinned below);
  - drain_note is on the Null-consensus rows only, with that program's text (which has null on the others);
  - the top-level keys are that program's, in its order; block_emission and dereg_next are the two
    runtime API answers of the info post (the fake node gives 1 TAO a block and no subnet to prune, so
    dereg_next is left out with that reason); the others equal that program's own code on the same seed.
Run: LOOP_TEST_REAL_BIN=<binary> unshare -rn python3 -I -B -m unittest discover -s tests -p test_schema_parity.py
"""
import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from test_loop import (FIX, GOLDEN, RAO, REPO, SIM_CMD, Capture, Harness, check_file, config, document, every,
                       fake_node, golden_seed, legacy, needs_bin, seeder, set_env, simrunner, wait_for)

import terms  # noqa: E402  (tools/loop is on the path through test_loop)
import v2  # noqa: E402

with open(os.path.join(FIX, "p2-keys.json")) as _f:
    PY = json.load(_f)

DRAIN_NOTE_TEXT = "null consensus: if no UID holds stake, this drain goes to miners, not validators"
# The keys of that program's forecast meta (forecast/publish.py View.meta at the fixture commit), which its
# writer spreads into meta as **sim.meta(); the writer source alone does not list them.
SIM_META_KEYS = ("sim_s", "horizons", "sim_block", "sim_age_blocks", "sim_labels")
# That program's meta keys this build does not write.
META_NOT_WRITTEN = {
    "labels": "that program's group labels do not fit: next here is the state of H+1 after any epoch drain",
    "rejected_lots": "the native simulation reports no rejected claim slices",
    "selfcheck": "no runtime self-check; the live next-block meter (native_meter) checks the replay instead",
    "sim_labels": "the native simulation names no scenario labels",
    "settings": "the loop logs its settings in its start line; it does not copy them into each file",
}

# The Python program's top-level keys on the golden-2 seed, from its own code (the same run as below):
# the stored gate bar and rank, and its totals.
PYTHON_TOP = {"emission_gate_bar": 87896486709448646 / 2**64, "emission_gate_bar_bits": "87896486709448646",
              "emission_bar_rank": 48, "totals": {"tao_in_total": 1893244.973753916,
                                                  "root_sell_tao_observed_rao": "0"}}  # its third key is null

# SubtensorModule.TaoInRefundDeploymentBlock at the golden-2 block, as the Python program's own site test
# records it. The fixture seed does not hold this item; the fake node serves it in the info post.
REFUND_BLOCK = 8_334_450
REGISTERED_AFTER_REFUND = 24  # rows of the golden-2 seed registered after that block

# The Python program's own golden-2 file (its golden test's run, main.run on its recorded node: dtaostats.json
# sha256 f82439ca9add..., reproduced byte for byte from a git archive of the fixture commit), and the same run
# with its eight choices flipped (dtaostats.json sha256 e451bf39d891...); FLIPPED holds the six this build keeps
# (its two selling choices moved only yield_4wpct, which is not compared). Pinned: the sha256 of the canonical
# JSON ({netuid: {"legacy": {...}, "observed": {...}}}, sorted keys, no spaces) of today's keys but yield_4wpct
# (13 a row) and the observed keys but the eleven this build leaves null (32 a row) on the 128 rows: 5,760 values.
# Commit 21 (tao_dereg_excess dropped) re-pinned both from 14 keys a row to 13: the commit-20 code reproduced
# the 14-key pins on the same rows, and the Python program's golden-2 file gives the same 13-key golden pin.
P2_GOLDEN2_SHA256 = "4af7d086bc2e6efd3939bd3f8cb69bcbd752ab7cc3af463aa52e4d126118d5b0"
P2_FLIPPED_SHA256 = "876b853bd56cbd650fb0e12e964b43645a64f4f62540aa084da0e0715ec1269b"
FLIPPED = {"ALPHA_OUT": "site", "ALPHA_HELD": "unburned", "ALPHA_BURNED": "counter", "ROOT_PROP": "stored",
           "BURN_PCT": "slot", "YIELD_BASE": "stake"}
COMPARED_LEGACY = [k for k in PY["legacy_keys"]
                   if k not in legacy.NULL_REASONS and k != "yield_4wpct" and k not in legacy.DROPPED_KEYS]
TODAYS_KEYS = [k for k in PY["legacy_keys"] if k not in legacy.DROPPED_KEYS]  # that program's, less the dropped
COMPARED_OBSERVED = [k for k in PY["observed_keys"] if k not in legacy.OBSERVED_NULL_REASONS]
# The rows without gate and gate_bits on golden 2 (no gate factor at H+1): none. That program, made at spec
# 497, left them out of 20 rows, where the chain then lowered a share to 0 because the miners burned everything.
GATELESS = []
NULL_CONSENSUS_ROWS = ["sn116", "sn120", "sn24", "sn37", "sn42", "sn58"]

_OUTPUT = {}


def served_seed():
    seed = golden_seed("golden2")
    refund = "0x" + REFUND_BLOCK.to_bytes(8, "little").hex()
    return dict(seed, kv={**seed["kv"], seeder.REFUND_BLOCK: refund})


def output(test):
    """The newest file of a two-block run on the golden-2 fixture with a simulation carried (made once)."""
    if "doc" not in _OUTPUT:
        set_env(test, FAKE_SIM_SLEEP="0.05")
        h = Harness(test, fake_node.chain_from_seed(served_seed(), 2), env={"SIM_CMD": SIM_CMD}).start()
        h.at(0)
        test.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))
        path = h.at(1)
        doc, data = check_file(test, path)
        _OUTPUT.update(doc=doc, data=data)
    return _OUTPUT["doc"]


def rows_of(doc):
    return {k: v for k, v in doc.items() if k.startswith("sn")}


def subset_sha256(doc):
    subset = {name[2:]: {"legacy": {k: row[k] for k in COMPARED_LEGACY},
                         "observed": {k: row["observed"][k] for k in COMPARED_OBSERVED}}
              for name, row in rows_of(doc).items()}
    return hashlib.sha256(json.dumps(subset, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def p2_meta_keys():
    """That program's meta keys in its order, its forecast's spread out, less the ones this build does not write."""
    keys = []
    for k in PY["meta_keys"]:
        keys += SIM_META_KEYS if k == "**sim.meta()" else [k]
    return [k for k in keys if k not in META_NOT_WRITTEN]


class Fixture(unittest.TestCase):
    def test_the_fixture_names_its_source(self):
        self.assertEqual(PY["source"], {"repository": "dtaostats_python", "commit": "8c40dc8c0c49",
                                        "file": "dtaostats/writer.py", "sha12": "4ea3c84576dc"})
        self.assertEqual(PY["row_keys"], PY["legacy_keys"] + ["observed", "drain_note"])
        self.assertEqual(tuple(TODAYS_KEYS), legacy.LEGACY_KEYS)
        self.assertEqual(legacy.DROPPED_KEYS, ("tao_dereg_excess",))  # that program writes it
        self.assertEqual([k for k in legacy.DROPPED_KEYS if k in PY["legacy_keys"]], list(legacy.DROPPED_KEYS))
        self.assertEqual(tuple(PY["observed_keys"]), legacy.OBSERVED_KEYS)
        self.assertEqual(document.DRAIN_NOTE, DRAIN_NOTE_TEXT)
        self.assertEqual(PY["meta_keys"].count("**sim.meta()"), 1)
        self.assertEqual(p2_meta_keys(), list(document.META_ORDER))

    def test_every_key_left_null_says_what_it_needs(self):
        self.assertEqual(PY["top_level_keys"], ["time", "block", *document.P2_TOP_KEYS, "next", "meta"])
        self.assertEqual(legacy.NULL_REASONS, {})
        self.assertTrue(all(why.strip() for why in legacy.OBSERVED_NULL_REASONS.values()))
        self.assertTrue(all(why.strip() for why in META_NOT_WRITTEN.values()))
        self.assertTrue(document.NO_DEREG.strip())
        self.assertEqual((len(COMPARED_LEGACY), len(COMPARED_OBSERVED)), (13, 32))


@needs_bin
class Parity(unittest.TestCase):
    def test_every_row_starts_with_todays_14_keys_in_order(self):
        doc = output(self)
        rows = rows_of(doc)
        self.assertEqual(len(rows), 128)
        self.assertIn("yield_4wpct", doc["meta"]["model_pending"])  # one short simulation: no 4-week value here
        for name, row in rows.items():
            self.assertEqual(list(row)[:13], [k for k in TODAYS_KEYS if k != "yield_4wpct"], name)
        full = rows_of(v2_output(self)[0])  # the forecast to 4 weeks: all 14
        self.assertEqual({tuple(row)[:14] for row in full.values() if "yield_4wpct" in row}, {tuple(TODAYS_KEYS)})

    def test_every_row_key_meta_key_and_observed_key_of_the_python_program_is_written_but_the_dropped(self):
        doc = output(self)
        for name, row in rows_of(doc).items():
            self.assertEqual({k for k in PY["row_keys"] if k not in row} - {"drain_note"},
                             {*legacy.DROPPED_KEYS, "yield_4wpct"}, name)
            gateless = int(name[2:]) in GATELESS
            left_out = doc["meta"]["native_null_reasons"]["observed"]
            self.assertEqual(list(row["observed"]), [k for k in PY["observed_keys"]
                                                     if not (gateless and k in legacy.GATE_KEYS) and k not in left_out], name)
        expected = [k for k in p2_meta_keys() if k not in doc["meta"]["native_null_reasons"]["meta"]]
        self.assertEqual(list(doc["meta"])[:len(expected)], expected)

    def test_the_gate_keys_are_on_every_row_with_a_gate_factor(self):
        rows = rows_of(output(self))
        self.assertEqual(sorted(int(name[2:]) for name, row in rows.items() if "gate" not in row["observed"]),
                         GATELESS)
        self.assertEqual(sorted(document.gated(golden_seed("golden2")) & {int(n[2:]) for n in rows}),
                         sorted(int(n[2:]) for n in rows if int(n[2:]) not in GATELESS))
        for name, row in rows.items():
            self.assertEqual("gate" in row["observed"], "gate_bits" in row["observed"], name)

    def test_no_null_and_a_stated_reason_for_every_key_left_out(self):
        doc = output(self)
        meta = doc["meta"]
        reasons = meta["native_null_reasons"]
        self.assertEqual([p for p, _, v in every(doc) if v is None], [])
        self.assertEqual([k for k in document.META_ORDER if k not in meta and k not in reasons["meta"]], [])
        self.assertEqual([k for k in document.TOP_KEYS if k not in doc and k not in reasons["top"]], [])
        # the step's emission terms fill the others (tools/loop/terms.py)
        self.assertEqual(sorted(reasons["observed"]), sorted(set(legacy.OBSERVED_NULL_REASONS) - set(terms.KEYS)))
        self.assertEqual(list(reasons), ["meta", "observed", "top"])

    def test_the_values_equal_the_python_programs_golden_2_file(self):
        doc = output(self)
        self.assertEqual(subset_sha256(doc), P2_GOLDEN2_SHA256)
        self.assertEqual(doc["meta"]["choices"], legacy.DEFAULT_CHOICES)
        after = [name for name, row in rows_of(doc).items() if row["observed"]["registered_at"] > REFUND_BLOCK]
        self.assertEqual(len(after), REGISTERED_AFTER_REFUND)
        for name in after:  # the second regime: tao_in / (alpha_in + alpha_held), here from rounded inputs
            row = rows_of(doc)[name]
            self.assertAlmostEqual(row["liq_price"] * (row["alpha_in"] + row["alpha_held"]) / row["tao_in"], 1.0,
                                   places=12, msg=name)

    def test_with_the_six_choices_flipped_the_values_equal_the_python_programs_file_made_the_same_way(self):
        h = Harness(self, fake_node.chain_from_seed(served_seed(), 1), env=FLIPPED).start()
        doc, _ = check_file(self, h.at(0))
        self.assertEqual(subset_sha256(doc), P2_FLIPPED_SHA256)
        self.assertEqual(doc["meta"]["choices"], FLIPPED)
        self.assertEqual(doc["meta"]["alpha_held_source"], document.ALPHA_HELD_SOURCE["unburned"])
        self.assertNotEqual(P2_FLIPPED_SHA256, P2_GOLDEN2_SHA256)

    def test_the_drain_note_is_on_the_null_consensus_rows_only_with_the_python_programs_text(self):
        noted = {name: row["drain_note"] for name, row in rows_of(output(self)).items() if "drain_note" in row}
        self.assertEqual(sorted(noted), NULL_CONSENSUS_ROWS)
        self.assertEqual(set(noted.values()), {DRAIN_NOTE_TEXT})

    def test_the_sell_scenario_is_the_shared_fixed_object_and_named_as_not_modelled(self):
        meta = output(self)["meta"]
        self.assertEqual(meta["sell_scenario"], {"yield_4wpct": "root_miner", "new_default": "none"})
        self.assertTrue({"sell_scenario", "yield_4wpct"} <= set(meta["model_pending"]))

    def test_the_top_level_keys_are_the_pages_top_line_then_dereg_next_and_totals(self):
        doc = output(self)
        self.assertEqual([k for k in doc if not k.startswith("sn")],
                         ["time", "block", *(k for k in document.TOP_KEYS if k != "dereg_next"), "next", "meta"])
        # the Python program wrote five raw numbers at the top level: they are in totals now, with its three sums
        self.assertEqual(document.TOP_KEYS, (*document.PAGE_TOP, *document.P2_TOP_KEYS[5:]))
        self.assertEqual(list(doc["totals"]), [*PYTHON_TOP["totals"], *document.TOTALS_OWN])
        self.assertEqual({k: doc["totals"][k] for k in PYTHON_TOP["totals"]}, PYTHON_TOP["totals"])
        self.assertEqual({k: doc["totals"][k] for k in PYTHON_TOP if k != "totals"},
                         {k: v for k, v in PYTHON_TOP.items() if k != "totals"})
        self.assertEqual((doc["totals"]["block_emission"], doc["totals"]["block_emission_rao"]),
                         (fake_node.FAKE_BLOCK_EMISSION / RAO, str(fake_node.FAKE_BLOCK_EMISSION)))
        self.assertEqual(doc["emission_per_block"], doc["totals"]["block_emission"])
        rows = [v for k, v in doc.items() if k.startswith("sn")]
        self.assertEqual(doc["chain_buy_per_block"], sum(int(r["observed"]["chain_buy_tao_rao"]) for r in rows) / RAO)
        self.assertTrue(0 <= doc["tao_injected_per_block"] <= doc["emission_per_block"], doc["tao_injected_per_block"])
        self.assertEqual(doc["meta"]["native_null_reasons"]["top"], {"dereg_next": document.NO_DEREG})
        self.assertIn("root_sell_tao_per_block", doc["meta"]["model_pending"])
        self.assertEqual(tuple(config.CHOICES), tuple(doc["meta"]["choices"]))


# ---- dtaostats-v2.json (tools/loop/v2.py, SPEC-B section 2 FILE 1) ------------------------------------------
# The key rules, written here on their own (not v2.py's patterns): every key, and the subnets' keys.
V2_KEY = re.compile(r"[a-z][a-z0-9_]*")
V2_SUBNET_KEY = re.compile(r"sn[0-9]+")
V2_HORIZONS = (7200, 50400, 201600)
V2_FORECAST = {"step_k": 7200, "mode": "fast", "scenarios": ["miners_hold", "miners_sell"]}
# The simulation's null reasons as src/sim.rs readout writes them (the S0 one with made-up amounts).
SIM_NO_S0_TEXT = ("alpha_yield_pct: the outstanding alpha base at the start block is not positive "
                  "(SubnetAlphaOut 5 rao, subtracted 6 rao)")
SIM_NO_PRICE_TEXT = "price_drop_pct: no positive pool price at the start block (price {})"
V2_OMIT_WORDS = ("dissolving", "vanished", "no_terms_row")  # the reason words of "omitted" (tools/loop/v2.py, OMIT)
_V2_OUTPUT = {}


def v2_walk(obj, path=()):
    """(path, value) of every value, depth first."""
    yield path, obj
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from v2_walk(v, path + (k,))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from v2_walk(v, path + (i,))


def v1_rows(doc):
    return {int(k[2:]): v for k, v in doc.items() if k.startswith("sn") and k[2:].isdigit()}


def assert_v2_keys(test, out):
    """Every key matches ^[a-z][a-z0-9_]*$; the subnets' keys match ^sn[0-9]+$, are sn<netuid>, in ascending netuid."""
    for path, value in v2_walk(out):
        if isinstance(value, dict):
            for k in value:
                test.assertIsNotNone(V2_KEY.fullmatch(k), f"{path + (k,)}")
                if path == ("subnets",):
                    test.assertIsNotNone(V2_SUBNET_KEY.fullmatch(k), k)
    netuids = [int(k[2:]) for k in out["subnets"]]
    test.assertEqual(netuids, sorted(netuids))
    test.assertEqual(len(set(netuids)), len(netuids))
    for k, row in out["subnets"].items():
        test.assertEqual(row["netuid"], int(k[2:]))
    test.assertEqual(list(out), ["schema", "block", "hash", "time", "spec_version", "run_id", "subnets", "omitted"])
    for k, word in out["omitted"].items():
        test.assertIsNotNone(V2_SUBNET_KEY.fullmatch(k), k)
        test.assertIn(word, V2_OMIT_WORDS, k)
        test.assertNotIn(k, out["subnets"])
    omitted = [int(k[2:]) for k in out["omitted"]]
    test.assertEqual(omitted, sorted(omitted))


def assert_v2_no_null(test, out):
    """No null anywhere, every number finite, no true / false; flags a list of text on every row."""
    for path, value in v2_walk(out):
        test.assertIsNotNone(value, f"{path} is null")
        test.assertNotIsInstance(value, bool, f"{path}")
        if isinstance(value, float):
            test.assertTrue(math.isfinite(value), f"{path} = {value!r}")
    for k, row in out["subnets"].items():
        test.assertTrue(isinstance(row["flags"], list) and all(isinstance(f, str) for f in row["flags"]), k)


def assert_v2_equals_v1(test, v1, out):
    """G2 on values: every v2 number equals its dtaostats.json cell from the same run, but the cells an O-rule
    filled, which carry the rule's flag; d1 / w1 est = the formula on the v1 cell and the row's observed yield.
    An omitted subnet is a v1 row with the null its reason word names. Returns the counts of the G2 line."""
    meta = v1["meta"]
    test.assertEqual((out["schema"], out["block"], out["hash"], out["time"], out["spec_version"], out["run_id"]),
                     ("dtaostats-v2", v1["block"], meta["hash"], v1["time"], meta["spec_version"],
                      meta["forecast"]["run_id"]))
    rows = v1_rows(v1)
    omitted = {int(k[2:]): word for k, word in out["omitted"].items()}
    test.assertEqual(sorted(int(k[2:]) for k in out["subnets"]),
                     sorted((set(rows) | set(meta["not_started"])) - set(omitted)))
    for n, word in omitted.items():
        row = rows[n]
        if word == "no_terms_row":
            test.assertTrue(any(row["observed"].get(y) is None for y in ("yield_per_day", "yield_per_week",
                                                                         "yield_per_4week")), n)
        else:  # dissolving / vanished: a drop null with a start price above 0 / NaN in the simulation's reason
            prices = [c["reason"].rsplit("(price ", 1)[1].rstrip(")") for name in ("miners_hold", "miners_sell")
                      for c in row["sim"][name].values()
                      if c.get("price_drop_pct") is None and "(price " in (c.get("reason") or "")]
            test.assertTrue(any((p == "NaN") if word == "vanished" else (p != "NaN" and float(p) > 0)
                                for p in prices), (n, word, prices))
    counts = {"numbers": 0, "o_rows": 0, "no_price": 0, "no_stake_base": 0, "not_emitting": 0, "not_started": 0,
              "omitted": out["omitted"]}
    missing = f"the simulation from block {meta['sim_block']} has no result for this subnet"
    for key, r in out["subnets"].items():
        n = int(key[2:])
        w4 = r["s1"]["w4"]
        test.assertEqual((r["est_yield_w4_pct"], r["yield_4wpct"], r["price_impact_w4_pct"]),
                         (w4["est_yield_pct"], w4["est_yield_pct"], w4["price_drop_pct"]), key)
        numbers = [v for p, v in v2_walk(r) if isinstance(v, (int, float)) and p != ("netuid",)]
        if n not in rows:  # O8: a not-started subnet, no row in dtaostats.json: counted apart
            test.assertIn(n, meta["not_started"])
            test.assertEqual(r["flags"], ["not_emitting"], key)
            test.assertEqual(set(numbers), {0.0}, key)
            counts["not_started"] += 1
            continue
        counts["numbers"] += len(numbers)
        counts["o_rows"] += bool(r["flags"])
        for flag in r["flags"]:
            counts[flag] += 1
        row = rows[n]
        for k in v2.SITE_KEYS:
            test.assertEqual(r[k], row[k], f"{key}.{k}")
        if "not_emitting" in r["flags"]:  # O8: the forecast has no result for this subnet
            test.assertEqual(r["flags"], ["not_emitting"], key)
            for name in ("miners_hold", "miners_sell"):
                for h in ("d1", "w1", "w4"):
                    c1 = row["sim"][name][h]
                    test.assertEqual((c1["reason"], c1.get("alpha_yield_pct"), c1.get("price_drop_pct")),
                                     (missing, None, None))
            test.assertEqual(set(numbers[len(v2.SITE_KEYS):]), {0.0}, key)
            continue
        filled = set()
        for s, name in (("s0", "miners_hold"), ("s1", "miners_sell")):
            for hname, h, ykey in (("d1", 7200, "yield_per_day"), ("w1", 50400, "yield_per_week"),
                                   ("w4", 201600, "yield_per_4week")):
                c1, c2 = row["sim"][name][hname], r[s][hname]
                pd, ay, y = c1.get("price_drop_pct"), c1.get("alpha_yield_pct"), row["observed"].get(ykey)
                if pd is None:
                    filled.add("no_price")
                    pd = 0.0
                if ay is None:
                    filled.add("no_stake_base")
                    ay = 0.0
                if y is None:
                    filled.add("no_stake_base")
                    y = 0.0
                test.assertEqual((c2["price_drop_pct"], c2["alpha_yield_pct"]), (pd, ay), f"{key}.{s}.{hname}")
                test.assertEqual(c2["est_yield_pct"], (100.0 + y) * (1.0 - pd / 100.0) - 100.0, f"{key}.{s}.{hname}")
                if h == 201600:
                    v1_est = c1.get({"miners_hold": "net_yield_pct", "miners_sell": "est_yield_pct"}[name])
                    if c1.get("price_drop_pct") is None or row["observed"].get(ykey) is None:
                        test.assertIsNone(v1_est, key)
                    else:
                        test.assertEqual(c2["est_yield_pct"], v1_est, f"{key}.{s}.w4")
        test.assertEqual(r["flags"], sorted(filled), key)
        if row.get("yield_4wpct") is not None:  # the default choices: the site key is s1 w4 too
            test.assertEqual(r["yield_4wpct"], row["yield_4wpct"], key)
    return counts


def g2_line(counts):
    """The ONE line G2 prints when it holds: the numbers checked in the rows of
    dtaostats.json (each = its v1 cell, or the value of the O-rule its row's flag names), those rows with an O-rule
    flag and per flag, the not-started rows apart (O8 zeros, no v1 row), the omitted subnets per
    reason word."""
    om = list(counts["omitted"].values())
    words = ", ".join(f"{w} {om.count(w)}" for w in V2_OMIT_WORDS if w in om) or "none"
    return (f"V2 G2 MET: {counts['numbers']} of {counts['numbers']} numbers = their v1 cell; O-rule filled "
            f"{counts['o_rows']} (no_price {counts['no_price']}, no_stake_base {counts['no_stake_base']}, "
            f"not_emitting {counts['not_emitting']}); not started {counts['not_started']} (O8 rows of zeros, no v1 "
            f"row); omitted {len(om)} ({words})")


def v2_unit_doc(test, s0_rows=(), price0_rows=(), sim_s0_rows=(), no_result=(), forecast=True,
                horizons=V2_HORIZONS, terms_file=True, price_rows=None, missing_terms_rows=(), causes=None):
    """A dtaostats.json document of the golden-2 seed made by the loop's own functions with no binary: the rows
    (document.rows_at_h), the observed yields from a made-up emission-terms file (terms.fill; S0 = 0 on s0_rows,
    no row for missing_terms_rows, no file when terms_file is false; fill's per-row causes into the causes dict
    when one is given, as the loop passes them), a made-up forecast result in the forecast's shape read as the
    loop reads it (simrunner.parse_result; price_drop_pct null with start price 0 on price0_rows, and with the
    start price text p at the horizons hs on price_rows {netuid: (p, hs)}; alpha_yield_pct null with the S0
    reason on sim_s0_rows, no result for no_result), the sim groups, rows, meta and file as the loop builds them;
    read back from its bytes, with the nulls that the loop's own document has (the file leaves them out)."""
    price_rows = price_rows or {}
    seed = served_seed()
    B = seed["block"]
    parts, not_started, undefined = document.rows_at_h(seed, REFUND_BLOCK)
    d = tempfile.mkdtemp(prefix="v2-unit-")
    test.addCleanup(shutil.rmtree, d, True)
    terms_path = os.path.join(d, f"s3-terms-b{B}.json")
    if terms_file:
        per = {str(n): {"tao_emission_rao": str(RAO + n), "etao_rao": {p: str(n) for p in terms.ETAO_PARTS},
                        "validator_pending_rao": str(10**6 * n + 7),
                        "stake_base_rao": "0" if n in s0_rows else str(10**15 + 3 * n),
                        "emission_share_bits": str(n << 50), "gate_bits": str(1 << 63)}
               for n in parts if n not in missing_terms_rows}
        with open(terms_path, "w") as f:
            json.dump({"null_reasons": {}, "per_netuid": per}, f)
    terms_nulls = terms.fill(parts, terms_path, causes)

    def cell(n, scenario, h):
        sell = scenario == "root-miner"
        c = {"alpha_yield_pct": 0.01 * n + h / 1e6 + (0.5 if sell else 0.0),
             "price_drop_pct": (n % 9) * 1.25 - 3.0 + h / 1e5 + (2.0 if sell else 0.0)}
        why = []
        if n in sim_s0_rows:
            c["alpha_yield_pct"] = None
            why.append(SIM_NO_S0_TEXT)
        if n in price0_rows:
            c["price_drop_pct"] = None
            why.append(SIM_NO_PRICE_TEXT.format(0))
        if n in price_rows and h in price_rows[n][1]:
            c["price_drop_pct"] = None
            why.append(SIM_NO_PRICE_TEXT.format(price_rows[n][0]))
        if why:
            c["reason"] = "; ".join(why)
        return c

    raw = {"meta": {"sim_block": B, "complete": True, "horizons": list(horizons), "blocks_run": max(horizons),
                    "forecast": dict(V2_FORECAST, seconds={"miners_hold": 1.0, "miners_sell": 1.0})},
           "subnets": {str(n): {s: {str(h): cell(n, s, h) for h in horizons} for s in ("root", "root-miner")}
                       for n in parts if n not in no_result}}
    sim = simrunner.parse_result(raw, list(horizons), block=B, complete=True)
    sim.update(sim_s=12.5, complete=True)
    sim = sim if forecast else None
    netuids = sorted(parts)
    observed_4w = {n: parts[n]["observed"].get("yield_per_4week") for n in netuids}
    groups, carried = document.sim_groups(sim, netuids, horizons, B, observed_4w)
    rows = {n: document.assemble_row(parts[n], {}, groups.get(n)) for n in netuids}
    meta = document.build_meta(
        info={"block": B, "hash": seed["hash"], "timestamp_ms": 1_700_000_000_000,
              "spec_version": seed["spec_version"]},
        counters=seeder.Counters(), wall_seconds=0.5, version="test", horizons=horizons, sim=sim, carried=carried,
        has_rows=True, not_started_list=not_started, step_s=1.0, binary_sha12="0" * 12, seed_sha12="1" * 12,
        drained=[], meter_now=None, meter_total={"blocks": 0, "subnet_blocks": 0, "equal": 0},
        observed_nulls={**document.observed_null_reasons(parts, undefined), **terms_nulls}, top_nulls={},
        yield_null=any(r["yield_4wpct"] is None for r in rows.values()), root_only=None)
    return json.loads(document.render(document.build_doc(1_700_000_000.25, B, rows, None, meta, None)))


def v2_logger(test):
    log = logging.getLogger(f"v2-test-{id(test)}")
    capture = Capture()
    log.handlers, log.propagate = [capture], False
    log.setLevel(logging.DEBUG)
    return log, capture


def v2_out_dir(test):
    d = tempfile.mkdtemp(prefix="v2-out-")
    test.addCleanup(shutil.rmtree, d, True)
    os.makedirs(os.path.join(d, document.BLOCKS_DIR))
    return d


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


class V2Unit(unittest.TestCase):
    """v2.py on documents the loop's own functions build from the golden-2 seed, no binary needed."""

    def test_the_site_keys_are_todays_keys_less_yield_4wpct(self):
        self.assertEqual(sorted(v2.SITE_KEYS), sorted(set(legacy.LEGACY_KEYS) - {"yield_4wpct"}))
        self.assertNotIn("tao_dereg_excess", v2.SITE_KEYS)  # commit 21: dropped from both shapes
        self.assertEqual(len(v2.SITE_KEYS), 13)
        self.assertEqual(v2.LATEST, "dtaostats-v2.json")
        self.assertNotEqual(v2.LATEST, document.LATEST)
        self.assertIsNone(document.BLOCK_FILE.match(v2.LATEST))  # prune never counts it as a block file

    def test_keys_no_null_and_every_value_equals_its_v1_cell(self):
        doc = v2_unit_doc(self)
        out = v2.build(doc)
        assert_v2_keys(self, out)
        assert_v2_no_null(self, out)
        assert_v2_equals_v1(self, doc, out)
        self.assertEqual(out["omitted"], {})
        self.assertEqual(len(out["subnets"]), 128 + 3)
        not_started = [int(k[2:]) for k, r in out["subnets"].items() if r["flags"] == ["not_emitting"]]
        self.assertEqual(not_started, doc["meta"]["not_started"])
        self.assertEqual(not_started, [57, 109, 131])
        self.assertEqual([k for k, r in out["subnets"].items() if r["flags"] and int(k[2:]) not in not_started], [])

    def test_the_in_memory_document_and_its_bytes_give_the_same_v2_file_and_the_document_is_not_changed(self):
        doc = v2_unit_doc(self)
        before = document.render(doc)
        self.assertEqual(v2.render(v2.build(doc)), v2.render(v2.build(json.loads(before))))
        for rows in ({}, {"price0_rows": (12,), "sim_s0_rows": (40,), "s0_rows": (33,), "no_result": (44,)}):
            doc = v2_unit_doc(self, **rows)  # the file leaves its nulls out: read back, it gives the same v2 file
            self.assertEqual(v2.render(v2.build(doc)), v2.render(v2.build(json.loads(document.file_bytes(doc)))))
        doc = v2_unit_doc(self)
        self.assertEqual(document.render(doc), before)

    def test_jq_sn58_est_yield_w4_pct_is_a_finite_number(self):
        out_dir = v2_out_dir(self)
        log, capture = v2_logger(self)
        self.assertTrue(v2.write(out_dir, v2_unit_doc(self), log))
        with open(os.path.join(out_dir, "dtaostats-v2.json")) as f:
            value = json.load(f)["subnets"]["sn58"]["est_yield_w4_pct"]
        self.assertIsInstance(value, float)
        self.assertTrue(math.isfinite(value))
        self.assertEqual(capture.records, [])

    def test_o2_a_start_price_of_0_gives_price_drop_0_the_alpha_part_only_and_no_price(self):
        doc = v2_unit_doc(self, price0_rows=(12,))
        out = v2.build(doc)
        r = out["subnets"]["sn12"]
        self.assertEqual(r["flags"], ["no_price"])
        obs = v1_rows(doc)[12]["observed"]
        for s in ("s0", "s1"):
            for h, ykey in (("d1", "yield_per_day"), ("w1", "yield_per_week"), ("w4", "yield_per_4week")):
                self.assertEqual(r[s][h]["price_drop_pct"], 0.0)
                self.assertEqual(r[s][h]["est_yield_pct"], (100.0 + obs[ykey]) - 100.0)  # the alpha part only
        self.assertIsNone(v1_rows(doc)[12]["yield_4wpct"])
        assert_v2_no_null(self, out)
        assert_v2_equals_v1(self, doc, out)

    def test_o4_s0_not_above_0_gives_yield_0_the_price_part_only_and_no_stake_base(self):
        doc = v2_unit_doc(self, s0_rows=(33,))
        why = doc["meta"]["native_null_reasons"]["observed"]["yield_per_4week"]
        self.assertTrue(why.startswith(v2.TERMS_NO_S0), why)  # terms.fill's own text, as v2 reads it
        self.assertIn("sn33 S0 0", why)
        out = v2.build(doc)
        r = out["subnets"]["sn33"]
        self.assertEqual(r["flags"], ["no_stake_base"])
        for s in ("s0", "s1"):
            for h in ("d1", "w1", "w4"):
                self.assertEqual(r[s][h]["est_yield_pct"], (1.0 - r[s][h]["price_drop_pct"] / 100.0) * 100.0 - 100.0)
        self.assertIsNone(v1_rows(doc)[33]["yield_4wpct"])
        assert_v2_no_null(self, out)
        assert_v2_equals_v1(self, doc, out)

    def test_o4_a_simulated_s0_not_positive_gives_alpha_yield_0_and_no_stake_base(self):
        doc = v2_unit_doc(self, sim_s0_rows=(40,))
        out = v2.build(doc)
        r = out["subnets"]["sn40"]
        self.assertEqual(r["flags"], ["no_stake_base"])
        self.assertEqual({r[s][h]["alpha_yield_pct"] for s in ("s0", "s1") for h in ("d1", "w1", "w4")}, {0.0})
        self.assertEqual(r["est_yield_w4_pct"], v1_rows(doc)[40]["yield_4wpct"])  # the price part is v1's
        assert_v2_equals_v1(self, doc, out)

    def test_o8_a_subnet_the_forecast_has_no_result_for_is_a_row_of_zeros_with_not_emitting(self):
        doc = v2_unit_doc(self, no_result=(44,))
        out = v2.build(doc)
        r = out["subnets"]["sn44"]
        self.assertEqual(r["flags"], ["not_emitting"])
        self.assertEqual({k: r[k] for k in v2.SITE_KEYS}, {k: v1_rows(doc)[44][k] for k in v2.SITE_KEYS})
        self.assertEqual(r["s0"], r["s1"])
        self.assertEqual({v for p, v in v2_walk(r["s1"]) if isinstance(v, float)}, {0.0})
        self.assertEqual((r["est_yield_w4_pct"], r["yield_4wpct"], r["price_impact_w4_pct"]), (0.0, 0.0, 0.0))
        assert_v2_no_null(self, out)
        assert_v2_equals_v1(self, doc, out)

    def test_o8_a_not_started_subnet_is_a_row_of_zeros_with_not_emitting(self):
        doc = v2_unit_doc(self)
        out = v2.build(doc)
        for n in (57, 109, 131):
            self.assertNotIn(f"sn{n}", doc)
            r = out["subnets"][f"sn{n}"]
            self.assertEqual((r["netuid"], r["flags"]), (n, ["not_emitting"]))
            self.assertEqual({v for p, v in v2_walk(r) if isinstance(v, float)}, {0.0})

    def test_a_null_no_rule_covers_or_a_value_not_finite_refuses_the_file(self):
        def set_(path, value, reason=None):
            def change(doc):
                obj = doc
                for k in path[:-1]:
                    obj = obj[k]
                obj[path[-1]] = value
                if reason is not None:
                    obj["reason"] = reason
            return change

        cell = ("sn5", "sim", "miners_sell", "d1")
        cases = [
            ("price nan", set_(("sn5", "price"), float("nan")), "sn5.price is not a finite number"),
            ("site null", set_(("sn5", "alpha_held"), None), "sn5.alpha_held is not a finite number"),
            ("drop inf", set_(cell + ("price_drop_pct",), float("inf")), "price_drop_pct is not a finite number"),
            ("drop null, price inf", set_(cell + ("price_drop_pct",), None, SIM_NO_PRICE_TEXT.format("inf")),
             "price_drop_pct is null and no O-rule covers it"),
            ("drop null, price not a number", set_(cell + ("price_drop_pct",), None, SIM_NO_PRICE_TEXT.format("x")),
             "price_drop_pct is null and no O-rule covers it"),
            ("drop null, no reason", set_(cell + ("price_drop_pct",), None), "no O-rule covers it (no reason)"),
            ("yield null, another reason", set_(cell + ("alpha_yield_pct",), None, "a reason no O-rule names"),
             "alpha_yield_pct is null and no O-rule covers it (a reason no O-rule names)"),
            ("w4 est tampered", set_(("sn5", "sim", "miners_hold", "w4", "net_yield_pct"), 1.25),
             "is not dtaostats.json's net_yield_pct 1.25"),
            ("one scenario only has no result",
             set_(("sn5", "sim", "miners_hold"), {h: {"alpha_yield_pct": None, "price_drop_pct": None,
                                                      "reason": "the simulation from block 9631888 has no "
                                                                "result for this subnet"}
                                                  for h in ("d1", "w1", "w4")}),
             "sn5.s0.d1: price_drop_pct is null and no O-rule covers it"),
            ("a forecast group gone", lambda doc: doc["sn5"].pop("sim"), "sn5 carries no forecast group"),
        ]
        base = v2_unit_doc(self)
        for name, change, text in cases:
            with self.subTest(name):
                doc = json.loads(json.dumps(base))
                change(doc)
                with self.assertRaises(v2.Refused) as cm:
                    v2.build(doc)
                self.assertIn(text, cm.exception.reason)
                self.assertFalse(cm.exception.quiet)
                out_dir = v2_out_dir(self)
                log, capture = v2_logger(self)
                self.assertFalse(v2.write(out_dir, doc, log))
                self.assertFalse(os.path.exists(os.path.join(out_dir, "dtaostats-v2.json")))
                self.assertEqual(len(capture.lines("WARN", "dtaostats-v2.json not written")), 1)

    def test_observed_yields_null_by_a_failure_refuse_the_file(self):
        # a whole-input failure (no terms file) refuses the block, with or without fill's causes
        causes = {}
        doc = v2_unit_doc(self, terms_file=False, causes=causes)
        self.assertEqual({c for per in causes.values() for c in per.values()}, {terms.CAUSE_OTHER})
        for given in (None, causes):
            with self.subTest(causes=given is not None):
                with self.assertRaises(v2.Refused) as cm:
                    v2.build(doc, given)
                self.assertIn("the row's observed yield is null and no O-rule covers it", cm.exception.reason)
                self.assertFalse(cm.exception.quiet)
        self.assertIn(f"(terms.fill's cause: {terms.CAUSE_OTHER})", cm.exception.reason)

    def test_open_a_a_subnet_with_no_price_at_a_horizon_is_omitted_dissolving_or_vanished(self):
        # a drop null with a start price above 0 (no price at that horizon) or NaN: the row is
        # left out and named, the file is still written, no guessed value
        rows = {12: ("0.5", (201600,)), 13: ("NaN", V2_HORIZONS)}
        doc = v2_unit_doc(self, price_rows=rows)
        out = v2.build(doc)
        self.assertEqual(out["omitted"], {"sn12": "dissolving", "sn13": "vanished"})
        assert_v2_keys(self, out)
        assert_v2_no_null(self, out)
        counts = assert_v2_equals_v1(self, doc, out)
        self.assertEqual(counts["omitted"], out["omitted"])
        out_dir = v2_out_dir(self)
        log, capture = v2_logger(self)
        self.assertTrue(v2.write(out_dir, doc, log))
        with open(os.path.join(out_dir, "dtaostats-v2.json")) as f:
            written = json.load(f)
        self.assertEqual((sorted(written["omitted"]), "sn12" in written["subnets"]), (["sn12", "sn13"], False))
        self.assertEqual(capture.records, [])

    def test_open_b_a_subnet_with_no_terms_row_is_omitted_by_fills_cause_and_a_read_back_refuses(self):
        # one subnet with no row in the step's terms file = omitted, "no_terms_row", by
        # terms.fill's cause for that row (the loop's); a document read back carries no cause: refused
        causes = {}
        doc = v2_unit_doc(self, missing_terms_rows=(20,), causes=causes)
        self.assertEqual(causes[20]["yield_per_4week"], terms.CAUSE_NO_ROW)
        out = v2.build(doc, causes)
        self.assertEqual(out["omitted"], {"sn20": "no_terms_row"})
        assert_v2_equals_v1(self, doc, out)
        with self.assertRaises(v2.Refused) as cm:
            v2.build(doc)
        self.assertIn("sn20.s0.d1: the row's observed yield is null and no O-rule covers it", cm.exception.reason)

    def test_open_b_both_causes_in_one_block_omit_the_no_row_subnet_and_fill_the_s0_row(self):
        # the key's reason names its first cause only (sn20, no row), so the S0 row
        # sn33 is not in it; fill's per-row causes still tell them apart
        causes = {}
        doc = v2_unit_doc(self, missing_terms_rows=(20,), s0_rows=(33,), causes=causes)
        why = doc["meta"]["native_null_reasons"]["observed"]["yield_per_4week"]
        self.assertEqual(why, "the step's emission-terms file has no row for this subnet")
        self.assertEqual((causes[20]["yield_per_4week"], causes[33]["yield_per_4week"]),
                         (terms.CAUSE_NO_ROW, terms.CAUSE_S0))
        out = v2.build(doc, causes)
        self.assertEqual(out["omitted"], {"sn20": "no_terms_row"})
        self.assertEqual(out["subnets"]["sn33"]["flags"], ["no_stake_base"])
        assert_v2_no_null(self, out)
        assert_v2_equals_v1(self, doc, out)
        self.assertEqual(doc, v2_unit_doc(self, missing_terms_rows=(20,), s0_rows=(33,)))  # v1 does not move

    def test_a_carried_checkpoint_not_reached_yet_writes_no_v2_file_and_one_info_line(self):
        # a checkpoint before the first complete result is a run state
        doc = v2_unit_doc(self)
        doc["sn5"]["sim"]["miners_sell"]["w4"].update(alpha_yield_pct=None, price_drop_pct=None,
                                                      reason=simrunner.NOT_REACHED)
        with self.assertRaises(v2.Refused) as cm:
            v2.build(doc)
        self.assertEqual((cm.exception.reason, cm.exception.quiet), (v2.NOT_REACHED, True))
        out_dir = v2_out_dir(self)
        log, capture = v2_logger(self)
        for _ in range(3):
            self.assertFalse(v2.write(out_dir, doc, log))
        self.assertFalse(os.path.exists(os.path.join(out_dir, "dtaostats-v2.json")))
        self.assertEqual(len(capture.lines("INFO", v2.NOT_REACHED)), 1)
        self.assertEqual(capture.lines("WARN"), [])

    def test_the_g2_line_counts_the_numbers_the_o_rule_rows_and_the_omitted(self):
        doc = v2_unit_doc(self, price0_rows=(12,), s0_rows=(33,), no_result=(44,), price_rows={13: ("0.5", (7200,))})
        out = v2.build(doc)
        counts = assert_v2_equals_v1(self, doc, out)
        self.assertEqual(out["omitted"], {"sn13": "dissolving"})
        om = len(out["omitted"])
        in_v1 = v1_rows(doc)
        rows = [r for k, r in out["subnets"].items() if int(k[2:]) in in_v1]
        started_not = [int(k[2:]) for k in out["subnets"] if int(k[2:]) not in in_v1]
        numbers = sum(1 for r in rows for p, v in v2_walk(r)
                      if isinstance(v, (int, float)) and not isinstance(v, bool) and p != ("netuid",))
        flagged = [r["flags"] for r in rows if r["flags"]]
        self.assertEqual(g2_line(counts), (
            f"V2 G2 MET: {numbers} of {numbers} numbers = their v1 cell; O-rule filled {len(flagged)} (no_price "
            f"{sum('no_price' in f for f in flagged)}, no_stake_base {sum('no_stake_base' in f for f in flagged)}, "
            f"not_emitting {sum('not_emitting' in f for f in flagged)}); not started {len(started_not)} (O8 rows of "
            f"zeros, no v1 row); omitted {om} (dissolving {om})"))
        self.assertEqual(started_not, doc["meta"]["not_started"])
        self.assertEqual([f for f in flagged if f == ["not_emitting"]], [["not_emitting"]])  # sn44, a v1 row

    def test_a_refusal_keeps_the_previous_v2_file_and_the_v1_file_logs_once_and_never_raises(self):
        out_dir = v2_out_dir(self)
        log, capture = v2_logger(self)
        good = v2_unit_doc(self)
        v1 = document.render(good)
        document.write_block(out_dir, good["block"], v1)
        self.assertTrue(v2.write(out_dir, good, log))
        path = os.path.join(out_dir, "dtaostats-v2.json")
        written = read_bytes(path)
        self.assertEqual(written, v2.render(v2.build(good)))
        bad = json.loads(v1)
        bad["sn5"]["price"] = float("inf")
        for _ in range(2):
            self.assertFalse(v2.write(out_dir, bad, log))
        self.assertFalse(v2.write(out_dir, {"meta": 5}, log))  # a broken document: no exception either
        self.assertFalse(v2.write(os.path.join(out_dir, "absent"), good, log))  # a failed write: the same
        self.assertEqual(read_bytes(path), written)
        self.assertEqual(read_bytes(os.path.join(out_dir, "dtaostats.json")), v1)
        self.assertEqual([n for n in os.listdir(out_dir) if n.startswith(".tmp-")], [])
        warns = capture.lines("WARN", "dtaostats-v2.json not written, the previous one is kept")
        self.assertEqual(len(warns), 3)  # one per reason: the repeat of the first is a DEBUG line
        self.assertIn("sn5.price is not a finite number (inf)", warns[0])
        self.assertEqual(len(capture.lines("DEBUG", "sn5.price is not a finite number")), 1)
        self.assertTrue(v2.write(out_dir, good, log))
        self.assertEqual(capture.lines("INFO"), [f"block {good['block']}: dtaostats-v2.json written again"])

    def test_no_forecast_carried_writes_no_v2_file_and_logs_one_info_line(self):
        doc = v2_unit_doc(self, forecast=False)
        self.assertIsNone(doc["meta"]["forecast"])
        with self.assertRaises(v2.Refused) as cm:
            v2.build(doc)
        self.assertEqual((cm.exception.reason, cm.exception.quiet), (v2.NO_FORECAST, True))
        out_dir = v2_out_dir(self)
        log, capture = v2_logger(self)
        for _ in range(3):
            self.assertFalse(v2.write(out_dir, doc, log))
        self.assertFalse(os.path.exists(os.path.join(out_dir, "dtaostats-v2.json")))
        self.assertEqual(len(capture.lines("INFO", v2.NO_FORECAST)), 1)
        self.assertEqual(capture.lines("WARN"), [])

    def test_horizons_other_than_the_three_write_no_v2_file(self):
        doc = v2_unit_doc(self, horizons=(7200, 201600))
        with self.assertRaises(v2.Refused) as cm:
            v2.build(doc)
        self.assertTrue(cm.exception.quiet)
        self.assertIn("HORIZONS is [7200, 201600]", cm.exception.reason)

    def test_the_null_texts_v2_reads_are_their_writers_texts(self):
        with open(os.path.join(REPO, "src", "sim.rs")) as f:
            sim_rs = f.read()
        self.assertIn('"' + v2.SIM_NO_S0 + " (SubnetAlphaOut {alpha_out} rao, subtracted {subtracted} rao)\"", sim_rs)
        self.assertIn('"price_drop_pct: no positive pool price at the start block (price {pb})"', sim_rs)
        groups, _ = document.sim_groups({"sim_block": 77, "subnets": {"1": {"root": {}}}}, [2], (7200,), 78)
        self.assertEqual(groups[2]["miners_hold"]["d1"]["reason"], v2.NO_RESULT.format(block=77))


def v2_output(test):
    """(dtaostats.json, dtaostats-v2.json) of one block of the golden-2 fixture with the real forecast carried
    (the three horizons, FORECAST_STEP 7200), made once."""
    if "v1" not in _V2_OUTPUT:
        h = Harness(test, fake_node.chain_from_seed(served_seed(), 1), env={"SIM_CMD": "", "FORECAST_STEP": "7200"})
        h.start()
        h.at(0)
        test.assertEqual(h.capture.lines("WARN", "dtaostats-v2.json"), [])
        _V2_OUTPUT.update(v1=h.latest(), raw=read_bytes(os.path.join(h.out, "dtaostats-v2.json")))
        _V2_OUTPUT["v2"] = json.loads(_V2_OUTPUT["raw"])
    return _V2_OUTPUT["v1"], _V2_OUTPUT["v2"]


@needs_bin
class V2(unittest.TestCase):
    """dtaostats-v2.json from a real loop run: the binary's step and its forecast on the golden-2 fixture."""

    def test_v2_keys_match_and_the_subnets_ascend(self):
        v1, out = v2_output(self)
        self.assertEqual(v1["meta"]["horizons"], list(V2_HORIZONS))
        assert_v2_keys(self, out)

    def test_v2_has_no_null_and_every_number_is_finite(self):
        assert_v2_no_null(self, v2_output(self)[1])

    def test_g2_every_v2_number_equals_its_v1_cell_from_the_same_run(self):
        # ONE line "V2 G2 MET: ..." when it holds; "V2 G2 NOT MET: ..." and a
        # FAIL when not (the suites receipt gates on the MET line)
        v1, out = v2_output(self)
        try:
            self.assertEqual(v1["meta"]["forecast"]["scenarios"], ["miners_hold", "miners_sell"])
            counts = assert_v2_equals_v1(self, v1, out)
            self.assertEqual(_V2_OUTPUT["raw"], v2.render(v2.build(v1)))  # the file = the build of v1 read back
        except AssertionError as e:
            print("V2 G2 NOT MET: " + " ".join(str(e).split())[:300], flush=True)
            raise
        print(g2_line(counts), flush=True)

    def test_jq_sn58_est_yield_w4_pct_is_a_finite_number(self):
        v2_output(self)
        value = json.loads(_V2_OUTPUT["raw"])["subnets"]["sn58"]["est_yield_w4_pct"]
        self.assertIsInstance(value, float)
        self.assertTrue(math.isfinite(value))

    def test_with_no_forecast_the_loop_writes_no_v2_file_and_one_info_line(self):
        h = Harness(self, fake_node.chain_from_seed(served_seed(), 2)).start()  # SIM_CMD off
        h.at(0)
        h.at(1)
        self.assertEqual(h.latest()["block"], GOLDEN["golden2"] + 1)
        self.assertFalse(os.path.exists(os.path.join(h.out, "dtaostats-v2.json")))
        self.assertEqual(len(h.capture.lines("INFO", "dtaostats-v2.json not written")), 1)
        self.assertEqual(h.capture.lines("WARN"), [])

    def test_a_refused_or_failed_v2_build_keeps_the_previous_v2_file_and_the_loop_and_v1_go_on(self):
        good = {"schema": "dtaostats-v2", "block": 1, "hash": "0x00", "time": 1.5, "spec_version": 1, "run_id": "x",
                "subnets": {}}
        h = Harness(self, fake_node.chain_from_seed(served_seed(), 3)).start()
        path = os.path.join(h.out, "dtaostats-v2.json")
        with mock.patch.object(v2, "build", side_effect=[good, v2.Refused("a test refusal"), RuntimeError("boom")]):
            h.at(0)
            self.assertEqual(read_bytes(path), v2.render(good))
            for i in (1, 2):
                h.at(i)
                self.assertEqual(h.latest()["block"], GOLDEN["golden2"] + i)
                self.assertEqual(read_bytes(path), v2.render(good))
        warns = h.capture.lines("WARN")
        self.assertEqual(len(warns), 2)
        self.assertIn("a test refusal", warns[0])
        self.assertIn("RuntimeError: boom", warns[1])
        self.assertEqual(len(h.block_files()), 3)


if __name__ == "__main__":
    unittest.main()
