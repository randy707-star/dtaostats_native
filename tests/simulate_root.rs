//! The root scenarios on the recorded golden601b fixture (subtensor 601), run on the built binary: 8 blocks of
//! --scenario none, root and root-miner from the same seed. Root drains fall in them; the root
//! run sells each drained root bucket into its subnet's pool (no lot carried or written off),
//! files its cells under "root", and the sale can only lower a sold subnet's price: some subnet's
//! one-step price drop is larger under root than under none. The root sell rule is all by
//! default, and with the chain's flag on in every block chain-flag runs as all. Writes only under
//! cargo's temporary directory for tests.

use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

const BIN: &str = env!("CARGO_BIN_EXE_dtaostats-native-s3");

fn fixture(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/fixtures/golden601b").join(name)
}

/// The fixture's runtime spec, accepted by the binary through NATIVE_NODE_SPEC, so a
/// build of a newer runtime (whose own spec the fixture is not) runs these tests on it too.
fn fixture_spec() -> String {
    let seed: serde_json::Value = serde_json::from_slice(&fs::read(fixture("seed-9778362.json")).unwrap()).unwrap();
    seed["spec_version"].as_u64().expect("the fixture's spec_version").to_string()
}

fn run(d: &Path, scenario: &str) -> serde_json::Value {
    run_with(d, scenario, scenario, &[])
}

/// 8 blocks of `scenario` from the fixture's seed with `extra` arguments, labelled `name`, in
/// its own folder d/name.
fn run_with(d: &Path, scenario: &str, name: &str, extra: &[&str]) -> serde_json::Value {
    let out = d.join(name);
    fs::create_dir_all(&out).unwrap();
    let o = Command::new(BIN)
        .arg("simulate")
        .arg(fixture("seed-9778362.json"))
        .arg(fixture("decls.txt"))
        .arg(&out)
        .args(["--label", name, "--blocks", "8", "--horizons", "8", "--scenario", scenario])
        .args(extra)
        .env("NATIVE_NODE_SPEC", fixture_spec())
        .output()
        .unwrap();
    assert_eq!(o.status.code(), Some(0), "{name} stderr: {}", String::from_utf8_lossy(&o.stderr));
    serde_json::from_slice(&fs::read(out.join(format!("sim-{name}.json"))).unwrap()).unwrap()
}

#[test]
fn root_sells_the_drained_root_alpha_within_eight_blocks() {
    let d = Path::new(env!("CARGO_TARGET_TMPDIR")).join("simulate-root");
    let _ = fs::remove_dir_all(&d);
    let none = run(&d, "none");
    let root = run(&d, "root");
    let m = &root["meta"];
    assert_eq!(m["scenario"], "root");
    // The default rule is all; none sells no root alpha, so it has no rule.
    assert_eq!(m["root_sell_rule"], "all");
    assert!(none["meta"]["root_sell_rule"].is_null(), "{}", none["meta"]["root_sell_rule"]);
    let rs = &m["root_sell"];
    let num = |k: &str| -> u128 { rs[k].as_str().unwrap().parse().unwrap() };
    assert!(rs["lots_sold"].as_u64().unwrap() >= 1, "no root lot was sold: {rs}");
    assert!(num("alpha_sold") > 0 && num("tao_received") > 0, "{rs}");
    assert_eq!((rs["lots_carried"].as_u64(), rs["lots_written_off"].as_u64()), (Some(0), Some(0)), "{rs}");
    assert_eq!(num("alpha_unsold_now"), 0, "{rs}");
    let (ns, rsn) = (none["subnets"].as_object().unwrap(), root["subnets"].as_object().unwrap());
    assert_eq!(ns.len(), rsn.len());
    let mut lower = 0;
    for (net, cells) in rsn {
        assert!(cells.get("root").is_some() && cells.get("none").is_none(), "netuid {net}: {cells}");
        let (r, n) = (&cells["root"]["8"]["price_drop_pct"], &ns[net]["none"]["8"]["price_drop_pct"]);
        if let (Some(r), Some(n)) = (r.as_f64(), n.as_f64()) {
            if r > n {
                lower += 1;
            }
        }
    }
    assert!(lower >= 1, "no subnet's price fell further under root");
}

/// root-miner on the same 8 blocks: root sells as under root (the same root lots), and the miners'
/// held server alpha is sold too, so some subnet's price falls further than under root. (A sale
/// lowers that subnet's moving price and so its emission share, which the other subnets gain, so
/// another subnet's price can also fall less.)
#[test]
fn root_miner_sells_the_miners_held_alpha_too() {
    let d = Path::new(env!("CARGO_TARGET_TMPDIR")).join("simulate-root-miner");
    let _ = fs::remove_dir_all(&d);
    let root = run(&d, "root");
    let rm = run(&d, "root-miner");
    let m = &rm["meta"];
    assert_eq!(m["scenario"], "root-miner");
    assert_eq!(m["root_sell_rule"], "all");
    assert_eq!(m["root_sell"]["lots_sold"], root["meta"]["root_sell"]["lots_sold"]);
    assert_eq!(m["root_sell"]["alpha_sold"], root["meta"]["root_sell"]["alpha_sold"]);
    let ms = &m["miner_sell"];
    let num = |k: &str| -> u128 { ms[k].as_str().unwrap().parse().unwrap() };
    assert!(ms["lots_sold"].as_u64().unwrap() >= 1, "no miner lot was sold: {ms}");
    assert!(num("alpha_sold") > 0 && num("tao_received") > 0, "{ms}");
    assert_eq!(ms["lots_carried"].as_u64(), Some(0), "{ms}");
    assert_eq!(num("alpha_unsold_now"), 0, "{ms}");
    assert!(root["meta"].get("miner_sell").is_none());
    let (rs, rms) = (root["subnets"].as_object().unwrap(), rm["subnets"].as_object().unwrap());
    assert_eq!(rs.len(), rms.len());
    let mut further = 0;
    for (net, cells) in rms {
        assert!(cells.get("root-miner").is_some() && cells.get("root").is_none(), "netuid {net}: {cells}");
        let (a, b) = (&cells["root-miner"]["8"]["price_drop_pct"], &rs[net]["root"]["8"]["price_drop_pct"]);
        if let (Some(a), Some(b)) = (a.as_f64(), b.as_f64()) {
            if a > b {
                further += 1;
            }
        }
    }
    assert!(further >= 1, "no subnet's price fell further under root-miner");
}

/// --root-sell on this block: every block of its 8 has the chain's root sell flag on (each run
/// counts its flag-off blocks: 0), so the rule chain-flag runs exactly as the default all: the
/// same cells and the same root (and miner) sale. The flag-off path has its own fixture
/// (tests/simulate_root_flag_off.rs).
#[test]
fn with_the_flag_on_chain_flag_runs_as_all() {
    let d = Path::new(env!("CARGO_TARGET_TMPDIR")).join("simulate-root-flag-on");
    let _ = fs::remove_dir_all(&d);
    for s in ["root", "root-miner"] {
        let all = run(&d, s);
        let cf = run_with(&d, s, &format!("{s}-chain-flag"), &["--root-sell", "chain-flag"]);
        let (ma, mc) = (&all["meta"], &cf["meta"]);
        assert_eq!((ma["root_sell_rule"].as_str(), mc["root_sell_rule"].as_str()), (Some("all"), Some("chain-flag")), "{s}");
        for m in [ma, mc] {
            let c = &m["corrections"];
            assert_eq!((c["root_flag_off_blocks"].as_u64(), c["root_flag_recycle_undo"].as_u64()), (Some(0), Some(0)), "{s}: {c}");
            assert_eq!(m["correction_amounts_rao"]["root_flag_recycle_undone"], "0", "{s}");
        }
        assert_eq!(all["subnets"], cf["subnets"], "{s}: the cells differ between all and chain-flag");
        assert_eq!(ma["root_sell"], mc["root_sell"], "{s}");
        assert_eq!(ma.get("miner_sell"), mc.get("miner_sell"), "{s}");
    }
}
