"""The block loop: follow a node's finalized head and write one JSON file per finalized block.

Run: python3 tools/loop/loop.py      (every setting is in tools/loop/config.py, read from the
environment)
     python3 tools/loop/loop.py --block N      (that one block, then the end: Loop.run_block)

At start it asks the binary for its compiled runtime spec version (`BIN version`, one JSON line).
Without an answer it stays up but reads nothing: one ERROR line naming the fix, the latest file
marked stale once (so the health check fails), no node call, and the binary asked again every poll;
reading starts with one INFO line once it answers. Then, again and again:
  a. read the finalized head hash; a hash already seen means no new block yet;
  b. read the block number at that hash (with the runtime version, Timestamp.Now and the other
     values of the info post, one post). If blocks were missed since the last one read: when the
     head is at most CATCHUP_MAX_BLOCKS past it, read and write every missed block first, in
     order, each at its own hash (the hash of the next one comes in each info post); further
     behind, jump to the head: one WARN line names the missed blocks, which are never read later.
     The info post also reads the Lending pallet's three switches and TotalPositions (absent = off):
     when any is on, one WARN LENDING_ACTIVE line (again only when what is on changes; the forecast
     opens and closes no position) and meta.lending_active true on each such block;
  c. if the node's spec version at that hash is not the binary's (the chain upgraded its runtime
     and this build is older, or newer), the loop keeps going: one ERROR SPEC_MISMATCH line per new
     node spec (not a stop) names the fix (tools/upgrade.sh with that spec), every
     block file carries meta.native_spec_mismatch (the node's spec,
     this build's, and the block since when) and the flag spec_mismatch, and the step and the
     simulation run with NATIVE_NODE_SPEC set to the node's spec, so that this build's runtime
     replays the newer chain state. The live next-block check (i) then shows, block by block,
     whether the predicted values still equal the chain's. One INFO line when the node runs the
     compiled spec again. A newer runtime that lacks a runtime API the info post asks for gives
     blocks that are skipped with a WARN line each (the file before them stays, and goes stale);
  d. read the seed at that hash and run `BIN step` on it in a fresh temp dir, inside a new network
     namespace (unshare -rn) when the kernel allows it; the binary has no network code either way;
  e. decode the 13 counters of H+1 from the step's candidate into the `next` groups;
  f. the pool values at H from the seed go to each row's `observed` group;
  g. run the forecast from this seed, unless one is running or the wait after a failed one is on
     (simrunner.py: a time limit per run, and a doubling wait after each failure). The block's file
     waits for it up to WAIT_SECONDS (_own_forecast), so that every number in the file is of that
     block; a slower one runs beside the blocks, and each file carries the newest result there is;
  h. write blocks/dtaostats-<block>.json and dtaostats.json (the same bytes, each renamed into
     place), then delete block files beyond RETENTION_BLOCKS, oldest first;
  i. when block H-1 was processed just before, compare the next values predicted at H-1 with the
     chain's own counters in the seed of H (meta.native_meter), with running totals. The root
     proportion of a subnet whose epoch ran in H is listed there, not counted (document.meter).
A block that takes longer than the next one to come just leads to a jump at (b): nothing queues.

Logs go to stdout: one INFO line per block (block, rows, calls, MB, seconds, the forecast age, the
meter, flags), WARN lines, a few INFO lines at start, and stage lines at DEBUG.
SIGTERM or SIGINT ends the loop between blocks. Exit codes: 0 after a stop signal or MAX_BLOCKS
files, or when the block of --block is written; 3 when it is not; 2 a bad setting, or a fault at start that
the run cannot get past, each with one line
"ERROR STOP <CODE>: <what>; fix: <how>": OUT_DIR cannot be written (DATA_NOT_WRITABLE), the node gives
no answer within START_GRACE seconds (NODE_UNREACHABLE; a loopback NODE_URL is tried again at the same
port on the Docker host first), or the node does not serve the first block (MISSING_BLOCK); 4 the
next reads would pass MAX_CALLS (not sent). Once the node has served a block nothing exits: a lost
node gives one WARN NODE_UNREACHABLE line per outage (the latest file marked stale) and one INFO
NODE_BACK line when blocks come again; a block the node no longer serves gives one WARN MISSING_BLOCK
line and is counted. A binary that cannot tell its spec version is not an exit (see above), so a
container restart policy cannot loop on it.
When the node refuses requests (HTTP 403 or 429), reading stops at once: one ERROR line, the
latest file is rewritten once marked stale (so the health check fails), and the process stays up
with no further node call until it is restarted. It never exits on a refusal, so a container
restart policy cannot turn a rate limit into a loop of restarts.
"""
import dataclasses
import hashlib
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

_HERE = os.path.dirname(os.path.abspath(__file__))
for _p in (_HERE, os.path.join(os.path.dirname(_HERE), "verify")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
import config  # noqa: E402
import document  # noqa: E402
import gamma  # noqa: E402
import seeder  # noqa: E402
import simrunner  # noqa: E402
import terms  # noqa: E402
import v2  # noqa: E402
import verify  # noqa: E402

VERSION = "0.2.0"  # meta.version: moves when the numbers of a block file change their meaning (docs/upgrade.md)


def spec_fix(theirs, ours):
    """What to do about a node on runtime `theirs` when this build holds the rules of `ours`."""
    if theirs > ours:
        return f"tools/upgrade.sh {theirs}, in the folder of docker-compose.yml"
    return "none needed: this build is ahead, and fits once the chain moves"


def n_blocks(n):
    return f"{n} block" if n == 1 else f"{n} blocks"

STEP_TIMEOUT = 120  # seconds; the step takes well under one
VERSION_TIMEOUT = 30
BLOCK_ATTEMPTS = 3  # tries of one block on a node error, at the same hash
WAIT_SECONDS = 18.0  # how long a block's file waits for its own forecast: one and a half of the chain's blocks
NEAR_HEAD = 15  # blocks: a forecast from a missed block this near would still run when the head is read, which makes its own
BACKOFF_CAP = 60.0  # seconds, the longest wait between tries while the node does not answer
EXIT_STOPPED, EXIT_SETUP, EXIT_NO_FILE, EXIT_RUN_CAP = 0, 2, 3, 4
SAVED_SIM_MAX_AGE = 7_200  # blocks: at start, a saved simulation result older than this is not carried
START_GRACE = 60.0  # seconds from start for the node's first answer; then STOP NODE_UNREACHABLE
NODE_FIX = ("start the node with --rpc-external and let the firewall pass its port to Docker, or set NODE_URL "
            "(from Docker the host is host.docker.internal)")
GATEWAY_FIX = ("the node must listen beyond 127.0.0.1 (subtensor --rpc-external) and the firewall must let the "
               "docker bridge reach port {port}")
MISSING_FIX = "use an archive node, or a synced node that serves the state of its finalized head"
DATA_FIX = ("make OUT_DIR writable for this user: for the compose service, run chmod a+rwx ./data (or sudo chown -R "
            "1000:1000 ./data) once")
REFUSED_FIX = "check the node's rate limit"
FORBIDDEN_FIX = ("if the node is yours, start it with --rpc-cors=all too (without that flag a subtensor node takes "
                 "only requests addressed to localhost)")
BIN_FIX = ("point BIN at this build's native binary, one that answers `version` with one JSON line "
           "holding spec_version; the loop asks it again every poll")
BIN_STALE = "the binary does not answer `version`; no block is read"

log = logging.getLogger("dtaostats.loop")


class BinUnusable(Exception):
    """BIN does not answer `version` with its runtime spec version."""


def refused_fix(err):
    """What to do about a refusal (seeder.NodeRefused). HTTP 403 is how a subtensor node turns away a request
    that is not addressed to localhost; the others are rate limits."""
    return FORBIDDEN_FIX if err.status == 403 else REFUSED_FIX


class SetupStop(Exception):
    """A fault at start that the run cannot get past: one "ERROR STOP <CODE>: <what>; fix: <how>" line,
    then exit EXIT_SETUP, as for a bad setting. Faults after the first served block are WARN lines, never
    a stop: a container restart policy would turn a stop there into a loop of restarts."""

    def __init__(self, code, what, fix):
        super().__init__(f"{code}: {what}; fix: {fix}")
        self.code = code


def _no_answer(err):
    """How the start lines name a failed head read: no answer at all, or an answer that is an error."""
    return "no answer" if isinstance(err, seeder.NodeUnreachable) else "no usable answer"


def setup_logging(level):
    logging.addLevelName(logging.WARNING, "WARN")
    handler = logging.StreamHandler(sys.stdout)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%dT%H:%M:%SZ")
    fmt.converter = time.gmtime
    handler.setFormatter(fmt)
    log.handlers = [handler]
    log.propagate = False
    log.setLevel({"WARN": logging.WARNING}.get(level, getattr(logging, level)))


def sha12_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


def unshare_allowed():
    """True when this kernel lets us run a command in a new user + network namespace."""
    try:
        return subprocess.run(["unshare", "-rn", "true"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def compiled_spec(binary):
    """The runtime spec version compiled into the binary, from BIN version (one JSON line); raises
    BinUnusable when there is none."""
    try:
        p = subprocess.run([binary, "version"], stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=VERSION_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise BinUnusable(f"cannot run {binary!r} version: {e}")
    lines = [ln for ln in p.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]
    try:
        if p.returncode != 0 or len(lines) != 1:
            raise ValueError(f"exit {p.returncode}, {len(lines)} output lines")
        spec = json.loads(lines[0])["spec_version"]
        if not isinstance(spec, int) or isinstance(spec, bool):
            raise ValueError("spec_version is not an integer")
    except (ValueError, KeyError, TypeError) as e:
        raise BinUnusable(f"{binary!r} version gave no spec_version ({e})")
    return spec


class Loop:
    """The loop's state. clock (monotonic seconds), wall (seconds since 1970) and sleep can be
    injected for tests; by default sleep waits on the stop event, so a stop signal cuts it short. The one
    wait a stop signal does not cut short is the spacing between two posts to the node (REQUEST_SPACING,
    or the floor of a public endpoint): a block in progress is finished at that spacing, never faster."""

    def __init__(self, cfg, transport=None, clock=time.monotonic, wall=time.time, sleep=None, fallback=None):
        self.cfg = cfg
        self.stopping = threading.Event()
        self.clock, self.wall = clock, wall
        self.sleep = sleep or self.stopping.wait
        self.transport = transport or seeder.HttpTransport(cfg.node_url)
        # A loopback NODE_URL is the container itself inside Docker: until the node first answers, the same
        # scheme and port on the Docker host is tried too. A test that injects a transport opts in with fallback.
        self.gateway_url = config.gateway_url(cfg.node_url)
        self.primary, self.fallback = self.transport, None
        if self.gateway_url is not None and (transport is None or fallback is not None):
            self.fallback = fallback or seeder.HttpTransport(self.gateway_url)
        self.addr_fixed = False  # the node answered once: its address is fixed from then on
        self.served = False  # the node served one whole block: from then on a fault never stops the run
        self.outage = None  # set while the node gives no usable answer after a served block
        self.missing_skipped = 0  # blocks skipped because the node does not serve them (MISSING_BLOCK)
        # The spacing sleep is a plain sleep: self.sleep returns at once after a stop signal, and the posts of
        # the block in progress would then go out with no spacing at all.
        self.rpc = seeder.Rpc(self.transport, cfg.request_spacing, cfg.max_calls_per_block,
                              cfg.batch_requests, clock=clock, sleep=sleep or time.sleep, run_cap=cfg.max_calls)
        self.endpoint = config.redact(cfg.node_url)
        self.decls = seeder.read_decls(seeder.DECLS)
        self.tmp = os.path.join(cfg.out_dir, "tmp")
        self.latest = os.path.join(cfg.out_dir, document.LATEST)
        self.last_block = self.last_hash = None
        self.head = 0  # the finalized head as last read
        self.prev = None  # the last processed block and its predicted next values, for the meter
        self.meter_total = {"blocks": 0, "subnet_blocks": 0, "equal": 0}
        # set while the node runs another runtime spec: {"spec": theirs, "since": the first block read of it, "seen":
        # True when the block before that one was read too, so that "since" is the block of the change}
        self.mismatch = None
        self.spec_read = None  # the last block whose runtime spec was read
        self.lending = None  # set while the Lending items read on: what is on (seeder.lending_state)
        self.refused = None  # set once the node refused us (HTTP 403 / 429): no node call until a restart
        self.bin_error = None  # set while BIN does not answer `version`: no node call until it does
        self.deferred_refusal = None  # a refusal of the add-on post, raised once the block file is written
        self.node_down = False
        self.backoff = 0.0
        self.pending_flags = []
        self.last_undefined = ""
        self.terms_failed = []  # the emission-terms keys a failure nulled on the last block: one WARN per run
        self.nonet = []
        self.spec = self.bin_sha12 = None
        self.sims = None
        self.saved_sim_checked = False
        self.t_start = None
        self.first_written = False
        self.blocks_written = 0

    # ---- start and run ----

    def start(self):
        self.t_start = self.clock()
        for w in self.cfg.warnings:
            log.warning("%s", w)
        self._probe_out_dir()
        for name in os.listdir(self.tmp):  # step dirs a stopped run left behind
            shutil.rmtree(os.path.join(self.tmp, name), ignore_errors=True)
        for d in (self.cfg.out_dir, os.path.join(self.cfg.out_dir, document.BLOCKS_DIR)):
            for name in os.listdir(d):  # temp files of an interrupted write
                if name.startswith(".tmp-"):
                    os.unlink(os.path.join(d, name))
        self._check_bin()
        if unshare_allowed():
            self.nonet = ["unshare", "-rn"]
        else:
            self.nonet = []
            log.info("unshare -rn is not permitted here: the step and the simulation run without a new "
                     "network namespace (the binary has no network code)")
        self.sims = simrunner.SimRunner(self.cfg, self.nonet, seeder.DECLS, log, clock=self.clock,
                                        engine=lambda: self.bin_sha12)
        if not self.cfg.block:  # one block makes its own forecast, never an older saved one
            self.sims.load()
        log.info("start version=%s node=%s spacing_s=%g spec_version=%s bin_sha12=%s out_dir=%s "
                 "retention_blocks=%d horizons=%s sim=%s forecast_parallel=%s root_sell_rule=%s choices=%s",
                 VERSION, self.endpoint,
                 self.cfg.request_spacing, "-" if self.spec is None else self.spec, self.bin_sha12 or "-",
                 self.cfg.out_dir, self.cfg.retention_blocks, ",".join(map(str, self.cfg.horizons)),
                 "on" if self.sims.enabled else "off",
                 self.cfg.forecast_parallel if self.cfg.forecast else "-",  # the setting of record
                 self.cfg.root_sell_rule if self.cfg.forecast else "-",  # ROOT_SELL_RULE, as meta.forecast names it
                 ",".join(f"{k}={v}" for k, v in self.cfg.choices))
        if self.cfg.forecast and self.cfg.forecast_step == "1":
            log.info("the exact engine makes the forecast (FORECAST_STEP=1): a run takes minutes, and each file carries "
                     "the last one; when tools/upgrade.sh set it, .env names the subnets in which the fast engine differs")

    def _probe_out_dir(self):
        """At start: OUT_DIR, its blocks folder and the temp folder exist or are made, and each takes a new
        file; else STOP DATA_NOT_WRITABLE, before any node call."""
        for d in (self.cfg.out_dir, os.path.join(self.cfg.out_dir, document.BLOCKS_DIR), self.tmp):
            try:
                os.makedirs(d, exist_ok=True)
                fd, probe = tempfile.mkstemp(prefix=".tmp-probe-", dir=d)
                os.close(fd)
                os.unlink(probe)
            except OSError as e:
                raise SetupStop("DATA_NOT_WRITABLE", f"{d} cannot be written by uid {os.getuid()} gid {os.getgid()} "
                                f"({e.strerror or e})", DATA_FIX)

    def _check_bin(self):
        """Ask BIN for its runtime spec; True when it answers. The first failure logs one ERROR line
        naming the fix and marks the latest file stale once; while it lasts the loop makes no node
        call and asks again every poll; the answer that ends it logs one INFO line."""
        try:
            spec = compiled_spec(self.cfg.bin)
            sha12 = sha12_file(self.cfg.bin)
        except (BinUnusable, OSError) as e:
            if self.bin_error is None:
                self.bin_error = str(e)
                log.error("%s (%s); fix: %s", BIN_STALE, e, BIN_FIX)
                self._mark_stale(BIN_STALE, BIN_FIX)
            return False
        if self.bin_error is not None:
            log.info("the binary answers `version` again (runtime spec %d, sha12 %s): reading starts", spec, sha12)
            self.bin_error = None
        self.spec, self.bin_sha12 = spec, sha12
        return True

    def run(self):
        try:
            self.start()
            while not self.stopping.is_set():
                _, wait = self.iterate()
                if wait and not self.stopping.is_set():
                    self.sleep(wait)
            if self.cfg.max_blocks and self.blocks_written >= self.cfg.max_blocks:
                log.info("stopped after %d block files (the MAX_BLOCKS limit)", self.blocks_written)
            else:
                log.info("stopped by a signal after block %s", self.last_block)
            return EXIT_STOPPED
        except SetupStop as e:
            log.error("STOP %s", e)
            return EXIT_SETUP
        except seeder.RunCap as e:
            log.error("STOP RUN_CALL_CAP: %s (posts sent: %d)", e, self.rpc.run_calls)
            return EXIT_RUN_CAP
        finally:
            if self.sims is not None:
                self.sims.stop()

    def run_block(self):
        """--block N: read block N at its own hash, write its files into this run's own folder (OUT_DIR/block-N,
        so that the files of a running service stay as they are) and end. The same reads, replay and forecast
        as for a block at the head; its one difference is that a block with another runtime's rules is refused."""
        n = self.cfg.block
        try:
            self.start()
            if self.bin_error is not None:  # its ERROR line is out
                return EXIT_SETUP
            path = self._one_block(n, self.rpc.new_block(), self.clock())
            if path is None:
                log.error("block %d is not written: see the line above", n)
                return EXIT_NO_FILE
            log.info("block %d is written: %s (%.1f s from start)", n, self.latest, self.clock() - self.t_start)
            return EXIT_STOPPED
        except SetupStop as e:
            log.error("STOP %s", e)
            return EXIT_SETUP
        except seeder.NodeRefused as e:
            log.error("the node refused requests with %s; block %d is not written; fix: %s",
                      getattr(e, "what", f"HTTP {e.status}"), n, refused_fix(e))
            return EXIT_NO_FILE
        except seeder.RunCap as e:
            log.error("STOP RUN_CALL_CAP: %s (posts sent: %d)", e, self.rpc.run_calls)
            return EXIT_RUN_CAP
        finally:
            if self.sims is not None:
                self.sims.stop()

    def _one_block(self, n, counters, t0):
        """The file of block n, or None. A block that is not final yet, that the node does not serve or that
        another runtime's rules made is a SetupStop."""
        head = None
        while head is None:  # the node's first answer, within START_GRACE, as at a service's start
            if self.stopping.is_set():
                return None
            try:
                head = self._read_head()
            except seeder.NodeRefused:
                raise
            except seeder.NodeError as e:
                self.sleep(self._node_failed(e))
        self._node_ok()
        final = self._tries(f"the hash of block {n}", lambda: seeder.read_final_block(self.rpc, head, n))
        if final is None:
            return None
        if n > final[0]:
            raise SetupStop("BLOCK_NOT_FINAL", f"block {n} is not final yet: the finalized head is block {final[0]}",
                            "ask for a block up to the finalized head")
        if final[1] is None:
            raise SetupStop("MISSING_BLOCK", f"{self.endpoint} knows no block {n}", MISSING_FIX)
        spec = self._tries(f"the runtime version at block {n}", lambda: seeder.read_spec(self.rpc, final[1]),
                           block=f"block {n}")
        if spec is None:
            return None
        if spec != self.spec:
            raise SetupStop("OTHER_RULES", f"block {n} was made by the rules of runtime {spec}, this build holds the "
                            f"rules of runtime {self.spec}; no file is written",
                            f"use a build of runtime {spec} (an earlier or later commit of this repository)")
        info = self._tries(f"the block info of block {n}",
                           lambda: seeder.read_info(self.rpc, final[1], self.decls, spec=self.spec), block=f"block {n}")
        return None if info is None else self._block(final[1], info, counters, t0, [])

    def request_stop(self, *_):
        self.stopping.set()

    # ---- one poll ----

    def iterate(self):
        """One poll: (the last written block file or None, seconds to wait before the next poll)."""
        ended = self.sims.poll() if self.sims else None
        if ended in ("finished", "updated"):
            self.pending_flags.append(f"sim_{ended}")
        if self.refused is not None:
            return None, self.cfg.poll_seconds  # no node call until the process is restarted
        if self.bin_error is not None and not self._check_bin():
            return None, self.cfg.poll_seconds  # no node call until the binary answers `version`
        try:
            return self._poll()
        except seeder.NodeRefused as e:
            self._refuse(e)
            return None, self.cfg.poll_seconds

    def _refuse(self, err):
        """The node refused us: stop reading for good (until a restart), say so once, and mark the
        latest file stale once so that the health check fails."""
        what, fix = getattr(err, "what", f"HTTP {err.status}"), refused_fix(err)
        self.refused = {"status": err.status}
        self.deferred_refusal = None
        log.error("the node refused requests with %s; reading has stopped; %s, then restart (NODE_URL=%s)",
                  what, fix, self.endpoint)
        self._mark_stale(f"the node refused requests with {what}; reading has stopped",
                         f"{fix}, then restart this process")

    def _mark_stale(self, reason, fix):
        """Rewrite the latest file once, its last content marked stale with this reason and fix, so that
        the health check fails. With no readable latest file there is nothing to mark: one WARN line
        (the health check fails on its absence)."""
        try:
            with open(self.latest, "rb") as f:
                previous = f.read()
            shown = json.loads(previous)["meta"]["block"]
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("no readable %s to mark stale: the health check fails on its absence", self.latest)
            return
        since = shown + 1 if isinstance(shown, int) else None  # the first block the file does not show
        data = document.stale_bytes(previous, reason=reason, fix=fix, since=since, info=None,
                                    version=VERSION, horizons=self.cfg.horizons, binary_sha12=self.bin_sha12,
                                    meter_total=self.meter_total, counters=self.rpc.counters, now=self.wall(),
                                    choices=self.cfg.chosen)
        try:
            document.replace_file(self.latest, data)
        except OSError as e:
            log.warning("%s could not be marked stale: %s", self.latest, e)

    def _poll(self):
        counters = self.rpc.new_block()
        try:
            head = self._read_head()
        except seeder.NodeRefused:
            raise
        except seeder.NodeError as e:
            return None, self._node_failed(e)
        self._node_ok()
        if head == self.last_hash:
            return None, self.cfg.poll_seconds
        path = self.process(head, counters)
        return path, 0.0 if path else self.cfg.poll_seconds

    def _read_head(self):
        """The finalized head's hash. Until the node first answers, a loopback NODE_URL (the container
        itself, inside Docker) that gives no answer is tried again at the same scheme and port on the
        Docker host (config.gateway_url); the address that answers is used from then on, named in one
        INFO line."""
        if self.addr_fixed or self.fallback is None:
            head = seeder.read_head(self.rpc)
        else:
            try:
                head = seeder.read_head(self.rpc)
            except seeder.NodeUnreachable as first:
                self.rpc.transport = self.fallback
                try:
                    head = seeder.read_head(self.rpc)
                except seeder.NodeError as second:
                    self.rpc.transport = self.primary
                    if isinstance(second, seeder.NodeUnreachable):
                        raise seeder.NodeUnreachable(f"{first}; {config.redact(self.gateway_url)}: {second}")
                    raise
                self.transport, self.endpoint = self.fallback, config.redact(self.gateway_url)
            log.info("the node answers at %s; that address is used from now on", self.endpoint)
        self.addr_fixed = True
        return head

    def _unreachable_stop(self, err):
        """STOP NODE_UNREACHABLE at the end of the start grace; both addresses for a loopback NODE_URL."""
        if self.fallback is not None and not self.addr_fixed:
            port = urllib.parse.urlsplit(self.gateway_url).port
            return SetupStop("NODE_UNREACHABLE", f"{self.endpoint} and {config.redact(self.gateway_url)} do not "
                             f"answer in {START_GRACE:g} s ({err})", GATEWAY_FIX.format(port=port))
        return SetupStop("NODE_UNREACHABLE", f"{self.endpoint} gave {_no_answer(err)} in {START_GRACE:g} s ({err})",
                         NODE_FIX)

    def _outage_begin(self, err):
        """The node gives no usable answer after a served block: one WARN line for the outage and the
        latest file marked stale once; later failures of the same outage log only at DEBUG."""
        if self.outage is not None:
            log.debug("the node still fails: %s", err)
            return
        self.outage = {"after": self.last_block, "t0": self.clock(), "skipped": 0}
        if isinstance(err, seeder.NodeUnreachable):
            log.warning("NODE_UNREACHABLE: %s lost after block %s (%s); retrying with a backoff of at most %g s",
                        self.endpoint, self.last_block, err, BACKOFF_CAP)
        else:
            log.warning("an error from the node at NODE_URL=%s after block %s (%s); retrying with a backoff of at "
                        "most %g s", self.endpoint, self.last_block, err, BACKOFF_CAP)
        self._mark_stale(f"the node at {self.endpoint} gives no usable answer after block {self.last_block}",
                         NODE_FIX)

    def _node_back(self, H):
        """The first block info read after an outage: one INFO NODE_BACK line."""
        if self.outage is None:
            return
        o, self.outage = self.outage, None
        log.info("NODE_BACK at block %d (lost after block %s, for %.0f s%s)", H, o["after"], self.clock() - o["t0"],
                 "" if not o["skipped"] else f"; {o['skipped']} block reads skipped while it was lost")

    def _node_ok(self):
        if self.node_down:
            log.debug("the node answers again")
            self.node_down, self.backoff = False, 0.0

    def _node_failed(self, err):
        """No usable answer to the head read. Before the node has served a block (at start): tries again
        within START_GRACE seconds from start, then STOP NODE_UNREACHABLE. After it: one WARN per outage, the
        latest file marked stale once, and a backoff that doubles up to BACKOFF_CAP; never a stop."""
        self.backoff = min(BACKOFF_CAP, max(1.0, self.backoff * 2))
        if not self.served:
            waited = self.clock() - self.t_start
            if waited >= START_GRACE:
                raise self._unreachable_stop(err)
            if not self.node_down:
                log.info("%s yet from the node at %s (%s); trying again for up to %g s from start", _no_answer(err),
                         self.endpoint, err, START_GRACE)
            else:
                log.debug("the node still fails: %s", err)
            self.node_down = True
            return min(self.backoff, START_GRACE - waited)
        self.node_down = True
        self._outage_begin(err)
        return self.backoff

    def _tries(self, what, fn, block=None):
        """fn() with up to BLOCK_ATTEMPTS tries on a node error, at the same hash; None when all fail.
        block names the block in the MISSING_BLOCK lines. No answer after a served block opens an outage
        (one WARN for it); the tries of an outage and of a block the node does not serve log at DEBUG."""
        for attempt in range(1, BLOCK_ATTEMPTS + 1):
            try:
                return fn()
            except seeder.NodeRefused:
                raise
            except seeder.CallCap as e:  # one line with the fix (config.py MAX_CALLS_PER_BLOCK)
                log.warning("%s: %s; the block is skipped: MAX_CALLS_PER_BLOCK is %d, raise it", what, e,
                            self.rpc.max_calls)
                return None
            except seeder.NodeError as e:
                quiet = isinstance(e, (seeder.BlockMissing, seeder.NodeUnreachable))
                if isinstance(e, seeder.NodeUnreachable) and self.served:
                    self._outage_begin(e)
                if attempt == BLOCK_ATTEMPTS or self.stopping.is_set():
                    self._skipped(what, block, attempt, e)
                    return None
                wait = float(2 ** (attempt - 1))
                (log.debug if quiet else log.warning)("%s failed (%s); try %d of %d in %g s", what, e, attempt + 1,
                                                      BLOCK_ATTEMPTS, wait)
                self.sleep(wait)
        return None

    def _skipped(self, what, block, tries, err):
        """A block skipped after its tries. One the node does not serve: STOP MISSING_BLOCK when it is the
        first block the run needs, else one WARN MISSING_BLOCK line with the count of the run."""
        if isinstance(err, seeder.BlockMissing):
            if not self.served:
                raise SetupStop("MISSING_BLOCK", f"{block or what} is not served by {self.endpoint} ({err})",
                                MISSING_FIX)
            self.missing_skipped += 1
            log.warning("MISSING_BLOCK: %s skipped after %d tries (%s); %d skipped since start", block or what, tries,
                        err, self.missing_skipped)
        elif isinstance(err, seeder.NodeUnreachable) and self.outage is not None:
            self.outage["skipped"] += 1
            log.debug("%s failed %d times (%s); the block is skipped", what, tries, err)
        else:
            log.warning("%s failed %d times (%s); the block is skipped", what, tries, err)

    # ---- one block ----

    def process(self, head, counters):
        """Read, replay and write the block at the head, and first every missed block when the head
        is at most CATCHUP_MAX_BLOCKS past the last one read; the last block file written, or None."""
        t0 = self.clock()
        flags, self.pending_flags = self.pending_flags, []
        # Stop before the info post and one storage post if they would pass the run cap. The add-on
        # post of a simulation start is not counted here: when it alone would pass the cap, the block
        # file is still written, with no simulation (_sim_seed), and the run stops at the next read.
        self.rpc.ensure(2)
        want = None if self.last_block is None else self.last_block + 1
        info = self._tries(f"the block info at head {head[:12]}",
                           lambda: seeder.read_info(self.rpc, head, self.decls, hash_of=want, spec=self.spec),
                           block=f"the finalized head {head[:18]}")
        if info is None:
            self.last_hash, self.prev = head, None
            return None
        self.head = H = info["block"]
        self._node_back(H)
        written = None
        if want is not None and H > want:
            first, last = want, H - 1
            if H - self.last_block <= self.cfg.catchup_max_blocks:
                written = self._catch_up(first, last, info.get("next_hash"))
                self.rpc.counters = counters  # the head's posts so far belong to the head block
                t0 = self.clock()
                if self.stopping.is_set():  # a refusal comes out of _catch_up as an exception instead
                    return written
            else:
                log.warning("gap: blocks %d to %d were not read (%s, more than CATCHUP_MAX_BLOCKS=%d "
                            "behind); jumping to block %d", first, last, n_blocks(last - first + 1),
                            self.cfg.catchup_max_blocks, H)
                flags.append("gap")
        return self._block(head, info, counters, t0, flags) or written

    def _catch_up(self, first, last, first_hash):
        """Read and write blocks first..last in order, each at its own hash; the last file written."""
        log.info("catching up: blocks %d to %d (%s) before the head", first, last, n_blocks(last - first + 1))
        written, block_hash = None, first_hash
        for n in range(first, last + 1):
            if self.stopping.is_set():
                break
            counters = self.rpc.new_block()
            t0 = self.clock()
            if block_hash is None:
                block_hash = self._tries(f"the hash of block {n}", lambda: seeder.read_block_hash(self.rpc, n))
                if block_hash is None:
                    self.prev = None
                    continue
            self.rpc.ensure(2)
            ask = n + 1 if n < last else None
            info = self._tries(f"the block info of block {n}",
                               lambda: seeder.read_info(self.rpc, block_hash, self.decls, hash_of=ask,
                                                        spec=self.spec), block=f"block {n}")
            block_hash = None if info is None else info.get("next_hash")
            if info is None:
                self.prev = None
                continue
            if info["block"] != n:
                log.warning("the hash given for block %d is block %d; the catch-up stops", n, info["block"])
                self.prev = None
                break
            written = self._block(info["hash"], info, counters, t0, ["catch_up"]) or written
        return written

    def _block(self, block_hash, info, counters, t0, flags):
        """Replay and write one block whose info is read; the block file path, or None when skipped."""
        H = info["block"]
        prev = self.prev
        contiguous = prev is not None and H == prev["block"] + 1 and info["parent"] == prev["hash"]
        self.last_block, self.last_hash, self.prev = H, block_hash, None
        self._check_spec(info, flags)
        self._check_lending(info, flags)
        seed = self._tries(f"the seed of block {H}", lambda: seeder.read_seed(self.rpc, info, self.decls, self.endpoint),
                           block=f"block {H}")
        if seed is None:
            return None
        self.served = True
        read_s = self.clock() - t0
        log.debug("block %d read: %d keys in %d posts, %.3f s", H, len(seed["kv"]), counters.calls, read_s)
        tmpdir = tempfile.mkdtemp(prefix=f"step-{H}-", dir=self.tmp)
        path = None
        try:
            path = self._replay_and_write(info, seed, counters, tmpdir, t0, read_s, flags,
                                          prev if contiguous else None)
        except document.BadSeed as e:
            log.warning("block %d is skipped: %s", H, e)
        except OSError as e:
            log.warning("block %d is skipped: a file could not be written or read: %s", H, e)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        if self.deferred_refusal is not None:  # the add-on post was refused: the block is done, now stop
            refusal, self.deferred_refusal = self.deferred_refusal, None
            raise refusal
        return path

    def _replay_and_write(self, info, seed, counters, tmpdir, t0, read_s, flags, prev):
        H = info["block"]
        seed_path = os.path.join(tmpdir, "seed.json")
        data = seeder.seed_bytes(seed)
        with open(seed_path, "wb") as f:
            f.write(data)
        seed_sha12 = hashlib.sha256(data).hexdigest()[:12]
        change = document.version_change(seed)
        if change is not None:
            flags.append("version_change")
            log.info("block %d: the chain changed from runtime spec %d to %d in this block; what the new code changes once in "
                     "stored values runs at the start of block %d and is not in the replay, so the check of that block can "
                     "differ", H, change["from_spec"], change["to_spec"], H + 1)
        cand, drained, step_s = self._step(seed_path, H, tmpdir)
        if cand is None:
            return None
        document.check_candidate(cand, seed)
        refund_block = document.info_values(info)[0]
        parts, not_started, undefined = document.rows_at_h(seed, refund_block, self.cfg.chosen)
        terms_path = os.path.join(tmpdir, f"s3-terms-b{H}.json")
        terms_nulls = terms.fill(parts, terms_path)  # the step's emission terms
        root_only = terms.root_only(terms_path, parts)  # meta.root_only, read after fill
        failed = terms.failed_keys(terms_nulls)
        if failed != self.terms_failed:
            if failed:
                log.warning("block %d: the step's emission terms give no value for %s: %s. The blocks are written "
                            "without these keys; this line comes again only when the failing keys change.",
                            H, ", ".join(failed), terms_nulls[failed[0]])
            else:
                log.info("block %d: the step's emission terms are whole again", H)
            self.terms_failed = failed
        top_keys = document.top_at_h(seed, parts, info)
        netuids = sorted(parts)
        nxt, top = document.counter_values(cand["kv"], netuids, "candidate")
        meter_now = None
        if prev is not None:
            meter_now = document.meter(prev["next"], prev["top"], prev["block"], seed, prev["drained"])
            if prev["change"]:
                meter_now["note"] = document.CHANGE_METER_NOTE.format(block=prev["block"])
            self.meter_total["blocks"] += 1
            self.meter_total["subnet_blocks"] += meter_now["subnets"]
            self.meter_total["equal"] += meter_now["equal"]
        self._check_saved_sim(H)
        self._poll_sims(flags)  # W1: a run that ended since iterate's poll lets the next one start now
        text = document.undefined_text(undefined)
        if text != self.last_undefined:
            if text:
                log.warning("undefined ratios (written as 0.0): %s", text)
            self.last_undefined = text

        def write(write_file):
            """Render the block with the newest forecast there is; write_file puts it in place. Returns (meta, path)."""
            groups, carried = document.sim_groups(self.sims.current, netuids, self.cfg.horizons, H)
            rows = {n: document.assemble_row(parts[n], nxt[n], groups.get(n)) for n in netuids}
            meta = document.build_meta(
                info=info, counters=counters, wall_seconds=self.clock() - t0, version=VERSION,
                horizons=self.cfg.horizons, sim=self.sims.current, carried=carried, has_rows=True,
                not_started_list=not_started, step_s=step_s, binary_sha12=self.bin_sha12, seed_sha12=seed_sha12,
                drained=drained, meter_now=meter_now, meter_total=self.meter_total,
                observed_nulls={**document.observed_null_reasons(parts, undefined), **terms_nulls},
                top_nulls=document.top_null_reasons(top_keys),
                choices=self.cfg.chosen, spec_mismatch=self._mismatch_meta(), lending_active=self.lending is not None,
                yield_null=any(r["yield_4wpct"] is None for r in rows.values()), root_only=root_only, version_change=change)
            t_render = self.clock()
            doc = document.build_doc(self.wall(), H, rows, top, meta, top_keys)
            data = document.file_bytes(doc)
            t_write = self.clock()
            path = write_file(self.cfg.out_dir, H, data)
            v2.write(self.cfg.out_dir, doc, log)  # dtaostats-v2.json from the same doc; never raises (v2.py)
            document.write_csv(self.cfg.out_dir, document.csv_bytes(doc, self.cfg.horizons))
            log.debug("block %d written: %d bytes, render %.3f s, files %.3f s", H, len(data), t_write - t_render,
                      self.clock() - t_write)
            return meta, path

        sim_seed = self._sim_seed(seed, tmpdir, H) if self._sim_will_start(H) else None
        if sim_seed is not None and self._own_forecast(sim_seed, H, t0, flags, lambda: write(document.write_latest)):
            sim_seed = None  # the run from this block has ended, or its time is up and it goes on beside the blocks
        self._poll_sims(flags)  # W1: this file carries the newest result
        meta, path = write(document.write_block)
        document.prune(self.cfg.out_dir, self.cfg.retention_blocks)
        self.prev = {"block": H, "hash": info["hash"], "next": nxt, "top": top, "drained": drained,
                     "change": change is not None}
        if sim_seed is not None and self.sims.start(sim_seed, H, node_spec=self._node_spec()):
            flags.append("sim_started")
        total = self.clock() - t0
        if not self.first_written:
            self.first_written = True
            log.info("first file written %.3f s after start (block %d)", self.clock() - self.t_start, H)
        self.blocks_written += 1
        if self.cfg.max_blocks and self.blocks_written >= self.cfg.max_blocks:
            self.stopping.set()
        log.info("block=%d rows=%d calls=%d MB=%.3f s=%.3f read_s=%.3f compute_s=%.3f sim_age=%s meter=%s flags=%s",
                 H, len(netuids), counters.calls, (counters.bytes_up + counters.bytes_down) / 1e6, total, read_s,
                 total - read_s, "-" if meta["sim_age_blocks"] is None else meta["sim_age_blocks"],
                 "-" if meter_now is None else f"{meter_now['equal']}/{meter_now['subnets']}",
                 ",".join(flags) or "-")
        return path

    def _step(self, seed_path, H, tmpdir):
        """Run "BIN step" on the seed: (candidate, drained netuids or None, seconds); Nones on failure."""
        label = f"b{H}"
        shutil.copyfile(seeder.DECLS, os.path.join(tmpdir, "decls.txt"))
        counters_decls = os.path.join(tmpdir, "decls-counters.txt")
        shutil.copyfile(seeder.COUNTER_DECLS, counters_decls)
        argv = [*self.nonet, self.cfg.bin, "step", seed_path, label, tmpdir, counters_decls]
        t = self.clock()
        try:
            p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, cwd=tmpdir,
                               env=node_spec_env({**os.environ, "TMPDIR": self.tmp}, self._node_spec()),
                               timeout=STEP_TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as e:
            log.warning("the step of block %d did not finish: %s; the block is skipped", H, e)
            return None, None, None
        step_s = self.clock() - t
        log.debug("step of block %d: exit %d in %.3f s", H, p.returncode, step_s)
        cand_path = os.path.join(tmpdir, f"candidate-{label}.json")
        if p.returncode != 0 or not os.path.exists(cand_path):
            tail = " | ".join((p.stdout + p.stderr).decode("utf-8", "replace").strip().splitlines()[-3:])[-300:]
            log.warning("the step of block %d failed: exit %d; output ends: %s; the block is skipped",
                        H, p.returncode, tail)
            return None, None, None
        try:
            cand, _ = verify.load_strict(cand_path, "candidate")
        except verify.BadInput as e:
            log.warning("the step of block %d wrote a bad candidate: %s; the block is skipped", H, e)
            return None, None, None
        drained = None
        try:
            with open(os.path.join(tmpdir, f"s3-report-{label}.json")) as f:
                d = json.load(f).get("drained")
            if isinstance(d, list) and all(isinstance(n, int) for n in d):
                drained = sorted(d)
        except (OSError, ValueError, AttributeError):
            pass
        return cand, drained, step_s

    def _own_forecast(self, sim_seed, H, t0, flags, write_latest):
        """Run the forecast from block H and wait for it, so that the file of block H carries it; False,
        and nothing started, when the file is not to wait: for a SIM_CMD of your own, for the exact engine
        (minutes to its first horizon), for a block of a catch-up, and when a forecast as long as the last one
        would not end within WAIT_SECONDS. The latest files get the chain's numbers before the wait, with the
        last forecast. With forecasts a little longer than a block the loop falls behind, and a block that does
        not wait makes it up. After WAIT_SECONDS the run goes on beside the blocks. Only the first file of a cold
        start waits as long as the run takes. A run that fails, or a stop request, ends the wait:
        the file carries the last forecast, or none (sim in meta.model_pending)."""
        last = self.sims.current
        if not self.cfg.forecast or self.cfg.forecast_step == "1" or last is not None and (
                "catch_up" in flags or not last["complete"] or self.clock() - t0 + last["sim_s"] >= WAIT_SECONDS):
            return False
        if not self.sims.start(sim_seed, H, node_spec=self._node_spec()):
            return True
        t = self.clock()
        if last is None:
            log.info("block %d: computing the forecast before the file (FORECAST_STEP=%s)", H, self.cfg.forecast_step)
        else:
            write_latest()
        outcome = None
        while self.sims.running and not self.stopping.is_set() and (last is None or self.clock() - t0 < WAIT_SECONDS):
            outcome = self.sims.poll()
            if outcome in ("finished", "failed"):
                break
            self.stopping.wait(0.05)
        if last is None:
            log.info("block %d: the forecast %s in %.1f s", H, outcome or "was not waited for", self.clock() - t)
        elif self.sims.running:
            flags.append("sim_started")
        return True

    def _poll_sims(self, flags):
        """W1: poll the running simulation during a block, as iterate does once before it. A run that
        ended while the block was read or replayed is then carried by this block's file, and the next
        run may start from this block instead of the next one (so the forecast age stays at 1 block
        when a run takes about one block). The flag sim_finished or sim_updated goes into this block's
        flags, once."""
        ended = self.sims.poll() if self.sims else None
        if ended in ("finished", "updated") and f"sim_{ended}" not in flags:
            flags.append(f"sim_{ended}")

    def _sim_will_start(self, H):
        """True when this block would start a simulation (and so read its gamma add-on): one is on, none is
        running, no wait after a failed run is on, and the block is not one of the last missed ones (NEAR_HEAD)."""
        return self.sims is not None and self.sims.ready and not 0 < self.head - H <= NEAR_HEAD

    def _sim_seed(self, seed, tmpdir, H):
        """The simulation copy of the seed, merged with its gamma add-on (one post at the seed block
        hash, counted in this block meta). A failed read logs one WARN and the copy goes without it.
        None when the add-on post would pass the run cap (MAX_CALLS) or is refused: then no simulation
        starts from this block, the block file is still written, and the cap or the refusal takes
        effect after it (a refusal is raised once the file is written)."""
        sim_seed = seed
        try:
            keys = gamma.derive_keys(seed)
            if keys:
                sim_seed = gamma.merged(seed, gamma.read(self.rpc, seed, keys))
            log.debug("gamma add-on of block %d: %d keys", H, len(keys))
        except seeder.RunCap as e:
            log.warning("no simulation starts from block %d: its gamma add-on read would pass the run cap (%s)", H, e)
            return None
        except seeder.NodeRefused as e:
            self.deferred_refusal = e
            return None
        except (gamma.BadAddon, seeder.NodeError) as e:
            log.warning("the gamma add-on of block %d was not read (%s): the simulation starts without it", H, e)
        path = os.path.join(tmpdir, "sim-seed.json")
        with open(path, "wb") as f:
            f.write(seeder.seed_bytes(sim_seed))
        return path

    def _check_saved_sim(self, H):
        """At the first block: carry a saved simulation result only if it was made the way this run
        makes one (the forecast at the same FORECAST_STEP and ROOT_SELL_RULE by the same engine, or a
        SIM_CMD run when SIM_CMD is not the forecast), so a verify run (FORECAST_STEP=1) never publishes
        a saved fast result, a file never names one rule while the start line names another, and after
        an update of this program no file mixes a forecast made by the old rules into the new columns;
        and only if it is within SAVED_SIM_MAX_AGE. A saved forecast that names no rule (one from before
        commit 29: the rule it sold by is not known) is not carried."""
        if self.saved_sim_checked:
            return
        self.saved_sim_checked = True
        sim = self.sims.current
        if sim is None:
            return
        fc = sim.get("forecast")
        other = "a SIM_CMD that is not the forecast"
        made = (f"FORECAST_STEP={fc.get('step_plan') or fc['step_k']}, "
                f"ROOT_SELL_RULE={fc.get('root_sell_rule') or '(none named)'}, "
                f"engine {sim.get('engine') or '(none named)'}" if fc is not None else other)
        runs = (f"FORECAST_STEP={self.cfg.forecast_step}, ROOT_SELL_RULE={self.cfg.root_sell_rule}, "
                f"engine {self.bin_sha12}"
                if self.cfg.forecast else other)
        if made != runs:
            log.info("the saved simulation from block %d was made with %s and this run uses %s: not carried",
                     sim["sim_block"], made, runs)
            self.sims.current = None
            return
        age = H - sim["sim_block"]
        if 0 <= age <= SAVED_SIM_MAX_AGE:
            log.info("carrying the saved simulation from block %d (%d blocks old)", sim["sim_block"], age)
        else:
            log.info("the saved simulation from block %d is %d blocks old (limit %d): not carried",
                     sim["sim_block"], age, SAVED_SIM_MAX_AGE)
            self.sims.current = None

    def _check_spec(self, info, flags):
        """The node's runtime spec at this block against this build's. Another one: one ERROR SPEC_MISMATCH
        line per new node spec (not a stop: the files keep coming), the flag spec_mismatch on every such
        block, and the step and the simulation told to accept it (NATIVE_NODE_SPEC). A runtime API that
        spec does not answer: one WARN line with it. The compiled spec again: one INFO line."""
        H, theirs = info["block"], info["spec_version"]
        before, self.spec_read = self.spec_read, H
        if theirs == self.spec:
            if self.mismatch is not None:
                log.info("the node runs runtime spec %d again, this build's, at block %d (it ran spec %d from "
                         "block %d)", theirs, H, self.mismatch["spec"], self.mismatch["since"])
                self.mismatch = None
            return
        if self.mismatch is None or self.mismatch["spec"] != theirs:
            self.mismatch = {"spec": theirs, "since": H, "seen": before == H - 1}
            log.error("SPEC_MISMATCH: node spec %d, build spec %d (%s block %d); output continues with the spec %d "
                      "rules; fix: %s", theirs, self.spec, "since" if self.mismatch["seen"] else "first seen at", H,
                      self.spec, spec_fix(theirs, self.spec))
            api = info.get("api_errors")
            if api:
                log.warning("block %d: the node's runtime spec %d answers the runtime APIs the loop reads with: %s",
                            H, theirs, "; ".join(f"{k}: {v}" for k, v in sorted(api.items())))
        flags.append("spec_mismatch")

    def _check_lending(self, info, flags):
        """The Lending pallet's three switches and TotalPositions at this block (seeder.lending_state; a key
        the node does not hold is off). Any on: one WARN LENDING_ACTIVE line when what is on changes (as
        for SPEC_MISMATCH, not one per block), the flag lending_active and meta.lending_active true on every
        such block. All off again: one INFO line."""
        active, why = seeder.lending_state(info.get("lending_raw"))
        if not active:
            if self.lending is not None:
                log.info("block %d: the Lending switches and TotalPositions are off again (on before: %s)",
                         info["block"], self.lending)
                self.lending = None
            return
        if why != self.lending:
            log.warning("LENDING_ACTIVE: %s: the forecast opens and closes no position (shorts, longs), the open "
                        "longs pay their interest in it", why)
            self.lending = why
        flags.append("lending_active")

    def _node_spec(self):
        """The node's spec while it is not this build's (for NATIVE_NODE_SPEC), else None."""
        return None if self.mismatch is None else self.mismatch["spec"]

    def _mismatch_meta(self):
        """meta.native_spec_mismatch: None while the node runs this build's spec."""
        if self.mismatch is None:
            return None
        return {"node_spec": self.mismatch["spec"], "build_spec": self.spec, "since_block": self.mismatch["since"],
                "change_seen": self.mismatch["seen"], "fix": spec_fix(self.mismatch["spec"], self.spec)}


def node_spec_env(env, node_spec):
    """The environment of a step or a simulation: NATIVE_NODE_SPEC is the node's spec when it is not this
    build's, and is never passed on from the loop's own environment otherwise."""
    env = {k: v for k, v in env.items() if k != "NATIVE_NODE_SPEC"}
    if node_spec is not None:
        env["NATIVE_NODE_SPEC"] = str(node_spec)
    return env

def settings(argv=None, env=None):
    """The settings: the environment, then the command line options over it. Raises ConfigError."""
    import argparse
    ap = argparse.ArgumentParser(description="Follow the finalized head of a node; write one JSON file per block.")
    ap.add_argument("--block", type=int, metavar="N",
                    help="read this one finalized block, write its files into OUT_DIR/block-N and end")
    ap.add_argument("--max-blocks", type=int, help="exit cleanly after this many block files (MAX_BLOCKS)")
    ap.add_argument("--max-calls", type=int, help="cap on the HTTP posts of the whole run (MAX_CALLS)")
    ap.add_argument("--no-sim", action="store_true", help="run no simulation and no read for it")
    for name, (allowed, default) in config.CHOICES.items():  # checked by config.load, as the environment is
        ap.add_argument("--" + name.lower().replace("_", "-"), dest=name, metavar="VALUE",
                        help=f"the modelling choice {name}: {' or '.join(allowed)} (default {default})")
    args = ap.parse_args(argv)
    env = dict(os.environ if env is None else env)
    if args.max_blocks is not None:
        env["MAX_BLOCKS"] = str(args.max_blocks)
    if args.max_calls is not None:
        env["MAX_CALLS"] = str(args.max_calls)
    if args.no_sim:
        env["SIM_CMD"] = "off"
    for name, (allowed, _) in config.CHOICES.items():
        value = getattr(args, name)
        if value is not None and not value.strip():  # a blank flag is refused, not taken as unset
            raise config.ConfigError(f"{name} must be one of {', '.join(allowed)}, not {value!r}")
        if value is not None:
            env[name] = value
    cfg = config.load(env)
    if args.block is None:
        return cfg
    if args.block < 1:
        raise config.ConfigError(f"--block takes a block number above 0, not {args.block}")
    return dataclasses.replace(cfg, block=args.block, out_dir=os.path.join(cfg.out_dir, f"block-{args.block}"))


def main(argv=None, env=None):
    try:
        cfg = settings(argv, env)
    except config.ConfigError as e:
        print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + f" ERROR STOP BAD_SETTING: {e}", flush=True)
        return EXIT_SETUP
    setup_logging(cfg.log_level)
    loop = Loop(cfg)
    signal.signal(signal.SIGTERM, loop.request_stop)
    signal.signal(signal.SIGINT, loop.request_stop)
    return loop.run_block() if cfg.block else loop.run()


if __name__ == "__main__":
    sys.exit(main())
