//! The fast engine (--engine fast, src/ff.rs) on a recorded block of subtensor 601 (golden601a), run on the built
//! binary:
//! - at --step 1 it follows the exact engine (the runtime's whole block hook, every block) within
//!   a stated tolerance, for both forecast scenarios, over 720 blocks;
//! - at its default step it writes a complete file: every subnet row carries the scenario's cells
//!   at every horizon, and the meta names the engine and the step;
//! - every step that holds a block of the emission gate bar's grid (a multiple of 360) reads its
//!   terms there, so the bar is refreshed as the chain refreshes it, also when the steps start off
//!   that grid (the fixture's block + 1 is 41 past a multiple of 360);
//! - with finer steps near the start (--step 20:100,50:200,90) each part runs at its own step, cut at
//!   its end and at the horizons;
//! - long steps give the prices that short ones give, also across the block at which the chain stops paying root;
//! - a comparison (--compare) changes nothing in a run without it, and its result names its rules.
//! Writes only under cargo's temporary directory for tests.

mod common;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

const BIN: &str = env!("CARGO_BIN_EXE_dtaostats-native-s3");

fn fixture(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/golden601a").join(name)
}

fn fixture_spec() -> String {
    let seed: serde_json::Value = serde_json::from_slice(&fs::read(fixture("seed-9778360.json")).unwrap()).unwrap();
    seed["spec_version"].as_u64().expect("the fixture's spec_version").to_string()
}

fn run(out: &Path, extra: &[&str]) -> (serde_json::Value, String) {
    let _ = fs::remove_dir_all(out);
    fs::create_dir_all(out).unwrap();
    let o = Command::new(BIN)
        .arg("simulate")
        .arg(fixture("seed-9778360.json"))
        .arg(fixture("decls.txt"))
        .arg(out)
        .args(["--label", "f"])
        .args(extra)
        .env("NATIVE_NODE_SPEC", fixture_spec())
        .output()
        .unwrap();
    let stdout = String::from_utf8_lossy(&o.stdout).into_owned();
    assert_eq!(o.status.code(), Some(0), "{extra:?} stderr: {}", String::from_utf8_lossy(&o.stderr));
    (serde_json::from_slice(&fs::read(out.join("sim-f.json")).unwrap()).unwrap(), stdout)
}

fn k1_follows_exact(scenario: &str) {
    let d = Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!("simulate-fast-k1-{scenario}"));
    let common = ["--blocks", "720", "--horizons", "360,720", "--scenario", scenario];
    let (exact, _) = run(&d.join("exact"), &common);
    let mut fast_args = common.to_vec();
    fast_args.extend_from_slice(&["--engine", "fast", "--step", "1"]);
    let (fast, out) = run(&d.join("fast"), &fast_args);
    assert!(out.contains("engine=fast"), "{out}");
    // At step 1 every block is its own step: the bar's grid blocks in (9778360, 9779080] are 2.
    assert_eq!(fast["meta"]["fast"]["gate_bar_reads"].as_u64(), Some(2), "{}", fast["meta"]["fast"]);
    assert_eq!((fast["meta"]["engine"].as_str(), fast["meta"]["step_k"].as_u64()), (Some("fast"), Some(1)));
    // The k = 1 bar and the cell compare: tests/common/mod.rs (the flag-off fixture uses them too).
    let compared = common::cells_follow(&exact, &fast, scenario, &["360", "720"]);
    assert!(compared >= 400, "only {compared} cells compared");
    // What validators keep of root's payouts: one part for both engines, and the same alpha to a millionth.
    let (e, f) = (&exact["meta"], &fast["meta"]);
    assert_eq!((&e["validators_keep_pct"], &e["validators_keep_reason"]), (&f["validators_keep_pct"], &f["validators_keep_reason"]));
    assert!(e["validators_keep_reason"].is_null());
    assert!((e["validators_keep_pct"].as_f64().unwrap() - 10.5306).abs() < 0.0001, "{}", e["validators_keep_pct"]);
    let rao = |v: &serde_json::Value| v.as_str().unwrap().parse::<f64>().unwrap();
    let (x, y) = (rao(&e["root_sell"]["alpha_kept_by_validators"]), rao(&f["fast"]["root_alpha_kept_by_validators"]));
    assert!(x > 0.0 && (x - y).abs() / x < 1e-6, "exact {x} fast {y}");
    assert!((x / (x + rao(&e["root_sell"]["alpha_sold"])) - 0.105).abs() < 0.005, "{}", e["root_sell"]);
}

#[test]
fn fast_step_1_follows_the_exact_engine_miners_hold() {
    k1_follows_exact("root");
}

#[test]
fn fast_step_1_follows_the_exact_engine_miners_sell() {
    k1_follows_exact("root-miner");
}

#[test]
fn finer_steps_near_the_start_run_as_written() {
    let d = Path::new(env!("CARGO_TARGET_TMPDIR")).join("simulate-fast-plan");
    let (v, out) = run(&d, &["--blocks", "400", "--horizons", "130,400", "--scenario", "root", "--engine", "fast", "--step", "20:100,50:200,90"]);
    assert!(out.contains("engine=fast step=20:100,50:200,90 steps=11 "), "{out}");
    assert_eq!((v["meta"]["step_k"].as_u64(), v["meta"]["step_plan"].as_str()), (Some(90), Some("20:100,50:200,90")));
    let csv = fs::read_to_string(d.join("sim-f-blocks.csv")).unwrap();
    let steps: Vec<u32> = csv.lines().skip(1).map(|l| l.split(',').nth(1).unwrap().parse().unwrap()).collect();
    assert_eq!(steps, [20, 20, 20, 20, 20, 30, 50, 20, 90, 90, 20]);
}

#[test]
fn fast_default_step_writes_every_cell_at_every_horizon() {
    let d = Path::new(env!("CARGO_TARGET_TMPDIR")).join("simulate-fast-default");
    let (v, out) = run(&d, &["--blocks", "7200", "--horizons", "3600,7200", "--scenario", "root-miner", "--engine", "fast"]);
    assert!(out.contains("engine=fast"), "{out}");
    let m = &v["meta"];
    assert_eq!((m["engine"].as_str(), m["step_k"].as_u64(), m["complete"].as_bool()), (Some("fast"), Some(360), Some(true)), "{m}");
    let f = &m["fast"];
    assert_eq!(f["steps"].as_u64(), Some(20), "{f}");
    // 20 steps of 360 blocks from block 9778361: each holds exactly one multiple of 360.
    assert_eq!(f["gate_bar_reads"].as_u64(), Some(20), "{f}");
    assert!(f["epochs_drained"].as_u64().unwrap() > 0, "{f}");
    assert!(f["miner_lots_sold"].as_u64().unwrap() > 0 && f["root_lots_sold"].as_u64().unwrap() > 0, "{f}");
    let subnets = v["subnets"].as_object().unwrap();
    assert!(subnets.len() >= 100, "{} subnet rows", subnets.len());
    let mut filled = 0;
    for (net, cells) in subnets {
        for h in ["3600", "7200"] {
            let c = &cells["root-miner"][h];
            assert!(c.is_object(), "netuid {net}: no cells at {h}: {cells}");
            if c["price_drop_pct"].is_f64() {
                filled += 1;
            }
        }
    }
    assert!(filled >= 2 * 100, "only {filled} price cells filled");
}

/// The forecast the service runs (its default steps and root sell rule, four weeks), with `extra` at the end.
fn four_weeks(case: &str, scenario: &str, extra: &[&str]) -> (serde_json::Value, String, String) {
    let d = Path::new(env!("CARGO_TARGET_TMPDIR")).join(format!("simulate-fast-{case}-{scenario}"));
    let mut args = vec!["--blocks", "201600", "--horizons", "7200,50400,201600", "--scenario", scenario];
    args.extend_from_slice(&["--root-sell", "chain-flag", "--engine", "fast", "--step", "60:7200,240:86400,1800"]);
    args.extend_from_slice(extra);
    let (v, out) = run(&d, &args);
    (v, out, fs::read_to_string(d.join("sim-f.json")).unwrap())
}

/// Four weeks in the default steps against steps of half the length and less. When all miners sell, the sum of the
/// moving prices falls through 1 on the tenth day and the chain stops paying root: the steps are short there and nowhere
/// else, and no price ends more than 0.03 points from the finer run.
#[test]
fn long_steps_give_the_prices_of_short_ones() {
    let (long, _, _) = four_weeks("long", "root-miner", &[]);
    let csv = fs::read_to_string(Path::new(env!("CARGO_TARGET_TMPDIR")).join("simulate-fast-long-root-miner/sim-f-blocks.csv")).unwrap();
    let steps: Vec<u32> = csv.lines().skip(1).map(|l| l.split(',').nth(1).unwrap().parse().unwrap()).collect();
    let short: Vec<usize> = (0..steps.len()).filter(|i| steps[*i] == 20).collect();
    assert!((5..40).contains(&short.len()) && short.windows(2).all(|w| w[1] == w[0] + 1), "{short:?}");
    let d = Path::new(env!("CARGO_TARGET_TMPDIR")).join("simulate-fast-short");
    let plan = ["--root-sell", "chain-flag", "--engine", "fast", "--step", "60:7200,120:86400,600"];
    let (fine, _) = run(&d, &[&["--blocks", "201600", "--horizons", "201600", "--scenario", "root-miner"], &plan[..]].concat());
    let price = |v: &serde_json::Value, n: &str| v["subnets"][n]["root-miner"]["201600"]["price_drop_pct"].as_f64();
    let nets = fine["subnets"].as_object().unwrap();
    let far = nets.keys().filter_map(|n| Some((price(&long, n)? - price(&fine, n)?).abs())).collect::<Vec<_>>();
    assert!(far.len() >= 100 && far.iter().all(|x| *x < 0.03), "{:?}", far.iter().cloned().fold(0.0, f64::max));
}

/// Without --compare the result file is, byte for byte, that of the build before the option came: the first 12 hex
/// digits of its sha256, less the binary's own sum, the number of its runtime and the seconds of the run. A new runtime
/// that changes no rule leaves them as they are (601 and 602 give the same); a change that is meant to move the forecast,
/// or one of the words and counters in its meta, gives new ones.
#[test]
fn without_a_comparison_the_result_is_that_of_the_build_before_the_option() {
    let less = |t: &str, key: &str| {
        let i = t.find(&format!("{key:?}:")).unwrap();
        format!("{}{}", &t[..i], &t[i + t[i..].find(',').unwrap() + 1..])
    };
    for (scenario, before) in [("root", "51c86824f9f9"), ("root-miner", "d9c8523187a5")] {
        let (v, _, text) = four_weeks("off", scenario, &[]);
        assert!(!v["meta"].as_object().unwrap().contains_key("comparison"));
        let text = ["bin_sha12", "sim_s", "spec_version"].iter().fold(text.trim_end().to_string(), |t, key| less(&t, key));
        let sum = sp_io::hashing::sha2_256(text.as_bytes());
        assert_eq!(sum[..6].iter().map(|b| format!("{b:02x}")).collect::<String>(), before, "{scenario}");
    }
}

/// With --compare the result says that it is a comparison and names its rules, validators keep the one part given,
/// and SN80, which burns half of its miners' alpha, gets less TAO: its price falls where the chain's rule lets it rise.
#[test]
fn a_comparison_names_its_rules_and_counts_by_them() {
    let price = |v: &serde_json::Value, n: &str| v["subnets"][n]["root"]["201600"]["price_drop_pct"].as_f64().unwrap();
    let (ours, _, _) = four_weeks("ours", "root", &[]);
    let (v, out, _) = four_weeks("compare", "root", &["--compare", "old-sharing,validators-keep:8.94"]);
    assert!(out.contains("INFO COMPARISON, not a forecast of this program: "), "{out}");
    let m = &v["meta"];
    assert!(m["comparison"]["what"].as_str().unwrap().starts_with("a comparison, not a forecast"), "{}", m["comparison"]);
    assert_eq!(m["comparison"]["rules"].as_array().unwrap().len(), 2);
    assert_eq!((m["validators_keep_pct"].as_f64(), m["validators_keep_reason"].is_null()), (Some(8.94), true));
    let rao = |k: &str| m["fast"][k].as_str().unwrap().parse::<f64>().unwrap();
    let kept = rao("root_alpha_kept_by_validators");
    assert!((kept / (kept + rao("root_alpha_sold")) - 0.0894).abs() < 1e-6, "{}", m["fast"]);
    assert!(price(&ours, "80") < -10.0 && price(&v, "80") > 0.0, "{} {}", price(&ours, "80"), price(&v, "80"));
}
