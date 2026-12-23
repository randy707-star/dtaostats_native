"""The mirrored-code check of tools/bump.sh (step b): subtensor functions that this crate rebuilds.

src/ff.rs, src/sim.rs and others rebuild some of subtensor's own functions instead of calling them:
the pieces docs/upgrade.md names ("Where the chain logic is"). A new release can change one
of them while every storage declaration stays the same, and the forecast would then go on
computing the old rule without a sign. tools/bump/mirror.txt names each rebuilt function: its file
in subtensor's tree, its name (and, when the name is not unique in that file, the impl it is in),
the sha12 of its body at the release this crate is pinned to, and where our code mirrors it.

At a bump, step b runs `mirror.py check` on the new release's tree, before any file of ours changes.
Each listed function is found and its body hashed the same way:
  the text from `fn <name>` to the closing brace of its body, with every comment (// to the end
  of the line, /* */ nested) removed, each line stripped, blank lines dropped, joined by "\\n";
  sha256, the first 12 hex digits.
String and char literals are kept as they are: a brace or a comment marker inside one is text.
So a comment, a blank line or an indent changes no hash; any change to the code does.
A function under #[cfg(test)] does not count: subtensor builds it for its own tests alone, and the chain runs another.

usage:
  mirror.py check --tree <subtensor tree> --list <mirror.txt>
  mirror.py hash --tree <subtensor tree> <path> <fn or impl::fn>   (prints one function's sha12)
  mirror.py diff --tree <subtensor tree> --old <the tree before> --list <mirror.txt>
                 (what changed in each listed function that is not the same, comments left out)
  mirror.py accept --tree <subtensor tree>
                 (when a person has read the changed functions: the sums of this tree go into mirror.txt, and
                 the files it names, with their git blob ids, into tests/fixtures/mirror)
check prints one line per listed function, then one summary line:
  MIRROR SAME <path> <fn> <sha12>
  MIRROR CHANGED <path> <fn> <sha12 in the list> -> <sha12 now> (ours: <where>)
  MIRROR GONE <path> <fn> (ours: <where>)        no such function (or only one for tests), or no such file
  MIRROR_SUMMARY same <n> changed <n> gone <n> of <n>
Exit 0: every function the same. Exit 1: one changed or gone (the bump stops: the rule our code
rebuilds must be read again against the new release). Exit 2: the list, or a file it names, cannot
be read or parsed (a function found twice, an unclosed brace, string or comment): the check could
not finish, and the bump stops too (fail closed).

mirror.txt: one function a line, fields split by spaces:
  <path> <fn> <sha12> <where ours mirrors it: the rest of the line>
<fn> may be <impl>::<fn> (the impl block's type, as written after `impl`). '#' starts a comment
line; blank lines are skipped.
"""
import difflib
import hashlib
import os
import re
import shutil
import sys

LIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mirror.txt")
COPIES = os.path.join(os.path.dirname(LIST), "..", "..", "tests", "fixtures", "mirror")


class ParseError(Exception):
    """A source shape this reader cannot take: an unclosed brace, string or comment."""


def code_spans(text):
    """[(start, end, kind)] over text: kind "code", "string" or "comment". Rust lexing, as far as
    braces and comments need it: // and nested /* */ comments; "..." and b"..." strings with
    escapes; raw strings r"..." / r#"..."# (any number of #); char literals ('x', '\\n', '\\u{..}'),
    told from lifetimes ('a) by the closing quote."""
    spans, i, n, start = [], 0, len(text), 0

    def flush(upto, kind="code"):
        nonlocal start
        if upto > start:
            spans.append((start, upto, kind))
        start = upto

    while i < n:
        c = text[i]
        if c == "/" and text.startswith("//", i):
            flush(i)
            j = text.find("\n", i)
            i = n if j < 0 else j
            flush(i, "comment")
        elif c == "/" and text.startswith("/*", i):
            flush(i)
            depth, i = 1, i + 2
            while depth:
                if i >= n:
                    raise ParseError("an unclosed /* comment")
                if text.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            flush(i, "comment")
        elif c in "rb" and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_")) and \
                re.match(r'(br|r)#*"', text[i:i + 300]):
            m = re.match(r'(br|r)(#*)"', text[i:])
            flush(i)
            close = '"' + m.group(2)
            j = text.find(close, i + m.end())
            if j < 0:
                raise ParseError("an unclosed raw string")
            i = j + len(close)
            flush(i, "string")
        elif c == '"' or (c == "b" and text.startswith('b"', i) and
                          (i == 0 or not (text[i - 1].isalnum() or text[i - 1] == "_"))):
            flush(i)
            i += 2 if c == "b" else 1
            while True:
                if i >= n:
                    raise ParseError("an unclosed string")
                if text[i] == "\\":
                    i += 2
                elif text[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
            flush(i, "string")
        elif c == "'":
            if text.startswith("\\", i + 1):  # an escaped char literal: up to its closing quote
                j = text.find("'", i + 3)
                if j < 0 or "\n" in text[i:j]:
                    raise ParseError("an unclosed char literal")
                flush(i)
                i = j + 1
                flush(i, "string")
            elif i + 2 < n and text[i + 2] == "'":  # 'x'
                flush(i)
                i += 3
                flush(i, "string")
            else:  # a lifetime or a label: code
                i += 1
        else:
            i += 1
    flush(n)
    return spans


def find_fns(text, spans, name, impl=None):
    """The start offsets of `fn <name>` in code (not in a comment or string); with impl, only those
    inside an `impl ... <impl> ... {` block of that type."""
    code = "".join(text[a:b] if k == "code" else " " * (b - a) for a, b, k in spans)
    starts = [m.start() for m in re.finditer(r"\bfn\s+" + re.escape(name) + r"\b", code)]
    if impl is None:
        return starts, code
    out = []
    for s in starts:
        depth, j, opener = 0, s, None
        while j > 0:  # walk back to the brace that opens the block holding s
            j -= 1
            if code[j] == "}":
                depth += 1
            elif code[j] == "{":
                if depth == 0:
                    opener = j
                    break
                depth -= 1
        if opener is None:
            continue
        head = code[code.rfind(";", 0, opener) + 1:opener]
        head = head[head.rfind("}") + 1:]
        if re.search(r"\bimpl\b[^{]*\b" + re.escape(impl) + r"\b", head):
            out.append(s)
    return out, code


def for_tests_only(code, start):
    """Whether the function at start stands under #[cfg(test)]."""
    return "#[cfg(test)]" in code[max(code.rfind(c, 0, start) for c in ";{}") + 1:start]


def body_text(text, spans, code, start):
    """The function from start to the closing brace of its body, comments removed. Before the body
    opens, a ";" inside ( ) or [ ] (an array type such as [u8; 32]) is part of the signature; a ";"
    outside them means no body, and a "{" inside them is a shape this reader does not know."""
    depth, i, n = 0, start, len(code)
    open_at = None
    sig = 0  # the ( ) and [ ] depth of the signature, before the body opens
    while i < n:
        c = code[i]
        if open_at is None and c in "([":
            sig += 1
        elif open_at is None and c in ")]":
            sig -= 1
            if sig < 0:
                raise ParseError("a ) or ] with no opener in a signature")
        elif c == "{":
            if open_at is None and sig > 0:
                raise ParseError("a { inside ( ) or [ ] of a signature")
            depth += 1
            if open_at is None:
                open_at = i
        elif c == "}":
            depth -= 1
            if depth == 0 and open_at is not None:
                end = i + 1
                break
        elif c == ";" and open_at is None and sig == 0:
            raise ParseError("a function with no body")
        i += 1
    else:
        raise ParseError("an unclosed brace")
    parts = [text[max(a, start):min(b, end)] for a, b, k in spans if k != "comment" and b > start and a < end]
    return "".join(parts)


def norm_hash(body):
    lines = [ln.strip() for ln in body.splitlines()]
    return hashlib.sha256("\n".join(ln for ln in lines if ln).encode("utf-8")).hexdigest()[:12]


def fn_text(tree, path, fn):
    """The function without its comments, None when the file or the function is missing.
    Raises ParseError (twice, unclosed) and OSError (unreadable)."""
    impl, _, name = fn.rpartition("::")
    full = os.path.join(tree, path)
    if not os.path.isfile(full):
        return None
    with open(full, "rb") as f:
        text = f.read().decode("utf-8")
    spans = code_spans(text)
    starts, code = find_fns(text, spans, name, impl or None)
    starts = [s for s in starts if not for_tests_only(code, s)]
    if not starts:
        return None
    if len(starts) > 1:
        raise ParseError(f"fn {fn} is in {path} {len(starts)} times: name its impl (<impl>::{name})")
    return body_text(text, spans, code, starts[0])


def fn_hash(tree, path, fn):
    """(sha12, None) for the function, (None, "gone") when there is none; raises as fn_text does."""
    text = fn_text(tree, path, fn)
    return (None, "gone") if text is None else (norm_hash(text), None)


def read_list(path):
    rows = []
    with open(path, "rb") as f:
        for no, raw in enumerate(f.read().decode("utf-8").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(None, 3)
            if len(parts) < 4 or not re.fullmatch(r"[0-9a-f]{12}", parts[2]):
                raise ParseError(f"{path} line {no}: want <path> <fn> <sha12> <ours>, got {line[:80]!r}")
            rows.append(parts)
    if not rows:
        raise ParseError(f"{path} names no function")
    return rows


def check(tree, list_path):
    try:
        rows = read_list(list_path)
    except (OSError, UnicodeDecodeError, ParseError) as x:
        print(f"MIRROR_SUMMARY NOT READ: {x}")
        return 2
    same = changed = gone = 0
    for path, fn, want, ours in rows:
        try:
            got, why = fn_hash(tree, path, fn)
        except (OSError, UnicodeDecodeError, ParseError) as x:
            print(f"MIRROR_SUMMARY NOT READ: {path} {fn}: {x}")
            return 2
        if why == "gone":
            gone += 1
            print(f"MIRROR GONE {path} {fn} (ours: {ours})")
        elif got != want:
            changed += 1
            print(f"MIRROR CHANGED {path} {fn} {want} -> {got} (ours: {ours})")
        else:
            same += 1
            print(f"MIRROR SAME {path} {fn} {got}")
    print(f"MIRROR_SUMMARY same {same} changed {changed} gone {gone} of {len(rows)}")
    return 0 if same == len(rows) else 1


def diff(tree, old, list_path):
    """Print what changed in each listed function that is not the same in tree, from its text in old."""
    for path, fn, want, ours in read_list(list_path):
        if fn_hash(tree, path, fn)[0] != want:
            print(f"\n{path} {fn}\nours: {ours}")
            before, now = ([ln for ln in (fn_text(t, path, fn) or "").splitlines() if ln.strip()] for t in (old, tree))
            print("\n".join(difflib.unified_diff(before, now, "before", "now", lineterm="")))
    return 0


def accept(tree):
    rows = read_list(LIST)
    now = [fn_hash(tree, path, fn)[0] for path, fn, _, _ in rows]
    gone = [f"{path} {fn}" for (path, fn, _, _), h in zip(rows, now) if h is None]
    if gone:
        print("MIRROR NOT ACCEPTED: gone in this tree, take the lines out or name what took their place: " + ", ".join(gone))
        return 1
    with open(LIST, encoding="utf-8") as f:
        text = f.read()
    for (path, fn, was, _), h in zip(rows, now):
        text = text.replace(f"{path} {fn} {was} ", f"{path} {fn} {h} ")
    files = {}
    for path in sorted({r[0] for r in rows}):
        with open(os.path.join(tree, path), "rb") as f:
            files[path] = f.read()
    shutil.rmtree(COPIES)
    ids = "".join(f"{hashlib.sha1(b'blob %d' % len(data) + bytes(1) + data).hexdigest()} {path}\n" for path, data in files.items())
    for path, data in {**files, "blobs.txt": ids.encode()}.items():
        os.makedirs(os.path.dirname(os.path.join(COPIES, path)), exist_ok=True)
        with open(os.path.join(COPIES, path), "wb") as f:
            f.write(data)
    with open(LIST, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"MIRROR ACCEPTED {len(rows)} functions, {sum(h != r[2] for h, r in zip(now, rows))} of them with a new sum")
    return 0


def main(argv):
    if len(argv) == 3 and argv[:2] == ["accept", "--tree"]:
        return accept(argv[2])
    if len(argv) == 5 and argv[0] == "check" and argv[1] == "--tree" and argv[3] == "--list":
        return check(argv[2], argv[4])
    if len(argv) == 5 and argv[0] == "hash" and argv[1] == "--tree":
        try:
            got, why = fn_hash(argv[2], argv[3], argv[4])
        except (OSError, UnicodeDecodeError, ParseError) as x:
            print(f"MIRROR_HASH NOT READ: {x}")
            return 2
        print(f"MIRROR_HASH {argv[3]} {argv[4]} {got or why}")
        return 0 if got else 1
    if len(argv) == 7 and argv[0] == "diff" and argv[1::2] == ["--tree", "--old", "--list"]:
        return diff(argv[2], argv[4], argv[6])
    print("usage: mirror.py check --tree <subtensor tree> --list <mirror.txt> | hash --tree <tree> <path> <fn>"
          " | diff --tree <tree> --old <tree> --list <mirror.txt> | accept --tree <tree>")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
