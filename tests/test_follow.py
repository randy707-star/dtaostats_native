"""Tests of tools/loop/follow.py: whole finalized blocks run through a program that asks for the state it needs.

No node and no build here: the node is a table of answers, the program a short script that asks each kind of
question once. The program's own side (the state made of asked-for nodes, its root) has its tests in src/follow.rs.
Run: unshare -rn python3 -I -B -m unittest discover -s tests -p test_follow.py
"""
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools", "loop"))
import follow  # noqa: E402

with open(os.path.join(HERE, "fixtures", "header-9783850.json"), encoding="utf-8") as _f:
    REAL = json.load(_f)  # a header of the main network, as the node gives it, and the block's hash

PROGRAM = """#!{python}
import json, sys
if sys.argv[1] == "version":
    print(json.dumps({{"spec_version": {spec}}}))
    sys.exit()
def ask(q):
    print(json.dumps(q), flush=True)
    return json.loads(sys.stdin.readline())
seen = []
while True:
    b = ask({{"block": None}})
    if b is None:
        break
    seen += [b, ask({{"proof": ["0x01"]}}), ask({{"first": "0x01", "after": None}}), ask({{"values": ["0x02", "0x01"]}}),
             ask({{"child": "0xcc", "proof": ["0x01"]}}), ask({{"child": "0xcc", "first": "0x01", "after": "0x0102"}}),
             ask({{"child": "0xcc", "values": ["0x01"]}})]
    same = b["number"] != {wrong}
    ask({{"done": {{"block": b["number"], "same": same, "extrinsics": len(b["extrinsics"]), "values_written": 2,
                  "values_differ": 0 if same else 1, "own_state": len(seen) > 7, "ms": 5}}}})
json.dump(seen, open({seen!r}, "w"))
sys.exit({code})
"""


class FakeNode:
    """Blocks 7 to 9 at runtime 602; every state answer names the block it was asked at."""

    def __init__(self, url):
        self.url, self.head = url, 6  # the first question for the head finds the node's address

    def post(self, body):
        q = json.loads(body)
        return 200, json.dumps({"jsonrpc": "2.0", "id": q["id"], "result": self.result(q["method"], *q["params"])}).encode()

    def result(self, method, *p):
        if method == "chain_getFinalizedHead":
            self.head += 1
            return "0x" + str(self.head).zfill(64)
        if method == "chain_getBlockHash":
            return f"hash{p[0]}"
        if method == "state_getRuntimeVersion":
            return {"specVersion": 602}
        if method == "chain_getHeader":
            return dict(REAL["header"], number=hex(int(p[0][4:])), stateRoot="0x" + p[0][4:].zfill(64))
        if method == "chain_getBlock":
            return {"block": {"header": self.result("chain_getHeader", p[0]), "extrinsics": ["0xaa", "0xbb"]}}
        if method == "state_queryStorageAt":  # a node may give the keys in another order
            return [{"changes": [["0x01", p[1]], ["0x02", None]]}]
        if method == "childstate_getStorageEntries":
            return [f"{p[0]} {p[2]}"]
        if method == "childstate_getKeysPaged":
            return []
        return {"state_getReadProof": {"proof": [p[-1]]}, "state_getChildReadProof": {"proof": [f"{p[0]} {p[-1]}"]},
                "state_getKeysPaged": [p[-1]]}[method]


class Encoding(unittest.TestCase):
    def test_a_header_of_the_main_network_gives_the_hash_of_its_block(self):
        raw = follow.header_bytes(REAL["header"])
        self.assertEqual("0x" + hashlib.blake2b(raw, digest_size=32).hexdigest(), REAL["hash"])

    def test_compact_numbers(self):
        for n, scale in ((0, "00"), (63, "fc"), (64, "0101"), (16383, "fdff"), (16384, "02000100"),
                         ((1 << 30) - 1, "feffffff"), (1 << 30, "0300000040"), ((1 << 64) - 1, "13" + "ff" * 8)):
            self.assertEqual(follow.compact(n).hex(), scale, n)


class Run(unittest.TestCase):
    def follow(self, *args, wrong=0, code=0, spec=602, node=FakeNode, env=()):
        with tempfile.TemporaryDirectory() as tmp:
            program, seen, out = os.path.join(tmp, "program"), os.path.join(tmp, "seen.json"), io.StringIO()
            with open(program, "w", encoding="utf-8") as f:
                f.write(PROGRAM.format(python=sys.executable, wrong=wrong, seen=seen, code=code, spec=spec))
            os.chmod(program, 0o755)
            with mock.patch.object(follow.seeder, "HttpTransport", node), mock.patch.object(follow.time, "sleep"), \
                    contextlib.redirect_stdout(out):
                rc = follow.main(args, {"BIN": program, **dict(env)})
            answers = None
            if os.path.exists(seen):
                with open(seen, encoding="utf-8") as f:
                    answers = json.load(f)
            return rc, out.getvalue().splitlines(), answers

    def test_each_question_is_answered_from_its_own_block(self):
        rc, lines, seen = self.follow("--from", "8", "--blocks", "2")
        self.assertEqual(rc, 0, lines)
        self.assertEqual(lines[:2], [
            "block=8 same=yes extrinsics=2 values_written=2 values_differ=0 own_state=no ms=5",
            "block=9 same=yes extrinsics=2 values_written=2 values_differ=0 own_state=yes ms=5"])
        self.assertEqual(lines[2], "blocks=2 same=2 values_written=4")
        block, *answers = seen[:7]
        self.assertEqual((block["number"], block["parent_state_root"], block["extrinsics"]),
                         (8, "0x" + "7".zfill(64), ["0xaa", "0xbb"]))
        # the state before the block for what it reads, the state after it for the values it wrote
        self.assertEqual(answers, [["hash7"], "hash7", [None, "hash8"], ["0xcc hash7"], None, ["0xcc hash8"]])

    def test_without_a_start_it_begins_at_the_newest_finalized_block_and_waits_for_the_next(self):
        rc, lines, _ = self.follow("--blocks", "2")
        self.assertEqual((rc, [ln.split()[0] for ln in lines]), (0, ["block=8", "block=9", "blocks=2"]))

    def test_a_negative_start_counts_back_from_the_newest_block(self):
        rc, lines, _ = self.follow("--from", "-1", "--blocks", "2")
        self.assertEqual((rc, [ln.split()[0] for ln in lines]), (0, ["block=7", "block=8", "blocks=2"]))

    def test_a_block_that_differs_is_exit_1_and_says_what(self):
        rc, lines, _ = self.follow("--from", "8", "--blocks", "2", wrong=9, code=1)
        self.assertEqual(rc, 1)
        self.assertTrue(lines[1].startswith("block=9 same=NO extrinsics=2 values_written=2 values_differ=1 "), lines)
        self.assertEqual(json.loads(lines[2])["block"], 9)
        self.assertEqual(lines[3], "blocks=2 same=1 values_written=4")

    def test_a_program_that_fails_is_exit_1(self):
        self.assertEqual(self.follow("--from", "8", "--blocks", "1", code=3)[0], 1)

    def test_a_block_of_another_runtime_is_exit_3_and_nothing_is_compared(self):
        rc, lines, _ = self.follow("--from", "8", "--blocks", "1", spec=603)
        self.assertEqual((rc, lines), (3, ["follow: the chain ran block 8 with runtime 602, this program holds 603"]))

    def test_a_loopback_address_is_tried_on_the_docker_host_too(self):
        class OnTheHost(FakeNode):
            def post(self, body):
                if follow.config.HOST_GATEWAY not in self.url:
                    raise follow.seeder.NodeUnreachable("no answer")
                return super().post(body)

        rc, lines, _ = self.follow("--blocks", "1", node=OnTheHost, env={"NODE_URL": "0:9944"})
        self.assertEqual((rc, lines[-1]), (0, "blocks=1 same=1 values_written=2"))

    def test_a_node_that_refuses_is_exit_1_with_one_line(self):
        class Refuses(FakeNode):
            def post(self, body):
                return 429, b""

        rc, lines, _ = self.follow("--blocks", "1", node=Refuses)
        self.assertEqual((rc, len(lines)), (1, 1))
        self.assertIn("429", lines[0])


if __name__ == "__main__":
    unittest.main()
