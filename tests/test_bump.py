"""Offline tests of the subtensor bump tools (tools/bump.sh and tools/bump/).

  - manifest.py rewrites a synthetic Cargo.toml against a synthetic subtensor Cargo.toml with other
    revisions and other [patch] tables, and gives the expected file byte for byte; a bad input
    stops it with one line; it pins subtensor's own "-subtensor" forks at the new revision (a moved
    fork version, no fork, two fork versions), run 3's v502 inputs (tests/fixtures/bump-v502, trimmed)
    give run 3's bumped Cargo.toml byte for byte, and forkcheck names a fork our lock does not use;
  - decls.py re-derives the storage decls from a synthetic source tree, names an item whose
    hasher changed, lists the items it cannot re-derive as UNCHECKED, and tells an input error
    (exit 2) from a changed item (exit 1);
  - mirror.py hashes each subtensor function that our code rebuilds (tools/bump/mirror.txt) on real
    subtensor bytes (tests/fixtures/mirror): every listed function is the same there; a comment, a
    blank line or an indent changes no hash, a changed token or a gone function or file is exit 1
    (a new or reordered step in a per-block driver too), a ";" in an array type of a signature is not
    read as no body, and a list or source it cannot read (a bad line, a name found twice, an unclosed
    comment, a "{" inside the brackets of a signature) is exit 2;
  - tools/bump.sh on a synthetic subtensor commit (its container steps run a stand-in for docker,
    so no image, cargo or network is used): a changed declaration stops it before any file of
    ours changes; a full bump runs steps a to h with every cargo run under the lock; a failure
    after Cargo.toml and Cargo.lock changed puts both back byte for byte, and a later run never
    overwrites the copies kept from before; a changed mirrored function stops it at step b, and a
    mirrored-code check that cannot finish or gives no summary stops it too (fail closed); a spec number N takes the commit of subtensor's tag vN, and
    no such tag, or a tag whose runtime says another spec, stops before any file of ours changes (B3 D2);
  - record-golden.sh has no default node and no default decls, its --plan reaches no node, and
    with a stand-in recorder, binary and checker it records, seals, replays, checks and pins in
    that order; a replay whose AUTHOR line is not the stand-in's stops before the pin.
Nothing here opens a socket. tests/run.sh runs this file under unshare -rn (a new network
namespace with no route), so a mistake could not reach a node either.

Run: python3 -I -B tests/test_bump.py
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
BUMP = os.path.join(REPO, "tools", "bump")
ST = "https://github.com/opentensor/subtensor"
SDK = "https://github.com/RaoFoundation/polkadot-sdk.git"
OLD = "1" * 40
NEW = "2" * 40
SDK_OLD = "a" * 40
SDK_NEW = "b" * 40


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


OURS = textwrap.dedent(f"""\
    # Our crate, with comments that must stay.
    [package]
    name = "demo-replay"
    version = "0.0.1"
    edition = "2024"

    [dependencies]
    node-subtensor-runtime = {{ git = "{ST}", rev = "{OLD}", default-features = false, features = ["std"] }}
    frame-support = {{ git = "{SDK}", rev = "{SDK_OLD}", default-features = false }}
    # sp-externalities is not in subtensor's list: it follows frame-support's source.
    sp-externalities = {{ git = "{SDK}", rev = "{SDK_OLD}" }}
    substrate-fixed = {{ git = "https://github.com/encointer/substrate-fixed.git", tag = "v0.6.0" }}
    hex = {{ version = "0.4.3", default-features = false }}

    [workspace]

    # ---- subtensor/Cargo.toml (rev {OLD[:8]}) [patch] entries that our graph uses ----
    # subtensor patches w3f-bls with a path crate in its vendor/; here it comes from
    # subtensor's own repo at the same rev.
    [patch.crates-io]
    w3f-bls = {{ git = "{ST}", rev = "{OLD}" }}

    # A note of ours about this table, kept as it is.
    [patch."https://github.com/opentensor/polkadot-sdk"]
    sp-core = {{ git = "{SDK}", rev = "{SDK_OLD}" }}
    """)

# A crate we vendor. Our [patch] for it sits above the marker; subtensor's lock gives its source.
MARKER_HEAD = "# ---- subtensor/Cargo.toml (rev "
SBM_SRC = f"git+https://github.com/sam0x17/safe-bigmath?rev={'c' * 40}#{'c' * 40}"
SBM_PATCH = '[patch."https://github.com/sam0x17/safe-bigmath"]\nsafe-bigmath = { path = "vendor/safe-bigmath" }\n\n'

UPSTREAM = textwrap.dedent(f"""\
    [workspace]
    members = ["runtime"]

    [workspace.dependencies]
    node-subtensor-runtime = {{ path = "runtime", default-features = false }}
    frame-support = {{ git = "{SDK}", rev = "{SDK_NEW}", default-features = false }}
    substrate-fixed = {{ git = "https://github.com/encointer/substrate-fixed.git", tag = "v0.7.0", default-features = false }}
    hex = {{ version = "0.4", default-features = false }}

    [patch.crates-io]
    evm-gasometer = {{ path = "vendor/evm-gasometer" }}
    w3f-bls = {{ path = "vendor/w3f-bls" }}
    zstd-sys = {{ git = "https://github.com/gztensor/zstd-sys" }}
    dup-one = {{ path = "vendor/dup/one", package = "dup" }}
    dup-two = {{ path = "vendor/dup/two", package = "dup" }}

    [patch."https://github.com/RaoFoundation/polkadot-sdk.git"]
    sc-informant = {{ path = "vendor/sc-informant" }}

    [patch."https://github.com/opentensor/polkadot-sdk"]
    sp-core = {{ git = "{SDK}", rev = "{SDK_NEW}" }}
    sc-network = {{ git = "{SDK}", rev = "{SDK_NEW}" }}

    [patch."https://github.com/example/new-fork"]
    foo = {{ git = "https://github.com/example/foo", branch = "main" }}
    """)

VENDOR = {"vendor/evm-gasometer": "0.43.0", "vendor/w3f-bls": "0.1.3", "vendor/dup/one": "1.0.0",
          "vendor/dup/two": "2.0.0", "vendor/sc-informant": "0.50.0"}


def unused_lock(entries):
    out = 'version = 4\n\n[[package]]\nname = "demo-replay"\nversion = "0.0.1"\n'
    for name, version, source in entries:
        out += f'\n[[patch.unused]]\nname = "{name}"\nversion = "{version}"\nsource = "{source}"\n'
    return out


EXPECTED = textwrap.dedent(f"""\
    # Our crate, with comments that must stay.
    [package]
    name = "demo-replay"
    version = "0.0.1"
    edition = "2024"

    [dependencies]
    node-subtensor-runtime = {{ git = "{ST}", rev = "{NEW}", default-features = false, features = ["std"] }}
    frame-support = {{ git = "{SDK}", rev = "{SDK_NEW}", default-features = false }}
    # sp-externalities is not in subtensor's list: it follows frame-support's source.
    sp-externalities = {{ git = "{SDK}", rev = "{SDK_NEW}" }}
    substrate-fixed = {{ git = "https://github.com/encointer/substrate-fixed.git", tag = "v0.7.0" }}
    hex = {{ version = "0.4.3", default-features = false }}

    [workspace]

    # ---- subtensor/Cargo.toml (rev {NEW[:8]}) [patch] entries that our graph uses ----
    # subtensor patches evm-gasometer and w3f-bls with path crates in its vendor/; here both come
    # from subtensor's own repo at the same rev.
    [patch.crates-io]
    evm-gasometer = {{ git = "{ST}", rev = "{NEW}" }}
    w3f-bls = {{ git = "{ST}", rev = "{NEW}" }}
    zstd-sys = {{ git = "https://github.com/gztensor/zstd-sys" }}

    # A note of ours about this table, kept as it is.
    [patch."https://github.com/opentensor/polkadot-sdk"]
    sp-core = {{ git = "{SDK}", rev = "{SDK_NEW}" }}

    [patch."https://github.com/example/new-fork"]
    foo = {{ git = "https://github.com/example/foo", branch = "main" }}
    """)


# The fork pin: subtensor's own fork of pallet-multisig, a "-subtensor" version of its workspace.
FX502 = os.path.join(REPO, "tests", "fixtures", "bump-v502")
V502 = "5bc718c48d93444b17787504affebda7999fd53a"
UP_FORK = UPSTREAM.replace("[workspace.dependencies]\n", "[workspace.dependencies]\n"
                           'pallet-multisig = { path = "pallets/multisig", default-features = false }\n')


def ours_fork(version='version = "=41.0.0-subtensor", '):
    """OURS with a dependency on subtensor's pallet-multisig, its version key as given."""
    line = f'pallet-multisig = {{ git = "{ST}", rev = "{OLD}", {version}default-features = false }}\n'
    return OURS.replace("hex = ", line + "hex = ", 1)


def fork_lock(*packages):
    """A Cargo.lock of packages (name, version, source or None, [dependency entries])."""
    out = "version = 4\n"
    for name, version, source, deps in packages:
        out += f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
        out += f'source = "{source}"\n' if source else ""
        out += "dependencies = [\n" + "".join(f' "{d}",\n' for d in deps) + "]\n" if deps else ""
    return out


# subtensor's Cargo.lock with the fork beside the vendored crate of the same name (both path crates)
UP_LOCK_FORK = fork_lock(("node-subtensor-runtime", "1.0.0", None, ["pallet-multisig 41.0.0-subtensor"]),
                         ("pallet-multisig", "41.0.0", None, []), ("pallet-multisig", "41.0.0-subtensor", None, []))


def default_signals():
    """preexec_fn of the interrupt tests: SIGINT and SIGQUIT back to their defaults in the bump's
    shell. A shell starts its background jobs with both ignored, the child inherits that, and a
    shell cannot trap a signal that was ignored when it started; without this, the interrupt tests
    fail whenever the test suite itself was started in the background."""
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGQUIT, signal.SIG_DFL)

class ManifestRewrite(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-bump-manifest.")
        self.addCleanup(shutil.rmtree, self.tmp)
        write(os.path.join(self.tmp, "ours.toml"), OURS)
        write(os.path.join(self.tmp, "up.toml"), UPSTREAM)
        write(os.path.join(self.tmp, "up.lock"), unused_lock([]))  # subtensor's Cargo.lock: no fork
        for path, version in VENDOR.items():
            write(os.path.join(self.tmp, "vendor", path, "Cargo.toml"),
                  f'[package]\nname = "x"\nversion = "{version}"\n')

    def manifest(self, *args):
        return run([sys.executable, "-I", "-B", os.path.join(BUMP, "manifest.py"), *args])

    def common(self, out):
        return ["--ours", os.path.join(self.tmp, "ours.toml"), "--upstream", os.path.join(self.tmp, "up.toml"),
                "--upstream-lock", os.path.join(self.tmp, "up.lock"),
                "--sha", NEW, "--vendor", os.path.join(self.tmp, "vendor"), "--out", os.path.join(self.tmp, out)]

    def read(self, name):
        with open(os.path.join(self.tmp, name), encoding="utf-8") as f:
            return f.read()

    def test_trial_lists_every_patch_entry_and_pins_same_named_path_crates(self):
        r = self.manifest("trial", *self.common("trial.toml"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        trial = self.read("trial.toml")
        for key in ("evm-gasometer", "w3f-bls", "zstd-sys", "dup-one", "dup-two", "sc-informant",
                    "sp-core", "sc-network", "foo"):
            self.assertIn(f"\n{key} = ", trial)
        self.assertIn(f'dup-one = {{ git = "{ST}", rev = "{NEW}", package = "dup", version = "=1.0.0" }}', trial)
        self.assertIn(f'dup-two = {{ git = "{ST}", rev = "{NEW}", package = "dup", version = "=2.0.0" }}', trial)
        self.assertIn('[patch."https://github.com/RaoFoundation/polkadot-sdk.git"]', trial)
        self.assertIn("PATCH tables=4 entries=9 kept=9 left_out=0 path_entries_to_git=5", r.stdout)

    def final(self):
        write(os.path.join(self.tmp, "trial.lock"), unused_lock([
            ("dup", "1.0.0", f"git+{ST}?rev={NEW}#{NEW}"),
            ("dup", "2.0.0", f"git+{ST}?rev={NEW}#{NEW}"),
            ("sc-informant", "0.50.0", f"git+{ST}?rev={NEW}#{NEW}"),
            ("sc-network", "0.51.1", f"git+{SDK}?rev={SDK_NEW}#{SDK_NEW}"),
        ]))
        r = self.manifest("final", *self.common("final.toml"), "--unused-from", os.path.join(self.tmp, "trial.lock"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_final_gives_the_expected_file(self):
        r = self.final()
        self.assertEqual(self.read("final.toml"), EXPECTED)
        self.assertIn("PATCH tables=4 entries=9 kept=5 left_out=4 path_entries_to_git=5", r.stdout)
        self.assertIn("hex 0.4.3 (subtensor: 0.4)", r.stdout)
        self.assertIn(f"DEP sp-externalities {SDK} rev {SDK_NEW}", r.stdout)

    def test_final_twice_is_stable(self):
        """The result, used as our manifest again at the same revision, comes back unchanged."""
        write(os.path.join(self.tmp, "trial.lock"), unused_lock([
            ("dup", "1.0.0", f"git+{ST}?rev={NEW}#{NEW}"), ("dup", "2.0.0", f"git+{ST}?rev={NEW}#{NEW}"),
            ("sc-informant", "0.50.0", f"git+{ST}?rev={NEW}#{NEW}"),
            ("sc-network", "0.51.1", f"git+{SDK}?rev={SDK_NEW}#{SDK_NEW}")]))
        write(os.path.join(self.tmp, "ours.toml"), EXPECTED)
        r = self.manifest("final", *self.common("again.toml"), "--unused-from", os.path.join(self.tmp, "trial.lock"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.read("again.toml"), EXPECTED)

    def test_a_subtensor_crate_that_is_gone_stops_the_rewrite(self):
        write(os.path.join(self.tmp, "up.toml"), UPSTREAM.replace(
            'node-subtensor-runtime = { path = "runtime", default-features = false }\n', ""))
        r = self.manifest("trial", *self.common("trial.toml"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("MANIFEST STOP our dependency node-subtensor-runtime is not a crate of subtensor's "
                      "repository", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "trial.toml")))

    def test_a_vendored_crate_that_only_subtensors_lock_file_names_is_one_of_its_crates(self):
        write(os.path.join(self.tmp, "ours.toml"), OURS.replace("hex = ", f'blob = {{ git = "{ST}", rev = "{OLD}" }}\nhex = ', 1))
        for source, code in ((None, 0), ("registry+https://github.com/rust-lang/crates.io-index", 1)):
            write(os.path.join(self.tmp, "up.lock"), fork_lock(("blob", "11.0.0", source, [])))
            r = self.manifest("trial", *self.common("trial.toml"))
            self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertIn("our dependency blob is not a crate of subtensor's repository", r.stdout)
        self.assertIn(f'blob = {{ git = "{ST}", rev = "{NEW}" }}\n', self.read("trial.toml"))

    def fork_trial(self, ours, lock):
        """trial on UP_FORK with our manifest `ours` and subtensor's Cargo.lock `lock`: (result, our new
        pallet-multisig line or None)."""
        write(os.path.join(self.tmp, "ours.toml"), ours)
        write(os.path.join(self.tmp, "up.toml"), UP_FORK)
        write(os.path.join(self.tmp, "up.lock"), lock)
        r = self.manifest("trial", *self.common("trial.toml"))
        if r.returncode != 0:
            return r, None
        lines = [ln for ln in self.read("trial.toml").splitlines() if ln.startswith("pallet-multisig = ")]
        self.assertEqual(len(lines), 1, lines)
        return r, lines[0]

    def test_the_fork_pin_follows_the_fork_version_of_the_new_revision(self):
        """The fork's version moved. The pin takes the new one, the rev moves as before,
        every other dependency line is as without a fork."""
        moved = UP_LOCK_FORK.replace("41.0.0-subtensor", "42.0.0-subtensor")
        want = f'pallet-multisig = {{ git = "{ST}", rev = "{NEW}", version = "=42.0.0-subtensor", default-features = false }}'
        for name, version in (("a fork pin", 'version = "=41.0.0-subtensor", '), ("no version key", ""),
                              ("a plain version", 'version = "41.0.0", ')):
            with self.subTest(ours=name):
                r, line = self.fork_trial(ours_fork(version), moved)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(line, want)
                self.assertIn(f"FORKS 1 in subtensor's Cargo.lock at {NEW[:12]} pallet-multisig=42.0.0-subtensor; "
                              "pinned 1, dropped 0\nFORK_PIN pallet-multisig =42.0.0-subtensor\n", r.stdout)
                head = self.read("trial.toml").split("# ---- subtensor/Cargo.toml")[0]
                self.assertEqual(head.replace(want + "\n", ""), EXPECTED.split("# ---- subtensor/Cargo.toml")[0])

    def test_with_no_fork_at_the_new_revision_the_fork_pin_is_left_out(self):
        """No fork at the new revision. A fork pin is left out with one INFO line; a plain
        version, which pins no fork, stays as it is."""
        gone = fork_lock(("node-subtensor-runtime", "1.0.0", None, ["pallet-multisig"]),
                         ("pallet-multisig", "41.0.0", None, []))
        r, line = self.fork_trial(ours_fork(), gone)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(line, f'pallet-multisig = {{ git = "{ST}", rev = "{NEW}", default-features = false }}')
        self.assertIn(f"FORKS 0 in subtensor's Cargo.lock at {NEW[:12]}; pinned 0, dropped 1\n"
                      f"INFO FORK_PIN_DROPPED pallet-multisig: subtensor has no -subtensor fork of it at {NEW[:12]}",
                      r.stdout)
        self.assertNotIn("FORK_PIN pallet", r.stdout)
        r, line = self.fork_trial(ours_fork('version = "41.0.0", '), gone)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(line, f'pallet-multisig = {{ git = "{ST}", rev = "{NEW}", version = "41.0.0", default-features = false }}')
        self.assertIn("pinned 0, dropped 0\n", r.stdout)

    def test_two_fork_versions_of_one_name_stop_the_rewrite(self):
        two = UP_LOCK_FORK + fork_lock(("pallet-multisig", "42.0.0-subtensor", None, [])).split("\n", 1)[1]
        r, line = self.fork_trial(ours_fork(), two)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "MANIFEST STOP subtensor's Cargo.lock lists two -subtensor versions of pallet-multisig "
                                   "(41.0.0-subtensor and 42.0.0-subtensor): pin it by hand\n")
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "trial.toml")))

    def test_the_v502_inputs_of_run_3_give_its_bumped_cargo_toml(self):
        """cm 16:10Z test 1: run 3's inputs (subtensor v502 5bc718c48d93; tests/fixtures/bump-v502, trimmed to what
        final reads: subtensor's Cargo.lock to its workspace packages, the trial lock to its unused entries, each
        vendored manifest to its name and version, subtensor's Cargo.toml without its [package] homepage line,
        whose host the no-node-address scan does not allow) give run 3's bumped Cargo.toml byte for byte, with
        the fork pin.
        Our Cargo.toml with the pin, without it, or with a stale one gives the same file."""
        fx = lambda *p: os.path.join(FX502, *p)  # noqa: E731
        with open(fx("ours.toml"), encoding="utf-8") as f:
            ours = f.read()
        pin = 'version = "=41.0.0-subtensor", '
        self.assertEqual(ours.count(pin), 1)
        with open(fx("expected.toml"), "rb") as f:
            expected = f.read()
        for name, text in (("as run 3", ours), ("no pin", ours.replace(pin, "")),
                           ("a stale pin", ours.replace(pin, 'version = "=40.0.0-subtensor", '))):
            with self.subTest(ours=name):
                write(os.path.join(self.tmp, "ours.toml"), text)
                r = self.manifest("final", "--ours", os.path.join(self.tmp, "ours.toml"), "--upstream", fx("up.toml"),
                                  "--upstream-lock", fx("up.lock"), "--sha", V502, "--vendor", fx("vendor"),
                                  "--unused-from", fx("trial.lock"), "--out", os.path.join(self.tmp, "v502.toml"))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                with open(os.path.join(self.tmp, "v502.toml"), "rb") as f:
                    self.assertEqual(f.read(), expected)
                self.assertIn("FORKS 1 in subtensor's Cargo.lock at 5bc718c48d93 pallet-multisig=41.0.0-subtensor; "
                              "pinned 1, dropped 0\nFORK_PIN pallet-multisig =41.0.0-subtensor\n", r.stdout)

    def test_forkcheck_names_a_fork_that_our_lock_does_not_use(self):
        src = f"git+{ST}?rev={NEW}#{NEW}"
        good = fork_lock(("demo-replay", "0.0.1", None, ["node-subtensor-runtime", "pallet-multisig"]),
                         ("node-subtensor-runtime", "1.0.0", src, ["pallet-multisig"]),
                         ("pallet-multisig", "41.0.0-subtensor", src, []))
        # cargo took the vendored 41.0.0 for the runtime (a path dependency from a git source matches both)
        bad = fork_lock(("demo-replay", "0.0.1", None, ["node-subtensor-runtime", "pallet-multisig 41.0.0-subtensor"]),
                        ("node-subtensor-runtime", "1.0.0", src, ["pallet-multisig 41.0.0"]),
                        ("pallet-multisig", "41.0.0", src, []), ("pallet-multisig", "41.0.0-subtensor", src, []))
        write(os.path.join(self.tmp, "up.lock"), UP_LOCK_FORK)
        for name, lock, rc, out in (
                ("the fork", good, 0, "FORKCHECK forks=1 edges=1 misses=0 pallet-multisig=41.0.0-subtensor\n"),
                ("another version", bad, 1, "FORKCHECK forks=1 edges=1 misses=1 pallet-multisig=41.0.0-subtensor\n"
                 "FORKCHECK MISS node-subtensor-runtime -> pallet-multisig 41.0.0, the fork is 41.0.0-subtensor\n"
                 "ERROR STOP BUMP_FORK_PIN pallet-multisig: pin pallet-multisig to the fork version in Cargo.toml, "
                 "then rerun tools/bump.sh\n")):
            with self.subTest(ours=name):
                write(os.path.join(self.tmp, "ours.lock"), lock)
                r = self.manifest("forkcheck", "--upstream-lock", os.path.join(self.tmp, "up.lock"),
                                  os.path.join(self.tmp, "ours.lock"))
                self.assertEqual((r.returncode, r.stdout, r.stderr), (rc, out, ""))
        write(os.path.join(self.tmp, "up.lock"), unused_lock([]))  # no fork: nothing to check
        r = self.manifest("forkcheck", "--upstream-lock", os.path.join(self.tmp, "up.lock"), os.path.join(self.tmp, "ours.lock"))
        self.assertEqual((r.returncode, r.stdout), (0, "FORKCHECK forks=0 edges=0 misses=0\n"))
        r = self.manifest("forkcheck", "--upstream-lock", os.path.join(self.tmp, "missing.lock"), os.path.join(self.tmp, "ours.lock"))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("MANIFEST STOP cannot read an input"), r.stdout)

    def test_unused_and_lockdiff(self):
        write(os.path.join(self.tmp, "a.lock"), unused_lock([("sc-network", "0.51.1", f"git+{SDK}?rev={SDK_NEW}#x")]))
        r = self.manifest("unused", os.path.join(self.tmp, "a.lock"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("UNUSED_COUNT 1", r.stdout)
        write(os.path.join(self.tmp, "b.lock"), unused_lock([]) + '\n[[package]]\nname = "x"\nversion = "1.0.0"\n')
        r = self.manifest("lockdiff", os.path.join(self.tmp, "a.lock"), os.path.join(self.tmp, "b.lock"))
        self.assertIn("LOCKDIFF old=1 new=2 kept=1 added=1 removed=0", r.stdout)

    def test_an_input_of_an_unknown_shape_is_one_line_exit_2(self):
        write(os.path.join(self.tmp, "odd.lock"), 'version = 3\npatch = "not a table"\n')
        r = self.manifest("unused", os.path.join(self.tmp, "odd.lock"))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "MANIFEST STOP an input has a shape this script does not handle: "
                                   "AttributeError: 'str' object has no attribute 'get'\n")
        self.assertEqual(r.stderr, "")

    def test_a_crate_of_our_own_stays_in_the_table_it_is_in(self):
        mine = 'wasm-opt = { path = "vendor/wasm-opt" }  # ours: vendor/wasm-opt/VENDORED.md\n'
        last = '[patch.crates-io]\nw3f-bls = { git = "%s", rev = "%s" }\n' % (ST, OLD)
        self.assertEqual(OURS.count(last), 1)
        write(os.path.join(self.tmp, "ours.toml"), OURS.replace(last, last + mine))
        self.final()
        zstd = 'zstd-sys = { git = "https://github.com/gztensor/zstd-sys" }\n'
        self.assertEqual(self.read("final.toml"), EXPECTED.replace(zstd, zstd + mine))
        # subtensor has no such table any more: ours stays, at the end
        write(os.path.join(self.tmp, "up.toml"), UPSTREAM.split("[patch.crates-io]")[0])
        self.final()
        self.assertTrue(self.read("final.toml").endswith("[patch.crates-io]\n" + mine))

    def test_vendor_paths_stay_inside_subtensor_repo(self):
        r = self.manifest("vendor-paths", "--upstream", os.path.join(self.tmp, "up.toml"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.split(), ["vendor/evm-gasometer", "vendor/w3f-bls", "vendor/dup/one",
                                            "vendor/dup/two", "vendor/sc-informant"])
        for bad in ("../outside", "/abs/path", "vendor/../../x", "."):
            with self.subTest(path=bad):
                write(os.path.join(self.tmp, "up.toml"), UPSTREAM.replace('"vendor/w3f-bls"', f'"{bad}"'))
                for args in (["vendor-paths", "--upstream", os.path.join(self.tmp, "up.toml")],
                             ["trial", *self.common("trial.toml")]):
                    r = self.manifest(*args)
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.assertIn("MANIFEST STOP patch entry crates-io.w3f-bls has the path", r.stdout)

    def test_an_unreadable_input_is_one_line_not_a_traceback(self):
        write(os.path.join(self.tmp, "up.toml"), "[patch.crates-io\n")
        for args in (["vendor-paths", "--upstream", os.path.join(self.tmp, "up.toml")],
                     ["trial", *self.common("trial.toml")],
                     ["unused", os.path.join(self.tmp, "missing.lock")]):
            with self.subTest(cmd=args[0]):
                r = self.manifest(*args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertTrue(r.stdout.startswith("MANIFEST STOP cannot read an input"), r.stdout)
                self.assertEqual(r.stderr, "")


RUNTIME_RS = textwrap.dedent("""\
    pub const VERSION: RuntimeVersion = RuntimeVersion {
        spec_name: Cow::Borrowed("node-subtensor"),
        spec_version: 498,
    };
    construct_runtime!(
        pub struct Runtime {
            System: frame_system = 0,
            Balances: pallet_balances = 5,
            SubtensorModule: pallet_subtensor = 7,
            Swap: pallet_subtensor_swap = 28,
            MevShield: pallet_shield = 30,
            AlphaAssets: pallet_alpha_assets = 31,
        }
    );
    """)

SUBTENSOR_RS = textwrap.dedent("""\
    #[frame_support::pallet]
    pub mod pallet {
        /// MAP ( netuid ) --> foo
        #[pallet::storage]
        pub type Foo<T: Config> = StorageMap<_, HASHER, NetUid, u64, ValueQuery>;
        #[pallet::storage]
        pub type Bar<T> = StorageValue<_, u64, ValueQuery>;
        #[pallet::storage]
        pub type Baz<T: Config> =
            StorageDoubleMap<_, Identity, NetUid, Blake2_128Concat, u16, u64, ValueQuery>;
    }
    """)

ALIAS_RS = textwrap.dedent("""\
    #[storage_alias]
    pub type Bar<T: Config> = StorageMap<Pallet<T>, Identity, u16, u64>;
    """)

SHIELD_RS = textwrap.dedent("""\
    #[pallet::storage]
    pub type PendingX<T: Config> =
        CountedStorageMap<_, Identity, u32, u8, OptionQuery>;
    """)

ITEMS = textwrap.dedent("""\
    # Storage items (a synthetic list). '#' starts a comment.
    SubtensorModule Foo MAP Identity NetUid pallets/subtensor/src/lib.rs
    SubtensorModule Bar VALUE - - pallets/subtensor/src/lib.rs:7
    SubtensorModule Baz DMAP Identity,Blake2_128Concat NetUid,u16 pallets/subtensor/src/lib.rs
    MevShield CounterForPendingX VALUE - - pallets/shield/src/lib.rs:2
    System Number VALUE - - polkadot-sdk/frame/system
    Balances TotalIssuance SKIP
    """)


# A subtensor function our code rebuilds (synthetic), and the mirror list that pins it. Its sha12 is
# mirror.py's hash of the body (comments removed, lines stripped, blank lines dropped).
MIRROR_RS = textwrap.dedent("""\
    impl<T: Config> Pallet<T> {
        /// The share our code rebuilds.
        pub fn demo_rule(x: u64) -> u64 {
            // half of it
            let half = x / 2; /* a { in a comment */
            let s = "a } in a string";
            half + s.len() as u64
        }
    }
    """)
MIRROR_SHA = "04f5a1191f2b"
MIRROR_TXT = textwrap.dedent(f"""\
    # Functions our code rebuilds (a synthetic list). '#' starts a comment.
    pallets/subtensor/src/coinbase/demo.rs Pallet::demo_rule {MIRROR_SHA} src/ff.rs demo_rule
    """)


def make_tree(root, hasher):
    write(os.path.join(root, "runtime/src/lib.rs"), RUNTIME_RS)
    write(os.path.join(root, "pallets/subtensor/src/lib.rs"), SUBTENSOR_RS.replace("HASHER", hasher))
    write(os.path.join(root, "pallets/subtensor/src/migrations/old.rs"), ALIAS_RS)
    write(os.path.join(root, "pallets/subtensor/src/tests/mock.rs"),
          "pub type Foo<T> = StorageValue<_, u64, ValueQuery>;\n")
    write(os.path.join(root, "pallets/shield/src/lib.rs"), SHIELD_RS)
    for p in ("pallets/swap/src/lib.rs", "pallets/alpha-assets/src/lib.rs", "pallets/lending/src/lib.rs"):
        write(os.path.join(root, p), "// no storage read here\n")


class DeclsRederive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-bump-decls.")
        self.addCleanup(shutil.rmtree, self.tmp)
        write(os.path.join(self.tmp, "items.txt"), ITEMS)

    def decls(self):
        return run([sys.executable, "-I", "-B", os.path.join(BUMP, "decls.py"), "--tree",
                    os.path.join(self.tmp, "tree"), "--out-dir", os.path.join(self.tmp, "out"), "items.txt"],
                   cwd=self.tmp)

    def test_unchanged_tree_rederives_the_same_file(self):
        make_tree(os.path.join(self.tmp, "tree"), "Identity")
        r = self.decls()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("DECLS_FILE items.txt", r.stdout)
        self.assertIn("byte-equal", r.stdout)
        self.assertIn("DECLS_SUMMARY files=1 unchanged=4 moved=0 unchecked=2 problems=0", r.stdout)
        self.assertIn("DECLS UNCHECKED System.Number (items.txt): not re-derived, the source of pallet System "
                      "is not in subtensor's tree", r.stdout)
        self.assertIn("DECLS UNCHECKED Balances.TotalIssuance (items.txt): not re-derived, the line is marked "
                      "SKIP", r.stdout)

    def test_an_input_error_exits_2_not_1(self):
        make_tree(os.path.join(self.tmp, "tree"), "Identity")
        write(os.path.join(self.tmp, "tree/runtime/src/lib.rs"), RUNTIME_RS.split("construct_runtime!")[0])
        r = self.decls()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("DECLS ERROR no construct_runtime!", r.stdout)
        make_tree(os.path.join(self.tmp, "tree"), "Identity")
        with open(os.path.join(self.tmp, "items.txt"), "wb") as f:
            f.write(b"SubtensorModule Foo MAP \xff\xfe NetUid x\n")
        r = self.decls()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("DECLS ERROR cannot read an input: UnicodeDecodeError", r.stdout)
        self.assertEqual(r.stderr, "")

    def test_a_parser_failure_is_one_line_and_no_result(self):
        """When the parser meets a shape it does not know (here its declaration reader raises),
        decls.py stops with exit 2 and one line naming the parser: no traceback, no summary."""
        make_tree(os.path.join(self.tmp, "tree"), "Identity")
        spec = importlib.util.spec_from_file_location("decls_under_test", os.path.join(BUMP, "decls.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def declarations(tree, base, item):
            raise ValueError("a generic argument list that never closes")

        mod.Tree.declarations = declarations
        cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, cwd)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = mod.main(["--tree", os.path.join(self.tmp, "tree"), "--out-dir", os.path.join(self.tmp, "out"),
                           "items.txt"])
        self.assertEqual(rc, 2, out.getvalue())
        self.assertEqual(out.getvalue(), "DECLS ERROR the parser could not read the sources or an items file (a "
                                         "shape it does not know?): ValueError: a generic argument list that "
                                         "never closes\n")

    def test_a_changed_hasher_is_named_and_fails(self):
        make_tree(os.path.join(self.tmp, "tree"), "Twox64Concat")
        r = self.decls()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("DECLS CHANGED SubtensorModule.Foo (items.txt): MAP Identity NetUid -> MAP "
                      "Twox64Concat NetUid at pallets/subtensor/src/lib.rs:5.", r.stdout)
        self.assertIn("problems=1", r.stdout)

    def test_a_gone_item_and_a_renamed_pallet_are_named(self):
        make_tree(os.path.join(self.tmp, "tree"), "Identity")
        write(os.path.join(self.tmp, "items.txt"), ITEMS + "SubtensorModule Gone VALUE - - x\nScheduler Agenda MAP Twox64Concat BlockNext y\n")
        r = self.decls()
        self.assertEqual(r.returncode, 1)
        self.assertIn("DECLS GONE SubtensorModule.Gone", r.stdout)
        self.assertIn("DECLS PALLET_GONE Scheduler.Agenda", r.stdout)

    def test_a_moved_declaration_is_reported_but_passes(self):
        make_tree(os.path.join(self.tmp, "tree"), "Identity")
        p = os.path.join(self.tmp, "tree/pallets/subtensor/src/lib.rs")
        with open(p, encoding="utf-8") as f:
            text = f.read()
        write(p, "// one more line\n" + text)
        r = self.decls()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("DECLS MOVED SubtensorModule.Bar (items.txt): pallets/subtensor/src/lib.rs:7 -> "
                      "pallets/subtensor/src/lib.rs:8", r.stdout)


MIRROR_FIX = os.path.join(REPO, "tests", "fixtures", "mirror")
MIRROR_LIST = os.path.join(BUMP, "mirror.txt")
MIRROR_READER_RS = r'''
impl<T: Config> Pallet<T> {
    /// doc { not a brace
    pub fn alpha<'a>(x: &'a u64) -> u64 {
        let c = '{'; // a } in a comment
        let s = "}{ // not a comment";
        let r = r#"raw "}" here"#;
        /* outer /* nested } */ still comment { */
        let e = '\'';
        if *x > 0 { 1 } else { 0 }
    }
    fn beta() {}
}
impl Other {
    fn beta() { let y = 2; }
}
'''


def read_text(path):
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def git_blob12(path):
    with open(path, "rb") as f:
        data = f.read()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()[:12]


def load_mirror():
    spec = importlib.util.spec_from_file_location("mirror_under_test", os.path.join(BUMP, "mirror.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MirrorReader(unittest.TestCase):
    """mirror.py's reader on a small source: what is code, where a body ends, what its hash leaves out."""

    def setUp(self):
        self.m = load_mirror()
        self.tmp = tempfile.mkdtemp(prefix="test-bump-mirror.")
        self.put(MIRROR_READER_RS)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, text):
        with open(os.path.join(self.tmp, "a.rs"), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def h(self, fn):
        return self.m.fn_hash(self.tmp, "a.rs", fn)

    def test_braces_in_strings_chars_comments_and_lifetimes_are_not_code(self):
        text = MIRROR_READER_RS
        spans = self.m.code_spans(text)
        starts, code = self.m.find_fns(text, spans, "alpha")
        self.assertEqual(len(starts), 1)
        body = self.m.body_text(text, spans, code, starts[0])
        self.assertTrue(body.startswith("fn alpha<'a>(x: &'a u64) -> u64 {"), body[:40])
        self.assertTrue(body.endswith("if *x > 0 { 1 } else { 0 }\n    }"), body[-40:])
        for gone in ("a } in a comment", "still comment", "doc { not a brace"):
            self.assertNotIn(gone, body)
        for kept in ('"}{ // not a comment"', 'r#"raw "}" here"#', "'{'", "'\\''"):
            self.assertIn(kept, body)
        self.assertEqual(self.h("alpha"), (self.m.norm_hash(body), None))

    def test_a_comment_a_blank_line_or_an_indent_changes_no_hash_and_a_token_or_a_string_does(self):
        base, _ = self.h("alpha")
        self.put(MIRROR_READER_RS.replace("// a } in a comment", "// another note").replace("        let s", "\n\n  let s"))
        self.assertEqual(self.h("alpha"), (base, None))
        for old, new in (("*x > 0", "*x > 1"), ('"}{ // not a comment"', '"}{ // not a comment!"')):
            with self.subTest(new=new):
                self.put(MIRROR_READER_RS.replace(old, new))
                self.assertNotEqual(self.h("alpha")[0], base)

    def test_a_semicolon_in_an_array_type_of_a_signature_is_not_read_as_no_body(self):
        self.put("fn key(seed: [u8; 32], n: (u8, [u16; 4])) -> [u8; 32] {\n    let z = 1;\n    seed\n}\n")
        got, why = self.h("key")
        self.assertEqual(why, None)
        self.assertEqual(got, self.m.norm_hash("fn key(seed: [u8; 32], n: (u8, [u16; 4])) -> [u8; 32] {\nlet z = 1;\n"
                                               "seed\n}"))
        self.put("fn key(seed: [u8; 32]);\n")
        with self.assertRaisesRegex(self.m.ParseError, "a function with no body"):
            self.h("key")

    def test_a_brace_or_an_unopened_bracket_in_a_signature_is_a_parse_error(self):
        for text, said in (("fn key(seed: [u8; { 32 }]) {\n}\n", "a { inside \\( \\) or \\[ \\] of a signature"),
                           ("fn key(seed: u8)) {\n}\n", "a \\) or \\] with no opener in a signature")):
            with self.subTest(said=said):
                self.put(text)
                with self.assertRaisesRegex(self.m.ParseError, said):
                    self.h("key")

    def test_a_name_in_two_impls_needs_its_impl_and_a_missing_one_is_gone(self):
        with self.assertRaisesRegex(self.m.ParseError, r"fn beta is in a\.rs 2 times: name its impl \(<impl>::beta\)"):
            self.h("beta")
        other, pallet = self.h("Other::beta")[0], self.h("Pallet::beta")[0]
        self.assertTrue(other and pallet and other != pallet, (other, pallet))
        self.assertEqual((self.h("gamma"), self.m.fn_hash(self.tmp, "b.rs", "alpha")), ((None, "gone"), (None, "gone")))

    def test_an_unclosed_brace_string_or_comment_or_a_bodiless_fn_is_a_parse_error(self):
        for text, said in (("fn a() {\n let z = 1;\n", "an unclosed brace"),
                           ('fn a() { let s = "open; }\n', "an unclosed string"),
                           ("fn a() { /* open }\n", "an unclosed /\\* comment"),
                           ("fn a();\n", "a function with no body")):
            with self.subTest(said=said):
                self.put(text)
                with self.assertRaisesRegex(self.m.ParseError, said):
                    self.h("a")


class Mirror(unittest.TestCase):
    """tools/bump/mirror.txt on real subtensor bytes (tests/fixtures/mirror), and mirror.py check's exits."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-bump-mirror.")
        self.tree = os.path.join(self.tmp, "tree")
        shutil.copytree(MIRROR_FIX, self.tree)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, tree=None, list_path=MIRROR_LIST):
        return run([sys.executable, "-I", "-B", os.path.join(BUMP, "mirror.py"), "check", "--tree", tree or self.tree,
                    "--list", list_path])

    def rows(self):
        return [ln.split(None, 3) for ln in read_text(MIRROR_LIST).splitlines() if ln.strip() and not ln.startswith("#")]

    def summary(self, changed=0, gone=0):
        n = len(self.rows())
        return f"MIRROR_SUMMARY same {n - changed - gone} changed {changed} gone {gone} of {n}"

    def edit(self, path, old, new):
        full = os.path.join(self.tree, path)
        text = read_text(full)
        self.assertEqual(text.count(old), 1, old)
        write(full, text.replace(old, new))

    def into_body(self, path, fn, line):
        """Put one line just inside the body of fn (after its opening brace)."""
        full = os.path.join(self.tree, path)
        text = read_text(full)
        at = text.index("{", text.index(f"fn {fn}(")) + 1
        write(full, text[:at] + line + text[at:])

    def test_the_copies_are_subtensors_bytes_and_the_list_names_only_them(self):
        blobs = dict(reversed(ln.split()) for ln in read_text(os.path.join(MIRROR_FIX, "blobs.txt")).splitlines())
        found = sorted(os.path.relpath(os.path.join(d, f), MIRROR_FIX).replace(os.sep, "/")
                       for d, _, fs in os.walk(MIRROR_FIX) for f in fs)
        self.assertEqual(found, ["blobs.txt", *sorted(blobs)])
        for path, blob in blobs.items():
            self.assertEqual(git_blob12(os.path.join(MIRROR_FIX, path)), blob[:12], path)
        self.assertEqual(sorted({r[0] for r in self.rows()}), sorted(blobs))

    def test_every_listed_function_is_the_same_in_the_copies_and_names_a_function_of_ours(self):
        rows = self.rows()
        r = self.check(MIRROR_FIX)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertEqual(r.stdout.splitlines(), [f"MIRROR SAME {p} {fn} {h}" for p, fn, h, _ in rows]
                         + [f"MIRROR_SUMMARY same {len(rows)} changed 0 gone 0 of {len(rows)}"])
        for _, fn, _, ours in rows:
            src, name = ours.split()[:2]
            name = name.rstrip(":,").rpartition("::")[2]
            self.assertRegex(read_text(os.path.join(REPO, src)), r"\b(fn|def) " + name + r"\b", ours)

    def test_a_comment_a_blank_line_or_an_indent_in_a_listed_function_changes_no_hash(self):
        rc = "pallets/subtensor/src/coinbase/run_coinbase.rs"
        self.into_body(rc, "emit_to_subnets", "\n        // a note { not code }\n\n")
        full = os.path.join(self.tree, rc)
        write(full, read_text(full).replace("\n    ", "\n      "))
        r = self.check()
        self.assertEqual((r.returncode, r.stdout.splitlines()[-1]), (0, self.summary()))

    def test_a_changed_token_or_a_gone_function_or_file_is_exit_1_and_names_ours(self):
        self.into_body("pallets/subtensor/src/coinbase/run_coinbase.rs", "emit_to_subnets",
                       "\n        let _not_the_chain = 0;")
        self.edit("pallets/subtensor/src/staking/stake_utils.rs", "fn fast_moving_price_weight(",
                  "fn fast_moving_price_weight_v2(")
        os.rename(os.path.join(self.tree, "pallets/subtensor/src/subnets/gamma.rs"), os.path.join(self.tmp, "gamma.rs"))
        r = self.check()
        out = r.stdout.splitlines()
        gamma = [fn for path, fn, _, _ in self.rows() if path.endswith("/gamma.rs")]
        self.assertIn("mint_gamma_emission", gamma)
        self.assertEqual((r.returncode, out[-1]), (1, self.summary(changed=1, gone=1 + len(gamma))), r.stdout)
        self.assertRegex(r.stdout, r"MIRROR CHANGED pallets/subtensor/src/coinbase/run_coinbase\.rs emit_to_subnets "
                                   r"[0-9a-f]{12} -> [0-9a-f]{12} \(ours: src/ff\.rs FastRun::accrue: ")
        self.assertIn("MIRROR GONE pallets/subtensor/src/staking/stake_utils.rs fast_moving_price_weight (ours: "
                      "src/ff.rs FastRun::move_fast_prices: the fast moving price's weight)", out)
        self.assertEqual([ln.split()[3] for ln in out if ln.startswith("MIRROR GONE pallets/subtensor/src/subnets/")],
                         gamma)

    def test_a_function_that_subtensor_builds_only_for_its_tests_is_gone(self):
        """The rule moved into another function and the old name stayed for tests: the chain no longer runs what we list."""
        su = "pallets/subtensor/src/staking/stake_utils.rs"
        self.edit(su, "    pub(crate) fn fast_moving_price_weight(", "    #[cfg(test)]\n    // note\n    pub(crate) fn fast_moving_price_weight(")
        r = self.check()
        self.assertEqual((r.returncode, r.stdout.splitlines()[-1]), (1, self.summary(gone=1)), r.stdout)
        self.assertIn(f"MIRROR GONE {su} fast_moving_price_weight (ours: ", r.stdout)

    def test_accept_takes_the_sums_and_the_files_of_the_new_tree_and_nothing_when_a_function_is_gone(self):
        ours = os.path.join(self.tmp, "ours")
        for d in ("tools/bump", "tests/fixtures/mirror"):
            shutil.copytree(os.path.join(REPO, d), os.path.join(ours, d))
        tool, listed = (os.path.join(ours, "tools/bump", n) for n in ("mirror.py", "mirror.txt"))
        accept = [sys.executable, "-I", "-B", tool, "accept", "--tree", self.tree]
        gamma = os.path.join(self.tree, "pallets/subtensor/src/subnets/gamma.rs")
        self.into_body("pallets/subtensor/src/coinbase/run_coinbase.rs", "emit_to_subnets", "\n        let _new = 0;")
        os.rename(gamma, gamma + ".gone")
        r = run(accept)
        self.assertEqual((r.returncode, read_text(listed)), (1, read_text(MIRROR_LIST)), r.stdout)
        self.assertIn("gamma.rs mint_gamma_emission,", r.stdout)
        os.rename(gamma + ".gone", gamma)
        r = run(accept)
        self.assertEqual((r.returncode, r.stdout), (0, f"MIRROR ACCEPTED {len(self.rows())} functions, 1 of them with a new sum\n"))
        self.assertEqual(self.check(list_path=listed).returncode, 0)
        self.assertEqual(sum(a != b for a, b in zip(read_text(listed).splitlines(), read_text(MIRROR_LIST).splitlines())), 1)
        copies = os.path.join(ours, "tests/fixtures/mirror")
        for ln in read_text(os.path.join(copies, "blobs.txt")).splitlines():
            blob, path = ln.split()
            self.assertEqual(git_blob12(os.path.join(copies, path)), blob[:12])
            self.assertEqual(read_text(os.path.join(copies, path)), read_text(os.path.join(self.tree, path)))

    def test_a_new_or_a_moved_step_in_a_per_block_driver_is_exit_1_and_names_ours(self):
        """src/ff.rs re-creates the order of a block, so a step a release adds to block_step_for,
        or a step of run_coinbase_for moved (same tokens, another order), must stop the bump."""
        full = os.path.join(self.tree, "pallets/subtensor/src/coinbase/run_coinbase.rs")
        clear = "        let _ = SubnetRootSellTao::<T>::clear(u32::MAX, None);\n"
        step6 = "        // --- 6. Distribute the emissions to the subnets.\n"
        text = read_text(full)
        self.assertEqual((text.count(clear), text.count(step6)), (1, 1))
        write(full, text.replace(clear, "").replace(step6, clear + step6))  # one write: the clear moves after the drain
        self.into_body("pallets/subtensor/src/coinbase/block_step.rs", "block_step_for",
                       "\n        Self::a_step_this_release_adds();")
        r = self.check()
        out = r.stdout.splitlines()
        self.assertEqual((r.returncode, out[-1]), (1, self.summary(changed=2)), r.stdout)
        self.assertRegex(r.stdout, r"MIRROR CHANGED pallets/subtensor/src/coinbase/block_step\.rs block_step_for "
                                   r"[0-9a-f]{12} -> [0-9a-f]{12} \(ours: src/ff\.rs FastRun::step: ")
        self.assertRegex(r.stdout, r"MIRROR CHANGED pallets/subtensor/src/coinbase/run_coinbase\.rs "
                                   r"run_coinbase_for [0-9a-f]{12} -> [0-9a-f]{12} \(ours: src/ff\.rs "
                                   r"FastRun::terms and FastRun::step: ")

    def test_a_list_or_a_source_it_cannot_read_is_exit_2_with_one_reason(self):
        bad = os.path.join(self.tmp, "bad.txt")
        su = "pallets/subtensor/src/staking/stake_utils.rs"
        cr = "pallets/subtensor/src/staking/claim_root.rs"
        cases = (
            ("a bad line", lambda: write(bad, f"{su} a_function not-a-sha src/ff.rs FastRun::move_prices\n"),
             bad, "MIRROR_SUMMARY NOT READ: " + bad + " line 1: want <path> <fn> <sha12> <ours>, got "),
            ("no function", lambda: write(bad, "# only a comment\n"), bad, "MIRROR_SUMMARY NOT READ: " + bad
             + " names no function"),
            ("no list", lambda: None, os.path.join(self.tmp, "none.txt"), "MIRROR_SUMMARY NOT READ: "),
            ("unclosed (stake_utils.rs is read after the others)", lambda: write(os.path.join(self.tree, su), read_text(os.path.join(self.tree, su)) + "\n/* open"),
             MIRROR_LIST, f"MIRROR_SUMMARY NOT READ: {su} update_moving_price_with_spot: an unclosed /* comment"),
            ("twice (claim_root.rs is read before stake_utils.rs)", lambda: write(os.path.join(self.tree, cr), read_text(os.path.join(self.tree, cr))
                                    + "\nimpl Other {\n    fn credit_root_reserves(amount: TaoBalance) {}\n}\n"),
             MIRROR_LIST, f"MIRROR_SUMMARY NOT READ: {cr} credit_root_reserves: fn credit_root_reserves is in {cr} 2 "
                          "times: name its impl (<impl>::credit_root_reserves)"),
        )
        for name, prepare, list_path, said in cases:
            with self.subTest(name=name):
                prepare()
                r = self.check(list_path=list_path)
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertTrue(r.stdout.splitlines()[-1].startswith(said), r.stdout)
                self.assertEqual([ln for ln in r.stdout.splitlines() if ln.startswith("MIRROR_SUMMARY")],
                                 [r.stdout.splitlines()[-1]])


FAKE_DOCKER = """#!/bin/sh
# Stands in for docker: records its arguments. The resolve in the repository adds a line to
# Cargo.lock (as cargo rewrites it); FAKE_FETCH_FAIL or FAKE_BUILD_FAIL make that resolve or the
# build fail the way cargo does (FAKE_FETCH_FAIL=quiet: with no output), FAKE_LOCK_UNUSED leaves
# an unused patch entry in the new lock, FAKE_LOCK_SED edits the new lock with that sed script (as
# a resolve that took another version), and FAKE_BUILD_SLEEP makes the build take that many
# seconds after it touched FAKE_MARK. Nothing else changes.
echo "$*" >> "$FAKE_DOCKER_LOG"
root=""; prev=""
for a in "$@"; do
  [ "$prev" = "-v" ] && case $a in *:/work) root=${a%:/work} ;; esac
  prev=$a
done
case "$*" in
  *"-w /work/. "*"cargo fetch")
    [ -z "${FAKE_FETCH_FAIL:-}" ] || { [ "$FAKE_FETCH_FAIL" = quiet ] || echo "error: failed to select a version (stand-in)"; exit 101; }
    echo "# rewritten by the stand-in resolve" >> "$root/Cargo.lock"
    [ -z "${FAKE_LOCK_UNUSED:-}" ] || printf '\n[[patch.unused]]\nname = "sc-network"\nversion = "0.51.1"\nsource = "path+stand-in"\n' >> "$root/Cargo.lock"
    [ -z "${FAKE_LOCK_SED:-}" ] || sed -i "$FAKE_LOCK_SED" "$root/Cargo.lock" ;;
  *"cargo build "*)
    [ -z "${FAKE_MARK:-}" ] || : > "$FAKE_MARK"
    [ -z "${FAKE_BUILD_SLEEP:-}" ] || sleep "$FAKE_BUILD_SLEEP"
    [ -z "${FAKE_BUILD_FAIL:-}" ] || { echo "error: could not compile (stand-in)"; exit 101; }
    echo "    Finished release profile [optimized] target(s) in 0.01s (stand-in)" ;;
  *"cargo test "*) echo "test result: ok. 3 passed; 0 failed (stand-in)" ;;
  *" python3 -I -B "*) while [ "$1" != python3 ]; do shift; done; shift; exec "$REAL_PYTHON" "$@" ;;  # the repository is at its own path
esac
exit 0
"""

FAKE_REPLAY_BIN = """#!/bin/sh
# Stands in for the built binary: only its `version` subcommand is used by the bump. FAKE_BIN_MODE
# makes it an older binary without that subcommand (absent), a failing one (fail), one that fails
# with a usage text that names `version` (usagever: a failure, not an older binary), one that gives
# no spec_version (nospec), or one with a long output (long: taking line 1 through a pipe would
# break the binary's output and lose its exit code).
mode=${FAKE_BIN_MODE:-ok}
if [ "$1" != version ] || [ "$mode" = absent ]; then
  echo "usage: step <seed.json> <label> <outdir> | run --seed <seed.json>" >&2; exit 2
fi
case $mode in
  fail) echo "error: the runtime version could not be read (stand-in)" >&2; exit 1 ;;
  usagever) echo "usage: step <seed.json> <label> <outdir> | version" >&2; exit 2 ;;
  nospec) echo "{}" ;;
  *) echo "{\\"spec_name\\": \\"node-subtensor\\", \\"spec_version\\": ${FAKE_BIN_SPEC:-498}}"
     [ "$mode" != long ] || seq 1 200000 ;;
esac
"""

STUB_RUN_SH = """#!/bin/sh
[ -z "${FAKE_RUN_FAIL:-}" ] || { echo "SUITE stub FAIL rc=1 (stand-in)"; exit 1; }
echo "RUN_SUMMARY suites=1 passed=1 failed=0 skipped=0 tests=1 (stub=1) mode: stand-in"
"""

# Stand-ins put first on PATH by two tests, each slow on one file only. {real} is the real command.
SLOW_CP = """#!/bin/sh
# cp, slow when it puts Cargo.lock back from before/ (the second copy of the bump's restore), so
# that a test can send a signal while the restore runs. It marks the moment in $SLOW_CP_MARK.
case "$1" in
  */before/Cargo.lock) : > "$SLOW_CP_MARK"; sleep 2 ;;
esac
exec {real} "$@"
"""
SLOW_SHA256SUM = """#!/bin/sh
# sha256sum, slow on before/Cargo.toml (the first line after BUMP_SUMMARY reads it), so that a
# reader that quits right after BUMP_SUMMARY is gone before the next line is written.
case "$1" in
  */before/Cargo.toml) sleep 1 ;;
esac
exec {real} "$@"
"""


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class Lists(unittest.TestCase):
    def test_the_bump_reads_the_source_of_every_function_and_item_on_our_lists(self):
        with open(os.path.join(REPO, "tools", "bump.sh"), encoding="utf-8") as f:
            paths = re.search(r'^TREE_PATHS="(.*)"$', f.read(), re.M).group(1).split()
        with open(os.path.join(BUMP, "mirror.txt"), encoding="utf-8") as f:
            named = {ln.split()[0] for ln in f if ln.strip() and not ln.startswith("#")}
        spec = importlib.util.spec_from_file_location("decls_lists", os.path.join(BUMP, "decls.py"))
        decls = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(decls)
        named |= {folder for _, folder in decls.PALLETS.values()}
        self.assertEqual([n for n in sorted(named) if not any(n == p or n.startswith(p + "/") for p in paths)], [])
        for name in ("decls.txt", "decls-counters.txt"):
            with open(os.path.join(REPO, "tools", "loop", name), encoding="utf-8") as f:
                pallets = {ln.split()[0] for ln in f if ln.strip() and not ln.startswith("#")}
            self.assertEqual(pallets - set(decls.PALLETS) - {"System", "Balances", "Scheduler"}, set())


class BumpRun(unittest.TestCase):
    """tools/bump.sh on a synthetic subtensor commit, with a stand-in for docker."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-bump-run.")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.lock = os.path.join(self.tmp, "heavy.lock")
        self.docker_log = os.path.join(self.tmp, "docker.log")

    def git(self, cwd, *args):
        r = run(["git", "-c", "user.name=test", "-c", "user.email=test@localhost", "-c", "init.defaultBranch=main",
                 "-c", "commit.gpgsign=false", *args], cwd=cwd)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def make(self, hasher="Identity", upstream=UPSTREAM, runtime=None, ours=OURS, lock=None,
             mirror_rs=MIRROR_RS, mirror_txt=MIRROR_TXT, mirror_py=None):
        """The synthetic subtensor commit (its Cargo.lock `lock`, by default one with no package of its
        workspace; its mirrored function `mirror_rs`) and our repository (its Cargo.toml `ours`, its
        tools/bump/mirror.txt `mirror_txt`, and mirror.py, or a stand-in `mirror_py`); -> the commit id."""
        st = self.st = os.path.join(self.tmp, "subtensor")
        make_tree(st, hasher)
        write(os.path.join(st, "pallets/subtensor/src/coinbase/demo.rs"), mirror_rs)
        if runtime is not None:
            write(os.path.join(st, "runtime/src/lib.rs"), runtime)
        write(os.path.join(st, "Cargo.toml"), upstream)
        write(os.path.join(st, "Cargo.lock"), unused_lock([]) if lock is None else lock)
        for path, version in VENDOR.items():
            write(os.path.join(st, path, "Cargo.toml"), f'[package]\nname = "x"\nversion = "{version}"\n')
        self.git(st, "init", "-q")
        self.git(st, "add", "-A")
        self.git(st, "commit", "-q", "-m", "synthetic release")
        self.sha = self.git(st, "rev-parse", "HEAD")

        repo = self.repo = os.path.join(self.tmp, "repo")
        write(os.path.join(repo, "Cargo.toml"), ours)
        write(os.path.join(repo, "Cargo.lock"), unused_lock([]))
        os.makedirs(os.path.join(repo, "tools/bump"))
        shutil.copy(os.path.join(REPO, "tools/bump.sh"), os.path.join(repo, "tools/bump.sh"))
        for f in ("manifest.py", "decls.py", "mirror.py"):
            shutil.copy(os.path.join(BUMP, f), os.path.join(repo, "tools/bump", f))
        if mirror_py is not None:
            write(os.path.join(repo, "tools/bump/mirror.py"), mirror_py)
        write(os.path.join(repo, "tools/bump/mirror.txt"), mirror_txt)
        write(os.path.join(repo, "tools/fixture/seed-items.txt"), ITEMS)
        write(os.path.join(repo, "tools/fixture/counter-items.txt"), ITEMS)
        write(os.path.join(repo, "tests/fixtures/g1/decls.txt"), ITEMS)
        write(os.path.join(repo, "tests/fixtures/g1/decls-counters.txt"), ITEMS)
        write(os.path.join(repo, "tests/fixtures/g1/seed-1.json"), json.dumps({"spec_version": 497}))
        write(os.path.join(repo, "tests/run.sh"), STUB_RUN_SH)
        write(os.path.join(repo, "target/release/demo-replay"), FAKE_REPLAY_BIN, 0o755)
        self.docker = os.path.join(self.tmp, "fake-docker")
        write(self.docker, FAKE_DOCKER, 0o755)
        self.cargo_home = os.path.join(self.tmp, "cargo-home")
        os.makedirs(self.cargo_home, exist_ok=True)
        self.before = {f: sha(os.path.join(repo, f)) for f in ("Cargo.toml", "Cargo.lock")}
        self.wd = os.path.join(repo, "target/bump", self.sha[:12])
        return self.sha

    def env(self, lock="set", **extra):
        env = dict(os.environ, BUMP_DOCKER=self.docker, BUMP_CARGO_HOME=self.cargo_home,
                   FAKE_DOCKER_LOG=self.docker_log, **extra)
        for k in ("BUMP_LOCK", "FAKE_FETCH_FAIL", "FAKE_BUILD_FAIL", "FAKE_BIN_SPEC", "FAKE_BIN_MODE",
                  "FAKE_LOCK_UNUSED", "FAKE_LOCK_SED", "FAKE_BUILD_SLEEP", "FAKE_MARK", "FAKE_RUN_FAIL", "BUMP_UNTIL"):
            if k not in extra:
                env.pop(k, None)
        if lock == "set":
            env["BUMP_LOCK"] = self.lock
        elif lock == "empty":
            env["BUMP_LOCK"] = ""
        return env

    def cmd(self):
        return ["bash", os.path.join(self.repo, "tools/bump.sh"), self.sha, "--src", self.st, "--offline"]

    def bump(self, prefix=(), lock="set", **extra):
        r = subprocess.run([*prefix, *self.cmd()], capture_output=True, text=True, env=self.env(lock, **extra),
                           timeout=120)
        return r, r.stdout + r.stderr

    def interrupt(self, sig, group, sleep):
        """Start a bump whose build takes `sleep` seconds; once the build has started, send sig to
        the whole process group (as Ctrl-C does) or to the bump's shell alone."""
        mark = os.path.join(self.tmp, "build-started")
        p = subprocess.Popen(self.cmd(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             env=self.env(FAKE_BUILD_SLEEP=sleep, FAKE_MARK=mark), start_new_session=True,
                             preexec_fn=default_signals)
        try:
            deadline = time.monotonic() + 60
            while not os.path.exists(mark):
                self.assertIsNone(p.poll(), "the bump ended before its build started")
                self.assertLess(time.monotonic(), deadline, "the build did not start")
                time.sleep(0.05)
            sent = time.monotonic()
            if group:
                os.killpg(p.pid, sig)
            else:
                p.send_signal(sig)
            out, _ = p.communicate(timeout=60)
            return p.returncode, out, time.monotonic() - sent
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()

    def assert_interrupted(self, rc, out):
        self.assertEqual(rc, 1, out)
        self.assertIn("BUMP STOP at step e: interrupted", out)
        self.assertIn("BUMP NOTE Cargo.toml and Cargo.lock are restored, byte-equal to before the bump", out)
        self.assertNotIn("STEP e ok", out)
        with open(os.path.join(self.wd, "build.log")) as f:
            self.assertNotIn("BUMP", f.read())
        self.assert_unchanged()

    def calls(self):
        if not os.path.exists(self.docker_log):
            return []
        with open(self.docker_log) as f:
            return f.read().splitlines()

    def test_a_host_with_an_older_python_and_two_cores(self):
        self.make()
        r, out = self.bump(BUMP_UNTIL="d")
        self.assertEqual(r.returncode, 0, out)
        self.assertFalse([c for c in self.calls() if "manifest.py" in c])

        def manifest():  # the two synthetic releases have one content; a commit's id holds its time too
            with open(os.path.join(self.repo, "Cargo.toml"), encoding="utf-8") as f:
                return f.read().replace(self.sha, "COMMIT").replace(self.sha[:8], "COMMIT")

        toml = manifest()
        self.assertIn("COMMIT", toml)
        shutil.rmtree(self.repo), shutil.rmtree(self.st), os.remove(self.docker_log)
        self.make()
        old = os.path.join(self.tmp, "old-host")  # a python3 before 3.11 has no tomllib, and manifest.py ends at its import
        write(os.path.join(old, "python3"), f'#!/bin/sh\ncase "$*" in *tomllib*|*manifest.py*) exit 1 ;; esac\nexec {sys.executable} "$@"\n', 0o755)
        write(os.path.join(old, "nproc"), "#!/bin/sh\necho 2\n", 0o755)
        r, out = self.bump(BUMP_UNTIL="d", PATH=old + os.pathsep + os.environ["PATH"], REAL_PYTHON=sys.executable)
        self.assertEqual(r.returncode, 0, out)
        self.assertEqual(manifest(), toml)
        ran = [c for c in self.calls() if "manifest.py" in c]
        self.assertEqual([c.split("/manifest.py ")[1].split()[0] for c in ran], ["vendor-paths", "trial", "final", "unused", "forkcheck", "lockdiff"])
        self.assertTrue(all(c.startswith("run --rm --network none ") and f" -v {self.repo}:{self.repo} " in c for c in ran), ran)
        cargo = [c for c in self.calls() if " cargo " in c]
        self.assertTrue(cargo and all(" --cpus 2 " in c and " CARGO_BUILD_JOBS=2 " in c for c in cargo), cargo)

    def assert_unchanged(self):
        for f, h in self.before.items():
            self.assertEqual(sha(os.path.join(self.repo, f)), h, f)
            self.assertEqual(sha(os.path.join(self.wd, "before", f)), h, f"before/{f}")

    def test_a_changed_declaration_stops_before_any_file_changes(self):
        self.make("Twox64Concat")
        r, out = self.bump()
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("STEP a ok", out)
        self.assertIn("DECLS CHANGED SubtensorModule.Foo", out)
        self.assertIn("BUMP STOP at step b: storage declarations changed", out)
        for step in "bcdefgh":
            self.assertNotIn(f"STEP {step} ok", out)
        self.assertEqual(self.calls(), [])
        self.assertNotIn("restored", out)
        self.assert_unchanged()

    def test_a_declarations_input_error_is_not_reported_as_a_change(self):
        self.make(runtime=RUNTIME_RS.split("construct_runtime!")[0])
        r, out = self.bump()
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("BUMP STOP at step b: the declarations check could not finish (exit 2): it could not read "
                      "an input, or its parser met a source shape it does not know; check the declarations by "
                      "hand: DECLS ERROR no construct_runtime!", out)
        self.assertNotIn("declarations changed", out)
        self.assert_unchanged()

    def assert_stopped_at_b(self, r, out, said):
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("STEP a ok", out)
        self.assertIn("BUMP STOP at step b: " + said, out)
        for step in "bcdefgh":
            self.assertNotIn(f"STEP {step} ok", out)
        self.assertEqual(self.calls(), [])
        self.assertNotIn("restored", out)
        self.assert_unchanged()

    def test_a_changed_mirrored_function_stops_at_step_b_before_any_file_changes(self):
        self.make(mirror_rs=MIRROR_RS.replace("x / 2", "x / 3"))
        r, out = self.bump()
        self.assertRegex(out, r"MIRROR CHANGED pallets/subtensor/src/coinbase/demo\.rs Pallet::demo_rule "
                              + MIRROR_SHA + r" -> [0-9a-f]{12} \(ours: src/ff\.rs demo_rule\)")
        self.assert_stopped_at_b(r, out, "a subtensor function that our code rebuilds changed or is gone (lines above); "
                                         "read it against the new release, change our code to match, then run "
                                         f"tools/bump/mirror.py accept --tree {self.wd}/tree, before this release is used")

    def test_a_gone_mirrored_function_stops_at_step_b(self):
        self.make(mirror_rs=MIRROR_RS.replace("fn demo_rule", "fn demo_rule_v2"))
        r, out = self.bump()
        self.assertIn("MIRROR GONE pallets/subtensor/src/coinbase/demo.rs Pallet::demo_rule (ours: src/ff.rs demo_rule)", out)
        self.assert_stopped_at_b(r, out, "a subtensor function that our code rebuilds changed or is gone")

    def test_a_comment_or_layout_change_in_a_mirrored_function_passes_step_b(self):
        self.make(mirror_rs=MIRROR_RS.replace("// half of it", "// one half").replace("        let s =", "\n\n  let s ="))
        r, out = self.bump()
        self.assertRegex(out, r"STEP b ok \d+s: .*; mirrored functions: same 1 changed 0 gone 0 of 1\n")
        self.assertNotIn("MIRROR CHANGED", out)
        self.assertIn("STEP c ok", out)

    def test_a_mirror_list_it_cannot_read_stops_at_step_b(self):
        self.make(mirror_txt="pallets/subtensor/src/coinbase/demo.rs Pallet::demo_rule not-a-sha src/ff.rs demo_rule\n")
        r, out = self.bump()
        self.assert_stopped_at_b(r, out, "the mirrored-code check could not finish (exit 2): it could not read the list "
                                         "or a source, or its reader met a source shape it does not know; check the "
                                         "functions in tools/bump/mirror.txt by hand: MIRROR_SUMMARY NOT READ: ")

    def test_a_mirror_check_that_gives_no_summary_stops_at_step_b(self):
        self.make(mirror_py="import sys\nprint('MIRROR_SUMMARY NOT READ: x')\nsys.exit(0)\n")  # exit 0, no summary
        r, out = self.bump()
        self.assert_stopped_at_b(r, out, "the mirrored-code check gave no summary line (see ")

    def stopped_at_b_on_exit_0(self, summary):
        """Exit 0 of the check counts only with a summary of every listed function the same."""
        self.make(mirror_py=f"import sys\nprint('{summary}')\nsys.exit(0)\n")
        r, out = self.bump()
        self.assert_stopped_at_b(r, out, "the mirrored-code check gave exit 0 but its summary is not every function "
                                         "the same: " + summary)

    def test_a_mirror_check_with_exit_0_and_a_changed_function_stops_at_step_b(self):
        self.stopped_at_b_on_exit_0("MIRROR_SUMMARY same 0 changed 1 gone 0 of 1")

    def test_a_mirror_check_with_exit_0_and_a_gone_function_stops_at_step_b(self):
        self.stopped_at_b_on_exit_0("MIRROR_SUMMARY same 0 changed 0 gone 1 of 1")

    def test_a_mirror_check_with_exit_0_and_fewer_same_than_listed_stops_at_step_b(self):
        self.stopped_at_b_on_exit_0("MIRROR_SUMMARY same 0 changed 0 gone 0 of 1")

    def test_a_mirror_check_that_fails_before_its_result_stops_at_step_b(self):
        self.make(mirror_py="import sys\nprint('boom')\nsys.exit(1)\n")  # exit 1, no summary
        r, out = self.bump()
        self.assert_stopped_at_b(r, out, "the mirrored-code check failed before its result (exit 1): boom")

    def test_a_vendor_path_outside_subtensor_stops_at_step_a(self):
        self.make(upstream=UPSTREAM.replace('"vendor/w3f-bls"', '"../../outside"'))
        r, out = self.bump()
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("BUMP STOP at step a: cannot list the vendored patch crates of subtensor's Cargo.toml: "
                      "MANIFEST STOP patch entry crates-io.w3f-bls has the path '../../outside'", out)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "target", "outside")))
        self.assertEqual(self.calls(), [])
        self.assert_unchanged()

    def test_a_full_bump_runs_every_step_with_each_cargo_run_under_the_lock(self):
        self.make()
        r, out = self.bump()
        self.assertEqual(r.returncode, 0, out)
        steps = [ln.split()[1] for ln in out.splitlines() if ln.startswith("STEP ") and " ok " in ln]
        self.assertEqual(steps, list("abcdefgh"), out)
        calls = self.calls()
        self.assertEqual([c.rsplit(" nice -n 19 ionice -c3 ", 1)[1] for c in calls],
                         ["cargo fetch", "cargo fetch", "cargo build --release --locked --offline",
                          "cargo test --release --locked --offline"], calls)
        for c in calls:
            self.assertIn("--network none", c)
            self.assertIn("/cargo:ro", c)
            self.assertIn("--name coldev-p3-bump-", c)
        for log in ("trial-fetch.log", "lock-fetch.log", "build.log", "unit.log"):
            with open(os.path.join(self.wd, log)) as f:
                self.assertTrue(f.readline().startswith("LOCK_WAIT_S "), log)
        self.assertIn(f"lock: {self.lock})", out)
        self.assertIn("VERSION {\"spec_name\": \"node-subtensor\", \"spec_version\": 498}", out)
        self.assertIn("SPEC_CHANGED spec_version 497 -> 498", out)
        self.assertIn(f"--decls-from target/bump/{self.sha[:12]}/decls/tests/fixtures/g1\n", out)
        self.assertIn("  unchecked   8 lines not re-derived (their pallets' source is not in subtensor's tree): "
                      "Balances.TotalIssuance System.Number", out)
        self.assertIn("check the 8 UNCHECKED lines by hand", out)
        with open(os.path.join(self.repo, "Cargo.toml"), encoding="utf-8") as f:
            self.assertIn(f'rev = "{self.sha}"', f.read())
        for f, h in self.before.items():
            self.assertEqual(sha(os.path.join(self.wd, "before", f)), h, f"before/{f}")

    # ---- B3 D2: the target as a runtime spec number N = subtensor's official tag vN ----

    def bump_spec(self, n, src=True):
        cmd = ["bash", os.path.join(self.repo, "tools/bump.sh"), str(n)]
        if src:
            cmd += ["--src", self.st, "--offline"]
        r = subprocess.run(cmd, capture_output=True, text=True, env=self.env(), timeout=120)
        return r, r.stdout + r.stderr

    def assert_untouched(self):
        """Nothing of ours changed and no work folder was made: the stop came before step a's files."""
        self.assertEqual(self.calls(), [])
        self.assertFalse(os.path.exists(os.path.join(self.repo, "target", "bump")))
        for f, h in self.before.items():
            self.assertEqual(sha(os.path.join(self.repo, f)), h, f)

    def test_a_spec_number_with_its_tag_bumps_to_the_commit_of_the_tag(self):
        self.make()
        self.git(self.st, "tag", "-a", "v498", "-m", "spec 498")  # an annotated tag: its own object is not the commit
        self.assertNotEqual(self.git(self.st, "rev-parse", "v498"), self.sha)
        r, out = self.bump_spec(498)
        self.assertEqual(r.returncode, 0, out)
        self.assertIn(f"BUMP NOTE spec 498 = tag v498 = commit {self.sha}\n", out)
        self.assertIn(f" {OLD} -> {self.sha} (offline;", out)
        steps = [ln.split()[1] for ln in out.splitlines() if ln.startswith("STEP ") and " ok " in ln]
        self.assertEqual(steps, list("abcdefgh"), out)
        with open(os.path.join(self.repo, "Cargo.toml"), encoding="utf-8") as f:
            self.assertIn(f'rev = "{self.sha}"', f.read())

    def test_a_spec_number_with_no_tag_stops_at_once_and_changes_nothing(self):
        self.make()
        self.git(self.st, "tag", "v497")  # another spec's tag is not taken for 498
        self.git(self.st, "tag", "v4980")
        r, out = self.bump_spec(498)
        self.assertEqual((r.returncode, out),
                         (1, "BUMP STOP at step a: no tag v498 in subtensor; pass the commit instead\n"))
        self.assert_untouched()

    def test_a_tag_whose_runtime_says_another_spec_stops_at_step_a_before_any_file_of_ours(self):
        self.make()  # the synthetic runtime/src/lib.rs says spec_version 498
        self.git(self.st, "tag", "v502")
        r, out = self.bump_spec(502)
        self.assertEqual(r.returncode, 1, out)
        self.assertIn(f"BUMP NOTE spec 502 = tag v502 = commit {self.sha}\n", out)
        self.assertIn(f"BUMP STOP at step a: tag v502 is commit {self.sha[:12]}, whose runtime/src/lib.rs says "
                      "spec_version 498, not 502; pass the commit instead\n", out)
        self.assertNotIn("STEP a ok", out)
        self.assertEqual(self.calls(), [])
        self.assertNotIn("restored", out)
        self.assert_unchanged()

    def test_without_src_the_tag_is_listed_from_the_repo_our_cargo_toml_names(self):
        """No network: our Cargo.toml names the synthetic subtensor by its local path, so git ls-remote
        reads it. An annotated tag gives its commit (the ^{} line), and a missing tag is the same stop."""
        st = os.path.join(self.tmp, "subtensor")
        line = f'node-subtensor-runtime = {{ git = "{ST}"'
        self.assertEqual(OURS.count(line), 1)
        self.make(ours=OURS.replace(line, f'node-subtensor-runtime = {{ git = "{st}"'))
        r, out = self.bump_spec(499, src=False)
        self.assertEqual((r.returncode, out),
                         (1, "BUMP STOP at step a: no tag v499 in subtensor; pass the commit instead\n"))
        self.assert_untouched()
        self.git(self.st, "tag", "-a", "v498", "-m", "spec 498")
        r, out = self.bump_spec(498, src=False)
        self.assertIn(f"BUMP NOTE spec 498 = tag v498 = commit {self.sha}\n", out)
        self.assertNotIn("no tag", out)

    # ---- a crate we vendor (vendor/<name>/VENDORED.md with its "lock source:" line) ----

    def make_vendored(self, sources=(SBM_SRC,), note=f"lock source: {SBM_SRC}\n"):
        """make() where subtensor's Cargo.lock holds one package safe-bigmath per entry of sources (None:
        a path crate, no source line), and our tree vendors it: a [patch] of ours above the marker and
        vendor/safe-bigmath/ with a VENDORED.md that holds `note`."""
        lock = unused_lock([])
        for s in sources:
            lock += '\n[[package]]\nname = "safe-bigmath"\nversion = "0.4.2"\n' + (f'source = "{s}"\n' if s else "")
        self.assertEqual(OURS.count(MARKER_HEAD), 1)
        self.make(ours=OURS.replace(MARKER_HEAD, SBM_PATCH + MARKER_HEAD), lock=lock)
        write(os.path.join(self.repo, "vendor/safe-bigmath/Cargo.toml"), '[package]\nname = "safe-bigmath"\nversion = "0.4.2"\n')
        write(os.path.join(self.repo, "vendor/safe-bigmath/VENDORED.md"), "# vendor/safe-bigmath\n\n" + note)

    def assert_vendor_stop(self, text):
        r, out = self.bump()
        self.assertEqual(r.returncode, 1, out)
        self.assertIn(f"BUMP STOP at step a: {text}\n", out)
        self.assertNotIn("STEP a ok", out)
        self.assertNotIn("BUMP NOTE vendored", out)
        self.assertEqual(self.calls(), [])
        self.assert_unchanged()

    def test_a_vendored_crate_at_subtensors_source_is_named_kept_and_seen_by_the_trial(self):
        self.make_vendored()
        r, out = self.bump()
        self.assertEqual(r.returncode, 0, out)
        steps = [ln.split()[1] for ln in out.splitlines() if ln.startswith("STEP ") and " ok " in ln]
        self.assertEqual(steps, list("abcdefgh"), out)
        self.assertIn(f"BUMP NOTE vendored safe-bigmath: subtensor's Cargo.lock source = {SBM_SRC} "
                      "(= vendor/safe-bigmath/VENDORED.md)\n", out)
        link = os.path.join(self.wd, "trial", "vendor")
        self.assertEqual(os.readlink(link), "../../../../vendor")
        self.assertEqual(os.path.realpath(link), os.path.realpath(os.path.join(self.repo, "vendor")))
        with open(os.path.join(self.repo, "Cargo.toml"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn(SBM_PATCH + f"# ---- subtensor/Cargo.toml (rev {self.sha[:8]}) [patch]", text)
        with open(os.path.join(self.wd, "trial", "Cargo.toml"), encoding="utf-8") as f:
            self.assertIn(SBM_PATCH, f.read())

    def test_without_a_vendor_folder_there_is_no_note_and_no_link(self):
        self.make()
        r, out = self.bump()
        self.assertEqual(r.returncode, 0, out)
        self.assertNotIn("vendored", out)
        self.assertFalse(os.path.lexists(os.path.join(self.wd, "trial", "vendor")))

    def test_a_vendored_crate_that_subtensor_takes_from_another_source_stops_at_step_a(self):
        moved = SBM_SRC.replace("c" * 40, "d" * 40)
        self.make_vendored(sources=(moved,))
        self.assert_vendor_stop(f"subtensor's Cargo.lock at {self.sha[:12]} takes safe-bigmath from {moved}, but "
                                f"vendor/safe-bigmath is {SBM_SRC} (vendor/safe-bigmath/VENDORED.md): vendor that "
                                "source there (or take the [patch] out), then run again")

    def test_a_vendored_crate_that_subtensor_dropped_stops_at_step_a(self):
        self.make_vendored(sources=())
        self.assert_vendor_stop(f"subtensor's Cargo.lock at {self.sha[:12]} has no package safe-bigmath any more: "
                                "take vendor/safe-bigmath and its [patch] out of our tree, then run again")

    def test_two_packages_of_a_vendored_name_stop_at_step_a(self):
        self.make_vendored(sources=(SBM_SRC, None))
        self.assert_vendor_stop(f"subtensor's Cargo.lock at {self.sha[:12]} has 2 packages named safe-bigmath; "
                                "vendor/safe-bigmath stands for one source: check it by hand")

    def test_a_vendored_md_without_one_lock_source_line_stops_at_step_a(self):
        self.make_vendored(note=f"lock source: {SBM_SRC}\nlock source: {SBM_SRC}\n")
        self.assert_vendor_stop("vendor/safe-bigmath/VENDORED.md needs exactly one line \"lock source: <source>\" "
                                "(the source subtensor's Cargo.lock gives safe-bigmath)")

    def test_pairs_of_an_older_and_of_the_new_spec_run_golden_with_the_new_binary(self):
        """The newest pair's spec decides: a pair at 497 beside one at 498 is no spec change for a
        runtime of spec 498, so tests/run.sh gets the new binary (tests/golden.sh replays the 497
        pair with NATIVE_NODE_SPEC) and no record command is printed."""
        self.make()
        write(os.path.join(self.repo, "tests/fixtures/g2/seed-2.json"), json.dumps({"spec_version": 498}))
        r, out = self.bump()
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("spec_version 498 (golden pairs at 497 498)", out)
        self.assertNotIn("SPEC_CHANGED", out)
        self.assertNotIn("RECORD ", out)
        self.assertIn("skipped: spec_version unchanged (498), the golden pairs still apply", out)
        self.assertIn("golden run with the new binary", out)
        self.assertIn("spec_version 498 -> 498", out)

    def test_a_failure_after_the_rewrite_restores_both_files(self):
        self.make()
        for env, step, why in (
                (dict(FAKE_FETCH_FAIL="1"), "d", "cargo could not resolve the new manifest"),
                (dict(FAKE_FETCH_FAIL="quiet"), "d", "/lock-fetch.log: its log is empty"),
                (dict(FAKE_LOCK_UNUSED="1"), "d", "the new Cargo.lock still lists unused patch entries: 1 "),
                (dict(FAKE_BUILD_FAIL="1"), "e", "the build failed"),
                (dict(FAKE_BIN_SPEC="497"), "e", "the binary's runtime is spec_version 497, but"),
                (dict(FAKE_BIN_MODE="long", FAKE_BIN_SPEC="497"), "e", "the binary's runtime is spec_version 497, but"),
                (dict(FAKE_BIN_MODE="fail"), "e", "the binary's version subcommand failed (exit 1): error: the "
                                                  "runtime version could not be read (stand-in)"),
                (dict(FAKE_BIN_MODE="usagever"), "e", "the binary's version subcommand failed (exit 2): usage: "
                                                      "step <seed.json> <label> <outdir> | version"),
                (dict(FAKE_BIN_MODE="nospec"), "e", "the binary's version subcommand printed no spec_version on "
                                                    "its first line: {}"),
                (dict(FAKE_RUN_FAIL="1"), "f", "tests/run.sh failed")):
            with self.subTest(env=env, step=step):
                r, out = self.bump(**env)
                self.assertEqual(r.returncode, 1, out)
                stops = [ln for ln in out.splitlines() if ln.startswith("BUMP STOP")]
                self.assertEqual(len(stops), 1, out)
                self.assertTrue(stops[0].startswith(f"BUMP STOP at step {step}: "), stops[0])
                self.assertIn(why, stops[0])
                self.assertFalse(stops[0].rstrip().endswith(":"), stops[0])
                self.assertIn("STEP c ok", out)
                self.assertIn("BUMP NOTE Cargo.toml and Cargo.lock are restored, byte-equal to before the bump", out)
                self.assert_unchanged()

    def test_the_fork_pin_moves_with_the_rev_and_the_fork_check_passes(self):
        """B3 fork pin: our pin on subtensor's fork stays true at the new commit (step c), and after the lock
        step the runtime uses the fork in our lock as in subtensor's (step d)."""
        self.make(upstream=UP_FORK, ours=ours_fork(), lock=UP_LOCK_FORK)
        r, out = self.bump()
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("FORK_PIN pallet-multisig =41.0.0-subtensor\n", out)
        step_d = [ln for ln in out.splitlines() if ln.startswith("STEP d ok ")]
        self.assertEqual(len(step_d), 1, out)
        self.assertIn("; FORKCHECK forks=1 edges=1 misses=0 pallet-multisig=41.0.0-subtensor; ", step_d[0])
        with open(os.path.join(self.repo, "Cargo.toml"), encoding="utf-8") as f:
            self.assertIn(f'pallet-multisig = {{ git = "{ST}", rev = "{self.sha}", version = "=41.0.0-subtensor", '
                          "default-features = false }\n", f.read())

    def test_a_lock_that_leaves_subtensors_fork_stops_at_step_d_before_the_build_and_restores(self):
        """A package that uses a -subtensor fork in subtensor's lock but another version of it in ours
        stops the bump after the lock step, with one ERROR STOP BUMP_FORK_PIN line, before any build."""
        self.make(upstream=UP_FORK, ours=ours_fork(), lock=UP_LOCK_FORK)
        r, out = self.bump(FAKE_LOCK_SED='s/"pallet-multisig 41.0.0-subtensor"/"pallet-multisig 41.0.0"/')
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("FORKCHECK MISS node-subtensor-runtime -> pallet-multisig 41.0.0, the fork is 41.0.0-subtensor\n"
                      "ERROR STOP BUMP_FORK_PIN pallet-multisig: pin pallet-multisig to the fork version in Cargo.toml, "
                      "then rerun tools/bump.sh\n", out)
        stops = [ln for ln in out.splitlines() if ln.startswith("BUMP STOP")]
        self.assertEqual(len(stops), 1, out)
        self.assertTrue(stops[0].startswith("BUMP STOP at step d: cargo took another version than subtensor's fork of: "
                                            "pallet-multisig (see "), stops[0])
        self.assertTrue(stops[0].endswith(f"/target/bump/{self.sha[:12]}/forkcheck.log)"), stops[0])
        self.assertNotIn("STEP d ok", out)
        self.assertEqual([c.rsplit(" nice -n 19 ionice -c3 ", 1)[1] for c in self.calls()], ["cargo fetch", "cargo fetch"])
        self.assertIn("BUMP NOTE Cargo.toml and Cargo.lock are restored, byte-equal to before the bump", out)
        self.assert_unchanged()

    def test_a_closed_output_stops_before_anything_changes(self):
        """Started with its standard output closed, the bump has no copy of it for a stop line, so it
        stops at once with exit 2 and changes nothing (a run that went on would fail at step e)."""
        self.make()
        r, out = self.bump(prefix=("bash", "-c", 'exec "$@" >&-', "_"), FAKE_BUILD_FAIL="1")
        self.assertEqual(r.returncode, 2, out)
        stops = [ln for ln in r.stderr.splitlines() if "BUMP STOP" in ln]
        self.assertEqual(stops, ["BUMP STOP at step a: the bump's standard output is closed; nothing was changed"],
                         r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertFalse(os.path.exists(os.path.join(self.repo, "target/bump")), out)
        for f, h in self.before.items():
            self.assertEqual(sha(os.path.join(self.repo, f)), h, f)

    def test_a_reader_that_quits_mid_run_leaves_the_files_as_they_were(self):
        """`tools/bump.sh | <a reader that quits>`: the bump's next write finds no reader. It stops
        there with exit 1 and puts both files back; its stop line goes to standard error."""
        self.make()
        for after in ("start", "b", "c", "d"):
            marker = "BUMP start" if after == "start" else f"STEP {after} ok"
            with self.subTest(reader_quits_after=marker):
                err = os.path.join(self.tmp, f"stderr-{after}")
                with open(err, "w") as ef:
                    p = subprocess.Popen(self.cmd(), stdout=subprocess.PIPE, stderr=ef, text=True,
                                         env=self.env(FAKE_BUILD_SLEEP="1"))
                    try:
                        seen = []
                        for line in p.stdout:
                            seen.append(line)
                            if line.startswith(marker):
                                break
                        p.stdout.close()
                        rc = p.wait(timeout=120)
                    finally:
                        if p.poll() is None:
                            p.kill()
                            p.wait()
                with open(err) as f:
                    text = f.read()
                self.assertTrue(seen and seen[-1].startswith(marker), "".join(seen))
                self.assertEqual(rc, 1, text)
                if after == "start":
                    # Quit before any step: the stop comes early (no file changed yet, nothing to restore).
                    self.assertRegex(text, r"BUMP STOP at step [a-h]: its output has no reader any more \(the "
                                           r"command reading it quit\)\n")
                    for f, h in self.before.items():
                        self.assertEqual(sha(os.path.join(self.repo, f)), h, f)
                    continue
                self.assertRegex(text, r"BUMP STOP at step [c-h]: its output has no reader any more \(the command "
                                       r"reading it quit\)\n")
                self.assertIn("BUMP NOTE Cargo.toml and Cargo.lock are restored, byte-equal to before the bump", text)
                self.assert_unchanged()

    def test_a_reader_that_quits_after_the_summary_leaves_the_finished_bump(self):
        """`tools/bump.sh | head`: a reader that quits right after the BUMP_SUMMARY line saw a finished
        bump, and it stays finished: exit 0, no stop, the new Cargo.toml kept, and the rest of the
        summary on standard error. A slow sha256sum (a stand-in) makes the reader quit before the
        next line is written."""
        self.make()
        slow = os.path.join(self.tmp, "slow-bin")
        write(os.path.join(slow, "sha256sum"), SLOW_SHA256SUM.format(real=shutil.which("sha256sum")), 0o755)
        env = self.env()
        env["PATH"] = slow + os.pathsep + env["PATH"]
        err = os.path.join(self.tmp, "stderr-summary")
        with open(err, "w") as ef:
            p = subprocess.Popen(self.cmd(), stdout=subprocess.PIPE, stderr=ef, text=True, env=env)
            try:
                seen = []
                for line in p.stdout:
                    seen.append(line)
                    if line.startswith("BUMP_SUMMARY"):
                        break
                p.stdout.close()
                rc = p.wait(timeout=120)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
        with open(err) as f:
            text = f.read()
        self.assertTrue(seen and seen[-1].startswith("BUMP_SUMMARY"), "".join(seen))
        self.assertEqual(rc, 0, text)
        self.assertNotIn("BUMP STOP", text)
        self.assertNotIn("restored", text)
        self.assertRegex(text, r"(?m)^  Cargo\.toml  [0-9a-f]{12} -> [0-9a-f]{12}, ")
        self.assertIn("  left        review git diff Cargo.toml Cargo.lock and commit them", text)
        with open(os.path.join(self.repo, "Cargo.toml"), encoding="utf-8") as f:
            self.assertIn(f'rev = "{self.sha}"', f.read())
        for f, h in self.before.items():
            self.assertEqual(sha(os.path.join(self.wd, "before", f)), h, f"before/{f}")

    def test_a_second_signal_during_the_restore_is_ignored_until_both_files_are_back(self):
        """A failed build stops the bump and starts the restore. A slow cp (a stand-in) holds the copy
        of Cargo.lock while a second signal comes: a TERM to the bump's shell alone, or a Ctrl-C to
        the whole process group. Neither stops the restore half way: both files are back, exit 1,
        one stop line."""
        self.make()
        slow = os.path.join(self.tmp, "slow-bin")
        write(os.path.join(slow, "cp"), SLOW_CP.format(real=shutil.which("cp")), 0o755)
        mark = os.path.join(self.tmp, "restore-started")
        for sig, group in ((signal.SIGTERM, False), (signal.SIGINT, True)):
            with self.subTest(signal=sig.name, to_the_group=group):
                if os.path.exists(mark):
                    os.unlink(mark)
                env = self.env(FAKE_BUILD_FAIL="1")
                env.update(PATH=slow + os.pathsep + env["PATH"], SLOW_CP_MARK=mark)
                p = subprocess.Popen(self.cmd(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     env=env, start_new_session=True, preexec_fn=default_signals)
                try:
                    deadline = time.monotonic() + 60
                    while not os.path.exists(mark):
                        self.assertIsNone(p.poll(), "the bump ended before its restore started")
                        self.assertLess(time.monotonic(), deadline, "the restore did not start")
                        time.sleep(0.02)
                    if group:
                        os.killpg(p.pid, sig)
                    else:
                        p.send_signal(sig)
                    out, _ = p.communicate(timeout=60)
                finally:
                    if p.poll() is None:
                        os.killpg(p.pid, signal.SIGKILL)
                        p.wait()
                self.assertEqual(p.returncode, 1, out)
                stops = [ln for ln in out.splitlines() if ln.startswith("BUMP STOP")]
                self.assertEqual(len(stops), 1, out)
                self.assertTrue(stops[0].startswith("BUMP STOP at step e: the build failed"), stops[0])
                self.assertIn("BUMP NOTE Cargo.toml and Cargo.lock are restored, byte-equal to before the bump", out)
                self.assert_unchanged()

    def test_a_closed_error_output_still_restores_after_a_failure(self):
        """A closed standard error is not detected at the start (bash takes descriptor 2 for the
        script file); a failure past step c still puts both files back, its stop line on stdout."""
        self.make()
        r, out = self.bump(prefix=("bash", "-c", 'exec "$@" 2>&-', "_"), FAKE_BUILD_FAIL="1")
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("BUMP STOP at step e: the build failed", r.stdout)
        self.assertIn("BUMP NOTE Cargo.toml and Cargo.lock are restored, byte-equal to before the bump", r.stdout)
        self.assert_unchanged()

    def test_a_later_run_never_overwrites_the_copies_from_before(self):
        self.make()
        r, out = self.bump(FAKE_BUILD_FAIL="1")
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("error: could not compile (stand-in)", out)
        self.assert_unchanged()
        with open(os.path.join(self.repo, "Cargo.toml"), "a", encoding="utf-8") as f:
            f.write("# edited after the failed bump\n")
        edited = sha(os.path.join(self.repo, "Cargo.toml"))
        r, out = self.bump()
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("BUMP STOP at step a: " + self.wd + "/before/ holds the Cargo.toml and Cargo.lock from an "
                      "earlier bump to this commit, and ours differ from them: they changed since", out)
        self.assertEqual(sha(os.path.join(self.repo, "Cargo.toml")), edited)
        self.assertEqual(sha(os.path.join(self.wd, "before", "Cargo.toml")), self.before["Cargo.toml"])
        shutil.copy(os.path.join(self.wd, "before", "Cargo.toml"), os.path.join(self.repo, "Cargo.toml"))
        r, out = self.bump()
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("BUMP NOTE kept " + self.wd + "/before/ from an earlier run", out)

    def test_what_an_earlier_run_left_moves_aside_and_nothing_is_removed(self):
        """No removal: a later run moves what the earlier run left into ONE new folder
        earlier-<time>-<pid>/ and removes nothing; before/ and the folders moved aside before stay where they are."""
        self.make()
        r, out = self.bump(FAKE_BUILD_FAIL="1")
        self.assertEqual(r.returncode, 1, out)
        # A file the bump does not know (a person's note) moves aside with the rest: not lost, not left mixed in.
        write(os.path.join(self.wd, "note-of-a-person.txt"), "kept\n")
        first = sorted(n for n in os.listdir(self.wd) if n != "before")
        self.assertIn("note-of-a-person.txt", first)
        with open(os.path.join(self.wd, "build.log"), encoding="utf-8") as f:
            build_log = f.read()
        r, out = self.bump(FAKE_BUILD_FAIL="1")
        self.assertEqual(r.returncode, 1, out)
        self.assertFalse(os.path.exists(os.path.join(self.wd, "note-of-a-person.txt")))
        aside = [n for n in os.listdir(self.wd) if n.startswith("earlier-")]
        self.assertEqual(len(aside), 1, os.listdir(self.wd))
        with open(os.path.join(self.wd, aside[0], "note-of-a-person.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "kept\n")
        self.assertIn(f"BUMP NOTE moved what an earlier run left in {self.wd} aside into {self.wd}/{aside[0]} "
                      "(nothing removed)", out)
        self.assertEqual(sorted(os.listdir(os.path.join(self.wd, aside[0]))), first)
        with open(os.path.join(self.wd, aside[0], "build.log"), encoding="utf-8") as f:
            self.assertEqual(f.read(), build_log)
        r, out = self.bump()
        self.assertEqual(r.returncode, 0, out)
        later = sorted(n for n in os.listdir(self.wd) if n.startswith("earlier-"))
        self.assertEqual(len(later), 2, later)
        self.assertIn(aside[0], later)
        self.assertEqual(sorted(os.listdir(os.path.join(self.wd, aside[0]))), first)
        for f, h in self.before.items():
            self.assertEqual(sha(os.path.join(self.wd, "before", f)), h, f"before/{f}")

    def test_bump_until_e_stops_after_the_build_with_the_new_files_in_place(self):
        """B3 K3: BUMP_UNTIL=e ends the bump after the build, exit 0: the new Cargo.toml and Cargo.lock stay in
        place (no restore) and no test runs."""
        self.make()
        r, out = self.bump(BUMP_UNTIL="e")
        self.assertEqual(r.returncode, 0, out)
        steps = [ln.split()[1] for ln in out.splitlines() if ln.startswith("STEP ") and " ok " in ln]
        self.assertEqual(steps, list("abcde"), out)
        self.assertIn(f"BUMP_UNTIL e: stopped by request; commit {self.sha} spec_version ", out)
        self.assertEqual([c.rsplit(" nice -n 19 ionice -c3 ", 1)[1] for c in self.calls()],
                         ["cargo fetch", "cargo fetch", "cargo build --release --locked --offline"])
        with open(os.path.join(self.repo, "Cargo.toml"), encoding="utf-8") as f:
            self.assertIn(f'rev = "{self.sha}"', f.read())
        self.assertNotEqual(sha(os.path.join(self.repo, "Cargo.lock")), self.before["Cargo.lock"])

    def test_a_later_run_stops_when_only_the_lock_file_differs(self):
        self.make()
        r, out = self.bump(FAKE_BUILD_FAIL="1")
        self.assertEqual(r.returncode, 1, out)
        self.assert_unchanged()
        with open(os.path.join(self.repo, "Cargo.lock"), "a", encoding="utf-8") as f:
            f.write("# edited after the failed bump\n")
        edited = sha(os.path.join(self.repo, "Cargo.lock"))
        r, out = self.bump()
        self.assertEqual(r.returncode, 1, out)
        self.assertIn("BUMP STOP at step a: " + self.wd + "/before/ holds the Cargo.toml and Cargo.lock", out)
        self.assertEqual(sha(os.path.join(self.repo, "Cargo.lock")), edited)
        self.assertEqual(sha(os.path.join(self.wd, "before", "Cargo.lock")), self.before["Cargo.lock"])

    def test_ctrl_c_mid_step_restores_and_reports_on_the_terminal(self):
        self.make()
        rc, out, _ = self.interrupt(signal.SIGINT, group=True, sleep="30")
        self.assert_interrupted(rc, out)

    def test_a_term_to_the_shell_alone_waits_for_the_running_step(self):
        self.make()
        rc, out, waited = self.interrupt(signal.SIGTERM, group=False, sleep="3")
        self.assert_interrupted(rc, out)
        self.assertGreater(waited, 2.0)

    def test_an_empty_lock_setting_takes_no_lock_and_an_older_binary_is_noted(self):
        self.make()
        home = os.path.join(self.tmp, "home")
        write(os.path.join(home, "coldev/.heavy.lock"), "")
        r, out = self.bump(lock="empty", HOME=home, FAKE_BIN_MODE="absent")
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("(offline; lock: none)", out)
        self.assertIn("VERSION absent (the binary has no version subcommand; skipped)", out)
        for log in ("trial-fetch.log", "lock-fetch.log", "build.log", "unit.log"):
            with open(os.path.join(self.wd, log)) as f:
                self.assertNotIn("LOCK_WAIT_S", f.read(), log)

    def test_a_lock_held_elsewhere_is_waited_for(self):
        """While another process holds the lock, the bump waits for its turn; so it does when it
        inherited an open file on the lock that holds no lock (that is not a lock the caller holds)."""
        self.make()
        for prefix in ((), ("bash", "-c", 'exec 7< "$0"; exec "$@"', self.lock)):
            with self.subTest(inherited_file=bool(prefix)):
                for f in ("Cargo.toml", "Cargo.lock"):
                    if os.path.exists(os.path.join(self.wd, "before", f)):
                        shutil.copy(os.path.join(self.wd, "before", f), os.path.join(self.repo, f))
                mark = os.path.join(self.tmp, "lock-taken")
                if os.path.exists(mark):
                    os.remove(mark)
                holder = subprocess.Popen(["flock", self.lock, "sh", "-c", 'touch "$0"; sleep 5', mark])
                try:
                    deadline = time.monotonic() + 30
                    while not os.path.exists(mark):
                        self.assertLess(time.monotonic(), deadline, "the holder did not take the lock")
                        time.sleep(0.05)
                    r, out = self.bump(prefix=prefix)
                finally:
                    holder.wait(timeout=60)
                self.assertEqual(r.returncode, 0, out)
                self.assertNotIn("this bump runs under", out)
                with open(os.path.join(self.wd, "trial-fetch.log")) as f:
                    first = f.readline().split()
                self.assertEqual(first[0], "LOCK_WAIT_S", first)
                self.assertGreaterEqual(int(first[1]), 1, first)

    def test_the_default_lock_and_a_lock_the_caller_holds(self):
        self.make()
        home = os.path.join(self.tmp, "home")
        write(os.path.join(home, "coldev/.heavy.lock"), "")
        r, out = self.bump(lock="unset", HOME=home)
        self.assertEqual(r.returncode, 0, out)
        self.assertIn(f"lock: {home}/coldev/.heavy.lock)", out)
        with open(os.path.join(self.wd, "build.log")) as f:
            self.assertTrue(f.readline().startswith("LOCK_WAIT_S "))
        shutil.copy(os.path.join(self.wd, "before", "Cargo.toml"), os.path.join(self.repo, "Cargo.toml"))
        shutil.copy(os.path.join(self.wd, "before", "Cargo.lock"), os.path.join(self.repo, "Cargo.lock"))
        r, out = self.bump(lock="unset", HOME=os.path.join(self.tmp, "no-home"))
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("lock: none)", out)
        shutil.copy(os.path.join(self.wd, "before", "Cargo.toml"), os.path.join(self.repo, "Cargo.toml"))
        shutil.copy(os.path.join(self.wd, "before", "Cargo.lock"), os.path.join(self.repo, "Cargo.lock"))
        # Under `flock <lock> tools/bump.sh`, waiting for the same lock again would never end.
        r, out = self.bump(prefix=("flock", "-w", "10", self.lock))
        self.assertEqual(r.returncode, 0, out)
        self.assertIn(f"BUMP NOTE this bump runs under {self.lock} already", out)
        with open(os.path.join(self.wd, "build.log")) as f:
            self.assertFalse(f.readline().startswith("LOCK_WAIT_S "))


FAKE_RECORDER = """#!/usr/bin/env python3
# Stands in for tools/fixture/record_seed.py: no network; writes a small recording.
import json, os, sys
a = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(" ".join(a) + "\\n")
if "--plan" in a:
    print("PLAN fake"); sys.exit(0)
out, block = a[a.index("--out") + 1], int(a[a.index("--block") + 1])
with open(out, "w") as f:
    json.dump({"block": block, "spec_version": 498, "status": "OK", "kv": {}}, f)
if "--seal" in a:
    os.chmod(out, 0)
print(f"FIXTURE OK block={block}")
"""

FAKE_BIN = """#!/bin/sh
# Stands in for the replay binary: `version`, and `step <seed> <label> <outdir>`, which notes
# whether the child was sealed and prints the AUTHOR line (FAKE_AUTHOR_LINE replaces it).
if [ "$1" = version ]; then echo '{"spec_name": "node-subtensor", "spec_version": 498}'; exit 0; fi
[ "$1" = step ] || exit 2
dir=$(dirname "$2")
state=open
for c in "$dir"/child-*.json; do [ "$(stat -c %a "$c")" = 0 ] && state=sealed; done
printf '{"label": "%s", "child_at_step": "%s"}\\n' "$3" "$state" > "$4/candidate-$3.json"
echo "${FAKE_AUTHOR_LINE-AUTHOR resolves=true is_stand_in=true block_number=501}"
"""

FAKE_VERIFY = """#!/usr/bin/env python3
# Stands in for tools/verify/verify.py: notes its --spec, reads the child (it must be readable
# now) and passes.
import json, os, sys
a = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write("verify " + " ".join(a[:2] if a[:1] == ["--spec"] else ["no-spec"]) + "\\n")
if a[:1] == ["--spec"]:
    a = a[2:]
seed, cand, child = a[:3]
json.load(open(child))
b = json.load(open(seed))["block"]
print(f"PAIR B={b} 3 of 3 subnets bit-equal on the 13 counters (emit set 3, drained 0)")
"""


class RecordGolden(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="test-bump-record.")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.root, "tools/bump"))
        shutil.copy(os.path.join(BUMP, "record-golden.sh"), os.path.join(self.root, "tools/bump"))
        shutil.copytree(os.path.join(REPO, "tools/fixture"), os.path.join(self.root, "tools/fixture"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        os.makedirs(os.path.join(self.root, "tests/fixtures"))
        shutil.copy(os.path.join(REPO, "tests/golden.sh"), os.path.join(self.root, "tests/golden.sh"))
        # The decls a bump re-derived: the fixtures' files with other source positions.
        self.decls = os.path.join(self.tmp, "rederived")
        for f in ("decls.txt", "decls-counters.txt"):
            with open(os.path.join(REPO, "tests/fixtures/golden601a", f), encoding="utf-8") as src:
                write(os.path.join(self.decls, f), src.read() + "# re-derived at the new commit\n")
        self.script = os.path.join(self.root, "tools/bump/record-golden.sh")
        self.fakes = {}
        for name, body in (("recorder", FAKE_RECORDER), ("bin", FAKE_BIN), ("verify", FAKE_VERIFY)):
            self.fakes[name] = os.path.join(self.tmp, f"fake-{name}")
            write(self.fakes[name], body, 0o755)
        self.log = os.path.join(self.tmp, "recorder.log")
        self.env = dict(os.environ, FAKE_LOG=self.log,
                        RECORD_GOLDEN_RECORDER=f"{sys.executable} -I -B {self.fakes['recorder']}",
                        RECORD_GOLDEN_VERIFY=f"{sys.executable} -I -B {self.fakes['verify']}")

    def record(self, *args):
        return run(["bash", self.script, "--url", "http://node.invalid:9944", "--block", "500", "--bin",
                    self.fakes["bin"], *args], env=self.env)

    def test_no_url_is_a_usage_error(self):
        r = run(["bash", self.script, "--block", "100", "--bin", "/bin/true", "--decls-from", self.decls])
        self.assertEqual(r.returncode, 2)
        self.assertIn("--url is required: there is no default node", r.stderr)
        self.assertEqual(os.listdir(os.path.join(self.root, "tests/fixtures")), [])

    def test_no_decls_dir_is_a_usage_error(self):
        r = self.record("--name", "golden3")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("--decls-from is required", r.stderr)
        self.assertEqual(os.listdir(os.path.join(self.root, "tests/fixtures")), [])
        self.assertFalse(os.path.exists(self.log))

    def test_plan_prints_the_steps_and_reaches_no_node(self):
        r = run(["bash", self.script, "--url", "http://node.invalid:9944", "--block", "100", "--plan"])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for n in range(1, 7):
            self.assertIn(f"PLAN {n} ", r.stdout)
        self.assertEqual(r.stdout.count("PLAN decls="), 2, r.stdout)
        self.assertIn("PLAN no node was reached", r.stdout)
        self.assertNotIn("node.invalid", r.stdout)
        self.assertEqual(os.listdir(os.path.join(self.root, "tests/fixtures")), [])

    def test_records_seals_replays_checks_and_pins(self):
        r = self.record("--name", "golden3", "--decls-from", self.decls)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(self.log) as f:
            calls = f.read().splitlines()
        self.assertEqual(len(calls), 3, calls)
        self.assertIn("--url http://node.invalid:9944 --items", calls[0])
        self.assertIn("seed-items.txt --block 500 ", calls[0])
        self.assertIn("counter-items.txt --no-accounts --block 501 ", calls[1])
        self.assertTrue(calls[1].endswith("--seal"))
        self.assertEqual(calls[2], "verify --spec 498")
        cand = '{"label": "golden3", "child_at_step": "sealed"}\n'
        pin = hashlib.sha256(cand.encode()).hexdigest()[:12]
        line = f"golden3|500|{pin}|PAIR B=500 3 of 3 subnets bit-equal on the 13 counters (emit set 3, drained 0)"
        self.assertIn(f"PINNED {line}", r.stdout)
        with open(os.path.join(self.root, "tests/golden.sh"), encoding="utf-8") as f:
            golden = f.read()
        with open(os.path.join(REPO, "tests/golden.sh"), encoding="utf-8") as f:
            before = f.read()
        self.assertEqual(golden, before.replace('drained 1)"\n\ntotal=0', f'drained 1)\n{line}"\n\ntotal=0', 1))
        fx = os.path.join(self.root, "tests/fixtures/golden3")
        self.assertEqual(sorted(os.listdir(fx)), ["child-501.json", "decls-counters.txt", "decls.txt", "seed-500.json"])
        for f in ("decls.txt", "decls-counters.txt"):
            self.assertEqual(sha(os.path.join(fx, f)), sha(os.path.join(self.decls, f)), f)
        self.assertTrue(os.stat(os.path.join(fx, "child-501.json")).st_mode & stat.S_IRUSR)
        r2 = self.record("--name", "golden3", "--decls-from", self.decls)
        self.assertEqual(r2.returncode, 1)
        self.assertIn("exists already", r2.stdout)

    def test_a_pinned_name_is_matched_as_text(self):
        for name in ("golden601a", "golden601b", "golden601c"):
            with self.subTest(name=name):
                r = self.record("--name", name, "--decls-from", self.decls)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(f"RECORD_GOLDEN STOP: {name} is pinned in tests/golden.sh already", r.stdout)
        self.assertFalse(os.path.exists(self.log))
        # A dot in the name is a dot, not "any character": golden601. matches no pinned name.
        r = self.record("--name", "golden601.", "--decls-from", self.decls)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PINNED golden601.|500|", r.stdout)

    def test_a_replay_whose_author_is_not_the_stand_in_stops_before_the_pin(self):
        # the AUTHOR line must read exactly "resolves=true is_stand_in=true" at B+1, else step 4 stops.
        with open(os.path.join(self.root, "tests/golden.sh"), encoding="utf-8") as f:
            before = f.read()
        for name, line in (("golden4", "AUTHOR resolves=true is_stand_in=false block_number=501"),
                           ("golden5", "AUTHOR resolves=false is_stand_in=false block_number=501"),
                           ("golden6", "AUTHOR resolves=true is_stand_in=Some(true) block_number=501"),
                           ("golden7", "AUTHOR resolves=true is_stand_in=true block_number=500"),
                           ("golden8", "")):
            with self.subTest(line=line):
                env = dict(self.env, FAKE_AUTHOR_LINE=line)
                r = run(["bash", self.script, "--url", "http://node.invalid:9944", "--block", "500", "--bin",
                         self.fakes["bin"], "--name", name, "--decls-from", self.decls], env=env)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("RECORD_GOLDEN STOP at step 4: the replay's AUTHOR line is not "
                              "\"AUTHOR resolves=true is_stand_in=true block_number=501\"", r.stdout)
                self.assertNotIn("PINNED", r.stdout)
                self.assertNotIn("candidate frozen", r.stdout)
        with open(os.path.join(self.root, "tests/golden.sh"), encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        # The same fake with the stand-in's line pins as before.
        r = self.record("--name", "golden9", "--decls-from", self.decls)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("PINNED golden9|500|", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
