"""Offline tests of tools/upgrade.sh: the real script in a small repository of its own, with stand-ins for docker and for
tools/bump.sh (tests/test_bump.py tests the real one). A test sets what they answer; docker's calls are kept.
Run: python3 -I -B tests/test_upgrade.py
"""
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
HEALTHY = ("HEALTHY block 5, file 0 s old; forecast from this block; rules of runtime 603; "
           "next-block check 139 of 139 subnets equal")
MARK = "# tools/upgrade.sh: the exact engine, until the fast one gives the same again"
EXACT = MARK + "\nFORECAST_STEP=1\n"

DOCKER = r"""#!/bin/bash
echo "$*" >> "$CALLS"
case "$*" in
  "build --help") echo "${HELP:---build-context stringArray}" ;;
  "compose config") printf 'name: demo\nservices:\n  native:\n    build:\n      args:\n        CARGO_JOBS: "3"\n    environment:\n'
    for n in FORECAST_STEP SIM_CMD; do  # as compose: the shell's value, else the last one in .env, else null
      v=${!n:-$(sed -n "s/^$n=//p" .env 2> /dev/null | tail -n 1)}; [ -z "$v" ] && echo "      $n: null" || echo "      $n: \"$v\""; done ;;
  "compose -p demo-next build") [ -z "${BUILD_FAILS:-}" ] || { echo "error[E0061]: this function takes 3 arguments"; exit 1; } ;;
  *" version") echo "{\"spec_name\": \"node-subtensor\", \"spec_version\": ${PROGRAM:-603}}" ;;
  "build --build-context tests=tests "*) all=$*; to=${all#*dest=}; to=${to%% *}; mkdir -p "$to"; cat > "$to/Dockerfile"
    [ -z "${RUST_BUILD_FAILS:-}" ] || { echo "ERROR: unknown flag: --build-context"; exit 1; }
    echo "${RUST:-test result: ok. 5 passed; 0 failed;}" > "$to/log"; [ -z "${RUST:-}" ]; echo $? > "$to/code" ;;
  *tests/run.sh*) echo "${SUITES:-RUN_SUMMARY suites=1 passed=1 failed=0 skipped=0 tests=7 (x=7)}"; [ -z "${SUITES:-}" ] || exit 1 ;;
  *follow.py*) [ -z "${CHAIN:-}" ] || { echo "follow: the chain ran block 7 with runtime $CHAIN, this program holds 603"; exit 3; }
    echo "blocks=3 same=3 values_written=9"; exit "${WHOLE:-0}" ;;
  *engines.py*) [ -z "${NO_STATE:-}" ] || { echo "engines: no state"; exit 1; }
    echo "  1 day  9 of 9 subnets: ${DAY:-the same}"; [ -z "${DAY:-}" ] || echo "    SN7 1.0000  SN9 0.2000"
    [ -z "${READS:-}" ] || echo "to read: $READS"
    [ "${DAY:-the same}" = "the same" ] || exit 3
    [[ $* == *" 1" ]] || { [ -z "${LONG:-}" ] || exec /bin/sleep 30; until grep -q "^compose up\|^kill" "$CALLS"; do /bin/sleep 0.05; done
      echo "  4 weeks  9 of 9 subnets: x"; [ "${WEEKS:-0}" != 3 ] || echo "    SN8 0.2000"; exit "${WEEKS:-0}"; } ;;
  "compose ps "*) [ -n "${NOT_UP:-}" ] || echo a1b2 ;;
  "inspect -f {{.Image}} a1b2") echo sha256:old ;;
  "image inspect"*) [ -n "${FIRST:-}" ] && exit 1; echo sha256:old ;;
  "tag sha256:old"*) [ -z "${TAG_FAILS:-}" ] || { echo "no space left on device"; exit 1; } ;;
  "compose logs"*) echo "the new service's last words" ;;
  "compose exec -T native status") [ -t 0 ] && echo "reads the terminal"; echo "WARN a variable is not set" >&2; echo "$STATUS" ;;
esac
"""
BUMP = r"""#!/bin/bash
[ "$BUMP_UNTIL $BUMP_CHANGED $1" = "d go-on 603" ] || exit 2
echo "STEP a ok 1s: subtensor abc: Cargo.toml 1, Cargo.lock 2, spec_version 603 (golden pairs at 497 ${RECORDED:-602})"
[ -z "${BUMP_STOPS:-}" ] || { echo "BUMP STOP at step b: storage declarations changed"; exit 1; }
[ -z "${CHANGED:-}" ] || echo "MIRROR CHANGED pallets/a.rs tax_subnet_pool 111111111111 -> 222222222222 (ours: src/ff.rs)"
[ "${CHANGED:-}" != both ] || echo "MIRROR CHANGED pallets/b.rs sell_and_burn 111111111111 -> 333333333333 (ours: src/longs.rs charge [exact engine])"
echo "new" >> Cargo.toml; echo "new" >> Cargo.lock
echo "BUMP_UNTIL d: stopped by request; commit abc spec_version 603 work $PWD/target/bump/abc; Cargo.toml 1, Cargo.lock 2; seconds a=1 total=1"
"""


RUST_LOG = "     Running tests/simulate.rs (target/x)\ntest {} ... FAILED"
UNIT_LOG = "     Running unittests src/main.rs (target/x)\ntest {} ... FAILED"


class Upgrade(unittest.TestCase):
    def setUp(self):
        self.repo = tempfile.mkdtemp(prefix="test-upgrade.")
        self.addCleanup(shutil.rmtree, self.repo)
        self.calls = os.path.join(self.repo, "calls")
        with open(os.path.join(REPO, "tools", "upgrade.sh"), encoding="utf-8") as f:
            script = f.read()
        self.assertEqual(script.count("-lt 600 ]"), 1)
        for path, text in {"tools/upgrade.sh": script.replace("-lt 600 ]", "-lt 3 ]"), "tools/bump.sh": BUMP,
                           "bin/docker": DOCKER, "bin/sleep": "#!/bin/bash\n[ -n \"${QUICK:-}\" ] || exec /bin/sleep 0.3\n",
                           "Dockerfile": "FROM rust@sha256:1 AS build\n", "Cargo.toml": "toml\n", "Cargo.lock": "lock\n", ".env": "LOG_LEVEL=DEBUG\n"}.items():
            path = os.path.join(self.repo, path)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(path, 0o755)

    def env(self):
        return {"PATH": os.path.join(self.repo, "bin") + os.pathsep + os.environ["PATH"], "CALLS": self.calls, "STATUS": HEALTHY}

    def upgrade(self, **answers):
        """(exit code, the lines, docker's calls)"""
        r = subprocess.run(["bash", os.path.join(self.repo, "tools", "upgrade.sh"), "603"], env={**self.env(), **answers},
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)
        with open(self.calls, encoding="utf-8") as f:
            return r.returncode, r.stdout.splitlines(), f.read().splitlines()

    def text(self, name):
        with open(os.path.join(self.repo, name), encoding="utf-8") as f:
            return f.read()

    def files(self):
        return [self.text(n) for n in ("Cargo.toml", "Cargo.lock", ".env")]

    def settings(self, text):
        with open(os.path.join(self.repo, ".env"), "w", encoding="utf-8") as f:
            f.write(text)

    def test_the_checked_image_goes_into_service_with_the_fast_engine(self):
        code, out, calls = self.upgrade()
        self.assertEqual(code, 0, out)
        self.assertRegex(out[-1], r"^READY after \d+:\d\d: runtime 603 with the fast engine, in service since \d+:\d\d\.")
        self.assertEqual({re.sub(r"^\d+:\d\d ", "", ln) for ln in out[-4:-1]},  # the table comes from beside, at any time
                         {HEALTHY, "weeks: runtime 603 is in service. Both engines go on to four weeks", "  4 weeks  9 of 9 subnets: x"})
        self.assertTrue(any(ln.endswith("whole blocks of the chain, run by the new program: blocks=3 same=3 values_written=9") for ln in out), out)
        self.assertEqual(self.files(), ["toml\nnew\n", "lock\nnew\n", "LOG_LEVEL=DEBUG\n"])
        run = next(c for c in calls if "engines.py" in c)
        self.assertTrue(run.startswith("compose -p demo-next run -T --rm --name demo-next-engines "), run)
        self.assertTrue(run.endswith(" --days 28"), run)
        rust = next(c for c in calls if "--build-context" in c)
        self.assertRegex(rust, r"^build --build-context tests=tests --build-arg CARGO_JOBS=3 --output type=local,dest=\S+ -f - \.$")
        with open(os.path.join(self.repo, re.search(r"dest=(\S+)", rust)[1], "Dockerfile"), encoding="utf-8") as f:
            self.assertRegex(f.read(), r"(?s)^FROM rust@sha256:1 AS build\n.* cargo test .* --jobs 3 > /log 2>&1; echo \$\? > /code\n")
        self.assertTrue(any(re.match(r"run .*--network none .* rust@sha256:1 sh /repo/tests/run.sh /program$", c)
                            and " -e SKIP_SUITES=compose no-node-address " in c for c in calls), calls)
        self.assertLess(calls.index(run), calls.index("tag demo-next-native demo-native"))
        self.assertEqual(calls[calls.index("tag demo-next-native demo-native") + 1], "compose up -d --no-build")

    def test_a_difference_on_the_first_day_puts_the_exact_engine_into_service(self):
        code, out, calls = self.upgrade(CHANGED="1", DAY="they differ", READS="Swap.New")
        self.assertEqual(code, 0, out)
        self.assertEqual(out[-2], "to read: Swap.New")
        self.assertTrue(next(c for c in calls if "engines.py" in c).endswith(" --days 28"))
        self.assertRegex(out[-1], r"^READY after \d+:\d\d: runtime 603 with the exact engine, ")
        self.assertRegex(out[-3], r"^to read: tax_subnet_pool, .*; then: .* tools/bump/mirror.py accept --tree target/bump/abc/tree$")
        self.assertEqual(self.text(".env"), "LOG_LEVEL=DEBUG\n" + MARK + ". They differ on SN7 SN9\nFORECAST_STEP=1\n")
        self.assertEqual(calls.count("compose up -d --no-build"), 1)

    def test_an_exact_engine_in_service_stays_until_four_weeks_came_out_the_same(self):
        for weeks, engine in (("0", "fast"), ("3", "exact")):
            with self.subTest(weeks=weeks):
                # what follows our two lines is not ours, and our mark alone is no reason to take a line
                self.settings(EXACT + "HORIZONS=7200\n" + MARK + "\nLOG_LEVEL=DEBUG\n")
                code, out, calls = self.upgrade(WEEKS=weeks)
                self.assertEqual(code, 0, out)
                self.assertTrue(next(c for c in calls if "engines.py" in c).endswith(" --days 28"))
                serve = [ln.split(" ", 1)[1] for ln in out if " service: " in ln]
                self.assertEqual(serve, ["service: with the exact engine"] + ["service: with the fast engine"] * (engine == "fast"))
                self.assertRegex(out[-1], rf"^READY after \d+:\d\d: runtime 603 with the {engine} engine, ")
                self.assertEqual(self.text(".env"), "HORIZONS=7200\nLOG_LEVEL=DEBUG\n" + (
                    "" if engine == "fast" else MARK + ". They differ on SN8\nFORECAST_STEP=1\n"))
                os.remove(self.calls)

    def test_ready_names_the_engine_that_runs(self):
        before = self.files()
        code, out, calls = self.upgrade(DAY="they differ", FORECAST_STEP="60")  # the shell's value goes before .env
        self.assertEqual(code, 1, out)
        self.assertRegex(out[-1], "^STOP at checks: the exact engine is needed, but your shell or docker-compose.yml sets FORECAST_STEP=60: ")
        self.assertEqual(self.files(), before)
        self.assertFalse([c for c in calls if re.match(r"tag|compose up -d", c)])
        self.settings("FORECAST_STEP=1\n")  # the owner's own choice
        code, out, calls = self.upgrade()
        self.assertEqual(code, 0, out)
        self.assertRegex(out[-1], r"^READY after \d+:\d\d: runtime 603 with the exact engine, ")
        self.assertEqual(self.text(".env"), "FORECAST_STEP=1\n")

    def test_four_weeks_are_compared_beside_the_new_service(self):
        for weeks, engine, starts in (("0", "fast", 1), ("3", "exact", 2)):
            with self.subTest(weeks=weeks):
                code, out, calls = self.upgrade(WEEKS=weeks)
                self.assertEqual(code, 0, out)
                self.assertRegex(out[-1], rf"^READY after \d+:\d\d: runtime 603 with the {engine} engine, in service since ")
                self.assertEqual(self.text(".env"), "LOG_LEVEL=DEBUG\n" + (
                    MARK + ". They differ on SN8\nFORECAST_STEP=1\n" if engine == "exact" else ""))
                self.assertEqual(calls.count("compose up -d --no-build"), starts)
                self.assertLess(next(i for i, ln in enumerate(out) if ln.endswith(" service: with the fast engine")),
                                out.index("  4 weeks  9 of 9 subnets: x"))
                os.remove(self.calls)
        code, out, calls = self.upgrade(WEEKS="1")  # no answer: back to the service from before
        self.assertEqual(code, 1, out)
        self.assertRegex(out[-1], r"^STOP at weeks: the engines were not compared: ")
        self.assertEqual(calls[-2:], ["tag sha256:old demo-native", "compose up -d --no-build"])

    def test_a_changed_function_that_the_exact_engine_copies_too_is_named_first(self):
        code, out, _ = self.upgrade(CHANGED="both")
        self.assertEqual(code, 0, out)
        self.assertRegex(out[-3], "^to read first: sell_and_burn: the exact engine uses our copy too, ")
        self.assertRegex(out[-2], "^to read: tax_subnet_pool sell_and_burn, each against our copy, ")

    def test_whole_blocks_wait_for_a_chain_that_has_not_moved_yet(self):
        for chain, todo in (("602", "to do when the chain has moved: docker compose run --rm --entrypoint python3 native tools/loop/follow.py"),
                            ("604", "to do: the chain runs runtime 604 already: tools/upgrade.sh 604")):
            with self.subTest(chain=chain):
                code, out, _ = self.upgrade(CHAIN=chain)
                self.assertEqual(code, 0, out)
                self.assertEqual(out[-2], todo)
                self.assertTrue(any(ln.endswith(f"whole blocks: none, the chain ran block 7 with runtime {chain}, this program holds 603") for ln in out), out)

    def test_a_stop_before_the_switch_leaves_everything_as_it_was(self):
        for answers, reason in (({"HELP": "--build-arg"}, "STOP at start: Docker 23 or later with its buildx plugin (docker-buildx) is needed"),
                                ({"BUMP_STOPS": "1"}, "STOP at sources: BUMP STOP at step b: storage declarations changed"),
                                ({"BUILD_FAILS": "1"}, "STOP at build: the image does not build: error[E0061]: this function"),
                                ({"PROGRAM": "602"}, "STOP at build: the program names another runtime than 603"),
                                ({"NO_STATE": "1"}, "STOP at checks: the engines were not compared: engines: no state"),
                                ({"WHOLE": "1"}, "STOP at checks: a whole block of the chain did not come out the same: blocks=3"),
                                ({"RUST_BUILD_FAILS": "1"}, "STOP at checks: the Rust tests did not run: ERROR: unknown flag"),
                                ({"RUST": "error: no such command"}, "STOP at checks: the Rust tests did not run: error: no such"),
                                ({"SUITES": "RUN_SUMMARY REFUSED"}, "STOP at checks: tests/run.sh did not run: RUN_SUMMARY REFUSED"),
                                ({"RUST": RUST_LOG.format("tests::x"), "RECORDED": "603"}, "STOP at checks: failed: tests::x"),
                                ({"RUST": UNIT_LOG.format("flat::tests::x")}, "STOP at checks: failed: flat::tests::x"),
                                ({"SUITES": "SUITE follow FAIL rc=1 tests=6 (tests/test_follow.py)"}, "STOP at checks: failed: the suite follow")):
            with self.subTest(answers):
                before = self.files()
                code, out, calls = self.upgrade(**answers)
                self.assertEqual(code, 1, out)
                self.assertTrue(out[-1].startswith(reason), out[-1])
                self.assertEqual(self.files(), before)
                self.assertFalse([c for c in calls if re.match(r"tag|compose up", c)])

    def test_an_interrupt_is_taken_at_once_and_leaves_nothing_running(self):
        before = self.files()
        with open(os.path.join(self.repo, "out"), "w+", encoding="utf-8") as f:
            p = subprocess.Popen(["bash", os.path.join(self.repo, "tools", "upgrade.sh"), "603"], stdout=f, stderr=f,
                                 env={**self.env(), "LONG": "1", "STATUS": "UNHEALTHY"})
            while "service: with the fast engine" not in self.text("out"):
                self.assertIsNone(p.poll())
                time.sleep(0.1)
            t = time.monotonic()
            p.send_signal(signal.SIGTERM)
            self.assertEqual(p.wait(20), 1)
        self.assertLess(time.monotonic() - t, 5)
        self.assertRegex(self.text("out").splitlines()[-1], r"^STOP at service: interrupted \(logs: ")
        self.assertEqual(self.files(), before)
        calls = self.text("calls").splitlines()
        self.assertEqual(calls[calls.index("kill demo-next-tests demo-next-engines demo-next-blocks") + 1], "compose -p demo-next down")
        self.assertEqual(calls[-1], "compose up -d --no-build")  # the service from before the upgrade

    def test_recorded_numbers_that_a_newer_runtime_changes_are_named_and_stop_nothing(self):
        code, out, _ = self.upgrade(RUST=UNIT_LOG.format("compare::tests::b_on_a_recorded_block") + "\n" + RUST_LOG.format("a"),
                                    SUITES="SUITE golden FAIL rc=1 tests=6 (tests/golden.sh)")
        self.assertEqual(code, 0, out)
        names = "compare::tests::b_on_a_recorded_block, a, the suite golden"
        self.assertEqual(out[-2], f"to read: tests that replay blocks recorded at runtime 602 came out differently: {names}")
        self.assertTrue(any(ln.endswith(f" others, failed: {names}") for ln in out), out)
        for copy in ("sim::tests::c_on_a_recorded_block", "sim::tests::d_in_the_chains_own_payout"):
            code, out, _ = self.upgrade(RUST=UNIT_LOG.format(copy), CHANGED="both")
            self.assertEqual(code, 0, out)
            self.assertRegex(out[-3], f"^to read first: sell_and_burn, {copy}: the exact engine uses our copy too, ")

    def test_the_marks_of_the_rust_tests_are_those_of_the_repository(self):
        """What the script goes by: a test in src/ that reads a recorded block, or runs the chain's payout, says so in its name."""
        for name in os.listdir(os.path.join(REPO, "src")):
            with open(os.path.join(REPO, "src", name), encoding="utf-8") as f:
                for test in re.split(r"(?m)^    #\[test\]\n", f.read())[1:]:
                    fn = re.search(r"fn (\w+)\(", test)[1]
                    body = test.split("\n    }\n", 1)[0]
                    self.assertEqual("/tests/fixtures/golden" in body or "recorded()" in body, fn.endswith("_on_a_recorded_block"), f"{name}: {fn}")
                    self.assertEqual("distribute_dividends_and_incentives(" in body, fn.endswith("_in_the_chains_own_payout"), f"{name}: {fn}")

    def test_a_check_against_the_chain_that_stays_below_all_subnets_is_named(self):
        code, out, _ = self.upgrade(STATUS=HEALTHY.replace("139 of 139", "137 of 139"), QUICK="1")
        self.assertEqual(code, 0, out)
        self.assertRegex(out[-2], r"^to read: the check against the chain stayed below all subnets for a minute; ")

    def test_a_service_that_does_not_get_healthy_gives_way_to_the_one_before(self):
        for status in ("UNHEALTHY /data/dtaostats.json is missing", HEALTHY.replace("file 0 s", "file 90 s"),
                       HEALTHY.replace("forecast from this block", "no forecast in the file")):
            with self.subTest(status):
                before = self.files()
                code, out, calls = self.upgrade(STATUS=status, DAY="they differ")
                self.assertEqual(code, 1, out)
                self.assertTrue(out[-1].startswith(f"STOP at service: not healthy after 10 minutes: {status}"), out[-1])
                self.assertEqual(calls[-2:], ["tag sha256:old demo-native", "compose up -d --no-build"])
                self.assertEqual(self.files(), before)


    def test_a_rollback_says_what_it_did(self):
        for answers, said, last in (
                ({}, ["the service from before the upgrade is started again"], "compose up -d --no-build"),
                ({"TAG_FAILS": "1"}, ["the service from before the upgrade could not be started again: no space left on device",
                                      "by hand: docker tag sha256:old demo-native && docker compose up -d --no-build"], "tag sha256:old demo-native"),
                ({"NOT_UP": "1"}, ["no service ran before the upgrade, so the new one is stopped"], "tag sha256:old demo-native"),
                ({"NOT_UP": "1", "FIRST": "1"}, ["no service ran before the upgrade, so the new one is stopped"], "compose stop")):
            with self.subTest(answers):
                code, out, calls = self.upgrade(STATUS="UNHEALTHY", **answers)
                self.assertEqual(code, 1, out)
                self.assertEqual(out[-1 - len(said):-1], said)
                self.assertEqual(calls[-1], last)
                self.assertEqual(self.text(os.path.join(re.search(r"\(logs: (\S+)\)", out[-1])[1], "service.log")), "the new service's last words\n")

    def test_a_service_without_a_forecast_of_its_own_choice_is_ready(self):
        self.settings("SIM_CMD=off\n")
        code, out, _ = self.upgrade(STATUS=HEALTHY.replace("forecast from this block", "no forecast in the file"))
        self.assertEqual(code, 0, out)

    def test_two_at_once_are_one(self):
        p = subprocess.Popen(["bash", os.path.join(self.repo, "tools", "upgrade.sh"), "603"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             env={**self.env(), "LONG": "1", "CHANGED": "1"})
        try:
            while not os.path.exists(self.calls):
                time.sleep(0.05)
            r = subprocess.run(["bash", os.path.join(self.repo, "tools", "upgrade.sh"), "603"], env=self.env(), capture_output=True, text=True, timeout=30)
            self.assertEqual((r.returncode, r.stdout), (1, "STOP at start: another tools/upgrade.sh runs in this folder\n"))
        finally:
            p.send_signal(signal.SIGTERM)
            p.wait(20)
        self.assertEqual(self.files(), ["toml\n", "lock\n", "LOG_LEVEL=DEBUG\n"])

    def test_a_reader_that_goes_stops_it_and_the_files_are_as_before(self):
        before = self.files()
        with open(os.path.join(self.repo, "err"), "w+", encoding="utf-8") as err:
            p = subprocess.Popen(["bash", os.path.join(self.repo, "tools", "upgrade.sh"), "603"], stdout=subprocess.PIPE, stderr=err, env=self.env())
            p.stdout.readline()
            p.stdout.close()
            self.assertEqual(p.wait(30), 1)
        self.assertRegex(self.text("err").splitlines()[-1], r"^STOP at \w+: its output has no reader any more \(logs: ")
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
