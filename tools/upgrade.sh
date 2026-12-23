#!/bin/bash
# Move the service to another runtime of the chain with one command.
#
#   tools/upgrade.sh 603        the runtime with spec_version 603 (subtensor's tag v603), or a full subtensor commit
#
# Run it in the folder from which `docker compose up -d` runs the service. The service that runs now goes on until the
# checked image takes its place. The last line is READY and says what is in service, or STOP and the reason; after a STOP
# the old service runs on, and Cargo.toml, Cargo.lock and .env are as they were. The parts:
#
#   sources  tools/bump.sh, steps a to d: is every storage item we read still declared the same, which of the functions
#            that our code rebuilds (tools/bump/mirror.txt) changed, then Cargo.toml and Cargo.lock.
#   build    the image, beside the one in service.
#   checks   the tests of this repository with the new program, with no network. At the same time the fast engine against
#            the exact one on the newest block of the node, first a day ahead (tools/loop/engines.py). The exact engine
#            runs the chain's own block hook, so it takes a new rule by itself; a storage item that the rule reads and our
#            start state does not hold is named. And the node's last three finalized blocks with every transaction in them
#            (tools/loop/follow.py), once the chain runs the new runtime.
#   service  the image goes into service with the fast engine, or, when the two differ, with the exact one
#            (FORECAST_STEP=1 in .env). Then two blocks must come out, and the second is held against what the first
#            foretold.
#   weeks    both engines go on to four weeks beside the new service, and the one that is right by then takes over.
#
# A test that fails stops the upgrade. The exception is a test that replays a recorded block, when the runtime is newer
# than the newest of those blocks (tests/fixtures): it names a rule that changed, and it is listed at the end.
# What follows the version goes to tools/bump.sh (--src <local clone>). Logs and results: target/upgrade/<time>/.
# Needs Docker 23 or later with compose and buildx, bash, git, flock and python3.
set -u -o pipefail
cd "$(dirname "$0")/.." || exit 2
[ $# -ge 1 ] || { echo "usage: tools/upgrade.sh <runtime spec N | subtensor commit> [--src <local subtensor clone>]" >&2; exit 2; }
exec < /dev/null  # nothing here reads the terminal, so it can also run in the background
START=$(date +%s); PART=start; OUT=target/upgrade/$(date -u +%Y%m%dT%H%M%SZ)
OLD_IMAGE=""; WAS_UP=""; SETTINGS=0; SWITCHED=0; TESTS=0
MARK="# tools/upgrade.sh: the exact engine, until the fast one gives the same again"

# One line; on standard error when nobody reads the output any more.
say() { printf '%s\n' "$*" 2> /dev/null || printf '%s\n' "$*" >&2; }
# A long command runs in the background: an interrupt then ends the wait at once, not after the command.
run() { "$@" & wait $!; }
passed() { local s=$(($(date +%s) - START)); printf '%d:%02d' $((s / 60)) $((s % 60)); }
part() { PART=$1; echo "$(passed) $1: $2"; }
stop() {
  trap '' INT TERM HUP PIPE
  kill $(jobs -p) 2> /dev/null
  [ "$TESTS" = 0 ] || { docker kill "$NEXT-tests" "$NEXT-engines" "$NEXT-blocks"; docker compose -p "$NEXT" down; } > "$OUT/down.log" 2>&1
  [ ! -f "$OUT/before/Cargo.lock" ] || cp "$OUT/before/Cargo.toml" "$OUT/before/Cargo.lock" . \
    || say "Cargo.toml and Cargo.lock could not be put back: copy them from $OUT/before"
  if [ "$SETTINGS" = 1 ]; then
    [ ! -f .env ] || mv .env "$OUT/.env"
    [ ! -f "$OUT/before/.env" ] || cp "$OUT/before/.env" .env || say ".env could not be put back: copy it from $OUT/before"
  fi
  if [ "$SWITCHED" = 1 ]; then
    docker compose logs --no-color native > "$OUT/service.log" 2>&1
    if [ -z "$WAS_UP" ]; then
      docker compose stop >> "$OUT/up.log" 2>&1
      [ -z "$OLD_IMAGE" ] || docker tag "$OLD_IMAGE" "$NAME-native" >> "$OUT/up.log" 2>&1
      say "no service ran before the upgrade, so the new one is stopped"
    elif { docker tag "$OLD_IMAGE" "$NAME-native" && docker compose up -d --no-build; } >> "$OUT/up.log" 2>&1; then
      say "the service from before the upgrade is started again"
    else
      say "the service from before the upgrade could not be started again: $(tail -n 1 "$OUT/up.log")"
      say "by hand: docker tag $OLD_IMAGE $NAME-native && docker compose up -d --no-build"
    fi
  fi
  say "STOP at $PART: $*$([ ! -d "$OUT" ] || echo " (logs: $OUT)")"
  exit 1
}
trap 'stop "interrupted"' INT TERM HUP
trap 'stop "its output has no reader any more"' PIPE

mkdir -p target/upgrade 2> /dev/null && exec 9>> target/upgrade/lock || stop "cannot write into $PWD/target"
flock -n 9 || { say "STOP at start: another tools/upgrade.sh runs in this folder"; exit 1; }
mkdir -p "$OUT/before" && cp Cargo.toml Cargo.lock "$OUT/before/" && { [ ! -f .env ] || cp .env "$OUT/before/"; } || stop "cannot write into $PWD/$OUT"
for tool in git python3 docker; do command -v $tool > /dev/null || stop "$tool is needed"; done
docker version > "$OUT/docker.log" 2>&1 || stop "docker does not answer: $(tail -n 1 "$OUT/docker.log")"
docker build --help 2> /dev/null | grep -q -- --build-context || stop "Docker 23 or later with its buildx plugin (docker-buildx) is needed"
docker compose config > "$OUT/compose.yml" 2> "$OUT/compose.log" \
  || stop "docker compose cannot read docker-compose.yml: $(tail -n 1 "$OUT/compose.log")"
# setting NAME [FILE]: what the service gets for it, from `docker compose config`; empty when it is not set.
setting() { sed -n -E 's/^ *'"$1"': ("(.*)"|([^" ]*))$/\2\3/p' "${2:-$OUT/compose.yml}" | sed 's/^null$//'; }
NAME=$(sed -n 's/^name: //p' "$OUT/compose.yml"); NEXT=$NAME-next
IMAGE=$(sed -n 's/^FROM \([^ ]*\) AS build$/\1/p' Dockerfile)
JOBS=$(setting CARGO_JOBS)
WAS_EXACT=$(grep "^$MARK" .env 2> /dev/null)

part sources "what runtime $1 changes for us"
mkdir -p target/cargo-home
run env BUMP_IMAGE="$IMAGE" BUMP_CARGO_HOME="$PWD/target/cargo-home" BUMP_UNTIL=d BUMP_CHANGED=go-on tools/bump.sh "$@" > "$OUT/bump.log" 2>&1 \
  || stop "$(grep -m 1 '^BUMP STOP' "$OUT/bump.log" || tail -n 1 "$OUT/bump.log")"
SPEC=$(sed -n 's/^BUMP_UNTIL d: .* spec_version \([0-9]*\) .*/\1/p' "$OUT/bump.log")
WORK=$(sed -n 's/^BUMP_UNTIL d: .* work \(.*\); Cargo.toml .*/\1/p' "$OUT/bump.log")
RECORDED=$(sed -n 's/^STEP a ok .*(golden pairs at \(.* \)\{0,1\}\([0-9]*\))$/\2/p' "$OUT/bump.log")
CHANGED=$(sed -n -E 's/^MIRROR (CHANGED|GONE) [^ ]* ([^ ]*) .*/\2/p' "$OUT/bump.log" | paste -sd' ')
IN_BOTH=$(sed -n -E 's/^MIRROR (CHANGED|GONE) [^ ]* ([^ ]*) .*\[exact engine\]\)$/\2/p' "$OUT/bump.log" | paste -sd' ')
if [ -n "$CHANGED" ]; then
  python3 -I -B tools/bump/mirror.py diff --tree "$WORK/tree" --old tests/fixtures/mirror --list tools/bump/mirror.txt > "$OUT/changed.diff" 2>&1
  echo "functions of subtensor that changed and that our code rebuilds: $CHANGED ($OUT/changed.diff)"
fi

part build "the image with runtime $SPEC"
run docker compose -p "$NEXT" build > "$OUT/build.log" 2>&1 \
  || stop "the image does not build: $(grep -m 1 -E 'error(\[|:)' "$OUT/build.log" || tail -n 1 "$OUT/build.log")"
VERSION=$(docker run --rm --network none --entrypoint /app/bin/dtaostats-native-s3 "$NEXT-native" version 2>&1)
[[ $VERSION =~ \"spec_version\":\ *$SPEC[,}] ]] || stop "the program names another runtime than $SPEC: ${VERSION:0:200}"

part checks "all tests, whole blocks of the chain, and the fast engine against the exact one"
TESTS=1
# The Rust tests run as one more step of the build, where all is compiled already; only their log leaves it.
docker build --build-context tests=tests ${JOBS:+--build-arg CARGO_JOBS="$JOBS"} --output "type=local,dest=$OUT/rust" -f - . \
  > "$OUT/rust-build.log" 2>&1 << END & RUST=$!
$(cat Dockerfile)
FROM build AS tests-run
RUN --network=none --mount=type=bind,from=tests,target=/work/tests --mount=type=bind,source=tools/loop,target=/work/tools/loop \
  cargo test --release --locked --offline --no-fail-fast ${JOBS:+--jobs $JOBS} > /log 2>&1; echo \$? > /code
FROM scratch
COPY --from=tests-run /log /code /
END
docker run --rm --network none --entrypoint cat "$NEXT-native" /app/bin/dtaostats-native-s3 > "$OUT/program" && chmod 755 "$OUT/program"
# Two suites check files of this repository that you may have changed (docker-compose.yml); they say nothing about a runtime.
docker run --rm --name "$NEXT-tests" --network none -e SKIP_SUITES="compose no-node-address" -v "$PWD:/repo:ro" -v "$PWD/$OUT/program:/program:ro" "$IMAGE" \
  sh /repo/tests/run.sh /program > "$OUT/tests.log" 2>&1 & PYTHON=$!
docker compose -p "$NEXT" up --no-start > "$OUT/network.log" 2>&1  # the network that the next two share
docker compose -p "$NEXT" run -T --rm --name "$NEXT-blocks" --entrypoint python3 native tools/loop/follow.py --from -2 --blocks 3 \
  > "$OUT/blocks.log" 2>&1 & BLOCKS=$!
compare() {
  docker compose -p "$NEXT" run -T --rm --name "$NEXT-engines" --user "$(id -u):$(id -g)" -v "$PWD/$OUT:/out" --entrypoint python3 native \
    tools/loop/engines.py --out /out/engines --days 28 2> "$OUT/engines.err" | tee "$OUT/engines.log"
}
compared() {  # waits for the end of the comparison; true when the engines gave the same
  wait $ENGINES
  case $? in 0) return 0 ;; 3) return 1 ;; esac
  stop "the engines were not compared: $(cat "$OUT/engines.log" "$OUT/engines.err" | tail -n 1)"
}
compare & ENGINES=$!
until grep -q '^  1 day ' "$OUT/engines.log" 2> /dev/null || ! kill -0 $ENGINES 2> /dev/null; do run sleep 2; done
GOES_ON=yes; [[ $(grep -m 1 '^  1 day ' "$OUT/engines.log") == *": the same" ]] || GOES_ON=""  # they differ, or gave no answer: it is over
# An exact engine that is in service stays there until four weeks have shown that the fast one gives the same.
ENGINE=fast; [ -z "$WAS_EXACT" ] || ENGINE=exact
[ -n "$GOES_ON" ] || compared || ENGINE=exact
wait $BLOCKS
case $? in
  0) WHOLE=yes; echo "$(passed) whole blocks of the chain, run by the new program: $(tail -n 1 "$OUT/blocks.log")" ;;
  3) WHOLE=""; echo "$(passed) whole blocks: none, $(sed -n 's/^follow: //p' "$OUT/blocks.log")" ;;
  *) stop "a whole block of the chain did not come out the same: $(tail -n 1 "$OUT/blocks.log")" ;;
esac
wait $RUST || stop "the Rust tests did not run: $(tail -n 1 "$OUT/rust-build.log")"
RED=""
if [ "$(cat "$OUT/rust/code")" != 0 ]; then
  # The tests in tests/ replay recorded blocks. Of those in src/ only the ones that say so in their name do. In src/sim.rs
  # these, and those of a payout, hold a copy that both engines use against the chain's own code.
  RED=$(awk '/^ *Running / { own = /unittests/ } /^test .* \.\.\. FAILED$/ {
    print (!own ? "replay" : $2 !~ /_(on_a_recorded_block|in_the_chains_own_payout)$/ ? "broken" : $2 ~ /^sim::/ ? "copy" : "replay"), $2 }' "$OUT/rust/log")
  [ -n "$RED" ] || stop "the Rust tests did not run: $(grep -m 1 '^error' "$OUT/rust/log" || tail -n 1 "$OUT/rust/log")"
fi
if ! wait $PYTHON; then
  SUITES=$(sed -n -E 's/^SUITE (golden|parity|terms|loop-[12]) FAIL .*/replay the suite \1/p; t; s/^SUITE ([^ ]*) FAIL .*/broken the suite \1/p' "$OUT/tests.log")
  [ -n "$SUITES" ] || stop "tests/run.sh did not run: $(tail -n 1 "$OUT/tests.log")"
  RED=$(printf '%s\n' "$RED" "$SUITES")
fi
red() { sed -n "s/^$1 //p" <<< "$RED" | paste -sd, | sed 's/,/, /g'; }
FAILED=$(red '[a-z]*'); BROKEN=$(red broken); COPY=$(red copy); REPLAYS=$(red replay)
[ "$SPEC" != "$RECORDED" ] || BROKEN=$FAILED
[ -z "$BROKEN" ] || stop "failed: $BROKEN"
echo "$(passed) tests: $(awk '/^test result/ { n += $4 } END { print n }' "$OUT/rust/log") in Rust and $(sed -n 's/^RUN_SUMMARY.* tests=\([0-9]*\) .*/\1/p' "$OUT/tests.log") others, failed: ${FAILED:-none}"

WAS_UP=$(docker compose ps --status running --status restarting -q native 2> /dev/null | head -n 1)
if [ -n "$WAS_UP" ]; then OLD_IMAGE=$(docker inspect -f '{{.Image}}' "$WAS_UP")
else OLD_IMAGE=$(docker image inspect -f '{{.Id}}' "$NAME-native" 2> /dev/null); fi
# .env gets the lines that put the exact engine into service, or loses them; every other line stays as it is.
settings() {
  local differ; differ=$(grep -o 'SN[0-9]*' "$OUT/engines.log" | paste -sd' ')
  SETTINGS=1
  [ ! -f "$OUT/before/.env" ] || awk -v m="$MARK" 'index($0, m) == 1 { ours = 1; next } ours && $0 == "FORECAST_STEP=1" { ours = 0; next } { ours = 0; print }' \
    "$OUT/before/.env" > .env
  [ "$ENGINE" = fast ] || printf '%s%s\nFORECAST_STEP=1\n' "$MARK" "${differ:+. They differ on $differ}" >> .env
}
serve() {
  settings
  docker compose config > "$OUT/compose-new.yml" 2>> "$OUT/compose.log"
  local step; step=$(setting FORECAST_STEP "$OUT/compose-new.yml"); RUNS=$ENGINE
  [ "$ENGINE" = fast ] || [ "$step" = 1 ] || stop "the exact engine is needed, but your shell or docker-compose.yml sets FORECAST_STEP=$step: take that out"
  [ "$step" != 1 ] || RUNS=exact  # also when the setting is your own
  part service "with the $RUNS engine"
  SWITCHED=1
  docker tag "$NEXT-native" "$NAME-native" && docker compose up -d --no-build > "$OUT/up.log" 2>&1 \
    || stop "the service did not start: $(tail -n 1 "$OUT/up.log")"
  UP=$(date +%s); BELOW=0
  while :; do  # until a file that the new service wrote has a forecast and the check of its block
    run sleep 3
    LINE=$(docker compose exec -T native status 2> "$OUT/status.err")
    if [[ $LINE == HEALTHY*"next-block check"* && $LINE =~ file\ ([0-9]+)\ s ]] && [ "${BASH_REMATCH[1]}" -lt $(($(date +%s) - UP)) ] \
      && { [[ $LINE != *"no forecast in the file"* ]] || [ -n "$(setting SIM_CMD)" ]; }; then
      # Now and then a check is below all subnets for one block. A minute of that is a rule we do not have.
      [[ $LINE =~ check\ ([0-9]+)\ of\ ([0-9]+)\  && ${BASH_REMATCH[1]} = "${BASH_REMATCH[2]}" ]] && break
      BELOW=$((BELOW + 1)); [ $BELOW -lt 20 ] || break
    fi
    [ $(($(date +%s) - UP)) -lt 600 ] || stop "not healthy after 10 minutes: ${LINE:-$(tail -n 1 "$OUT/status.err")}"
  done
  echo "$(passed) $LINE"
}
serve; SINCE=$(passed)
if [ -n "$GOES_ON" ]; then
  part weeks "runtime $SPEC is in service. Both engines go on to four weeks"
  RIGHT=fast; compared || RIGHT=exact
  if [ $RIGHT = $ENGINE ]; then settings; else ENGINE=$RIGHT; serve; fi
fi
TESTS=0
docker compose -p "$NEXT" down > "$OUT/down.log" 2>&1
[ $BELOW -lt 20 ] || echo "to read: the check against the chain stayed below all subnets for a minute; meta.native_meter in the file names them"
[ -z "$IN_BOTH$COPY" ] || echo "to read first: $IN_BOTH${IN_BOTH:+${COPY:+, }}$COPY: the exact engine uses our copy too, so the comparison above cannot show all that changed in it"
[ -z "$CHANGED" ] || echo "to read: $CHANGED, each against our copy, which tools/bump/mirror.txt names ($OUT/changed.diff);" \
  "then: python3 -I -B tools/bump/mirror.py accept --tree ${WORK#"$PWD/"}/tree"
grep '^to read: ' "$OUT/engines.log"
[ -z "$REPLAYS" ] || echo "to read: tests that replay blocks recorded at runtime $RECORDED came out differently: $REPLAYS"
CHAIN=$(sed -n 's/^follow: the chain ran block [0-9]* with runtime \([0-9]*\),.*/\1/p' "$OUT/blocks.log")
if [ -z "$WHOLE" ] && [ "${CHAIN:-0}" -gt "$SPEC" ]; then echo "to do: the chain runs runtime $CHAIN already: tools/upgrade.sh $CHAIN"
elif [ -z "$WHOLE" ]; then echo "to do when the chain has moved: docker compose run --rm --entrypoint python3 native tools/loop/follow.py"; fi
echo "READY after $(passed): runtime $SPEC with the $RUNS engine, in service since $SINCE. Cargo.toml and Cargo.lock now name it: commit them. (logs: $OUT)"
