//! The alpha_yield_pct read-out: the validators' alpha paid over a horizon per alpha staked, compounded.
//! Integers in rao, sums u128.
//!
//! S, the alpha on stake in netuid n. At block B, from the seed of B:
//!   S0 = TotalAlphaStaked[n], the chain's own total over all hotkeys.
//! S0 = 0 gives null with a named reason. An input the seed did not read is a named error, never a
//! silent 0 (an absent ValueQuery key reads as 0).
//!
//! The forecast pays no single hotkey, so that total stands still in it. What the forecast adds to the
//! stake is read from the alpha outside the pool (terms.rs alpha_outside):
//!   O = SubnetAlphaOut[n]
//!       - SubnetProtocolAlpha[n]
//!       - AlphaAssets.AlphaBurned[n]
//!       - PendingOwnerCut[n] - PendingServerEmission[n] - PendingGammaEmission[n]
//!         - PendingValidatorEmission[n] - PendingRootAlphaDivs[n]
//!       - the sum over targets of UnconvertedGammaEmission(n, target)
//!       - Lending.LongCollateralTotal[n]
//!   S = S0 + (O now) - (O at B)
//! O itself is no divisor: the alpha that an open long position (pallets/lending) lifted out of the pool is
//! in it and on no stake, so no payout goes to it. It stays as it is at B: no position opens or closes. The
//! collateral of the longs is on no stake either, and falls as they pay their interest (longs.rs): it is
//! taken off in O.
//!
//! The payouts of n are its drains in blocks (B, B+h]: the validator alpha a drain pays, and the S it
//! pays on, read just before the drain. Pending alpha not drained by B+h is in no payout. Root, owner and miner pay is in
//! no payout either (the drain observer sees PendingValidatorEmission only), but what of it stays
//! outstanding is part of the next S.
//!
//! alpha_yield_pct = 100 x y, with y = 0 at B and y' = y + (paid / S) x (1 + y) at each payout: every
//! staked alpha gets the same share of a payout, and the payout is staked on top. This is an average over
//! all staked alpha, before any validator's take, as the site counts it: S holds the miners' and the
//! owner's alpha too, which mostly lies on keys that earn no dividends. While that alpha makes S grow, y
//! is less than the sum of the payouts over S0; with nothing but the payouts added to S the two are equal.

use crate::drain::DrainRow;
use serde_json::{Map, Value};
use sp_io::hashing::{twox_64, twox_128};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Hasher {
    Identity,
    Twox64Concat,
}

/// A per-netuid MAP input of S (value: AlphaBalance, a SCALE u64).
#[derive(Clone, Copy, Debug)]
pub struct MapItem {
    pub pallet: &'static str,
    pub item: &'static str,
    pub hasher: Hasher,
}

const fn subtensor(item: &'static str) -> MapItem {
    MapItem { pallet: "SubtensorModule", item, hasher: Hasher::Identity }
}

/// S0: the chain's own total of the alpha on stake.
pub const STAKED: MapItem = subtensor("TotalAlphaStaked");

pub const ALPHA_OUT: MapItem = subtensor("SubnetAlphaOut");

/// The MAP subtrahends of O, in the order of the formula.
pub const SUBTRAHENDS: &[MapItem] = &[
    subtensor("SubnetProtocolAlpha"),
    MapItem { pallet: "AlphaAssets", item: "AlphaBurned", hasher: Hasher::Twox64Concat },
    subtensor("PendingOwnerCut"),
    subtensor("PendingServerEmission"),
    subtensor("PendingGammaEmission"),
    subtensor("PendingValidatorEmission"),
    subtensor("PendingRootAlphaDivs"),
];

/// The DMAP subtrahend: UnconvertedGammaEmission (source netuid, target netuid), Identity / Identity.
pub const UNCONVERTED_GAMMA: (&str, &str) = ("SubtensorModule", "UnconvertedGammaEmission");

pub fn item_prefix(pallet: &str, item: &str) -> Vec<u8> {
    [twox_128(pallet.as_bytes()).to_vec(), twox_128(item.as_bytes()).to_vec()].concat()
}

impl MapItem {
    pub fn key(&self, netuid: u16) -> Vec<u8> {
        let enc = netuid.to_le_bytes();
        let tail = match self.hasher {
            Hasher::Identity => enc.to_vec(),
            Hasher::Twox64Concat => [twox_64(&enc).to_vec(), enc.to_vec()].concat(),
        };
        [item_prefix(self.pallet, self.item), tail].concat()
    }
}

/// What a seed holds: every key it read (Some(raw) = present, None = read and absent) and the
/// prefixes whose keys it enumerated (the recorder pages every DMAP item of its manifest).
#[derive(Default)]
pub struct SeedView {
    pub kv: BTreeMap<Vec<u8>, Option<Vec<u8>>>,
    pub paged: BTreeSet<Vec<u8>>,
}

impl SeedView {
    /// From a seed's kv (0x-hex key -> 0x-hex value or null) and its manifest of declared items
    /// (decls.txt lines `pallet item kind ...`; a DMAP item's prefix is enumerated, record_seed.py
    /// build_keys + page_all).
    pub fn from_seed(kv: &Map<String, Value>, decls: &str) -> Result<SeedView, String> {
        let unhex = |s: &str| hex::decode(s.strip_prefix("0x").unwrap_or(s)).map_err(|e| format!("hex: {e}"));
        let mut view = SeedView::default();
        for (k, v) in kv {
            let val = match v {
                Value::Null => None,
                Value::String(s) => Some(unhex(s)?),
                other => return Err(format!("kv value not hex or null: {other}")),
            };
            view.kv.insert(unhex(k)?, val);
        }
        for line in decls.lines() {
            let t: Vec<&str> = line.split('#').next().unwrap_or("").split_whitespace().collect();
            if t.len() >= 3 && t[2] == "DMAP" {
                view.paged.insert(item_prefix(t[0], t[1]));
            }
        }
        Ok(view)
    }
}

/// Why S0 cannot be computed from a seed.
#[derive(Debug, PartialEq, Eq)]
pub enum ReadError {
    /// The key of `item` for `netuid` was not read into the seed.
    ItemNotRead { item: &'static str, netuid: u16 },
    /// The DMAP prefix of `item` was not enumerated (not a DMAP of the seed's manifest).
    PrefixNotRead { item: &'static str },
    /// A value that is not a SCALE u64 (8 bytes).
    BadValue { item: &'static str, netuid: u16, len: usize },
    /// A key under the DMAP prefix that is not prefix ++ source (2 bytes) ++ target (2 bytes).
    BadKey { item: &'static str, len: usize },
}

#[derive(Debug, PartialEq, Eq)]
pub enum S0 {
    Rao(u128),
    /// TotalAlphaStaked is 0: nothing is on stake.
    Null,
}

fn read_map(seed: &SeedView, it: &MapItem, netuid: u16) -> Result<u128, ReadError> {
    match seed.kv.get(&it.key(netuid)) {
        None => Err(ReadError::ItemNotRead { item: it.item, netuid }),
        Some(None) => Ok(0),
        Some(Some(raw)) => <[u8; 8]>::try_from(raw.as_slice())
            .map(|b| u128::from(u64::from_le_bytes(b)))
            .map_err(|_| ReadError::BadValue { item: it.item, netuid, len: raw.len() }),
    }
}

/// The sum over targets of UnconvertedGammaEmission(netuid, target).
pub fn unconverted_gamma_sum(seed: &SeedView, netuid: u16) -> Result<u128, ReadError> {
    let item = UNCONVERTED_GAMMA.1;
    let pfx = item_prefix(UNCONVERTED_GAMMA.0, item);
    if !seed.paged.contains(&pfx) {
        return Err(ReadError::PrefixNotRead { item });
    }
    let src = [pfx, netuid.to_le_bytes().to_vec()].concat();
    let mut sum = 0u128;
    for (k, v) in seed.kv.range(src.clone()..).take_while(|(k, _)| k.starts_with(&src)) {
        if k.len() != src.len() + 2 {
            return Err(ReadError::BadKey { item, len: k.len() });
        }
        sum += match v {
            None => 0,
            Some(raw) => <[u8; 8]>::try_from(raw.as_slice())
                .map(|b| u128::from(u64::from_le_bytes(b)))
                .map_err(|_| ReadError::BadValue { item, netuid, len: raw.len() })?,
        };
    }
    Ok(sum)
}

/// S0 of `netuid` at the seed's block B. The inputs of O must have been read too: S is made with them.
pub fn s0_at_b(seed: &SeedView, netuid: u16) -> Result<S0, ReadError> {
    read_map(seed, &ALPHA_OUT, netuid)?;
    for it in SUBTRAHENDS {
        read_map(seed, it, netuid)?;
    }
    unconverted_gamma_sum(seed, netuid)?;
    Ok(match read_map(seed, &STAKED, netuid)? {
        0 => S0::Null,
        staked => S0::Rao(staked),
    })
}

/// One payout: the validator alpha a drain of `netuid` pays in `block`, and the alpha on stake it pays
/// on (S just before the drain).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Payout {
    pub block: u32,
    pub netuid: u16,
    pub paid_rao: u64,
    pub base_rao: i128,
}

impl Payout {
    pub fn new(d: &DrainRow, base_rao: i128) -> Self {
        Payout { block: d.block, netuid: d.netuid, paid_rao: d.drained_rao, base_rao }
    }
}

/// The validators' alpha paid on `netuid` in blocks (b, b + h] per alpha staked, compounded, in percent:
/// its payouts in block order, each one over the stake just before it. None when alpha was paid on a base
/// that is not positive.
pub fn alpha_yield_pct(payouts: &[Payout], netuid: u16, b: u32, h: u32) -> Option<f64> {
    let end = u64::from(b) + u64::from(h);
    let mut y = 0.0f64;
    for p in payouts.iter().filter(|p| p.netuid == netuid && p.block > b && u64::from(p.block) <= end && p.paid_rao > 0) {
        if p.base_rao <= 0 {
            return None;
        }
        y += p.paid_rao as f64 / p.base_rao as f64 * (1.0 + y);
    }
    Some(100.0 * y)
}

/// The rows of a `run --drain-log` file (header `block,netuid,drained_rao`).
pub fn parse_drain_log(text: &str) -> Result<Vec<DrainRow>, String> {
    let mut lines = text.lines();
    if lines.next() != Some(crate::drain::CSV_HEADER) {
        return Err("drain log header".into());
    }
    lines
        .map(|l| {
            let t: Vec<&str> = l.split(',').collect();
            match t[..] {
                [b, n, d] => Ok(DrainRow {
                    block: b.parse().map_err(|e| format!("block {b}: {e}"))?,
                    netuid: n.parse().map_err(|e| format!("netuid {n}: {e}"))?,
                    drained_rao: d.parse().map_err(|e| format!("drained_rao {d}: {e}"))?,
                }),
                _ => Err(format!("drain log row: {l}")),
            }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::drain::{Ev, analyze_block, csv_row};

    const N: u16 = 93;

    /// The inputs of S for netuid 93, written out by hand (rao): 4,000 alpha outside the pool, of which
    /// 3,000 are on stake and 1,000 in open long positions. Two UnconvertedGammaEmission
    /// targets (93 -> 28 has the shape of pair 3's SN93 -> 28 entry, 539,999,846 rao), plus
    /// entries of other sources that must not count (28 -> 93, and 349 -> 28: 349 = 0x015d shares
    /// its first byte with 93 = 0x005d).
    fn inputs() -> Vec<(Vec<u8>, Option<u64>)> {
        let id = |item: &str, n: u16| [item_prefix("SubtensorModule", item), n.to_le_bytes().to_vec()].concat();
        let uge = |s: u16, t: u16| {
            [item_prefix("SubtensorModule", "UnconvertedGammaEmission"), s.to_le_bytes().to_vec(), t.to_le_bytes().to_vec()]
                .concat()
        };
        let burned = [item_prefix("AlphaAssets", "AlphaBurned"), twox_64(&N.to_le_bytes()).to_vec(), N.to_le_bytes().to_vec()].concat();
        vec![
            (id("SubnetAlphaOut", N), Some(4_515_600_000_000)),
            (id("SubnetProtocolAlpha", N), Some(400_000_000_000)),
            (burned, Some(100_000_000_000)),
            (id("PendingOwnerCut", N), Some(1_000_000_000)),
            (id("PendingServerEmission", N), Some(2_000_000_000)),
            (id("PendingGammaEmission", N), Some(3_000_000_000)),
            (id("PendingValidatorEmission", N), Some(4_000_000_000)),
            (id("PendingRootAlphaDivs", N), Some(5_000_000_000)),
            (uge(93, 28), Some(539_999_846)),
            (uge(93, 64), Some(60_000_154)),
            (uge(28, 93), Some(777_777)),
            (uge(349, 28), Some(888_888)),
            (id("TotalAlphaStaked", N), Some(3_000_000_000_000)),
        ]
    }

    /// Where TotalAlphaStaked is in `inputs`.
    const AT_STAKED: usize = 12;

    fn view(entries: &[(Vec<u8>, Option<u64>)], paged: bool) -> SeedView {
        let mut v = SeedView::default();
        for (k, val) in entries {
            v.kv.insert(k.clone(), val.map(|x| x.to_le_bytes().to_vec()));
        }
        if paged {
            v.paged.insert(item_prefix("SubtensorModule", "UnconvertedGammaEmission"));
        }
        v
    }

    fn with(entries: &[(Vec<u8>, Option<u64>)], i: usize, val: Option<u64>) -> Vec<(Vec<u8>, Option<u64>)> {
        let mut e = entries.to_vec();
        e[i].1 = val;
        e
    }

    /// `rows` as payouts, the i-th on `bases[i]`.
    fn paid(rows: &[DrainRow], bases: &[i128]) -> Vec<Payout> {
        assert_eq!(rows.len(), bases.len());
        rows.iter().zip(bases).map(|(d, s)| Payout::new(d, *s)).collect()
    }

    fn near(got: Option<f64>, want: f64) {
        let got = got.expect("a yield");
        assert!((got - want).abs() < 1e-13, "{got} is not {want}");
    }

    /// The test vector: S0, the payouts and the yield over 2 epochs, the expected numbers written by hand.
    #[test]
    fn test_vector_two_epochs() {
        // The chain's own total. The 4,000 alpha outside the pool are 1,000 more: those are on no stake.
        let s0 = s0_at_b(&view(&inputs(), true), N).unwrap();
        assert_eq!(s0, S0::Rao(3_000_000_000_000));

        // The drain trail (PendingValidatorEmission writes), B = 1000, h = 360:
        //   1000 = B:     0 -> 7,000, drain 7,000            (at B: not in (B, B+h])
        //   1001:         0 -> 1,000,000,000
        //   1180:         1,000,000,000 -> 2,000,000,000, drain 2,000,000,000     (epoch 1)
        //   1181:         0 -> 300,000,000
        //   1200:         netuid 28: 0 -> 55,555, drain 55,555 (another subnet)
        //   1340:         300,000,000 -> 1,000,000,000, drain 1,000,000,000       (epoch 2)
        //   1350:         0 -> 888,888,888 (accrued after the last drain, not drained by B+h)
        //   1361 = B+h+1: 888,888,888 -> 999,999,999, drain 999,999,999 (after B+h)
        let w = |n: u16, old: u64, new: u64| Ev::Write { item: crate::drain::VALIDATOR, netuid: n, old, new, removed: false };
        let m = Ev::PhaseMark;
        let blocks: Vec<(u32, Vec<Ev>, Vec<u16>)> = vec![
            (1000, vec![w(N, 0, 7_000), m.clone(), w(N, 7_000, 0)], vec![N]),
            (1001, vec![w(N, 0, 1_000_000_000), m.clone()], vec![]),
            (1180, vec![w(N, 1_000_000_000, 2_000_000_000), m.clone(), w(N, 2_000_000_000, 0)], vec![N]),
            (1181, vec![w(N, 0, 300_000_000), m.clone()], vec![]),
            (1200, vec![w(28, 0, 55_555), m.clone(), w(28, 55_555, 0)], vec![28]),
            (1340, vec![w(N, 300_000_000, 1_000_000_000), m.clone(), w(N, 1_000_000_000, 0)], vec![N]),
            (1350, vec![w(N, 0, 888_888_888), m.clone()], vec![]),
            (1361, vec![w(N, 888_888_888, 999_999_999), m.clone(), w(N, 999_999_999, 0)], vec![N]),
        ];
        let mut csv = format!("{}\n", crate::drain::CSV_HEADER);
        for (t, evs, stepped) in &blocks {
            let r = analyze_block(*t, evs, stepped);
            assert!(r.errors.is_empty(), "{:?}", r.errors);
            for d in &r.drains {
                csv.push_str(&csv_row(d));
                csv.push('\n');
            }
        }
        let rows = parse_drain_log(&csv).unwrap();
        assert_eq!(rows.len(), 5);
        // In (B, B+h] netuid 93 pays 2,000,000,000 (epoch 1) and 1,000,000,000 rao (epoch 2). The rows at B,
        // of netuid 28 and after B+h must not count: their base of 1 rao would show at once.
        const S: i128 = 3_000_000_000_000;
        // Nothing but the payouts is added to the stake: the second one is paid on S0 + 2,000,000,000, and
        // the yield is the sum over S0: 100 x 3,000,000,000 / 3,000,000,000,000 = 0.1.
        near(alpha_yield_pct(&paid(&rows, &[1, S, 1, S + 2_000_000_000, 1]), N, 1000, 360), 0.1);
        // At the second payout the stake is 4,000 alpha (others' alpha came in): 2/3000, then 1/4000 of a
        // stake grown by 2/3000: 0.000666... + 0.00025 x 1.000666... = 0.00091683333..., in percent:
        near(alpha_yield_pct(&paid(&rows, &[1, S, 1, 4_000_000_000_000, 1]), N, 1000, 360), 0.091683333333333333);
    }

    /// The rule by hand, in whole alpha: 1,000 staked, and a payout of 100: 10 percent. Then the owner and
    /// the miners bring the stake to 2,000, and the next payout of 100 is 5 percent. 1.10 x 1.05 = 1.155, so
    /// one alpha has grown by 15.5 percent. The sum of the payouts over the opening stake would say 20.
    #[test]
    fn a_payout_is_shared_by_the_stake_of_that_moment() {
        const A: u64 = 1_000_000_000;
        let p = |block: u32, paid: u64, base: u64| Payout { block, netuid: 5, paid_rao: paid * A, base_rao: i128::from(base * A) };
        let rows = [p(360, 100, 1_000), p(720, 100, 2_000)];
        near(alpha_yield_pct(&rows, 5, 0, 720), 15.5);
        // One payout alone is the rate of its epoch: 0.25 alpha a block for 360 blocks on 1,000 alpha is
        // 9 percent, and at that rate a day (20 such epochs) is 100 x 7200 x 0.25 / 1,000 = 180 percent.
        let one = alpha_yield_pct(&[p(360, 90, 1_000)], 5, 0, 360).unwrap();
        assert_eq!(one, 9.0);
        assert_eq!(20.0 * one, 100.0 * 7200.0 * 0.25 / 1000.0);
        // Nothing paid: 0. Nothing paid on an empty base: still 0. Alpha paid on an empty base: no yield.
        assert_eq!(alpha_yield_pct(&[], 5, 0, 720), Some(0.0));
        assert_eq!(alpha_yield_pct(&[p(360, 0, 0)], 5, 0, 720), Some(0.0));
        assert_eq!(alpha_yield_pct(&[p(360, 1, 0)], 5, 0, 720), None);
    }

    #[test]
    fn horizon_edges() {
        // Payouts of netuid 5 at B, B+1, B+h, B+h+1: only B+1 and B+h are in (B, B+h]. On a stake of 1,000
        // that only the payouts add to: 10, then 100 on 1,010, so 100 x 110 / 1,000 = 11 percent.
        let p = |block: u32, paid_rao: u64, base_rao: i128| Payout { block, netuid: 5, paid_rao, base_rao };
        let rows = [p(1000, 1, 1_000), p(1001, 10, 1_000), p(1360, 100, 1_010), p(1361, 1_000, 1_110)];
        near(alpha_yield_pct(&rows, 5, 1000, 360), 11.0);
        assert_eq!(alpha_yield_pct(&rows, 6, 1000, 360), Some(0.0));
    }

    #[test]
    fn refuses_an_item_not_read() {
        // Drop each MAP input in turn: the error names it.
        let all = inputs();
        let names = ["SubnetAlphaOut", "SubnetProtocolAlpha", "AlphaBurned", "PendingOwnerCut", "PendingServerEmission",
            "PendingGammaEmission", "PendingValidatorEmission", "PendingRootAlphaDivs"];
        for (i, name) in names.iter().enumerate().chain([(AT_STAKED, &"TotalAlphaStaked")]) {
            let mut e = all.clone();
            e.remove(i);
            assert_eq!(s0_at_b(&view(&e, true), N), Err(ReadError::ItemNotRead { item: *name, netuid: N }), "{name}");
        }
        // The UnconvertedGammaEmission prefix was not enumerated.
        assert_eq!(
            s0_at_b(&view(&all, false), N),
            Err(ReadError::PrefixNotRead { item: "UnconvertedGammaEmission" })
        );
        // A key read and absent (null) is a real 0, and what is outside the pool does not move S0.
        assert_eq!(s0_at_b(&view(&with(&all, 1, None), true), N), Ok(S0::Rao(3_000_000_000_000)));
    }

    /// Nothing on stake, the chain's total at 0 or without a key: no yield, whatever is outside the pool.
    #[test]
    fn nothing_on_stake_is_null() {
        for none in [Some(0), None] {
            assert_eq!(s0_at_b(&view(&with(&inputs(), AT_STAKED, none), true), N), Ok(S0::Null));
        }
        assert_eq!(s0_at_b(&view(&with(&inputs(), AT_STAKED, Some(1)), true), N), Ok(S0::Rao(1)));
    }

    #[test]
    fn keys_match_the_runtime() {
        use node_subtensor_runtime::Runtime;
        use subtensor_runtime_common::NetUid;
        let n = NetUid::from(N);
        let typed = [
            pallet_subtensor::SubnetProtocolAlpha::<Runtime>::hashed_key_for(n),
            pallet_alpha_assets::AlphaBurned::<Runtime>::hashed_key_for(n),
            pallet_subtensor::PendingOwnerCut::<Runtime>::hashed_key_for(n),
            pallet_subtensor::PendingServerEmission::<Runtime>::hashed_key_for(n),
            pallet_subtensor::PendingGammaEmission::<Runtime>::hashed_key_for(n),
            pallet_subtensor::PendingValidatorEmission::<Runtime>::hashed_key_for(n),
            pallet_subtensor::PendingRootAlphaDivs::<Runtime>::hashed_key_for(n),
        ];
        assert_eq!(ALPHA_OUT.key(N), pallet_subtensor::SubnetAlphaOut::<Runtime>::hashed_key_for(n));
        assert_eq!(STAKED.key(N), pallet_subtensor::TotalAlphaStaked::<Runtime>::hashed_key_for(n));
        assert_eq!(SUBTRAHENDS.len(), typed.len());
        for (it, k) in SUBTRAHENDS.iter().zip(typed.iter()) {
            assert_eq!(&it.key(N), k, "{}", it.item);
        }
        assert_eq!(
            [item_prefix(UNCONVERTED_GAMMA.0, UNCONVERTED_GAMMA.1), N.to_le_bytes().to_vec(), 28u16.to_le_bytes().to_vec()]
                .concat(),
            pallet_subtensor::UnconvertedGammaEmission::<Runtime>::hashed_key_for(n, NetUid::from(28u16))
        );
        // The test vector's hand-built keys are the runtime's keys too.
        let e = inputs();
        assert_eq!(e[0].0, ALPHA_OUT.key(N));
        assert_eq!(e[AT_STAKED].0, STAKED.key(N));
        for (i, it) in SUBTRAHENDS.iter().enumerate() {
            assert_eq!(e[i + 1].0, it.key(N), "{}", it.item);
        }
    }

    #[test]
    fn view_from_seed_and_manifest() {
        let mut kv = Map::new();
        let k = |b: &[u8]| format!("0x{}", hex::encode(b));
        kv.insert(k(&ALPHA_OUT.key(1)), Value::String(k(&9u64.to_le_bytes())));
        kv.insert(k(&SUBTRAHENDS[0].key(1)), Value::Null);
        let decls = "SubtensorModule SubnetAlphaOut MAP Identity NetUid x\nSubtensorModule UnconvertedGammaEmission DMAP Identity,Identity NetUid,NetUid x\n";
        let v = SeedView::from_seed(&kv, decls).unwrap();
        assert_eq!(v.kv.len(), 2);
        assert_eq!(v.kv.get(&SUBTRAHENDS[0].key(1)), Some(&None));
        assert_eq!(v.paged.len(), 1);
        assert!(v.paged.contains(&item_prefix("SubtensorModule", "UnconvertedGammaEmission")));
        assert_eq!(unconverted_gamma_sum(&v, 1), Ok(0));
        assert!(SeedView::from_seed(&kv, "").unwrap().paged.is_empty());
    }

    #[test]
    fn unconverted_gamma_bad_key_is_refused() {
        // A key under netuid 93 source prefix that is not prefix ++ source ++ target (2 bytes).
        let mut e = inputs();
        let bad = [item_prefix("SubtensorModule", "UnconvertedGammaEmission"), N.to_le_bytes().to_vec(), vec![1, 2, 3]].concat();
        e.push((bad, Some(5)));
        assert_eq!(s0_at_b(&view(&e, true), N), Err(ReadError::BadKey { item: "UnconvertedGammaEmission", len: 37 }));
    }

    /// The opening pending at B is carried over, not drained at B: the first drain in the horizon
    /// pays it together with the accruals after B (the trail starts at the seed's 4,000,000,000).
    #[test]
    fn opening_pending_carried_over_counts() {
        let w = |old: u64, new: u64| Ev::Write { item: crate::drain::VALIDATOR, netuid: N, old, new, removed: false };
        let m = Ev::PhaseMark;
        // B = 1000. PendingValidatorEmission[93] at B = 4,000,000,000 (the seed value above).
        //   1001: 4,000,000,000 -> 4,100,000,000
        //   1002: 4,100,000,000 -> 4,200,000,000, drain 4,200,000,000 (the opening 4e9 + 2e8)
        //   1003: 0 -> 100,000,000 (not drained by B + h = 1003)
        let blocks: Vec<(u32, Vec<Ev>, Vec<u16>)> = vec![
            (1001, vec![w(4_000_000_000, 4_100_000_000), m.clone()], vec![]),
            (1002, vec![w(4_100_000_000, 4_200_000_000), m.clone(), w(4_200_000_000, 0)], vec![N]),
            (1003, vec![w(0, 100_000_000), m.clone()], vec![]),
        ];
        let mut rows = Vec::new();
        for (t, evs, stepped) in &blocks {
            let r = analyze_block(*t, evs, stepped);
            assert!(r.errors.is_empty(), "{:?}", r.errors);
            rows.extend(r.drains);
        }
        // One payout of 4,200,000,000 rao on S0: 100 x 4.2e9 / 3e12 = 0.14.
        near(alpha_yield_pct(&paid(&rows, &[3_000_000_000_000]), N, 1000, 3), 0.14);
    }
}
