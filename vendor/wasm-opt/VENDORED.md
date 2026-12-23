# vendor/wasm-opt

A stand-in of ours for the crate wasm-opt, with only the five functions that subtensor's build script names. The real
crate compiles a large C++ program: six of the 15 minutes of a build with 4 compile jobs. The build script uses it to shrink the
runtime's WebAssembly file. This backend makes no such file (`SKIP_WASM_BUILD` in the Dockerfile), so the crate never
runs, and nothing of it is in the program. Without `SKIP_WASM_BUILD` the build stops and says so.

lock source: registry+https://github.com/rust-lang/crates.io-index

tools/bump.sh reads the line above: it stops when subtensor takes the crate from elsewhere, or no longer. When a new
release calls another function, the build stops at it by name: add it here. To build with the real crate, take the
`wasm-opt` line out of the `[patch.crates-io]` table in Cargo.toml.
