//! A stand-in for the crate wasm-opt: see VENDORED.md.
use std::path::Path;

pub enum Pass {
    SignextLowering,
    StripDwarf,
}

pub struct OptimizationOptions;

impl OptimizationOptions {
    pub fn new_opt_level_0() -> Self {
        Self
    }
    pub fn mvp_features_only(&mut self) -> &mut Self {
        self
    }
    pub fn debug_info(&mut self, _: bool) -> &mut Self {
        self
    }
    pub fn add_pass(&mut self, _: Pass) -> &mut Self {
        self
    }
    pub fn run(&self, _: impl AsRef<Path>, _: impl AsRef<Path>) -> Result<(), &'static str> {
        Err("this build makes no WebAssembly runtime: set SKIP_WASM_BUILD=1")
    }
}
