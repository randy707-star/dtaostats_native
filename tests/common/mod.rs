//! Shared by the simulate test files (cargo builds tests/common as a module of each test that
//! names it, not as a test of its own):
//! - the fast engine's k = 1 bar and the cell compare that applies it;
//! - the synthetic flag-off seed: golden-2's seed with one scripted edit.
#![allow(dead_code)]

use serde_json::{Value, json};
use std::fs;
use std::path::{Path, PathBuf};

/// The k = 1 tolerance, from the measured gap (golden601a, 720 blocks, subtensor 601): price_drop_pct at
/// most 0.0016 percentage points apart (subnet 141 at block 720), alpha_yield_pct at most 5.1e-5 pct
/// relative. On the older golden-2 block the price gap was 0.017 points (subnet 76 at block 360), so
/// the bound stays at 0.05; both bounds are far under the forecast's accuracy bar.
pub const PRICE_DROP_PP: f64 = 0.05;
pub const ALPHA_YIELD_REL_PCT: f64 = 0.001;

/// Every cell of `scenario` at `horizons` in the exact file against the fast file, within the
/// k = 1 bar; a cell null in one engine only fails. Returns the number of cells compared.
pub fn cells_follow(exact: &Value, fast: &Value, scenario: &str, horizons: &[&str]) -> usize {
    let (es, fs_) = (exact["subnets"].as_object().unwrap(), fast["subnets"].as_object().unwrap());
    assert_eq!(es.len(), fs_.len());
    let mut compared = 0;
    for (net, cells) in es {
        for h in horizons {
            let (e, f) = (&cells[scenario][*h], &fs_[net][scenario][*h]);
            for col in ["price_drop_pct", "alpha_yield_pct"] {
                match (e[col].as_f64(), f[col].as_f64()) {
                    (None, None) => {}
                    (Some(x), Some(y)) if col == "price_drop_pct" => {
                        assert!((x - y).abs() <= PRICE_DROP_PP, "netuid {net} h {h} {col}: exact {x} fast {y}");
                        compared += 1;
                    }
                    (Some(x), Some(y)) => {
                        let rel = if x == 0.0 { (y - x).abs() } else { (y - x).abs() / x.abs() * 100.0 };
                        assert!(rel <= ALPHA_YIELD_REL_PCT, "netuid {net} h {h} {col}: exact {x} fast {y}");
                        compared += 1;
                    }
                    (x, y) => panic!("netuid {net} h {h} {col}: one engine is null: exact {x:?} fast {y:?}"),
                }
            }
        }
    }
    compared
}

fn hex(b: &[u8]) -> String {
    format!("0x{}", b.iter().map(|x| format!("{x:02x}")).collect::<String>())
}

/// SubtensorModule.<item> of netuid n: twox128 of the pallet and of the item, then the netuid as
/// the Identity hasher keys it (its u16, little-endian).
fn subnet_key(item: &str, n: u16) -> String {
    let k = [
        sp_io::hashing::twox_128(b"SubtensorModule").as_slice(),
        sp_io::hashing::twox_128(item.as_bytes()).as_slice(),
        n.to_le_bytes().as_slice(),
    ]
    .concat();
    hex(&k)
}

/// The bytes of a 0x hex value.
fn hex_bytes(h: &str) -> Vec<u8> {
    let s = h.strip_prefix("0x").unwrap_or_else(|| panic!("not 0x hex: {h}"));
    assert_eq!(s.len() % 2, 0, "odd hex: {h}");
    (0..s.len()).step_by(2).map(|i| u8::from_str_radix(&s[i..i + 2], 16).unwrap_or_else(|e| panic!("{h}: {e}"))).collect()
}

/// An I96F32 as the seed holds it: 16 bytes, little-endian, two's complement (its bits).
fn i96f32_bits(h: &str) -> i128 {
    let b: [u8; 16] = hex_bytes(h).try_into().unwrap_or_else(|_| panic!("an I96F32 is 16 bytes: {h}"));
    i128::from_le_bytes(b)
}

/// The seed's non-root netuids.
fn non_root(seed: &Value) -> Vec<u16> {
    seed["netuids"]
        .as_array()
        .expect("the seed's netuids")
        .iter()
        .map(|v| u16::try_from(v.as_u64().expect("a netuid")).expect("a u16 netuid"))
        .filter(|n| *n != 0)
        .collect()
}

/// The seed's SubnetMovingPrice entries of its non-root subnets (key, I96F32 bits); a key with
/// no value (null or absent) is the chain's default 0 and is left out.
fn moving_prices(seed: &Value) -> Vec<(String, i128)> {
    let kv = seed["kv"].as_object().expect("the seed's kv");
    non_root(seed)
        .into_iter()
        .filter_map(|n| {
            let k = subnet_key("SubnetMovingPrice", n);
            let bits = kv.get(&k).and_then(Value::as_str).map(i96f32_bits)?;
            Some((k, bits))
        })
        .collect()
}

/// The root sell flag's sum as the chain takes it, in TAO per alpha: get_moving_alpha_price
/// (stake_utils.rs) is 1 for a subnet of SubnetMechanism 0 and its SubnetMovingPrice (I96F32,
/// 32 fraction bits; default 0) otherwise. A SubnetMechanism key with no value counts 1 too, the
/// larger of the two, so the sum holds whatever that default is. The chain sums the subnets it
/// emits to; they are among the seed's non-root subnets and every term is at least 0, so this sum
/// over all of them is at least the chain's.
fn chain_price_sum(seed: &Value) -> f64 {
    let kv = seed["kv"].as_object().expect("the seed's kv");
    non_root(seed)
        .into_iter()
        .map(|n| {
            let mech = kv.get(&subnet_key("SubnetMechanism", n)).and_then(Value::as_str).map(|h| {
                let b: [u8; 2] = hex_bytes(h).try_into().unwrap_or_else(|_| panic!("a SubnetMechanism is a u16: {h}"));
                u16::from_le_bytes(b)
            });
            match mech {
                None | Some(0) => 1.0,
                Some(_) => kv
                    .get(&subnet_key("SubnetMovingPrice", n))
                    .and_then(Value::as_str)
                    .map_or(0.0, |h| i96f32_bits(h) as f64 / 4_294_967_296.0),
            }
        })
        .sum()
}

/// The synthetic flag-off seed: the seed at `src` (a byte copy of a recorded fixture), with one
/// scripted edit: every non-root subnet's SubnetMovingPrice halved (its bits, rounded down).
/// The chain's root sell flag is on only while the moving prices of the subnets it emits to
/// sum to more than 1 (run_coinbase.rs get_network_root_sell_flag), so a source above 1 and a
/// halved chain_price_sum of 1 or less turn it off; halving every price keeps each subnet's
/// emission share (its moving price over the sum). Whether it stays off for every block of a
/// run, the run's own counts say. Written as dir/synthetic-flag-off-<block>.json, named
/// "synthetic" inside.
pub fn flag_off_seed(src: &Path, dir: &Path) -> PathBuf {
    let mut seed: Value = serde_json::from_slice(&fs::read(src).unwrap()).unwrap();
    let mp = moving_prices(&seed);
    assert!(!mp.is_empty(), "{}: no SubnetMovingPrice entry", src.display());
    let before = chain_price_sum(&seed);
    assert!(before > 1.0, "{}: the moving prices sum to {before}, so the flag is not on and halving them tests nothing", src.display());
    for (k, x) in &mp {
        assert!(*x >= 0, "{k}: a negative moving price, bits {x}");
        seed["kv"][k.as_str()] = json!(hex(&(x / 2).to_le_bytes()));
    }
    assert_eq!(moving_prices(&seed).len(), mp.len());
    let after = chain_price_sum(&seed);
    assert!(after <= 1.0, "the halved moving prices sum to {after} as the chain's flag takes them, above 1");
    seed["synthetic"] = json!(format!(
        "flag-off: {} with every SubnetMovingPrice halved ({} entries, flag sum {before} to {after}), by tests/common/mod.rs flag_off_seed",
        src.file_name().unwrap().to_string_lossy(),
        mp.len()
    ));
    let p = dir.join(format!("synthetic-flag-off-{}.json", seed["block"]));
    fs::write(&p, serde_json::to_vec(&seed).unwrap()).unwrap();
    p
}
