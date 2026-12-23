//! The interest of the open long positions (subtensor's pallets/lending).
//!
//! A long holds alpha as its collateral, on no stake. The chain takes its interest from that alpha:
//! once in every window of blocks, at a block nobody can know before, it sells as much of the
//! collateral as pays the interest since the last charge, with no swap fee, and burns the TAO. So an
//! open long sells a little alpha every few hours, all through a forecast, and the price falls by it.
//!
//! The forecast takes one charge per subnet at each of its drains, for the blocks since the last one,
//! on the subnet's own totals (LongLiftTotal, LongCollateralTotal). Every number comes from the
//! chain's code: the rate, the interest, the value of the collateral, the alpha to sell and the sale
//! itself. What is put together here are the lines of settle_long_interest and sell_and_burn, which the
//! pallet keeps to itself.
//!
//! One rate per subnet stands for the rate of each of its positions. The two are equal while the lowest
//! long rate and its cap are the same, as at spec 602 (18 percent a year). With a higher cap a position
//! whose collateral is worth less than its loan would pay more than its neighbour.

use super::*;
use frame_support::storage::with_storage_layer;
use pallet_lending::{LongCollateralTotal, LongLiftTotal, LongParamsStore, math};
use subtensor_runtime_common::{AlphaBalance, TaoBalance};

type Lending = pallet_lending::Pallet<Runtime>;

/// What one charge did, in rao.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub(crate) struct Charge {
    /// The collateral that went into the pool.
    pub alpha: u64,
    /// The TAO the sale paid, burned.
    pub tao: u64,
}

/// The interest of subnet d's longs for `blocks` blocks: the sale, the credited flow's outflow and
/// the burn, as the chain books them. Nothing on a subnet with no long.
pub(crate) fn charge(d: NetUid, blocks: u64) -> Charge {
    let (lifted, held) = (LongLiftTotal::<Runtime>::get(d), LongCollateralTotal::<Runtime>::get(d));
    if lifted == 0 || held == 0 {
        return Charge::default();
    }
    let mut window = math::RateSums::default();
    window.step(Lending::long_base_rate_bps(d), LongParamsStore::<Runtime>::get().rate_cap_bps, blocks);
    let worth = Lending::sale_value(d, held);
    let due = math::accrue_long(lifted, worth, &window, 0).owed;
    let alpha = Lending::alpha_to_raise(d, held, worth, due);
    if alpha == 0 {
        return Charge::default();
    }
    let sale = with_storage_layer(|| SubtensorModule::lending_sell(d, AlphaBalance::from(alpha)));
    let (sold, tao) = sale.map_or((0, 0), |(sold, tao)| (u64::from(sold), u64::from(tao)));
    SubtensorModule::flow_out(d, TaoBalance::from(tao));
    SubtensorModule::lending_deposit_alpha(d, AlphaBalance::from(alpha.saturating_sub(sold)));
    let burned = SubtensorModule::get_subnet_account_id(d)
        .is_some_and(|account| SubtensorModule::recycle_or_burn_tao(&account, TaoBalance::from(tao)).is_ok());
    LongCollateralTotal::<Runtime>::insert(d, held.saturating_sub(alpha));
    Charge { alpha, tao: if burned { tao } else { 0 } }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::terms::alpha_outside;
    use frame_support::traits::fungible::Mutate as _;
    use pallet_subtensor::{NetworksAdded, SubnetAlphaIn, SubnetAlphaOut, SubnetMechanism, SubnetTAO};

    const TAO: u64 = 1_000_000_000;
    const YEAR: u64 = 2_628_000;

    /// A pool of 10,000 TAO and 1,000,000 alpha at 0.01, and longs that lifted 2,000 TAO on 400,000 alpha.
    fn with_longs(f: impl FnOnce(NetUid)) {
        sp_io::TestExternalities::default().execute_with(|| {
            let d = NetUid::from(7);
            NetworksAdded::<Runtime>::insert(d, true);
            SubnetMechanism::<Runtime>::insert(d, 1);
            SubnetTAO::<Runtime>::insert(d, TaoBalance::from(10_000 * TAO));
            SubnetAlphaIn::<Runtime>::insert(d, AlphaBalance::from(1_000_000 * TAO));
            SubnetAlphaOut::<Runtime>::insert(d, AlphaBalance::from(3_000_000 * TAO));
            let account = SubtensorModule::get_subnet_account_id(d).unwrap();
            node_subtensor_runtime::Balances::set_balance(&account, TaoBalance::from(20_000 * TAO));
            LongLiftTotal::<Runtime>::insert(d, 2_000 * TAO);
            LongCollateralTotal::<Runtime>::insert(d, 400_000 * TAO);
            LongParamsStore::<Runtime>::mutate(|p| (p.apr_bps, p.rate_cap_bps) = (1_800, 1_800));
            f(d);
        });
    }

    #[test]
    fn a_charge_sells_collateral_for_the_interest_and_burns_the_tao() {
        with_longs(|d| {
            let (outside, issued) = (alpha_outside(d), SubtensorModule::get_alpha_issuance(d));
            let c = charge(d, 201_600);
            // 18 percent a year on 2,000 TAO for four weeks
            let due = 2_000 * TAO / 100 * 18 * 201_600 / YEAR;
            assert!(c.tao.abs_diff(due) < 100, "{c:?}, due {due}");
            // the TAO left the pool, the alpha went in, and no other alpha moved: the stake is what it was
            assert_eq!(u64::from(SubnetTAO::<Runtime>::get(d)), 10_000 * TAO - c.tao);
            assert_eq!(u64::from(SubnetAlphaIn::<Runtime>::get(d)), 1_000_000 * TAO + c.alpha);
            assert_eq!(u64::from(SubnetAlphaOut::<Runtime>::get(d)), 3_000_000 * TAO - c.alpha);
            assert_eq!(LongCollateralTotal::<Runtime>::get(d), 400_000 * TAO - c.alpha);
            assert_eq!((alpha_outside(d), SubtensorModule::get_alpha_issuance(d)), (outside, issued));
            let account = SubtensorModule::get_subnet_account_id(d).unwrap();
            assert_eq!(u64::from(node_subtensor_runtime::Balances::free_balance(&account)), 20_000 * TAO - c.tao);
        });
    }

    #[test]
    fn many_small_charges_are_one_large_one() {
        let price = |d| u64::from(SubnetTAO::<Runtime>::get(d)) as f64 / u64::from(SubnetAlphaIn::<Runtime>::get(d)) as f64;
        let mut ends = Vec::new();
        for (times, blocks) in [(1, 201_600), (560, 360)] {
            with_longs(|d| {
                for _ in 0..times {
                    charge(d, blocks);
                }
                ends.push(price(d));
            });
        }
        assert!((ends[0] / ends[1] - 1.0).abs() < 1e-7, "{ends:?}");
    }

    #[test]
    fn no_long_no_block_and_an_empty_pool_charge_nothing_that_is_not_there() {
        with_longs(|d| {
            assert_eq!(charge(d, 0), Charge::default());
            assert_eq!(charge(NetUid::from(8), 7_200), Charge::default());
            // a pool that pays nothing: the collateral still goes, as the chain takes it
            SubnetTAO::<Runtime>::insert(d, TaoBalance::from(0u64));
            let c = charge(d, 7_200);
            assert_eq!((c.tao, LongCollateralTotal::<Runtime>::get(d)), (0, 400_000 * TAO - c.alpha));
        });
    }
}
