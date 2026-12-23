//! The chain's emission split, for the code that does not run the whole block hook (src/terms.rs and
//! src/ff.rs): who gets how much TAO emission, and how a subnet's alpha out is divided.
//!
//! Since subtensor 508 the runtime keeps get_subnet_block_emissions, get_network_root_sell_flag and
//! update_root_prop for its own tests only. The same numbers come from its public, read-only view of
//! the emission gate, get_all_emission_gate_info (rpc_info/flow_info.rs), which runs the chain's own
//! share code (coinbase/subnet_emissions.rs evaluate_emission_gate) without storing the gate bar:
//!   1. the price share, each moving price cut by the discount for recent buying
//!      (FlowPriceMaturityLambda; 0 = no discount);
//!   2. the price gate (PriceGateEnabled) around EmissionGateBar;
//!   3. the flow ranking (FlowGateEnabled; false = no ranking).
//! What the chain does around that view is written here from its public pieces, each named below.

use node_subtensor_runtime::{Runtime, SubtensorModule};
use pallet_subtensor as st;
use pallet_subtensor::rpc_info::flow_info::EmissionGateInfo;
use pallet_subtensor::subnets::emission_weights::emission_share_to_parts;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use substrate_fixed::types::{U64F64, U96F32};
use subtensor_runtime_common::NetUid;

/// The gate view of the emit set at the current state and block, one row per subnet.
pub struct GateView(pub Vec<EmissionGateInfo>);

/// Read the chain's gate view.
pub fn view() -> GateView {
    GateView(SubtensorModule::get_all_emission_gate_info())
}

fn zero() -> U64F64 {
    U64F64::saturating_from_num(0)
}

impl GateView {
    /// The shares before the price gate: each effective price (the moving price after the discount
    /// for recent buying) over their sum, as evaluate_emission_gate makes them.
    pub fn demand_shares(&self) -> BTreeMap<NetUid, U64F64> {
        let eff = |i: &EmissionGateInfo| U64F64::from_bits(i.effective_price);
        let total = self.0.iter().fold(zero(), |a, i| a.saturating_add(eff(i)));
        self.0.iter().map(|i| (i.netuid, eff(i).checked_div(total).unwrap_or(zero()))).collect()
    }

    /// The view's final weights: the shares after every stage. With the ranking off they already hold
    /// the enable switch (a disabled subnet at 0, its share passed on).
    pub fn final_weights(&self) -> BTreeMap<NetUid, U64F64> {
        self.0.iter().map(|i| (i.netuid, U64F64::from_bits(i.final_weight))).collect()
    }

    /// Each subnet's TAO emission of the block, as get_subnet_block_emissions_with_total_price gives
    /// it: with the ranking on and a disabled subnet in the set the chain divides the final weights
    /// once more by the enabled subnets' sum; then the block emission times the share.
    pub fn emissions(&self, block_emission: U96F32) -> BTreeMap<NetUid, U96F32> {
        let mut shares = self.final_weights();
        let enabled = |n: &NetUid| st::SubnetEmissionEnabled::<Runtime>::get(*n);
        if st::FlowGateEnabled::<Runtime>::get() && shares.keys().any(|n| !enabled(n)) {
            let sum = shares.iter().filter(|(n, _)| enabled(n)).fold(zero(), |a, (_, s)| a.saturating_add(*s));
            for (n, s) in shares.iter_mut() {
                *s = if enabled(n) && sum > zero() { s.checked_div(sum).unwrap_or_default() } else { zero() };
            }
        }
        shares
            .into_iter()
            .map(|(n, s)| (n, U96F32::saturating_from_num(U64F64::saturating_from_num(block_emission).saturating_mul(s))))
            .collect()
    }

    /// The chain's root sell flag: the sum of the emit set's moving prices, not discounted, is above 1
    /// (run_coinbase.rs root_sell_flag_for_total_price).
    pub fn root_sell_flag(&self) -> bool {
        let total = self.0.iter().fold(zero(), |a, i| a.saturating_add(U64F64::from_bits(i.raw_price)));
        total > U64F64::saturating_from_num(1)
    }

    /// Store the gate bar as the hook does (maybe_update_emission_gate_bar, called only while the
    /// price gate is on): the view reads the bar that is due but does not keep it.
    pub fn store_bar(&self) {
        if !st::PriceGateEnabled::<Runtime>::get() {
            return;
        }
        let bar = crate::terms::port::gate_bar(&self.demand_shares());
        if bar > zero() {
            st::EmissionGateBar::<Runtime>::put(bar);
        }
    }
}

/// The sum of the emit set's moving prices: the chain pays root while it is above 1 (root_sell_flag).
pub fn moving_total() -> f64 {
    let emit = SubtensorModule::get_subnets_to_emit_to(&SubtensorModule::get_all_subnet_netuids());
    emit.iter().map(|n| SubtensorModule::get_moving_alpha_price(*n).to_num::<f64>()).sum()
}

/// The hook's last step on the root proportion (block_step.rs update_root_prop_for): RootProp of every
/// subnet of the emit set from the current state.
pub fn refresh_root_prop() {
    let emit = SubtensorModule::get_subnets_to_emit_to(&SubtensorModule::get_all_subnet_netuids());
    for n in emit {
        st::RootProp::<Runtime>::insert(n, SubtensorModule::root_proportion(n));
    }
}

/// apportion_largest_remainder (run_coinbase.rs, private to the runtime): `budget` divided over
/// `shares` in whole rao by the largest remainder; a tie goes to the larger share, then to the first.
pub fn apportion(shares: &[u64; 6], budget: u64) -> [u64; 6] {
    let mut out = [0u64; 6];
    let total: u128 = shares.iter().map(|s| u128::from(*s)).sum();
    if total == 0 || budget == 0 {
        return out;
    }
    let mut rest: Vec<(usize, u128, u64)> = Vec::new();
    let mut given = 0u64;
    for (i, s) in shares.iter().enumerate().filter(|(_, s)| **s > 0) {
        let p = u128::from(*s) * u128::from(budget);
        out[i] = u64::try_from(p / total).unwrap_or(u64::MAX);
        given = given.saturating_add(out[i]);
        if p % total > 0 {
            rest.push((i, p % total, *s));
        }
    }
    rest.sort_unstable_by_key(|&(i, r, s)| (std::cmp::Reverse(r), std::cmp::Reverse(s), i));
    let left = usize::try_from(budget.saturating_sub(given)).unwrap_or(rest.len());
    for (i, _, _) in rest.into_iter().take(left) {
        out[i] = out[i].saturating_add(1);
    }
    out
}

/// The six slots emit_to_subnets makes of one block's `alpha_out` of subnet n: the emission weights and
/// the summed gamma shares over the whole rao of alpha_out, in the hook's order: burn, recycle, owner,
/// validator (before root's part), miner, gamma. Their sum is what the block mints.
pub fn alpha_slots(n: NetUid, alpha_out: U96F32) -> [u64; 6] {
    let w = SubtensorModule::get_subnet_emission_weights(n);
    let gamma = st::SubnetGammaEmission::<Runtime>::get(n).iter().fold(0u64, |t, (_, s)| t.saturating_add(*s));
    apportion(&[w[0], w[1], w[2], w[3], w[4], gamma], alpha_out.saturating_to_num::<u64>())
}

/// Root's part of the validator slot `slot` of one block, as emit_to_subnets takes it: its baseline share
/// of alpha_out off the top, the whole slot when the validator weight is not above that share. The share
/// falls with the subnet's alpha issuance, and the chain reads it after it has minted the block's alpha
/// and recycled the recycle slot: call this on the state after those writes.
pub fn root_part(n: NetUid, alpha_out: U96F32, slot: u64) -> u64 {
    let baseline = SubtensorModule::baseline_root_emission_share(n);
    if SubtensorModule::get_subnet_emission_weights(n)[3] <= emission_share_to_parts(baseline) {
        slot
    } else {
        alpha_out.saturating_mul(baseline).saturating_to_num::<u64>().min(slot)
    }
}

/// The chain settings that decide which rules a number was made with, as they stand at the current
/// state. A forecast reads them at its start block and never changes them.
pub fn switches() -> Value {
    let bps = SubtensorModule::get_pool_liquidity_tax_bps();
    json!({
        "price_gate": st::PriceGateEnabled::<Runtime>::get(),
        "price_gate_rank": st::EmissionBarRank::<Runtime>::get(),
        "flow_ranking": st::FlowGateEnabled::<Runtime>::get(),
        "recent_buying_discount": st::FlowPriceMaturityLambda::<Runtime>::get().to_num::<f64>(),
        "pool_tax_pct_per_year": f64::from(bps) / 100.0,
    })
}

/// The same settings as one line for the log.
pub fn switches_line() -> String {
    let s = switches();
    let on = |k: &str| if s[k] == json!(true) { "on" } else { "off" };
    format!(
        "INFO chain settings at the start block: price_gate={} price_gate_rank={} flow_ranking={} recent_buying_discount={} pool_tax_pct_per_year={}",
        on("price_gate"),
        s["price_gate_rank"],
        on("flow_ranking"),
        s["recent_buying_discount"],
        s["pool_tax_pct_per_year"]
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_split_gives_out_every_rao_and_a_tie_goes_to_the_larger_share_then_the_first() {
        // 18 / 41 / 41: 1000 -> 180, 410, 410, nothing left
        assert_eq!(apportion(&[0, 0, 18, 41, 41, 0], 1000), [0, 0, 180, 410, 410, 0]);
        // 1001 -> 180.18, 410.41, 410.41: the rao left goes to the larger remainder, the first of the two
        assert_eq!(apportion(&[0, 0, 18, 41, 41, 0], 1001), [0, 0, 180, 411, 410, 0]);
        // equal remainders of one half: the larger share takes it
        assert_eq!(apportion(&[1, 3, 0, 0, 0, 0], 2), [0, 2, 0, 0, 0, 0]);
        assert_eq!(apportion(&[0; 6], 5), [0; 6]);
        assert_eq!(apportion(&[u64::MAX, 0, 0, 0, 0, 0], u64::MAX), [u64::MAX, 0, 0, 0, 0, 0]);
        for b in [1u64, 7, 499_999_999, 1_000_000_007] {
            assert_eq!(apportion(&[3, 5, 7, 11, 13, 17], b).iter().sum::<u64>(), b);
        }
    }

    #[test]
    fn root_takes_the_whole_validator_slot_when_the_weight_is_not_above_its_share() {
        sp_io::TestExternalities::default().execute_with(|| {
            let n = NetUid::from(7);
            // no root stake: root's share is 0, the slot stays with the validators
            let a = U96F32::from_num(1_000_000);
            let slots = alpha_slots(n, a);
            assert_eq!(slots.iter().sum::<u64>(), 1_000_000);
            assert_eq!(root_part(n, a, slots[3]), 0);
            // root stake and no alpha: root's share is the default validator share, so the slot is root's
            st::SubnetTAO::<Runtime>::insert(NetUid::ROOT, subtensor_runtime_common::TaoBalance::from(1_000_000_000_000u64));
            st::TaoWeight::<Runtime>::put(u64::MAX);
            assert!(slots[3] > 0);
            assert_eq!(root_part(n, a, slots[3]), slots[3]);
            // the more alpha there is, the less of the slot is root's
            st::SubnetAlphaOut::<Runtime>::insert(n, subtensor_runtime_common::AlphaBalance::from(1_000_000_000_000u64));
            let less = root_part(n, a, slots[3]);
            st::SubnetAlphaOut::<Runtime>::insert(n, subtensor_runtime_common::AlphaBalance::from(1_001_000_000_000u64));
            assert!(less < slots[3] && root_part(n, a, slots[3]) < less);
        });
    }

    #[test]
    fn the_settings_line_names_every_switch() {
        sp_io::TestExternalities::default().execute_with(|| {
            st::PriceGateEnabled::<Runtime>::put(false);
            st::EmissionBarRank::<Runtime>::put(48);
            assert_eq!(
                switches(),
                json!({"price_gate": false, "price_gate_rank": 48, "flow_ranking": false, "recent_buying_discount": 0.0, "pool_tax_pct_per_year": 0.0})
            );
            st::PriceGateEnabled::<Runtime>::put(true);
            st::FlowPriceMaturityLambda::<Runtime>::put(U64F64::from_num(1));
            st::PoolLiquidityTaxBps::<Runtime>::put(1800);
            assert_eq!(
                switches_line(),
                "INFO chain settings at the start block: price_gate=on price_gate_rank=48 flow_ranking=off recent_buying_discount=1.0 pool_tax_pct_per_year=18.0"
            );
        });
    }
}
