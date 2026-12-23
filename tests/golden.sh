#!/bin/sh
# Golden test: replay each fixture's seed one block with the given binary and check the result.
# For each fixture in tests/fixtures/:
#   1. run `<binary> step <seed> <fixture> <new temp dir>` (the decls files are read from the
#      seed's directory);
#   2. require the candidate's sha12 (first 12 hex of its sha256) to equal the fixture's pin;
#   3. run tools/verify/verify.py <seed> <candidate> <child> and require exit 0 and the
#      expected PAIR line as its last line. When the binary has a `version` subcommand, the
#      seed's own spec_version is passed as --spec; without it, verify.py takes the spec from the
#      seed;
#   4. when the fixture has a STEP_PINS line, require the sha12 of the step's s3-terms file and of
#      its s3-runtime log to equal that line's pins;
#   5. require the step's line "AUTHOR resolves=true is_stand_in=true block_number=<B+1>" once:
#      the block author is the harness stand-in (from spec 500 the harness writes the Aura
#      authority in the runtime's own AuthorityId; in any other form the author may not resolve).
# Steps 1 and 3 run under unshare -rn (a new network namespace with no route). Where the kernel
# does not permit unshare (as inside a container), they run only if this network namespace
# already has no interface but loopback (as under docker --network none). Anywhere else nothing
# runs: one line starting "GOLDEN_SUMMARY REFUSED:", exit 2, before any step or temp dir.
# A seed of another runtime spec than the binary's (a block recorded before a runtime bump) is
# replayed with NATIVE_NODE_SPEC=<the seed's spec>, which lets the binary take it: this build's
# runtime then runs on that block's state, and the pins, recorded by the build of that spec, must
# still hold. So its line shows whether the bump left that block's result as it was.
# One result line per fixture, then one summary line. The temp dir of a passing fixture is
# removed; a failing one keeps it and prints its path.
# Exit 0 when every fixture passes, 1 otherwise, 2 on a usage error or a refusal.
# Usage: tests/golden.sh <dtaostats-native-s3 binary>
set -u
if [ $# -ne 1 ] || [ ! -x "$1" ]; then
  echo "usage: tests/golden.sh <dtaostats-native-s3 binary> (an executable file)" >&2
  exit 2
fi
BIN=$1
ROOT=$(cd "$(dirname "$0")/.." && pwd)
FIX=$ROOT/tests/fixtures
VERIFY=$ROOT/tools/verify/verify.py
if unshare -rn true 2>/dev/null; then
  NONET="unshare -rn"; NOTE="unshare -rn"
elif [ "$(ls /sys/class/net 2>/dev/null | tr '\n' ' ')" = "lo " ]; then
  NONET=""; NOTE="no unshare here; network namespace has loopback only"
else
  echo "GOLDEN_SUMMARY REFUSED: unshare -rn is not permitted and the network namespace has interfaces besides loopback"
  exit 2
fi

sha12() { sha256sum "$1" | cut -c1-12; }
SPEC=$($NONET "$BIN" version 2>/dev/null | sed -n 's/.*"spec_version": *\([0-9][0-9]*\).*/\1/p' | head -n 1)
if [ -n "$SPEC" ]; then
  SPEC_NOTE="spec $SPEC from the binary; a seed of another spec runs with NATIVE_NODE_SPEC=<its spec>"
else
  SPEC_NOTE="spec from each seed: the binary has no version subcommand"
fi
# The spec_version of a seed file (empty when it cannot be read).
seed_spec() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1]))["spec_version"])' "$1" 2>/dev/null; }

# fixture | s3-terms file pin | s3-runtime log pin (sha12s): the terms pin checks the emission terms'
# values with no outside file; the log pin checks that the terms leave the runtime log as it was
# (they run with the log off). A fixture with no line here is checked without them.
STEP_PINS="golden601a|fdb0371a38f1|68902ba8b3e3
golden601b|0a06c6f50e83|25e4189bebc9
golden601c|d8a3cf73fb72|80986e256a31
golden602a|58c57540afab|1408def400e4
golden602b|79ee52f37e57|d2aa175810e1
golden602c|b4c86c40e77d|d428af902303"

# golden601a, b and c were recorded from the chain at spec 601, golden602a, b and c at spec 602. golden602a is the block
# in which the chain changed from 601 to 602: its code is 602, its state still names 601, and no epoch falls on the next
# block. Each of the others holds an epoch: one subnet's in golden601a, golden601c and golden602c, two subnets' in
# golden601b and golden602b (golden601c and golden602c also refresh the price gate's bar). A 602 build repeats the blocks of 601 too: no rule of
# theirs changed. The older golden1, golden2 (spec 497) and golden498 left this list with the move to 601: the chain's
# emission rules changed at 601, so no build since can repeat them.
# fixture | seed block B | candidate pin (sha12) | expected last line of verify.py
FIXTURES="golden601a|9778360|05158071d8d2|PAIR B=9778360 139 of 139 subnets bit-equal on the 13 counters (emit set 139, drained 1)
golden601b|9778362|19a0956abd35|PAIR B=9778362 139 of 139 subnets bit-equal on the 13 counters (emit set 139, drained 2)
golden601c|9778319|51e2d2c515e5|PAIR B=9778319 139 of 139 subnets bit-equal on the 13 counters (emit set 139, drained 1)
golden602a|9781144|6344cb69f82d|PAIR B=9781144 139 of 139 subnets bit-equal on the 13 counters (emit set 139, drained 0)
golden602b|9781200|5f2289bba63b|PAIR B=9781200 139 of 139 subnets bit-equal on the 13 counters (emit set 139, drained 2)
golden602c|9781199|ce699d544337|PAIR B=9781199 139 of 139 subnets bit-equal on the 13 counters (emit set 139, drained 1)"

total=0; passed=0
while IFS='|' read -r name b pin want; do
  total=$((total + 1))
  tpin=-; lpin=-
  pins=$(printf '%s\n' "$STEP_PINS" | awk -F'|' -v n="$name" '$1 == n { print; exit }')
  if [ -n "$pins" ]; then
    tpin=$(printf '%s' "$pins" | cut -d'|' -f2); lpin=$(printf '%s' "$pins" | cut -d'|' -f3)
  fi
  seed=$FIX/$name/seed-$b.json
  child=$FIX/$name/child-$((b + 1)).json
  # The binary's own spec: as it is. Another spec: NATIVE_NODE_SPEC names it (see the top).
  fspec=$(seed_spec "$seed"); RUN_ENV=""; SPEC_ARGS=""
  if [ -n "$SPEC" ]; then
    SPEC_ARGS="--spec ${fspec:-$SPEC}"
    if [ -n "$fspec" ] && [ "$fspec" != "$SPEC" ]; then RUN_ENV="NATIVE_NODE_SPEC=$fspec"; fi
  fi
  out=$(mktemp -d "${TMPDIR:-/tmp}/golden-$name.XXXXXX")
  # shellcheck disable=SC2086
  $NONET env -u NATIVE_NODE_SPEC $RUN_ENV "$BIN" step "$seed" "$name" "$out" > "$out/step.log" 2>&1
  step_rc=$?
  cand=$out/candidate-$name.json
  sha=missing
  [ -f "$cand" ] && sha=$(sha12 "$cand")
  tsha=missing; lsha=missing
  [ -f "$out/s3-terms-$name.json" ] && tsha=$(sha12 "$out/s3-terms-$name.json")
  [ -f "$out/s3-runtime-$name.log" ] && lsha=$(sha12 "$out/s3-runtime-$name.log")
  step_pins=yes
  if [ "$tpin" != - ] && { [ "$tsha" != "$tpin" ] || [ "$lsha" != "$lpin" ]; }; then step_pins=no; fi
  author=no
  want_author="AUTHOR resolves=true is_stand_in=true block_number=$((b + 1))"
  [ "$(grep -cxF -- "$want_author" "$out/step.log")" = 1 ] && author=yes
  verify_rc=-; last=-
  if [ "$step_rc" -eq 0 ] && [ "$sha" = "$pin" ]; then
    # shellcheck disable=SC2086
    $NONET python3 -I -B "$VERIFY" $SPEC_ARGS "$seed" "$cand" "$child" > "$out/verify.log" 2>&1
    verify_rc=$?
    last=$(tail -n 1 "$out/verify.log")
  fi
  if [ "$step_rc" -eq 0 ] && [ "$sha" = "$pin" ] && [ "$verify_rc" = 0 ] && [ "$last" = "$want" ] \
     && [ "$step_pins" = yes ] && [ "$author" = yes ]; then
    verdict=PASS; passed=$((passed + 1))
    sed 's/^/  | /' "$out/verify.log"
    rm -rf "$out"
  else
    verdict="FAIL (outputs kept in $out)"
  fi
  echo "GOLDEN $name spec=${fspec:-?}${RUN_ENV:+ (run with $RUN_ENV)} B=$b step_rc=$step_rc candidate_sha12=$sha pin=$pin verify_rc=$verify_rc last_line_expected=$([ "$last" = "$want" ] && echo yes || echo no) terms_sha12=$tsha terms_pin=$tpin runtime_log_sha12=$lsha log_pin=$lpin author_stand_in=$author -> $verdict"
done <<EOF
$FIXTURES
EOF

echo "GOLDEN_SUMMARY $passed of $total fixtures PASS (binary sha12=$(sha12 "$BIN"); $SPEC_NOTE; $NOTE)"
[ "$passed" -eq "$total" ]
