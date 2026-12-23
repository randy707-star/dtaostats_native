"""Tests of the block loop (tools/loop), offline. A fake node answers in the same process, or on
127.0.0.1 inside the test's own network namespace; no test reaches any other address.

Run: unshare -rn python3 -I -B -m unittest discover -s tests -p test_loop.py
LOOP_TEST_REAL_BIN names the replay binary (tests/run.sh passes the binary it is given); the tests that
run it are skipped without it. tests/loop_bin.sh stands in for it, so that "version" answers spec 497,
the spec the fixtures were recorded at.
"""
import contextlib
import csv
import dataclasses
import fcntl
import hashlib
import http.server
import io
import json
import logging
import os
import re
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

TESTS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(TESTS)
LOOP_DIR = os.path.join(REPO, "tools", "loop")
for _p in (LOOP_DIR, os.path.join(REPO, "tools", "verify")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import compare  # noqa: E402
import config  # noqa: E402
import document  # noqa: E402
import engines  # noqa: E402
import fake_node  # noqa: E402
import forecast  # noqa: E402
import gamma  # noqa: E402
import health  # noqa: E402
import legacy  # noqa: E402
import loop  # noqa: E402
import schema_check  # noqa: E402
import seeder  # noqa: E402
import simrunner  # noqa: E402
import terms  # noqa: E402
import verify  # noqa: E402

FIX = os.path.join(TESTS, "fixtures")
SCHEMA_PATH = os.path.join(REPO, "schema", "dtaostats-native.schema.json")
with open(SCHEMA_PATH) as _f:
    SCHEMA = json.load(_f)
WRAPPER = os.path.join(TESTS, "loop_bin.sh")
FAKE_SIM = os.path.join(TESTS, "fake_sim.py")
REAL_BIN = os.environ.get("LOOP_TEST_REAL_BIN")
needs_bin = unittest.skipUnless(REAL_BIN and os.access(REAL_BIN, os.X_OK), "LOOP_TEST_REAL_BIN names no binary")
GOLDEN = {"golden1": 9632036, "golden2": 9631888}
# The blocks of tests/golden.sh, recorded at spec 601 and at spec 602: the real binary is checked against the chain
# on these. (golden1 and golden2 were recorded at spec 497: the chain's rules changed since, so they are input only.)
GOLDEN601 = {"golden601a": 9778360, "golden601b": 9778362, "golden601c": 9778319}
GOLDEN602 = {"golden602a": 9781144, "golden602b": 9781200, "golden602c": 9781199}
RECORDED = {**GOLDEN601, **GOLDEN602}
DRAINED = {"golden601a": [66], "golden601b": [36, 64], "golden601c": [107],  # epochs in block B+1
           "golden602a": [], "golden602b": [99, 106], "golden602c": [107]}
BLOCK_OF = {**GOLDEN, **RECORDED}
# sha256 of the main network's public domain: the test pins config.PUBLIC_DOMAIN without naming it in
# this file.
PUBLIC_DOMAIN_SHA256 = "c89ea5765f1f372bdae0358d63dfdb2430932c4a2c3953cd7929174e44f6ef7b"
SIM_CMD = f"{sys.executable} -I -B {FAKE_SIM}"


def read_json(path):
    with open(path) as f:
        return json.load(f)


def golden_seed(name):
    return read_json(os.path.join(FIX, name, f"seed-{BLOCK_OF[name]}.json"))


def golden_child(name):
    return read_json(os.path.join(FIX, name, f"child-{BLOCK_OF[name] + 1}.json"))


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        level = "WARN" if record.levelno == logging.WARNING else record.levelname  # the name the loop prints
        self.records.append((level, record.getMessage()))

    def lines(self, level, text=""):
        return [m for lv, m in self.records if lv == level and text in m]


KEY_RULE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")  # the owner's rule: no key starts with a digit or holds a %


def every(x, where=""):
    """(path, key or None, value) of every value of a JSON document."""
    for k, v in x.items() if isinstance(x, dict) else enumerate(x) if isinstance(x, list) else ():
        yield f"{where}.{k}", k if isinstance(x, dict) else None, v
        yield from every(v, f"{where}.{k}")


def check_file(test, path):
    """The schema, and the rules a schema cannot state, on one written file."""
    with open(path, "rb") as f:
        data = f.read()
    doc = json.loads(data)
    test.assertEqual(schema_check.errors(SCHEMA, doc), [], path)
    test.assertEqual([p for p, _, v in every(doc) if v is None], [], "a null in the file")
    test.assertEqual([p for p, k, _ in every(doc) if k is not None and not KEY_RULE.fullmatch(k)], [])
    meta = doc["meta"]
    rows = {k: v for k, v in doc.items() if k.startswith("sn")}
    reasons = meta["native_null_reasons"]
    for k in document.META_ORDER:
        test.assertTrue(k in meta or k in reasons["meta"], f"meta.{k} is left out without a reason")
    test.assertEqual([k for k in reasons["meta"] if k in meta], [])
    for row in rows.values():
        today = tuple(k for k in legacy.LEGACY_KEYS if k in row)
        test.assertEqual(tuple(row)[:len(today)], today)
        for k in set(legacy.LEGACY_KEYS) - set(today):
            test.assertIn(k, meta["model_pending"], f"{k} is left out without a reason")
        observed = tuple(k for k in legacy.OBSERVED_KEYS if k in row["observed"])
        test.assertEqual(tuple(row["observed"]), observed)
        gates = [k for k in legacy.GATE_KEYS if k not in observed]
        test.assertIn(len(gates), (0, len(legacy.GATE_KEYS)))  # both gate keys, or neither
        for k in set(legacy.OBSERVED_KEYS) - set(observed) - set(gates):
            test.assertIn(k, reasons["observed"], f"observed.{k} is left out without a reason")
        test.assertEqual(list(row)[len(today)], "observed")
        if "drain_note" in row:
            test.assertEqual((list(row)[len(today) + 1], row["drain_note"]), ("drain_note", document.DRAIN_NOTE))
    test.assertEqual(list(meta["choices"]), list(config.CHOICES))
    test.assertIn("sell_scenario", meta["model_pending"])
    with_sim = [k for k, row in rows.items() if "sim" in row]
    test.assertIn(len(with_sim), (0, len(rows)), "some rows carry a sim group and some do not")
    if with_sim and rows:
        test.assertNotIn("sim", meta["model_pending"])
        test.assertEqual(meta["sim_age_blocks"], meta["block"] - meta["sim_block"])
        for row in rows.values():
            for by_h in row["sim"].values():
                test.assertEqual(list(by_h), [document.horizon_key(h) for h in meta["horizons"]])
    elif rows:
        test.assertIn("sim", meta["model_pending"])
    return doc, data


class Harness:
    """A loop on a fake node in the same process, with a sleep that only records its waits."""

    def __init__(self, test, blocks, env=None, fail=None, out=None, transport=None, fallback=None, clock=None):
        self.test = test
        self.dir = tempfile.mkdtemp(prefix="loop-test-")
        test.addCleanup(shutil.rmtree, self.dir, True)
        self.out = out or os.path.join(self.dir, "out")
        self.node = fake_node.FakeNode(blocks, fail=fail)
        self.calls_log = os.path.join(self.dir, "bin-calls.txt")
        old = os.environ.get("LOOP_TEST_CALLS")
        os.environ["LOOP_TEST_CALLS"] = self.calls_log
        test.addCleanup(lambda: os.environ.pop("LOOP_TEST_CALLS") if old is None
                        else os.environ.__setitem__("LOOP_TEST_CALLS", old))
        base = {"OUT_DIR": self.out, "BIN": WRAPPER, "SIM_CMD": "off", "POLL_SECONDS": "3", "LOG_LEVEL": "DEBUG"}
        self.cfg = config.load({**base, **(env or {})})
        self.waits = []
        kw = {} if clock is None else {"clock": clock}
        self.loop = loop.Loop(self.cfg, transport=transport or fake_node.InProcessTransport(self.node),
                              sleep=self.waits.append if clock is None else clock.sleep, fallback=fallback, **kw)
        self.capture = Capture()
        loop.log.handlers = [self.capture]
        loop.log.setLevel(logging.DEBUG)
        loop.log.propagate = False
        test.addCleanup(lambda: self.loop.sims and self.loop.sims.stop())

    def start(self):
        self.loop.start()
        return self

    def at(self, i):
        """Move the head to block index i and run one poll; check any file written."""
        self.node.head = i
        path, wait = self.loop.iterate()
        if path:
            doc, data = check_file(self.test, path)
            with open(os.path.join(self.out, "dtaostats.json"), "rb") as f:
                self.test.assertEqual(f.read(), data, "the latest file and the block file differ")
        return path

    def bin_calls(self):
        try:
            with open(self.calls_log) as f:
                return [ln.split()[0] for ln in f if ln.strip()]
        except FileNotFoundError:
            return []

    def latest(self):
        return read_json(os.path.join(self.out, "dtaostats.json"))

    def block_files(self):
        return sorted(os.listdir(os.path.join(self.out, "blocks")))


def local_url(port):
    """The node on loopback at a port, as config.py writes it (built from parts: no address in this file)."""
    return "http" + ":" + "//" + f"{config.LOOPBACK}:{port}"


def https_url(host):
    return urllib.parse.urlunsplit(("https", f"{host}:443", "", "", ""))


class AnsweringTransport:
    """Answers every post without any connection: a head hash for each request. Records the bodies."""

    def __init__(self):
        self.bodies = []

    def post(self, body):
        self.bodies.append(body)
        msg = json.loads(body)
        reqs = msg if isinstance(msg, list) else [msg]
        answers = [{"jsonrpc": "2.0", "id": r["id"], "result": "0x" + "11" * 32} for r in reqs]
        return 200, json.dumps(answers if isinstance(msg, list) else answers[0]).encode()


class Settings(unittest.TestCase):
    def test_the_default_node_is_port_9944_on_the_docker_host(self):
        u = urllib.parse.urlsplit(config.DEFAULT_NODE_URL)
        self.assertEqual((u.scheme, u.hostname, u.port), ("ws", "host.docker.internal", 9944))
        u = urllib.parse.urlsplit(config.load({}).node_url)  # ws is read as http on the same port
        self.assertEqual((u.scheme, u.hostname, u.port), ("http", "host.docker.internal", 9944))

    def test_every_setting_has_a_default_and_an_override_of_the_same_name(self):
        changes = {"NODE_URL": local_url(9955), "REQUEST_SPACING": "0.5", "RETENTION_BLOCKS": "5", "HORIZONS": "10,20",
                   "OUT_DIR": "/elsewhere", "BIN": "/other/bin", "SIM_CMD": "sim --x", "POLL_SECONDS": "1.5",
                   "MAX_CALLS_PER_BLOCK": "7", "BATCH_REQUESTS": "4", "LOG_LEVEL": "debug", "MAX_BLOCKS": "3",
                   "MAX_CALLS": "9", "CATCHUP_MAX_BLOCKS": "5", "SIM_MAX_SECONDS": "60", "FORECAST_STEP": "720",
                   "FORECAST_PARALLEL": "off", "ROOT_SELL_RULE": "all"}
        self.assertEqual(set(changes), set(config.DEFAULTS))
        default = config.load({})
        self.assertEqual((default.request_spacing, default.retention_blocks, default.horizons, default.out_dir,
                          default.sim_cmd, default.max_blocks, default.max_calls, default.log_level),
                         (0.0, 7200, (7200, 50400, 201600), "/data",
                          (sys.executable or "python3", "-I", config.FORECAST_PY, "--parallel", "auto", "--root-sell",
                           "chain-flag", default.bin, "60:7200,240:86400,1800"), 0, 0, "INFO"))
        self.assertEqual((default.forecast, default.forecast_step, default.forecast_parallel, default.root_sell_rule),
                         (True, "60:7200,240:86400,1800", "auto", "chain-flag"))
        self.assertEqual(config.load({"SIM_CMD": "sim --x"}).forecast, False)
        self.assertEqual((default.catchup_max_blocks, default.sim_max_seconds), (100, 21600))
        fields = {"NODE_URL": "node_url", "REQUEST_SPACING": "request_spacing", "RETENTION_BLOCKS": "retention_blocks",
                  "HORIZONS": "horizons", "OUT_DIR": "out_dir", "BIN": "bin", "SIM_CMD": "sim_cmd",
                  "POLL_SECONDS": "poll_seconds", "MAX_CALLS_PER_BLOCK": "max_calls_per_block",
                  "BATCH_REQUESTS": "batch_requests", "LOG_LEVEL": "log_level", "MAX_BLOCKS": "max_blocks",
                  "MAX_CALLS": "max_calls", "CATCHUP_MAX_BLOCKS": "catchup_max_blocks",
                  "SIM_MAX_SECONDS": "sim_max_seconds", "FORECAST_STEP": "forecast_step",
                  "FORECAST_PARALLEL": "forecast_parallel", "ROOT_SELL_RULE": "root_sell_rule"}
        for name, value in changes.items():
            with self.subTest(name=name):
                self.assertNotEqual(getattr(config.load({name: value}), fields[name]), getattr(default, fields[name]))
        self.assertEqual(config.load({"SIM_CMD": "off"}).sim_cmd, ())

    def test_bad_settings_are_refused(self):
        for name, value in (("HORIZONS", "7200,7200"), ("HORIZONS", "50400,7200"), ("HORIZONS", "x"),
                            ("RETENTION_BLOCKS", "0"), ("REQUEST_SPACING", "-1"), ("POLL_SECONDS", "0"),
                            ("NODE_URL", "no scheme"), ("LOG_LEVEL", "loud"), ("MAX_CALLS", "-2"),
                            ("CATCHUP_MAX_BLOCKS", "-1"), ("CATCHUP_MAX_BLOCKS", "x"), ("SIM_MAX_SECONDS", "0"),
                            ("FORECAST_STEP", "0"), ("FORECAST_STEP", "x"), ("FORECAST_STEP", "20:7200"),
                            ("FORECAST_STEP", "20:7200,60:7200,360"), ("FORECAST_STEP", "20,60,360"),
                            ("FORECAST_STEP", "0:7200,360"), ("FORECAST_STEP", "-20:7200,360"), ("NODE_URL", "[::1"),
                            ("FORECAST_PARALLEL", "yes"), ("FORECAST_PARALLEL", "AUTO"), ("FORECAST_PARALLEL", "2"),
                            ("ROOT_SELL_RULE", "none"), ("ROOT_SELL_RULE", "ALL"), ("ROOT_SELL_RULE", "chain_flag")):
            with self.subTest(name=name, value=value), self.assertRaises(config.ConfigError):
                config.load({name: value})
        with self.assertRaises(config.ConfigError) as refused:  # a URL that does not parse is not echoed
            config.load({"NODE_URL": "user:secret@[::1"})  # host:port form: http with this netloc
        self.assertNotIn("secret", str(refused.exception))

    def test_the_node_address_forms(self):
        # host:port with no scheme is http; a ws or wss address is http or https on the same port (a node
        # answers both on one port); the listen-all hosts 0 and 0.0.0.0 mean this machine's loopback.
        # The URLs are built from parts (config.LOOPBACK), so this file holds no node address.
        loopback = config.LOOPBACK
        sep = ":" + "//"
        want = local_url(9955)
        for given in ("0:9955", "0.0.0.0:9955", f"{loopback}:9955", f"  {loopback}:9955  ", want,
                      "ws" + sep + f"{loopback}:9955", "ws" + sep + "0:9955", "WS" + sep + f"{loopback}:9955"):
            with self.subTest(given=given):
                self.assertEqual(config.load({"NODE_URL": given}).node_url, want)
        for given, url in (("wss" + sep + "node.example:443/rpc", "https" + sep + "node.example:443/rpc"),
                           ("node.example:9944", "http" + sep + "node.example:9944"),
                           ("http" + sep + "u:p@0:9955", "http" + sep + f"u:p@{loopback}:9955"),
                           ("https" + sep + "[::1]:9944", "https" + sep + "[::1]:9944")):
            with self.subTest(given=given):
                self.assertEqual(config.load({"NODE_URL": given}).node_url, url)
        self.assertEqual(config.load({"NODE_URL": "0:9944"}).node_url, local_url(9944))
        for bad, words in (("node.example", "no scheme and no port"), ("0:99999", "not a number"),
                           ("ws" + sep + "h:x", "not a number"), ("ftp" + sep + "h:1", "is not a node address"),
                           ("http" + sep + ":9944", "is not a node address"), ("a b:1", "is not a node address")):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, words):
                config.load({"NODE_URL": bad})
        with self.assertRaises(config.ConfigError) as caught:  # the password is never shown
            config.load({"NODE_URL": "http" + sep + "u:secret@h:x"})
        self.assertNotIn("secret", str(caught.exception))

    def test_an_empty_value_counts_as_unset(self):
        # docker compose passes a name set to nothing in the shell or an .env file (NAME=) as "".
        # The modelling choices too: a blank ALPHA_OUT= takes its default, as a blank setting does.
        default = config.load({})
        names = list(config.DEFAULTS) + list(config.CHOICES)
        self.assertEqual(len(names), 24)
        for name in names:
            for empty in ("", "  ", "\t"):
                with self.subTest(name=name, value=empty):
                    self.assertEqual(config.load({name: empty}), default)
        every_empty = {name: "" for name in names}
        self.assertEqual(config.load(every_empty), default)
        self.assertEqual(config.load(every_empty).chosen, legacy.DEFAULT_CHOICES)
        self.assertEqual(loop.settings([], every_empty), default)
        self.assertEqual(loop.settings(["--max-blocks", "3"], every_empty).max_blocks, 3)
        self.assertEqual(loop.settings(["--alpha-held", "unburned"], every_empty).chosen["ALPHA_HELD"], "unburned")
        self.assertEqual(config.load({**every_empty, **dict.fromkeys(config.REMOVED_SELL, " ")}), default)

    def test_the_default_forecast_step_is_finer_near_the_start(self):
        # 60 blocks for the first day, 240 up to day 12, then 1,800: in DEFAULTS, in the Config field
        # and in the forecast command config.load builds with nothing set.
        plan = "60:7200,240:86400,1800"
        self.assertEqual(config.DEFAULTS["FORECAST_STEP"], plan)
        self.assertEqual(config.Config.__dataclass_fields__["forecast_step"].default, plan)
        cfg = config.load({})
        self.assertEqual((cfg.forecast_step, cfg.sim_cmd[-1]), (plan, plan))
        self.assertEqual(config.load({"FORECAST_STEP": ""}).forecast_step, plan)
        # one number is one step for the whole run; a stray space or carriage return is not part of the value
        for given, used in (("20:7200,60:50400,360", "20:7200,60:50400,360"), ("1800", "1800"), ("1", "1"), (" 360\r", "360"), ("007:0720,360", "7:720,360")):
            cfg = config.load({"FORECAST_STEP": given})
            self.assertEqual((cfg.forecast_step, cfg.sim_cmd[-1]), (used, used))

    def test_forecast_parallel_is_auto_by_default_and_goes_to_the_forecast_as_parallel(self):
        # one setting, auto by default, on and off as overrides; the forecast
        # command carries it as forecast.py --parallel <value>; a SIM_CMD that is not the forecast does not.
        self.assertEqual(config.FORECAST_PARALLEL, forecast.PARALLEL)
        self.assertEqual(config.DEFAULTS["FORECAST_PARALLEL"], "auto")
        self.assertEqual(config.Config.__dataclass_fields__["forecast_parallel"].default, "auto")
        for value in config.FORECAST_PARALLEL:
            with self.subTest(value=value):
                cfg = config.load({"FORECAST_PARALLEL": value})
                self.assertEqual(cfg.forecast_parallel, value)
                self.assertEqual(cfg.sim_cmd[1:5], ("-I", config.FORECAST_PY, "--parallel", value))
        self.assertNotIn("--parallel", config.load({"SIM_CMD": "sim --x", "FORECAST_PARALLEL": "on"}).sim_cmd)
        refused = r"^FORECAST_PARALLEL must be one of auto, on, off, not 'yes'$"
        for env in ({"FORECAST_PARALLEL": "yes"}, {"FORECAST_PARALLEL": "yes", "SIM_CMD": "off"}):
            with self.subTest(env=env), self.assertRaisesRegex(config.ConfigError, refused):
                config.load(env)

    def test_forecast_parallel_ignores_the_spaces_and_cr_round_it(self):
        # an .env line written on Windows ends in CR; the value is stripped as SIM_CMD is, and a
        # refused value is shown as it was given.
        for raw, value in (("off\r", "off"), (" on ", "on"), ("auto\n", "auto")):
            with self.subTest(raw=raw):
                cfg = config.load({"FORECAST_PARALLEL": raw})
                self.assertEqual(cfg.forecast_parallel, value)
                self.assertEqual(cfg.sim_cmd[3:5], ("--parallel", value))
        refused = r"^FORECAST_PARALLEL must be one of auto, on, off, not 'of f\\r'$"
        with self.assertRaisesRegex(config.ConfigError, refused):
            config.load({"FORECAST_PARALLEL": "of f\r"})

    def test_root_sell_rule_goes_to_the_forecast_only_and_is_not_a_removed_selling_choice(self):
        # ROOT_SELL_RULE = chain-flag (the default) or all, as forecast.py --root-sell; never to a SIM_CMD
        # that is not the forecast (simrunner gives that one --scenario none, which takes no --root-sell)
        self.assertEqual(config.ROOT_SELL_RULE, forecast.ROOT_SELL)
        self.assertEqual(config.DEFAULTS["ROOT_SELL_RULE"], "chain-flag")
        self.assertEqual(config.Config.__dataclass_fields__["root_sell_rule"].default, "chain-flag")
        self.assertEqual(config.load({"ROOT_SELL_RULE": ""}).root_sell_rule, "chain-flag")
        self.assertNotIn("ROOT_SELL_RULE", config.REMOVED_SELL)
        for raw, value in (("all", "all"), ("chain-flag", "chain-flag"), (" chain-flag\r", "chain-flag")):
            with self.subTest(raw=raw):
                cfg = config.load({"ROOT_SELL_RULE": raw})
                self.assertEqual(cfg.root_sell_rule, value)
                self.assertEqual(cfg.sim_cmd[3:7], ("--parallel", "auto", "--root-sell", value))
        self.assertNotIn("--root-sell", config.load({"SIM_CMD": "sim --x", "ROOT_SELL_RULE": "chain-flag"}).sim_cmd)
        refused = r"^ROOT_SELL_RULE must be one of all, chain-flag, not 'none'$"
        for env in ({"ROOT_SELL_RULE": "none"}, {"ROOT_SELL_RULE": "none", "SIM_CMD": "off"}):
            with self.subTest(env=env), self.assertRaisesRegex(config.ConfigError, refused):
                config.load(env)
        # the removed ROOT_SELL still stops the start beside it, with its own line
        with self.assertRaisesRegex(config.ConfigError, "^ROOT_SELL was removed: "):
            config.load({"ROOT_SELL_RULE": "all", "ROOT_SELL": "all"})

    def test_a_bad_value_stops_the_loop_at_start_with_one_line(self):
        for name, value in (("NODE_URL", "no scheme"), ("REQUEST_SPACING", "-1"), ("RETENTION_BLOCKS", "0"),
                            ("HORIZONS", "x"), ("SIM_CMD", "'unclosed"), ("SIM_MAX_SECONDS", "0"),
                            ("POLL_SECONDS", "0"), ("MAX_CALLS_PER_BLOCK", "0"), ("CATCHUP_MAX_BLOCKS", "-1"),
                            ("BATCH_REQUESTS", "x"), ("LOG_LEVEL", "loud"), ("MAX_BLOCKS", "-1"), ("MAX_CALLS", "-2"),
                            ("FORECAST_PARALLEL", "both"), ("ROOT_SELL_RULE", "x")):
            with self.subTest(name=name, value=value):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                        mock.patch.object(loop, "setup_logging", side_effect=AssertionError("logging set up")), \
                        mock.patch.object(loop, "Loop", side_effect=AssertionError("the loop started")):
                    rc = loop.main([], {name: value})
                lines = out.getvalue().splitlines()
                self.assertEqual(rc, loop.EXIT_SETUP)
                self.assertEqual(len(lines), 1, lines)
                self.assertRegex(lines[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ERROR STOP BAD_SETTING: " + name + "\\b")

    def test_a_leftover_root_sell_or_miner_sell_stops_the_start_with_one_line_and_exit_2(self):
        # the selling choices are removed (one rule). Either one set in the environment stops the
        # start: exit 2 and one BAD_SETTING line that names it. Blank is unset: a normal start. (The flags: the
        # next test.)
        self.assertEqual(config.REMOVED_SELL, ("ROOT_SELL", "MINER_SELL"))
        self.assertEqual(config.removed_sell("ROOT_SELL"),
                         "ROOT_SELL was removed: the forecast sells by one rule (root alpha in both scenarios, the "
                         "miner's alpha in miners_sell; yield_4wpct is miners_sell's 4-week est_yield_pct); unset "
                         "ROOT_SELL")
        cases = [({name: value}, [], name) for name in config.REMOVED_SELL for value in ("all", "none", "x")]
        cases.append(({"ROOT_SELL": "all", "MINER_SELL": "all"}, [], "ROOT_SELL"))  # both: one line, the first
        for env, argv, name in cases:
            with self.subTest(env=env, argv=argv):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                        mock.patch.object(loop, "setup_logging", side_effect=AssertionError("logging set up")), \
                        mock.patch.object(loop, "Loop", side_effect=AssertionError("the loop started")):
                    rc = loop.main(argv, env)
                lines = out.getvalue().splitlines()
                self.assertEqual(rc, loop.EXIT_SETUP)
                self.assertEqual(len(lines), 1, lines)
                self.assertRegex(lines[0], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ERROR STOP BAD_SETTING: ")
                self.assertEqual(lines[0].split(" ERROR STOP BAD_SETTING: ", 1)[1], config.removed_sell(name))
        default = config.load({})
        for env in ({}, {"ROOT_SELL": "", "MINER_SELL": "  "}, {"MINER_SELL": "\t"}):  # neither set: a normal start
            with self.subTest(env=env):
                self.assertEqual(config.load(env), default)
                self.assertEqual(loop.settings([], env), default)
                started = AssertionError("the loop started")
                out = io.StringIO()
                with contextlib.redirect_stdout(out), mock.patch.object(loop, "setup_logging"), \
                        mock.patch.object(loop, "Loop", side_effect=started), self.assertRaises(AssertionError) as e:
                    loop.main([], env)
                self.assertIs(e.exception, started)
                self.assertEqual(out.getvalue(), "")

    def test_a_removed_selling_flag_is_argparses_unknown_option_exit_2_naming_it(self):
        # the command-line form of the test above: no code of ours for the removed flags; argparse refuses
        # them as unknown options: exit 2, its usage error names the flag, nothing logged, no loop.
        flags = ["--" + name.lower().replace("_", "-") for name in config.REMOVED_SELL]
        self.assertEqual(flags, ["--root-sell", "--miner-sell"])
        cases = [[flag, value] for flag in flags for value in ("all", "none")] + [[flags[0] + "=all"], [flags[1]]]
        cases.append(["--max-blocks", "3", flags[1], "all"])  # among known options: the same
        for argv in cases:
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                        mock.patch.object(loop, "setup_logging", side_effect=AssertionError("logging set up")), \
                        mock.patch.object(loop, "Loop", side_effect=AssertionError("the loop started")), \
                        self.assertRaises(SystemExit) as e:
                    loop.main(argv, {})
                self.assertEqual(e.exception.code, 2)
                self.assertEqual(out.getvalue(), "")
                named = [a for a in argv if a.startswith(tuple(flags))]
                self.assertEqual(len(named), 1)
                lines = err.getvalue().splitlines()
                self.assertTrue(lines[0].startswith("usage: "), lines)
                rest = " ".join(argv[argv.index(named[0]):])
                self.assertTrue(lines[-1].endswith(": error: unrecognized arguments: " + rest), lines[-1])
                self.assertNotIn("BAD_SETTING", err.getvalue())
        self.assertFalse(any(a.option_strings and a.option_strings[0] in flags
                             for a in self._parser_actions()))

    def _parser_actions(self):
        """The options settings() declares, read from its parser by a spy on parse_args."""
        import argparse
        seen = []
        real = argparse.ArgumentParser.parse_args

        def spy(parser, args=None, namespace=None):
            seen.extend(parser._actions)
            return real(parser, args, namespace)
        with mock.patch.object(argparse.ArgumentParser, "parse_args", spy):
            loop.settings([], {})
        self.assertTrue(seen)
        return seen

    def test_the_public_domain_and_floor_are_pinned(self):
        self.assertEqual(hashlib.sha256(config.PUBLIC_DOMAIN.encode()).hexdigest(), PUBLIC_DOMAIN_SHA256)
        self.assertEqual(config.PUBLIC_SPACING_FLOOR, 2.0)
        with open(os.path.join(LOOP_DIR, "config.py")) as f:  # one literal line, the only place
            self.assertEqual(sum(ln.startswith("PUBLIC_DOMAIN = ") for ln in f), 1)

    def test_a_look_alike_of_the_public_domain_uses_the_setting_as_given(self):
        for host in ("x" + config.PUBLIC_DOMAIN, config.PUBLIC_DOMAIN + ".example", "node.example"):
            cfg = config.load({"NODE_URL": https_url(host), "REQUEST_SPACING": "0"})
            self.assertEqual((cfg.request_spacing, cfg.warnings), (0.0, ()), host)

    def test_a_public_endpoint_gets_the_floor_with_one_warning(self):
        # the domain itself and hosts under it (example names, built here, never contacted)
        for host in (config.PUBLIC_DOMAIN, "node-1." + config.PUBLIC_DOMAIN, "a.b." + config.PUBLIC_DOMAIN):
            for given in ("0", "1.5"):
                cfg = config.load({"NODE_URL": https_url(host.upper() + "."), "REQUEST_SPACING": given})
                self.assertEqual(cfg.request_spacing, 2.0)
                self.assertEqual(len(cfg.warnings), 1)
            cfg = config.load({"NODE_URL": https_url(host), "REQUEST_SPACING": "5"})
            self.assertEqual((cfg.request_spacing, cfg.warnings), (5.0, ()))

    def test_local_and_private_hosts_use_the_setting_as_given(self):
        for host in ("127.0.0.1", "[::1]", "10.0.0.5", "192.168.1.20", "host.docker.internal", "subtensor",
                     "node.example", "archive.chain.example"):
            cfg = config.load({"NODE_URL": https_url(host), "REQUEST_SPACING": "0"})
            self.assertEqual((cfg.request_spacing, cfg.warnings), (0.0, ()), host)

    def test_the_floor_spaces_posts_on_a_fake_clock_with_no_connection(self):
        host = "node-1." + config.PUBLIC_DOMAIN
        cfg = config.load({"NODE_URL": https_url(host), "REQUEST_SPACING": "0", "OUT_DIR": "/nowhere"})
        now, waits = [100.0], []

        def sleep(s):
            waits.append(round(s, 6))
            now[0] += s

        transport = AnsweringTransport()
        lp = loop.Loop(cfg, transport=transport, clock=lambda: now[0], sleep=sleep)
        self.assertIs(lp.transport, transport)
        self.assertEqual(lp.rpc.spacing, 2.0)
        for _ in range(3):
            seeder.read_head(lp.rpc)
            now[0] += 0.5  # half a second of other work between posts
        self.assertEqual(len(transport.bodies), 3)
        self.assertEqual(waits, [1.5, 1.5])

    def test_a_stop_signal_does_not_cut_the_spacing_between_posts(self):
        # 12-22: a stopped loop finished its block with 12 posts in 7 s at a public node (floor 2 s).
        # The loop's own waits end at once after a stop signal; the wait between two posts must not.
        host = "node-1." + config.PUBLIC_DOMAIN
        cfg = config.load({"NODE_URL": https_url(host), "REQUEST_SPACING": "0", "OUT_DIR": "/nowhere"})
        lp = loop.Loop(cfg, transport=AnsweringTransport())  # no sleep injected: the defaults of a real run
        self.assertEqual(lp.sleep, lp.stopping.wait)  # the loop's waits: cut short by a stop
        self.assertIs(lp.rpc.sleep, time.sleep)  # the spacing: a plain sleep
        waits = []
        lp.rpc.sleep = lambda s: (waits.append(round(s, 3)), time.sleep(min(s, 0.01)))[0]
        lp.rpc.spacing = 0.2
        lp.request_stop()
        self.assertTrue(lp.stopping.is_set())
        t0 = time.monotonic()
        lp.sleep(5)  # a wait of the loop itself returns at once now
        self.assertLess(time.monotonic() - t0, 1.0)
        for _ in range(3):
            seeder.read_head(lp.rpc)
        self.assertEqual(len(lp.transport.bodies), 3)
        self.assertEqual(len(waits), 2)  # a wait before the second and the third post, also after the stop
        self.assertTrue(all(0.15 < w <= 0.2 for w in waits), waits)

    def test_the_loop_code_names_no_runtime_spec_number(self):
        for name in sorted(os.listdir(LOOP_DIR)):
            if name.endswith((".py", ".txt")):
                with open(os.path.join(LOOP_DIR, name)) as f:
                    self.assertNotIn("497", f.read(), name)


def sha12_of(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


def items(path):
    with open(path) as f:
        return [tuple((ln.split() + ["-", "-"])[:5]) for ln in f if ln.strip()]


class Seeder(unittest.TestCase):
    def test_the_decls_copies_keep_the_recorder_items(self):
        # decls-counters.txt is a byte copy; decls.txt has five comments rewritten in plain words and, after the
        # golden-2 fixture's items, items of its own: the dividend maps of 4b, the 36 items of subtensor 601, the 4 of the
        # open longs' interest, then the default fee.
        self.assertEqual(sha12_of(seeder.COUNTER_DECLS), "f2aef9779f5e")
        self.assertEqual(sha12_of(seeder.DECLS), "59c356c5541c")
        ours, fixture = items(seeder.DECLS), items(os.path.join(FIX, "golden2", "decls.txt"))
        self.assertEqual(len(ours), 156)
        self.assertEqual(ours[:len(fixture)], fixture)
        self.assertEqual(items(seeder.COUNTER_DECLS)[:20], items(os.path.join(FIX, "golden2", "decls-counters.txt")))

    def test_the_golden2_seed_is_rebuilt_from_the_fake_node(self):
        seed = golden_seed("golden2")
        node = fake_node.FakeNode([fake_node.block_from_seed(seed)])
        rpc = seeder.Rpc(fake_node.InProcessTransport(node), 0, 10, 32)
        head = seeder.read_head(rpc)
        decls = seeder.read_decls()
        info = seeder.read_info(rpc, head, decls)
        rebuilt = seeder.read_seed(rpc, info, decls, "fake")
        for key in ("block", "hash", "parent", "state_root", "spec_version", "netuids"):
            self.assertEqual(rebuilt[key], seed[key], key)
        missing = [k for k in seed["kv"] if k not in rebuilt["kv"]]
        differ = sum(1 for k, v in seed["kv"].items() if k in rebuilt["kv"] and rebuilt["kv"][k] != v)
        self.assertEqual((len(missing), differ), (0, 0))
        fixture_items = items(os.path.join(FIX, "golden2", "decls.txt"))
        extra_exact, _ = seeder.build_keys(decls[len(fixture_items):], seed["netuids"], [], seed["block"])
        extra = set(rebuilt["kv"]) - set(seed["kv"])
        self.assertEqual(extra, {"0x" + k.hex() for k in extra_exact})
        self.assertTrue(all(rebuilt["kv"][k] is None for k in extra))
        c = rpc.counters
        # the head read + 6 info reads + 4 first key pages (NetworksAdded and the 3 DMAP items; 4b: the two
        # dividend maps, empty here) + K2's one request for the 4 Lending items, then 27 storage reads (24
        # before the 36 items of subtensor 601; the 4 of the open longs' interest fit in)
        self.assertEqual((c.calls, c.requests), (3, 39))
        for post in node.posts[1:]:  # every read after the head read names the head hash
            for method, params in post:
                self.assertIn(head, params, method)

    def test_the_transport_opener_has_no_proxy_and_no_redirect_handler(self):
        opener = seeder.HttpTransport(config.DEFAULT_NODE_URL).opener
        self.assertEqual([type(h) for h in opener.handle_open["http"]], [urllib.request.HTTPHandler])
        self.assertEqual(set(opener.handle_error["http"]), {"default"})  # no handler for a 3xx code
        self.assertFalse(any(isinstance(h, (urllib.request.HTTPRedirectHandler, urllib.request.ProxyHandler))
                             for h in opener.handlers))


# The Lending pallet's three switches (SCALE bool) and its open positions (SCALE u32), as subtensor names them.
LENDING = ("IsShortingEnabled", "IsLongingEnabled", "IsBuyLongingEnabled", "TotalPositions")
LENDING_WARN = "LENDING_ACTIVE: {}: the forecast opens and closes no position (shorts, longs), the open longs pay their interest in it"
INFO_METHODS = ["chain_getHeader", "state_getRuntimeVersion", "state_getStorage", "state_getStorage", "state_call",
                "state_call"]  # the info post's fixed requests, before its key pages


def lending_key(item):
    return "0x" + seeder.prefix("Lending", item).hex()


def lending_chain(seed, values):
    """Consecutive blocks that hold the seed's storage; block i also holds the Lending values values[i]
    ({item: SCALE hex}); an item not named is absent, as on today's chain."""
    return [dict(b, store={**b["store"], **{lending_key(k): v for k, v in vals.items()}})
            for b, vals in zip(fake_node.chain_from_seed(seed, len(values)), values)]


class LastResult:
    """The fake node's answers, with the result of a post's last request replaced when that request is
    state_queryStorageAt (the info post's Lending read)."""

    def __init__(self, node, result):
        self.node, self.result = node, result

    def post(self, body):
        status, raw = self.node.handle(body)
        reqs, answers = json.loads(body), json.loads(raw)
        if isinstance(reqs, list) and reqs[-1]["method"] == "state_queryStorageAt":
            answers[-1]["result"] = self.result
        return status, json.dumps(answers).encode()


class LendingSwitches(unittest.TestCase):
    """K2 (b): the info post reads the Lending pallet's 3 switches and TotalPositions at every block; a key
    the node does not hold is off; when any is on the loop warns and sets meta.lending_active."""

    def info_post(self, blocks, hash_of=None):
        node = fake_node.FakeNode(blocks)
        rpc = seeder.Rpc(fake_node.InProcessTransport(node), 0, 10, 32)
        head = seeder.read_head(rpc)
        info = seeder.read_info(rpc, head, seeder.read_decls(), hash_of=hash_of)
        return head, info, node.posts[1]

    def test_the_info_post_holds_one_more_request_state_query_storage_at_with_the_4_keys(self):
        seed = golden_seed("golden2")
        decls = seeder.read_decls()
        pages = 1 + len(seeder.build_keys(decls, [], [])[1])  # NetworksAdded and the double maps
        keys = [lending_key(item) for item in LENDING]
        self.assertEqual(list(seeder.LENDING_KEYS), list(LENDING))
        self.assertEqual(list(seeder.LENDING_KEYS.values()), keys)
        head, info, post = self.info_post([fake_node.block_from_seed(seed)])
        self.assertEqual([m for m, _ in post], INFO_METHODS + ["state_getKeysPaged"] * pages + ["state_queryStorageAt"])
        self.assertEqual(post[-1][1], [keys, head])
        self.assertEqual(info["lending_raw"], dict.fromkeys(LENDING))  # today's chain holds none of the four
        self.assertEqual(seeder.lending_state(info["lending_raw"]), (False, ""))
        # with the hash of the next block asked: the same one more request, before that one
        chain = fake_node.chain_from_seed(seed, 2)
        head, info, post = self.info_post(chain, hash_of=seed["block"] + 1)
        self.assertEqual([m for m, _ in post], INFO_METHODS + ["state_getKeysPaged"] * pages
                         + ["state_queryStorageAt", "chain_getBlockHash"])
        self.assertEqual(post[-2][1], [keys, head])
        self.assertEqual(info["next_hash"], chain[1]["hash"])

    def test_the_info_post_gives_the_values_the_node_holds(self):
        values = {"IsShortingEnabled": "0x00", "IsLongingEnabled": "0x00", "IsBuyLongingEnabled": "0x00",
                  "TotalPositions": "0x03000000"}
        _, info, _ = self.info_post(lending_chain(golden_seed("golden2"), [values]))
        self.assertEqual(info["lending_raw"], values)
        self.assertEqual(seeder.lending_state(info["lending_raw"]), (True, "TotalPositions above 0"))

    def test_a_malformed_answer_to_the_lending_request_is_a_node_error(self):
        seed = golden_seed("golden2")
        keys = [lending_key(item) for item in LENDING]
        good = [{"block": seed["hash"], "changes": [[k, None] for k in keys]}]
        bad = {"not a list": "0x01", "no change set": [], "no changes key": [{"block": seed["hash"]}],
               "a key missing": [{"block": seed["hash"], "changes": [[k, None] for k in keys[1:]]}],
               "a value not hex": [{"block": seed["hash"], "changes": [[k, 1] for k in keys]}]}
        for name, result in [("good", good)] + list(bad.items()):
            with self.subTest(name):
                node = fake_node.FakeNode([fake_node.block_from_seed(seed)])
                rpc = seeder.Rpc(LastResult(node, result), 0, 10, 32)
                head = seeder.read_head(rpc)
                if name == "good":
                    self.assertEqual(seeder.read_info(rpc, head, seeder.read_decls())["lending_raw"],
                                     dict.fromkeys(LENDING))
                    continue
                with self.assertRaisesRegex(seeder.NodeError, "Lending"):
                    seeder.read_info(rpc, head, seeder.read_decls())

    def test_the_lending_state_of_each_value(self):
        off = dict.fromkeys(LENDING)
        zero = {"IsShortingEnabled": "0x00", "IsLongingEnabled": "0x00", "IsBuyLongingEnabled": "0x00",
                "TotalPositions": "0x00000000"}
        cases = [
            ("absent (today)", off, (False, "")),
            ("no read at all", None, (False, "")),
            ("all four zero", zero, (False, "")),
            ("one switch on", {**off, "IsLongingEnabled": "0x01"}, (True, "IsLongingEnabled")),
            ("positions open", {**zero, "TotalPositions": "0x03000000"}, (True, "TotalPositions above 0")),
            ("a switch 0x02", {**off, "IsShortingEnabled": "0x02"}, (True, "malformed IsShortingEnabled 0x02")),
            ("a switch of 2 bytes", {**zero, "IsBuyLongingEnabled": "0x0100"},
             (True, "malformed IsBuyLongingEnabled 0x0100")),
            ("positions of 1 byte", {**off, "TotalPositions": "0x03"}, (True, "malformed TotalPositions 0x03")),
            ("positions not hex", {**off, "TotalPositions": "0xzz000000"},
             (True, "malformed TotalPositions 0xzz000000")),
            ("all on", {"IsShortingEnabled": "0x01", "IsLongingEnabled": "0x01", "IsBuyLongingEnabled": "0x01",
                        "TotalPositions": "0x01000000"},
             (True, "IsShortingEnabled, IsLongingEnabled, IsBuyLongingEnabled, TotalPositions above 0")),
        ]
        for name, raw, expected in cases:
            with self.subTest(name):
                self.assertEqual(seeder.lending_state(raw), expected)

    def test_the_loop_warns_once_while_what_is_on_stays_the_same_and_flags_every_such_block(self):
        h = Harness(self, [fake_node.block_from_seed(golden_seed("golden2"))])  # not started: no binary needed
        off = dict.fromkeys(LENDING)
        on = {**off, "IsLongingEnabled": "0x01"}
        more = {**on, "TotalPositions": "0x03000000"}
        flags_of = []
        for block, raw in enumerate([off, on, on, more, more, off, off]):
            flags = []
            h.loop._check_lending({"block": block, "lending_raw": raw}, flags)
            flags_of.append(flags)
        self.assertEqual(h.capture.lines("WARN"), [LENDING_WARN.format("IsLongingEnabled"),
                                                   LENDING_WARN.format("IsLongingEnabled, TotalPositions above 0")])
        self.assertEqual(flags_of, [[], ["lending_active"], ["lending_active"], ["lending_active"], ["lending_active"],
                                    [], []])
        self.assertEqual(h.capture.lines("INFO", "off again"), [
            "block 5: the Lending switches and TotalPositions are off again (on before: IsLongingEnabled, "
            "TotalPositions above 0)"])
        self.assertIsNone(h.loop.lending)
        warns, flags = h.capture.lines("WARN"), []
        h.loop._check_lending({"block": 7}, flags)  # an info without the Lending read is off
        self.assertEqual((h.capture.lines("WARN"), flags, h.loop.lending), (warns, [], None))

    def test_meta_lending_active_is_true_when_on_and_absent_when_off(self):
        kw = dict(info={"block": 1, "hash": "0x" + "00" * 32, "spec_version": 497}, counters=seeder.Counters(),
                  wall_seconds=0.0, version=loop.VERSION, horizons=(1,), sim=None, carried=False, has_rows=False,
                  not_started_list=None, step_s=None, binary_sha12="0" * 12, seed_sha12=None, drained=None,
                  meter_now=None, meter_total={"blocks": 0, "subnet_blocks": 0, "equal": 0})
        default, off, on = (document.without_nulls(document.build_meta(**kw, **more)) for more in
                            ({}, {"lending_active": False}, {"lending_active": True}))
        self.assertNotIn("lending_active", off)
        self.assertEqual(document.render(off), document.render(default))
        self.assertEqual(schema_check.errors(SCHEMA["$defs"]["meta"], on, SCHEMA), [])
        errors = schema_check.errors(SCHEMA["$defs"]["meta"], dict(on, lending_active=False), SCHEMA)
        self.assertTrue(errors)
        self.assertTrue(all("lending_active" in e for e in errors), errors)  # true or absent, never false
        self.assertNotIn("lending_active", SCHEMA["$defs"]["meta"]["required"])
        self.assertIs(on.pop("lending_active"), True)
        self.assertEqual(document.render(on), document.render(off))  # nothing else moves, the key order neither


@needs_bin
class LendingInTheFiles(unittest.TestCase):
    """K2 (b) end to end: the block files and the log lines of a run on chains with the Lending items."""

    def run_chain(self, values):
        seed = golden_seed("golden2")
        h = Harness(self, lending_chain(seed, values)).start()
        return seed["block"], h

    def meta_of(self, h, block):
        return read_json(os.path.join(h.out, "blocks", f"dtaostats-{block}.json"))["meta"]

    def test_absent_today_gives_no_warning_and_no_key(self):
        B, h = self.run_chain([{}, {}])
        h.at(0)
        n = len(h.node.posts)
        h.at(1)
        for block in (B, B + 1):
            self.assertNotIn("lending_active", self.meta_of(h, block))
        self.assertEqual(h.capture.lines("WARN"), [])
        self.assertEqual(h.capture.lines("INFO", "lending"), [])
        self.assertIsNone(h.loop.lending)
        # the block's requests count the info post's one more request
        self.assertEqual(self.meta_of(h, B + 1)["requests"], sum(len(p) for p in h.node.posts[n:]))
        self.assertEqual([m for m, _ in h.node.posts[n + 1]][-2:], ["state_queryStorageAt", "chain_getBlockHash"])

    def test_one_switch_on_warns_once_and_each_such_block_has_meta_lending_active(self):
        B, h = self.run_chain([{"IsLongingEnabled": "0x01"}, {"IsLongingEnabled": "0x01"}, {}])
        h.at(0)
        h.at(1)
        for block in (B, B + 1):
            self.assertIs(self.meta_of(h, block)["lending_active"], True)
        self.assertEqual(h.capture.lines("WARN"), [LENDING_WARN.format("IsLongingEnabled")])
        self.assertEqual(len(h.capture.lines("INFO", "flags=lending_active")), 2)
        h.at(2)  # all off again: no key, one INFO line
        self.assertNotIn("lending_active", self.meta_of(h, B + 2))
        self.assertEqual(len(h.capture.lines("WARN")), 1)
        self.assertEqual(len(h.capture.lines("INFO", "are off again")), 1)

    def test_switches_off_and_positions_open_is_active(self):
        B, h = self.run_chain([{"IsShortingEnabled": "0x00", "IsLongingEnabled": "0x00", "IsBuyLongingEnabled": "0x00",
                                "TotalPositions": "0x03000000"}])
        h.at(0)
        self.assertIs(self.meta_of(h, B)["lending_active"], True)
        self.assertEqual(h.capture.lines("WARN"), [LENDING_WARN.format("TotalPositions above 0")])

    def test_a_malformed_switch_is_active_and_named(self):
        B, h = self.run_chain([{"IsShortingEnabled": "0x02"}])
        h.at(0)
        self.assertIs(self.meta_of(h, B)["lending_active"], True)
        self.assertEqual(h.capture.lines("WARN"), [LENDING_WARN.format("malformed IsShortingEnabled 0x02")])


SITE_ROW = dict(price=0.3, tao_in=3.0, alpha_in=10.0, alpha_out=6.0, alpha_held=5.0, alpha_burned=1.0,
                alpha_protocol=0.0, registered_at=1, refund_block=2, miner_burned=0.5, miner_slot=0.41)
DUMP = "alpha_in + alpha_held - alpha_protocol <= 0"
RAO = 10**9
Q64 = 1 << 64
QUARTER = legacy.U64_MAX // 4  # four slot parts: just under a quarter
# The Python program's writer test values for one subnet, as this port's raw inputs (TotalAlphaStaked 495:
# the site's alpha_held 495 + 5 = 500 = 600 - 100, the chain's counters), and its R w of 1,600 TAO.
RAW_ROW = dict(tao_in=300 * RAO, alpha_in=1000 * RAO, alpha_out=600 * RAO, alpha_burned=100 * RAO,
               alpha_protocol=5 * RAO, alpha_staked=495 * RAO, quote=4 * 10**17, fee_rate=65_535,
               root_prop_bits=1 << 31, miner_burned=1 << 32, moving_price_bits=-(1 << 30), registered_at=7,
               emission_enabled=False, participant_alpha=2 * RAO, pool_alpha=3 * RAO, chain_buy_tao=1 << 70,
               tao_reservoir=11, alpha_reservoir=12, mechanism=1,
               emission_weights=(0, 0, QUARTER, QUARTER, legacy.U64_MAX - 2 * QUARTER), refund_block=10)
WEIGHTED_ROOT = 1600.0
# The four legacy keys from the chain's own numbers (BURN_PCT=slot is the default already).
CHAIN_FORMS = {**legacy.DEFAULT_CHOICES, "ALPHA_HELD": "unburned", "ALPHA_BURNED": "counter", "ROOT_PROP": "stored",
               "BURN_PCT": "slot"}


class LegacyKeys(unittest.TestCase):
    """The Python program's own test vectors (its writer, field and price tests), without the outputs this
    port does not compute (the emission terms of the block-start hook and two site-fitted values)."""

    def test_the_writer_vector(self):
        """Its test_subnet_record_follows_the_default_choices: alpha_held 495 + 5, alpha_burned 600 - 500,
        root_prop 1600 / (1600 + 1000 + 600). Two keys by the chain's rule: price = the pool's spot price
        (1 - 0.4) / 0.4 x 300 / 1000, burnpct = the subnet's own miner slot, just under a half, x MinerBurned 1."""
        row, observed, undefined = legacy.subnet_row(RAW_ROW, 4, weighted_root=WEIGHTED_ROOT)
        self.assertEqual(tuple(row), legacy.LEGACY_KEYS)
        self.assertEqual(row, {
            "price": 0.45, "trading_price": 0.45, "low_price": 300_000 / 1495**2, "tao_in": 300.0,
            "alpha_in": 1000.0, "alpha_out": 600.0, "alpha_held": 500.0, "alpha_burned": 100.0, "alpha_ratio": 2.0,
            "tao_locked": 300_000 / 1495, "liq_price": 0.6, "root_prop": 0.5,
            "yield_4wpct": None, "burnpct": 0.5})
        self.assertEqual((undefined, legacy.NULL_REASONS), ({}, {}))
        chain, chain_observed, _ = legacy.subnet_row(RAW_ROW, 4, CHAIN_FORMS, WEIGHTED_ROOT)
        self.assertEqual(chain, row)
        self.assertEqual(chain_observed, observed)  # observed carries the chain's numbers whatever the choices
        expect = {
            "moving_price": -0.25, "registered_at": 7, "alpha_protocol": 5.0, "balancer_weight": 0.4,
            "fee_rate": 65_535, "emission_enabled": False, "alpha_emission": 2.0, "alpha_injected": 3.0,
            "chain_buy_tao": (1 << 70) / RAO, "eq_price": 1_200_000 / 1500**2,
            "low_ratio_pct": 100 * (300_000 / 1495**2) / 0.45, "liq_ratio_pct": 100 * 0.6 / 0.45,
            "alpha_burned_pct": 100 / 6, "alpha_out_unburned": 500.0, "alpha_burned_counter": 100.0,
            "root_prop_stored": 0.5, "burn_share": 0.5, "tao_in_rao": "300000000000", "alpha_in_rao": "1000000000000",
            "alpha_out_rao": "600000000000", "alpha_held_rao": "500000000000", "alpha_burned_rao": "100000000000",
            "alpha_protocol_rao": "5000000000", "alpha_emission_rao": "2000000000",
            "alpha_injected_rao": "3000000000", "chain_buy_tao_rao": "1180591620717411303424",
            "tao_reservoir_rao": "11", "alpha_reservoir_rao": "12",
            "trading_price_bits": str(((3 << 63) * ((300 << 64) // 1000)) >> 64), "root_prop_bits": str(1 << 31),
            "moving_price_bits": str(-(1 << 30)), "balancer_weight_bits": "400000000000000000"}
        self.assertEqual(tuple(observed), legacy.OBSERVED_KEYS)
        self.assertEqual({k: v for k, v in observed.items() if k in expect}, expect)
        self.assertEqual({k for k, v in observed.items() if v is None}, set(legacy.OBSERVED_NULL_REASONS))
        self.assertEqual(len(expect) + len(legacy.OBSERVED_NULL_REASONS), 43)
        gateless = legacy.subnet_row(RAW_ROW, 4, weighted_root=WEIGHTED_ROOT, gated=False)[1]
        self.assertEqual(list(gateless), [k for k in legacy.OBSERVED_KEYS if k not in ("gate", "gate_bits")])

    def test_liq_price_after_the_refund_deployment_block_uses_alpha_in_plus_held(self):
        row, observed, _ = legacy.subnet_row({**RAW_ROW, "registered_at": 11})
        self.assertEqual((row["liq_price"], observed["registered_at"]), (300 / 1500, 11))

    def test_the_price_is_the_chains_spot_one_on_a_mechanism_0_subnet(self):
        pool = {**RAW_ROW, "tao_in": 120 * RAO, "alpha_in": 60 * RAO, "quote": 25 * 10**16}
        stable, observed, _ = legacy.subnet_row({**pool, "mechanism": 0})
        self.assertEqual((stable["price"], stable["trading_price"], observed["trading_price_bits"]),
                         (1.0, 1.0, str(Q64)))
        dynamic, observed, _ = legacy.subnet_row(pool)
        self.assertEqual((dynamic["price"], dynamic["trading_price"], observed["trading_price_bits"]),
                         (6.0, 6.0, str(6 * Q64)))

    def test_the_spot_price_takes_two_quotients_and_saturates(self):
        p = legacy.spot(1, 5, 7, legacy.PERQUINTILL * 3 // 5)
        self.assertEqual(p, ((2 * Q64 // 3) * (5 * Q64 // 7)) >> 64)
        self.assertNotEqual(p, 10 * Q64 // 21)
        self.assertEqual(legacy.spot(1, legacy.U64_MAX, 1, legacy.PERQUINTILL // 100), legacy.U128_MAX)
        self.assertEqual(legacy.spot(1, 77, 0, legacy.PERQUINTILL // 2), 0)

    def test_burnpct_counts_the_miner_share_of_a_subnet_with_its_own_split_and_of_one_without(self):
        self.assertEqual(legacy.site_metrics(**SITE_ROW)["burnpct"], 0.41 * 0.5)
        self.assertEqual(legacy.site_metrics(**{**SITE_ROW, "miner_slot": 0.33001})["burnpct"], 0.33001 * 0.5)
        default = legacy.udiv(legacy.canonical_weights()[4], legacy.U64_MAX, 32) / 2**32
        self.assertEqual(round(default, 8), 0.41000229)
        raw = {**RAW_ROW, "tao_in": 3, "alpha_in": 10, "alpha_out": 6, "alpha_burned": 1, "alpha_protocol": 0,
               "alpha_staked": 5, "quote": 5 * 10**17, "registered_at": 1, "miner_burned": 1 << 31,
               "emission_weights": None, "refund_block": 2}
        own = {**raw, "emission_weights": (0, 0, legacy.U64_MAX // 10, 0, legacy.U64_MAX - legacy.U64_MAX // 10)}
        fixed = {**legacy.DEFAULT_CHOICES, "BURN_PCT": "site"}
        for weights, share in ((raw, default), (own, 0.9)):  # no split of its own; owner 10, miners 90 percent
            row, observed, _ = legacy.subnet_row(weights)
            self.assertAlmostEqual(row["burnpct"], share * 0.5, places=9)
            self.assertEqual(row["burnpct"], observed["burn_share"])
            self.assertEqual(legacy.subnet_row(weights, chosen=fixed)[0]["burnpct"], 0.41 * 0.5)
        self.assertEqual((legacy.miner_slot(None), legacy.miner_slot((1, 2, 3, 4, 5)), legacy.miner_slot((1, 2, 3))),
                         (legacy.canonical_weights()[4], 5, 0))

    def test_liq_price_switches_regime_after_the_refund_block(self):
        before = legacy.site_metrics(**{**SITE_ROW, "registered_at": 2})
        after = legacy.site_metrics(**{**SITE_ROW, "registered_at": 3})
        self.assertEqual((before["liq_price"], before["dissolve_regime_b"]), (3 / 5, False))
        self.assertEqual((after["liq_price"], after["dissolve_regime_b"]), (3 / 15, True))

    def test_inconsistent_holdings_are_undefined_never_a_negative_number(self):
        row = {**SITE_ROW, "price": 2.0, "tao_in": 120.0, "alpha_in": 60.0, "alpha_out": 70.0, "alpha_held": 60.0,
               "alpha_burned": 10.0}
        for protocol in (121.0, 120.0):
            m = legacy.site_metrics(**{**row, "alpha_protocol": protocol})
            self.assertEqual((m["tao_locked"], m["low_price"], m["low_ratio_pct"]), (0.0, 0.0, 0.0))
            self.assertEqual(m["undefined"], {"low_price": DUMP, "tao_locked": DUMP, "low_ratio_pct": DUMP})
            self.assertEqual((m["price"], m["eq_price"], m["liq_price"]), (2.0, 2.0, 2.0))
        m = legacy.site_metrics(**{**row, "alpha_protocol": 119.0})
        self.assertEqual((m["tao_locked"], m["low_price"], m["undefined"]), (7200.0, 7200.0, {}))

    def test_every_zero_denominator_is_undefined_and_named(self):
        def undefined(**change):
            return legacy.site_metrics(**{**SITE_ROW, **change})["undefined"]

        self.assertEqual(undefined(), {})
        self.assertEqual(undefined(alpha_in=0.0),
                         dict.fromkeys(("price", "low_ratio_pct", "liq_ratio_pct"), "alpha_in = 0"))
        self.assertEqual(undefined(alpha_held=0.0),
                         dict.fromkeys(("liq_price", "alpha_ratio", "liq_ratio_pct"), "alpha_held = 0"))
        self.assertEqual(undefined(alpha_in=0.0, alpha_held=0.0, registered_at=3), {
            "low_price": DUMP, "tao_locked": DUMP, "price": "alpha_in = 0", "eq_price": "alpha_in + alpha_held = 0",
            "liq_price": "alpha_in + alpha_held = 0", "alpha_ratio": "alpha_held = 0", "low_ratio_pct": DUMP,
            "liq_ratio_pct": "alpha_in + alpha_held = 0"})
        self.assertEqual(undefined(alpha_out=0.0), {"alpha_burned_pct": "alpha_out = 0"})
        self.assertEqual(undefined(tao_in=0.0, price=0.0), {"low_ratio_pct": "price = 0", "liq_ratio_pct": "price = 0"})
        m = legacy.site_metrics(**{**SITE_ROW, "alpha_in": 0.0, "alpha_held": 0.0, "registered_at": 3})
        self.assertTrue(all(m[key] == 0.0 for key in m["undefined"]))

    def test_a_negative_alpha_held_is_undefined_in_every_output_that_uses_it(self):
        held = dict.fromkeys(legacy.USES_HELD, "alpha_held < 0")
        for registered_at in (1, 3):
            m = legacy.site_metrics(**{**SITE_ROW, "alpha_held": -1.0, "registered_at": registered_at})
            self.assertEqual(m["undefined"], held)
            self.assertEqual([m[key] for key in legacy.USES_HELD[1:]], [0.0] * 7)
            self.assertEqual((m["price"], m["alpha_burned_pct"]), (0.3, 100 / 6))
        self.assertEqual(legacy.site_metrics(**{**SITE_ROW, "alpha_held": -20.0})["undefined"], held)
        self.assertNotIn("alpha_held", legacy.site_metrics(**{**SITE_ROW, "alpha_held": 0.0})["undefined"])
        # only the chain's counters can give it (ALPHA_HELD=unburned): 600 - 700
        row, observed, undefined = legacy.subnet_row({**RAW_ROW, "alpha_burned": 700 * RAO}, chosen=CHAIN_FORMS)
        self.assertEqual((row["alpha_held"], undefined["alpha_held"]), (0.0, "alpha_held < 0"))
        self.assertEqual(observed["alpha_out_unburned"], -100.0)
        for key in ("alpha_held_rao", "eq_price", "low_ratio_pct", "liq_ratio_pct"):
            self.assertIsNone(observed[key], key)
        self.assertEqual(observed["alpha_burned_pct"], 100 * 700 / 600)
        reasons = document.observed_null_reasons({7: {"observed": observed}}, {7: undefined})
        self.assertEqual(reasons["alpha_held_rao"], "undefined on these rows: sn7 alpha_held < 0")
        self.assertEqual(reasons["etao"], legacy.OBSERVED_NULL_REASONS["etao"])

    def test_tao_dereg_excess_is_written_nowhere(self):
        # no chain rule defines it, so it leaves both shapes: the rows
        # (alpha_in above alpha_held or not), the observed group, the undefined outputs and both schemas.
        self.assertEqual(legacy.DROPPED_KEYS, ("tao_dereg_excess",))
        self.assertNotIn("tao_dereg_excess", legacy.LEGACY_KEYS + legacy.OBSERVED_KEYS + legacy.USES_HELD)
        for raw in (RAW_ROW, {**RAW_ROW, "alpha_out": 1200 * RAO, "alpha_staked": 1095 * RAO}):  # A > Hd, A < Hd
            row, observed, undefined = legacy.subnet_row(raw)
            self.assertEqual([k for k in ("tao_dereg_excess",) if k in row or k in observed or k in undefined], [])
        for path in (SCHEMA_PATH, os.path.join(REPO, "schema", "dtaostats.schema.json")):
            with open(path) as f:
                self.assertNotIn("tao_dereg_excess", f.read(), path)

    def test_an_empty_pool_keeps_numbers(self):
        row, *_ = legacy.subnet_row({**RAW_ROW, "alpha_in": 0})
        self.assertEqual((row["price"], row["trading_price"]), (0, 0))
        self.assertEqual([k for k, v in row.items() if v is None], ["yield_4wpct"])

    def test_the_observed_keys_follow_the_schema(self):
        with open(SCHEMA_PATH) as f:
            props = json.load(f)["$defs"]["observed"]["properties"]
        self.assertEqual(tuple(props), terms.observed_order(legacy.OBSERVED_KEYS))


# The rows without a gate factor on golden 2: none. (At spec 497 the chain lowered a share by 1 - MinerBurned,
# so 20 rows whose miners burned everything had none; it no longer does.)
GOLDEN2_GATELESS = []


def chosen_row(changes, netuid=4, **raw):
    """legacy.subnet_row on the writer vector, with some choices changed from the defaults."""
    return legacy.subnet_row({**RAW_ROW, **raw}, netuid, {**legacy.DEFAULT_CHOICES, **changes}, WEIGHTED_ROOT)


class Choices(unittest.TestCase):
    """The six modelling choices, each at its default and at its other value, on the Python program's
    writer vector (T 300, A 1000, alpha_out 600, AlphaBurned 100, P 5, R w 1600)."""

    def test_the_six_settings_are_the_python_programs_less_its_two_selling_choices(self):
        self.assertEqual(config.CHOICES, {
            "ALPHA_OUT": (("chain", "site"), "chain"), "ALPHA_HELD": (("site", "unburned"), "site"),
            "ALPHA_BURNED": (("site", "counter"), "site"), "ROOT_PROP": (("site", "stored"), "site"),
            "BURN_PCT": (("slot", "site"), "slot"), "YIELD_BASE": (("site", "stake"), "site")})
        self.assertFalse(set(config.REMOVED_SELL) & set(config.CHOICES))
        self.assertEqual(list(config.CHOICES), list(legacy.DEFAULT_CHOICES))
        self.assertEqual(legacy.DEFAULT_CHOICES, {k: d for k, (_, d) in config.CHOICES.items()})
        self.assertEqual(config.load({}).chosen, legacy.DEFAULT_CHOICES)

    def test_alpha_out_chain_is_subnet_alpha_out_and_site_adds_the_sites_patch(self):
        chain, observed, _ = chosen_row({})
        self.assertEqual((chain["alpha_out"], chain["alpha_burned"], chain["root_prop"]), (600.0, 100.0, 0.5))
        for netuid, patch in ((1, 17_473), (64, 17_473), (65, 4_950), (66, 2_003), (67, 0)):
            with self.subTest(netuid=netuid):
                row, site_observed, _ = chosen_row({"ALPHA_OUT": "site"}, netuid)
                out = (600 + patch) * RAO
                self.assertEqual(row["alpha_out"], out / RAO)
                self.assertEqual(row["alpha_burned"], (out - 500 * RAO) / RAO)  # follows: out less the site's held
                self.assertEqual(row["root_prop"], WEIGHTED_ROOT / (WEIGHTED_ROOT + 1000 * RAO / 10**9 + out / 10**9))
                self.assertEqual(site_observed["alpha_burned_pct"], 100 * (out - 500 * RAO) / out)
                self.assertEqual(site_observed["alpha_out_rao"], "600000000000")  # the chain's, either way
        self.assertEqual(observed["alpha_out_rao"], "600000000000")

    def test_alpha_held_site_counts_the_stake_and_unburned_the_chains_counters(self):
        site, site_observed, _ = chosen_row({}, alpha_staked=395 * RAO)  # 395 + 5 = 400, not 600 - 100
        unburned, unburned_observed, _ = chosen_row({"ALPHA_HELD": "unburned"}, alpha_staked=395 * RAO)
        self.assertEqual((site["alpha_held"], unburned["alpha_held"]), (400.0, 500.0))
        self.assertEqual((site_observed["alpha_held_rao"], unburned_observed["alpha_held_rao"]),
                         ("400000000000", "500000000000"))
        T, A = 300 * RAO, 1000 * RAO
        for row, observed, held in ((site, site_observed, 400 * RAO), (unburned, unburned_observed, 500 * RAO)):
            self.assertEqual(observed["eq_price"], 4 * T * A / (A + held) ** 2)
            self.assertEqual(row["liq_price"], T / held)
            self.assertEqual(row["alpha_ratio"], A / held)
            self.assertEqual(observed["alpha_out_unburned"], 500.0)
        self.assertEqual(document.ALPHA_HELD_SOURCE, {
            "site": "TotalAlphaStaked + SubnetProtocolAlpha: the alpha staked on the subnet plus the protocol's "
                    "alpha, as the site counts it",
            "unburned": "SubnetAlphaOut - AlphaAssets.AlphaBurned: the subnet's outstanding alpha less the "
                        "burned-alpha counter"})

    def test_alpha_burned_site_is_alpha_out_less_the_sites_held_and_counter_is_alpha_burned(self):
        site, site_observed, _ = chosen_row({}, alpha_staked=395 * RAO)
        counter, counter_observed, _ = chosen_row({"ALPHA_BURNED": "counter"}, alpha_staked=395 * RAO)
        self.assertEqual((site["alpha_burned"], counter["alpha_burned"]), (200.0, 100.0))
        self.assertEqual((site_observed["alpha_burned_pct"], counter_observed["alpha_burned_pct"]),
                         (100 * 200 * RAO / (600 * RAO), 100 * 100 * RAO / (600 * RAO)))
        for observed in (site_observed, counter_observed):
            self.assertEqual((observed["alpha_burned_counter"], observed["alpha_burned_rao"]), (100.0, "100000000000"))

    def test_root_prop_site_is_the_root_weight_share_and_stored_is_root_prop(self):
        site, site_observed, _ = chosen_row({}, root_prop_bits=1 << 30)
        stored, stored_observed, _ = chosen_row({"ROOT_PROP": "stored"}, root_prop_bits=1 << 30)
        self.assertEqual((site["root_prop"], stored["root_prop"]), (0.5, 0.25))
        self.assertEqual((site_observed["root_prop_stored"], stored_observed["root_prop_stored"]), (0.25, 0.25))
        self.assertEqual(legacy.root_weight(100 * RAO, legacy.U64_MAX), 100.0)
        empty = {"alpha_in": 0, "alpha_out": 0, "alpha_burned": 0, "alpha_staked": 0, "alpha_protocol": 0}
        row, _, undefined = legacy.subnet_row({**RAW_ROW, **empty}, 4, legacy.DEFAULT_CHOICES, 0.0)
        self.assertEqual((row["root_prop"], undefined["root_prop"]), (0.0, legacy.ROOT_ZERO))
        row, _, undefined = legacy.subnet_row({**RAW_ROW, **empty}, 4, {**legacy.DEFAULT_CHOICES, "ROOT_PROP": "stored"},
                                              0.0)
        self.assertEqual((row["root_prop"], "root_prop" in undefined), (0.5, False))

    def test_burn_pct_slot_is_the_subnets_own_miner_slot_and_site_is_041(self):
        slot, slot_observed, _ = chosen_row({}, miner_burned=1 << 31)
        site, site_observed, _ = chosen_row({"BURN_PCT": "site"}, miner_burned=1 << 31)
        self.assertEqual((site["burnpct"], slot["burnpct"]), (0.41 * 0.5, 0.5 * 0.5))
        self.assertEqual((site_observed["burn_share"], slot_observed["burn_share"]), (0.25, 0.25))

    def test_yield_base_changes_no_key_of_the_rows(self):
        seed = golden_seed("golden2")
        default = document.rows_at_h(seed, 8_334_450)
        self.assertEqual(document.rows_at_h(seed, 8_334_450, {**legacy.DEFAULT_CHOICES, "YIELD_BASE": "stake"}),
                         default)
        flipped = document.rows_at_h(seed, 8_334_450, {**legacy.DEFAULT_CHOICES, "ALPHA_HELD": "unburned"})
        self.assertNotEqual(flipped, default)

    def test_each_choice_takes_its_two_values_and_a_bad_one_stops_the_start(self):
        for name, (allowed, default) in config.CHOICES.items():
            for value in allowed:
                with self.subTest(name=name, value=value):
                    self.assertEqual(config.load({name: value}).chosen[name], value)
            for bad in ("x", allowed[1].upper(), f" {allowed[1]}"):  # a blank one is unset (Settings)
                with self.subTest(name=name, bad=bad), self.assertRaises(config.ConfigError) as e:
                    config.load({name: bad})
                self.assertEqual(str(e.exception), f"{name} must be one of {', '.join(allowed)}, not {bad!r}")

    def test_a_flag_wins_over_the_environment_and_a_bad_flag_stops_the_start_with_one_line(self):
        cfg = loop.settings(["--alpha-held", "unburned", "--burn-pct", "site"],
                            {"ALPHA_HELD": "site", "BURN_PCT": "slot", "ROOT_PROP": "stored"})
        self.assertEqual(cfg.chosen, {**legacy.DEFAULT_CHOICES, "ALPHA_HELD": "unburned", "BURN_PCT": "site",
                                      "ROOT_PROP": "stored"})
        names = [f"--{name.lower().replace('_', '-')}" for name in config.CHOICES]
        self.assertEqual(names[0], "--alpha-out")
        for flag, name in zip(names, config.CHOICES):
            value = config.CHOICES[name][0][1]
            self.assertEqual(loop.settings([flag, value], {}).chosen[name], value)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = loop.main(["--alpha-held", "x"], {"ALPHA_HELD": "site"})
        self.assertEqual(code, loop.EXIT_SETUP)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith(" ERROR STOP BAD_SETTING: ALPHA_HELD must be one of site, unburned, "
                                          "not 'x'"), lines[0])
        # A blank flag is a value given on purpose: it is refused, not taken as unset as a blank variable is.
        for blank in ("", " "):
            with self.subTest(blank=blank), self.assertRaises(config.ConfigError) as e:
                loop.settings(["--alpha-held", blank], {"ALPHA_HELD": "unburned"})
            self.assertEqual(str(e.exception), f"ALPHA_HELD must be one of site, unburned, not {blank!r}")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = loop.main(["--alpha-out", ""], {})
        self.assertEqual(code, loop.EXIT_SETUP)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertTrue(out.getvalue().rstrip("\n").endswith(" ERROR STOP BAD_SETTING: ALPHA_OUT must be one of "
                                                             "chain, site, not ''"), out.getvalue())

    def test_the_gate_keys_are_left_out_where_a_row_has_no_share(self):
        q64 = 1 << 64
        base = dict(networks_added=True, first_emission=b"\x01", subtoken_enabled=True, registration_allowed=True,
                    mechanism=1, moving_price_bits=1 << 32)
        shares = legacy.demand_shares({
            0: base,  # root: never in the emit set
            1: base,
            2: {**base, "moving_price_bits": 1 << 33},  # twice the price, twice the share
            3: {**base, "moving_price_bits": -(1 << 32)},  # a negative moving price counts as 0
            4: {**base, "registration_allowed": False},
            5: {**base, "first_emission": None},
            6: {**base, "mechanism": 0},  # a stable subnet's price is 1.0
            7: {**base, "networks_added": False},
            8: {**base, "subtoken_enabled": False},
        })
        self.assertEqual(shares, {1: q64 // 4, 2: q64 // 2, 3: 0, 6: q64 // 4})
        parts, _, _ = document.rows_at_h(golden_seed("golden2"))
        self.assertEqual(sorted(n for n, p in parts.items() if "gate" not in p["observed"]), GOLDEN2_GATELESS)
        self.assertTrue(all(("gate" in p["observed"]) == ("gate_bits" in p["observed"]) for p in parts.values()))
        # NetworkRegistrationAllowed unset is the chain's default: registration allowed
        seed = golden_seed("golden2")
        kv, unset = dict(seed["kv"]), 0
        for n in seed["netuids"]:
            key = seeder.map_key(document.SUB, "NetworkRegistrationAllowed", "Identity", n)
            if kv.get(key) == "0x01":
                kv[key], unset = None, unset + 1
        self.assertGreater(unset, 0)
        self.assertEqual(document.gated(dict(seed, kv=kv)), document.gated(seed))


@needs_bin
class ChoicesInTheFile(unittest.TestCase):
    def test_a_non_default_pair_lands_in_meta_and_in_the_rows(self):
        h = Harness(self, [fake_node.block_from_seed(golden_seed("golden2"))],
                    env={"ALPHA_HELD": "unburned", "BURN_PCT": "site"}).start()
        doc, _ = check_file(self, h.at(0))
        meta = doc["meta"]
        self.assertEqual(meta["choices"], {**legacy.DEFAULT_CHOICES, "ALPHA_HELD": "unburned", "BURN_PCT": "site"})
        self.assertEqual(meta["alpha_held_source"], document.ALPHA_HELD_SOURCE["unburned"])
        rows = {k: v for k, v in doc.items() if k.startswith("sn")}
        for name, row in rows.items():
            self.assertAlmostEqual(row["burnpct"], 0.41 * row["miner_burn"] / 100, places=12, msg=name)
            if row["observed"]["alpha_held_rao"] is not None:
                self.assertEqual(row["alpha_held"], row["observed"]["alpha_out_unburned"], name)
        start = h.capture.lines("INFO", "start version=")
        self.assertEqual(len(start), 1)
        # no forecast, no setting of it
        self.assertIn(" sim=off forecast_parallel=- root_sell_rule=- choices=", start[0])
        self.assertTrue(start[0].endswith(" choices=ALPHA_OUT=chain,ALPHA_HELD=unburned,ALPHA_BURNED=site,"
                                          "ROOT_PROP=site,BURN_PCT=site,YIELD_BASE=site"), start[0])
        h2 = Harness(self, [fake_node.block_from_seed(golden_seed("golden2"))]).start()
        doc2, _ = check_file(self, h2.at(0))
        self.assertEqual(doc2["meta"]["choices"], legacy.DEFAULT_CHOICES)
        for name in rows:
            self.assertEqual(doc2[name]["burnpct"], doc2[name]["observed"]["burn_share"], name)
            self.assertEqual(doc2[name]["price"], doc2[name]["trading_price"], name)
        self.assertEqual(doc2["meta"]["alpha_held_source"], document.ALPHA_HELD_SOURCE["site"])
        self.assertTrue(any(doc[name]["burnpct"] != doc2[name]["burnpct"] for name in rows))
        self.assertTrue(any(doc[name]["alpha_held"] != doc2[name]["alpha_held"] for name in rows))


class InfoValues(unittest.TestCase):
    def test_the_info_answers_decode_with_the_chains_defaults(self):
        def info(refund, api):
            return {"refund_block_raw": refund, "block_emission_raw": api[seeder.BLOCK_EMISSION_API],
                    "subnet_to_prune_raw": api[seeder.SUBNET_TO_PRUNE_API]}

        given = info("0x" + (8_334_450).to_bytes(8, "little").hex(), fake_node.api_answers(7 * RAO, 5))
        self.assertEqual(document.info_values(given), (8_334_450, 7 * RAO, 5))
        absent = info(None, fake_node.api_answers())
        self.assertEqual(document.info_values(absent), (0, fake_node.FAKE_BLOCK_EMISSION, None))
        for bad in ({"subnet_to_prune_raw": "0x0105"}, {"block_emission_raw": "0x01"}, {"refund_block_raw": "0x00"}):
            with self.subTest(bad=bad), self.assertRaises(document.BadSeed):
                document.info_values({**absent, **bad})


class TopKeys(unittest.TestCase):
    def test_the_observed_root_sell_counts_root_once_and_every_other_added_subnet(self):
        seed = golden_seed("golden2")
        sv = document.SeedValues(seed)
        self.assertTrue(0 in seed["netuids"] and sv.flag("NetworksAdded", 0))  # root is an added netuid too

        def key(n):
            return seeder.map_key("SubtensorModule", "SubnetRootSellTao", "Identity", n)

        self.assertTrue(all(seed["kv"].get(key(n)) in (None, "0x" + "00" * 8) for n in seed["netuids"]))
        seed["kv"][key(0)] = "0x" + (7 * RAO).to_bytes(8, "little").hex()
        seed["kv"][key(1)] = "0x" + (3).to_bytes(8, "little").hex()
        api = fake_node.api_answers()
        info = {"refund_block_raw": None, "block_emission_raw": api[seeder.BLOCK_EMISSION_API],
                "subnet_to_prune_raw": api[seeder.SUBNET_TO_PRUNE_API]}
        parts, _, _ = document.rows_at_h(seed)
        totals = document.top_at_h(seed, parts, info)["totals"]
        self.assertEqual(totals["root_sell_tao_observed_rao"], str(7 * RAO + 3))


class FeeRate(unittest.TestCase):
    def test_a_subnet_without_its_own_fee_pays_the_one_that_root_set_for_all(self):
        seed = golden_seed("golden2")
        own = seeder.map_key("Swap", "FeeRate", "Twox64Concat", 1)
        for for_all, fees in ((None, {1: 7, 2: 33}), ("0x8f02", {1: 7, 2: 655})):
            with self.subTest(for_all=for_all):
                kv = {**seed["kv"], own: "0x0700", document.FEE_RATE_FOR_ALL: for_all}
                self.assertIsNone(kv[seeder.map_key("Swap", "FeeRate", "Twox64Concat", 2)])
                rows = document.rows_at_h(dict(seed, kv=kv))[0]
                self.assertEqual({n: rows[n]["observed"]["fee_rate"] for n in fees}, fees)


class DrainNote(unittest.TestCase):
    def test_the_rows_of_null_consensus_subnets_get_the_note(self):
        seed = golden_seed("golden2")
        nulls = document.null_consensus(seed)  # read from the seed
        self.assertEqual(nulls, [24, 37, 42, 57, 58, 116, 120])
        rows, not_started, _ = document.rows_at_h(seed)
        noted = sorted(n for n, parts in rows.items() if parts["drain_note"] is not None)
        self.assertEqual(noted, sorted(set(nulls) - set(not_started)))  # 57 has not started: no row
        self.assertEqual(len(noted), 6)
        self.assertTrue(all(rows[n]["drain_note"] == document.DRAIN_NOTE for n in noted))
        self.assertEqual(document.DRAIN_NOTE,
                         "null consensus: if no UID holds stake, this drain goes to miners, not validators")

    def test_a_yuma_subnet_flipped_to_null_gets_the_note(self):
        seed = golden_seed("golden2")
        key = seeder.map_key("SubtensorModule", "SubnetEpochConsensus", "Identity", 1)
        self.assertIn(seed["kv"][key], (None, "0x00"))
        self.assertIsNone(document.rows_at_h(seed)[0][1]["drain_note"])
        seed["kv"][key] = "0x01"
        self.assertEqual(document.rows_at_h(seed)[0][1]["drain_note"], document.DRAIN_NOTE)
        seed["kv"][key] = "0x02"
        with self.assertRaises(document.BadSeed):
            document.rows_at_h(seed)


MERGED_KV_SHA256 = "3ed926145b2a7d4f14afb2d0497b33f979264609396f72051ce3b81ac0b614be"
# the canonical form (sorted keys, compact) of the kv of the recorded merge seed-golden2-gamma-merged.json
# (sha12 7daa48f67ff7): the golden-2 seed plus the 27 keys read at its hash. Its file is not copied here:
# its provenance notes name internal file roles and node addresses.


class GammaAddon(unittest.TestCase):
    def test_the_derived_keys_equal_the_recorded_list(self):
        keys = gamma.derive_keys(golden_seed("golden2"))
        with open(os.path.join(FIX, "gamma", "golden2-gamma-keys.txt")) as f:
            recorded = [ln.strip() for ln in f if ln.strip()]
        # compared without printing: the keys hold account ids
        self.assertTrue(keys == recorded, f"{len(keys)} derived keys, {len(recorded)} recorded, not equal")
        self.assertEqual(len(keys), 27)

    def test_the_merged_seed_equals_the_recorded_merge(self):
        seed = golden_seed("golden2")
        arch = read_json(os.path.join(FIX, "gamma", "golden2-gamma-9631888-arch.json"))
        served = dict(seed, kv={**seed["kv"], **arch["kv"]})
        node = fake_node.FakeNode([fake_node.block_from_seed(served)])
        rpc = seeder.Rpc(fake_node.InProcessTransport(node), 0, 10, 32)
        keys = gamma.derive_keys(seed)
        merged = gamma.merged(seed, gamma.read(rpc, seed, keys))
        canonical = json.dumps(merged["kv"], sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(hashlib.sha256(canonical).hexdigest(), MERGED_KV_SHA256)
        self.assertEqual((rpc.counters.calls, rpc.counters.requests), (1, 1))
        self.assertEqual(node.posts[0][0][1][1], seed["hash"])


def two_golden_blocks(name, tamper=None):
    """Block B (the golden seed) and block B+1, whose counters are the chain's own record of B+1 (the
    fixture's child file) over the seed's other storage."""
    seed, child = golden_seed(name), golden_child(name)
    kv1 = {**seed["kv"], **child["kv"]}
    if tamper:
        tamper(kv1)
    h1 = child.get("hash") if isinstance(child.get("hash"), str) else \
        "0x" + hashlib.sha256(f"block after {seed['hash']}".encode()).hexdigest()
    seed1 = dict(seed, block=seed["block"] + 1, hash=h1, parent=seed["hash"], kv=kv1)
    return [fake_node.block_from_seed(seed),
            fake_node.block_from_seed(seed1, timestamp_ms=fake_node.TIMESTAMP_BASE_MS + 12_000)]


@needs_bin
class GoldenEndToEnd(unittest.TestCase):
    def test_next_equals_the_chain_record_of_the_next_block(self):
        for name in RECORDED:
            with self.subTest(name=name):
                seed, child = golden_seed(name), golden_child(name)
                h = Harness(self, [fake_node.block_from_seed(seed)]).start()
                doc = read_json(h.at(0))
                emit, drained = verify.derive_sets(seed, seed["block"] + 1)
                self.assertEqual((len(emit), sorted(drained)), (139, DRAINED[name]))
                chain, chain_top = document.counter_values(child["kv"], emit, "child")
                compared = 0
                for n in emit:
                    ours, want = dict(doc[f"sn{n}"]["next"]), dict(chain[n])
                    if n in drained:  # as tools/verify: RootProp follows the epoch's payout, so it is not compared
                        del ours["RootProp"], want["RootProp"]
                    self.assertEqual(ours, want, f"netuid {n}")
                    compared += len(want)
                self.assertEqual(doc["next"], chain_top)
                self.assertEqual(compared + 1, 139 * 12 - len(drained) + 1)
                self.assertEqual(h.bin_calls(), ["version", "step"])

    def test_the_meter_sets_the_epoch_subnets_root_share_apart_and_finds_one_tampered_counter(self):
        h = Harness(self, two_golden_blocks("golden601a")).start()
        B = GOLDEN601["golden601a"]
        self.assertNotIn("native_meter", read_json(h.at(0))["meta"])
        meta = read_json(h.at(1))["meta"]
        # subnet 66 had its epoch in this block: its RootProp follows the payout, so it is listed apart
        m = meta["native_meter"]
        self.assertEqual({k: v for k, v in m.items() if k != "not_counted"},
                         {"predicted_at": B, "subnets": 139, "counters": 13, "equal": 139, "mismatch": []})
        self.assertEqual([(x["netuid"], x["counter"]) for x in m["not_counted"]], [(66, "RootProp")])
        self.assertNotEqual(m["not_counted"][0]["ours"], m["not_counted"][0]["chain"])
        self.assertEqual(meta["native_meter_total"], {"blocks": 1, "subnet_blocks": 139, "equal": 139})
        self.assertEqual(len(h.capture.lines("INFO", "meter=139/139")), 1)
        self.assertIn("; next-block check 139 of 139 subnets equal", health.check(h.out)[1])

        key = verify.sub_key("SubnetTaoInEmission", 5)

        def tamper(kv):
            v = int.from_bytes(bytes.fromhex(kv[key][2:]), "little") + 1
            kv[key] = "0x" + v.to_bytes(8, "little").hex()

        h = Harness(self, two_golden_blocks("golden601a", tamper)).start()
        h.at(0)
        m = read_json(h.at(1))["meta"]["native_meter"]
        self.assertEqual((m["subnets"], m["equal"], len(m["mismatch"]), len(m["not_counted"])), (139, 138, 1, 1))
        miss = m["mismatch"][0]
        self.assertEqual((miss["netuid"], miss["counter"], int(miss["chain"]) - int(miss["ours"])),
                         (5, "SubnetTaoInEmission", 1))


@needs_bin
class TermsFailure(unittest.TestCase):
    """A missing or guard-failed emission-terms file: the terms keys are null with the file's reason,
    the block is still written, and one WARN names the keys and the block for each run of such blocks."""

    def test_a_missing_or_guard_failed_terms_file_nulls_the_keys_with_its_reason_and_the_blocks_go_on(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        lost = "the step wrote no emission-terms file (FileNotFoundError)"
        guard = 'guard: the hook\'s line "Subnet emissions:..." is differs against the terms computed before the step'
        nulled = ("tao_emission_rao", "etao_rao", "validator_pending_rao", "emission_share_bits", "gate_bits")

        def missing(path):
            os.remove(path)

        def guard_failed(path):  # what the step writes when a hook line differs: every value but S0 null
            doc = read_json(path)
            for row in doc["per_netuid"].values():
                row.update(dict.fromkeys(nulled))
            doc["null_reasons"] = dict.fromkeys(nulled, guard)
            with open(path, "w") as f:
                json.dump(doc, f)

        plan = [missing, missing, None, guard_failed, guard_failed]
        now, real_fill = [None], terms.fill

        def fill(parts, path):
            if now[0] is not None:
                now[0](path)
            return real_fill(parts, path)

        h = Harness(self, fake_node.chain_from_seed(seed, len(plan))).start()
        with mock.patch.object(terms, "fill", fill):
            for i, how in enumerate(plan):
                now[0] = how
                doc = read_json(h.at(i))  # written, with a reason for every null (check_file)
                self.assertEqual(doc["meta"]["block"], B + i)
                reasons = doc["meta"]["native_null_reasons"]["observed"]
                rows = [v["observed"] for k, v in doc.items() if k.startswith("sn")]
                if how is None:
                    self.assertTrue(all(row["etao"] is not None and row["yield_per_day"] is not None for row in rows))
                    self.assertEqual(terms.failed_keys({k: reasons[k] for k in terms.KEYS if k in reasons}), [])
                    continue
                why = lost if how is missing else guard
                for k in terms.KEYS:
                    self.assertTrue(all(row.get(k) is None for row in rows), k)  # gate keys only on gated rows
                    self.assertEqual(reasons[k], why, k)
        self.assertEqual(h.bin_calls().count("step"), len(plan))
        warns = h.capture.lines("WARN", "emission terms")
        self.assertEqual(len(warns), 2, warns)  # one per run of failed blocks, not one per block
        self.assertTrue(warns[0].startswith(f"block {B}: ") and "etao" in warns[0] and lost in warns[0], warns[0])
        self.assertTrue(warns[1].startswith(f"block {B + 3}: ") and "tao_emission" in warns[1] and guard in warns[1],
                        warns[1])
        self.assertEqual(h.capture.lines("INFO", "emission terms"),
                         [f"block {B + 2}: the step's emission terms are whole again"])


def null_paths(value, path="$"):
    """The JSON path of every null in value, in document order."""
    if value is None:
        return [path]
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in null_paths(v, f"{path}.{k}")]
    if isinstance(value, list):
        return [p for i, v in enumerate(value) for p in null_paths(v, f"{path}[{i}]")]
    return []


@needs_bin
class RootOnly(unittest.TestCase):
    """The root-only flag reaches the output JSON only as meta.root_only, which holds no null, for golden-2
    as the loop reads it (both dividend maps paged to the end and empty: no mark, so unknown) and for a
    flagged seed (the step's terms file as a seed that holds both dividend maps makes it: one row true, every
    other row false). Block B + 1 of golden-2 with the fake simulation carried, as Simulation runs it. The
    seeds with the maps themselves: RootOnlySeeds."""

    def block_with_sim(self, change=None):
        set_env(self, FAKE_SIM_SLEEP="0.05")
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 2), env={"SIM_CMD": SIM_CMD}).start()
        h.at(0)
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))
        real_fill = terms.fill

        def fill(parts, path):
            if change is not None:
                change(parts, path)
            return real_fill(parts, path)

        with mock.patch.object(terms, "fill", fill):
            self.assertIsNotNone(h.at(1))  # written and checked: the schema, a reason for every null (check_file)
        doc = h.latest()
        self.assertEqual(doc["meta"]["block"], GOLDEN["golden2"] + 1)
        self.assertTrue(all("sim" in v for k, v in doc.items() if k.startswith("sn")))  # the simulation is carried
        return doc

    def test_meta_root_only_holds_no_null_and_a_flagged_seed_adds_no_null_to_the_output(self):
        flagged = []

        def flag(parts, path):  # what the step writes on a seed that holds both dividend maps
            doc = read_json(path)
            flagged.append(min(parts))
            for k, row in doc["per_netuid"].items():
                row[terms.ROOT_ONLY] = int(k) == flagged[0]
            doc["null_reasons"].pop(terms.ROOT_ONLY, None)
            with open(path, "w") as f:
                json.dump(doc, f)

        before, after = self.block_with_sim(), self.block_with_sim(flag)
        n = flagged[0]
        ro = before["meta"]["root_only"]  # both maps paged to the end, both empty: the alpha map holds no key
        self.assertEqual((ro["rule"], ro["netuids"], ro["count"], ro["state"]), (terms.ROOT_ONLY_RULE, [], 0, "unknown"))
        ro = after["meta"]["root_only"]  # the flagged seed: known, the one row
        self.assertEqual((ro["netuids"], ro["count"], ro["state"]), ([n], 1, "known"))
        for doc in (before, after):
            self.assertEqual(null_paths(doc["meta"]["root_only"]), [])  # never null
            self.assertEqual(sorted(doc["meta"]["root_only"]), ["count", "netuids", "reason", "rule", "state"])
            rows = [v for k, v in doc.items() if k.startswith("sn")]
            self.assertFalse([r for r in rows if terms.ROOT_ONLY in r or terms.ROOT_ONLY in r["observed"]])
        # 4b adds no null anywhere: the flagged file's nulls are the pre-4b file's, path for path
        self.assertEqual(null_paths(after), null_paths(before))
        # the flagged row's four yields are 0, every other value of every row as before
        rows_b = {k: v for k, v in before.items() if k.startswith("sn")}
        rows_a = {k: v for k, v in after.items() if k.startswith("sn")}
        self.assertEqual(list(rows_a), list(rows_b))
        self.assertTrue(all(isinstance(rows_b[f"sn{n}"]["observed"][k], float) for k in terms.YIELDS))
        for k, row in rows_a.items():
            want = json.loads(json.dumps(rows_b[k]))
            if k == f"sn{n}":
                want["observed"].update(dict.fromkeys(terms.YIELDS, 0.0))
                want["yield_per_day"] = 0.0  # the page's flat copy of observed.yield_per_day follows it
            self.assertEqual(row, want, k)


ALPHA_DIVS = "0x" + seeder.prefix("SubtensorModule", "AlphaDividendsPerSubnet").hex()
ROOT_DIVS = "0x" + seeder.prefix("SubtensorModule", "RootAlphaDividendsPerSubnet").hex()


def dividend_key(prefix_hex, netuid, hotkey):
    """A key of AlphaDividendsPerSubnet or RootAlphaDividendsPerSubnet (Identity NetUid, Blake2_128Concat
    hotkey; lib.rs:1955, :1968), built with the seeder's own hashers."""
    return prefix_hex + (seeder.hashed("Identity", netuid.to_bytes(2, "little"))
                         + seeder.hashed("Blake2_128Concat", hotkey)).hex()


def reading(change):
    """seeder.read_seed patched: the seed it read, then changed in place by change(seed)."""
    real = seeder.read_seed

    def read_seed(*args, **kwargs):
        seed = real(*args, **kwargs)
        change(seed)
        return seed

    return mock.patch.object(seeder, "read_seed", read_seed)


@needs_bin
class RootOnlySeeds(unittest.TestCase):
    """The root-only rule on seeds that hold the dividend maps: golden-2's block with the maps added (sn n:
    root dividends only, so root-only; sn m: both, so not; sn p: alpha dividends only), read by the loop's
    own seeder from the fake node, replayed by the binary. KNOWN only when the seed marks both maps as read
    to the end (paged_prefixes); a map missing or cut short is UNKNOWN, the rows as before 4b."""

    def first_file(self, seed, change=None):
        h = Harness(self, [fake_node.block_from_seed(seed)]).start()
        if change is None:
            return read_json(h.at(0))
        with reading(change):
            return read_json(h.at(0))  # written and checked (check_file: the schema, a reason for every null)

    @staticmethod
    def rows(doc):
        return {k: v for k, v in doc.items() if k.startswith("sn")}

    def test_known_only_with_both_maps_read_to_the_end(self):
        def no_mark(seed):  # the same block as a seed recorded before 4b
            del seed["paged_prefixes"]

        before = self.first_file(golden_seed("golden2"), no_mark)
        rows0 = self.rows(before)
        ro0 = before["meta"]["root_only"]
        self.assertEqual((ro0["rule"], ro0["netuids"], ro0["count"], ro0["state"]), (terms.ROOT_ONLY_RULE, [], 0, "unknown"))
        self.assertTrue(ro0["reason"].startswith("unknown: the seed does not mark both"), ro0["reason"])
        # three started subnets whose four yields are numbers above 0 before 4b
        live = [int(k[2:]) for k, r in rows0.items()
                if all(isinstance(r.get("observed", {}).get(y), float) and r["observed"][y] > 0 for y in terms.YIELDS)]
        n, m, p = sorted(live)[:3]
        seed = golden_seed("golden2")
        rao = lambda v: "0x" + v.to_bytes(8, "little").hex()  # noqa: E731  (AlphaBalance: a SCALE u64)
        for i in range(3):
            seed["kv"][dividend_key(ROOT_DIVS, n, bytes([10 + i]) * 32)] = rao(10**9 * (i + 1))
            seed["kv"][dividend_key(ROOT_DIVS, m, bytes([20 + i]) * 32)] = rao(10**9)
            seed["kv"][dividend_key(ALPHA_DIVS, m, bytes([30 + i]) * 32)] = rao(10**8)
            seed["kv"][dividend_key(ALPHA_DIVS, p, bytes([40 + i]) * 32)] = rao(10**8)
        alpha_m = {dividend_key(ALPHA_DIVS, m, bytes([30 + i]) * 32) for i in range(3)}

        # a. both maps, both marked: KNOWN; only sn n's four yields go to 0, every other byte of every row as before
        marks = []
        known = self.first_file(seed, lambda s: marks.append(list(s["paged_prefixes"])))
        self.assertIn(ALPHA_DIVS, marks[0])
        self.assertIn(ROOT_DIVS, marks[0])  # the loop's seeder paged both to a short page and marked them
        ro = known["meta"]["root_only"]
        self.assertEqual((ro["netuids"], ro["count"], ro["state"]), ([n], 1, "known"))
        self.assertEqual(list(self.rows(known)), list(rows0))
        for k, row in self.rows(known).items():
            want = json.loads(json.dumps(rows0[k]))
            if k == f"sn{n}":
                want["observed"].update(dict.fromkeys(terms.YIELDS, 0.0))
                want["yield_per_day"] = 0.0  # the page's flat copy of observed.yield_per_day follows it
            self.assertEqual(json.dumps(row), json.dumps(want), k)

        # b. the alpha map missing (its keys and its mark gone); c. the alpha map cut short (sn m's alpha keys
        # gone, so a sum would read sn m root-only too; its mark gone): UNKNOWN, every row byte-equal to before
        def alpha_missing(s):
            for k in [k for k in s["kv"] if k.startswith(ALPHA_DIVS)]:
                del s["kv"][k]
            s["paged_prefixes"].remove(ALPHA_DIVS)

        def alpha_cut(s):
            for k in alpha_m:
                del s["kv"][k]
            s["paged_prefixes"].remove(ALPHA_DIVS)
            self.assertTrue(any(k.startswith(ALPHA_DIVS) for k in s["kv"]))  # sn p's keys are still there

        # the meta keys that may differ from the pre-4b file of the same block: the seed's bytes (it holds the
        # dividend keys) and what reading them cost, and the timings
        may_differ = {"native_seed_sha12", "calls", "requests", "bytes_up", "bytes_down", "http_seconds",
                      "wall_seconds", "native_step_s"}
        for name, change in (("alpha map missing", alpha_missing), ("alpha map cut short", alpha_cut)):
            with self.subTest(name):
                doc = self.first_file(json.loads(json.dumps(seed)), change)
                self.assertEqual(doc["meta"]["root_only"], ro0)
                self.assertEqual(json.dumps(self.rows(doc)), json.dumps(rows0))
                self.assertEqual({k: v for k, v in doc.items() if k not in ("time", "meta")},
                                 {k: v for k, v in before.items() if k not in ("time", "meta")})
                differ = sorted(k for k in doc["meta"] if doc["meta"][k] != before["meta"].get(k))
                self.assertIn("native_seed_sha12", differ)
                self.assertEqual([k for k in differ if k not in may_differ], [], differ)


class RootOnlyMark(unittest.TestCase):
    """The loop's seeder marks the two dividend maps as read in full (paged_prefixes) only at
    a block of this build's runtime spec, and only when AlphaDividendsPerSubnet holds a key. Without the mark
    the rule reads unknown and every row is as without the rule (RootOnlySeeds b, c). The seeder reads golden-2's
    block from the fake node, with root dividends on one subnet; no binary is run."""

    @staticmethod
    def mark(seed, spec):
        node = fake_node.FakeNode([fake_node.block_from_seed(seed)])
        rpc = seeder.Rpc(fake_node.InProcessTransport(node), 0, 10, 32)
        decls = seeder.read_decls()
        info = seeder.read_info(rpc, seeder.read_head(rpc), decls, spec=spec)
        return seeder.read_seed(rpc, info, decls, "fake")["paged_prefixes"]

    @staticmethod
    def seed_with(alpha):
        """golden-2 with a root dividend on one subnet, and an alpha dividend on another when alpha."""
        seed = golden_seed("golden2")
        n, m = [x for x in seed["netuids"] if x][:2]
        rao = lambda v: "0x" + v.to_bytes(8, "little").hex()  # noqa: E731  (AlphaBalance: a SCALE u64)
        seed["kv"][dividend_key(ROOT_DIVS, n, bytes([10]) * 32)] = rao(10**9)
        if alpha:
            seed["kv"][dividend_key(ALPHA_DIVS, m, bytes([30]) * 32)] = rao(10**8)
        return seed

    def test_both_dividend_maps_are_marked_at_the_seeds_own_spec_when_the_alpha_map_holds_a_key(self):
        seed = self.seed_with(alpha=True)
        for spec in (seed["spec_version"], None):
            with self.subTest(spec=spec):
                got = self.mark(seed, spec)
                self.assertIn(ALPHA_DIVS, got)
                self.assertIn(ROOT_DIVS, got)

    def test_no_dividend_map_is_marked_at_a_block_of_another_spec_than_the_builds(self):
        seed = self.seed_with(alpha=True)
        got = self.mark(seed, seed["spec_version"] + 5)
        self.assertNotIn(ALPHA_DIVS, got)
        self.assertNotIn(ROOT_DIVS, got)
        own = self.mark(seed, seed["spec_version"])
        self.assertEqual(got, [p for p in own if p not in (ALPHA_DIVS, ROOT_DIVS)])  # the other maps stay marked

    def test_no_dividend_map_is_marked_when_the_alpha_map_holds_no_key(self):
        seed = self.seed_with(alpha=False)
        got = self.mark(seed, seed["spec_version"])
        self.assertNotIn(ALPHA_DIVS, got)
        self.assertNotIn(ROOT_DIVS, got)


@needs_bin
class Cadence(unittest.TestCase):
    def test_a_gap_past_the_catch_up_limit_jumps_to_the_newest_block_with_one_warning(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        h = Harness(self, fake_node.chain_from_seed(seed, 6), env={"CATCHUP_MAX_BLOCKS": "2"}).start()
        h.at(0)
        h.at(4)
        warns = h.capture.lines("WARN", "gap")
        self.assertEqual(warns, [f"gap: blocks {B + 1} to {B + 3} were not read (3 blocks, more than "
                                 f"CATCHUP_MAX_BLOCKS=2 behind); jumping to block {B + 4}"])
        self.assertIsNone(h.at(4))  # the same head again: nothing to do
        h.at(5)
        self.assertEqual(h.block_files(), [f"dtaostats-{b}.json" for b in (B, B + 4, B + 5)])
        self.assertNotIn("native_meter", read_json(os.path.join(h.out, "blocks", f"dtaostats-{B + 4}.json"))["meta"])
        self.assertEqual(h.latest()["meta"]["native_meter"]["predicted_at"], B + 4)
        self.assertEqual(len(h.capture.lines("INFO", "flags=gap")), 1)
        self.assertEqual(h.bin_calls().count("step"), 3)

    def test_retention_keeps_the_newest_block_files(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        h = Harness(self, fake_node.chain_from_seed(seed, 6), env={"RETENTION_BLOCKS": "3"}).start()
        for i in range(6):
            h.at(i)
        self.assertEqual(h.block_files(), [f"dtaostats-{B + i}.json" for i in (3, 4, 5)])
        self.assertEqual(h.latest()["block"], B + 5)

    def test_the_latest_file_is_replaced_atomically(self):
        seed = golden_seed("golden2")
        h = Harness(self, fake_node.chain_from_seed(seed, 6)).start()
        latest = os.path.join(h.out, "dtaostats.json")
        renames, real_replace = [], os.replace

        def replace(src, dst):
            renames.append((src, dst))
            real_replace(src, dst)

        bad, done = [], threading.Event()

        def reader():
            while not done.is_set():
                try:
                    with open(latest, "rb") as f:
                        json.loads(f.read())
                except FileNotFoundError:
                    pass
                except ValueError:
                    bad.append(1)

        t = threading.Thread(target=reader)
        t.start()
        try:
            os.replace = replace
            for i in range(4):
                h.at(i)
        finally:
            os.replace = real_replace
            done.set()
            t.join()
        self.assertEqual(bad, [])
        writes = [(s, d) for s, d in renames if d.endswith(".json") and "/sim/" not in d]
        self.assertEqual(len(writes), 8)
        for src, dst in writes:
            self.assertEqual(os.path.dirname(src), os.path.dirname(dst))
            self.assertTrue(os.path.basename(src).startswith(".tmp-"))
        self.assertEqual([os.path.basename(d) for _, d in writes[:2]], ["dtaostats-9631888.json", "dtaostats.json"])
        # a failed rename of the latest file leaves the previous one whole and no temp file behind
        with open(latest, "rb") as f:
            before = f.read()

        def failing(src, dst):
            if dst == latest:
                raise OSError(28, "No space left on device")
            real_replace(src, dst)

        os.replace = failing
        try:
            self.assertIsNone(h.at(4))
        finally:
            os.replace = real_replace
        with open(latest, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual([n for n in os.listdir(h.out) if n.startswith(".tmp-")], [])
        self.assertEqual(len(h.capture.lines("WARN", "could not be written")), 1)


def storage_hashes(posts):
    """The block hash of each post that reads storage values, in order; not the info posts (their one
    state_queryStorageAt reads the 4 Lending items)."""
    out = []
    for post in posts:
        if any(method == "chain_getHeader" for method, _ in post):
            continue
        hashes = sorted({params[1] for method, params in post if method == "state_queryStorageAt"})
        if hashes:
            out.append(hashes[0] if len(hashes) == 1 else tuple(hashes))
    return out


def asked(posts, name, i=0):
    """Parameter i of every request named `name`, in order."""
    return [params[i] for post in posts for method, params in post if method == name]


@needs_bin
class CatchUp(unittest.TestCase):
    """A new head at most CATCHUP_MAX_BLOCKS (100 by default) past the last block read: every block in
    between is read at its own hash and written, in order, before the head. Further on: a jump."""

    def run_gap(self, distance):
        seed = golden_seed("golden2")
        chain = fake_node.chain_from_seed(seed, distance + 1)
        h = Harness(self, chain).start()
        h.at(0)
        before = len(h.node.posts)
        h.at(distance)
        return seed["block"], chain, h, h.node.posts[before:]

    def meta_of(self, h, block):
        return read_json(os.path.join(h.out, "blocks", f"dtaostats-{block}.json"))["meta"]

    def test_the_next_block_needs_no_catch_up(self):
        B, chain, h, posts = self.run_gap(1)
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json", f"dtaostats-{B + 1}.json"])
        self.assertEqual(len(posts), 3)
        self.assertEqual(asked(posts, "chain_getBlockHash"), [B + 1])  # in the info post: no post of its own
        self.assertEqual(h.capture.lines("INFO", "catching up") + h.capture.lines("WARN"), [])
        self.assertEqual(h.latest()["meta"]["native_meter"]["predicted_at"], B)

    def test_one_missed_block_is_read_at_its_own_hash_before_the_head(self):
        B, chain, h, posts = self.run_gap(2)
        self.assertEqual(h.block_files(), [f"dtaostats-{B + i}.json" for i in range(3)])
        # the head; its info, which asks the hash of B+1 too; the info and storage of B+1; the head's storage
        self.assertEqual(len(posts), 5)
        self.assertEqual(asked(posts, "chain_getHeader"), [chain[2]["hash"], chain[1]["hash"]])
        self.assertEqual(storage_hashes(posts), [chain[1]["hash"], chain[2]["hash"]])
        self.assertEqual(h.capture.lines("INFO", "catching up"),
                         [f"catching up: blocks {B + 1} to {B + 1} (1 block) before the head"])
        self.assertEqual(h.capture.lines("WARN"), [])
        for i, calls in ((1, 2), (2, 3)):
            meta = self.meta_of(h, B + i)
            self.assertEqual((meta["native_meter"]["predicted_at"], meta["calls"]), (B + i - 1, calls))
        self.assertEqual(h.latest()["meta"]["native_meter_total"]["blocks"], 2)

    def test_a_head_100_blocks_on_is_reached_through_every_block_in_order(self):
        B, chain, h, posts = self.run_gap(100)
        self.assertEqual(h.block_files(), [f"dtaostats-{B + i}.json" for i in range(101)])
        self.assertEqual(len(posts), 1 + 1 + 99 * 2 + 1)
        self.assertEqual(asked(posts, "chain_getBlockHash"), list(range(B + 1, B + 100)))
        self.assertEqual(asked(posts, "chain_getHeader"), [chain[100]["hash"]] + [b["hash"] for b in chain[1:100]])
        self.assertEqual(storage_hashes(posts), [b["hash"] for b in chain[1:]])
        for i in range(1, 101):
            meta = self.meta_of(h, B + i)
            self.assertEqual((meta["block"], meta["native_meter"]["predicted_at"], meta["calls"]),
                             (B + i, B + i - 1, 2 if i < 100 else 3))
        for i in (1, 50, 99):
            check_file(self, os.path.join(h.out, "blocks", f"dtaostats-{B + i}.json"))
        self.assertEqual(h.latest()["meta"]["native_meter_total"]["blocks"], 100)
        self.assertEqual(len(h.capture.lines("INFO", "catching up: blocks")), 1)
        self.assertEqual(len(h.capture.lines("INFO", "flags=catch_up")), 99)
        self.assertEqual(h.capture.lines("WARN"), [])
        self.assertEqual(h.bin_calls().count("step"), 101)

    def test_a_head_101_blocks_on_is_a_jump_with_one_warning(self):
        B, chain, h, posts = self.run_gap(101)
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json", f"dtaostats-{B + 101}.json"])
        self.assertEqual(len(posts), 3)
        self.assertEqual(h.capture.lines("WARN"), [
            f"gap: blocks {B + 1} to {B + 100} were not read (100 blocks, more than CATCHUP_MAX_BLOCKS=100 behind); "
            f"jumping to block {B + 101}"])
        self.assertEqual(h.capture.lines("INFO", "catching up"), [])
        self.assertNotIn("native_meter", h.latest()["meta"])
        self.assertEqual(h.bin_calls().count("step"), 2)

    def test_a_missed_block_without_a_hash_is_skipped_with_one_warning(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        h = Harness(self, fake_node.chain_from_seed(seed, 3)).start()
        h.at(0)
        del h.node.by_number[B + 1]  # the node no longer gives that block's hash
        before = len(h.node.posts)
        h.at(2)
        posts = h.node.posts[before:]
        # the head; its info (no hash for B+1); three tries of the hash alone; the head's storage
        self.assertEqual(len(posts), 6)
        self.assertEqual(asked(posts, "chain_getBlockHash"), [B + 1] * 4)
        self.assertEqual(h.waits[-2:], [1.0, 2.0])
        self.assertEqual(len(h.capture.lines("WARN", f"the hash of block {B + 1} failed 3 times")), 1)
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json", f"dtaostats-{B + 2}.json"])
        self.assertNotIn("native_meter", h.latest()["meta"])

    def test_a_hash_that_gives_another_block_ends_the_catch_up_with_one_warning(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        chain = fake_node.chain_from_seed(seed, 4)
        h = Harness(self, chain).start()
        h.at(0)
        h.node.by_number[B + 1] = chain[2]  # the node gives block B+2's hash for block B+1
        n = len(h.node.posts)
        h.at(3)
        posts = h.node.posts[n:]
        self.assertEqual(h.capture.lines("WARN"), [f"the hash given for block {B + 1} is block {B + 2}; the catch-up stops"])
        # the head; its info (asking the hash of B+1); the info at that hash; the head's storage
        self.assertEqual(len(posts), 4)
        self.assertEqual(asked(posts, "chain_getHeader"), [chain[3]["hash"], chain[2]["hash"]])
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json", f"dtaostats-{B + 3}.json"])
        self.assertNotIn("native_meter", h.latest()["meta"])  # no meter across the blocks not read
        self.assertEqual(h.bin_calls().count("step"), 2)


LRU_KEY = "0x" + seeder.prefix("System", "LastRuntimeUpgrade").hex()


def lru_value(spec):
    """System.LastRuntimeUpgrade after an upgrade to `spec`: SCALE compact(spec) ++ the spec name."""
    assert 64 <= spec < 1 << 14  # the two-byte compact mode
    name = b"node-subtensor"
    return "0x" + (((spec << 2) | 1).to_bytes(2, "little") + bytes([len(name) << 2]) + name).hex()


def spec_chain(seed, specs):
    """Consecutive blocks that hold the seed's storage, with the given runtime spec versions. As on the chain,
    the first block of a newer spec still names the older one in System.LastRuntimeUpgrade: the new code writes
    its own at the start of the next block."""
    blocks, before = [], specs[0]
    for b, s in zip(fake_node.chain_from_seed(seed, len(specs)), specs):
        b, marker, before = dict(b, spec_version=s), min(before, s), s
        if marker != seed["spec_version"]:
            b["store"] = {**b["store"], LRU_KEY: lru_value(marker)}
        blocks.append(b)
    return blocks


def capture_log():
    capture = Capture()
    loop.log.handlers = [capture]
    loop.log.setLevel(logging.DEBUG)
    loop.log.propagate = False
    return capture





@needs_bin
class OneBlock(unittest.TestCase):
    """loop.py --block N: one named block, its files in a folder of its own, then the end."""

    def one(self, blocks, n, head=None, **kw):
        """(exit code, harness) of a --block n run on these blocks."""
        h = Harness(self, blocks, **kw)
        h.node.head = len(blocks) - 1 if head is None else head
        h.root = h.out
        h.cfg = dataclasses.replace(h.cfg, block=n, out_dir=os.path.join(h.out, f"block-{n}"))
        h.out = h.cfg.out_dir
        h.loop = loop.Loop(h.cfg, transport=fake_node.InProcessTransport(h.node), sleep=h.waits.append)
        self.addCleanup(lambda: h.loop.sims and h.loop.sims.stop())
        return h.loop.run_block(), h

    def test_one_block_is_read_at_its_own_hash_and_written_into_its_own_folder(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        code, h = self.one(fake_node.chain_from_seed(seed, 4), B + 1)
        self.assertEqual((code, h.capture.lines("WARN"), h.capture.lines("ERROR")), (0, [], []))
        path = os.path.join(h.root, f"block-{B + 1}", "dtaostats.json")
        doc, _ = check_file(self, path)
        self.assertEqual((doc["block"], doc["meta"]["stale"]), (B + 1, False))
        self.assertEqual(h.block_files(), [f"dtaostats-{B + 1}.json"])
        self.assertEqual(os.listdir(h.root), [f"block-{B + 1}"])  # nothing where a running service writes
        self.assertEqual(len(h.capture.lines("INFO", f"block {B + 1} is written: {path} (")), 1)
        # the numbers are those the service writes for that block
        s = Harness(self, fake_node.chain_from_seed(seed, 4)).start()
        s.at(1)
        rows = lambda d: {k: v for k, v in d.items() if k.startswith("sn")}  # noqa: E731
        self.assertEqual(rows(s.latest()), rows(doc))

    def test_the_file_of_one_block_carries_the_forecast_from_that_block(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        env = {"SIM_CMD": "", "HORIZONS": "360,720", "FORECAST_STEP": "360"}
        code, h = self.one(fake_node.chain_from_seed(seed, 3), B + 1, env=env)
        self.assertEqual(code, 0)
        doc, _ = check_file(self, os.path.join(h.out, "dtaostats.json"))
        self.assertEqual((doc["meta"]["sim_block"], doc["meta"]["sim_age_blocks"]), (B + 1, 0))
        self.assertEqual(list(doc["sn1"]["sim"]["miners_sell"]), ["b360", "b720"])
        self.assertTrue(os.path.exists(os.path.join(h.out, "dtaostats.csv")))
        self.assertEqual(h.bin_calls().count("simulate"), 2)  # its two scenarios once, and no next forecast

    def test_a_block_of_another_runtime_is_refused_with_one_line_that_names_both(self):
        seed = golden_seed("golden2")
        B, ours = seed["block"], seed["spec_version"]
        code, h = self.one(spec_chain(seed, [ours - 1, ours]), B)
        self.assertEqual(code, loop.EXIT_SETUP)
        self.assertEqual(h.capture.lines("ERROR"), [
            f"STOP OTHER_RULES: block {B} was made by the rules of runtime {ours - 1}, this build holds the rules of "
            f"runtime {ours}; no file is written; fix: use a build of runtime {ours - 1} (an earlier or later commit of "
            f"this repository)"])
        self.assertFalse(os.path.exists(os.path.join(h.out, "dtaostats.json")))
        self.assertEqual(h.block_files(), [])

    def test_a_block_after_the_finalized_head_is_refused(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        code, h = self.one(fake_node.chain_from_seed(seed, 3), B + 2, head=1)
        self.assertEqual(code, loop.EXIT_SETUP)
        self.assertEqual(h.capture.lines("ERROR"), [
            f"STOP BLOCK_NOT_FINAL: block {B + 2} is not final yet: the finalized head is block {B + 1}; fix: ask for a "
            "block up to the finalized head"])

    def test_a_node_that_refuses_ends_the_run_with_one_line_and_no_file(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        for status, fix in ((429, loop.REFUSED_FIX), (403, loop.FORBIDDEN_FIX)):
            with self.subTest(status=status):
                code, h = self.one(fake_node.chain_from_seed(seed, 2), B,
                                   fail=lambda n, post, s=status: (s, b"no") if n >= 5 else None)
                self.assertEqual(code, loop.EXIT_NO_FILE)
                self.assertEqual(h.capture.lines("ERROR"), [
                    f"the node refused requests with HTTP {status}; block {B} is not written; fix: {fix}"])
                self.assertEqual((h.block_files(), h.capture.lines("WARN")), ([], []))

    def test_the_option_names_the_folder_and_takes_a_block_number_only(self):
        cfg = loop.settings(["--block", "9778824"], {"OUT_DIR": "/data"})
        self.assertEqual((cfg.block, cfg.out_dir), (9778824, "/data/block-9778824"))
        self.assertEqual(dataclasses.replace(cfg, block=0, out_dir="/data"), loop.settings([], {"OUT_DIR": "/data"}))
        for bad in ("0", "-5"):
            with self.assertRaisesRegex(config.ConfigError, "--block takes a block number above 0"):
                loop.settings(["--block", bad], {})
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            loop.settings(["--block", "latest"], {})


@needs_bin
class SpecChange(unittest.TestCase):
    """The node moves to another runtime spec than this build's: the loop keeps writing, flags it, and
    runs the step and the simulation with NATIVE_NODE_SPEC set to the node's spec."""

    def mismatch(self, node, build, since, seen=True):
        return {"node_spec": node, "build_spec": build, "since_block": since, "change_seen": seen,
                "fix": loop.spec_fix(node, build)}

    def test_the_test_chain_changes_its_spec_as_the_real_one_does(self):
        seed = golden_seed("golden2")
        ours = seed["spec_version"]
        self.assertEqual(seed["kv"][LRU_KEY], lru_value(ours))  # the encoding above is the chain's
        chain = spec_chain(seed, [ours, ours + 1, ours + 1])
        self.assertEqual([b["spec_version"] for b in chain], [ours, ours + 1, ours + 1])
        self.assertEqual([b["store"][LRU_KEY] for b in chain], [lru_value(ours), lru_value(ours), lru_value(ours + 1)])
        # block 9,781,144 of the main network is such a block: the first of spec 602, its marker still 601
        real = golden_seed("golden602a")
        self.assertEqual((real["spec_version"], real["kv"][LRU_KEY]), (602, lru_value(601)))

    def test_another_spec_keeps_the_files_coming_flagged_and_the_same_spec_again_clears_the_flag(self):
        seed = golden_seed("golden2")
        B, ours = seed["block"], seed["spec_version"]
        other = ours + 1
        chain = spec_chain(seed, [ours, ours, other, other, ours])
        h = Harness(self, chain).start()
        h.at(0)
        h.at(1)
        self.assertNotIn("native_spec_mismatch", h.latest()["meta"])
        code, line = health.check(h.out)
        self.assertEqual(code, 0)
        self.assertNotIn("runtime spec", line)
        # the node moves to another spec: the block is still read, replayed and written, flagged
        path = h.at(2)
        self.assertEqual(os.path.basename(path), f"dtaostats-{B + 2}.json")
        meta = h.latest()["meta"]
        self.assertEqual(meta["native_spec_mismatch"], self.mismatch(other, ours, B + 2))
        self.assertEqual((meta["spec_version"], meta["stale"]), (other, False))
        self.assertNotIn("native_spec_mismatch", meta["native_null_reasons"]["meta"])
        self.assertEqual(meta["native_meter"]["predicted_at"], B + 1)  # the live check goes on across it
        self.assertGreater(len([k for k in h.latest() if k.startswith("sn")]), 0)  # rows, as on any block
        self.assertEqual(h.capture.lines("WARN"), [])
        self.assertEqual(h.capture.lines("ERROR"), [
            f"SPEC_MISMATCH: node spec {other}, build spec {ours} (since block {B + 2}); output continues with the "
            f"spec {ours} rules; fix: tools/upgrade.sh {other}, in the folder of docker-compose.yml"])
        self.assertEqual(len(h.capture.lines("INFO", "flags=spec_mismatch")), 1)
        code, line = health.check(h.out)
        self.assertEqual(code, 0)
        self.assertIn(f"; the node runs runtime spec {other}, since block {B + 2}; this build has spec {ours}; fix: tools/upgrade.sh {other},", line)
        # the same spec on: no second warning, the flag stays, since the first block
        h.at(3)
        self.assertEqual(h.latest()["meta"]["native_spec_mismatch"], self.mismatch(other, ours, B + 2))
        self.assertEqual((len(h.capture.lines("ERROR")), len(h.capture.lines("WARN"))), (1, 0))
        self.assertEqual(len(h.capture.lines("INFO", "flags=spec_mismatch")), 2)
        # the node runs this build's spec again: one INFO line, the flag cleared
        h.at(4)
        self.assertNotIn("native_spec_mismatch", h.latest()["meta"])
        again = h.capture.lines("INFO", "again, this build's")
        self.assertEqual(again, [f"the node runs runtime spec {ours} again, this build's, at block {B + 4} "
                                 f"(it ran spec {other} from block {B + 2})"])
        self.assertEqual(h.block_files(), [f"dtaostats-{B + i}.json" for i in range(5)])
        self.assertEqual(h.bin_calls().count("step"), 5)
        self.assertEqual(h.bin_calls().count("version"), 1)
        self.assertIsNone(h.loop.mismatch)

    def test_the_file_of_the_block_of_the_change_says_so_and_so_does_the_next_check(self):
        seed = golden_seed("golden2")
        B, ours = seed["block"], seed["spec_version"]
        for build in (ours, ours + 1):  # the program of the spec before the change, and that of the one after it
            with self.subTest(build=build):
                set_env(self, LOOP_TEST_SPEC=str(build))
                h = Harness(self, spec_chain(seed, [ours, ours, ours + 1, ours + 1, ours + 1])).start()
                metas = [read_json(h.at(i))["meta"] for i in range(5)]  # no block is left out
                want = {"from_spec": ours, "to_spec": ours + 1, "note": document.CHANGE_NOTE}
                self.assertEqual([m.get("version_change") for m in metas], [None, None, want, None, None])
                self.assertEqual([m.get("native_meter", {}).get("note") for m in metas],
                                 [None, None, None, document.CHANGE_METER_NOTE.format(block=B + 2), None])
                self.assertEqual([("native_spec_mismatch" in m) for m in metas],
                                 [build != ours] * 2 + [build == ours] * 3)
                self.assertEqual((h.bin_calls().count("step"), h.capture.lines("WARN")), (5, []))
                said = h.capture.lines("INFO", "the chain changed from runtime spec")
                self.assertEqual(len(said), 1)
                self.assertTrue(said[0].startswith(f"block {B + 2}: the chain changed from runtime spec {ours} to {ours + 1} "))
                self.assertEqual(len(h.capture.lines("INFO", "version_change")), 1)  # the flag of that block's line

    def test_only_an_older_marker_is_the_block_of_a_change(self):
        def change(raw, spec):
            return document.version_change({"spec_version": spec, "kv": {LRU_KEY: raw}})

        def marker(spec):  # SCALE compact, 1, 2 or 4 bytes, then the spec name
            size, mode = (1, 0) if spec < 64 else (2, 1) if spec < 16384 else (4, 2)
            return "0x" + ((spec << 2) | mode).to_bytes(size, "little").hex() + lru_value(601)[6:]
        self.assertEqual(marker(601), lru_value(601))
        for old, new in ((601, 602), (502, 601), (63, 64), (1, 602), (16383, 16384), (16384, 16385)):
            self.assertEqual(change(marker(old), new), {"from_spec": old, "to_spec": new, "note": document.CHANGE_NOTE})
            self.assertIsNone(change(marker(new), new))
            self.assertIsNone(change(marker(new), old))  # a marker newer than the code is no change of the chain's
        for unread in (None, "0x", "0x02"):
            self.assertIsNone(change(unread, 602))
        self.assertIsNone(document.version_change({"spec_version": 602, "kv": {}}))

    def test_another_spec_at_the_first_block_writes_a_flagged_file(self):
        seed = golden_seed("golden2")
        B, other = seed["block"], seed["spec_version"] + 1
        h = Harness(self, spec_chain(seed, [other])).start()
        path = h.at(0)
        self.assertEqual(os.path.basename(path), f"dtaostats-{B}.json")
        self.assertEqual(h.latest()["meta"]["native_spec_mismatch"], self.mismatch(other, other - 1, B, seen=False))
        code, line = health.check(h.out)
        self.assertEqual(code, 0)  # the block of the change is not known: the service was not there
        self.assertIn(f"; the node runs runtime spec {other}, first seen at block {B}; this build has spec {other - 1}; fix: ", line)
        self.assertEqual(len(h.capture.lines("ERROR", f"(first seen at block {B})")), 1)
        self.assertEqual(h.bin_calls().count("step"), 1)

    def test_a_change_in_the_blocks_that_were_missed_is_first_seen_not_since(self):
        seed = golden_seed("golden2")
        B, ours = seed["block"], seed["spec_version"]
        h = Harness(self, spec_chain(seed, [ours, ours, ours + 1, ours + 1]), env={"CATCHUP_MAX_BLOCKS": "0"}).start()
        h.at(0)
        h.at(3)  # blocks B+1 and B+2 are never read
        self.assertEqual(h.latest()["meta"]["native_spec_mismatch"], self.mismatch(ours + 1, ours, B + 3, seen=False))

    def test_the_step_is_told_the_nodes_spec_only_while_they_differ(self):
        self.assertEqual(loop.node_spec_env({"A": "1", "NATIVE_NODE_SPEC": "7"}, None), {"A": "1"})
        self.assertEqual(loop.node_spec_env({"A": "1"}, 499), {"A": "1", "NATIVE_NODE_SPEC": "499"})
        self.assertEqual(loop.node_spec_env({"NATIVE_NODE_SPEC": "7"}, 499), {"NATIVE_NODE_SPEC": "499"})

    def test_a_new_runtime_that_lacks_or_changed_a_runtime_api_skips_its_blocks_with_a_warning(self):
        seed = golden_seed("golden2")
        B, ours = seed["block"], seed["spec_version"]
        good = fake_node.api_answers()
        emission, prune = seeder.BLOCK_EMISSION_API, seeder.SUBNET_TO_PRUNE_API
        cases = {"no block emission API": ({prune: good[prune]}, [emission]),
                 "no subnet to prune API": ({emission: good[emission]}, [prune]),
                 "neither API": ({}, [emission, prune]),
                 "a changed answer": ({emission: 42, prune: good[prune]}, [emission])}
        for name, (api, named) in cases.items():
            with self.subTest(name):
                chain = spec_chain(seed, [ours, ours + 1, ours + 1])
                for b in chain[1:]:
                    b["api"] = api
                h = Harness(self, chain).start()
                h.at(0)
                latest = os.path.join(h.out, "dtaostats.json")
                with open(latest, "rb") as f:
                    before = f.read()
                n = len(h.node.posts)
                self.assertIsNone(h.at(1))
                # the head, one info post (no retry: the other spec explains the API errors), the storage
                self.assertEqual([[m for m, _ in p][0] for p in h.node.posts[n:]],
                                 ["chain_getFinalizedHead", "chain_getHeader", "state_queryStorageAt"])
                self.assertEqual(h.loop.mismatch, {"spec": ours + 1, "since": B + 1, "seen": True})
                warns = h.capture.lines("WARN")
                self.assertEqual(len(warns), 2, warns)
                self.assertIn(f"block {B + 1}: the node's runtime spec {ours + 1} answers the runtime APIs", warns[0])
                self.assertEqual([x for x in (emission, prune) if x in warns[0]], named)
                self.assertIn(f"block {B + 1} is skipped: ", warns[1])
                with open(latest, "rb") as f:
                    self.assertEqual(f.read(), before)  # kept as it was; the health check sees its age
                errors = h.capture.lines("ERROR")
                self.assertEqual(len(errors), 1, errors)
                self.assertTrue(errors[0].startswith(f"SPEC_MISMATCH: node spec {ours + 1}, build spec {ours} "), errors)
                self.assertIsNone(h.at(2))
                self.assertEqual(len(h.capture.lines("WARN")), 3)  # one more skipped block, no second spec line

    def test_a_runtime_api_error_at_this_builds_spec_is_a_node_error_tried_again(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        chain = fake_node.chain_from_seed(seed, 2)
        chain[1]["api"] = {seeder.SUBNET_TO_PRUNE_API: "0x00"}
        h = Harness(self, chain).start()
        h.at(0)
        n = len(h.node.posts)
        self.assertIsNone(h.at(1))
        self.assertEqual(len(h.node.posts) - n, 4)  # the head, then three tries of the info post
        warns = h.capture.lines("WARN", "failed 3 times")
        self.assertEqual(len(warns), 1)
        self.assertIn(f"the runtime API {seeder.BLOCK_EMISSION_API} at a block of runtime spec {seed['spec_version']}",
                      warns[0])
        self.assertIsNone(h.loop.mismatch)
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json"])

    def test_a_restart_during_another_spec_warns_once_more_and_keeps_writing(self):
        seed = golden_seed("golden2")
        B, ours = seed["block"], seed["spec_version"]
        other = ours + 1
        chain = spec_chain(seed, [ours, other, other])
        h = Harness(self, chain).start()
        h.at(0)
        h.at(1)
        h2 = Harness(self, chain, out=h.out).start()  # a new process on the same output folder
        path = h2.at(2)
        self.assertEqual(os.path.basename(path), f"dtaostats-{B + 2}.json")
        self.assertEqual((len(h2.capture.lines("ERROR", "SPEC_MISMATCH: ")), len(h2.capture.lines("WARN"))), (1, 0))
        self.assertEqual(h2.latest()["meta"]["native_spec_mismatch"], self.mismatch(other, ours, B + 2, seen=False))
        self.assertEqual(health.check(h2.out)[0], 0)

    def test_a_catch_up_goes_on_through_a_spec_change(self):
        seed = golden_seed("golden2")
        B, ours = seed["block"], seed["spec_version"]
        chain = spec_chain(seed, [ours, ours, ours + 1, ours + 1, ours + 1])
        h = Harness(self, chain).start()
        h.at(0)
        h.node.head = 4
        path, _ = h.loop.iterate()
        self.assertEqual(os.path.basename(path), f"dtaostats-{B + 4}.json")
        self.assertEqual(h.block_files(), [f"dtaostats-{B + i}.json" for i in range(5)])
        self.assertEqual((len(h.capture.lines("ERROR", "SPEC_MISMATCH: ")), len(h.capture.lines("WARN"))), (1, 0))
        for i, want in ((1, None), (2, self.mismatch(ours + 1, ours, B + 2)), (4, self.mismatch(ours + 1, ours, B + 2))):
            with open(os.path.join(h.out, "blocks", f"dtaostats-{B + i}.json")) as f:
                self.assertEqual(json.load(f)["meta"].get("native_spec_mismatch"), want, i)

    def test_a_catch_up_goes_on_past_new_spec_blocks_that_lack_the_runtime_apis(self):
        seed = golden_seed("golden2")
        B, ours = seed["block"], seed["spec_version"]
        chain = spec_chain(seed, [ours, ours, ours + 1, ours + 1, ours + 1])
        for b in chain[2:]:
            b["api"] = {}  # the new runtime answers neither runtime API
        h = Harness(self, chain).start()
        h.at(0)
        h.node.head = 4
        path, _ = h.loop.iterate()
        self.assertEqual(os.path.basename(path), f"dtaostats-{B + 1}.json")  # the last file written
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json", f"dtaostats-{B + 1}.json"])
        warns = h.capture.lines("WARN")
        self.assertEqual(len(warns), 4, warns)  # the API line, then blocks B+2, B+3 and the head skipped
        for api in (seeder.BLOCK_EMISSION_API, seeder.SUBNET_TO_PRUNE_API):
            self.assertIn(api, warns[0])
        self.assertEqual(len(h.capture.lines("ERROR", "SPEC_MISMATCH: ")), 1)
        self.assertEqual(len(h.capture.lines("ERROR")), 1)


class Health(unittest.TestCase):
    def setUp(self):
        self.out = tempfile.mkdtemp(prefix="health-test-")
        self.addCleanup(shutil.rmtree, self.out, True)
        self.path = os.path.join(self.out, "dtaostats.json")

    def put(self, text):
        with open(self.path, "w") as f:
            f.write(text)
        return os.stat(self.path).st_mtime

    def test_missing_old_unreadable_and_stale_files_are_unhealthy(self):
        self.assertEqual(health.check(self.out)[0], 1)
        t = self.put(json.dumps({"block": 7, "meta": {"block": 7, "stale": False}}))
        self.assertEqual(health.check(self.out, now=t + 1), (0, "HEALTHY block 7, file 1 s old"))
        self.assertEqual(health.check(self.out, now=t + 299)[0], 0)
        self.assertEqual(health.check(self.out, now=t + 301)[0], 1)
        t = self.put("{not json")
        self.assertEqual(health.check(self.out, now=t)[0], 1)
        t = self.put(json.dumps({"meta": {"stale": True, "stale_since": 9, "stale_reason": "another spec"}}))
        self.assertEqual(health.check(self.out, now=t), (1, "UNHEALTHY stale since block 9: another spec"))

    def test_the_line_names_the_rules_and_the_forecast(self):
        none = {"native_null_reasons": {"meta": {"sim_block": document.NO_SIM}}}  # as the file says it
        for more, words in ((none, "no forecast in the file"),
                            ({"sim_block": 7, "sim_age_blocks": 0}, "forecast from this block"),
                            ({"sim_block": 6, "sim_age_blocks": 1}, "forecast from block 6, 1 block old"),
                            ({"sim_block": 4, "sim_age_blocks": 3}, "forecast from block 4, 3 blocks old"),
                            ({"sim_block": 4, "sim_age_blocks": 3, "forecast": {"mode": "exact"}},
                             "forecast from block 4, 3 blocks old, by the exact engine")):
            t = self.put(json.dumps({"block": 7, "meta": {"block": 7, "stale": False, "spec_version": 601, **more}}))
            self.assertEqual(health.check(self.out, now=t + 2),
                             (0, f"HEALTHY block 7, file 2 s old; {words}; rules of runtime 601"))
        # what validators keep of root's payouts was not known: the line says what the forecast did instead. A true
        # 0 (no validator takes anything) is a number like any other, and a file from before the key says nothing
        for fc, why, words in (({}, {document.KEEP_NOT_KNOWN: "x"}, ", in which root sells its whole payout: no root payout on record can be used"),
                               ({"validators_keep_pct": 10.44}, {}, ""), ({"validators_keep_pct": 0}, {}, ""), ({}, {}, "")):
            t = self.put(json.dumps({"meta": {"block": 7, "sim_block": 6, "sim_age_blocks": 1, "forecast": fc,
                                              "native_null_reasons": {"meta": why}}}))
            self.assertEqual(health.check(self.out, now=t + 2),
                             (0, f"HEALTHY block 7, file 2 s old; forecast from block 6, 1 block old{words}"))

    def test_the_command_reads_the_output_folder_setting(self):
        cmd = [sys.executable, "-I", "-B", os.path.join(LOOP_DIR, "health.py")]
        env = {"OUT_DIR": self.out, "PATH": os.environ.get("PATH", "")}
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual((p.returncode, len(p.stdout.splitlines())), (1, 1))
        self.put(json.dumps({"block": 7, "meta": {"stale": False}}))
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stdout)


class SimResultFile(unittest.TestCase):
    """The running simulation's result file, read as it is rewritten."""

    def runner(self):
        out = tempfile.mkdtemp(prefix="sim-test-")
        self.addCleanup(shutil.rmtree, out, True)
        cfg = config.load({"OUT_DIR": out, "SIM_CMD": "simulate", "HORIZONS": "10,20"})
        runner = simrunner.SimRunner(cfg, [], seeder.DECLS, loop.log)
        os.makedirs(runner.dir)
        path = os.path.join(out, "sim-b5.json")
        runner.run = {"result": path, "t0": runner.clock(), "label": "b5", "block": 5, "seen": None}
        return runner, path

    def test_a_result_read_while_it_is_written_is_read_again_once_whole(self):
        runner, path = self.runner()
        whole = json.dumps({"meta": {"sim_block": 5, "horizons_reached": [10, 20]}, "subnets": {"1": {"none": {
            h: {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5} for h in ("10", "20")}}}}).encode()
        with open(path, "wb") as f:
            f.write(whole[:40])  # half written
        stamp = os.stat(path).st_mtime_ns
        self.assertIsNone(runner._partial())
        self.assertIsNone(runner.current)
        with open(path, "ab") as f:
            f.write(whole[40:])
        os.utime(path, ns=(stamp, stamp))  # the rest written within the same clock tick: the same time
        self.assertEqual(runner._partial(), "updated")
        self.assertEqual((runner.current["sim_block"], runner.current["horizons_reached"]), (5, [10, 20]))
        self.assertIsNone(runner._partial())  # unchanged: not carried again

    def test_a_result_that_grows_between_the_read_and_the_stat_is_read_again(self):
        runner, path = self.runner()
        whole = json.dumps({"meta": {"sim_block": 5, "horizons_reached": [10, 20]}, "subnets": {"1": {"none": {
            h: {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5} for h in ("10", "20")}}}}).encode()
        with open(path, "wb") as f:
            f.write(whole[:40])
        stamp = os.stat(path).st_mtime_ns
        real_fstat = os.fstat

        def grow_then_fstat(fd):  # the writer adds the rest after the read, within the same clock tick
            with open(path, "ab") as f:
                f.write(whole[40:])
            os.utime(path, ns=(stamp, stamp))
            return real_fstat(fd)

        with mock.patch.object(simrunner.os, "fstat", grow_then_fstat):
            self.assertIsNone(runner._partial())  # the 40 bytes read do not parse
        self.assertEqual(os.stat(path).st_size, len(whole))
        self.assertEqual(runner._partial(), "updated")  # the size read (40) is kept, so the whole file is read
        self.assertEqual(runner.current["sim_block"], 5)

    def test_a_checkpoint_holds_the_horizons_reached_and_the_others_are_not_reached_yet(self):
        cell = {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5}
        doc = {"meta": {"complete": False, "sim_block": 5, "horizons": [10]}, "subnets": {"1": {"none": {"10": cell}}}}
        sim = simrunner.parse_result(doc, (10, 20))
        self.assertEqual(sim["horizons_reached"], [10])
        self.assertEqual(sim["subnets"]["1"]["none"], {
            "10": cell, "20": {"alpha_yield_pct": None, "price_drop_pct": None, "reason": "not reached yet"}})
        for bad in ([], [15], [True], None, [10, 30], [10, 20]):  # [10, 20]: it lists 20 but does not hold it
            with self.subTest(horizons=bad), self.assertRaises(simrunner.BadResult):
                simrunner.parse_result(dict(doc, meta=dict(doc["meta"], horizons=bad)), (10, 20))
        whole = {"meta": {"complete": True, "sim_block": 5, "horizons": [10, 20]},
                 "subnets": {"1": {"none": {"10": cell, "20": cell}}}}
        self.assertEqual(simrunner.parse_result(whole, (10, 20))["horizons_reached"], [10, 20])

    def test_the_newest_whole_checkpoint_is_carried_and_a_temporary_name_is_never_read(self):
        runner, path = self.runner()
        out = os.path.dirname(path)
        runner.run["upto"] = [os.path.join(out, f"sim-b5.upto-{h}.json") for h in (20, 10)]
        cell = {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5}

        def put(name, horizons, complete=False):
            doc = {"meta": {"complete": complete, "sim_block": 5, "horizons": horizons},
                   "subnets": {"1": {"none": {str(h): cell for h in horizons}}}}
            with open(os.path.join(out, name), "w") as f:
                json.dump(doc, f)

        self.assertIsNone(runner._partial())  # nothing yet
        put("sim-b5.upto-10.json", [10])
        self.assertEqual(runner._partial(), "updated")
        self.assertEqual(runner.current["horizons_reached"], [10])
        self.assertIsNone(runner._partial())  # the same file: not carried again
        with open(os.path.join(out, "sim-b5.upto-20.json.tmp"), "w") as f:
            f.write('{"meta": {"complete": fal')  # being written under its temporary name
        self.assertIsNone(runner._partial())
        put("sim-b5.upto-20.json", [10, 20])
        self.assertEqual(runner._partial(), "updated")
        self.assertEqual(runner.current["horizons_reached"], [10, 20])
        put("sim-b5.json", [10, 20], complete=True)
        self.assertEqual(runner._partial(), "updated")  # the final file wins over the checkpoints
        self.assertEqual(runner.current["subnets"]["1"]["none"]["20"], cell)

    def test_a_result_whose_sim_block_is_not_a_block_number_is_refused(self):
        by_h = {h: {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5} for h in ("10", "20")}
        for bad in (True, False, -1, 1.5, "5", None):
            with self.subTest(sim_block=bad), self.assertRaises(simrunner.BadResult):
                simrunner.parse_result({"meta": {"sim_block": bad}, "subnets": {"1": {"none": by_h}}}, (10, 20))
        self.assertEqual(simrunner.parse_result({"meta": {"sim_block": 0}, "subnets": {"1": {"none": by_h}}},
                                                (10, 20))["sim_block"], 0)

    def test_rows_drop_a_simulation_older_than_21600_blocks(self):
        sim = {"sim_block": 1000, "subnets": {"1": {"none": {"10": {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5}}}}}
        groups, carried = document.sim_groups(sim, [1, 2], (10,), 1000 + 21_600)
        self.assertTrue(carried)
        self.assertEqual(groups[1]["none"]["b10"], {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5})
        self.assertIsNone(groups[2]["none"]["b10"]["alpha_yield_pct"])
        self.assertEqual(document.sim_groups(sim, [1, 2], (10,), 1000 + 21_601), ({}, False))
        self.assertEqual(document.SIM_STALE_BLOCKS, 21_600)

    def test_a_result_for_another_block_than_the_runs_is_refused(self):
        cell = {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5}
        doc = {"meta": {"complete": False, "sim_block": 6, "horizons": [10]}, "subnets": {"1": {"none": {"10": cell}}}}
        with self.assertRaisesRegex(simrunner.BadResult, "meta.sim_block is 6, not the run's block 5"):
            simrunner.parse_result(doc, (10, 20), 5)
        self.assertEqual(simrunner.parse_result(doc, (10, 20), 6)["sim_block"], 6)
        runner, path = self.runner()
        upto = os.path.join(os.path.dirname(path), "sim-b5.upto-10.json")
        runner.run["upto"] = [upto]
        with open(upto, "w") as f:
            json.dump(doc, f)
        self.assertIsNone(runner._partial())  # sim_block 6 in the run of block 5: not carried
        self.assertIsNone(runner.current)

    def test_meta_horizons_wins_over_horizons_reached_in_a_checkpoint(self):
        cell = {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5}
        doc = {"meta": {"complete": False, "sim_block": 5, "horizons": [10], "horizons_reached": [10, 20]},
               "subnets": {"1": {"none": {"10": cell, "20": cell}}}}
        sim = simrunner.parse_result(doc, (10, 20))
        self.assertEqual(sim["horizons_reached"], [10])
        self.assertEqual(sim["subnets"]["1"]["none"]["20"]["reason"], "not reached yet")

    def test_a_checkpoints_pending_checks_are_kept_and_only_from_a_checkpoint(self):
        cell = {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5}
        doc = {"meta": {"complete": False, "sim_block": 5, "horizons": [10]}, "subnets": {"1": {"none": {"10": cell}}}}
        self.assertNotIn("run_checks_pending", simrunner.parse_result(doc, (10, 20)))  # an older simulate
        names = ["drains_vs_epochs", "bucket_conservation"]
        with_checks = dict(doc, meta=dict(doc["meta"], run_checks_pending=names))
        self.assertEqual(simrunner.parse_result(with_checks, (10, 20))["run_checks_pending"], names)
        for bad in ("drains_vs_epochs", [1], [""], {"a": 1}):
            with self.subTest(run_checks_pending=bad), self.assertRaises(simrunner.BadResult):
                simrunner.parse_result(dict(doc, meta=dict(doc["meta"], run_checks_pending=bad)), (10, 20))
        whole = {"meta": {"complete": True, "sim_block": 5, "horizons": [10, 20], "run_checks_pending": names},
                 "subnets": {"1": {"none": {"10": cell, "20": cell}}}}
        self.assertNotIn("run_checks_pending", simrunner.parse_result(whole, (10, 20)))

    def test_a_final_file_is_complete_only_when_its_meta_says_so(self):
        cell = {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5}
        whole = {"meta": {"complete": True, "sim_block": 5, "horizons": [10, 20]},
                 "subnets": {"1": {"none": {"10": cell, "20": cell}}}}
        self.assertEqual(simrunner.parse_result(whole, (10, 20), 5, complete=True)["horizons_reached"], [10, 20])
        for bad in (False, "absent", "true", 1, None):
            meta = {k: v for k, v in whole["meta"].items() if k != "complete"}
            if bad != "absent":
                meta["complete"] = bad
            doc = dict(whole, meta=meta)
            with self.subTest(complete=bad):
                with self.assertRaisesRegex(simrunner.BadResult, "^not complete: its meta.complete is not true$"):
                    simrunner.parse_result(doc, (10, 20), 5, complete=True)
                # read while the run goes on, the same file is carried (as not complete)
                self.assertEqual(simrunner.parse_result(doc, (10, 20), 5)["horizons_reached"], [10, 20])

    def test_only_a_saved_result_marked_complete_is_loaded(self):
        runner, _ = self.runner()
        cell = {"alpha_yield_pct": 1.0, "price_drop_pct": None, "reason": "r"}
        sim = {"sim_block": 5, "sim_s": 1.5, "label": "b5", "horizons_reached": [10, 20],
               "subnets": {"1": {"none": {"10": cell, "20": cell}}}}
        runner._save(sim)
        path = os.path.join(runner.dir, simrunner.LATEST)
        saved = read_json(path)
        self.assertIs(saved["complete"], True)
        loaded = runner.load()
        self.assertEqual((loaded["sim_block"], loaded["subnets"], loaded["complete"]), (5, sim["subnets"], True))
        self.assertIs(runner.current, loaded)
        # a file not marked complete (one an older build saved, partial results included) is not loaded
        for bad in (False, "absent", "true", 1, None):
            doc = {k: v for k, v in saved.items() if k != "complete"}
            if bad != "absent":
                doc["complete"] = bad
            with open(path, "w") as f:
                json.dump(doc, f)
            runner.current = None
            with self.subTest(complete=bad):
                with self.assertLogs(loop.log, "WARNING") as logs:
                    self.assertIsNone(runner.load())
                self.assertIn("not complete: its meta.complete is not true", logs.output[0])
                self.assertIsNone(runner.current)
        for bad in ([], "x", 5):  # not an object: refused with one line, not a crash at start
            with open(path, "w") as f:
                json.dump(bad, f)
            with self.subTest(saved=bad):
                with self.assertLogs(loop.log, "WARNING") as logs:
                    self.assertIsNone(runner.load())
                self.assertIn("it is not a JSON object", logs.output[0])

    def test_no_checkpoint_is_read_while_a_complete_result_is_held_and_none_is_saved(self):
        runner, path = self.runner()
        upto = os.path.join(os.path.dirname(path), "sim-b5.upto-10.json")
        runner.run["upto"] = [upto]
        cell = {"alpha_yield_pct": 1.0, "price_drop_pct": 0.5}
        with open(upto, "w") as f:
            json.dump({"meta": {"complete": False, "sim_block": 5, "horizons": [10]},
                       "subnets": {"1": {"none": {"10": cell}}}}, f)
        held = {"sim_block": 1, "subnets": {}, "horizons_reached": [10, 20], "complete": True}
        runner.current = held
        self.assertIsNone(runner._partial())
        self.assertIs(runner.current, held)
        runner.current = None  # a cold start: the checkpoint is carried, not saved
        self.assertEqual(runner._partial(), "updated")
        self.assertEqual((runner.current["horizons_reached"], runner.current["complete"]), ([10], False))
        self.assertFalse(os.path.exists(os.path.join(runner.dir, simrunner.LATEST)))


@needs_bin
class NodeErrors(unittest.TestCase):
    def test_a_refusal_stops_reading_for_good_and_marks_the_latest_file_stale_without_exiting(self):
        for status in (403, 429):
            with self.subTest(status=status):
                seed = golden_seed("golden2")
                B = seed["block"]
                # posts 1-3 read block B; 4 the head again (no new block; a wait, and the head steps on);
                # 5 the head; 6 the info of B+1: refused, and so is any later post
                h = Harness(self, fake_node.chain_from_seed(seed, 3),
                            fail=lambda n, post, s=status: (s, b"too many requests") if n >= 6 else None)
                after = []

                def sleep(s):
                    h.waits.append(s)
                    h.node.head += 1
                    if h.loop.refused is not None:
                        after.append(s)
                    if len(after) == 4 or len(h.waits) >= 30:  # bounded: a loop that retries cannot hang
                        h.loop.request_stop()

                h.loop.sleep = sleep
                self.assertEqual(h.loop.run(), loop.EXIT_STOPPED)  # it ran on until the stop signal
                self.assertEqual(len(h.node.posts), 6)
                self.assertEqual(after, [3.0] * 4)  # four more polls, with no node call
                fix = {403: loop.FORBIDDEN_FIX, 429: loop.REFUSED_FIX}[status]
                self.assertEqual(h.capture.lines("ERROR"), [
                    f"the node refused requests with HTTP {status}; reading has stopped; {fix}, then restart "
                    f"(NODE_URL={config.redact(h.cfg.node_url)})"])
                doc, _ = check_file(self, os.path.join(h.out, "dtaostats.json"))
                meta = doc["meta"]
                self.assertEqual((meta["stale"], meta["stale_since"], meta["stale_fix"], meta["stale_reason"]),
                                 (True, B + 1, f"{fix}, then restart this process",
                                  f"the node refused requests with HTTP {status}; reading has stopped"))
                self.assertEqual((doc["block"], len([k for k in doc if k.startswith("sn")])), (B, 128))
                self.assertEqual(h.block_files(), [f"dtaostats-{B}.json"])
                p = subprocess.run([sys.executable, "-I", "-B", os.path.join(LOOP_DIR, "health.py")],
                                   env={"OUT_DIR": h.out, "PATH": os.environ.get("PATH", "")},
                                   capture_output=True, text=True, timeout=30)
                self.assertEqual(p.returncode, 1, p.stdout)
                self.assertIn(f"HTTP {status}", p.stdout)

    def test_the_fix_of_a_refusal_names_the_node_flag_for_403_and_the_rate_limit_for_the_rest(self):
        said = {status: loop.refused_fix(seeder.NodeRefused(status, None)) for status in (403, 429)}
        said[200] = loop.refused_fix(seeder.NodeRefused(200, None, "work rate limit exceeded"))
        self.assertEqual(said, {
            403: "if the node is yours, start it with --rpc-cors=all too (without that flag a subtensor node takes "
                 "only requests addressed to localhost)",
            429: "check the node's rate limit", 200: "check the node's rate limit"})

    def test_a_refusal_during_a_catch_up_ends_it_at_once(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        # 1-3 block B; 4 the head (B+3); 5 its info; 6 the info of B+1; 7 the storage of B+1: refused
        h = Harness(self, fake_node.chain_from_seed(seed, 4),
                    fail=lambda n, post: (429, b"too many requests") if n >= 7 else None).start()
        h.at(0)
        for _ in range(3):
            self.assertIsNone(h.at(3))
        self.assertEqual(len(h.node.posts), 7)
        meta = h.latest()["meta"]
        self.assertEqual((meta["stale"], meta["stale_since"], meta["block"]), (True, B + 1, B))
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json"])
        self.assertEqual(health.check(h.out)[0], 1)
        self.assertEqual(len(h.capture.lines("ERROR", "HTTP 429")), 1)

    def test_an_rpc_error_that_names_a_rate_limit_is_a_refusal_too(self):
        # 12-22: a public archive node answered an old-block read with HTTP 200 and the RPC error -32004
        # "Historical work rate limit exceeded". Up to commit 35 the loop tried the block twice more and went on.
        limit = {"code": -32004, "message": "Historical work rate limit exceeded"}
        said = "RPC error on state_queryStorageAt: code -32004 Historical work rate limit exceeded"
        seed = golden_seed("golden2")
        B = seed["block"]
        # 1-3 block B; 4 the head (B+3); 5 its info; 6 the info of B+1; 7 the storage of B+1: the rate limit
        h = Harness(self, fake_node.chain_from_seed(seed, 4),
                    fail=lambda n, post: (200, json.dumps({"jsonrpc": "2.0", "id": 0, "error": limit}).encode())
                    if n >= 7 else None).start()
        h.at(0)
        for _ in range(3):
            self.assertIsNone(h.at(3))
        self.assertEqual(len(h.node.posts), 7)  # no second try, and no later block
        meta = h.latest()["meta"]
        self.assertEqual((meta["stale"], meta["stale_since"], meta["block"]), (True, B + 1, B))
        self.assertEqual(meta["stale_reason"], f"the node refused requests with an RPC error that names a rate limit "
                                               f"({said}); reading has stopped")
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json"])
        self.assertEqual(health.check(h.out)[0], 1)
        self.assertEqual(len(h.capture.lines("ERROR", "rate limit")), 1)

    def test_a_rate_limit_answer_never_stands_in_for_a_value(self):
        # one request of a batch answered with the rate limit: a refusal even where an error answer is tolerated
        # (the two runtime API calls of the info post), so it can never be read as "no value"
        limit = {"code": -32004, "message": "Historical work rate limit exceeded"}
        other = {"code": -32000, "message": "Client error: Execution failed: the function is not there"}

        class Answers:
            def __init__(self, error):
                self.error = error

            def post(self, body):
                reqs = json.loads(body)
                out = [{"jsonrpc": "2.0", "id": r["id"], "result": "0x00"} for r in reqs]
                out[1] = {"jsonrpc": "2.0", "id": 1, "error": self.error}
                return 200, json.dumps(out).encode()

        calls = [("state_call", ["a", "0x"]), ("state_call", ["b", "0x"])]
        rpc = seeder.Rpc(Answers(other), 0, 30, 32)
        got = rpc.batch(calls, tolerate=(1,))
        self.assertEqual(got[0], "0x00")
        self.assertIsInstance(got[1], seeder.RpcFailure)  # another error stays tolerated there
        for tolerate in ((1,), ()):
            rpc = seeder.Rpc(Answers(limit), 0, 30, 32)
            with self.assertRaises(seeder.NodeRefused) as cm:
                rpc.batch(calls, tolerate=tolerate)
            self.assertEqual(cm.exception.status, 200)
            self.assertIn("rate limit", cm.exception.what)
        self.assertNotIsInstance(seeder.rpc_error("RPC error on x: -32004 Historical work rate limit exceeded"),
                                 seeder.NodeError)  # not a fault to retry
        self.assertIsInstance(seeder.rpc_error("RPC error on x: -32000 State already discarded"), seeder.BlockMissing)
        self.assertEqual(seeder.NodeRefused(429, "m").what, "HTTP 429")

    def test_a_refusal_before_any_file_writes_nothing_and_the_health_check_fails(self):
        h = Harness(self, [fake_node.block_from_seed(golden_seed("golden2"))],
                    fail=lambda n, post: (403, b"forbidden")).start()
        for _ in range(3):
            self.assertIsNone(h.at(0))
        self.assertEqual(len(h.node.posts), 1)
        self.assertFalse(os.path.exists(os.path.join(h.out, "dtaostats.json")))
        self.assertEqual(health.check(h.out)[0], 1)
        self.assertEqual((len(h.capture.lines("ERROR", "HTTP 403")), len(h.capture.lines("WARN", "no readable"))),
                         (1, 1))

    def test_a_failed_stale_mark_after_a_refusal_gives_one_warning_and_no_crash(self):
        seed = golden_seed("golden2")
        # posts 1-3 read block B; post 4, the next head, is refused
        h = Harness(self, fake_node.chain_from_seed(seed, 2),
                    fail=lambda n, post: (429, b"too many requests") if n >= 4 else None).start()
        h.at(0)
        with mock.patch.object(document, "replace_file", side_effect=OSError(28, "No space left on device")):
            self.assertIsNone(h.at(1))
        self.assertEqual(len(h.capture.lines("ERROR", "HTTP 429")), 1)
        self.assertEqual(len(h.capture.lines("WARN", "could not be marked stale")), 1)
        self.assertIsNotNone(h.loop.refused)
        self.assertFalse(h.latest()["meta"]["stale"])  # the file is as it was
        self.assertIsNone(h.at(1))
        self.assertEqual(len(h.node.posts), 4)

    def test_another_error_is_tried_again_at_the_same_hash(self):
        h = Harness(self, [fake_node.block_from_seed(golden_seed("golden2"))],
                    fail=lambda n, post: (500, b"busy") if n == 3 else None).start()
        self.assertIsNotNone(h.at(0))
        self.assertEqual(len(h.node.posts), 4)
        self.assertEqual(h.node.posts[2], h.node.posts[3])
        self.assertEqual(h.waits, [1.0])
        self.assertEqual(len(h.capture.lines("WARN", "try 2 of 3")), 1)
        self.assertEqual(h.latest()["meta"]["calls"], 4)

    def test_a_block_is_skipped_after_three_failed_tries(self):
        h = Harness(self, [fake_node.block_from_seed(golden_seed("golden2"))],
                    fail=lambda n, post: (500, b"busy") if n >= 3 else None).start()
        self.assertIsNone(h.at(0))
        self.assertEqual((len(h.node.posts), h.waits), (5, [1.0, 2.0]))
        self.assertEqual(len(h.capture.lines("WARN", "failed 3 times")), 1)
        self.assertFalse(os.path.exists(os.path.join(h.out, "dtaostats.json")))
        self.assertIsNone(h.at(0))  # the same head: not read again
        self.assertEqual(len(h.node.posts), 6)

    def test_an_outage_after_a_served_block_backs_off_to_the_cap_and_never_stops(self):
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 2))
        switch = Switch(fake_node.InProcessTransport(h.node))
        h.loop.rpc.transport = h.loop.transport = h.loop.primary = switch
        waits = []

        def sleep(s):
            waits.append(s)
            switch.down = True  # the node goes away after the first block
            if len(waits) == 10:
                h.loop.request_stop()

        h.loop.sleep = sleep
        self.assertEqual(h.loop.run(), loop.EXIT_STOPPED)
        self.assertEqual(waits, [3.0, 1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0, 60.0])
        self.assertEqual(len(h.capture.lines("WARN", "NODE_UNREACHABLE: ")), 1)
        self.assertEqual(len(h.capture.lines("WARN")), 1)
        self.assertEqual(len(h.capture.lines("INFO", "stopped by a signal")), 1)


class NoNode:
    """A transport with no node behind it: every post gets no answer. Counts the posts."""

    def __init__(self):
        self.posts = 0

    def post(self, body):
        self.posts += 1
        raise seeder.NodeUnreachable("connection refused")


class Switch:
    """A transport that gives no answer while `down` is set, and passes each post on otherwise."""

    def __init__(self, inner):
        self.inner, self.down = inner, False

    def post(self, body):
        if self.down:
            raise seeder.NodeUnreachable("connection refused")
        return self.inner.post(body)


class StepClock:
    """A monotonic clock that only its own sleep moves on; records the waits."""

    def __init__(self):
        self.t, self.sleeps = 1000.0, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def discarded_storage(at):
    """A FakeNode fail hook: a storage read at a block hash for which at(hash) is true gets the answer of a
    node that no longer holds that state (a pruned node), in substrate's words."""
    def fail(n, post):
        if post and post[0][0] == "state_queryStorageAt" and at(post[0][1][1]):
            msg = "Client error: UnknownBlock: State already discarded for " + post[0][1][1]
            return 200, json.dumps({"jsonrpc": "2.0", "id": 0, "error": {"code": 4003, "message": msg}}).encode()
        return None
    return fail


def other_host_url():
    """A node URL that is not on loopback (built from parts: no address in this file)."""
    return "http" + ":" + "//" + "node.invalid:9944"


class SetupFaults(unittest.TestCase):
    """B2 (must f): a fault at start that the run cannot get past = one "ERROR STOP <CODE>: <what>; fix:
    <how>" line and exit EXIT_SETUP; after the first served block, WARN lines and never a stop."""

    GRACE_WAITS = [1.0, 2.0, 4.0, 8.0, 16.0, 29.0]  # the backoff, cut at 60 s from start

    def test_no_node_at_start_stops_within_the_grace_with_one_line_and_exit_2(self):
        clock, gateway = StepClock(), NoNode()
        h = Harness(self, [], env={"NODE_URL": other_host_url()}, transport=NoNode(), fallback=gateway, clock=clock)
        self.assertIsNone(h.loop.fallback)  # not loopback: no second address
        self.assertEqual(h.loop.run(), loop.EXIT_SETUP)
        self.assertEqual(h.capture.lines("ERROR"), [
            f"STOP NODE_UNREACHABLE: {config.redact(h.cfg.node_url)} gave no answer in 60 s (connection refused); "
            f"fix: {loop.NODE_FIX}"])
        self.assertEqual(h.capture.lines("WARN"), [])
        self.assertEqual(clock.sleeps, self.GRACE_WAITS)
        self.assertEqual((h.loop.primary.posts, gateway.posts), (7, 0))
        self.assertFalse(os.path.exists(os.path.join(h.out, "dtaostats.json")))

    def test_a_node_url_with_a_user_password_query_and_fragment_shows_none_of_them_in_any_log_line(self):
        # c6: NODE_URL may carry credentials. config keeps them for the posts; every log line names the node by
        # config.redact (scheme, host, port, path). The start line and the STOP line are both checked here.
        sep = ":" + "//"
        url = "http" + sep + "c6user:c6secret@node.invalid:9944/rpc?token=c6token#c6frag"
        self.assertEqual(config.load({"NODE_URL": url}).node_url, url)  # kept for the posts
        self.assertEqual(config.redact(url), "http" + sep + "node.invalid:9944/rpc")
        h = Harness(self, [], env={"NODE_URL": url}, transport=NoNode(), fallback=NoNode(), clock=StepClock())
        self.assertEqual(h.loop.run(), loop.EXIT_SETUP)
        self.assertEqual(h.capture.lines("ERROR"), [
            f"STOP NODE_UNREACHABLE: {'http' + sep + 'node.invalid:9944/rpc'} gave no answer in 60 s (connection "
            f"refused); fix: {loop.NODE_FIX}"])
        self.assertEqual(len(h.capture.lines("INFO", f"node={'http' + sep + 'node.invalid:9944/rpc'} ")), 1)
        lines = [m for _, m in h.capture.records]
        for part in ("c6user", "c6secret", "c6token", "c6frag"):
            self.assertEqual([m for m in lines if part in m], [], part)

    def test_a_loopback_url_that_answers_is_used_and_the_docker_host_is_never_asked(self):
        gateway = NoNode()
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 2), env={"NODE_URL": local_url(9944)},
                    fallback=gateway).start()
        self.assertIsNotNone(h.loop.fallback)
        h.at(0)
        h.at(1)
        self.assertTrue(h.loop.served)  # the seeds were read (the step needs no node)
        self.assertEqual(gateway.posts, 0)
        self.assertEqual(h.capture.lines("INFO", "the node answers at"), [
            f"the node answers at {config.redact(h.cfg.node_url)}; that address is used from now on"])

    def test_a_silent_loopback_url_falls_back_to_the_docker_host_with_one_info_line(self):
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 2), env={"NODE_URL": local_url(9944)},
                    transport=NoNode())
        h.loop.fallback = fake_node.InProcessTransport(h.node)
        h.start()
        h.at(0)
        h.at(1)  # stays on the address that answered
        self.assertTrue(h.loop.served)
        gw = config.redact(config.gateway_url(h.cfg.node_url))
        self.assertEqual(urllib.parse.urlsplit(gw).hostname, "host.docker.internal")
        self.assertEqual(urllib.parse.urlsplit(gw).port, 9944)
        self.assertEqual(h.capture.lines("INFO", "the node answers at"),
                         [f"the node answers at {gw}; that address is used from now on"])
        self.assertEqual((h.loop.endpoint, h.loop.primary.posts), (gw, 1))
        self.assertEqual([m for _, m in h.capture.records if "NODE_UNREACHABLE" in m or "STOP" in m], [])

    def test_a_silent_loopback_url_and_a_silent_docker_host_stop_with_one_line_naming_both(self):
        clock, gateway = StepClock(), NoNode()
        h = Harness(self, [], env={"NODE_URL": local_url(9944)}, transport=NoNode(), fallback=gateway, clock=clock)
        self.assertEqual(h.loop.run(), loop.EXIT_SETUP)
        url, gw = config.redact(h.cfg.node_url), config.redact(config.gateway_url(h.cfg.node_url))
        self.assertEqual(h.capture.lines("ERROR"), [
            f"STOP NODE_UNREACHABLE: {url} and {gw} do not answer in 60 s (connection refused; {gw}: connection "
            "refused); fix: the node must listen beyond 127.0.0.1 (subtensor --rpc-external) and the firewall must "
            "let the docker bridge reach port 9944"])
        self.assertEqual(clock.sleeps, self.GRACE_WAITS)
        self.assertEqual((h.loop.primary.posts, gateway.posts), (7, 7))

    def test_every_loopback_form_has_the_docker_host_form_and_no_other_host_has_one(self):
        for given in ("0:9944", "0.0.0.0:9944", "localhost:9955", local_url(9944), "ws" + ":" + "//" + "[::1]:9944"):
            with self.subTest(given=given):
                u = urllib.parse.urlsplit(config.gateway_url(config.load({"NODE_URL": given}).node_url))
                self.assertEqual((u.hostname, u.port), ("host.docker.internal", int(given.rsplit(":", 1)[1])))
        self.assertIsNone(config.gateway_url(config.load({"NODE_URL": other_host_url()}).node_url))
        self.assertIsNone(config.gateway_url(config.DEFAULT_NODE_URL))

    def test_an_outage_after_a_served_block_gives_one_warn_one_info_on_return_and_no_exit(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        h = Harness(self, fake_node.chain_from_seed(seed, 3))
        url = config.redact(h.cfg.node_url)
        switch = Switch(fake_node.InProcessTransport(h.node))
        h.loop.rpc.transport = h.loop.transport = h.loop.primary = switch
        h.start()
        with mock.patch.object(h.loop, "_mark_stale") as stale:  # the file side: the needs_bin test below
            h.at(0)
            self.assertEqual((h.loop.served, h.loop.last_block), (True, B))
            switch.down = True
            for _ in range(3):
                self.assertIsNone(h.at(1))
            self.assertEqual(h.capture.lines("WARN", "NODE_UNREACHABLE"), [
                f"NODE_UNREACHABLE: {url} lost after block {B} (connection refused); retrying with a backoff of at "
                "most 60 s"])
            self.assertEqual(stale.call_args_list, [
                mock.call(f"the node at {url} gives no usable answer after block {B}", loop.NODE_FIX)])
            self.assertEqual(h.loop.backoff, 4.0)
            switch.down = False
            h.at(1)
            back = h.capture.lines("INFO", "NODE_BACK")
            self.assertEqual(len(back), 1, back)
            self.assertTrue(back[0].startswith(f"NODE_BACK at block {B + 1} (lost after block {B}, for "), back)
            h.at(2)
        self.assertEqual((len(h.capture.lines("WARN", "NODE_UNREACHABLE")), len(h.capture.lines("INFO", "NODE_BACK"))),
                         (1, 1))
        self.assertEqual((h.capture.lines("ERROR"), h.loop.last_block, stale.call_count), ([], B + 2, 1))

    @needs_bin
    def test_a_lost_node_marks_the_latest_file_stale_and_the_next_block_clears_it(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        h = Harness(self, fake_node.chain_from_seed(seed, 2))
        switch = Switch(fake_node.InProcessTransport(h.node))
        h.loop.rpc.transport = h.loop.transport = h.loop.primary = switch
        h.start()
        self.assertIsNotNone(h.at(0))
        switch.down = True
        self.assertIsNone(h.at(1))
        meta = h.latest()["meta"]
        self.assertEqual((meta["stale"], meta["stale_since"], meta["stale_fix"]), (True, B + 1, loop.NODE_FIX))
        self.assertEqual(health.check(h.out)[0], 1)
        switch.down = False
        self.assertIsNotNone(h.at(1))
        self.assertFalse(h.latest()["meta"]["stale"])
        self.assertEqual(health.check(h.out)[0], 0)
        self.assertEqual((len(h.capture.lines("WARN")), h.capture.lines("ERROR")), (1, []))
        self.assertEqual(len(h.capture.lines("INFO", "NODE_BACK")), 1)

    def test_a_first_block_the_node_does_not_serve_stops_with_one_line_and_exit_2(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        h = Harness(self, fake_node.chain_from_seed(seed, 2), fail=discarded_storage(lambda at: True))
        self.assertEqual(h.loop.run(), loop.EXIT_SETUP)
        errors = h.capture.lines("ERROR")
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(errors[0].startswith(
            f"STOP MISSING_BLOCK: block {B} is not served by {config.redact(h.cfg.node_url)} (RPC error on "
            "state_queryStorageAt: code 4003 Client error: UnknownBlock: State already discarded for "), errors[0])
        self.assertTrue(errors[0].endswith(f"); fix: {loop.MISSING_FIX}"), errors[0])
        self.assertEqual((h.waits, h.capture.lines("WARN")), ([1.0, 2.0], []))
        self.assertFalse(os.path.exists(os.path.join(h.out, "dtaostats.json")))

    def test_a_block_the_node_no_longer_serves_later_is_one_warn_a_skip_and_a_count(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        chain = fake_node.chain_from_seed(seed, 3)
        gone = chain[1]["hash"]
        h = Harness(self, chain, fail=discarded_storage(lambda at: at == gone)).start()
        h.at(0)
        self.assertTrue(h.loop.served)
        self.assertIsNone(h.at(1))
        warns = h.capture.lines("WARN", "MISSING_BLOCK")
        self.assertEqual(len(warns), 1, warns)
        self.assertTrue(warns[0].startswith(
            f"MISSING_BLOCK: block {B + 1} skipped after 3 tries (RPC error on state_queryStorageAt: "), warns[0])
        self.assertTrue(warns[0].endswith("; 1 skipped since start"), warns[0])
        self.assertEqual(h.waits[-2:], [1.0, 2.0])
        self.assertEqual((h.loop.missing_skipped, h.capture.lines("ERROR"), h.capture.lines("WARN", "try ")), (1, [], []))
        h.at(2)  # the run goes on: the next block's seed is read
        self.assertEqual((h.loop.last_block, h.loop.missing_skipped), (B + 2, 1))
        self.assertTrue([p for p in h.node.posts if p[0][0] == "state_queryStorageAt" and p[0][1][1] == chain[2]["hash"]])

    @needs_bin
    def test_a_block_the_node_no_longer_serves_is_left_out_of_the_files(self):
        seed = golden_seed("golden2")
        B = seed["block"]
        chain = fake_node.chain_from_seed(seed, 3)
        gone = chain[1]["hash"]
        h = Harness(self, chain, fail=discarded_storage(lambda at: at == gone)).start()
        self.assertIsNotNone(h.at(0))
        self.assertIsNone(h.at(1))
        self.assertIsNotNone(h.at(2))
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json", f"dtaostats-{B + 2}.json"])
        self.assertEqual((len(h.capture.lines("WARN", "MISSING_BLOCK: ")), len(h.capture.lines("WARN"))), (1, 1))
        self.assertEqual(h.capture.lines("ERROR"), [])

    @needs_bin
    def test_a_good_node_gives_no_error_and_no_warning_line(self):
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 3)).start()
        for i in range(3):
            self.assertIsNotNone(h.at(i))
        self.assertEqual((h.capture.lines("ERROR"), h.capture.lines("WARN")), ([], []))

    def test_an_out_dir_that_cannot_be_made_stops_at_start_before_any_node_call(self):
        d = tempfile.mkdtemp(prefix="loop-test-")
        self.addCleanup(shutil.rmtree, d, True)
        blocker = os.path.join(d, "a-file")
        with open(blocker, "w") as f:
            f.write("x")
        out = os.path.join(blocker, "out")
        h = Harness(self, [], out=out, transport=NoNode())
        self.assertEqual(h.loop.run(), loop.EXIT_SETUP)
        errors = h.capture.lines("ERROR")
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(errors[0].startswith(f"STOP DATA_NOT_WRITABLE: {out} cannot be written by uid "), errors[0])
        self.assertTrue(errors[0].endswith(f"; fix: {loop.DATA_FIX}"), errors[0])
        self.assertEqual(h.loop.primary.posts, 0)

    def test_an_out_dir_that_takes_no_new_file_stops_at_start(self):
        h = Harness(self, [], transport=NoNode())
        with mock.patch.object(loop.tempfile, "mkstemp", side_effect=PermissionError(13, "Permission denied")):
            self.assertEqual(h.loop.run(), loop.EXIT_SETUP)
        errors = h.capture.lines("ERROR")
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(errors[0].startswith(f"STOP DATA_NOT_WRITABLE: {h.out} cannot be written by uid "), errors[0])
        self.assertIn(" (Permission denied); fix: ", errors[0])
        self.assertEqual(h.loop.primary.posts, 0)

    def test_spec_mismatch_is_one_error_line_per_new_node_spec_and_never_a_stop(self):
        h = Harness(self, [])
        h.loop.spec = 497
        flags = []
        for theirs, block in ((498, 10), (498, 11), (499, 12)):
            h.loop._check_spec({"block": block, "spec_version": theirs}, flags)
        fix = "tools/upgrade.sh {n}, in the folder of docker-compose.yml"
        line = ("SPEC_MISMATCH: node spec {n}, build spec 497 ({s} block {b}); output continues with the spec 497 "
                "rules; fix: " + fix)
        self.assertEqual(h.capture.lines("ERROR"), [line.format(n=498, s="first seen at", b=10),
                                                    line.format(n=499, s="since", b=12)])
        self.assertEqual(h.loop._mismatch_meta(), {"node_spec": 499, "build_spec": 497, "since_block": 12,
                                                   "change_seen": True, "fix": fix.format(n=499)})
        self.assertTrue(loop.spec_fix(496, 497).startswith("none needed: this build is ahead"))
        h.loop._check_spec({"block": 13, "spec_version": 497}, flags)
        self.assertEqual(flags, ["spec_mismatch"] * 3)
        self.assertEqual((h.capture.lines("WARN"), len(h.capture.lines("INFO", "again, this build's"))), ([], 1))
        self.assertIsNone(h.loop._mismatch_meta())

    def test_the_nodes_words_for_a_block_it_does_not_serve_are_block_missing_and_no_others(self):
        for text, missing in (("RPC error on chain_getHeader: code -32000 Unknown block", True),
                              ("code 4003 Client error: UnknownBlock: State already discarded for 0x12", True),
                              ("code 4003 Client error: Header was not found in the database", True),
                              ("code -32601 Method not found", False), ("the runtime has no such API", False),
                              ("code -32602 Invalid params", False), ("HTTP 500 on chain_getHeader", False)):
            with self.subTest(text=text):
                e = seeder.rpc_error(text)
                self.assertIsInstance(e, seeder.NodeError)
                self.assertEqual(isinstance(e, seeder.BlockMissing), missing)


# The main network's two dividend maps as the recording rec2b read them (recording 0beb5fdbb99c, recpages out
# 711185f147c7: 30 blocks from 9702809, the same on each; the probe rec2a had 9095 and 6335), and the most posts
# one block took (calls= on every INFO line: rec2a loop log 4edfe92274c3, 6 blocks; rec2b loop log
# 676b50723cd5, 30 blocks). config.py's MAX_CALLS_PER_BLOCK default is the most x 2, rounded up to the next 10.
REC_DIVIDEND_KEYS = {"AlphaDividendsPerSubnet": 9096, "RootAlphaDividendsPerSubnet": 6334}
REC_MOST_CALLS = {"rec2a": 14, "rec2b": 14}
OLD_MAX_CALLS_PER_BLOCK = 10  # the default up to commit 22: it skipped every block of today's chain


def with_dividend_maps(seed, sizes):
    """The seed with sizes[item] keys in each dividend map, as the chain keys them (netuid Identity, hotkey
    Blake2_128Concat), spread over the seed's netuids, each 1 alpha (SCALE u64)."""
    kv, netuids = dict(seed["kv"]), seed["netuids"]
    for item, n in sizes.items():
        pfx = seeder.prefix("SubtensorModule", item)
        for i in range(n):
            netuid = netuids[i % len(netuids)].to_bytes(2, "little")
            hotkey = hashlib.sha256(f"{item} hotkey {i}".encode()).digest()
            key = pfx + seeder.hashed("Identity", netuid) + seeder.hashed("Blake2_128Concat", hotkey)
            kv["0x" + key.hex()] = "0x" + (1).to_bytes(8, "little").hex()
    return {**seed, "kv": kv}


def cap_line(what, cap):
    """The one WARN line of a block skipped at the call cap: the setting, its value and the fix."""
    return f"{what}: call cap {cap} reached; the block is skipped: MAX_CALLS_PER_BLOCK is {cap}, raise it"


class SeedPages(unittest.TestCase):
    """Commit 23: the call cap per block against the dividend maps of today's chain (no binary needed)."""

    def read(self, seed, cap):
        """(the seed read at this cap or the CallCap raised, the node's posts)."""
        node = fake_node.FakeNode([fake_node.block_from_seed(seed)])
        rpc = seeder.Rpc(fake_node.InProcessTransport(node), 0, cap, 32)
        info = seeder.read_info(rpc, seeder.read_head(rpc), seeder.read_decls(), spec=seed["spec_version"])
        try:
            got = seeder.read_seed(rpc, info, seeder.read_decls(), "fake")
        except seeder.CallCap as e:
            got = e
        return got, rpc, node.posts

    def test_the_call_cap_default_is_twice_the_most_recorded_posts_rounded_up_to_ten(self):
        most = max(REC_MOST_CALLS.values())
        default = loop.settings([], {}).max_calls_per_block
        self.assertEqual(default, -(-2 * most // 10) * 10)
        self.assertEqual(config.DEFAULTS["MAX_CALLS_PER_BLOCK"], str(default))
        self.assertGreater(default, OLD_MAX_CALLS_PER_BLOCK)

    def test_the_recorded_dividend_maps_use_up_the_old_cap_in_page_rounds_and_fit_the_default(self):
        seed = with_dividend_maps(golden_seed("golden2"), REC_DIVIDEND_KEYS)
        rounds = -(-max(REC_DIVIDEND_KEYS.values()) // seeder.PAGE) - 1  # pages after the first, longest map
        page_posts = lambda posts: [p for p in posts if all(m == "state_getKeysPaged" for m, _ in p)]
        storage = lambda posts: [p for p in posts if any(m == "state_queryStorageAt" for m, _ in p)
                                 and not any(m == "chain_getHeader" for m, _ in p)]
        got, rpc, posts = self.read(seed, OLD_MAX_CALLS_PER_BLOCK)
        self.assertIsInstance(got, seeder.CallCap)
        # the head read and the info post, then page rounds until the cap: no storage post was made
        self.assertEqual((len(posts), len(page_posts(posts)), len(storage(posts))),
                         (OLD_MAX_CALLS_PER_BLOCK, OLD_MAX_CALLS_PER_BLOCK - 2, 0))
        self.assertLess(OLD_MAX_CALLS_PER_BLOCK - 2, rounds)
        default = loop.settings([], {}).max_calls_per_block
        got, rpc, posts = self.read(seed, default)
        self.assertIsInstance(got, dict)
        n = sum(1 for k in got["kv"] if any(k.startswith("0x" + seeder.prefix("SubtensorModule", item).hex())
                                            for item in REC_DIVIDEND_KEYS))
        self.assertEqual(n, sum(REC_DIVIDEND_KEYS.values()))
        self.assertTrue(set(seeder.DIVIDEND_MAPS) <= set(got["paged_prefixes"]))
        self.assertEqual((len(page_posts(posts)), len(storage(posts))),
                         (rounds, seeder.storage_posts(rpc, len(got["kv"]))))
        self.assertEqual(len(posts), 2 + rounds + seeder.storage_posts(rpc, len(got["kv"])))
        self.assertEqual(rpc.counters.calls, len(posts))
        self.assertLessEqual(len(posts), default)

    def test_a_read_stopped_by_the_call_cap_logs_one_line_with_the_setting_its_value_and_raise_it(self):
        for env in ({}, {"MAX_CALLS_PER_BLOCK": str(OLD_MAX_CALLS_PER_BLOCK)}):
            with self.subTest(env=env):
                h = Harness(self, [fake_node.block_from_seed(golden_seed("golden2"))], env=env)  # not started
                cap = h.loop.rpc.max_calls
                h.loop.rpc.counters.calls = cap  # this block's posts are used up: the next read is refused
                self.assertIsNone(h.loop._tries("the seed of block 1", lambda: seeder.read_head(h.loop.rpc)))
                self.assertEqual((h.capture.lines("WARN"), h.node.posts), ([cap_line("the seed of block 1", cap)], []))


@needs_bin
class Caps(unittest.TestCase):
    def run_loop(self, env):
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 4), env=env)

        def sleep(s):  # each wait lets the head step on
            h.waits.append(s)
            h.node.head += 1

        h.loop.sleep = sleep
        return h, h.loop.run()

    def test_max_blocks_exits_cleanly_after_that_many_files(self):
        h, code = self.run_loop({"MAX_BLOCKS": "2"})
        self.assertEqual(code, loop.EXIT_STOPPED)
        self.assertEqual(len(h.block_files()), 2)
        self.assertEqual(len(h.capture.lines("INFO", "stopped after 2 block files")), 1)

    def test_max_calls_never_sends_a_post_past_the_cap(self):
        # a block takes 3 posts (head, info, storage); a poll on the same head takes 1
        for cap, posts, files in ((7, 7, 2), (6, 5, 1), (3, 3, 1), (2, 1, 0)):
            with self.subTest(cap=cap):
                h, code = self.run_loop({"MAX_CALLS": str(cap)})
                self.assertEqual(code, loop.EXIT_RUN_CAP)
                self.assertEqual((len(h.node.posts), h.loop.rpc.run_calls, len(h.block_files())),
                                 (posts, posts, files))
                errors = h.capture.lines("ERROR", "STOP RUN_CALL_CAP")
                self.assertEqual(len(errors), 1)
                self.assertIn(f"the run cap of {cap} posts: {posts} sent", errors[0])

    def test_the_run_cap_inside_a_catch_up_counts_the_info_and_storage_posts_only(self):
        set_env(self, FAKE_SIM_SLEEP="0.05")
        B = GOLDEN["golden2"]
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 4),
                    env={"SIM_CMD": SIM_CMD, "MAX_CALLS": "8"}).start()
        h.at(0)  # the head, the info, the storage and the simulation's add-on read
        self.assertEqual(len(h.node.posts), 4)
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))  # a start is possible again
        h.node.head = 3
        with self.assertRaises(seeder.RunCap):
            h.loop.iterate()
        # the head and its info (6 posts), then B+1 caught up with its info and storage (8): its add-on
        # read would pass the cap, so B+1 is written with no simulation, and B+2 stops the run
        self.assertEqual((len(h.node.posts), h.loop.rpc.run_calls), (8, 8))
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json", f"dtaostats-{B + 1}.json"])
        self.assertIsNone(h.loop.sims.proc)

    def test_the_call_cap_per_block_allows_exactly_that_many_posts(self):
        transport = AnsweringTransport()
        rpc = seeder.Rpc(transport, 0, 2, 32)
        seeder.read_head(rpc)
        seeder.read_head(rpc)
        with self.assertRaises(seeder.CallCap):
            seeder.read_head(rpc)
        self.assertEqual(len(transport.bodies), 2)
        rpc.new_block()  # the next block has its own cap
        seeder.read_head(rpc)
        self.assertEqual(len(transport.bodies), 3)
        # a block takes 3 posts (head, info, storage): a cap of 3 writes it, a cap of 2 skips it
        for cap, files, posts in ((3, 1, 3), (2, 0, 2)):
            with self.subTest(cap=cap):
                h = Harness(self, [fake_node.block_from_seed(golden_seed("golden2"))],
                            env={"MAX_CALLS_PER_BLOCK": str(cap)}).start()
                h.at(0)
                self.assertEqual((len(h.block_files()), len(h.node.posts)), (files, posts))
                self.assertEqual(len(h.capture.lines("WARN", f"call cap {cap} reached; the block is skipped")),
                                 1 - files)

    def test_a_block_with_the_recorded_dividend_maps_is_written_on_the_default_and_skipped_at_the_old_cap(self):
        # the main network's map sizes, not typed ones (REC_DIVIDEND_KEYS)
        seed = with_dividend_maps(golden_seed("golden2"), REC_DIVIDEND_KEYS)
        B = GOLDEN["golden2"]
        for env, files in (({}, 1), ({"MAX_CALLS_PER_BLOCK": str(OLD_MAX_CALLS_PER_BLOCK)}, 0)):
            with self.subTest(env=env):
                h = Harness(self, [fake_node.block_from_seed(seed)], env=env).start()
                cap = h.loop.rpc.max_calls
                h.at(0)
                self.assertEqual(len(h.block_files()), files)
                self.assertEqual(h.capture.lines("WARN", "call cap"),
                                 [] if files else [cap_line(f"the seed of block {B}", cap)])
                if files:
                    self.assertEqual(cap, loop.settings([], {}).max_calls_per_block)
                    self.assertTrue(OLD_MAX_CALLS_PER_BLOCK < len(h.node.posts) <= cap)
                    info = h.capture.lines("INFO", f"block={B} ")
                    self.assertEqual(len(info), 1)
                    self.assertIn(f" calls={len(h.node.posts)} ", info[0])
                else:
                    self.assertEqual(len(h.node.posts), cap)

    def test_a_block_past_the_default_cap_is_skipped_with_one_line_that_names_the_setting_and_the_fix(self):
        default = loop.settings([], {}).max_calls_per_block
        alpha = REC_DIVIDEND_KEYS["AlphaDividendsPerSubnet"]
        k = -(-default * seeder.PAGE // alpha)  # that many times the recorded map: its pages alone pass the cap
        seed = with_dividend_maps(golden_seed("golden2"), {**REC_DIVIDEND_KEYS, "AlphaDividendsPerSubnet": k * alpha})
        h = Harness(self, [fake_node.block_from_seed(seed)]).start()
        h.at(0)
        self.assertEqual((h.block_files(), len(h.node.posts)), ([], default))
        self.assertEqual(h.capture.lines("WARN", "MAX_CALLS_PER_BLOCK"),
                         [cap_line(f"the seed of block {GOLDEN['golden2']}", default)])

    def test_the_command_line_options_override_the_settings(self):
        cfg = loop.settings(["--max-blocks", "3", "--max-calls", "90", "--no-sim"],
                            {"SIM_CMD": SIM_CMD, "MAX_BLOCKS": "1", "MAX_CALLS": "5"})
        self.assertEqual((cfg.max_blocks, cfg.max_calls, cfg.sim_cmd), (3, 90, ()))
        cfg = loop.settings([], {"SIM_CMD": SIM_CMD})
        self.assertEqual((cfg.max_blocks, cfg.max_calls), (0, 0))
        self.assertTrue(cfg.sim_cmd)


class BinVersion(unittest.TestCase):
    """A binary that does not answer `version` never ends the process (a restart policy would turn that
    into a loop of restarts): one ERROR line naming the fix, the latest file marked stale once, no node
    call, and the binary asked again every poll."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="loop-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.out = os.path.join(self.dir, "out")
        for name in ("LOOP_TEST_SPEC", "LOOP_TEST_CALLS"):
            old = os.environ.get(name)
            self.addCleanup(lambda n=name, o=old: os.environ.pop(n, None) if o is None
                            else os.environ.__setitem__(n, o))
        self.calls = os.path.join(self.dir, "bin-calls.txt")
        os.environ["LOOP_TEST_CALLS"] = self.calls

    def run_loop(self, binary, polls, on_poll=None):
        """The loop on a fake node until `polls` waits; (loop, node, log capture, exit code, waits)."""
        node = fake_node.FakeNode(fake_node.chain_from_seed(golden_seed("golden2"), 2))
        cfg = config.load({"OUT_DIR": self.out, "BIN": binary, "SIM_CMD": "off"})
        waits = []

        def sleep(s):
            waits.append(s)
            if on_poll:
                on_poll(len(waits))
            if len(waits) >= polls:
                lp.request_stop()

        lp = loop.Loop(cfg, transport=fake_node.InProcessTransport(node), sleep=sleep)
        capture = capture_log()
        return lp, node, capture, lp.run(), waits

    def version_calls(self):
        try:
            with open(self.calls) as f:
                return sum(ln.split()[:1] == ["version"] for ln in f)
        except FileNotFoundError:
            return 0

    def test_a_failed_version_keeps_the_process_up_with_one_error_line_and_no_node_call(self):
        for name, binary, spec in (("exits 1", "/bin/false", None), ("missing", os.path.join(self.dir, "none"), None),
                                   ("not a number", WRAPPER, '"x"')):
            with self.subTest(name):
                shutil.rmtree(self.out, True)
                if spec is None:
                    os.environ.pop("LOOP_TEST_SPEC", None)
                else:
                    os.environ["LOOP_TEST_SPEC"] = spec
                lp, node, capture, code, waits = self.run_loop(binary, polls=5)
                self.assertEqual(code, loop.EXIT_STOPPED)  # it ran on until the stop signal
                self.assertEqual(waits, [3.0] * 5)
                self.assertEqual(node.posts, [])
                errors = capture.lines("ERROR")
                self.assertEqual(len(errors), 1)
                self.assertTrue(errors[0].startswith(loop.BIN_STALE + " ("), errors[0])
                self.assertTrue(errors[0].endswith("; fix: " + loop.BIN_FIX), errors[0])
                self.assertEqual(len(capture.lines("WARN", "no readable")), 1)
                self.assertEqual(len(capture.lines("INFO", "stopped by a signal")), 1)
                self.assertEqual(health.check(self.out)[0], 1)
                self.assertEqual(h_files(self.out), [])
                if binary == WRAPPER:
                    self.assertEqual(self.version_calls(), 1 + 5)  # at start, then once a poll

    def test_a_failed_version_marks_the_previous_latest_file_stale_once(self):
        os.environ["LOOP_TEST_SPEC"] = '"x"'
        os.makedirs(self.out)
        latest = os.path.join(self.out, "dtaostats.json")
        not_stale = {"stale_fix": "not stale", "stale_reason": "not stale", "stale_since": "not stale"}
        with open(latest, "w") as f:
            json.dump({"time": 1.0, "block": 7, "meta": {
                "block": 7, "stale": False, "stale_fix": None, "stale_reason": None, "stale_since": None,
                "native_null_reasons": {"meta": not_stale}}}, f)
        writes, real = [], document.replace_file

        def replace_file(path, data):
            writes.append(path)
            real(path, data)

        document.replace_file = replace_file
        self.addCleanup(setattr, document, "replace_file", real)
        lp, node, capture, code, waits = self.run_loop(WRAPPER, polls=4)
        self.assertEqual((code, node.posts, writes), (loop.EXIT_STOPPED, [], [latest]))
        doc = read_json(latest)
        self.assertEqual((doc["meta"]["stale"], doc["meta"]["stale_reason"], doc["meta"]["stale_fix"],
                          doc["meta"]["stale_since"]), (True, loop.BIN_STALE, loop.BIN_FIX, 8))
        self.assertEqual((doc["block"], doc["meta"]["native_null_reasons"]["meta"]), (7, {}))
        code, line = health.check(self.out)
        self.assertEqual(code, 1)
        self.assertIn(loop.BIN_STALE, line)
        self.assertEqual(len(capture.lines("ERROR")), 1)
        self.assertEqual(capture.lines("WARN"), [])

    @needs_bin
    def test_reading_starts_once_the_binary_answers(self):
        os.environ["LOOP_TEST_SPEC"] = '"x"'

        def on_poll(n):
            if n == 2:  # the binary is fixed after two polls
                os.environ["LOOP_TEST_SPEC"] = "497"

        lp, node, capture, code, waits = self.run_loop(WRAPPER, polls=4, on_poll=on_poll)
        B = GOLDEN["golden2"]
        self.assertEqual(code, loop.EXIT_STOPPED)
        self.assertEqual(h_files(self.out), [f"dtaostats-{B}.json"])
        # the block (head, info, storage), then the same head twice; nothing before the binary answered
        self.assertEqual(len(node.posts), 5)
        self.assertEqual(self.version_calls(), 4)
        starts = capture.lines("INFO", "the binary answers `version` again")
        self.assertEqual(len(starts), 1)
        self.assertIn("runtime spec 497", starts[0])
        self.assertEqual(len(capture.lines("ERROR")), 1)
        meta = read_json(os.path.join(self.out, "dtaostats.json"))["meta"]
        self.assertEqual((meta["stale"], meta["spec_version"]), (False, 497))
        self.assertEqual(health.check(self.out)[0], 0)


def h_files(out):
    """The block files under an output folder; [] when it has none."""
    try:
        return sorted(os.listdir(os.path.join(out, "blocks")))
    except FileNotFoundError:
        return []


def set_env(test, **values):
    """Environment values for the fake simulation (a child process reads them), undone after the test."""
    for name, value in values.items():
        old = os.environ.get(name)
        os.environ[name] = str(value)
        test.addCleanup(lambda n=name, o=old: os.environ.pop(n, None) if o is None else os.environ.__setitem__(n, o))


def wait_for(cond, seconds=20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def pid_alive(pid):
    """True while the process exists and is not a zombie."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def child_pid(test, path):
    """The pid the fake simulation's child wrote to path; a child still up after the test is killed."""
    test.assertTrue(wait_for(lambda: os.path.exists(path)))
    with open(path) as f:
        pid = int(f.read())

    def cleanup():
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                if pid_alive(pid) and f.read().startswith(b"sleep"):
                    os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    test.addCleanup(cleanup)
    return pid


def sim_intervals(path):
    """[(start, end)] of the fake simulation processes, from its log."""
    starts, out = {}, []
    with open(path) as f:
        for ln in f:
            what, pid, t = ln.split()
            if what == "start":
                starts[pid] = float(t)
            else:
                out.append((starts.pop(pid), float(t)))
    return out


def files_under(top):
    return sorted(os.path.relpath(os.path.join(d, n), top) for d, _, names in os.walk(top) for n in names)


class HookOnce:
    """The fake node's transport (inner, set once the Harness has made its node); arm(fn) runs fn once,
    right before the next post: inside iterate, after its own simulation poll and before the block's
    replay."""

    def __init__(self):
        self.inner, self.fn = None, None

    def arm(self, fn):
        self.fn = fn

    def post(self, body):
        fn, self.fn = self.fn, None
        if fn is not None:
            fn()
        return self.inner.post(body)


@needs_bin
class Simulation(unittest.TestCase):
    def harness(self, blocks=None, **env):
        blocks = blocks or fake_node.chain_from_seed(golden_seed("golden2"), 8)
        return Harness(self, blocks, env={"SIM_CMD": SIM_CMD, **env}).start()

    def test_one_simulation_at_a_time_and_the_finished_one_is_carried(self):
        log_path = os.path.join(tempfile.mkdtemp(prefix="sim-log-"), "sim.log")
        self.addCleanup(shutil.rmtree, os.path.dirname(log_path), True)
        set_env(self, FAKE_SIM_LOG=log_path, FAKE_SIM_SLEEP="0.6")
        h = self.harness()
        B = GOLDEN["golden2"]
        h.at(0)
        meta = h.latest()["meta"]
        self.assertEqual(meta["calls"], 4)  # head, info, storage, and the gamma add-on read for the simulation
        self.assertIn("sim", meta["model_pending"])
        self.assertEqual(len(h.capture.lines("INFO", "flags=sim_started")), 1)
        run_dir = os.path.join(h.out, "sim", f"run-{B}")
        self.assertTrue(os.path.isfile(os.path.join(run_dir, "seed.json")))
        h.at(1)  # still running: no second process, no add-on read
        self.assertEqual(h.latest()["meta"]["calls"], 3)
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))
        h.at(2)
        doc = h.latest()
        self.assertEqual((doc["meta"]["sim_block"], doc["meta"]["sim_age_blocks"]), (B, 2))
        self.assertEqual(doc["meta"]["native_horizons_reached"], [7200, 50400, 201600])
        self.assertEqual(doc["meta"]["oracle"], "maintained")
        row = doc["sn1"]
        self.assertEqual(row["sim"]["none"]["d1"], {"alpha_yield_pct": 1.5, "price_drop_pct": 0.25})
        self.assertEqual(list(row)[13:16], ["observed", "next", "sim"])  # no yield_4wpct: not the forecast's names
        self.assertEqual(list(row)[16:], [k for k in document.PAGE_KEYS if k in row])  # then the page's flat keys
        self.assertFalse(os.path.exists(run_dir))  # the seed copy is gone when its simulation ends
        self.assertTrue(os.path.isfile(os.path.join(h.out, "sim", "latest.json")))
        self.assertEqual(len(h.capture.lines("INFO", "sim_age=2")), 1)
        # the next one started at block 2; let it end, and check no two ran at once
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))
        spans = sim_intervals(log_path)
        self.assertEqual(len(spans), 2)
        self.assertLessEqual(spans[0][1], spans[1][0])
        for name in files_under(h.out):  # every file the loop and the simulation wrote is under OUT_DIR
            self.assertFalse(name.startswith(".."), name)

    def test_a_forecast_that_ends_mid_iterate_lets_the_next_one_start_in_the_same_iterate(self):
        """W1: a run that ends after iterate's own poll, while the block is read, is carried by that
        block's file, and the next run starts from that same block (before W1: from the next one)."""
        gates = tempfile.mkdtemp(prefix="sim-gate-")
        self.addCleanup(shutil.rmtree, gates, True)
        set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_GATE=gates)
        hook = HookOnce()
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 8), env={"SIM_CMD": SIM_CMD},
                    transport=hook)
        hook.inner = fake_node.InProcessTransport(h.node)
        h.start()
        B, hs = GOLDEN["golden2"], [7200, 50400, 201600]
        h.at(0)
        proc = h.loop.sims.proc
        self.assertIsNotNone(proc)
        h.at(1)  # no gate open: the run waits, no second run, no forecast yet
        self.assertIs(h.loop.sims.proc, proc)
        self.assertNotIn("sim_block", h.latest()["meta"])

        def end_the_run():
            self.assertIsNone(proc.poll())  # iterate's own poll has just seen it running
            for name in [f"go-{x}" for x in hs] + ["go-final"]:
                open(os.path.join(gates, name), "w").close()
            self.assertTrue(wait_for(lambda: proc.poll() is not None and h.loop.sims.run["t1"] is not None))

        hook.arm(end_the_run)
        h.at(2)
        self.assertIsNone(hook.fn)  # the hook ran, inside this iterate
        self.assertEqual(proc.returncode, 0)
        meta = h.latest()["meta"]
        self.assertEqual((meta["sim_block"], meta["sim_age_blocks"], meta["native_horizons_reached"]), (B, 2, hs))
        self.assertNotIn("sim", meta["model_pending"])
        self.assertEqual(meta["calls"], 4)  # head, info, storage, and the next run's gamma add-on read
        self.assertIsNotNone(h.loop.sims.proc)
        self.assertIsNot(h.loop.sims.proc, proc)  # the next run started from this block
        self.assertTrue(os.path.isdir(os.path.join(h.out, "sim", f"run-{B + 2}")))
        line = h.capture.lines("INFO", f"block={B + 2} ")
        self.assertEqual(len(line), 1, line)
        self.assertTrue(line[0].endswith(" flags=sim_finished,sim_started"), line[0])
        started = [ln.split()[0] for ln in h.capture.lines("INFO", "block=") if "sim_started" in ln]
        self.assertEqual(started, [f"block={B}", f"block={B + 2}"])  # block B+1 started none

    def test_a_failed_simulation_gives_one_warning_blocks_nothing_and_waits_before_the_next_start(self):
        set_env(self, FAKE_SIM_EXIT="3", FAKE_SIM_SLEEP="0.05")
        h = self.harness(blocks=fake_node.chain_from_seed(golden_seed("golden2"), 10))
        now = [1000.0]
        h.loop.sims.clock = lambda: now[0]

        def calls_and_starts(i):
            self.assertIsNotNone(h.at(i))
            return h.latest()["meta"]["calls"], len(h.capture.lines("INFO", "flags=sim_started"))

        self.assertEqual(calls_and_starts(0), (4, 1))  # with the gamma add-on read
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "failed"))
        warns = h.capture.lines("WARN", "the simulation from block")
        self.assertEqual(len(warns), 1)
        self.assertIn("exit 3", warns[0])
        self.assertIn("giving up", warns[0])
        self.assertTrue(warns[0].endswith("; the next start in 60 s"), warns[0])
        for i in (1, 2, 3):  # inside the wait: the block files go on, with no start and no add-on read
            now[0] += 19.0
            self.assertEqual(calls_and_starts(i), (3, 1))
            self.assertIn("sim", h.latest()["meta"]["model_pending"])
        now[0] += 3.0  # 60 s after the failure
        self.assertEqual(calls_and_starts(4), (4, 2))
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "failed"))
        self.assertTrue(h.capture.lines("WARN", "the simulation from block")[-1].endswith("the next start in 120 s"))
        now[0] += 119.0  # the wait doubles after each failure
        self.assertEqual(calls_and_starts(5), (3, 2))
        now[0] += 1.0
        self.assertEqual(calls_and_starts(6), (4, 3))
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "failed"))
        self.assertTrue(h.capture.lines("WARN", "the simulation from block")[-1].endswith("the next start in 240 s"))
        os.environ["FAKE_SIM_EXIT"] = "0"
        now[0] += 240.0
        self.assertEqual(calls_and_starts(7), (4, 4))
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))
        os.environ["FAKE_SIM_EXIT"] = "3"
        self.assertEqual(calls_and_starts(8), (4, 5))  # a finished run ends the wait at once
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "failed"))
        self.assertTrue(h.capture.lines("WARN", "the simulation from block")[-1].endswith("the next start in 60 s"))

    def test_a_simulation_past_its_time_limit_is_stopped_and_counts_as_failed(self):
        log_path = os.path.join(tempfile.mkdtemp(prefix="sim-log-"), "sim.log")
        self.addCleanup(shutil.rmtree, os.path.dirname(log_path), True)
        child_path = os.path.join(os.path.dirname(log_path), "child.pid")
        set_env(self, FAKE_SIM_LOG=log_path, FAKE_SIM_SLEEP="60", FAKE_SIM_CHILD=child_path)
        h = self.harness(SIM_MAX_SECONDS="100")
        now = [1000.0]
        h.loop.sims.clock = lambda: now[0]
        B = GOLDEN["golden2"]
        h.at(0)
        proc = h.loop.sims.proc
        self.assertIsNotNone(proc)
        self.assertTrue(wait_for(lambda: os.path.exists(log_path)))  # the simulation process is up
        child = child_pid(self, child_path)  # and so is the child it started, in its process group
        now[0] += 100.0
        self.assertIsNone(h.loop.sims.poll())  # at the limit: still running
        self.assertIsNone(proc.poll())
        self.assertTrue(pid_alive(child))
        now[0] += 1.0
        t = time.monotonic()
        self.assertEqual(h.loop.sims.poll(), "failed")
        self.assertLess(time.monotonic() - t, 10)
        self.assertIsNotNone(proc.poll())  # ended by the stop signal
        self.assertLess(proc.returncode, 0)
        self.assertTrue(wait_for(lambda: not pid_alive(child), 5))  # the whole group was stopped
        warns = h.capture.lines("WARN", "was stopped after")
        self.assertEqual(len(warns), 1)
        self.assertIn(f"the simulation from block {B} was stopped after 101 s (SIM_MAX_SECONDS=100)", warns[0])
        self.assertTrue(warns[0].endswith("the next start in 60 s"), warns[0])
        self.assertFalse(os.path.exists(os.path.join(h.out, "sim", f"run-{B}")))
        self.assertIsNone(h.loop.sims.proc)
        with open(log_path) as f:
            self.assertEqual([ln.split()[0] for ln in f], ["start"])
        self.assertIsNotNone(h.at(1))
        self.assertEqual(h.latest()["meta"]["calls"], 3)  # inside the wait: no new start

    def test_a_child_that_ignores_sigterm_gets_sigkill_after_the_grace_period(self):
        child_path = os.path.join(tempfile.mkdtemp(prefix="sim-child-"), "child.pid")
        self.addCleanup(shutil.rmtree, os.path.dirname(child_path), True)
        set_env(self, FAKE_SIM_SLEEP="60", FAKE_SIM_CHILD=child_path, FAKE_SIM_CHILD_IGNORE_TERM="1")
        h = self.harness()
        h.at(0)
        proc = h.loop.sims.proc
        child = child_pid(self, child_path)
        with mock.patch.object(simrunner, "STOP_GRACE_SECONDS", 1.0):
            t = time.monotonic()
            h.loop.sims.stop()
            took = time.monotonic() - t
        self.assertEqual(proc.returncode, -signal.SIGTERM)  # the first process ends on SIGTERM at once
        self.assertTrue(wait_for(lambda: not pid_alive(child), 5))  # its child, deaf to SIGTERM, gets SIGKILL
        self.assertGreaterEqual(took, 0.9)  # after the grace period, though the first process was gone
        self.assertLess(took, 5)
        self.assertIsNone(h.loop.sims.proc)

    def test_the_wait_after_failures_doubles_up_to_one_hour(self):
        out = tempfile.mkdtemp(prefix="sim-test-")
        self.addCleanup(shutil.rmtree, out, True)
        now = [0.0]
        runner = simrunner.SimRunner(config.load({"OUT_DIR": out, "SIM_CMD": "simulate"}), [], seeder.DECLS,
                                     loop.log, clock=lambda: now[0])
        self.assertEqual([runner._failed() for _ in range(9)], [60, 120, 240, 480, 960, 1920, 3600, 3600, 3600])
        self.assertEqual(runner.retry_at, 3600)

    def test_a_result_rewritten_as_horizons_are_reached_is_carried_each_time(self):
        set_env(self, FAKE_SIM_PARTIAL="1", FAKE_SIM_SLEEP="1.0")
        h = self.harness()
        B = GOLDEN["golden2"]
        h.at(0)
        result = os.path.join(h.out, "sim", f"run-{B}", "out", f"sim-b{B}.json")
        self.assertTrue(wait_for(lambda: os.path.exists(result)))
        h.at(1)
        doc = h.latest()
        self.assertEqual(doc["meta"]["native_horizons_reached"], [7200])
        self.assertEqual(len(h.capture.lines("INFO", "flags=sim_updated")), 1)
        sim = doc["sn1"]["sim"]["none"]
        self.assertEqual(sim["d1"]["alpha_yield_pct"], 1.5)
        self.assertEqual(sim["w1"], {"reason": "not reached yet"})  # no value yet: the reason stands alone
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))
        h.at(2)
        self.assertEqual(h.latest()["meta"]["native_horizons_reached"], [7200, 50400, 201600])

    def test_each_checkpoint_is_published_in_the_next_block_file_before_the_run_ends(self):
        gates = tempfile.mkdtemp(prefix="sim-gate-")
        self.addCleanup(shutil.rmtree, gates, True)
        set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_GATE=gates)
        h = self.harness()
        B, hs = GOLDEN["golden2"], [7200, 50400, 201600]
        h.at(0)
        proc = h.loop.sims.proc
        out = os.path.join(h.out, "sim", f"run-{B}", "out")
        h.at(1)  # no checkpoint yet: no forecast
        self.assertNotIn("sim_block", h.latest()["meta"])
        for i, x in enumerate(hs):
            open(os.path.join(gates, f"go-{x}"), "w").close()  # the run passes horizon x
            self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(out, f"sim-b{B}.upto-{x}.json"))))
            h.at(2 + i)
            self.assertIsNone(proc.poll())  # the run is still going
            doc = h.latest()
            self.assertEqual((doc["meta"]["sim_block"], doc["meta"]["native_horizons_reached"]), (B, hs[:i + 1]))
            self.assertEqual(doc["meta"]["native_run_checks_pending"], ["drains_vs_epochs", "bucket_conservation"])
            for y in hs:
                cell = doc["sn1"]["sim"]["none"][document.horizon_key(y)]
                if y in hs[:i + 1]:
                    self.assertEqual(cell, {"alpha_yield_pct": 1.5 + y / 1e6, "price_drop_pct": 0.25})
                else:
                    self.assertEqual(cell, {"reason": "not reached yet"})
            self.assertFalse(os.path.exists(os.path.join(h.out, "sim", "latest.json")))  # a checkpoint is never saved
        self.assertEqual(len(h.capture.lines("INFO", "flags=sim_updated")), 3)
        open(os.path.join(gates, "go-final"), "w").close()
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))
        for name in os.listdir(gates):  # the next run waits at each horizon again
            os.unlink(os.path.join(gates, name))
        h.at(5)
        meta = h.latest()["meta"]
        self.assertEqual(meta["native_horizons_reached"], hs)
        self.assertNotIn("native_run_checks_pending", meta)
        self.assertEqual(read_json(os.path.join(h.out, "sim", "latest.json"))["horizons_reached"], hs)
        self.assertEqual(proc.returncode, 0)
        # the next run (started at block 5) writes its first checkpoint: the complete result stays
        self.assertEqual(len(h.capture.lines("INFO", "flags=sim_started")), 2)
        out2 = os.path.join(h.out, "sim", f"run-{B + 5}", "out")
        open(os.path.join(gates, "go-7200"), "w").close()
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(out2, f"sim-b{B + 5}.upto-7200.json"))))
        h.at(6)
        doc = h.latest()
        self.assertEqual((doc["meta"]["sim_block"], doc["meta"]["native_horizons_reached"]), (B, hs))
        self.assertEqual(doc["sn1"]["sim"]["none"]["w4"]["alpha_yield_pct"], 1.5 + 201600 / 1e6)
        self.assertEqual(len(h.capture.lines("INFO", "flags=sim_updated")), 3)

    def test_an_unusable_final_file_withdraws_the_carried_checkpoint(self):
        gates = tempfile.mkdtemp(prefix="sim-gate-")
        self.addCleanup(shutil.rmtree, gates, True)
        B = GOLDEN["golden2"]
        set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_GATE=gates, FAKE_SIM_FINAL_BLOCK=str(B + 1))
        h = self.harness()
        h.at(0)
        out = os.path.join(h.out, "sim", f"run-{B}", "out")
        open(os.path.join(gates, "go-7200"), "w").close()
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(out, f"sim-b{B}.upto-7200.json"))))
        h.at(1)
        self.assertEqual(h.latest()["meta"]["native_horizons_reached"], [7200])
        for name in ("go-50400", "go-201600", "go-final"):
            open(os.path.join(gates, name), "w").close()
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "failed"))  # exit 0, the final names block B + 1
        warns = h.capture.lines("WARN", "exited 0 but its result is not used")
        self.assertEqual(len(warns), 1)
        self.assertIn(f"meta.sim_block is {B + 1}, not the run's block {B}", warns[0])
        self.assertIn("its carried result is withdrawn", warns[0])
        h.at(2)
        cell = h.latest()["sn1"]["sim"]["none"]["d1"]
        self.assertEqual(cell["reason"], simrunner.NOT_CHECKED.format(block=B, why="exit 0 with no usable final file"))
        self.assertFalse(os.path.exists(os.path.join(h.out, "sim", "latest.json")))

    def test_a_final_file_that_is_not_complete_withdraws_the_carried_checkpoint(self):
        B, hs = GOLDEN["golden2"], [7200, 50400, 201600]
        for how in ("absent", "false"):  # exit 0, and a final file without meta.complete true
            with self.subTest(final_complete=how):
                gates = tempfile.mkdtemp(prefix="sim-gate-")
                self.addCleanup(shutil.rmtree, gates, True)
                set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_GATE=gates, FAKE_SIM_FINAL_COMPLETE=how)
                h = self.harness()  # a cold start: nothing carried before the run
                h.at(0)
                proc = h.loop.sims.proc
                out = os.path.join(h.out, "sim", f"run-{B}", "out")
                open(os.path.join(gates, "go-7200"), "w").close()
                self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(out, f"sim-b{B}.upto-7200.json"))))
                h.at(1)
                self.assertEqual(h.latest()["meta"]["native_horizons_reached"], [7200])
                for name in ("go-50400", "go-201600", "go-final"):
                    open(os.path.join(gates, name), "w").close()
                self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "failed"))
                self.assertEqual(proc.returncode, 0)
                warns = h.capture.lines("WARN", "exited 0 but its result is not used")
                self.assertEqual(len(warns), 1)
                self.assertIn("not complete: its meta.complete is not true", warns[0])
                self.assertIn("its carried result is withdrawn: every horizon is null", warns[0])
                self.assertTrue(warns[0].endswith("the next start in 60 s"), warns[0])
                h.at(2)
                doc = h.latest()
                self.assertEqual((doc["meta"]["sim_block"], doc["meta"]["native_horizons_reached"]), (B, []))
                reason = simrunner.NOT_CHECKED.format(block=B, why="exit 0 with no usable final file")
                for y in hs:
                    self.assertEqual(doc["sn1"]["sim"]["none"][document.horizon_key(y)], {"reason": reason})
                self.assertFalse(os.path.exists(os.path.join(h.out, "sim", "latest.json")))

    def test_a_final_file_that_is_not_complete_keeps_the_held_result_and_saves_nothing(self):
        set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_FINAL_COMPLETE="false")
        h, saved = self.saved_harness(10)
        B = GOLDEN["golden2"]
        sims = h.loop.sims
        h.at(0)
        held = sims.current
        self.assertTrue(held["complete"])
        self.assertTrue(wait_for(lambda: sims.poll() == "failed"))
        self.assertIs(sims.current, held)
        warns = h.capture.lines("WARN", "exited 0 but its result is not used")
        self.assertEqual(len(warns), 1)
        self.assertIn("not complete", warns[0])
        self.assertNotIn("withdrawn", warns[0])  # nothing of the run was carried
        h.at(1)
        self.assertEqual(h.latest()["meta"]["sim_block"], B - 10)
        with open(os.path.join(h.out, "sim", "latest.json"), "rb") as f:
            self.assertEqual(f.read(), saved)

    def test_a_run_stopped_at_its_time_limit_withdraws_its_carried_checkpoint(self):
        gates = tempfile.mkdtemp(prefix="sim-gate-")
        self.addCleanup(shutil.rmtree, gates, True)
        set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_GATE=gates)
        h = self.harness(SIM_MAX_SECONDS="100")
        now = [1000.0]
        h.loop.sims.clock = lambda: now[0]
        B = GOLDEN["golden2"]
        h.at(0)
        out = os.path.join(h.out, "sim", f"run-{B}", "out")
        open(os.path.join(gates, "go-7200"), "w").close()
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(out, f"sim-b{B}.upto-7200.json"))))
        h.at(1)
        self.assertEqual(h.latest()["meta"]["native_horizons_reached"], [7200])
        now[0] += 101.0
        self.assertEqual(h.loop.sims.poll(), "failed")
        warns = h.capture.lines("WARN", "was stopped after 101 s")
        self.assertEqual(len(warns), 1)
        self.assertIn("its carried result is withdrawn", warns[0])
        h.at(2)
        cell = h.latest()["sn1"]["sim"]["none"]["d1"]
        self.assertEqual(cell["reason"], simrunner.NOT_CHECKED.format(block=B, why="stopped after 101 s"))

    def test_an_older_simulate_without_pending_checks_adds_no_key(self):
        gates = tempfile.mkdtemp(prefix="sim-gate-")
        self.addCleanup(shutil.rmtree, gates, True)
        set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_GATE=gates, FAKE_SIM_CHECKS="")
        h = self.harness()
        B = GOLDEN["golden2"]
        h.at(0)
        open(os.path.join(gates, "go-7200"), "w").close()
        self.assertTrue(wait_for(lambda: os.path.exists(
            os.path.join(h.out, "sim", f"run-{B}", "out", f"sim-b{B}.upto-7200.json"))))
        h.at(1)
        meta = h.latest()["meta"]
        self.assertEqual(meta["native_horizons_reached"], [7200])
        self.assertNotIn("native_run_checks_pending", meta)

    def saved_harness(self, age, **env):
        """A harness whose OUT_DIR holds a complete saved result from `age` blocks before the first
        block (alpha_yield_pct 2.0 at every horizon on subnet 1); (harness, the saved bytes)."""
        B = GOLDEN["golden2"]
        out = os.path.join(tempfile.mkdtemp(prefix="loop-test-"), "out")
        self.addCleanup(shutil.rmtree, os.path.dirname(out), True)
        os.makedirs(os.path.join(out, "sim"))
        saved = {"complete": True, "sim_block": B - age, "sim_s": 12.5, "label": f"b{B - age}",
                 "horizons": [7200, 50400, 201600], "horizons_reached": [7200, 50400, 201600],
                 "subnets": {"1": {"none": {str(x): {"alpha_yield_pct": 2.0, "price_drop_pct": 0.5}
                                            for x in (7200, 50400, 201600)}}}}
        data = json.dumps(saved).encode()
        with open(os.path.join(out, "sim", "latest.json"), "wb") as f:
            f.write(data)
        blocks = fake_node.chain_from_seed(golden_seed("golden2"), 8)
        return Harness(self, blocks, env={"SIM_CMD": SIM_CMD, **env}, out=out).start(), data

    def test_a_complete_result_stays_published_while_the_next_run_writes_checkpoints(self):
        gates = tempfile.mkdtemp(prefix="sim-gate-")
        self.addCleanup(shutil.rmtree, gates, True)
        set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_GATE=gates)
        h, saved = self.saved_harness(10)
        B, hs = GOLDEN["golden2"], [7200, 50400, 201600]
        h.at(0)  # the saved result is carried and a run starts from B
        self.assertEqual(len(h.capture.lines("INFO", "flags=sim_started")), 1)
        out = os.path.join(h.out, "sim", f"run-{B}", "out")
        for i, x in enumerate(hs):
            open(os.path.join(gates, f"go-{x}"), "w").close()
            self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(out, f"sim-b{B}.upto-{x}.json"))))
            h.at(1 + i)  # the next block after each checkpoint: every horizon of the complete result
            meta = h.latest()["meta"]
            self.assertEqual((meta["sim_block"], meta["native_horizons_reached"]), (B - 10, hs))
            self.assertNotIn("native_run_checks_pending", meta)
            self.assertEqual({k: v["alpha_yield_pct"] for k, v in h.latest()["sn1"]["sim"]["none"].items()},
                             {document.horizon_key(y): 2.0 for y in hs})
        self.assertEqual(h.capture.lines("INFO", "flags=sim_updated"), [])
        with open(os.path.join(h.out, "sim", "latest.json"), "rb") as f:
            self.assertEqual(f.read(), saved)
        open(os.path.join(gates, "go-final"), "w").close()
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))  # the next complete result
        h.at(4)
        doc = h.latest()
        self.assertEqual((doc["meta"]["sim_block"], doc["meta"]["native_horizons_reached"]), (B, hs))
        self.assertEqual(doc["sn1"]["sim"]["none"]["w4"]["alpha_yield_pct"], 1.5 + 201600 / 1e6)
        self.assertEqual(read_json(os.path.join(h.out, "sim", "latest.json"))["sim_block"], B)

    def test_a_run_that_fails_its_end_checks_after_a_carried_checkpoint_is_withdrawn(self):
        gates = tempfile.mkdtemp(prefix="sim-gate-")
        self.addCleanup(shutil.rmtree, gates, True)
        set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_GATE=gates, FAKE_SIM_EXIT="3")
        h = self.harness()  # a cold start: nothing carried before the run
        B, hs = GOLDEN["golden2"], [7200, 50400, 201600]
        h.at(0)
        out = os.path.join(h.out, "sim", f"run-{B}", "out")
        open(os.path.join(gates, "go-7200"), "w").close()
        self.assertTrue(wait_for(lambda: os.path.exists(os.path.join(out, f"sim-b{B}.upto-7200.json"))))
        h.at(1)
        self.assertEqual(h.latest()["sn1"]["sim"]["none"]["d1"]["alpha_yield_pct"], 1.5 + 7200 / 1e6)
        for name in ("go-50400", "go-201600", "go-final"):
            open(os.path.join(gates, name), "w").close()
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "failed"))  # exit 3 after its checkpoints
        warns = h.capture.lines("WARN", "the simulation from block")
        self.assertEqual(len(warns), 1)
        self.assertIn("exit 3", warns[0])
        self.assertIn("its carried result is withdrawn: every horizon is null until a run passes its end checks",
                      warns[0])
        h.at(2)
        doc = h.latest()
        self.assertEqual((doc["meta"]["sim_block"], doc["meta"]["native_horizons_reached"]), (B, []))
        self.assertNotIn("native_run_checks_pending", doc["meta"])
        reason = simrunner.NOT_CHECKED.format(block=B, why="exit 3")
        for y in hs:
            self.assertEqual(doc["sn1"]["sim"]["none"][document.horizon_key(y)], {"reason": reason})
        self.assertFalse(os.path.exists(os.path.join(h.out, "sim", "latest.json")))  # nothing to load at a restart

    def test_a_failed_run_puts_back_the_result_carried_before_it(self):
        set_env(self, FAKE_SIM_UPTO="1", FAKE_SIM_EXIT="3")
        h, saved = self.saved_harness(10)
        B = GOLDEN["golden2"]
        sims = h.loop.sims
        h.at(0)
        held = sims.current
        self.assertTrue(held["complete"])
        self.assertTrue(wait_for(lambda: sims.poll() == "failed"))
        self.assertIs(sims.current, held)
        self.assertNotIn("withdrawn", h.capture.lines("WARN", "the simulation from block")[0])  # nothing was carried
        h.at(1)
        self.assertEqual(h.latest()["meta"]["sim_block"], B - 10)
        with open(os.path.join(h.out, "sim", "latest.json"), "rb") as f:
            self.assertEqual(f.read(), saved)
        # the same step when a checkpoint of the failed run had been carried over an earlier result
        run = {"block": B + 5, "label": f"b{B + 5}", "carried": True, "before": held}
        sims.current = {"sim_block": B + 5, "subnets": {}, "horizons_reached": [7200], "complete": False}
        text = sims._withdraw(run, "exit 3", 1.0)
        self.assertIs(sims.current, held)
        self.assertEqual(text, f"its carried result is withdrawn and the simulation from block {B - 10} is "
                               "carried again; ")

    def test_a_run_that_ends_by_itself_leaves_nothing_of_its_process_group(self):
        child_path = os.path.join(tempfile.mkdtemp(prefix="sim-child-"), "child.pid")
        self.addCleanup(shutil.rmtree, os.path.dirname(child_path), True)
        set_env(self, FAKE_SIM_SLEEP="0.3", FAKE_SIM_CHILD=child_path)
        h = self.harness()
        h.at(0)
        child = child_pid(self, child_path)
        self.assertTrue(pid_alive(child))
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished"))
        self.assertTrue(wait_for(lambda: not pid_alive(child), 5))

    def test_a_saved_simulation_is_carried_after_a_restart_only_within_7200_blocks(self):
        B = GOLDEN["golden2"]
        for age, carried in ((7200, True), (7201, False)):
            with self.subTest(age=age):
                out = os.path.join(tempfile.mkdtemp(prefix="loop-test-"), "out")
                self.addCleanup(shutil.rmtree, os.path.dirname(out), True)
                os.makedirs(os.path.join(out, "sim"))
                saved = {"complete": True, "sim_block": B - age, "sim_s": 12.5, "label": f"b{B - age}",
                         "horizons": [7200, 50400, 201600], "horizons_reached": [7200, 50400, 201600],
                         "subnets": {"1": {"none": {str(x): {"alpha_yield_pct": 2.0, "price_drop_pct": 0.5}
                                                    for x in (7200, 50400, 201600)}}}}
                with open(os.path.join(out, "sim", "latest.json"), "w") as f:
                    json.dump(saved, f)
                h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 2), out=out).start()
                h.at(0)
                doc = h.latest()
                self.assertEqual("sim" in doc["sn1"], carried)
                if carried:
                    self.assertEqual(len(h.capture.lines("INFO", "carrying the saved simulation")), 1)
                    self.assertEqual(doc["meta"]["sim_age_blocks"], 7200)
                    self.assertEqual(doc["sn1"]["sim"]["none"]["d1"]["alpha_yield_pct"], 2.0)
                    self.assertIn("has no result for this subnet", doc["sn2"]["sim"]["none"]["d1"]["reason"])
                else:
                    self.assertEqual(len(h.capture.lines("INFO", "not carried")), 1)
                    self.assertNotIn("sim_block", doc["meta"])

    @needs_bin
    def test_a_saved_forecast_is_carried_only_at_the_same_step_rule_and_engine_and_a_verify_run_waits_for_its_own(self):
        # the rule and the engine count as the step does; a saved forecast that names none of one is not carried
        B = GOLDEN["golden2"]
        finer = "180:360,360"
        flag, ours = config.DEFAULTS["ROOT_SELL_RULE"], loop.sha12_file(WRAPPER)
        for step, rule, saved_rule, saved_plan, engine, carried in (
                ("360", None, flag, None, ours, True), ("720", None, flag, None, ours, False),
                ("360", None, "all", None, ours, False), ("360", "all", flag, None, ours, False),
                ("360", None, None, None, ours, False), ("360", None, flag, None, "0" * 12, False),
                ("360", None, flag, None, None, False), (finer, None, flag, finer, ours, True),
                (finer, None, flag, None, ours, False), ("360", None, flag, finer, ours, False)):
            with self.subTest(step=step, rule=rule, saved_rule=saved_rule, saved_plan=saved_plan, engine=engine):
                out = os.path.join(tempfile.mkdtemp(prefix="loop-test-"), "out")
                self.addCleanup(shutil.rmtree, os.path.dirname(out), True)
                os.makedirs(os.path.join(out, "sim"))
                cells = {str(x): {"alpha_yield_pct": 2.0, "price_drop_pct": 0.5} for x in (360, 720)}
                saved = {"complete": True, "sim_block": B, "sim_s": 60.0, "label": f"b{B}",  # too long to wait for its like
                         "horizons": [360, 720], "horizons_reached": [360, 720],
                         "forecast": {"step_k": 360, "mode": "fast", "scenarios": ["miners_hold", "miners_sell"],
                                      **({"root_sell_rule": saved_rule} if saved_rule else {}),
                                      **({"step_plan": saved_plan} if saved_plan else {})},
                         "subnets": {"1": {"root": cells, "root-miner": cells}},  # the simulator's names
                         **({"engine": engine} if engine else {})}
                with open(os.path.join(out, "sim", "latest.json"), "w") as f:
                    json.dump(saved, f)
                h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 2), out=out,
                            env={"SIM_CMD": "", "HORIZONS": "360,720", "FORECAST_STEP": step,
                                 **({"ROOT_SELL_RULE": rule} if rule else {})}).start()
                h.at(0)
                doc = h.latest()
                self.assertEqual(h.capture.lines("WARN", "is not used"), [])  # the saved file itself loads
                waited = h.capture.lines("INFO", "computing the forecast before the file")
                last = int(step.split(",")[-1])
                self.assertEqual((doc["meta"]["forecast"]["step_k"], doc["meta"]["step"]), (last, last))
                self.assertEqual(doc["meta"]["forecast"].get("step_plan"), step if step == finer else None)
                # the file names the rule this run uses, carried (the saved file's, read back by load) or new
                self.assertEqual(doc["meta"]["forecast"]["root_sell_rule"], rule or flag)
                if carried:
                    self.assertEqual(len(h.capture.lines("INFO", "carrying the saved simulation")), 1)
                    self.assertEqual(len(waited), 0)
                    self.assertEqual(doc["sn1"]["sim"]["miners_hold"]["b360"]["alpha_yield_pct"], 2.0)
                else:
                    made = (f"FORECAST_STEP={saved_plan or 360}, ROOT_SELL_RULE={saved_rule or '(none named)'}, "
                            f"engine {engine or '(none named)'}")
                    runs = f"FORECAST_STEP={step}, ROOT_SELL_RULE={rule or flag}, engine {ours}"
                    # the forecast this run then made is saved with this engine's name
                    self.assertEqual(read_json(os.path.join(out, "sim", "latest.json"))["engine"], ours)
                    self.assertEqual(len(h.capture.lines("INFO", f"was made with {made} and this run uses {runs}: "
                                                                 "not carried")), 1)
                    self.assertEqual(len(waited), 1)
                    self.assertNotEqual(doc["sn1"]["sim"]["miners_hold"]["b360"]["alpha_yield_pct"], 2.0)

    def test_the_gamma_add_on_is_merged_into_the_simulation_copy_only(self):
        seed = golden_seed("golden2")
        arch = read_json(os.path.join(FIX, "gamma", "golden2-gamma-9631888-arch.json"))
        served = dict(seed, kv={**seed["kv"], **arch["kv"]})
        set_env(self, FAKE_SIM_SLEEP="2.0")
        h = self.harness(blocks=[fake_node.block_from_seed(served)])
        h.at(0)
        self.assertEqual(h.latest()["meta"]["calls"], 4)
        addon = h.node.posts[3]
        self.assertEqual([m for m, _ in addon], ["state_queryStorageAt"])
        self.assertEqual(addon[0][1][1], seed["hash"])
        keys = gamma.derive_keys(seed)
        self.assertEqual(sorted(addon[0][1][0]), sorted(keys))
        copy = read_json(os.path.join(h.out, "sim", f"run-{seed['block']}", "seed.json"))
        stored = {k: v for k, v in arch["kv"].items() if v is not None}
        self.assertTrue(all(copy["kv"].get(k) == v for k, v in stored.items()))
        self.assertEqual(len(keys), 27)

    def test_a_failed_add_on_read_gives_one_warning_and_the_simulation_starts_without_it(self):
        h = self.harness(fail=None)
        h.node.fail = lambda n, post: (500, b"busy") if n == 4 else None
        h.at(0)
        warns = h.capture.lines("WARN", "gamma add-on")
        self.assertEqual(len(warns), 1)
        self.assertIn("starts without it", warns[0])
        self.assertEqual(len(h.capture.lines("INFO", "flags=sim_started")), 1)
        self.assertEqual(h.latest()["meta"]["calls"], 4)

    def test_the_run_cap_reached_at_the_add_on_post_still_writes_the_block_file(self):
        # With BATCH_REQUESTS 14 the storage of one block takes 2 posts: head, info and storage are 4
        # posts, and the gamma add-on read would be the 5th, past a run cap of 4.
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 3),
                    env={"SIM_CMD": SIM_CMD, "BATCH_REQUESTS": "14", "MAX_CALLS": "4"})

        def sleep(s):
            h.waits.append(s)
            h.node.head += 1

        h.loop.sleep = sleep
        self.assertEqual(h.loop.run(), loop.EXIT_RUN_CAP)
        B = GOLDEN["golden2"]
        self.assertEqual((len(h.node.posts), h.loop.rpc.run_calls), (4, 4))
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json"])
        doc, _ = check_file(self, os.path.join(h.out, "dtaostats.json"))
        self.assertEqual((doc["block"], doc["meta"]["calls"], doc["meta"]["stale"]), (B, 4, False))
        self.assertEqual(len(h.capture.lines("WARN", f"no simulation starts from block {B}")), 1)
        self.assertEqual(h.capture.lines("INFO", "sim_started"), [])
        errors = h.capture.lines("ERROR", "STOP RUN_CALL_CAP")
        self.assertEqual(len(errors), 1)
        self.assertIn("the run cap of 4 posts: 4 sent", errors[0])

    def test_the_head_check_leaves_out_the_add_on_post_so_the_block_within_the_cap_is_written(self):
        # head, info and storage are 3 posts, within a run cap of 3; the add-on read alone would pass it
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 3),
                    env={"SIM_CMD": SIM_CMD, "MAX_CALLS": "3"})

        def sleep(s):
            h.waits.append(s)
            h.node.head += 1

        h.loop.sleep = sleep
        self.assertEqual(h.loop.run(), loop.EXIT_RUN_CAP)
        B = GOLDEN["golden2"]
        self.assertEqual((len(h.node.posts), h.loop.rpc.run_calls), (3, 3))
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json"])
        self.assertEqual(len(h.capture.lines("WARN", f"no simulation starts from block {B}")), 1)
        self.assertEqual(h.capture.lines("INFO", "sim_started"), [])
        self.assertIn("the run cap of 3 posts: 3 sent", h.capture.lines("ERROR", "STOP RUN_CALL_CAP")[0])

    def test_a_refused_add_on_post_still_writes_the_block_file_then_stops_reading(self):
        # posts 1-3 read the block; post 4, the gamma add-on read, is refused, and so is any later one
        h = self.harness(fail=None)
        h.node.fail = lambda n, post: (429, b"too many requests") if n >= 4 else None
        B = GOLDEN["golden2"]
        self.assertIsNone(h.at(0))
        self.assertEqual(h.block_files(), [f"dtaostats-{B}.json"])
        self.assertEqual([m for m, _ in h.node.posts[3]], ["state_queryStorageAt"])
        doc, _ = check_file(self, os.path.join(h.out, "dtaostats.json"))
        self.assertEqual((doc["block"], doc["meta"]["stale"], doc["meta"]["stale_since"]), (B, True, B + 1))
        self.assertEqual(len(h.capture.lines("ERROR", "HTTP 429")), 1)
        self.assertEqual(h.capture.lines("INFO", "sim_started"), [])
        self.assertIsNone(h.loop.sims.proc)
        for i in (1, 2):
            self.assertIsNone(h.at(i))
        self.assertEqual(len(h.node.posts), 4)

    def test_no_sim_means_no_process_and_no_add_on_read(self):
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 2),
                    env={"SIM_CMD": "off"}).start()
        h.at(0)
        self.assertEqual(h.latest()["meta"]["calls"], 3)
        self.assertIsNone(h.loop.sims.proc)
        self.assertEqual(os.listdir(os.path.join(h.out, "sim")), [])


FAKE_NODE = os.path.join(LOOP_DIR, "fake_node.py")
LOOP_PY = os.path.join(LOOP_DIR, "loop.py")
GOLDEN2_SEED = os.path.join(FIX, "golden2", f"seed-{GOLDEN['golden2']}.json")


def loopback_only():
    """True when this process's network namespace has the loopback interface and nothing else."""
    try:
        return [name for _, name in socket.if_nameindex()] == ["lo"]
    except OSError:
        return False


def loopback_up():
    """Bring up the loopback interface of this network namespace (it starts down in a new one)."""
    get_flags, set_flags, up = 0x8913, 0x8914, 0x1
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        flags = struct.unpack("16sh22x", fcntl.ioctl(s, get_flags, struct.pack("16sh22x", b"lo", 0)))[1]
        if not flags & up:
            fcntl.ioctl(s, set_flags, struct.pack("16sh22x", b"lo", flags | up))
    finally:
        s.close()


class Forecast(unittest.TestCase):
    """The default simulation (SIM_CMD empty): the forecast, both sell scenarios from one run, the first
    file waiting for it, the shared sim columns, meta.forecast and the CSV beside the JSON."""

    def test_the_shared_sim_columns_are_14_for_three_horizons_in_the_agreed_order(self):
        cols = document.sim_columns((7200, 50400, 201600))
        self.assertEqual(len(cols), 14)
        self.assertEqual(cols[:4], ["sim.miners_hold.d1.price_drop_pct", "sim.miners_hold.d1.alpha_yield_pct",
                                    "sim.miners_hold.w1.price_drop_pct", "sim.miners_hold.w1.alpha_yield_pct"])
        self.assertEqual(cols[6], "sim.miners_sell.d1.price_drop_pct")
        self.assertEqual(cols[-2:], ["sim.miners_hold.w4.net_yield_pct", "sim.miners_sell.w4.est_yield_pct"])
        self.assertEqual([document.horizon_key(h) for h in (7200, 50400, 201600, 360)], ["d1", "w1", "w4", "b360"])
        header = document.csv_header((7200, 50400, 201600))
        self.assertEqual(header[:15], ["netuid", *legacy.LEGACY_KEYS])
        self.assertEqual(header[-2:], ["block", "sim.run_id"])

    def test_the_run_id_hash_is_the_agreed_one(self):
        self.assertEqual(document.scenario_set_hash12(["miners_hold", "miners_sell"]), "90bd7616a33e")
        sim = {"sim_block": 9650300, "sim_s": 10.1, "forecast": {"step_k": 1800, "mode": "fast",
                                                                  "scenarios": ["miners_hold", "miners_sell"]}}
        fc = document.forecast_meta(sim, (7200, 50400, 201600))
        self.assertEqual(fc["run_id"], "9650300-1800-90bd7616a33e")
        self.assertEqual((fc["base_block"], fc["step_k"], fc["mode"], fc["horizons"]),
                         (9650300, 1800, "fast", [7200, 50400, 201600]))
        self.assertIsNone(document.forecast_meta({"sim_block": 1, "sim_s": 1.0}, (10,)))
        # a result that names no rule (one from before the key) publishes none; one that names
        # it publishes it last, one key more, and every other key as before
        self.assertNotIn("root_sell_rule", fc)
        named = document.forecast_meta({**sim, "forecast": {**sim["forecast"], "root_sell_rule": "chain-flag"}},
                                       (7200, 50400, 201600))
        self.assertEqual(list(named), [*fc, "root_sell_rule"])
        self.assertEqual(({k: v for k, v in named.items() if k != "root_sell_rule"}, named["root_sell_rule"]),
                         (fc, "chain-flag"))
        # finer steps near the start: named last, and part of the run id, so it is not the plain step's
        plan = "20:7200,60:50400,360"
        finer = document.forecast_meta({**sim, "forecast": {**sim["forecast"], "step_k": 360, "step_plan": plan}},
                                       (7200, 50400, 201600))
        self.assertEqual((list(finer), finer["step_plan"]), ([*fc, "step_plan"], plan))
        self.assertEqual(finer["run_id"], "9650300-360-" + document.scenario_set_hash12(["miners_hold", "miners_sell", plan]))
        self.assertRegex(finer["run_id"], SCHEMA["$defs"]["meta"]["properties"]["forecast"]["properties"]["run_id"]["pattern"])

    def test_the_yield_after_the_price_change(self):
        cell = {"alpha_yield_pct": 2.0, "price_drop_pct": 10.0}
        self.assertAlmostEqual(document.forecast_yield(cell, "net_yield_pct")["net_yield_pct"], 102 * 0.9 - 100)
        self.assertNotIn("net_yield_pct", cell)  # the carried cell is not changed
        for key in ("alpha_yield_pct", "price_drop_pct"):
            none = document.forecast_yield({**cell, key: None, "reason": "why"}, "est_yield_pct")
            self.assertEqual((none["est_yield_pct"], none["reason"]), (None, "why"))

    def test_yield_4wpct_is_miners_sells_4_week_est_yield_by_the_one_selling_rule(self):
        group = {"miners_hold": {"d1": {"price_drop_pct": 1.0},
                                 "w4": {"price_drop_pct": 3.0, "net_yield_pct": -1.5}},
                 "miners_sell": {"d1": {"price_drop_pct": 2.0},
                                 "w4": {"price_drop_pct": 5.0, "est_yield_pct": -3.25}}}
        self.assertEqual(document.YIELD_4WPCT_SOURCE, ("miners_sell", "est_yield_pct"))
        self.assertEqual(document.yield_4wpct(group), -3.25)
        self.assertIsNone(document.yield_4wpct(None))
        self.assertIsNone(document.yield_4wpct({"miners_hold": group["miners_hold"]}))  # never the hold scenario
        self.assertIsNone(document.yield_4wpct({"miners_sell": {"d1": {"price_drop_pct": 2.0}}}))
        self.assertIsNone(document.yield_4wpct({"miners_sell": {"w4": {"price_drop_pct": None, "est_yield_pct": None}}}))

    def test_a_row_takes_yield_4wpct_from_its_forecast_and_keeps_the_key_in_its_place(self):
        cells = {"7200": {"alpha_yield_pct": 0.1, "price_drop_pct": 1.0},
                 "201600": {"alpha_yield_pct": 2.0, "price_drop_pct": 10.0}}
        sim = {"sim_block": 100, "sim_s": 1.0, "horizons_reached": [7200, 201600],
               "subnets": {"1": {"root": {**cells, "201600": {"alpha_yield_pct": 2.0, "price_drop_pct": 4.0}},
                                 "root-miner": cells}}}
        groups, carried = document.sim_groups(sim, [1, 2], (7200, 201600), 100)
        self.assertTrue(carried)
        part = {"legacy": dict.fromkeys(legacy.LEGACY_KEYS, 0.0), "observed": {}, "drain_note": None}
        row = document.assemble_row(part, None, groups[1])
        self.assertAlmostEqual(row["yield_4wpct"], 102 * 0.9 - 100)
        self.assertEqual(row["yield_4wpct"], row["sim"]["miners_sell"]["w4"]["est_yield_pct"])
        self.assertNotEqual(row["yield_4wpct"], row["sim"]["miners_hold"]["w4"]["net_yield_pct"])  # not hold's
        self.assertEqual(tuple(row)[:14], legacy.LEGACY_KEYS)
        self.assertIsNone(document.assemble_row(part, None, groups[2])["yield_4wpct"])  # no result
        self.assertIsNone(document.assemble_row(part, None, None)["yield_4wpct"])  # no forecast
        self.assertEqual(part["legacy"]["yield_4wpct"], 0.0)  # the parts are not changed

    def test_a_row_ends_with_the_pages_flat_keys_from_numbers_it_already_holds(self):
        cells = {"7200": {"alpha_yield_pct": 0.1, "price_drop_pct": 1.0},
                 "50400": {"alpha_yield_pct": 0.7, "price_drop_pct": 3.0},
                 "201600": {"alpha_yield_pct": 2.0, "price_drop_pct": 10.0}}
        sold = {h: {"alpha_yield_pct": 9.0, "price_drop_pct": 90.0} for h in cells}  # miners_sell: never the page's
        sim = {"sim_block": 100, "sim_s": 1.0, "horizons_reached": [7200, 50400, 201600],
               "subnets": {"1": {"root": cells, "root-miner": sold}}}
        groups, _ = document.sim_groups(sim, [1, 2], (7200, 50400, 201600), 100)
        observed = {"moving_price": 0.25, "registered_at": 1234, "alpha_protocol": 7.5, "yield_per_day": 0.09,
                    "yield_per_week": 0.63, "yield_per_4week": 2.52, "yield_per_year": 32.9}
        part = {"legacy": dict.fromkeys(legacy.LEGACY_KEYS, 0.0), "observed": observed, "drain_note": None,
                "page": {"miner_burn": 12.5}}
        row = document.assemble_row(part, {}, groups[1])
        self.assertEqual(tuple(row), (*legacy.LEGACY_KEYS, "observed", "drain_note", "next", "sim", *document.PAGE_KEYS))
        hold = row["sim"]["miners_hold"]
        self.assertEqual({k: row[k] for k in document.PAGE_KEYS}, {
            "moving_price": 0.25, "registered_at": 1234, "alpha_protocol": 7.5, "yield_per_day": 0.09,
            "yield_per_week": hold["w1"]["alpha_yield_pct"], "yield_per_4week": hold["w4"]["alpha_yield_pct"],
            "price_drop_one_day": hold["d1"]["price_drop_pct"], "price_drop_one_week": hold["w1"]["price_drop_pct"],
            "price_drop_four_weeks": hold["w4"]["price_drop_pct"],
            "net_yield_per_4week": hold["w4"]["net_yield_pct"],
            "yield_per_year": row["yield_per_year"], "miner_burn": 12.5})
        self.assertAlmostEqual(row["yield_per_year"], 2.0 * 365 / 28, places=12)
        # the week and longer are the simulated yields, not the day's rate times 7, 28 or 365 (observed keeps those)
        self.assertEqual((row["yield_per_week"], row["yield_per_4week"]), (0.7, 2.0))
        self.assertEqual(row["observed"], observed)
        self.assertAlmostEqual(row["net_yield_per_4week"], 102 * 0.9 - 100)
        self.assertIsInstance(row["registered_at"], int)
        # a key whose value is not a number is left out: no forecast, a subnet the run has no result for, a null
        bare = document.assemble_row(part, {}, None)
        self.assertEqual([k for k in document.PAGE_KEYS if k in bare], [*document.PAGE_OBSERVED, "miner_burn"])
        self.assertEqual(tuple(bare)[-5:], (*document.PAGE_OBSERVED, "miner_burn"))
        none = document.assemble_row(part, {}, groups[2])
        self.assertEqual([k for k in document.PAGE_KEYS if k in none], [*document.PAGE_OBSERVED, "miner_burn"])
        old = {"legacy": part["legacy"], "observed": {"moving_price": None, "registered_at": 5}, "drain_note": None}
        self.assertEqual([k for k in document.PAGE_KEYS if k in document.assemble_row(old, {}, None)], ["registered_at"])
        with open(os.path.join(REPO, "schema", "dtaostats-native.schema.json")) as f:
            props = json.load(f)["$defs"]["subnet"]
        self.assertTrue(set(document.PAGE_KEYS) <= set(props["properties"]))
        self.assertFalse(set(document.PAGE_KEYS) & set(props["required"]))  # optional: absent = a blank cell

    @needs_bin
    def test_yield_4wpct_is_filled_from_a_4_week_forecast_and_named_pending_only_while_null(self):
        blocks = fake_node.chain_from_seed(golden_seed("golden2"), 2)
        h = Harness(self, blocks, env={"SIM_CMD": "", "HORIZONS": "7200,201600", "FORECAST_STEP": "7200"}).start()
        h.at(0)
        doc = h.latest()
        rows = {k: v for k, v in doc.items() if k.startswith("sn")}
        for key, row in rows.items():
            self.assertEqual(row.get("yield_4wpct"), row["sim"]["miners_sell"]["w4"].get("est_yield_pct"), key)
        ys = [row.get("yield_4wpct") for row in rows.values()]
        self.assertGreaterEqual(sum(isinstance(y, float) for y in ys), 100)
        self.assertEqual("yield_4wpct" in doc["meta"]["model_pending"], any(y is None for y in ys))
        with open(os.path.join(h.out, "dtaostats.csv"), newline="") as f:
            table = list(csv.reader(f))
        col = table[0].index("yield_4wpct")
        self.assertEqual([r[col] for r in table[1:]], [document.csv_cell(row["yield_4wpct"]) for row in rows.values()])

    def test_a_failed_scenario_fails_the_forecast_with_no_file(self):
        d = tempfile.mkdtemp(prefix="forecast-")
        self.addCleanup(shutil.rmtree, d, True)
        seed = os.path.join(d, "seed.json")
        with open(seed, "w") as f:
            f.write("{}")
        # one after the other, the first scenario is the one that fails and is named
        p = subprocess.run([sys.executable, "-I", config.FORECAST_PY, "--parallel", "off", "/bin/false", "360", seed,
                            seed, d, "--label", "b1", "--blocks", "10", "--horizons", "10", "--scenario", "none"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("forecast: miners_hold (--scenario root) exited 1", p.stderr)
        self.assertFalse(os.path.exists(os.path.join(d, "sim-b1.json")))
        # side by side both fail at once: the first seen is named (either one), still exit 1 and no file
        p = subprocess.run([sys.executable, "-I", config.FORECAST_PY, "--parallel", "on", "/bin/false", "360", seed,
                            seed, d, "--label", "b2", "--blocks", "10", "--horizons", "10", "--scenario", "none"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        named = r"^forecast: (miners_hold \(--scenario root\)|miners_sell \(--scenario root-miner\)) exited 1: "
        self.assertRegex(p.stderr, named)
        self.assertEqual(len(p.stderr.splitlines()), 1)
        self.assertFalse(os.path.exists(os.path.join(d, "sim-b2.json")))
        p = subprocess.run([sys.executable, "-I", config.FORECAST_PY, "/bin/true", "0", seed, seed, d, "--label", "x"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("is not a positive block count", p.stderr)

    @needs_bin
    def test_the_first_file_waits_for_the_forecast_and_carries_both_scenarios_and_the_csv(self):
        blocks = fake_node.chain_from_seed(golden_seed("golden2"), 4)
        h = Harness(self, blocks, env={"SIM_CMD": "", "HORIZONS": "360,720", "FORECAST_STEP": "360"}).start()
        B = GOLDEN["golden2"]
        h.at(0)
        doc = h.latest()
        meta = doc["meta"]
        self.assertNotIn("sim", meta["model_pending"])
        fc = meta["forecast"]
        self.assertEqual(fc["run_id"], f"{B}-360-90bd7616a33e")
        self.assertEqual((fc["base_block"], fc["step_k"], fc["mode"], fc["scenarios"], fc["horizons"]),
                         (B, 360, "fast", ["miners_hold", "miners_sell"], [360, 720]))
        # the published file names the rule the loop gave the forecast (the default, chain-flag)
        self.assertEqual(list(fc), ["run_id", "base_block", "step_k", "mode", "seconds", "scenarios", "horizons",
                                    "root_sell_rule", "chain_settings"])
        self.assertEqual(fc["root_sell_rule"], "chain-flag")
        # golden-2 holds no root payout, so what validators keep is not known: root sells its whole payout. The file
        # leaves the key out and says why, never 0; one WARN line and the status say it too
        self.assertIn("no root payout on record at the start block can be used",
                      meta["native_null_reasons"]["meta"]["validators_keep_pct"])
        self.assertEqual(len(h.capture.lines("WARN", f"ROOT_PAYOUTS_MISSING: no root payout on record at block {B} can be used ")), 1)
        self.assertIn("in which root sells its whole payout", health.check(h.out)[1])
        # the chain's switches at the start block, from the engine: in the file, and in one log line
        self.assertEqual(list(fc["chain_settings"]), list(simrunner.CHAIN_SETTINGS))
        self.assertEqual(h.capture.lines("INFO", "chain settings at block "),
                         [f"chain settings at block {B}, held through the forecast: "
                          f"{simrunner.settings_text(fc['chain_settings'])}"])
        self.assertEqual(meta["step"], 360)
        self.assertNotIn("step", meta["native_null_reasons"]["meta"])
        self.assertEqual((meta["sim_block"], meta["sim_age_blocks"]), (B, 0))
        self.assertEqual(len(h.capture.lines("INFO", "computing the forecast before the file")), 1)
        # the start line names the setting, and the first finished forecast says how it ran (once:
        # every later one here runs the same way)
        self.assertIn(" sim=on forecast_parallel=auto root_sell_rule=chain-flag choices=",
                      h.capture.lines("INFO", "start version=")[0])
        way = h.capture.lines("INFO", "the forecast ran its two scenarios ")
        cores = forecast.usable_cores()
        how = "side by side" if cores >= 2 else "one after the other"
        self.assertEqual(way, [f"the forecast ran its two scenarios {how} (usable cores: {cores}, "
                               "FORECAST_PARALLEL=auto)"])
        rows = {k: v for k, v in doc.items() if k.startswith("sn")}
        # no 4-week horizon here, so no row has yield_4wpct and model_pending names it
        self.assertFalse(any("yield_4wpct" in row for row in rows.values()))
        self.assertIn("yield_4wpct", meta["model_pending"])
        filled = 0
        for key, row in rows.items():
            sim = row["sim"]
            self.assertEqual(list(sim), ["miners_hold", "miners_sell"], key)
            for name, last_key in (("miners_hold", "net_yield_pct"), ("miners_sell", "est_yield_pct")):
                self.assertEqual(list(sim[name]), ["b360", "b720"])
                self.assertEqual(last_key in sim[name]["b720"], "reason" not in sim[name]["b720"])
                self.assertNotIn(last_key, sim[name]["b360"])
                if isinstance(sim[name]["b720"].get("price_drop_pct"), float):
                    filled += 1
        self.assertGreaterEqual(filled, 2 * 100)
        # the CSV beside it: the same rows, in the same order, with the same values
        with open(os.path.join(h.out, "dtaostats.csv"), newline="") as f:
            table = list(csv.reader(f))
        header, body = table[0], table[1:]
        self.assertEqual(header, document.csv_header((360, 720)))
        self.assertEqual(len([c for c in header if c.startswith("sim.")]), 2 * (2 * 2 + 1) + 1)  # + sim.run_id
        self.assertEqual([r[0] for r in body], [k[2:] for k in rows])
        for r in body:
            row = rows["sn" + r[0]]
            got = dict(zip(header, r))
            self.assertEqual(got["block"], str(B))
            self.assertEqual(got["sim.run_id"], fc["run_id"])
            for k in legacy.LEGACY_KEYS:
                self.assertEqual(got[k], document.csv_cell(row.get(k)), k)
            for col in document.sim_columns((360, 720)):
                _, name, hz, field = col.split(".")
                v = row["sim"][name][hz].get(field)
                self.assertEqual(got[col], "" if v is None else repr(v) if isinstance(v, float) else str(v), col)

    def forecast_loop(self, **env):
        """A loop that has written its first file, with the forecast from that block. What it writes into the latest
        file alone goes to self.early."""
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 6),
                    env={"SIM_CMD": "", "HORIZONS": "360,720", "FORECAST_STEP": "360", **env}).start()
        self.early, real = [], document.write_latest

        def write_latest(out_dir, block, data):
            real(out_dir, block, data)
            self.early.append((block, json.loads(data), os.path.exists(os.path.join(out_dir, "blocks", f"dtaostats-{block}.json"))))

        patch = mock.patch.object(document, "write_latest", write_latest)
        patch.start()
        self.addCleanup(patch.stop)
        h.at(0)
        self.early.clear()
        return h

    def ages(self, h):
        return [ln.split("sim_age=")[1].split()[0] for ln in h.capture.lines("INFO", "block=")]

    @needs_bin
    def test_every_file_carries_the_forecast_of_its_own_block_while_the_forecast_keeps_pace(self):
        h, B = self.forecast_loop(), GOLDEN["golden2"]
        for i in (1, 2):
            h.at(i)
            meta = h.latest()["meta"]
            self.assertEqual((meta["sim_block"], meta["sim_age_blocks"], meta["forecast"]["base_block"]), (B + i, 0, B + i))
            self.assertFalse(h.loop.sims.running)
            # before it, the latest file had the chain's numbers of the block with the last forecast, and the numbered
            # file was not there yet: that one is written once
            (early, doc, numbered), whole = self.early
            self.assertEqual((early, doc["meta"]["block"], doc["meta"]["sim_block"], numbered), (B + i, B + i, B + i - 1, False))
            self.assertEqual(whole[0], B + i)
            self.assertEqual({k: v["next"] for k, v in doc.items() if k.startswith("sn")},
                             {k: v["next"] for k, v in h.latest().items() if k.startswith("sn")})
            self.early.clear()
        self.assertEqual(self.ages(h), ["0", "0", "0"])
        self.assertEqual(len(h.capture.lines("INFO", "computing the forecast before the file")), 1)  # said at the start only
        self.assertIn("; forecast from this block", health.check(h.out)[1])

    @needs_bin
    def test_a_forecast_that_does_not_keep_pace_runs_beside_the_blocks(self):
        h, B = self.forecast_loop(), GOLDEN["golden2"]
        h.loop.sims.current["sim_s"] = loop.WAIT_SECONDS  # the last one took too long to wait for
        h.at(1)
        self.assertEqual(h.latest()["meta"]["sim_age_blocks"], 1)
        self.assertEqual(len(self.early), 1)  # the block's file at once, and no latest file before it
        self.assertTrue(h.capture.lines("INFO", f"block={B + 1} ")[0].endswith("sim_started"))
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished", 60))
        self.assertLess(h.loop.sims.current["sim_s"], loop.WAIT_SECONDS)
        h.at(2)  # that one was quick again
        self.assertEqual(self.ages(h), ["0", "1", "0"])
        h.at(4)  # a block was missed: its file does not wait and it starts no forecast, so the newest one has its own
        self.assertEqual(self.ages(h)[3:], ["1", "0"])
        missed = h.capture.lines("INFO", f"block={B + 3} ")[0]
        self.assertIn("catch_up", missed)
        self.assertNotIn("sim_started", missed)

    @needs_bin
    def test_the_wait_for_a_forecast_has_an_end_and_the_run_goes_on(self):
        h, B = self.forecast_loop(), GOLDEN["golden2"]
        h.loop.sims.cmd = ("sh", "-c", "sleep 60", "forecast")  # one that hangs
        with mock.patch.object(loop, "WAIT_SECONDS", h.loop.sims.current["sim_s"] + 3):
            t = time.monotonic()
            h.at(1)
        self.assertLess(time.monotonic() - t, 30)
        self.assertEqual(h.latest()["meta"]["sim_age_blocks"], 1)
        self.assertTrue(h.loop.sims.running)
        self.assertTrue(h.capture.lines("INFO", f"block={B + 1} ")[0].endswith("sim_started"))

    @needs_bin
    def test_no_file_waits_for_the_exact_engine_and_each_horizon_is_published_as_it_is_reached(self):
        h = Harness(self, fake_node.chain_from_seed(golden_seed("golden2"), 4),
                    env={"SIM_CMD": "", "HORIZONS": "20,400", "FORECAST_STEP": "1", "FORECAST_PARALLEL": "on"}).start()
        B = GOLDEN["golden2"]
        self.assertEqual(len(h.capture.lines("INFO", "the exact engine makes the forecast (FORECAST_STEP=1)")), 1)
        h.at(0)
        self.assertIn("sim", h.latest()["meta"]["model_pending"])
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "updated", 60))
        h.at(1)
        doc = h.latest()
        self.assertEqual((doc["meta"]["sim_block"], doc["meta"]["native_horizons_reached"], doc["meta"]["forecast"]["mode"]),
                         (B, [20], "exact"))
        for name in ("miners_hold", "miners_sell"):
            self.assertIsInstance(doc["sn1"]["sim"][name]["b20"]["price_drop_pct"], float)
            self.assertEqual(doc["sn1"]["sim"][name]["b400"]["reason"], simrunner.NOT_REACHED)
        self.assertTrue(wait_for(lambda: h.loop.sims.poll() == "finished", 120))
        h.at(2)
        meta = h.latest()["meta"]
        self.assertEqual((meta["sim_age_blocks"], meta["native_horizons_reached"], meta["forecast"]["step_k"]), (2, [20, 400], 1))


# A stand-in for "<BIN> simulate" (ForecastSideBySide): it notes "start", "end" or "fail" with its scenario, pid,
# time, the --root-sell value it got ("-" for none) and how many --root-sell it got in FAKE_LOG, sleeps
# FAKE_SLEEP_<root|root_miner> seconds, exits 3 for the scenario in FAKE_FAIL, else writes a complete final file with
# two subnets of cells for its scenario and meta.root_sell_rule as simulate does (FAKE_RULE, if set, instead).
FAKE_SIMULATE = r'''
import json, os, sys, time
a = sys.argv[1:]
assert a[0] == "simulate", a
d, scen, label = a[3], a[a.index("--scenario") + 1], a[a.index("--label") + 1]
rs = a[a.index("--root-sell") + 1] if "--root-sell" in a else "-"
def note(word):
    with open(os.environ["FAKE_LOG"], "a") as f:
        f.write(f"{word} {scen} {os.getpid()} {time.monotonic():.6f} {rs} {a.count('--root-sell')}\n")
note("start")
time.sleep(float(os.environ.get("FAKE_SLEEP_" + scen.replace("-", "_"), "0")))
if os.environ.get("FAKE_FAIL") == scen:
    print("fake failure of " + scen, file=sys.stderr)
    note("fail")
    sys.exit(3)
cells = {"7200": {"price_drop_pct": 1.5 if scen == "root" else 2.5, "alpha_yield_pct": 0.25}}
doc = {"meta": {"sim_block": 100, "complete": True, "horizons": [7200], "blocks_run": 7200,
                "root_sell_rule": os.environ.get("FAKE_RULE", "all" if rs == "-" else rs),
                **({"step_plan": a[a.index("--step") + 1]} if "--step" in a else {}),
                **json.loads(os.environ.get("FAKE_META_" + scen.replace("-", "_"), "{}"))},
       "subnets": {"1": {scen: cells}, "2": {scen: {"7200": {"price_drop_pct": None, "alpha_yield_pct": None}}}}}
with open(os.path.join(d, f"sim-{label}.json"), "w") as f:
    json.dump(doc, f)
note("end")
'''


class ForecastSideBySide(unittest.TestCase):
    """forecast.py runs its two scenarios side by side (FORECAST_PARALLEL, forecast.py --parallel):
    both at once, the first failure seen stops the other, one after the other on one usable core, and the same
    merged file either way. A fake simulate stands in for the binary."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="forecast-sbs-")
        script = os.path.join(self.dir, "fake_simulate.py")
        with open(script, "w") as f:
            f.write(FAKE_SIMULATE)
        self.bin = os.path.join(self.dir, "fake-bin")
        with open(self.bin, "w") as f:
            f.write(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} -I {shlex.quote(script)} \"$@\"\n")
        os.chmod(self.bin, 0o755)
        self.seed = os.path.join(self.dir, "seed.json")
        with open(self.seed, "w") as f:
            f.write("{}")
        self.log = os.path.join(self.dir, "fake.log")

    def tearDown(self):
        shutil.rmtree(self.dir, True)

    def run_forecast(self, mode, label, lead=(), tail=(), step="1800", **env):
        out = os.path.join(self.dir, label)
        os.makedirs(out)
        args = (["--parallel", mode] if mode else []) + [*lead, self.bin, step, self.seed, self.seed, out, "--label",
                                                        label, "--blocks", "7200", "--horizons", "7200", "--scenario",
                                                        "none", *tail]
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, "-I", config.FORECAST_PY, *args], capture_output=True, text=True,
                           env={**os.environ, "FAKE_LOG": self.log, **env}, timeout=60)
        took = time.monotonic() - t0
        final = os.path.join(out, f"sim-{label}.json")
        doc = None
        if os.path.exists(final):
            with open(final) as f:
                doc = json.load(f)
        return p, doc, took

    def notes(self):
        with open(self.log) as f:
            return [ln.split() for ln in f.read().splitlines()]

    def gone(self, pid):
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return True
        os.kill(int(pid), signal.SIGKILL)  # a leftover run: stop it, so the test leaves nothing behind
        return False

    def test_a_comparison_is_no_forecast(self):
        both = {f"FAKE_META_{s}": json.dumps({"comparison": {"what": "a comparison"}}) for s in ("root", "root_miner")}
        p, doc, _ = self.run_forecast("on", "compared", **both)
        self.assertEqual((p.returncode, doc), (1, None))
        self.assertIn("its result is a comparison (--compare), never a forecast", p.stderr)
        p, doc, _ = self.run_forecast("on", "asked", lead=["--compare", "old-sharing"])
        self.assertEqual((p.returncode, doc), (1, None))

    def test_side_by_side_runs_both_at_once_and_records_it(self):
        p, doc, _ = self.run_forecast("on", "on1", FAKE_SLEEP_root="0.6", FAKE_SLEEP_root_miner="0.6")
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        notes = self.notes()
        self.assertEqual(sorted((n[0], n[1]) for n in notes),
                         [("end", "root"), ("end", "root-miner"), ("start", "root"), ("start", "root-miner")])
        starts = [float(n[3]) for n in notes if n[0] == "start"]
        ends = [float(n[3]) for n in notes if n[0] == "end"]
        self.assertLess(max(starts), min(ends))  # the second run started before the first one ended
        fc = doc["meta"]["forecast"]
        self.assertEqual((fc["parallel"], fc["cores"]), (True, forecast.usable_cores()))
        self.assertEqual(list(fc["seconds"]), ["miners_hold", "miners_sell"])
        self.assertTrue(all(s >= 0.6 for s in fc["seconds"].values()), fc)
        self.assertGreaterEqual(fc["wall_seconds"], max(fc["seconds"].values()))
        self.assertEqual(sorted(doc["subnets"]), ["1", "2"])
        self.assertEqual(list(doc["subnets"]["1"]), ["root", "root-miner"])  # in SCENARIOS order, not end order

    def test_one_after_the_other_never_overlaps(self):
        p, doc, _ = self.run_forecast("off", "off1", FAKE_SLEEP_root="0.2", FAKE_SLEEP_root_miner="0.2")
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertEqual([(n[0], n[1]) for n in self.notes()],
                         [("start", "root"), ("end", "root"), ("start", "root-miner"), ("end", "root-miner")])
        fc = doc["meta"]["forecast"]
        self.assertEqual(fc["parallel"], False)
        self.assertGreaterEqual(fc["wall_seconds"], sum(fc["seconds"].values()) - 0.01)

    def test_a_failure_side_by_side_stops_the_other_run_and_names_the_failed_one(self):
        for fail, other, name in (("root", "root_miner", "miners_hold (--scenario root)"),
                                  ("root-miner", "root", "miners_sell (--scenario root-miner)")):
            with self.subTest(fail=fail):
                open(self.log, "w").close()
                # the failing run fails after 0.5 s, so the other one has started (and noted it) by then
                p, doc, took = self.run_forecast("on", "f-" + fail, FAKE_FAIL=fail,
                                                 **{"FAKE_SLEEP_" + fail.replace("-", "_"): "0.5",
                                                    "FAKE_SLEEP_" + other: "30"})
                self.assertEqual(p.returncode, 1)
                self.assertIsNone(doc)  # no file
                self.assertEqual(p.stderr.splitlines(), [f"forecast: {name} exited 3: fake failure of {fail}"])
                self.assertLess(took, 20)  # it did not wait for the other run's 30 s
                notes = self.notes()
                self.assertEqual([n[0] for n in notes if n[1] == fail], ["start", "fail"])
                runs = [n for n in notes if n[1] != fail]
                self.assertEqual([n[0] for n in runs], ["start"])  # the other one never ended on its own
                self.assertTrue(self.gone(runs[0][2]), "the other run is still running")

    def test_a_sigterm_to_the_forecast_alone_stops_its_runs_first(self):
        # a timeout or a kill of forecast.py alone (not its process group) leaves no run behind
        for mode, started in (("on", ["root", "root-miner"]), ("off", ["root"])):
            with self.subTest(mode=mode):
                open(self.log, "w").close()
                out = os.path.join(self.dir, "term-" + mode)
                os.makedirs(out)
                p = subprocess.Popen([sys.executable, "-I", config.FORECAST_PY, "--parallel", mode, self.bin, "1800",
                                      self.seed, self.seed, out, "--label", "t", "--blocks", "7200", "--horizons",
                                      "7200", "--scenario", "none"], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     env={**os.environ, "FAKE_LOG": self.log, "FAKE_SLEEP_root": "30",
                                          "FAKE_SLEEP_root_miner": "30"})
                self.assertTrue(wait_for(lambda: len(self.notes()) == len(started), 20), self.notes())
                p.send_signal(signal.SIGTERM)
                _, err = p.communicate(timeout=20)
                self.assertEqual(p.returncode, 128 + signal.SIGTERM, err)
                notes = self.notes()
                # side by side, each run notes its own start, so either may come first: compared order-free,
                # each run's start once and no other note (none ended itself)
                self.assertEqual(sorted((n[0], n[1]) for n in notes), [("start", s) for s in started])
                self.assertEqual([n for n in notes if not self.gone(n[2])], [])  # each one stopped and waited for
                self.assertFalse(os.path.exists(os.path.join(out, "sim-t.json")))

    def test_the_sigterm_handler_raises_and_ignores_a_second_sigterm(self):
        # the stop that follows a SIGTERM is not cut short by another one
        old = signal.getsignal(signal.SIGTERM)
        try:
            with self.assertRaises(SystemExit) as e:
                forecast.on_term(signal.SIGTERM, None)
            self.assertEqual(e.exception.code, 128 + signal.SIGTERM)
            self.assertIs(signal.getsignal(signal.SIGTERM), signal.SIG_IGN)
        finally:
            signal.signal(signal.SIGTERM, old)

    def test_the_loop_logs_how_the_forecast_ran_once_and_again_only_when_it_changes(self):
        # one INFO line from a finished forecast's parallel and cores; nothing without both
        lines = []

        class Log:
            def info(self, fmt, *args):
                lines.append(fmt % args)
            debug = warning = info

        runner = simrunner.SimRunner(config.load({"OUT_DIR": self.dir, "FORECAST_PARALLEL": "on"}), [], seeder.DECLS,
                                     Log())
        for fc in (None, {"step_k": 1800}, {"parallel": True, "cores": 4}, {"parallel": True, "cores": 4},
                   {"parallel": 1, "cores": 4}, {"parallel": False, "cores": True}, {"parallel": False, "cores": 1}):
            runner._log_forecast_way(fc)
        self.assertEqual(lines, ["the forecast ran its two scenarios side by side (usable cores: 4, "
                                 "FORECAST_PARALLEL=on)",
                                 "the forecast ran its two scenarios one after the other (usable cores: 1, "
                                 "FORECAST_PARALLEL=on)"])

    def test_auto_is_side_by_side_on_2_usable_cores_and_one_after_the_other_on_1(self):
        # the exact engine hands out its horizons one by one only side by side
        for cores, step, want in ((1, "1800", False), (2, "1800", True), (4, "1800", True), (1, "1", True)):
            with self.subTest(cores=cores, step=step), mock.patch.object(forecast, "usable_cores", return_value=cores), \
                    mock.patch.dict(os.environ, {"FAKE_LOG": self.log}):
                out = os.path.join(self.dir, f"auto{cores}-{step}")
                os.makedirs(out)
                rc = forecast.main([self.bin, step, self.seed, self.seed, out, "--label", "a", "--blocks", "7200",
                                    "--horizons", "7200", "--scenario", "none"])
                self.assertEqual(rc, 0)
                with open(os.path.join(out, "sim-a.json")) as f:
                    fc = json.load(f)["meta"]["forecast"]
                self.assertEqual((fc["parallel"], fc["cores"]), (want, cores))
        with mock.patch.object(forecast, "usable_cores", return_value=1), \
                mock.patch.dict(os.environ, {"FAKE_LOG": self.log}):  # on wins over 1 core
            out = os.path.join(self.dir, "on-1core")
            os.makedirs(out)
            self.assertEqual(forecast.main(["--parallel", "on", self.bin, "1800", self.seed, self.seed, out,
                                            "--label", "a", "--scenario", "none"]), 0)
            with open(os.path.join(out, "sim-a.json")) as f:
                self.assertEqual(json.load(f)["meta"]["forecast"]["parallel"], True)

    def test_the_merged_file_is_the_same_side_by_side_and_one_after_the_other(self):
        _, on, _ = self.run_forecast("on", "same-on", FAKE_SLEEP_root="0.3")  # root ends last side by side
        _, off, _ = self.run_forecast("off", "same-off")
        self.assertEqual(json.dumps(on["subnets"]), json.dumps(off["subnets"]))
        for doc in (on, off):
            doc["meta"]["forecast"] = {k: v for k, v in doc["meta"]["forecast"].items()
                                       if k not in ("seconds", "wall_seconds", "parallel")}
        self.assertEqual(json.dumps(on["meta"]), json.dumps(off["meta"]))
        self.assertEqual(list(on["meta"]["forecast"]), ["step_k", "mode", "scenarios", "cores", "root_sell_rule"])

    def test_finer_steps_near_the_start_go_to_both_runs_and_into_the_published_file(self):
        fc_schema = SCHEMA["$defs"]["meta"]["properties"]["forecast"]
        plan = "20:7200,60:50400,360"
        # the stand-in answers with the step it was given, and forecast.py checks that answer for both runs
        p, doc, _ = self.run_forecast("off", "plan", step=plan)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertEqual((doc["meta"]["forecast"]["step_k"], doc["meta"]["forecast"]["mode"],
                          doc["meta"]["forecast"]["step_plan"]), (360, "fast", plan))
        for cells in doc["subnets"]["2"].values():  # the stand-in's null cells get the reason the binary gives
            cells["7200"]["reason"] = "no result"
        sim = simrunner.parse_result(doc, (7200,), complete=True)
        self.assertEqual((sim["forecast"]["step_k"], sim["forecast"]["step_plan"]), (360, plan))
        sim["sim_s"] = 1.0
        published = document.forecast_meta(sim, (7200,))
        self.assertEqual((list(published)[-1], published["step_plan"], published["step_k"]), ("step_plan", plan, 360))
        self.assertEqual(schema_check.errors(fc_schema, published, SCHEMA), [])
        self.assertNotEqual(schema_check.errors(fc_schema, {**published, "step_plan": "360"}, SCHEMA), [])
        # a result whose plan is not one, or does not end in step_k, is refused
        for bad in ("360", "20:7200,60", "60:7200,20:360,360", "x", 360, ""):
            doc["meta"]["forecast"]["step_plan"] = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(simrunner.BadResult, "step_plan is malformed"):
                simrunner.parse_result(doc, (7200,), complete=True)
        # an engine that ran another plan than it was given: no file
        for scen, name in (("root", "miners_hold (--scenario root)"), ("root_miner", "miners_sell (--scenario root-miner)")):
            with self.subTest(scen=scen):
                p, doc, _ = self.run_forecast("off", f"plan-lost-{scen}", step=plan,
                                              **{f"FAKE_META_{scen}": json.dumps({"step_plan": "360"})})
                self.assertEqual((p.returncode, doc), (1, None))
                self.assertEqual(p.stderr.splitlines(), [f"forecast: {name}: step_plan '360' is not {plan!r}"])

    def test_the_chain_settings_pass_from_both_runs_to_the_published_file(self):
        on = {"price_gate": True, "price_gate_rank": 48, "flow_ranking": False, "recent_buying_discount": 1.0,
              "pool_tax_pct_per_year": 18.0}
        with open(SCHEMA_PATH) as f:
            fc_schema = json.load(f)["$defs"]["meta"]["properties"]["forecast"]
        self.assertEqual(list(fc_schema["properties"]["chain_settings"]["properties"]), list(simrunner.CHAIN_SETTINGS))
        self.assertNotIn("chain_settings", fc_schema["required"])
        both = {f"FAKE_META_{s}": json.dumps({"chain_settings": on}) for s in ("root", "root_miner")}
        p, doc, _ = self.run_forecast("on", "settings", **both)
        self.assertEqual((p.returncode, doc["meta"]["forecast"]["chain_settings"]), (0, on))
        for per in doc["subnets"].values():  # the stand-in's null cells have no reason: give one, as simulate does
            for cells in per.values():
                cells["7200"].setdefault("reason", "x")
        sim = simrunner.parse_result(doc, [7200], 100, complete=True)
        self.assertEqual(sim["forecast"]["chain_settings"], on)
        published = document.forecast_meta({**sim, "sim_s": 1.0}, [7200])
        self.assertEqual((list(published)[-1], published["chain_settings"]), ("chain_settings", on))
        self.assertEqual(simrunner.settings_text(on), "price_gate=on price_gate_rank=48 flow_ranking=off "
                                                      "recent_buying_discount=1.0 pool_tax_pct_per_year=18.0")
        # a switch missing, unknown or of another type: the result is not used
        for bad in ({k: v for k, v in on.items() if k != "flow_ranking"}, {**on, "x": 1}, {**on, "price_gate": 1},
                    {**on, "price_gate_rank": True}, {**on, "pool_tax_pct_per_year": "18"}, []):
            doc["meta"]["forecast"]["chain_settings"] = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(simrunner.BadResult, "chain_settings is malformed"):
                simrunner.parse_result(doc, [7200], 100, complete=True)
        # the two runs start from one seed, so other settings in one of them is a fault: no file
        both["FAKE_META_root_miner"] = json.dumps({"chain_settings": {**on, "flow_ranking": True}})
        p, doc, _ = self.run_forecast("off", "settings-differ", **both)
        self.assertEqual((p.returncode, doc), (1, None))
        self.assertIn("its chain settings are not those of the other scenario", p.stderr)

    def test_what_validators_keep_passes_from_both_runs_to_the_published_file(self):
        with open(SCHEMA_PATH) as f:
            fc_schema = json.load(f)["$defs"]["meta"]["properties"]["forecast"]
        self.assertNotIn("validators_keep_pct", fc_schema["required"])
        for i, keep in enumerate((10.440195738172386, 0, 0.0)):
            both = {f"FAKE_META_{s}": json.dumps({"validators_keep_pct": keep, "validators_keep_reason": None})
                    for s in ("root", "root_miner")}
            p, doc, _ = self.run_forecast("on", f"keep-{i}", lead=["--root-sell", "chain-flag"], **both)
            self.assertEqual((p.returncode, doc["meta"]["forecast"]["validators_keep_pct"]), (0, keep))
            for per in doc["subnets"].values():  # the stand-in's null cells have no reason: give one, as simulate does
                for cells in per.values():
                    cells["7200"].setdefault("reason", "x")
            sim = simrunner.parse_result(doc, [7200], 100, complete=True)
            published = document.forecast_meta({**sim, "sim_s": 1.0}, [7200])
            self.assertEqual((list(published)[-2:], published["validators_keep_pct"]),
                             (["root_sell_rule", "validators_keep_pct"], keep))
            self.assertEqual(schema_check.errors(fc_schema, published, SCHEMA), [])
        # not a percentage, or none at all in a file from before the key
        for bad in (-0.1, 100, True, "10", [], float("nan")):
            doc["meta"]["forecast"]["validators_keep_pct"] = bad
            with self.subTest(bad=bad), self.assertRaisesRegex(simrunner.BadResult, "validators_keep_pct is malformed"):
                simrunner.parse_result(doc, [7200], 100, complete=True)
        del doc["meta"]["forecast"]["validators_keep_pct"]
        self.assertNotIn("validators_keep_pct", simrunner.parse_result(doc, [7200], 100, complete=True)["forecast"])
        # not known: the reason comes instead of the number, never beside it and never as a 0. It goes to
        # native_null_reasons, not into meta.forecast
        why = "no root payout on record can be used"
        both = {f"FAKE_META_{s}": json.dumps({"validators_keep_pct": None, "validators_keep_reason": why}) for s in ("root", "root_miner")}
        p, unknown, _ = self.run_forecast("on", "keep-not-known", lead=["--root-sell", "chain-flag"], **both)
        for per in unknown["subnets"].values():
            for cells in per.values():
                cells["7200"].setdefault("reason", "x")
        self.assertNotIn("validators_keep_pct", unknown["meta"]["forecast"])
        sim = simrunner.parse_result(unknown, [7200], 100, complete=True)
        self.assertEqual(sim["forecast"]["validators_keep_reason"], why)
        published = document.forecast_meta({**sim, "sim_s": 1.0}, [7200])
        self.assertEqual([k for k in published if "validators" in k], [])
        self.assertEqual(schema_check.errors(fc_schema, published, SCHEMA), [])
        for bad in ({"validators_keep_reason": ""}, {"validators_keep_reason": 3}, {"validators_keep_pct": 0}):
            meta = {**unknown["meta"], "forecast": {**unknown["meta"]["forecast"], **bad}}
            with self.subTest(bad=bad), self.assertRaisesRegex(simrunner.BadResult, "validators_keep_reason is malformed"):
                simrunner.parse_result({**unknown, "meta": meta}, [7200], 100, complete=True)
        both = {f"FAKE_META_{s}": json.dumps({"validators_keep_pct": 10.0}) for s in ("root", "root_miner")}
        # the two runs start from one seed, so another value in one of them, or none, is a fault: no file
        for i, other in enumerate(({"validators_keep_pct": 9.0}, {})):
            both["FAKE_META_root_miner"] = json.dumps(other)
            p, doc, _ = self.run_forecast("off", f"keep-differs-{i}", **both)
            self.assertEqual((p.returncode, doc), (1, None))
            self.assertIn("its validators_keep_pct is not that of the other scenario", p.stderr)
        both["FAKE_META_root_miner"] = json.dumps({"validators_keep_pct": 10.0, "validators_keep_reason": why})
        p, doc, _ = self.run_forecast("off", "keep-reason-differs", **both)
        self.assertEqual((p.returncode, doc), (1, None))
        self.assertIn("its validators_keep_reason is not that of the other scenario", p.stderr)

    def test_a_forecast_with_no_root_payout_on_record_is_logged_once_and_so_is_its_end(self):
        capture = Capture()
        log = logging.getLogger("test-root-payouts")
        log.addHandler(capture)
        log.setLevel(logging.DEBUG)
        self.addCleanup(log.removeHandler, capture)
        r = simrunner.SimRunner(config.load({"OUT_DIR": self.dir}), [], None, log)
        known, not_known = (lambda x: {"validators_keep_pct": x}), {"validators_keep_reason": "x"}
        for block, fc in ((1, known(10.44)), (2, not_known), (3, not_known), (4, {}), (5, known(10.5306)), (6, known(0)), (7, not_known)):
            r._log_root_sells_all({"sim_block": block, "forecast": fc})
        warned = capture.lines("WARN")
        self.assertEqual([w.split(" at block ")[1].split(" ")[0] for w in warned], ["2", "7"])
        for words in ("RootAlphaDividendsPerSubnet", "root sell its whole payout", "leaves meta.forecast.validators_keep_pct out",
                      "Nothing to do while the chain pays root nothing", "within about 72 minutes after the chain pays root again",
                      "docker compose up -d --build"):  # what, why, and what to do
            self.assertIn(words, warned[0])
        self.assertEqual(capture.lines("INFO"), ["root payouts are on record again at block 5: validators keep 10.53 % of "
                                                "them as stake, and root sells the rest"])

    def test_a_changed_chain_setting_is_logged_once_with_the_value_before(self):
        capture = Capture()
        log = logging.getLogger("test-chain-settings")
        log.addHandler(capture)
        log.setLevel(logging.DEBUG)
        self.addCleanup(log.removeHandler, capture)
        r = simrunner.SimRunner(config.load({"OUT_DIR": self.dir}), [], None, log)
        on = {"price_gate": True, "price_gate_rank": 48, "flow_ranking": False, "recent_buying_discount": 1.0,
              "pool_tax_pct_per_year": 18.0}
        for block, s in ((1, on), (2, dict(on)), (3, {**on, "flow_ranking": True}), (4, None)):
            r._log_chain_settings({"sim_block": block, "forecast": {"chain_settings": s} if s else None})
        a = "price_gate=on price_gate_rank=48 flow_ranking={} recent_buying_discount=1.0 pool_tax_pct_per_year=18.0"
        self.assertEqual(capture.lines("INFO", "chain settings"),
                         [f"chain settings at block 1, held through the forecast: {a.format('off')}",
                          f"chain settings at block 3, held through the forecast: {a.format('on')} (before: {a.format('off')})"])

    def test_a_bad_parallel_value_is_refused_before_any_run(self):
        for args in (["--parallel", "yes"], ["--parallel"]):
            with self.subTest(args=args):
                p = subprocess.run([sys.executable, "-I", config.FORECAST_PY, *args, self.bin, "1800", self.seed,
                                    self.seed, self.dir, "--label", "x"],
                                   capture_output=True, text=True, env={**os.environ, "FAKE_LOG": self.log})
                self.assertEqual(p.returncode, 1)
                self.assertIn("forecast: --parallel takes auto|on|off, not ", p.stderr)
        self.assertFalse(os.path.exists(self.log))  # no run started

    def test_root_sell_goes_to_both_runs_once_and_each_run_must_name_it(self):
        # ROOT_SELL_RULE: forecast.py --root-sell gives the rule to both runs, in place of one given after
        # the step, and each run's meta.root_sell_rule must name it; with none given, neither run gets one
        for mode in ("on", "off"):
            for rule in ("all", "chain-flag"):
                with self.subTest(mode=mode, rule=rule):
                    open(self.log, "w").close()
                    p, doc, _ = self.run_forecast(mode, f"rs-{mode}-{rule}", lead=["--root-sell", rule],
                                                  tail=["--root-sell", "chain-flag" if rule == "all" else "all"])
                    self.assertEqual((p.returncode, p.stderr), (0, ""))
                    starts = sorted((n[1], n[4], n[5]) for n in self.notes() if n[0] == "start")
                    self.assertEqual(starts, [("root", rule, "1"), ("root-miner", rule, "1")])
                    self.assertEqual(doc["meta"]["forecast"]["root_sell_rule"], rule)
        open(self.log, "w").close()
        p, doc, _ = self.run_forecast("on", "rs-none")
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertEqual(sorted((n[1], n[4], n[5]) for n in self.notes() if n[0] == "start"),
                         [("root", "-", "0"), ("root-miner", "-", "0")])
        self.assertIsNone(doc["meta"]["forecast"]["root_sell_rule"])
        # a run whose result names another rule fails the forecast, with no file
        p, doc, _ = self.run_forecast("off", "rs-other", lead=["--root-sell", "chain-flag"], FAKE_RULE="all")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stderr.splitlines(),
                         ["forecast: miners_hold (--scenario root): root_sell_rule 'all' is not 'chain-flag'"])
        self.assertIsNone(doc)

    def test_the_published_meta_forecast_names_the_rule_in_both_modes_and_for_both_rules(self):
        """forecast.py's merged file, then simrunner.parse_result (the carried
        result, and the saved one read back), then document.forecast_meta (the published meta.forecast), checked
        against the schema: root_sell_rule = the rule, last, in both --parallel modes and for both rules. The key is
        optional in the schema, so a file from before it still passes."""
        fc_schema = SCHEMA["$defs"]["meta"]["properties"]["forecast"]
        self.assertEqual((simrunner.ROOT_SELL_RULE, forecast.ROOT_SELL), (config.ROOT_SELL_RULE,) * 2)
        self.assertNotIn("root_sell_rule", fc_schema["required"])
        self.assertEqual(fc_schema["properties"]["root_sell_rule"]["enum"], list(config.ROOT_SELL_RULE))
        keys = ["run_id", "base_block", "step_k", "mode", "seconds", "scenarios", "horizons", "root_sell_rule"]

        def carried(doc):  # the stand-in's null cells (subnet 2) get the reason the binary gives a null
            for cells in doc["subnets"]["2"].values():
                cells["7200"]["reason"] = "no result"
            return simrunner.parse_result(doc, (7200,), complete=True)

        published = None
        for mode in ("on", "off"):
            for rule in config.ROOT_SELL_RULE:
                with self.subTest(mode=mode, rule=rule):
                    p, doc, _ = self.run_forecast(mode, f"pub-{mode}-{rule}", lead=["--root-sell", rule])
                    self.assertEqual((p.returncode, p.stderr), (0, ""))
                    self.assertEqual(doc["meta"]["forecast"]["parallel"], mode == "on")
                    sim = carried(doc)
                    self.assertEqual(sim["forecast"]["root_sell_rule"], rule)
                    sim["sim_s"] = doc["meta"]["forecast"]["wall_seconds"]
                    published = document.forecast_meta(sim, (7200,))
                    self.assertEqual((list(published), published["root_sell_rule"]), (keys, rule))
                    self.assertEqual(schema_check.errors(fc_schema, published, SCHEMA), [])
                    # the saved result (SimRunner.load builds this meta from latest.json) keeps it the same way
                    saved = simrunner.parse_result(
                        {"meta": {"sim_block": sim["sim_block"], "complete": True,
                                  "horizons_reached": sim["horizons_reached"], "forecast": sim["forecast"]},
                         "subnets": sim["subnets"]}, (7200,), complete=True)
                    self.assertEqual(saved["forecast"], sim["forecast"])
        # a file from before the key passes the schema; a value outside the two, or a null, does not
        old = {k: v for k, v in published.items() if k != "root_sell_rule"}
        self.assertEqual(schema_check.errors(fc_schema, old, SCHEMA), [])
        for bad in ("none", None):
            self.assertNotEqual(schema_check.errors(fc_schema, dict(old, root_sell_rule=bad), SCHEMA), [], bad)
        # a forecast run with no rule (null in its own file) publishes none; any other value is malformed
        p, doc, _ = self.run_forecast("off", "pub-none")
        self.assertEqual((p.returncode, doc["meta"]["forecast"]["root_sell_rule"]), (0, None))
        self.assertNotIn("root_sell_rule", carried(doc)["forecast"])
        doc["meta"]["forecast"]["root_sell_rule"] = "none"
        with self.assertRaisesRegex(simrunner.BadResult, "meta.forecast is malformed"):
            carried(doc)

    def test_a_bad_or_twice_given_leading_option_is_refused_before_any_run(self):
        for args, said in ((["--root-sell", "none"], "--root-sell takes all|chain-flag, not 'none'"),
                           (["--root-sell"], f"--root-sell takes all|chain-flag, not {self.bin!r}"),  # BIN read as it
                           (["--root-sell", "all", "--parallel", "on", "--root-sell", "all"],
                            "--root-sell is given twice"),
                           (["--parallel", "on", "--parallel", "off"], "--parallel is given twice")):
            with self.subTest(args=args):
                p = subprocess.run([sys.executable, "-I", config.FORECAST_PY, *args, self.bin, "1800", self.seed,
                                    self.seed, self.dir, "--label", "x"],
                                   capture_output=True, text=True, env={**os.environ, "FAKE_LOG": self.log})
                self.assertEqual((p.returncode, p.stderr), (1, f"forecast: {said}\n"))
        self.assertFalse(os.path.exists(self.log))  # no run started

    def test_usable_cores_counts_the_affinity_set_capped_by_the_cgroup_quota(self):
        # os.cpu_count() reports the whole machine inside a --cpuset-cpus container.
        v2, v1, none = (os.path.join(self.dir, n) for n in ("cg2", "cg1", "cg0"))
        for d in (v2, os.path.join(v1, "cpu"), none):
            os.makedirs(d)
        def put(path, text):
            with open(path, "w") as f:
                f.write(text)
        with mock.patch.object(forecast.os, "sched_getaffinity", return_value={2, 3, 4, 5}, create=True):
            self.assertEqual(forecast.usable_cores(none), 4)  # no quota file
            put(os.path.join(v2, "cpu.max"), "max 100000\n")
            self.assertEqual(forecast.usable_cores(v2), 4)  # no quota
            for quota, want in (("200000 100000", 2), ("150000 100000", 1), ("50000 100000", 1),
                                ("2300000 100000", 4)):
                put(os.path.join(v2, "cpu.max"), quota + "\n")
                self.assertEqual(forecast.usable_cores(v2), want, quota)
            put(os.path.join(v1, "cpu", "cpu.cfs_quota_us"), "200000\n")
            put(os.path.join(v1, "cpu", "cpu.cfs_period_us"), "100000\n")
            self.assertEqual(forecast.usable_cores(v1), 2)  # cgroup v1
            put(os.path.join(v1, "cpu", "cpu.cfs_quota_us"), "-1\n")
            self.assertEqual(forecast.usable_cores(v1), 4)  # v1, no quota
        with mock.patch.object(forecast.os, "sched_getaffinity", return_value={7}, create=True):
            self.assertEqual(forecast.usable_cores(none), 1)


class Engines(unittest.TestCase):
    """engines.py, the fast forecast against the exact one: what counts as a difference, and one whole call of it."""

    HORIZONS = [7200, 50400, 201600]

    @staticmethod
    def numbers(moved=()):
        """The published numbers of 9 subnets; moved: (netuids, scenario, horizon key, key of the cell, by how much)."""
        cell = {"alpha_yield_pct": 1.0, "net_yield_pct": None, "price_drop_pct": -2.0}
        out = {n: {s: {h: dict(cell) for h in ("d1", "w1", "w4")} for s in ("miners_hold", "miners_sell")} for n in range(1, 10)}
        for netuids, scenario, h, key, by in moved:
            for n in netuids:
                out[n][scenario][h][key] = None if by is None else out[n][scenario][h][key] + by
        return out

    def test_what_counts_as_a_difference(self):
        for h, moved, far, differ in ((7200, (), [], False),
                                      (50400, ([4], "miners_sell", "w1", "price_drop_pct", 0.09), [], False),
                                      (50400, ([4], "miners_sell", "w1", "price_drop_pct", 0.2), ["SN4"], True),
                                      (201600, ([4], "miners_sell", "w1", "price_drop_pct", 0.2), [], False),  # another horizon
                                      (7200, ([4], "miners_hold", "d1", "alpha_yield_pct", None), ["SN4"], True),  # only one has it
                                      (201600, (range(1, 10), "miners_hold", "w4", "alpha_yield_pct", 0.03), [], True)):  # each a little
            with self.subTest(moved=moved):
                lines, found = engines.row(h, engines.distances(self.numbers([moved] if moved else []), self.numbers(), h))
                self.assertEqual((" ".join(lines[1:]).split()[::2], found), (far, differ))
                self.assertTrue(lines[0].endswith(f"{len(far)} of 9 subnets: {'they differ' if differ else 'the same'}"), lines[0])

    def test_a_subnet_without_a_number_in_either_engine_is_not_counted_as_equal(self):
        nothing = [(range(1, 5), s, "d1", key, None) for s in ("miners_hold", "miners_sell") for key in ("alpha_yield_pct", "price_drop_pct")]
        self.assertEqual(sorted(engines.distances(self.numbers(nothing), self.numbers(nothing), 7200)), [5, 6, 7, 8, 9])
        nothing = [(range(1, 10), *rest) for _, *rest in nothing]
        with mock.patch.object(self, "numbers", lambda moved=(), real=self.numbers: real(nothing)):
            code, out, _ = self.call("--seed", self.seed)
        self.assertEqual((code, out.splitlines()[-1]), (1, "engines: neither engine has a number at 1 day"))

    def call(self, *args, moved=(), reads=("SubtensorModule.Keys",), reads_exit=0, env=None, **kw):
        """engines.main with the given results of the two engines: (exit code, the output, [(step, state file)] it ran)."""
        ran, out = [], io.StringIO()

        def run(cfg, step, seed, folder, horizons, at_horizon=None):
            ran.append((step, seed))
            for h in horizons[:-1] if step == "1" else ():  # the last one comes with the end of the run
                at_horizon(h)
            return True

        def numbers(folder, horizons, upto=None):
            return self.numbers() if os.path.basename(folder) == "exact" else self.numbers(moved)

        def start_reads(cfg, seed, folder):
            os.mkdir(folder)
            with open(os.path.join(folder, "reads.txt"), "w") as f:
                f.writelines(f"ITEM {name} reads=1 distinct_keys=1\nRANGE {name} blocks=1..2 reads=1\n" for name in reads)
            with open(os.path.join(folder, "stderr.log"), "w") as e:
                return subprocess.Popen(["sh", "-c", f"echo no such state >&2; exit {reads_exit}"], stderr=e)

        set_env(self, NATIVE_NODE_SPEC="")
        with mock.patch.multiple(engines, run=run, numbers=numbers, start_reads=start_reads), contextlib.redirect_stdout(out):
            code = engines.main(["--out", os.path.join(self.dir, "out"), *args], env or {}, **kw)
        return code, out.getvalue(), ran

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="engines-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.getsignal(signal.SIGTERM))
        self.seed = os.path.join(self.dir, "seed.json")
        with open(self.seed, "w") as f:
            json.dump({"block": 7, "spec_version": 602}, f)

    def test_both_run_on_one_state_and_the_table_names_who_differs(self):
        moved = [([4], "miners_sell", "w4", "price_drop_pct", 1.5)]
        code, out, ran = self.call("--seed", self.seed, "--days", "28", moved=moved)
        self.assertEqual((code, ran), (3, [(config.DEFAULTS["FORECAST_STEP"], self.seed), ("1", self.seed)]))
        self.assertEqual(os.environ["NATIVE_NODE_SPEC"], "602")  # the state may be older than the build's rules
        self.assertEqual([ln.split()[0] for ln in out.splitlines()[2:]], ["1", "1", "4", "SN4"])
        with open(os.path.join(self.dir, "out", "engines.csv")) as f:
            self.assertEqual(f.read().splitlines()[:5], ["netuid,1 day,1 week,4 weeks"] + [
                f"{n},0.000000,0.000000,{1.5 if n == 4 else 0:.6f}" for n in (1, 2, 3, 4)])
        self.assertEqual(self.call("--seed", self.seed)[0], 1)  # the folder is there already: nothing runs over it

    def test_it_ends_at_the_first_horizon_where_they_differ(self):
        code, out, _ = self.call("--seed", self.seed, "--days", "28", moved=[(range(1, 10), "miners_hold", "d1", "price_drop_pct", 0.7)])
        self.assertEqual(code, 3)
        self.assertRegex(out, r"(?s)  1 day .* 9 of 9 subnets: they differ\n    SN1 0\.7000  SN2 .*\n    SN7 0\.7000  SN8 0\.7000  SN9 0\.7000\n$")
        with open(os.path.join(self.dir, "out", "engines.csv")) as f:
            self.assertEqual(f.readline(), "netuid,1 day\n")

    def test_a_storage_item_that_the_state_lacks_and_the_list_does_not_name_is_to_read(self):
        code, out, _ = self.call("--seed", self.seed, reads=("SubtensorModule.Keys", "SubtensorModule.NetworksAdded", "Swap.New", "SubtensorModule.NewRule"))
        self.assertEqual(code, 0)
        self.assertRegex(out.splitlines()[-1], r"^to read: .* does not hold: SubtensorModule\.NewRule, Swap\.New; ")
        self.dir = os.path.join(self.dir, "2")
        os.mkdir(self.dir)
        code, out, _ = self.call("--seed", self.seed, reads_exit=3)
        self.assertEqual((code, out.splitlines()[-1]), (1, "engines: the run that logs the reads failed: no such state"))

    def test_the_limits_are_those_of_the_default_steps_so_these_run_whatever_the_service_uses(self):
        for step in ("1", "1800"):
            code, _, ran = self.call("--seed", self.seed, env={"FORECAST_STEP": step})
            self.assertEqual((code, [s for s, _ in ran]), (0, [config.DEFAULTS["FORECAST_STEP"], "1"]))
            self.dir = os.path.join(self.dir, "2")
            os.mkdir(self.dir)

    def test_without_a_file_the_state_is_the_nodes_newest_block(self):
        node = fake_node.FakeNode(fake_node.chain_from_seed(golden_seed("golden602b"), 2), head=1)
        code, out, ran = self.call(transport=fake_node.InProcessTransport(node))
        self.assertEqual(code, 0, out)
        state = read_json(ran[0][1])
        self.assertEqual((state["block"], state["spec_version"]), (GOLDEN602["golden602b"] + 1, 602))
        self.assertGreater(len(state["kv"]), 9000)
        self.dir = os.path.join(self.dir, "2")
        os.mkdir(self.dir)
        code, out, ran = self.call(env={"NODE_URL": "127.0.0.1:1"})
        self.assertEqual((code, ran), (1, []))
        self.assertIn("engines: no state to start from: ", out)


class Comparison(unittest.TestCase):
    """compare.py, one block counted once more by two rules of the site's file: it writes only into a new folder that is
    named, and no result made by those rules gets into a file of the service."""

    RULES = "old-sharing,validators-keep:8.94"

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="compare-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.service = os.path.join(self.dir, "data")
        for d in ("blocks", "sim", "tmp"):
            os.makedirs(os.path.join(self.service, d))
        with open(os.path.join(self.service, "dtaostats.json"), "w") as f:
            f.write("{}")
        for s in (signal.SIGTERM, signal.SIGINT):  # compare.py sets both
            self.addCleanup(signal.signal, s, signal.getsignal(s))

    def main(self, *args, env=None, **kw):
        """(exit code, what it printed, what it printed as errors)."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = compare.main(list(args), {"OUT_DIR": self.service, "BIN": WRAPPER, **(env or {})}, **kw)
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_the_folder_must_be_named_new_and_not_the_services(self):
        before = files_under(self.dir)
        os.symlink(self.service, os.path.join(self.dir, "link"))
        there = os.path.join(self.dir, "there")
        os.makedirs(there)
        inside = lambda *x: os.path.join(self.service, *x)  # noqa: E731
        service = [self.service, inside("."), inside("x", ".."), os.path.join(self.dir, "link"), inside("blocks"),
                   inside("blocks", "new"), inside("sim", "run-5"), inside("tmp", "new"), os.path.join(self.dir, "link", "sim", "new")]
        for out, words in [*((x, "is a folder of the service") for x in service), (there, "is there already"),
                           (self.dir, "is there already"), (inside("dtaostats.json"), "is there already")]:
            with self.subTest(out=out):
                code, said, err = self.main("--block", "5", "--rules", self.RULES, "--out", out)
                self.assertEqual((code, said), (2, ""))
                self.assertIn(words, err)
        code, _, err = self.main("--block", "5", "--rules", self.RULES)
        self.assertEqual(code, 2)
        self.assertIn("--out", err)
        self.assertEqual(files_under(self.dir), before)
        self.assertEqual(compare.new_folder(inside("compare"), self.service), os.path.realpath(inside("compare")))

    def test_an_argument_it_does_not_take_is_refused_before_anything_is_made(self):
        out = os.path.join(self.dir, "new")
        site = os.path.join(self.dir, "site.json")
        for text in ("[]", "{}", '{"sn1": {"yield_4wpct": "x"}}', "no json"):
            with open(site, "w") as f:
                f.write(text)
            code, _, err = self.main("--block", "5", "--rules", self.RULES, "--out", out, "--site", site)
            self.assertEqual(code, 2, text)
            self.assertIn("--site", err)
        for rules in ("", "sharing", "old-sharing,old-sharing", "validators-keep", "validators-keep:100", "validators-keep:-1",
                      "old-sharing:1", "old-sharing;validators-keep:9", "validators-keep:1,validators-keep:2"):
            code, _, err = self.main("--block", "5", "--rules", rules, "--out", out)
            self.assertEqual(code, 2, rules)
            self.assertIn("--rules takes old-sharing and validators-keep:<percent>", err)
        for env in ({"SIM_CMD": "off"}, {"FORECAST_STEP": "1"}, {"HORIZONS": "7200,50400"}, {"HORIZONS": "x"}):
            code, _, err = self.main("--block", "5", "--rules", self.RULES, "--out", out, env=env)
            self.assertEqual(code, 2, env)
            self.assertIn("HORIZONS", err)
        self.assertFalse(os.path.exists(out))

    def test_a_run_that_fails_leaves_no_folder_behind(self):
        set_env(self, LOOP_TEST_SPEC="601")
        B = GOLDEN601["golden601a"]
        out = os.path.join(self.service, "compare")
        before = files_under(self.dir)
        for _ in range(2):  # a block that is not final yet; the same command again is not refused for its folder
            node = fake_node.FakeNode(fake_node.chain_from_seed(golden_seed("golden601a"), 2), head=1)
            code, said, err = self.main("--block", str(B + 5), "--rules", self.RULES, "--out", out,
                                        transport=fake_node.InProcessTransport(node))
            self.assertEqual((code, err), (2, ""), said)
            self.assertFalse(os.path.exists(out))
        self.assertEqual(files_under(self.dir), before)

    def test_the_service_has_no_such_option_and_takes_no_such_result(self):
        for args in (["--compare", self.RULES], ["--rules", self.RULES], ["--block", "5", "--compare", self.RULES]):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                loop.settings(args, {})
            self.assertEqual(stop.exception.code, 2)
        self.assertNotIn("--compare", loop.settings([], {}).sim_cmd)
        cells = {"7200": {"alpha_yield_pct": 0.1, "price_drop_pct": 1.0}}
        doc = {"meta": {"sim_block": 100, "complete": True}, "subnets": {"1": {"root": cells}}}
        self.assertEqual(simrunner.parse_result(doc, [7200], 100, complete=True)["sim_block"], 100)
        for mark in ({"what": "a comparison", "rules": ["x"]}, {}, None):
            for complete in (True, False):
                with self.assertRaisesRegex(simrunner.BadResult, "a comparison .*never served"):
                    simrunner.parse_result({**doc, "meta": {**doc["meta"], "comparison": mark}}, [7200], 100, complete=complete)

    @needs_bin
    def test_a_service_told_to_run_the_comparison_publishes_no_forecast(self):
        set_env(self, LOOP_TEST_SPEC="601")
        args = "--engine fast --step 360 --scenario root-miner"
        for extra, served in (("", True), (f" --compare {self.RULES}", False)):
            with self.subTest(extra=extra):
                cmd = f"sh -c 'exec {shlex.quote(WRAPPER)} simulate \"$@\" {args}{extra}' sh"
                h = Harness(self, fake_node.chain_from_seed(golden_seed("golden601a"), 3),
                            env={"SIM_CMD": cmd, "HORIZONS": "360,720"}).start()
                h.at(0)
                self.assertTrue(wait_for(lambda: h.loop.sims.poll() in ("finished", "failed"), 60))
                h.at(1)
                warned = [ln for ln in h.capture.lines("WARN") if "a comparison (meta.comparison), which is never served" in ln]
                self.assertEqual(("sim_block" in h.latest()["meta"], len(warned)), (served, int(not served)))
                self.assertEqual(os.path.exists(os.path.join(h.out, "sim", "latest.json")), served)
                h.loop.sims.stop()

    @needs_bin
    def test_one_command_lays_the_block_as_shipped_and_by_the_rules_beside_the_sites_file(self):
        set_env(self, LOOP_TEST_SPEC="601")
        B = GOLDEN601["golden601a"]
        node = fake_node.FakeNode(fake_node.chain_from_seed(golden_seed("golden601a"), 2), head=1)
        site, out = os.path.join(self.dir, "site.json"), os.path.join(self.service, "compare")
        with open(site, "w") as f:
            json.dump({"block": B + 1, "sn80": {"yield_4wpct": 1.0}, "sn64": {"yield_4wpct": 1.5}, "sn999": {"yield_4wpct": None}}, f)
        before = files_under(self.service)
        args = ("--block", str(B), "--rules", self.RULES, "--out", out, "--site", site)
        env = {"FORECAST_STEP": "1800"}
        code, said, err = self.main(*args, env=env, transport=fake_node.InProcessTransport(node))
        self.assertEqual((code, err), (0, ""), said)
        made = set(files_under(self.service)) - set(before)
        self.assertTrue(made and all(x.startswith("compare" + os.sep) for x in made), made)  # nothing of the service's moved
        self.assertFalse(os.path.exists(os.path.join(out, "start-state.json")))
        shipped, _ = check_file(self, os.path.join(out, f"block-{B}", "dtaostats.json"))
        self.assertNotIn("comparison", json.dumps(shipped["meta"]))
        for name, scenario in simrunner.forecast.SCENARIOS:
            meta = read_json(os.path.join(out, name, f"sim-compare-{B}.json"))["meta"]
            self.assertEqual((meta["scenario"], meta["validators_keep_pct"], len(meta["comparison"]["rules"])), (scenario, 8.94, 2))
            self.assertIn("a comparison, not a forecast of this program", meta["comparison"]["what"])
        with open(os.path.join(out, "comparison.csv"), newline="") as f:
            rows = {r["netuid"]: r for r in csv.DictReader(f)}
        self.assertEqual(len(rows), 139)
        self.assertEqual(list(rows["80"]), ["netuid", "as_shipped", "by_the_rules", "site"])
        ours, ruled = float(rows["80"]["as_shipped"]), float(rows["80"]["by_the_rules"])
        self.assertAlmostEqual(ours, shipped["sn80"]["yield_4wpct"], places=6)
        self.assertGreater(ours - ruled, 15)  # it burns half of its miners' alpha: the site's rule gives it less TAO
        self.assertEqual((rows["80"]["site"], rows["64"]["site"], rows["1"]["site"]), ("1.000000", "1.500000", ""))
        lines = said.splitlines()
        self.assertEqual(sum(f"block {B} once more, by {self.RULES}: a comparison, not a forecast" in ln for ln in lines), 1)
        want = compare.distance(f"by {self.RULES}", {n: float(rows[str(n)]["by_the_rules"]) for n in (64, 80)}, {80: 1.0, 64: 1.5})
        self.assertIn(want, lines)
        self.assertIn(f"against the site's file {site} (block {B + 1}):", lines)
        # a second run needs a new folder, and one whose engine fails removes it again
        self.assertEqual(self.main(*args, env=env)[0], 2)
        again = os.path.join(self.service, "again")
        with mock.patch.object(compare.forecast, "run_scenarios", return_value=("miners_hold: exit 1", None)):
            code, _, err = self.main("--block", str(B), "--rules", self.RULES, "--out", again, env=env,
                                     transport=fake_node.InProcessTransport(node))
        self.assertEqual((code, err, os.path.exists(again)), (1, "compare: miners_hold: exit 1\n", False))
        self.assertTrue(os.path.exists(os.path.join(out, "comparison.csv")))
        # without --site the two counts are laid side by side
        self.assertEqual(compare.distance("x", {1: 1.0, 2: 5.0, 3: 0.0}, {1: 1.5, 2: 1.0, 4: 9.0}),
                         "  x: median 2.250, largest 4.00 (SN2), 1 of 2 subnets within 1 point")
        self.assertEqual(compare.distance("x", {1: 1.0}, {2: 1.0}), "  x: no subnet has both")


class Trap:
    """An HTTP server on 127.0.0.1 (in the test's own network namespace) that records every request and
    answers it with one status, plus a Location header when one is given."""

    def __init__(self, test, status=200, location=None):
        self.requests, self.hosts = [], []  # hosts: every request's Host headers, a list each
        trap = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                trap.requests.append((self.command, self.path))
                trap.hosts.append(self.headers.get_all("Host"))
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_GET = do_POST = do_HEAD = do_CONNECT = answer

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer((fake_node.BIND, 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)


@unittest.skipUnless(loopback_only(), "needs a network namespace of its own with loopback only (unshare -rn)")
class CommandLine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            loopback_up()
        except OSError as e:
            raise unittest.SkipTest(f"the loopback interface cannot be brought up here: {e}")

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="loop-cli-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def start_node(self, *seeds, block_seconds="12", extra=()):
        argv = [sys.executable, "-I", "-B", FAKE_NODE, "--port", "0", "--block-seconds", block_seconds, *extra]
        for s in seeds:
            argv += ["--seed", s]
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def end():
            p.terminate()
            p.wait(timeout=10)
            p.stdout.close()
            p.stderr.close()

        self.addCleanup(end)
        line = p.stdout.readline()
        self.assertTrue(line.startswith("LISTEN 127.0.0.1:"), line)
        return int(line.split()[1].rsplit(":", 1)[1])

    def env(self, port, **more):
        return {"PATH": os.environ.get("PATH", ""), "NODE_URL": local_url(port), "OUT_DIR": os.path.join(self.dir, "out"),
                "BIN": WRAPPER, "LOOP_TEST_REAL_BIN": REAL_BIN or "", "POLL_SECONDS": "0.2", **more}

    def test_the_fake_node_serves_a_head_on_loopback(self):
        port = self.start_node(GOLDEN2_SEED)
        rpc = seeder.Rpc(seeder.HttpTransport(local_url(port)), 0, 10, 32)
        self.assertEqual(seeder.read_head(rpc), golden_seed("golden2")["hash"])
        self.assertEqual(rpc.counters.calls, 1)

    def test_posts_ignore_the_proxy_variables(self):
        port = self.start_node(GOLDEN2_SEED)
        proxy = Trap(self)
        names = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "no_proxy",
                 "NO_PROXY")
        for name in names:
            old = os.environ.pop(name, None)
            self.addCleanup(lambda n=name, o=old: os.environ.pop(n, None) if o is None else os.environ.__setitem__(n, o))
        for name in names[:6]:
            os.environ[name] = local_url(proxy.port)
        rpc = seeder.Rpc(seeder.HttpTransport(local_url(port)), 0, 10, 32)
        self.assertEqual(seeder.read_head(rpc), golden_seed("golden2")["hash"])
        self.assertEqual(proxy.requests, [])
        # the control: a default urllib opener, made now, sends the same post to the proxy
        try:
            urllib.request.build_opener().open(urllib.request.Request(local_url(port), data=b"{}", method="POST"),
                                               timeout=10).read()
        except urllib.error.HTTPError:
            pass
        self.assertEqual(len(proxy.requests), 1)

    def test_a_request_to_the_docker_host_is_addressed_to_localhost_and_any_other_to_its_own_host(self):
        # A subtensor node without --rpc-cors=all takes only requests addressed to localhost, at its own port. Every
        # name stands for this namespace's loopback here, so no name is looked up anywhere.
        node, real = Trap(self), socket.getaddrinfo
        with mock.patch.object(socket, "getaddrinfo", lambda host, *a, **k: real(config.LOOPBACK, *a, **k)):
            for host, said in ((config.HOST_GATEWAY, "localhost"), ("node.invalid", "node.invalid"),
                               (config.LOOPBACK, config.LOOPBACK)):
                with self.subTest(host=host):
                    self.assertEqual(seeder.HttpTransport("http" + ":" + "//" + f"{host}:{node.port}").post(b"{}"),
                                     (200, b"{}"))
                    self.assertEqual(node.hosts[-1], [f"{said}:{node.port}"])  # one Host header, not two
        self.assertEqual(len(node.requests), 3)
        # the default node, as the settings give it; and a TLS address, whose name must stay as it is
        self.assertEqual(seeder.HttpTransport(config.load({}).node_url).headers["Host"], "localhost:9944")
        self.assertNotIn("Host", seeder.HttpTransport("https" + ":" + "//" + f"{config.HOST_GATEWAY}:443").headers)

    def test_a_redirect_is_an_error_and_is_not_followed(self):
        target = Trap(self)
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                node = Trap(self, status=status, location=local_url(target.port))
                rpc = seeder.Rpc(seeder.HttpTransport(local_url(node.port)), 0, 10, 32)
                with self.assertRaises(seeder.NodeError) as caught:
                    seeder.read_head(rpc)
                self.assertNotIsInstance(caught.exception, seeder.NodeUnreachable)
                self.assertIn(f"HTTP {status} on chain_getFinalizedHead", str(caught.exception))
                self.assertEqual((len(node.requests), target.requests), (1, []))
        # the control: a default urllib opener follows a 302 to the target
        node = Trap(self, status=302, location=local_url(target.port))
        try:
            urllib.request.build_opener().open(urllib.request.Request(local_url(node.port), data=b"{}", method="POST"),
                                               timeout=10).read()
        except urllib.error.HTTPError:
            pass
        self.assertEqual(len(target.requests), 1)

    def test_the_fake_node_refuses_any_other_address(self):
        for bind in ("0.0.0.0", "::", "10.0.0.2", "localhost"):
            with self.subTest(bind=bind):
                p = subprocess.run([sys.executable, "-I", "-B", FAKE_NODE, "--seed", GOLDEN2_SEED, "--port", "0",
                                    "--bind", bind], capture_output=True, text=True, timeout=30)
                self.assertEqual(p.returncode, 2)
                self.assertIn("REFUSED", p.stderr)
                self.assertEqual(p.stdout, "")

    @needs_bin
    def test_the_loop_command_writes_a_file_and_exits_after_max_blocks_with_no_sim(self):
        port = self.start_node(GOLDEN2_SEED)
        sim_log = os.path.join(self.dir, "sim.log")
        env = self.env(port, SIM_CMD=SIM_CMD, FAKE_SIM_LOG=sim_log)
        p = subprocess.run([sys.executable, "-I", "-B", LOOP_PY, "--no-sim", "--max-blocks", "1"], env=env,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        lines = p.stdout.splitlines()
        self.assertEqual(sum(" INFO block=" in ln for ln in lines), 1)
        self.assertEqual(sum(" INFO first file written " in ln for ln in lines), 1)
        self.assertEqual(sum(" INFO stopped after 1 block files" in ln for ln in lines), 1)
        self.assertTrue(any(" INFO start " in ln and " sim=off" in ln for ln in lines))
        self.assertEqual([ln for ln in lines if " WARN " in ln or " ERROR " in ln], [])
        self.assertEqual(os.listdir(os.path.join(self.dir, "out", "blocks")), [f"dtaostats-{GOLDEN['golden2']}.json"])
        check_file(self, os.path.join(self.dir, "out", "dtaostats.json"))
        self.assertFalse(os.path.exists(sim_log))

    @needs_bin
    def test_a_refusing_node_leaves_the_process_up_with_no_further_post(self):
        posts_log = os.path.join(self.dir, "posts.txt")
        # posts 1-3 read and write the first block; post 4, the next head read, is refused (HTTP 429)
        port = self.start_node(GOLDEN2_SEED, extra=("--refuse-from", "4", "--posts-log", posts_log))
        out_dir = os.path.join(self.dir, "out")
        latest = os.path.join(out_dir, "dtaostats.json")

        def stale():
            try:
                return read_json(latest)["meta"]["stale"] is True
            except (OSError, ValueError, KeyError, TypeError):
                return False

        p = subprocess.Popen([sys.executable, "-I", "-B", LOOP_PY, "--no-sim"], env=self.env(port),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            self.assertTrue(wait_for(stale, 60))
            time.sleep(1.5)  # several polls at POLL_SECONDS=0.2
            self.assertIsNone(p.poll(), "the process exited on a refusal")
            health_run = subprocess.run([sys.executable, "-I", "-B", os.path.join(LOOP_DIR, "health.py")],
                                        env={"OUT_DIR": out_dir, "PATH": os.environ.get("PATH", "")},
                                        capture_output=True, text=True, timeout=30)
            p.send_signal(15)
            out, _ = p.communicate(timeout=30)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        self.assertEqual(health_run.returncode, 1, health_run.stdout)
        self.assertIn("HTTP 429", health_run.stdout)
        with open(posts_log) as f:
            self.assertEqual([ln.split()[0] for ln in f], ["1", "2", "3", "4"])
        self.assertEqual(p.returncode, 0, out)
        errors = [ln for ln in out.splitlines() if " ERROR " in ln]
        self.assertEqual(len(errors), 1, out)
        self.assertIn("the node refused requests with HTTP 429; reading has stopped", errors[0])

    @needs_bin
    def test_a_stop_signal_ends_the_loop_cleanly(self):
        port = self.start_node(GOLDEN2_SEED)
        latest = os.path.join(self.dir, "out", "dtaostats.json")
        p = subprocess.Popen([sys.executable, "-I", "-B", LOOP_PY, "--no-sim"], env=self.env(port),
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            self.assertTrue(wait_for(lambda: os.path.exists(latest), 60))
            p.send_signal(15)
            out, _ = p.communicate(timeout=30)
        finally:
            if p.poll() is None:
                p.kill()
                p.communicate()
        self.assertEqual(p.returncode, 0, out)
        self.assertIn(" INFO stopped by a signal after block ", out)
        self.assertEqual([n for n in os.listdir(os.path.join(self.dir, "out")) if n.startswith(".tmp-")], [])


def load_tests(loader, tests, pattern):
    """All tests, or with LOOP_TEST_HALF=1 or 2 every other one: tests/run.sh runs the two halves at the same time."""
    half = os.environ.get("LOOP_TEST_HALF")
    each = [t for case in tests for t in case]
    return unittest.TestSuite(each[int(half) - 1::2] if half else each)
