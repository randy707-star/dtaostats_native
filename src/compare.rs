//! The comparison run (`simulate --compare <rules>`, fast engine only): two rules by which the file of
//! dtaostats.io counts stand in for the chain's own, so that the two files can be laid side by side. They were
//! read out of that file's numbers (22 December 2026, runtime 601), not told by the site: docs/checks.md.
//! - `old-sharing`: a subnet's share of the TAO is its moving price times (1 - its miner burn), over the sum of all
//!   subnets, with no discount for recent buying. Then the price gate, share / (1 + (bar / share)^3), around a
//!   bar that starts at the chain's stored one and becomes the 48th largest of these shares at every block that
//!   is a multiple of 360. Then a subnet whose emission is switched off gets nothing, and the others share the
//!   whole block emission.
//! - `validators-keep:<percent>`: validators keep this one part of every root payout, on every subnet.
//!
//! It is never a forecast of this program. The result says so (meta.comparison), the loop refuses a result with
//! that key (tools/loop/simrunner.py), and no setting of the service passes the option on. Without the option
//! nothing here runs.

use super::*;
use pallet_subtensor::{EmissionGateBar, MinerBurned, SubnetEmissionEnabled};

/// The rank of the share the bar is set to, the blocks between two updates of it, and the gate's exponent.
const BAR_RANK: usize = 48;
const BAR_EVERY: u32 = 360;
const GATE_EXPONENT: i32 = 3;

/// The rules of one comparison run, as given.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Compare {
    pub old_sharing: bool,
    /// What validators keep of every root payout, in percent.
    pub validators_keep: Option<f64>,
}

impl Compare {
    /// `--compare`: old-sharing, validators-keep:<percent>, or both with a comma between.
    pub fn parse(v: &str) -> Result<Compare, String> {
        let mut out = Compare::default();
        for rule in v.split(',') {
            match rule.split_once(':') {
                None if rule == "old-sharing" && !out.old_sharing => out.old_sharing = true,
                Some(("validators-keep", x)) if out.validators_keep.is_none() => {
                    let pct = x.parse::<f64>().ok().filter(|p| (0.0..100.0).contains(p));
                    out.validators_keep = Some(pct.ok_or_else(|| format!("--compare validators-keep takes a percentage from 0 to under 100, not {x}"))?);
                }
                _ => return Err(format!("--compare takes old-sharing and validators-keep:<percent>, each once, with a comma between, not {v}")),
            }
        }
        Ok(out)
    }

    /// meta.comparison: that this is no forecast of this program, and the rules in force.
    pub fn meta(&self) -> Value {
        let mut rules = Vec::new();
        if self.old_sharing {
            rules.push("old-sharing: a subnet's share of the TAO is its moving price times (1 - its miner burn), over the sum of all subnets, with no discount for recent buying; the price gate stands at the 48th largest of these shares".to_string());
        }
        if let Some(pct) = self.validators_keep {
            rules.push(format!("validators-keep: validators keep {pct} % of every root payout, on every subnet"));
        }
        json!({
            "what": "a comparison, not a forecast of this program: these rules, by which the file of dtaostats.io counts, stand in for the chain's own",
            "rules": rules,
        })
    }
}

/// True when `dir` is where the loop keeps the files it serves, or the forecast it carries.
pub fn is_service_folder(dir: &Path) -> bool {
    ["dtaostats.json", "latest.json"].iter().any(|f| dir.join(f).exists())
}

/// The rule old-sharing through a run: the bar of its gate stays from step to step.
pub struct OldSharing {
    bar: f64,
}

impl OldSharing {
    /// At the start block, with the chain's stored bar.
    pub fn new() -> OldSharing {
        OldSharing { bar: EmissionGateBar::<Runtime>::get().to_num::<f64>() }
    }

    /// A block emission of `e1` rao over the subnets `emit`, at the current state and block.
    pub fn emissions(&mut self, emit: &[NetUid], e1: u64) -> BTreeMap<NetUid, U96F32> {
        let cut: BTreeMap<NetUid, f64> = emit
            .iter()
            .map(|n| {
                let price = SubtensorModule::get_moving_alpha_price(*n).to_num::<f64>();
                (*n, price * (1.0 - MinerBurned::<Runtime>::get(*n).to_num::<f64>()).max(0.0))
            })
            .collect();
        let sum: f64 = cut.values().sum();
        let share = |x: f64| if sum > 0.0 { x / sum } else { 0.0 };
        if System::block_number() % BAR_EVERY == 0 {
            let mut shares: Vec<f64> = cut.values().map(|x| share(*x)).filter(|s| *s > 0.0).collect();
            shares.sort_by(|a, b| b.total_cmp(a));
            if let Some(s) = shares.get(BAR_RANK - 1).or(shares.last()) {
                self.bar = *s;
            }
        }
        let gated: BTreeMap<NetUid, f64> = cut
            .iter()
            .map(|(n, x)| {
                let s = share(*x);
                let on = s > 0.0 && SubnetEmissionEnabled::<Runtime>::get(*n);
                (*n, if on { s / (1.0 + (self.bar / s).powi(GATE_EXPONENT)) } else { 0.0 })
            })
            .collect();
        let sum: f64 = gated.values().sum();
        gated.iter().map(|(n, x)| (*n, U96F32::saturating_from_num(if sum > 0.0 { e1 as f64 * x / sum } else { 0.0 }))).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_rules_parse_and_the_meta_names_them() {
        let both = Compare::parse("old-sharing,validators-keep:8.94").unwrap();
        assert_eq!(both, Compare { old_sharing: true, validators_keep: Some(8.94) });
        assert_eq!(Compare::parse("validators-keep:8.94,old-sharing"), Ok(both));
        assert_eq!(Compare::parse("validators-keep:0"), Ok(Compare { old_sharing: false, validators_keep: Some(0.0) }));
        let m = both.meta();
        assert!(m["what"].as_str().unwrap().starts_with("a comparison, not a forecast of this program"));
        let rules: Vec<&str> = m["rules"].as_array().unwrap().iter().map(|r| r.as_str().unwrap()).collect();
        assert_eq!(rules.len(), 2);
        assert!(rules[0].starts_with("old-sharing: ") && rules[1].contains("8.94 %"), "{rules:?}");
        assert_eq!(Compare::parse("old-sharing").unwrap().meta()["rules"].as_array().unwrap().len(), 1);
        for bad in ["", "sharing", "old-sharing:1", "old-sharing,old-sharing", "old-sharing,", "validators-keep", "validators-keep:1,validators-keep:2"] {
            assert!(Compare::parse(bad).unwrap_err().contains("each once"), "{bad}");
        }
        for bad in ["validators-keep:", "validators-keep:x", "validators-keep:100", "validators-keep:-1", "validators-keep:NaN", "validators-keep:inf"] {
            assert!(Compare::parse(bad).unwrap_err().contains("from 0 to under 100"), "{bad}");
        }
    }

    /// old-sharing on a recorded block (golden601a), against a count by hand on three subnets: the whole block
    /// emission is shared out, a subnet that burns all its miners' alpha or is switched off gets nothing, one that
    /// burns half gets less than half of what the chain gives it, and the bar moves only at a multiple of 360.
    #[test]
    fn old_sharing_cuts_by_the_miner_burn_and_shares_out_the_whole_block() {
        let seed = crate::load_seed(concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/golden601a/seed-9778360.json"));
        let (storage, _) = crate::try_seed_storage_as(&seed, u32::try_from(seed.spec).ok()).expect("the golden601a seed");
        sp_io::TestExternalities::new(storage).execute_with(|| {
            let emit: Vec<NetUid> = crate::emit_set().into_iter().map(NetUid::from).collect();
            let e1 = 500_000_000u64;
            let chain = crate::emission::view().emissions(U96F32::saturating_from_num(e1));
            let mut rule = OldSharing::new();
            let stored = EmissionGateBar::<Runtime>::get().to_num::<f64>();
            assert!(stored > 0.0 && rule.bar == stored);
            System::set_block_number(9_778_361);
            let got = rule.emissions(&emit, e1);
            assert_eq!(rule.bar, stored, "not a multiple of 360");
            let rao = |m: &BTreeMap<NetUid, U96F32>, n: NetUid| m[&n].to_num::<f64>();
            assert_eq!((got.len(), emit.len()), (139, 139));
            assert!((got.values().map(|x| x.to_num::<f64>()).sum::<f64>() - e1 as f64).abs() < 1.0);
            let burn = |n: NetUid| MinerBurned::<Runtime>::get(n).to_num::<f64>();
            let all_burned: Vec<NetUid> = emit.iter().copied().filter(|n| burn(*n) >= 1.0).collect();
            assert!(!all_burned.is_empty() && all_burned.iter().all(|n| rao(&got, *n) == 0.0));
            let half = NetUid::from(80);
            assert!((burn(half) - 0.5).abs() < 0.01, "{}", burn(half));
            assert!(rao(&got, half) < 0.5 * rao(&chain, half), "{} {}", rao(&got, half), rao(&chain, half));

            // by hand: two subnets' ratio is that of their gated cut prices
            let gated = |n: u16| {
                let cut = |n: NetUid| SubtensorModule::get_moving_alpha_price(n).to_num::<f64>() * (1.0 - burn(n)).max(0.0);
                let s = cut(NetUid::from(n)) / emit.iter().map(|x| cut(*x)).sum::<f64>();
                s.powi(4) / (s.powi(3) + stored.powi(3))
            };
            let (a, b) = (NetUid::from(64), NetUid::from(4));
            assert!((rao(&got, a) / rao(&got, b) - gated(64) / gated(4)).abs() < 1e-6);

            SubnetEmissionEnabled::<Runtime>::insert(a, false);
            let off = rule.emissions(&emit, e1);
            assert_eq!(rao(&off, a), 0.0);
            assert!(rao(&off, b) > rao(&got, b));
            assert!((off.values().map(|x| x.to_num::<f64>()).sum::<f64>() - e1 as f64).abs() < 1.0);

            System::set_block_number(9_778_680);
            rule.emissions(&emit, e1);
            assert!(rule.bar != stored && (rule.bar / stored - 1.0).abs() < 0.5, "{} {stored}", rule.bar);
            assert_eq!(rule.emissions(&[], e1).len(), 0);
        });
    }
}
