//! The root sell rule where the chain's root sell flag is off, run on the built binary. The
//! fixture is synthetic: golden-2's seed (tests/fixtures/golden2, read as recorded) with one
//! scripted edit made here at test time, every subnet's SubnetMovingPrice halved
//! (tests/common/mod.rs flag_off_seed), so the flag is off. Then, for root and root-miner,
//! 8 blocks from it:
//! - exact with --root-sell all (the default): every block is flag-off, the chain's root
//!   recycle is undone, and a root lot is sold;
//! - exact with --root-sell chain-flag, and exact with --corrections off (rule chain-flag):
//!   every block is flag-off and counted, and nothing is undone;
//! - the root alpha into the buckets under all = chain-flag's + all's undone amount, exact in
//!   rao (the open root pending at the seed drains alike under both, and with the flag off the
//!   chain writes no root pending);
//! - all's undone amount is within 1 pct of the fast engine's own flag-off root alpha, so an
//!   undo that misses a block or a subnet fails;
//! - fast at step 1 under all keeps every flag-off root amount for sale, under chain-flag it
//!   recycles every one, and each follows exact under the same rule within the k = 1 bar
//!   (tests/common/mod.rs).
//! Writes only under cargo's temporary directory for tests.

mod common;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

const BIN: &str = env!("CARGO_BIN_EXE_dtaostats-native-s3");

fn fixture(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/golden2").join(name)
}

/// The golden-2 fixture's runtime spec (the synthetic seed keeps it), accepted by the binary
/// through NATIVE_NODE_SPEC.
fn fixture_spec() -> String {
    let seed: serde_json::Value = serde_json::from_slice(&fs::read(fixture("seed-9631888.json")).unwrap()).unwrap();
    seed["spec_version"].as_u64().expect("the fixture's spec_version").to_string()
}

/// 8 blocks of `scenario` from `seed`, horizons 4 and 8, with `extra` arguments, labelled
/// `name`, in its own folder d/name.
fn run(d: &Path, seed: &Path, scenario: &str, name: &str, extra: &[&str]) -> serde_json::Value {
    let out = d.join(name);
    fs::create_dir_all(&out).unwrap();
    let o = Command::new(BIN)
        .arg("simulate")
        .arg(seed)
        .arg(fixture("decls.txt"))
        .arg(&out)
        .args(["--label", name, "--blocks", "8", "--horizons", "4,8", "--scenario", scenario])
        .args(extra)
        .env("NATIVE_NODE_SPEC", fixture_spec())
        .output()
        .unwrap();
    assert_eq!(o.status.code(), Some(0), "{name} stderr: {}", String::from_utf8_lossy(&o.stderr));
    serde_json::from_slice(&fs::read(out.join(format!("sim-{name}.json"))).unwrap()).unwrap()
}

/// A rao amount as the meta writes it (a decimal string).
fn rao(v: &serde_json::Value) -> u128 {
    v.as_str().unwrap_or_else(|| panic!("not a rao string: {v}")).parse().unwrap_or_else(|e| panic!("{v}: {e}"))
}

/// The undone amount (exact, all) against the fast engine's own flag-off root alpha (fast, all),
/// in pct of the fast amount. Fast derives it from the coinbase shares (ff.rs accrue), not from
/// the chain's recycle, so a partial undo shows: one block of 8 missed is about 12 pct.
const UNDO_VS_FAST_PCT: f64 = 1.0;

/// Fast at step 1: every step flag-off; under all every flag-off root amount is kept for sale,
/// under chain-flag every one is recycled. Returns (kept, recycled) in rao.
fn fast_flag_off(m: &serde_json::Value, rule: &str) -> (u128, u128) {
    let f = &m["fast"];
    assert!(f["steps"].as_u64().unwrap() > 0, "{rule}: {f}");
    assert_eq!(f["root_flag_off_steps"].as_u64(), f["steps"].as_u64(), "{rule}: {f}");
    let (kept, recycled) = (rao(&f["root_flag_off_kept_rao"]), rao(&f["root_flag_off_recycled_rao"]));
    match rule {
        "all" => assert!(kept > 0 && recycled == 0, "{rule}: {f}"),
        _ => assert!(kept == 0 && recycled > 0, "{rule}: {f}"),
    }
    (kept, recycled)
}

fn flag_off(scenario: &str) {
    let d = Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!("simulate-root-flag-off-{scenario}"));
    let _ = fs::remove_dir_all(&d);
    fs::create_dir_all(&d).unwrap();
    let seed = common::flag_off_seed(&fixture("seed-9631888.json"), &d);
    let all = run(&d, &seed, scenario, "all", &[]);
    let cf = run(&d, &seed, scenario, "chain-flag", &["--root-sell", "chain-flag"]);
    let off = run(&d, &seed, scenario, "corrections-off", &["--corrections", "off"]);
    let fast = run(&d, &seed, scenario, "fast", &["--engine", "fast", "--step", "1"]);
    let fast_cf = run(&d, &seed, scenario, "fast-chain-flag", &["--engine", "fast", "--step", "1", "--root-sell", "chain-flag"]);
    let (ma, mc, mo, mf, mfc) = (&all["meta"], &cf["meta"], &off["meta"], &fast["meta"], &fast_cf["meta"]);
    assert_eq!(
        [ma, mc, mo, mf, mfc].map(|m| m["root_sell_rule"].as_str()),
        [Some("all"), Some("chain-flag"), Some("chain-flag"), Some("all"), Some("chain-flag")]
    );

    // Every block flag-off, under both rules and with the corrections off; the undo ran under
    // all only.
    let blocks = ma["blocks_run"].as_u64().expect("blocks_run");
    assert!(blocks > 0);
    for m in [ma, mc, mo] {
        assert_eq!(m["blocks_run"].as_u64(), Some(blocks));
        assert_eq!(m["corrections"]["root_flag_off_blocks"].as_u64(), Some(blocks), "{}", m["corrections"]);
    }
    let undone = rao(&ma["correction_amounts_rao"]["root_flag_recycle_undone"]);
    assert!(ma["corrections"]["root_flag_recycle_undo"].as_u64().unwrap() > 0 && undone > 0, "{}", ma["corrections"]);
    for m in [mc, mo] {
        assert_eq!(m["corrections"]["root_flag_recycle_undo"].as_u64(), Some(0), "{}", m["corrections"]);
        assert_eq!(rao(&m["correction_amounts_rao"]["root_flag_recycle_undone"]), 0);
    }
    // A root lot sold under all, so a drain took the flag-off shift of its drain-phase values.
    assert!(ma["root_sell"]["lots_sold"].as_u64().unwrap() >= 1, "{}", ma["root_sell"]);

    // The identity, exact in rao.
    let (into_all, into_cf) = (rao(&ma["root_sell"]["alpha_into_buckets"]), rao(&mc["root_sell"]["alpha_into_buckets"]));
    assert_eq!(into_all, into_cf + undone, "root alpha into the buckets: all {into_all}, chain-flag {into_cf}, undone {undone}");

    // Fast at step 1 under each rule, and its cells against exact under the same rule.
    let (kept, _) = fast_flag_off(mf, "all");
    fast_flag_off(mfc, "chain-flag");
    let gap = (undone as f64 - kept as f64).abs() / kept as f64 * 100.0;
    eprintln!("{scenario}: flag-off root alpha: exact all undone {undone} rao, fast all kept {kept} rao, gap {gap:.4} pct");
    assert!(gap <= UNDO_VS_FAST_PCT, "{scenario}: exact all undone {undone} rao, fast all kept {kept} rao: {gap:.4} pct apart");
    let rows = all["subnets"].as_object().unwrap().len();
    for (exact, fast, rule) in [(&all, &fast, "all"), (&cf, &fast_cf, "chain-flag")] {
        let compared = common::cells_follow(exact, fast, scenario, &["4", "8"]);
        assert!(compared >= rows, "{rule}: only {compared} cells compared over {rows} subnet rows");
    }
}

#[test]
fn flag_off_root_sells_all_by_default_and_chain_flag_recycles() {
    flag_off("root");
}

#[test]
fn flag_off_root_miner_sells_all_by_default_and_chain_flag_recycles() {
    flag_off("root-miner");
}
