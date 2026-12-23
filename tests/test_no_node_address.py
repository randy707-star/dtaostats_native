"""No node address in any tracked file.

Every file that `git ls-files` lists is read and fails the test if it holds:
  - a ws or wss URL (any host);
  - an http or https URL whose host is not in ALLOWED_HOSTS (userinfo is skipped: the host is
    what follows the last @);
  - one of NAMES (a public node domain, and the name of the main network), in any case.
Exceptions, each with its reason, and nothing broader:
  - FIXTURE_ENDPOINT: in a .json file under tests/fixtures/, the value of the top-level
    "endpoint" key records where the fixture was read. The file is parsed (a duplicate key
    anywhere cancels the exception) and only that one key is dropped before the scan. Its value
    must be one of FIXTURE_ENDPOINTS: the main network's public entrypoint, where the first
    fixtures were read, or FIXTURE_PLACEHOLDER, which stands for a node this repository does not
    name. Any other value is a finding, which does not print the value.
  - SUBMIT_WORK_LINE: submit_work.py is an upstream file that must stay byte-identical; the
    default of its --network option names a network, not an address. That one exact line, once,
    is left out of the name check; URLs are still checked on it, and the rest of the file is
    checked in full.
  - HOST_DEFAULT: the block loop's default node URL, the node's RPC port on the Docker host by the
    name host.docker.internal (a ws URL). That exact URL is allowed once in each of HOST_DEFAULT_FILES
    (tools/loop/config.py, docker-compose.yml, README.md) and nowhere else. A second copy, another
    port, host or scheme, or the URL in any other file is a finding.
  - PUBLIC_HOSTS_LINE: tools/loop/config.py names the main network's public domain in one
    constant, written out in one line, so that the loop can slow its requests when pointed at a
    host under it (it is never a default). That one exact line, once, in that one file, is left out
    of the name check; it is pinned here by its sha256, so this file does not name the domain. URLs
    are still checked on it. A second copy, any change to the line, or the line in any other file is
    a finding.
  - VENDOR_HOSTS: vendor/safe-bigmath/, where a tree has it, is an upstream crate kept byte for byte (its
    VENDORED.md); its README.md and Cargo.toml link the crate's package, docs and badge pages. Those
    three hosts are allowed in files under VENDOR_DIR only. There, ws URLs, NAMES and every other host
    are still findings, and in any other file the three hosts are findings as before.
  - MIRROR_COPIES (R6): tests/fixtures/mirror-v602/ holds upstream subtensor v602 files kept byte
    for byte; the bump tool's mirrored-code check reads them (tests/test_bump.py pins each by its git
    blob id). Upstream comments there may name the main network. A file under MIRROR_DIR whose git
    blob id (git_blob_id: as git hash-object; all 40 hex) is the one pinned below for its path is left
    out of the name check only; ws and http(s) URLs are still checked on it. Any other bytes, a pinned copy at another path, or a file outside
    MIRROR_DIR is checked in full.
The self-tests build a temp git repo with planted addresses and show that the check fails on
each one, and that the exceptions reach no further than stated.

Run: python3 -I -B tests/test_no_node_address.py (tests/run.sh runs it under unshare -rn).
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

# The patterns are assembled from parts so that this file does not match itself.
SEP = ":" + "//"
ALLOWED_HOSTS = {"github.com", "json-schema.org", "coldev.local", "node.invalid", "node.example", "[::1]"}
NAMES = ("opentensor" + ".ai", "fin" + "ney")
WS_URL = re.compile(r"\bwss?" + SEP, re.I)
HTTP_URL = re.compile(r"\bhttps?" + SEP + r"([^\s/?#\"'<>\\`(),;{}|]*)", re.I)
NAME_RE = re.compile("|".join(re.escape(n) for n in NAMES), re.I)

FIXTURE_DIR = "tests/fixtures/"
SUBMIT_WORK = "submit_work.py"
SUBMIT_WORK_LINE = '    parser.add_argument("--network", default="' + NAMES[1] + '", help="Subtensor network")'
HOST_DEFAULT_FILES = ("tools/loop/config.py", "docker-compose.yml", "README.md")
HOST_DEFAULT = "ws" + SEP + "host.docker.internal:9944"
HOST_DEFAULT_RE = re.compile(re.escape(HOST_DEFAULT) + r"(?![0-9A-Za-z.:/@_-])")  # exactly, not a prefix
PUBLIC_HOSTS_FILE = "tools/loop/config.py"
PUBLIC_HOSTS_LINE_SHA256 = "6146baedfc21e3df97ba03b515e192a1d7a372863047d3f9f2f02f6d99f7e2f2"
VENDOR_DIR = "vendor/safe-bigmath/"
VENDOR_HOSTS = frozenset({"crates.io", "docs.rs", "img.shields.io"})
MIRROR_DIR = "tests/fixtures/mirror-v602/"
MIRROR_COPIES = {  # path under MIRROR_DIR: the git blob id of the whole file
    # upstream v602 byte copy
    "pallets/subtensor/src/coinbase/block_step.rs": "e8428199d4ba33eb3f79bbf24ea28e524a3961af",
    # upstream v602 byte copy
    "pallets/subtensor/src/coinbase/credited_flow.rs": "f4d174f9191cb9929738338fb7c01acb54d9dd59",
    # upstream v602 byte copy
    "pallets/subtensor/src/coinbase/pool_liquidity_tax.rs": "1b640543b79351a3415d0b5416f7dd266d3eab6f",
    # upstream v602 byte copy
    "pallets/subtensor/src/coinbase/run_coinbase.rs": "2e04b18f2bb93ff1be953b58e8e122798b61ccdf",
    # upstream v602 byte copy
    "pallets/subtensor/src/coinbase/subnet_emissions.rs": "98fab2e08a60743511230025e5fd09cd13e33b06",
    # upstream v602 byte copy
    "pallets/subtensor/src/rpc_info/flow_info.rs": "61ea0bad774ef76b8f4e12fee51fb05396c14894",
    # upstream v602 byte copy
    "pallets/subtensor/src/staking/claim_root.rs": "93ec0fc653811c6469ad06ae1d491301d3e982b1",
    # upstream v602 byte copy
    "pallets/subtensor/src/staking/stake_utils.rs": "f7b01bc0a9661046e96737276ed56c764a6f7650",
    # upstream v602 byte copy
    "pallets/subtensor/src/subnets/gamma.rs": "380676918c9a77b2db4f90f43fc1d5b0d4356bce",
}
FIXTURE_PLACEHOLDER = "archive-node-redacted"
OWN_NODE = "own-node"  # what tools/bump/record-golden.sh writes: a block read from your own node
FIXTURE_ENDPOINTS = frozenset({"https" + SEP + "entrypoint-" + NAMES[1] + "." + NAMES[0] + ":443", FIXTURE_PLACEHOLDER, OWN_NODE})


def line_sha256(line):
    return hashlib.sha256(line.rstrip("\r").encode("utf-8", "surrogateescape")).hexdigest()


def git_blob_id(data):
    """The id git hash-object gives these bytes: sha1 of "blob <size>" NUL and the bytes."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def url_host(authority):
    """The host of a URL authority: after the last @, without the port; [v6] keeps its brackets."""
    host = authority.rsplit("@", 1)[-1]
    if host.startswith("["):
        host = host[:host.find("]") + 1] if "]" in host else host
    else:
        host = host.split(":", 1)[0]
    return host.rstrip(".").lower()


def fixture_text(data):
    """FIXTURE_ENDPOINT: (the parsed file without its top-level "endpoint" key, as text, and True
    when that key held a value that is not in FIXTURE_ENDPOINTS); (None, False) if the file is not
    one JSON object with no duplicate key (then the raw text is scanned)."""
    dup = []

    def pairs(items):
        keys = [k for k, _ in items]
        if len(keys) != len(set(keys)):
            dup.append(True)
        return dict(items)

    try:
        doc = json.loads(data.decode("utf-8"), object_pairs_hook=pairs)
    except ValueError:
        return None, False
    if dup or not isinstance(doc, dict):
        return None, False
    bad = "endpoint" in doc and doc["endpoint"] not in FIXTURE_ENDPOINTS
    doc.pop("endpoint", None)
    return json.dumps(doc, ensure_ascii=False, indent=0), bad


def findings_in(path, data, mirror_copies=None):
    """Every node address in one tracked file, as 'path:line: what'. mirror_copies (default
    MIRROR_COPIES) is the pin list of the mirror exception; only the self-tests pass another."""
    mirror_copies = MIRROR_COPIES if mirror_copies is None else mirror_copies
    text, where, bad_endpoint = None, path, False
    if path.startswith(FIXTURE_DIR) and path.endswith(".json"):
        text, bad_endpoint = fixture_text(data)
        if text is not None:  # line numbers below count lines of the re-serialized file
            where = f"{path} (parsed, top-level endpoint dropped)"
    if text is None:
        text = data.decode("utf-8", "replace")
    lines = text.split("\n")
    name_lines = list(enumerate(lines, 1))
    if path == SUBMIT_WORK:
        exempt = next((i for i, ln in name_lines if ln.rstrip("\r") == SUBMIT_WORK_LINE), None)
        name_lines = [(i, ln) for i, ln in name_lines if i != exempt]
    if path == PUBLIC_HOSTS_FILE:
        exempt = next((i for i, ln in name_lines if line_sha256(ln) == PUBLIC_HOSTS_LINE_SHA256), None)
        name_lines = [(i, ln) for i, ln in name_lines if i != exempt]
    if path.startswith(MIRROR_DIR) and mirror_copies.get(path[len(MIRROR_DIR):]) == git_blob_id(data):
        name_lines = []  # MIRROR_COPIES: a pinned upstream byte copy, left out of the name check only
    out = []
    if bad_endpoint:
        out.append(f"{path}: the top-level endpoint is not the public entrypoint, {FIXTURE_PLACEHOLDER!r} or {OWN_NODE!r}")
    default_left = 1 if path in HOST_DEFAULT_FILES else 0
    allowed = ALLOWED_HOSTS | VENDOR_HOSTS if path.startswith(VENDOR_DIR) else ALLOWED_HOSTS
    for i, ln in enumerate(lines, 1):
        for m in WS_URL.finditer(ln):
            if default_left and HOST_DEFAULT_RE.match(ln, m.start()):
                default_left = 0
                continue
            out.append(f"{where}:{i}: ws/wss URL")
        for m in HTTP_URL.finditer(ln):
            host = url_host(m.group(1))
            if host not in allowed:
                out.append(f"{where}:{i}: http(s) URL to host {host!r} (not allowed)")
    for i, ln in name_lines:
        for m in NAME_RE.finditer(ln):
            out.append(f"{where}:{i}: the string {m.group()!r}")
    return out


def scan_repo(root):
    """(number of tracked files, findings) for the git work tree at root."""
    p = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True, check=True)
    paths = [x.decode() for x in p.stdout.split(b"\0") if x]
    out = []
    for path in paths:
        with open(os.path.join(root, path), "rb") as f:
            out.extend(findings_in(path, f.read()))
    return len(paths), out


def check_repo(test, root):
    """The check itself: at least one tracked file, and no finding."""
    n, found = scan_repo(root)
    test.assertGreater(n, 0, "git ls-files listed no file")
    test.assertEqual(found, [], "node address in a tracked file:\n" + "\n".join(found))


class NoNodeAddress(unittest.TestCase):
    def test_tracked_files_hold_no_node_address(self):
        check_repo(self, REPO)


class SelfTest(unittest.TestCase):
    """Planted addresses in a temp git repo (never in this repo's files)."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="node-address-test-")
        subprocess.run(["git", "init", "-q", self.root], check=True, capture_output=True)
        self.put("README.md", "clean\n")

    def tearDown(self):
        shutil.rmtree(self.root)

    def put(self, path, text, track=True):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)
        if track:
            subprocess.run(["git", "-C", self.root, "add", path], check=True, capture_output=True)

    def put_bytes(self, path, data):
        """put for exact bytes (a byte copy keeps its blob id on every host)."""
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)
        subprocess.run(["git", "-C", self.root, "add", path], check=True, capture_output=True)

    def found(self):
        return scan_repo(self.root)[1]

    def assert_check_fails(self, expect):
        with self.assertRaises(AssertionError) as ctx:
            check_repo(self, self.root)
        self.assertIn(expect, str(ctx.exception))

    def test_clean_repo_passes(self):
        check_repo(self, self.root)

    def test_planted_ws_url_fails(self):
        self.put("tools/x.py", 'URL = "ws' + "s" + SEP + 'node.example:443"\n')
        self.assert_check_fails("tools/x.py:1: ws/wss URL")

    def test_planted_http_host_fails(self):
        for i, url in enumerate(("https" + SEP + "rpc.chain-node.org:443", "http" + SEP + "10.0.0.7:9944/",
                                 "HTTP" + SEP + "Archive.Example.Net", "https" + SEP + "github.com.evil.org/x")):
            with self.subTest(url=url):
                self.put(f"src/f{i}.rs", f"// {url}\n")
                self.assert_check_fails(f"src/f{i}.rs:1: http(s) URL to host")

    def test_userinfo_does_not_hide_the_host(self):
        self.put("a.toml", 'u = "https' + SEP + 'github.com@node-7.chain.org/"\n')
        self.assert_check_fails("host 'node-7.chain.org'")

    def test_planted_names_fail(self):
        self.put("doc.txt", "see " + NAMES[0].upper() + "\n")
        self.put("cfg.json", '{"network": "' + NAMES[1].capitalize() + '"}\n')
        found = self.found()
        self.assertEqual(len(found), 2, found)

    def test_allowed_hosts_pass(self):
        lines = [f"https{SEP}{h}/x" for h in sorted(ALLOWED_HOSTS)] + [f"http{SEP}[::1]:9944", f"https{SEP}u:p@node.example:443"]
        self.put("ok.md", "\n".join(lines) + "\n")
        check_repo(self, self.root)

    def test_vendor_hosts_pass_under_the_vendor_folder_only(self):
        lines = "".join(f"[x](https{SEP}{h}/safe-bigmath)\n" for h in sorted(VENDOR_HOSTS))
        self.put(VENDOR_DIR + "README.md", lines)
        self.put(VENDOR_DIR + "src/lib.rs", lines)
        check_repo(self, self.root)
        for path in ("README.md", "vendor/other/README.md", "vendor/safe-bigmath-x/README.md"):
            with self.subTest(path=path):
                self.put(path, lines)
                found = self.found()
                self.assertEqual(len(found), len(VENDOR_HOSTS), found)
                self.assertTrue(all(f.startswith(path + ":") and "http(s) URL to host" in f for f in found), found)
                self.put(path, "clean\n")

    def test_under_the_vendor_folder_other_hosts_ws_urls_and_names_still_fail(self):
        self.put(VENDOR_DIR + "Cargo.toml", 'repository = "https' + SEP + 'rpc.chain-node.org/x"\n'
                 + 'node = "ws' + SEP + 'node.example:9944"\n' + "# " + NAMES[1] + "\n")
        found = self.found()
        self.assertEqual(found, [VENDOR_DIR + "Cargo.toml:1: http(s) URL to host 'rpc.chain-node.org' (not allowed)",
                                 VENDOR_DIR + "Cargo.toml:2: ws/wss URL",
                                 VENDOR_DIR + "Cargo.toml:3: the string " + repr(NAMES[1])])

    def test_untracked_file_is_not_read(self):
        self.put("scratch.txt", "ws" + SEP + "x\n", track=False)
        check_repo(self, self.root)

    def test_fixture_endpoint_dropped_only_at_top_level(self):
        for i, allowed in enumerate(sorted(FIXTURE_ENDPOINTS)):
            self.put(f"tests/fixtures/g/seed{i}.json", json.dumps({"endpoint": allowed, "kv": {}}))
        check_repo(self, self.root)
        addr = "ws" + "s" + SEP + "node-1.chain.org:443"
        self.put("tests/fixtures/g/nested.json", json.dumps({"meta": {"endpoint": addr}}))
        self.assert_check_fails("tests/fixtures/g/nested.json")

    def test_fixture_endpoint_must_be_an_allowed_value(self):
        for i, value in enumerate(("ws" + "s" + SEP + "node-1.chain.org:443", "my-archive.example:9944",
                                   FIXTURE_PLACEHOLDER + " ", OWN_NODE + ":9944", "", None)):
            with self.subTest(i=i):
                self.put("tests/fixtures/g/seed.json", json.dumps({"endpoint": value, "kv": {}}))
                found = self.found()
                self.assertEqual(found, ["tests/fixtures/g/seed.json: the top-level endpoint is not the public "
                                         f"entrypoint, {FIXTURE_PLACEHOLDER!r} or {OWN_NODE!r}"])
        self.put("tests/fixtures/g/seed.json", json.dumps({"kv": {}}))  # no endpoint key: nothing to check
        check_repo(self, self.root)

    def test_fixture_exception_needs_the_fixture_path_and_json(self):
        addr = "wss" + SEP + "node-1.chain.org:443"
        self.put("tests/seed.json", json.dumps({"endpoint": addr}))
        self.put("tests/fixtures/g/seed.txt", json.dumps({"endpoint": addr}))
        found = self.found()
        self.assertEqual(sorted(f.split(":")[0] for f in found), ["tests/fixtures/g/seed.txt", "tests/seed.json"])

    def test_fixture_with_duplicate_key_loses_the_exception(self):
        addr = "wss" + SEP + "node-1.chain.org:443"
        self.put("tests/fixtures/g/dup.json", '{"endpoint": "' + addr + '", "endpoint": "x"}')
        self.assert_check_fails("tests/fixtures/g/dup.json:1: ws/wss URL")

    def test_submit_work_exception_is_one_exact_line(self):
        self.put(SUBMIT_WORK, "import argparse\n" + SUBMIT_WORK_LINE + "\n")
        check_repo(self, self.root)
        self.put(SUBMIT_WORK, SUBMIT_WORK_LINE + "\n" + SUBMIT_WORK_LINE + "\n")
        self.assert_check_fails(f"{SUBMIT_WORK}:2: the string")
        self.put(SUBMIT_WORK, SUBMIT_WORK_LINE + "\n# https" + SEP + "node-2.chain.org\n")
        self.assert_check_fails(f"{SUBMIT_WORK}:2: http(s) URL")
        self.put("tools/submit_work.py", SUBMIT_WORK_LINE + "\n")
        self.assert_check_fails("tools/submit_work.py:1: the string")

    def test_the_host_default_is_allowed_once_in_each_of_its_files(self):
        line = 'DEFAULT_NODE_URL = "' + HOST_DEFAULT + '"\n'
        for path in HOST_DEFAULT_FILES:
            self.put(path, "# settings\n" + line)
        check_repo(self, self.root)
        self.put(HOST_DEFAULT_FILES[0], line + line)
        self.assert_check_fails(HOST_DEFAULT_FILES[0] + ":2: ws/wss URL")
        for other in (HOST_DEFAULT + "5", HOST_DEFAULT.replace("9944", "9945"), HOST_DEFAULT.replace("host.", "hostx."),
                      HOST_DEFAULT.replace("ws", "wss", 1), HOST_DEFAULT + "/x", HOST_DEFAULT.upper()):
            with self.subTest(other=other):
                self.put(HOST_DEFAULT_FILES[0], 'DEFAULT_NODE_URL = "' + other + '"\n')
                self.assert_check_fails(HOST_DEFAULT_FILES[0] + ":1: ws/wss URL")
        self.put(HOST_DEFAULT_FILES[0], line)
        self.put(HOST_DEFAULT_FILES[1], "x: " + HOST_DEFAULT + " " + HOST_DEFAULT + "\n")
        self.assert_check_fails(HOST_DEFAULT_FILES[1] + ":1: ws/wss URL")
        self.put(HOST_DEFAULT_FILES[1], line)
        self.put("tools/loop/loop.py", line)
        self.assert_check_fails("tools/loop/loop.py:1: ws/wss URL")

    def public_hosts_line(self):
        """The pinned line, read from this repo's own config.py (this file does not hold it)."""
        with open(os.path.join(REPO, PUBLIC_HOSTS_FILE)) as f:
            hits = [ln for ln in f.read().split("\n") if line_sha256(ln) == PUBLIC_HOSTS_LINE_SHA256]
        self.assertEqual(len(hits), 1)
        self.assertEqual(len(NAME_RE.findall(hits[0])), 1)  # the domain once
        return hits[0] + "\n"

    def test_the_public_hosts_line_is_allowed_once_in_its_one_file(self):
        line = self.public_hosts_line()
        self.put(PUBLIC_HOSTS_FILE, "# settings\n" + line)
        check_repo(self, self.root)
        self.put(PUBLIC_HOSTS_FILE, line + line)
        found = self.found()
        self.assertEqual(sorted({f.split(": the string")[0] for f in found}), [PUBLIC_HOSTS_FILE + ":2"])
        self.assertEqual(len(found), 1)
        for changed in (line.replace(" = ", "  = "), line.replace('"', "'"), "# " + line):
            with self.subTest(changed=line_sha256(changed)[:12]):
                self.put(PUBLIC_HOSTS_FILE, changed)
                self.assert_check_fails(PUBLIC_HOSTS_FILE + ":1: the string")
        self.put(PUBLIC_HOSTS_FILE, line + "# also " + NAMES[1] + "\n")
        self.assertEqual(self.found(), [PUBLIC_HOSTS_FILE + ":2: the string " + repr(NAMES[1])])
        self.put(PUBLIC_HOSTS_FILE, line)
        self.put("tools/loop/loop.py", line)
        self.assert_check_fails("tools/loop/loop.py:1: the string")

    def mirror_copies(self):
        """The pinned byte copies, read from this repo's own fixtures, each checked against its pin."""
        out = {}
        for rel, blob in sorted(MIRROR_COPIES.items()):
            with open(os.path.join(REPO, MIRROR_DIR, rel), "rb") as f:
                data = f.read()
            self.assertEqual(git_blob_id(data), blob, rel)
            out[rel] = data
        self.assertEqual(len(out), 9)
        return out

    def test_mirror_copies_skip_the_name_check_only_at_their_pinned_bytes_and_path(self):
        copies = self.mirror_copies()
        for rel, data in copies.items():
            self.put_bytes(MIRROR_DIR + rel, data)
        check_repo(self, self.root)
        named = [rel for rel, data in copies.items() if NAME_RE.search(data.decode("utf-8", "replace"))]
        self.assertTrue(named, "no pinned copy names the network, so this test would show nothing")
        rel = named[0]
        data = copies[rel]
        hits = len(NAME_RE.findall(data.decode("utf-8", "replace")))
        # a name in a tracked file outside MIRROR_DIR
        self.put("src/notes.rs", "// " + NAMES[1] + "\n")
        self.assertEqual(self.found(), ["src/notes.rs:1: the string " + repr(NAMES[1])])
        self.put("src/notes.rs", "plain\n")
        check_repo(self, self.root)
        # one byte changed: no longer the pinned copy, so each name in it is a finding
        changed = data[:-1] + (b" " if data[-1:] != b" " else b"\n")
        self.put_bytes(MIRROR_DIR + rel, changed)
        found = self.found()
        self.assertEqual(len(found), hits, found)
        self.assertTrue(all(f.startswith(MIRROR_DIR + rel + ":") and ": the string " in f for f in found), found)
        self.put_bytes(MIRROR_DIR + rel, data)
        check_repo(self, self.root)
        # the pinned bytes at another path: under MIRROR_DIR, beside it, or outside the fixtures
        other = next(r for r in sorted(copies) if r != rel)
        for path in (MIRROR_DIR + other + ".copy", MIRROR_DIR.rstrip("/") + "x/" + rel, "src/" + rel.rsplit("/", 1)[-1]):
            with self.subTest(path=path):
                self.put_bytes(path, data)
                found = self.found()
                self.assertEqual(len(found), hits, found)
                self.assertTrue(all(f.startswith(path + ":") for f in found), found)
                self.put_bytes(path, b"plain\n")
        self.put_bytes(MIRROR_DIR + other, data)  # one copy's bytes at another copy's path
        found = self.found()
        self.assertEqual(len(found), hits, found)
        self.assertTrue(all(f.startswith(MIRROR_DIR + other + ":") for f in found), found)

    def test_a_pinned_mirror_copy_still_fails_on_ws_and_http_urls(self):
        rel = "pallets/x.rs"
        data = ("// " + NAMES[1] + " drifted\n// see https" + SEP + "rpc.chain-node.org/x\n"
                + 'let u = "ws' + SEP + 'node.example:9944";\n').encode()
        pins = {rel: git_blob_id(data)}
        urls = [MIRROR_DIR + rel + ":2: http(s) URL to host 'rpc.chain-node.org' (not allowed)",
                MIRROR_DIR + rel + ":3: ws/wss URL"]
        self.assertEqual(findings_in(MIRROR_DIR + rel, data, pins), urls)
        self.assertEqual(findings_in(MIRROR_DIR + rel, data), urls + [MIRROR_DIR + rel + ":1: the string " + repr(NAMES[1])])


if __name__ == "__main__":
    unittest.main()
