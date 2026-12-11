# vendor/safe-bigmath

safe-bigmath is the big-number crate that subtensor's swap pallet (pallet-subtensor-swap) calls.
This folder holds our copy of it. The [patch] table for the crate's git source in our Cargo.toml
points cargo here, so the binary can carry exact speed patches. Nothing else of ours uses it.

Upstream: https://github.com/sam0x17/safe-bigmath (the crate's repository field), revision c37eadb7bfafea2ba4d5bf23d58beb4fcd12825b.

lock source: git+https://github.com/sam0x17/safe-bigmath?rev=c37eadb7bfafea2ba4d5bf23d58beb4fcd12825b#c37eadb7bfafea2ba4d5bf23d58beb4fcd12825b

The line above is the source subtensor's Cargo.lock gives for this crate (subtensor 5bc718c48d93,
runtime spec 502). tools/bump.sh reads it at step a and stops when subtensor's Cargo.lock takes the
crate from any other source, so the [patch] never swaps in our copy for another revision unseen.

## What is here

The crate at upstream revision c37eadb7bfafea2ba4d5bf23d58beb4fcd12825b, every file byte for byte except
src/integer.rs. The kept files, by sha256 (first 12 hex digits):

    63251ec8c308  .github/workflows/ci.yaml
    d29f48856891  .gitignore
    d940268215de  Cargo.lock
    2ecc30f8ebd4  Cargo.toml
    3670e25eebad  README.md
    e5cc0545f232  rust-toolchain.toml
    7bdb5cee386a  src/decimal.rs
    bb4a026e6473  src/lib.rs
    aa4684947810  src/parsing.rs

src/integer.rs (80484698627d) = the upstream file (7b5434eb5b80) + three speed patches + one test-only block:
- sbm1, diff 212e0688603e (on the upstream file): ln(2) is memoized per (internal precision,
  max_iters) in pow_ratio_scaled_with_max_iters, one table per thread (the no_std build computes it
  each time, as upstream does). The value is the one the two upstream lines compute.
- sbm2, diff f859e173c9e8 (on sbm1): the internal, guard and target scales there are powers of
  two, so each division by them becomes the exact shift of the same integers (shr_floor, round_p2,
  and _p2 forms of the ln and exp series). The upstream helpers they replace there (ln1p_fixed,
  exp_fixed, ln_biguint, round_to_precision) stay in the file unchanged.
- sbm3, diff 1da51af58dd8 (on sbm2): ln1p_fixed_p2 and exp_fixed_p2 stop when a step is below the
  guard scale, as before, without the second stop test (the rounded result repeating) and the
  round_p2 it took per term. A step of at least the guard scale always moves the result rounded
  half away from zero, so that test never stopped a series first: the same integers come out.
- The check block, 9aaf3c49744d, appended at the end as it is: one #[cfg(test)] mod must1.

And this file. Nothing else.

## The check block

mod must1 is built only by cargo test, never into the binary. It holds the upstream body of
SafeInt::pow_ratio_scaled_with_max_iters as a reference (its fn line renamed) and checks the
patched code against it, bit for bit, on the shapes subtensor's swap pallet calls, plus edge
cases, the memo against the direct value, and shr_floor, round_p2 and the _p2 series against the
upstream division forms. Run it from the repository root, with no network:

    cargo test --release --offline -p safe-bigmath --lib -- must1::

## License

license MIT as declared by the author in its Cargo.toml and README; the upstream tree has no LICENSE file

The crate's Cargo.toml says license = "MIT" (line 16) and authors = ["sam0x17"] (line 15). Its
README.md "License" section (line 129) gives MIT and the author sam0x17 (line 131). The README's
badge links a LICENSE file that is not in the upstream tree. Both files are kept here byte for byte,
and no LICENSE file is added. Our own LICENSE covers our code and is not changed by this folder.
The standard MIT permission text, naming the author as declared:

    MIT License

    Copyright (c) sam0x17

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

## When subtensor moves the crate

tools/bump.sh stops at step a. Take the crate at the source subtensor's Cargo.lock then names,
apply the patches and the check block again, run the check block, and update the lock source line
and the shas above.
