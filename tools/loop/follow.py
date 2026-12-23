"""Whole finalized blocks, with all their transactions, through this program's runtime: is every value the chain's?

  docker compose run --rm --entrypoint python3 native tools/loop/follow.py [--blocks 10] [--from <block>]

The program (its mode `follow`, src/follow.rs) runs each block as the chain ran it and ends with a header, the state
root in it. That header must be the chain's own. One line per block, and a last line:

  block=9783601 same=yes extrinsics=22 values_written=2391 values_differ=0 own_state=yes ms=812

`same=yes`: header and state root equal, and each value the block wrote equal to the node's. `own_state=yes`: the block
started from the state that this run had computed itself for the block before.

The node and the program are those of the service (NODE_URL, BIN). The node must still hold the state of the block before
the first one: a default node keeps 256 blocks. With no --from the run starts at the newest finalized block and waits for
the next ones; `--from -9` starts 9 blocks before it, so ten blocks need no waiting. It only reads.
Exit 0: every block is the chain's. 1: a block differs, or no answer. 2: a wrong argument. 3: the chain runs another
runtime than this program at such a block, so there is nothing to compare.
"""
import argparse
import json
import os
import subprocess
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import config  # noqa: E402
import loop  # noqa: E402
import seeder  # noqa: E402


class OtherRuntime(Exception):
    """The chain ran a block with another runtime than this program's."""


def compact(n):
    """A SCALE compact number."""
    if n < 1 << 6:
        return bytes([n << 2])
    if n < 1 << 14:
        return (n << 2 | 1).to_bytes(2, "little")
    if n < 1 << 30:
        return (n << 2 | 2).to_bytes(4, "little")
    raw = n.to_bytes((n.bit_length() + 7) // 8, "little")
    return bytes([(len(raw) - 4) << 2 | 3]) + raw


def header_bytes(h):
    """A header of the node's JSON in SCALE."""
    parent, state, extrinsics = (bytes.fromhex(h[k][2:]) for k in ("parentHash", "stateRoot", "extrinsicsRoot"))
    logs = [bytes.fromhex(x[2:]) for x in h["digest"]["logs"]]
    return parent + compact(int(h["number"], 16)) + state + extrinsics + compact(len(logs)) + b"".join(logs)


class Blocks:
    """The answers to the program's questions. node(method, *params) gives one result of the node."""

    def __init__(self, node, first, count, spec):
        self.node, self.spec = node, spec
        self.next = first if first > 0 else self.finalized() + first
        self.last = self.next + count - 1
        self.parent = self.hash = None

    def finalized(self):
        return int(self.node("chain_getHeader", self.node("chain_getFinalizedHead"))["number"], 16)

    def block(self):
        if self.next > self.last:
            return None
        while self.finalized() < self.next:
            time.sleep(2)
        n, self.next = self.next, self.next + 1
        self.parent, self.hash = self.node("chain_getBlockHash", n - 1), self.node("chain_getBlockHash", n)
        spec = self.node("state_getRuntimeVersion", self.parent)["specVersion"]
        if spec != self.spec:
            raise OtherRuntime(f"the chain ran block {n} with runtime {spec}, this program holds {self.spec}")
        b = self.node("chain_getBlock", self.hash)["block"]
        return {"number": n, "parent_state_root": self.node("chain_getHeader", self.parent)["stateRoot"],
                "header": "0x" + header_bytes(b["header"]).hex(), "extrinsics": b["extrinsics"]}

    def answer(self, q):
        child = [q["child"]] if "child" in q else []
        if "block" in q:
            return self.block()
        if "proof" in q:
            method = "state_getChildReadProof" if child else "state_getReadProof"
            return self.node(method, *child, q["proof"], self.parent)["proof"]
        if "first" in q:
            method = "childstate_getKeysPaged" if child else "state_getKeysPaged"
            return next(iter(self.node(method, *child, q["first"], 1, q["after"], self.parent)), None)
        if "values" in q and child:
            return self.node("childstate_getStorageEntries", *child, q["values"], self.hash)
        if "values" in q:
            found = dict(self.node("state_queryStorageAt", q["values"], self.hash)[0]["changes"])
            return [found[k] for k in q["values"]]
        raise ValueError(f"an unknown question of the program: {q}")


def follow(program, blocks):
    """Run the blocks; print one line each; True when every one of them is the chain's."""
    done, same, values = 0, 0, 0
    with subprocess.Popen([program, "follow"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as p:
        for line in p.stdout:
            q = json.loads(line)
            r = q.get("done")
            if r:
                done, same, values = done + 1, same + r["same"], values + r["values_written"]
                yes = {True: "yes", False: "NO"}
                print(f"block={r['block']} same={yes[r['same']]} extrinsics={r['extrinsics']} values_written="
                      f"{r['values_written']} values_differ={r['values_differ']} own_state="
                      f"{'yes' if r['own_state'] else 'no'} ms={r['ms']}", flush=True)
                if not r["same"]:
                    print("  " + json.dumps(r), flush=True)
            p.stdin.write(json.dumps(None if r else blocks.answer(q)) + "\n")
            p.stdin.flush()
    print(f"blocks={done} same={same} values_written={values}")
    return p.returncode == 0 and done == same > 0


def main(argv=None, env=None):
    ap = argparse.ArgumentParser(description="Whole finalized blocks through this program's runtime, against the chain.")
    ap.add_argument("--blocks", type=int, default=10, help="how many blocks in a row (default 10)")
    ap.add_argument("--from", type=int, default=0, dest="first", metavar="BLOCK", help="the first one; -9 = 9 before the newest (default: the newest)")
    args = ap.parse_args(argv)
    cfg = config.load({**(os.environ if env is None else env), "SIM_CMD": ""})
    try:
        service = loop.Loop(cfg)
        service.rpc.new_block()
        service._read_head()  # finds the node as the service does: for a loopback NODE_URL also on the Docker host
        rpc = seeder.Rpc(service.transport, cfg.request_spacing, sys.maxsize, 1)
        blocks = Blocks(lambda method, *params: rpc.batch([(method, list(params))])[0], args.first, args.blocks,
                        loop.compiled_spec(cfg.bin))
        return 0 if follow(cfg.bin, blocks) else 1
    except OtherRuntime as e:
        print(f"follow: {e}")
        return 3
    except (OSError, ValueError, LookupError, TypeError, loop.BinUnusable, seeder.NodeError, seeder.NodeRefused) as e:
        print(f"follow: no answer: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
