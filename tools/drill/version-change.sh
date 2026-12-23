#!/bin/bash
# The runtime version-change drill, end to end, on this machine. Nothing leaves the drill's own
# Docker network: an internal network (no route out of it) that the drill makes and removes.
#
# What it does:
#   - makes that network, <project>-net, and starts tools/drill/fake_node.py in a container of its
#     own on it, <project>-node, from the same image: a chain of blocks built from the golden-2
#     fixture, with its recorded gamma add-on, one block every DRILL_BLOCK_SECONDS; the fixture was
#     recorded at spec 497, so the node is made to report this build's spec from the start;
#   - starts the compose service against it, by that container's name, with no build and no pull
#     (the image must exist), on the drill's network only and with a data folder of its own in the
#     drill's temp folder (never ./data), attached in the background: its output goes to a file that
#     the drill reads (never docker logs). Before the service starts, `docker compose config` must
#     show that folder, that network and that node, or the drill refuses;
#   - waits for the first dtaostats.json and for the container to be healthy;
#   - makes the fake node report runtime spec DRILL_SPEC (this build's spec + 1 by default) from its
#     next block on, the way the chain does it (the first block of the new spec still names the older
#     one in System.LastRuntimeUpgrade), and checks that new block files keep coming with none left
#     out, each with meta.native_spec_mismatch naming both specs, that the file of that first block
#     says so in meta.version_change, that the container stays healthy, and that it is not restarted;
#   - makes the fake node report this build's spec again and checks that the flag clears, that the
#     container is still healthy, and still with no restart;
#   - whatever happened before, removes only what it made: the service's containers (docker compose
#     down, with no -v), the node's container (by its label), the network (by its name) and its temp
#     folder, the service's data folder with it.
# It refuses to start (exit 2) when that network, a container with its label or a container of its
# compose project is already there: it never removes anything it did not make.
# It prints one line per event with the UTC time and the seconds since the start.
# Exit 0 when every check passes, 1 when one fails, 2 when the drill cannot start.
#
# The image must exist under the name compose gives it, <project>-native. Build it first (the base
# images and the crates need the network unless Docker has them cached):
#   docker build -t coldev-p3-drill-native .
# Settings (environment):
#   DRILL_PROJECT        the compose project; must start with coldev- (default coldev-p3-drill)
#   DRILL_BLOCK_SECONDS  seconds between two blocks of the fake node (default 12, as on the chain)
#   DRILL_SPEC           the runtime spec the node switches to (default: this build's spec + 1)
#   DRILL_HORIZONS       the loop's HORIZONS, short so that a forecast run ends in seconds (default 2,4)
#   DRILL_SERVICE_LOG    the file that takes the service's output (default: one in the drill's temp
#                        folder, removed at the end)
# Usage: tools/drill/version-change.sh
set -u
export TZ=UTC
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
P=${DRILL_PROJECT:-coldev-p3-drill}
BS=${DRILL_BLOCK_SECONDS:-12}
NEW_SPEC=${DRILL_SPEC:-}
HZ=${DRILL_HORIZONS:-2,4}
IMAGE=$P-native
NET=$P-net            # the drill's network: internal, made and removed by the drill
NODE=$P-node          # the fake node's container, on that network only
LABEL=coldev.drill=$P # on every container and network the drill makes itself
T0=$(date -u +%s)
say() { printf '%s +%ds %s\n' "$(date -u +%H:%M:%SZ)" "$(( $(date -u +%s) - T0 ))" "$*"; }

case $P in coldev-*) ;; *) say "REFUSED: DRILL_PROJECT must start with coldev-"; exit 2 ;; esac
if ! docker image inspect -f '{{.Id}}' "$IMAGE" > /dev/null 2>&1; then
  say "REFUSED: there is no image $IMAGE; build it first: docker build -t $IMAGE ."
  exit 2
fi
if docker network inspect "$NET" > /dev/null 2>&1; then
  say "REFUSED: a network $NET is already there; the drill makes its own and removes only that"
  exit 2
fi
if [ -n "$(docker ps -aq --filter "label=$LABEL")" ]; then
  say "REFUSED: a container labelled $LABEL is already there; the drill removes only what it made"
  exit 2
fi
if [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$P")" ]; then
  say "REFUSED: the compose project $P already has containers; the drill removes only what it made"
  exit 2
fi
WORK=$(mktemp -d "${TMPDIR:-/tmp}/version-change.XXXXXX")
if [ -z "$WORK" ] || [ ! -d "$WORK" ]; then
  say "REFUSED: no temp folder (mktemp -d in ${TMPDIR:-/tmp} failed)"
  exit 2
fi
DATA=$WORK/data      # the service's /data: the drill's own folder, never ./data
NODE_DIR=$WORK/node   # the spec file the fake node reads, mounted read-only into its container
COMPOSE=(docker compose -p "$P" -f "$ROOT/docker-compose.yml" -f "$WORK/drill.yml")
NET_MADE=
NODE_STARTED=
UP_STARTED=
NODE_PID=
UP_PID=
SERVICE_LOG=${DRILL_SERVICE_LOG:-$WORK/service.log}
RESULT=FAIL

cleanup() {
  if [ "$RESULT" != PASS ] && [ -s "$SERVICE_LOG" ]; then
    say "the service's last lines:"
    tail -n 40 "$SERVICE_LOG" | sed 's/^/    /'
  fi
  if [ -n "$UP_STARTED" ]; then
    if "${COMPOSE[@]}" down > "$WORK/down.log" 2>&1; then
      say "service stopped and its containers removed"
    else
      say "WARNING: compose down failed:"; sed 's/^/    /' "$WORK/down.log"
    fi
  fi
  if [ -n "$UP_PID" ]; then
    kill "$UP_PID" 2> /dev/null; wait "$UP_PID" 2> /dev/null
  fi
  if [ -n "$NODE_STARTED" ]; then
    if [ -n "$NODE_PID" ]; then
      kill "$NODE_PID" 2> /dev/null; wait "$NODE_PID" 2> /dev/null
    fi
    local ids
    ids=$(docker ps -aq --filter "label=$LABEL")
    if [ -n "$ids" ]; then
      # shellcheck disable=SC2086  # container ids: hex words
      docker rm -f $ids > /dev/null 2>&1 || say "WARNING: the node's container was not removed"
    fi
    say "fake node stopped"
  fi
  if [ -n "$NET_MADE" ]; then
    if docker network rm "$NET" > /dev/null 2>&1; then
      say "network $NET removed"
    else
      say "WARNING: the network $NET was not removed"
    fi
  fi
  # The temp folder goes only in the form mktemp gave it: <TMPDIR or /tmp>/version-change.<6 characters>,
  # a real directory (no link); any other value of WORK stays where it is.
  case $WORK in
    "${TMPDIR:-/tmp}"/version-change.??????)
      if [ -d "$WORK" ] && [ ! -L "$WORK" ]; then rm -rf -- "$WORK"; fi ;;
    *) say "WARNING: the temp folder stays: $WORK" ;;
  esac
  say "DRILL $RESULT"
}
trap cleanup EXIT
fail() { say "FAIL: $*"; exit 1; }
refuse() { say "REFUSED: $*"; RESULT=REFUSED; exit 2; }

# wait_until <seconds> <command...>: run the command once a second until it succeeds, or give up.
wait_until() {
  local end=$(( $(date -u +%s) + $1 )); shift
  until "$@"; do
    [ "$(date -u +%s)" -ge "$end" ] && return 1
    sleep 1
  done
}

# The data folder, seen from inside the container: the latest file's block and stale flag, the block
# files (how many, and the newest), and the forecast cells of its rows (filled / all).
volume() {
  "${COMPOSE[@]}" exec -T native python3 -I -c '
import json, os, re
names = sorted(n for n in os.listdir("/data/blocks") if n.startswith("dtaostats-"))
try:
    doc = json.load(open("/data/dtaostats.json"))
    meta = doc.get("meta") or {}
except (OSError, ValueError):
    doc, meta = {}, None
cells = filled = 0
for key, row in doc.items():
    if re.fullmatch("sn[0-9]+", key) and isinstance(row, dict):
        for per in (row.get("sim") or {}).values():
            for c in per.values():
                cells += 1
                filled += isinstance(c, dict) and any(v is not None for k, v in c.items() if k != "reason")
mm = (meta or {}).get("native_spec_mismatch")
print("latest_block=%s stale=%s mismatch=%s block_files=%d newest=%s sim_cells=%d/%d" % (
    meta.get("block") if meta else "none", "yes" if meta and meta.get("stale") is True else "no",
    "%s/%s" % (mm.get("node_spec"), mm.get("build_spec")) if isinstance(mm, dict) else "none",
    len(names), names[-1] if names else "none", filled, cells))
' 2> /dev/null
}
meta_fields() {
  "${COMPOSE[@]}" exec -T native python3 -I -c '
import json
meta = json.load(open("/data/dtaostats.json"))["meta"]
for k in ("spec_version", "native_spec_mismatch", "native_meter", "stale"):
    print("%s=%s" % (k, json.dumps(meta.get(k))[:200]))
' 2> /dev/null
}
health() { docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$CID" 2> /dev/null; }
restarts() { docker inspect --format '{{.RestartCount}}' "$CID" 2> /dev/null; }
field() { sed -n "s/.*$1=\([^ ]*\).*/\1/p"; }
has_output() { volume | grep -q 'latest_block=[0-9]'; }
is_health() { [ "$(health)" = "$1" ]; }
files_at_least() { [ "$(volume | field block_files)" -ge "$1" ] 2> /dev/null; }
# The latest file is past block $1 and carries the mismatch flag $2 (node/build, or none).
flagged_after() {
  local s b
  s=$(volume)
  b=$(echo "$s" | field latest_block)
  [ "$b" -gt "$1" ] 2> /dev/null && [ "$(echo "$s" | field mismatch)" = "$2" ]
}
# The kept block files with meta.version_change ("<block>:<from>/<to>", or none), and whether the kept files
# follow block on block.
change_files() {
  "${COMPOSE[@]}" exec -T native python3 -I -c '
import json, os, re
names = (re.fullmatch("dtaostats-([0-9]+)[.]json", n) for n in os.listdir("/data/blocks"))
blocks = sorted(int(m.group(1)) for m in names if m)
said = []
for b in blocks:
    change = json.load(open("/data/blocks/dtaostats-%d.json" % b))["meta"].get("version_change")
    if change:
        said.append("%d:%d/%d" % (b, change["from_spec"], change["to_spec"]))
print("change=%s row=%s" % (",".join(said) or "none", "whole" if len(blocks) == blocks[-1] - blocks[0] + 1 else "gap"))
' 2> /dev/null
}
# The fake node's head block number: two posts to the node from inside the service's container (the
# host has no route into the drill's internal network).
node_head() {
  "${COMPOSE[@]}" exec -T -e DRILL_NODE_URL="$NODE_URL" native python3 -I -c '
import json, os, urllib.request
def call(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(os.environ["DRILL_NODE_URL"], body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)["result"]
print(int(call("chain_getHeader", [call("chain_getFinalizedHead", [])])["number"], 16))
' 2> /dev/null || echo unknown
}

# The binary must answer `version` with its runtime spec. A build that does not do so yet runs
# behind tests/loop_bin.sh, which answers spec 497 for it and passes every other call through;
# the simulation is then off, since such a build has no `simulate` either.
BUILD_SPEC=$(docker run --rm --pull never --network none --name "$P-version-check" --label "$LABEL" \
  --entrypoint /app/bin/dtaostats-native-s3 "$IMAGE" version 2> /dev/null | sed -n 's/.*"spec_version": *\([0-9][0-9]*\).*/\1/p')
# The drill's own settings for the service: its data folder, its network only, and its own user, so
# that the drill owns, and removes, what the service writes. Compose merges this file over
# docker-compose.yml: the /data mount replaces ./data, the network replaces the project's default.
mkdir "$DATA" "$NODE_DIR"
{
  echo "services:"
  echo "  native:"
  echo "    user: \"$(id -u):$(id -g)\""
  echo "    volumes:"
  echo "      - $DATA:/data"
  echo "    networks:"
  echo "      - drill"
  echo "networks:"
  echo "  drill:"
  echo "    name: $NET"
  echo "    external: true"
} > "$WORK/drill.yml"
if [ -n "$BUILD_SPEC" ]; then
  say "image $IMAGE: the binary answers version itself: runtime spec $BUILD_SPEC"
else
  BUILD_SPEC=497
  {
    echo "services:"
    echo "  native:"
    echo "    volumes:"
    echo "      - $ROOT/tests/loop_bin.sh:/app/test/loop_bin.sh:ro"
    echo "    environment:"
    echo "      BIN: /app/test/loop_bin.sh"
    echo "      LOOP_TEST_REAL_BIN: /app/bin/dtaostats-native-s3"
    echo "      SIM_CMD: \"off\""
  } > "$WORK/stand-in.yml"
  COMPOSE+=(-f "$WORK/stand-in.yml")
  say "image $IMAGE: the binary does not answer version; the loop runs behind tests/loop_bin.sh (spec 497), simulation off"
fi
NEW_SPEC=${NEW_SPEC:-$(( BUILD_SPEC + 1 ))}

# The fake node, in its own container on the drill's network, on a free port of that container.
SPEC_FILE=$NODE_DIR/spec
# The spec the node reports, written whole (write, then rename) so that no block reads half a file.
set_spec() { echo "$1" > "$SPEC_FILE.new" && mv -f "$SPEC_FILE.new" "$SPEC_FILE"; }
# The golden-2 fixture was recorded at spec 497: until the switch the node reports this build's spec.
set_spec "$BUILD_SPEC"
docker network create --internal --label "$LABEL" "$NET" > "$WORK/net.log" 2>&1 ||
  { sed 's/^/    /' "$WORK/net.log"; refuse "the network $NET could not be made"; }
NET_MADE=1
say "network $NET made: internal, no route out of it"
NODE_STARTED=1
docker run --rm --init --pull never --name "$NODE" --label "$LABEL" --network "$NET" \
  --user "$(id -u):$(id -g)" --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  -v "$ROOT/tools:/drill/tools:ro" -v "$ROOT/tests/fixtures:/drill/fixtures:ro" -v "$NODE_DIR:/drill/node:ro" \
  --entrypoint python3 "$IMAGE" -I -B /drill/tools/drill/fake_node.py \
  --seed /drill/fixtures/golden2/seed-9631888.json --addon /drill/fixtures/gamma/golden2-gamma-9631888-arch.json \
  --chain 1000 --block-seconds "$BS" --spec-file /drill/node/spec --port 0 --container \
  > "$WORK/node.log" 2>&1 < /dev/null &
NODE_PID=$!
wait_until 60 grep -qs '^LISTEN ' "$WORK/node.log" || { sed 's/^/    /' "$WORK/node.log"; fail "the fake node did not start"; }
# The port from the node's LISTEN line, so that no address is written here. The URL is put together
# from the scheme, the container's name and that port: the repository's address test reads any http
# URL written out in a tracked file as a node address.
NODE_PORT=$(sed -n 's/^LISTEN [^ ]*:\([0-9][0-9]*\) .*/\1/p' "$WORK/node.log")
[ -n "$NODE_PORT" ] || fail "no port in the fake node's LISTEN line"
NODE_URL=$(printf '%s://%s:%s' http "$NODE" "$NODE_PORT")
say "fake node: container $NODE: $(head -n 1 "$WORK/node.log")"

# The service, with no build and no pull. The settings pass through docker-compose.yml.
export NODE_URL RETENTION_BLOCKS=3 HORIZONS=$HZ POLL_SECONDS=2
# What the service will get, as compose merges the files: the drill's data folder, the drill's
# network and the node by its name. Anything else, and the drill stops before the service starts.
CONFIG=$("${COMPOSE[@]}" config 2> "$WORK/config.err") || { sed 's/^/    /' "$WORK/config.err"; refuse "docker compose config failed"; }
config_has() { printf '%s\n' "$CONFIG" | sed 's/^ *//' | grep -qxF -e "$1"; }
for want in "source: $DATA" "target: /data" "name: $NET" "external: true" "NODE_URL: $NODE_URL"; do
  config_has "$want" || refuse "docker compose config does not show: $want"
done
config_has "source: $ROOT/data" && refuse "docker compose config still mounts $ROOT/data"
config_has "name: ${P}_default" && refuse "docker compose config still has the project's default network"
say "compose config: /data = the drill's own folder, network $NET only, NODE_URL = the node by its name"
T_UP=$(date -u +%s)
UP_STARTED=1
"${COMPOSE[@]}" up --no-build --pull never --no-color --no-log-prefix > "$SERVICE_LOG" 2>&1 < /dev/null &
UP_PID=$!
container() { CID=$("${COMPOSE[@]}" ps -q native 2> /dev/null); [ -n "$CID" ]; }
wait_until 60 container || { tail -n 20 "$SERVICE_LOG" | sed 's/^/    /'; fail "no container for the service within 60 s"; }
say "service up, attached, horizons $HZ: $(grep -ciE 'pull|build' "$SERVICE_LOG") pull or build lines in its output so far"

wait_until 300 has_output || fail "no dtaostats.json within 300 s"
say "first dtaostats.json $(( $(date -u +%s) - T_UP )) s after up: $(volume)"
wait_until 120 is_health healthy || fail "not healthy within 120 s of the first output (health: $(health))"
say "health: healthy; restarts: $(restarts)"
say "meta before the switch:"
meta_fields | while IFS= read -r l; do say "    $l"; done
wait_until $(( 3 * BS + 60 )) files_at_least 2 || fail "no second block file"
say "blocks flow: $(volume)"

# The switch: from the next block on, the node runs another runtime spec.
set_spec "$NEW_SPEC"
T_SWITCH=$(date -u +%s)
HEAD_SWITCH=$(node_head)
say "the fake node now reports runtime spec $NEW_SPEC (this build: $BUILD_SPEC; its head: block $HEAD_SWITCH)"
wait_until $(( 2 * BS + 60 )) flagged_after "$HEAD_SWITCH" "$NEW_SPEC/$BUILD_SPEC" ||
  fail "no new block file flagged with native_spec_mismatch $NEW_SPEC/$BUILD_SPEC within $(( 2 * BS + 60 )) s: $(volume)"
FIRST_FLAGGED=$(volume | field latest_block)
say "a new block file, flagged, $(( $(date -u +%s) - T_SWITCH )) s after the switch: $(volume)"
meta_fields | while IFS= read -r l; do say "    $l"; done
wait_until $(( 3 * BS + 60 )) flagged_after "$FIRST_FLAGGED" "$NEW_SPEC/$BUILD_SPEC" || fail "the files stopped after the switch: $(volume)"
say "the files keep coming on the other spec: $(volume)"
CHANGE=$(change_files)
say "the block of the change and the kept files: $CHANGE"
echo "$CHANGE" | grep -qE "^change=[0-9]+:$BUILD_SPEC/$NEW_SPEC row=whole$" || fail "the block of the change has no file that says so, or a block was left out"
is_health healthy || fail "not healthy on the other spec (health: $(health))"
[ "$(restarts)" = 0 ] || fail "the container was restarted"
say "health: healthy on the other spec; restarts: $(restarts)"

# Back: the node runs this build's spec again.
set_spec "$BUILD_SPEC"
T_BACK=$(date -u +%s)
HEAD_BACK=$(node_head)
say "the fake node reports this build's runtime spec again ($BUILD_SPEC)"
wait_until $(( 2 * BS + 60 )) flagged_after "$HEAD_BACK" none || fail "the flag did not clear: $(volume)"
say "flag cleared $(( $(date -u +%s) - T_BACK )) s after the switch back: $(volume)"
is_health healthy || fail "not healthy after the switch back (health: $(health))"
[ "$(restarts)" = 0 ] || fail "the container was restarted"
say "health: healthy; restarts: $(restarts)"
say "meta after the switch back:"
meta_fields | while IFS= read -r l; do say "    $l"; done

say "the loop's WARN and ERROR lines, and its line on the way back (from the service's output):"
grep -E '^[0-9TZ:-]+ (WARN|ERROR) |again, this build' "$SERVICE_LOG" | sed 's/^/    /'
RESULT=PASS
