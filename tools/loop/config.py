"""Settings of the block loop, all in this one file.

Every setting and every modelling choice has a default below and can be changed by an environment
variable of the same name. An empty value, or one of spaces only, counts as unset: the default
applies. (docker compose passes a name set to nothing in the shell or in an .env file, NAME=, as an
empty value.)

  NODE_URL             the node to follow. Default: the node's RPC port 9944 on the Docker host, by
                       the name host.docker.internal (docker-compose.yml maps it with extra_hosts).
                       Forms: host:port (0:9944, 127.0.0.1:9944, node:9944), read as http; or a
                       full http, https, ws or wss address. A node answers JSON-RPC over HTTP and
                       websockets on the same port, so ws is read as http and wss as https on
                       that port. The host 0 or 0.0.0.0 (a listen address) means this machine,
                       127.0.0.1: in the container that is the container itself, not the Docker
                       host (the host is host.docker.internal there, as in the default).
  REQUEST_SPACING      seconds between two HTTP posts to the node. Default 0. A known public
                       endpoint (any host under PUBLIC_DOMAIN) gets at least
                       PUBLIC_SPACING_FLOOR seconds whatever this says; a lower value is raised and
                       one WARN line says so. Loopback, private addresses and local names such as
                       host.docker.internal or a compose service name use the value as given.
  RETENTION_BLOCKS     how many block-numbered files to keep. Default 7200 (one day of blocks).
  HORIZONS             the simulation horizons in blocks, strictly increasing. Default
                       7200,50400,201600 (1, 7 and 28 days).
  OUT_DIR              where every file the loop writes goes, temp files included. Default /data
                       (the volume of the container).
  BIN                  the native replay binary.
  SIM_CMD              the simulation. Empty (the default) = THE FORECAST: tools/loop/forecast.py runs
                       "<BIN> simulate" once per sell scenario from the same seed (miners_hold =
                       --scenario root, miners_sell = --scenario root-miner) with the fast engine at
                       FORECAST_STEP, and merges the two into one result. "off" = never start a
                       simulation. Any other value = that command prefix, given the arguments a
                       simulate command takes, with --scenario none (one run, no forecast group
                       names; for tests and checks).
  FORECAST_STEP        the forecast's step in blocks: one number, or finer steps near the start. Default
                       60:7200,240:86400,1800 = the fast engine (--engine fast --step ...) with steps of 60
                       blocks for the first day (up to block 7,200 of the forecast), of 240 up to day 12
                       (block 86,400), then of 1,800: on two cores a forecast is ready within the 12
                       seconds of one block. The steps stay short up to day 12 because the chain stops
                       paying root in that time when all miners sell (ROOT_SELL_RULE), and a long step
                       puts that day wrong. One number is one step for the whole run: 60 is closer to the
                       exact engine and takes four times as long, 1800 is the fastest and the coarsest.
                       1 = the exact engine (the runtime's whole block hook every block; both scenarios
                       take about half an hour on 2 cores): the verify mode.
  FORECAST_PARALLEL    how the forecast runs its two scenarios (forecast.py --parallel): auto (the
                       default) = side by side when the container has 2 or more usable cores (the CPUs
                       it may run on, capped by its CPU quota) and for the exact engine, else one after
                       the other; on = always side by side; off = always one after the other. Any other value stops the start.
  ROOT_SELL_RULE       which root alpha the forecast's two scenarios sell (forecast.py --root-sell, then
                       simulate --root-sell): chain-flag (the default) = every dividend the chain pays
                       root. The chain pays root only while its root sell flag is on (the moving prices of
                       the subnets add up to more than 1); with the flag off it recycles that alpha, and
                       nobody can sell it. all = root's alpha at every drain whatever the flag (the
                       chain's recycle of it is undone). Given to the forecast only (never to a SIM_CMD
                       that is not the forecast: --scenario none takes no --root-sell). Any other value
                       stops the start.
                       Not a removed selling choice (REMOVED_SELL names ROOT_SELL and MINER_SELL only).
  SIM_MAX_SECONDS      the wall-clock limit of one simulation run: a run still going after this many
                       seconds is stopped and counts as failed. Default 21600 (6 hours).
  POLL_SECONDS         seconds between two reads of the finalized head. Default 3.
  MAX_CALLS_PER_BLOCK  HTTP posts allowed for one block; reaching it skips that block, with one WARN
                       line that names this setting, its value and "raise it". Default 30: twice the
                       most posts one block took on the main network, rounded up to the next 10:
                       calls=14 on every block of the probe rec2a (6 blocks from 9702712, recording
                       4f7ea1067f74, loop log 4edfe92274c3) and of the recording rec2b (30 blocks from
                       9702809, recording 0beb5fdbb99c, loop log 676b50723cd5). A block of today's
                       chain needs more posts than before: the root-only rule pages the two dividend
                       maps (rec2b: AlphaDividendsPerSubnet 9096 keys, RootAlphaDividendsPerSubnet
                       6334, 1000 keys a page; recpages out 711185f147c7), and the old default 10 ran
                       out in those page rounds before the first storage post, so every block was
                       skipped (seeder.read_seed: _pages, then the storage posts).
  CATCHUP_MAX_BLOCKS   when the new finalized head is at most this many blocks past the last block
                       read, every block in between is read and written, in order, each at its own
                       hash; further behind, the loop jumps to the head with one WARN line naming the
                       missed blocks. Default 100: up to 99 missed blocks, then the head. 0 and 1
                       act the same: a missed block always means a jump (the next block is never a
                       catch-up).
  BATCH_REQUESTS       JSON-RPC requests in one HTTP post at most. Default 32.
  LOG_LEVEL            DEBUG, INFO, WARN or ERROR. Default INFO: one line per block plus warnings.
  MAX_BLOCKS           exit cleanly after writing this many block files. Default 0 = no limit.
  MAX_CALLS            a cap on the HTTP posts of the whole run, every post counted. The loop never
                       sends a post past it: when the next reads would pass it, it stops before
                       sending them. Default 0 = no limit.
  ALPHA_OUT, ALPHA_HELD, ALPHA_BURNED, ROOT_PROP, BURN_PCT, YIELD_BASE
                       six of the Python program's eight modelling choices, with its names and values
                       (CHOICES below) and its defaults, but for BURN_PCT, which counts the subnet's
                       own miner share. The first five pick how the legacy keys alpha_out,
                       alpha_held, alpha_burned, root_prop and burnpct are counted, and every key made
                       from them (legacy.py), five observed keys included: alpha_held_rao, eq_price,
                       low_ratio_pct, liq_ratio_pct and alpha_burned_pct, as in the Python program.
                       No other observed key follows them: the rest are the chain's own numbers
                       (alpha_out_rao, alpha_out_unburned, alpha_burned_counter, root_prop_stored and
                       burn_share among them) or left out. YIELD_BASE changes no key of this file: the
                       Python program uses it for its CSV yield columns. All six are recorded in
                       meta.choices. A value not listed stops the start.
  ROOT_SELL, MINER_SELL
                       removed (REMOVED_SELL): the forecast sells by one rule, root alpha in both
                       scenarios and the miner's alpha in miners_sell, and yield_4wpct is miners_sell's
                       4-week est_yield_pct. Either one set in the environment (not blank) stops the
                       start with one BAD_SETTING line; --root-sell / --miner-sell is an unknown
                       option (argparse's usage error, exit 2).
loop.py also takes --block N (read that one block, write its files into OUT_DIR/block-N and end),
--max-blocks N, --max-calls N, --no-sim (= SIM_CMD off: no simulation and no read for it) and one
option per choice (--alpha-out VALUE ... --yield-base VALUE); a flag wins over the environment.
"""
import dataclasses
import os
import shlex
import sys
import urllib.parse

import forecast

# The forecast (SIM_CMD empty): both sell scenarios of one update, one result (forecast.py).
FORECAST_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "forecast.py")

# The node on the Docker host, as the container reaches it (docker-compose.yml: extra_hosts maps the
# name to the host's gateway): the one deploy default. tests/test_no_node_address.py allows this one
# URL, exactly, once here, once in docker-compose.yml and once in README.md, and no other node address.
DEFAULT_NODE_URL = "ws://host.docker.internal:9944"

# The Docker host's name inside the container (docker-compose.yml: extra_hosts). A NODE_URL on loopback (0,
# 0.0.0.0, localhost, 127.x, ::1) is the container itself there: the loop tries it first, then the same
# scheme and port at this name, until the node first answers (loop.py).
HOST_GATEWAY = "host.docker.internal"


def gateway_url(url):
    """For a node URL on loopback: the same scheme, port and path at HOST_GATEWAY. None for any other host."""
    u = urllib.parse.urlsplit(url)
    host = u.hostname or ""
    if not (host in ("0", "0.0.0.0", "localhost", "::1") or host.startswith("127.")):
        return None
    netloc = HOST_GATEWAY + ("" if u.port is None else f":{u.port}")
    return urllib.parse.urlunsplit((u.scheme, netloc, u.path, u.query, ""))

# Known public endpoints: every host under the main network's public domain (its entrypoint, its
# archive host and any other), matched by suffix, so that this repository names no node host. This
# only ever slows the loop down; it is never a default. The repository test that bans public node
# names everywhere allows this one line, here, and nothing else.
PUBLIC_DOMAIN = "opentensor.ai"
PUBLIC_SPACING_FLOOR = 2.0

DEFAULTS = {
    "NODE_URL": DEFAULT_NODE_URL,
    "REQUEST_SPACING": "0",
    "RETENTION_BLOCKS": "7200",
    "HORIZONS": "7200,50400,201600",
    "OUT_DIR": "/data",
    "BIN": "/usr/local/bin/dtaostats-native-s3",
    "SIM_CMD": "",
    "FORECAST_STEP": "60:7200,240:86400,1800",
    "FORECAST_PARALLEL": "auto",
    "ROOT_SELL_RULE": "chain-flag",
    "SIM_MAX_SECONDS": "21600",
    "POLL_SECONDS": "3",
    "MAX_CALLS_PER_BLOCK": "30",  # twice rec2a's and rec2b's calls=14, rounded up to the next 10 (docstring)
    "CATCHUP_MAX_BLOCKS": "100",
    "BATCH_REQUESTS": "32",
    "LOG_LEVEL": "INFO",
    "MAX_BLOCKS": "0",
    "MAX_CALLS": "0",
}
LOG_LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")
# FORECAST_PARALLEL values: forecast.py --parallel takes the same three (its PARALLEL).
FORECAST_PARALLEL = ("auto", "on", "off")
# ROOT_SELL_RULE values: forecast.py --root-sell and simulate --root-sell take the same two (forecast.ROOT_SELL).
ROOT_SELL_RULE = ("all", "chain-flag")
# The modelling choices, as the Python program defines them (its dtaostats/choices.py OPTIONS), less its two
# selling choices (REMOVED_SELL): setting -> (allowed values, default), in its order. "site" is the site's
# definition as that program took it over; the other value is the chain's own number. Two default to the
# chain's, as the site itself counts them today: ALPHA_OUT (the old patch counts the chain's own correction
# twice) and BURN_PCT (the old one gives every subnet the same miner share).
CHOICES = {
    "ALPHA_OUT": (("chain", "site"), "chain"),
    "ALPHA_HELD": (("site", "unburned"), "site"),
    "ALPHA_BURNED": (("site", "counter"), "site"),
    "ROOT_PROP": (("site", "stored"), "site"),
    "BURN_PCT": (("slot", "site"), "slot"),
    "YIELD_BASE": (("site", "stake"), "site"),
}
DEFAULT_CHOICES = tuple((name, default) for name, (_, default) in CHOICES.items())
# The Python program's two selling choices, removed: the forecast sells by one rule. Either one set stops the start.
REMOVED_SELL = ("ROOT_SELL", "MINER_SELL")


def removed_sell(name):
    """The one BAD_SETTING text for a removed selling choice that is set."""
    return (f"{name} was removed: the forecast sells by one rule (root alpha in both scenarios, the miner's alpha "
            f"in miners_sell; yield_4wpct is miners_sell's 4-week est_yield_pct); unset {name}")


class ConfigError(ValueError):
    """A setting that cannot be used; the loop stops at start and names it."""


@dataclasses.dataclass(frozen=True)
class Config:
    node_url: str
    request_spacing: float  # the spacing in force, after the public-host floor
    retention_blocks: int
    horizons: tuple
    out_dir: str
    bin: str
    sim_cmd: tuple  # the command prefix; empty tuple = no simulation
    poll_seconds: float
    max_calls_per_block: int
    batch_requests: int
    log_level: str
    max_blocks: int = 0
    max_calls: int = 0
    catchup_max_blocks: int = 100
    sim_max_seconds: int = 21600
    forecast_step: str = "60:7200,240:86400,1800"  # FORECAST_STEP: the forecast's step ("1" = the exact engine)
    forecast_parallel: str = "auto"  # FORECAST_PARALLEL: auto, on or off (forecast.py --parallel)
    root_sell_rule: str = "chain-flag"  # ROOT_SELL_RULE: chain-flag or all (forecast.py --root-sell)
    forecast: bool = False  # True when SIM_CMD is empty: the simulation is the two-scenario forecast
    warnings: tuple = ()  # WARN lines the loop prints once at start
    choices: tuple = DEFAULT_CHOICES  # ((setting, value), ...) in CHOICES order
    block: int = 0  # loop.py --block N: that one block, then the end; 0 = follow the head (no setting sets it)

    @property
    def chosen(self):
        """The modelling choices as {setting: value}, in CHOICES order."""
        return dict(self.choices)


def url_host(url):
    """The host name of a URL, lower case, without a trailing dot; '' when there is none."""
    host = urllib.parse.urlsplit(url).hostname or ""
    return host.rstrip(".").lower()


def redact(url):
    """The node URL as logged: scheme, host, port and path; no user, password, query or fragment."""
    u = urllib.parse.urlsplit(url)
    host = u.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    try:
        port = u.port
    except ValueError:  # not a number: shown as given
        port = u.netloc.rpartition("@")[2].rpartition("]")[2].rpartition(":")[2]
    if port:
        host += f":{port}"
    return urllib.parse.urlunsplit((u.scheme, host, u.path, "", ""))


# NODE_URL forms (node_url below): the scheme a websocket address stands for on the same port, and
# the listen-all hosts that mean this machine.
WS_SCHEMES = {"ws": "http", "wss": "https"}
ANY_HOSTS = ("0", "0.0.0.0")
LOOPBACK = "127.0.0.1"


def node_url(raw):
    """The URL the loop posts to, from a NODE_URL in any accepted form (see the top of this file);
    raises ConfigError naming the forms."""
    text = raw.strip()
    forms = "give host:port (for example 0:9944 or 127.0.0.1:9944) or an http, https, ws or wss address"
    if not text or any(c.isspace() for c in text):
        raise ConfigError(f"NODE_URL={text!r} is not a node address: {forms}")
    bare = "://" not in text
    if bare:
        # host:port with no scheme: http. urlsplit would take "node:9944" as scheme "node".
        netloc, slash, path = text.partition("/")
        text = urllib.parse.urlunsplit(("http", netloc, slash + path, "", ""))
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError as e:  # not shown: a URL that does not parse cannot be redacted
        raise ConfigError(f"NODE_URL does not parse as a URL ({e}): {forms}") from None
    scheme = parts.scheme.lower()
    scheme = WS_SCHEMES.get(scheme, scheme)
    try:
        port = parts.port
    except ValueError:
        raise ConfigError(f"NODE_URL={redact(text)!r} has a port that is not a number from 0 to 65535: {forms}")
    if bare and port is None:
        raise ConfigError(f"NODE_URL={redact(text).split('//', 1)[1]!r} has no scheme and no port: {forms}")
    if scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError(f"NODE_URL={redact(text)!r} is not a node address: {forms}")
    host = LOOPBACK if parts.hostname in ANY_HOSTS else parts.hostname
    if ":" in host:
        host = f"[{host}]"
    user = parts.netloc.rpartition("@")[0]
    netloc = (user + "@" if user else "") + host + ("" if port is None else f":{port}")
    return urllib.parse.urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))


def is_public_host(host):
    """True for PUBLIC_DOMAIN and any host under it (host as url_host gives it: lower case, no
    trailing dot); a look-alike such as x<domain> or <domain>.example is not."""
    return host == PUBLIC_DOMAIN or host.endswith("." + PUBLIC_DOMAIN)


def spacing_for(url, requested):
    """(spacing in force, warning or None): the floor for a public host, else the value given."""
    host = url_host(url)
    if is_public_host(host) and requested < PUBLIC_SPACING_FLOOR:
        return PUBLIC_SPACING_FLOOR, (
            f"REQUEST_SPACING {requested:g} s is below the {PUBLIC_SPACING_FLOOR:g} s floor of the public "
            f"endpoint {host}; using {PUBLIC_SPACING_FLOOR:g} s")
    return requested, None


def _get(env, name):
    """The value given for a setting or a choice, or its default (DEFAULTS, CHOICES) when the name is
    missing, empty or only spaces."""
    raw = env.get(name)
    if raw is not None and raw.strip():
        return raw
    return DEFAULTS[name] if name in DEFAULTS else CHOICES[name][1]


def _number(env, name, kind, low, low_inclusive=True):
    raw = _get(env, name)
    try:
        value = kind(raw)
    except ValueError:
        raise ConfigError(f"{name}={raw!r} is not a{'n integer' if kind is int else ' number'}")
    if value != value or value in (float("inf"), float("-inf")):
        raise ConfigError(f"{name}={raw!r} is not a finite number")
    if value < low or (value == low and not low_inclusive):
        raise ConfigError(f"{name}={raw!r} must be {'at least' if low_inclusive else 'more than'} {low}")
    return value


def load(env):
    """The settings from a mapping such as os.environ; a missing or empty name takes its default."""
    url = node_url(_get(env, "NODE_URL"))
    spacing, warning = spacing_for(url, _number(env, "REQUEST_SPACING", float, 0.0))

    raw = _get(env, "HORIZONS")
    try:
        horizons = tuple(int(x) for x in raw.split(","))
    except ValueError:
        raise ConfigError(f"HORIZONS={raw!r} is not a comma-separated list of integers")
    if not horizons or horizons[0] < 1 or any(b <= a for a, b in zip(horizons, horizons[1:])):
        raise ConfigError(f"HORIZONS={raw!r} must be positive and strictly increasing")

    out_dir = _get(env, "OUT_DIR")
    binary = _get(env, "BIN")
    raw = _get(env, "FORECAST_STEP")
    try:
        step, _ = forecast.step_plan(raw.strip())
    except ValueError as x:
        raise ConfigError(f"FORECAST_STEP={raw!r} {x}")
    raw = _get(env, "FORECAST_PARALLEL")  # checked whatever SIM_CMD is: a bad value always stops the start
    parallel = raw.strip()  # as SIM_CMD below: a trailing CR or space from an .env file is not part of the value
    if parallel not in FORECAST_PARALLEL:
        raise ConfigError(f"FORECAST_PARALLEL must be one of {', '.join(FORECAST_PARALLEL)}, not {raw!r}")
    raw = _get(env, "ROOT_SELL_RULE")  # the same: checked whatever SIM_CMD is, stripped, shown as given
    root_sell = raw.strip()
    if root_sell not in ROOT_SELL_RULE:
        raise ConfigError(f"ROOT_SELL_RULE must be one of {', '.join(ROOT_SELL_RULE)}, not {raw!r}")
    raw = _get(env, "SIM_CMD").strip()
    is_forecast = raw == ""
    if raw == "off":
        sim_cmd = ()
    elif is_forecast:
        sim_cmd = (sys.executable or "python3", "-I", FORECAST_PY, "--parallel", parallel, "--root-sell", root_sell,
                   binary, step)
    else:
        try:
            sim_cmd = tuple(shlex.split(raw))
        except ValueError as e:
            raise ConfigError(f"SIM_CMD cannot be split into words: {e}")

    level = _get(env, "LOG_LEVEL").upper()
    level = "WARN" if level == "WARNING" else level
    if level not in LOG_LEVELS:
        raise ConfigError(f"LOG_LEVEL={level!r} is not one of {', '.join(LOG_LEVELS)}")

    chosen = []
    for name, (allowed, _) in CHOICES.items():  # the Python program's check and words: the first bad one
        value = _get(env, name)  # a blank choice is unset, as for the settings above
        if value not in allowed:
            raise ConfigError(f"{name} must be one of {', '.join(allowed)}, not {value!r}")
        chosen.append((name, value))
    for name in REMOVED_SELL:  # a leftover selling choice: blank is unset, any other value stops the start
        raw = env.get(name)
        if raw is not None and raw.strip():
            raise ConfigError(removed_sell(name))

    return Config(
        node_url=url,
        request_spacing=spacing,
        retention_blocks=_number(env, "RETENTION_BLOCKS", int, 1),
        horizons=horizons,
        out_dir=out_dir,
        bin=binary,
        sim_cmd=sim_cmd,
        poll_seconds=_number(env, "POLL_SECONDS", float, 0.0, low_inclusive=False),
        max_calls_per_block=_number(env, "MAX_CALLS_PER_BLOCK", int, 1),
        batch_requests=_number(env, "BATCH_REQUESTS", int, 1),
        log_level=level,
        max_blocks=_number(env, "MAX_BLOCKS", int, 0),
        max_calls=_number(env, "MAX_CALLS", int, 0),
        catchup_max_blocks=_number(env, "CATCHUP_MAX_BLOCKS", int, 0),
        sim_max_seconds=_number(env, "SIM_MAX_SECONDS", int, 1),
        forecast_step=step,
        forecast_parallel=parallel,
        root_sell_rule=root_sell,
        forecast=is_forecast,
        warnings=(warning,) if warning else (),
        choices=tuple(chosen),
    )
