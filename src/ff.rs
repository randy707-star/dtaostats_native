//! The fast forecast (`simulate --engine fast --step k`): the same chain state, stepped k blocks at
//! a time (`--step 20:7200,60:50400,360`: finer steps near the start, where a price that has just
//! moved is still far from its moving average). The exact engine (`--engine exact`, the default) runs the runtime's whole block hook in
//! every block; this one runs the chain's own coinbase pieces once per step, with the per-block
//! terms scaled by the step's length.
//!
//! A step of n blocks (t, t+n], n <= k, shortened so that every horizon ends a step, and to TURN_STEP
//! blocks around the block at which the chain stops paying root:
//! 1. The per-block terms, once, from the state at the step's start with the moving prices as they will stand
//!    half-way through the step, by the chain's own code:
//!    the block emission (calculate_block_emission), its split across subnets
//!    (src/emission.rs, from the chain's own gate view: the moving-price shares, cut by the discount
//!    for recent buying, then the price gate, and the flow ranking when the chain has it on) and each
//!    subnet's TAO in, alpha in,
//!    alpha out and excess TAO (get_subnet_terms, which caps alpha in at one block's emission).
//!    Each term is then scaled by the number of blocks it covers. The terms are read at the
//!    step's first block, or at the first block of the step on the emission gate bar's grid
//!    (a multiple of EMISSION_BAR_UPDATE_INTERVAL) when there is one, so that the shares refresh
//!    the bar as the chain refreshes it.
//! 2. Per subnet, the accrual of those blocks: the TAO and alpha injection and the chain buy by
//!    the chain's own inject_and_maybe_swap with a credit minted for exactly that TAO, then the
//!    alpha-out split of emit_to_subnets into burn, recycle, owner, validator, miner, root and gamma:
//!    one block's split in whole rao, as the chain makes it, times the blocks. Then the pool
//!    liquidity tax of those blocks (apply_pool_liquidity_tax takes the same small fraction of both
//!    reserves in every block, so the price stays): both reserves fall by 1 - (1 - f)^n.
//! 3. The epoch, one per step per subnet: a subnet whose epoch blocks fall in (t, t+n]
//!    is drained once, at the LAST of them (e), on all that is pending up to e: the blocks up to e
//!    accrue first, the drain runs at e, then the rest of the step accrues. The drain is the exact
//!    engine's drain with its corrections: the validator pending is drained into nobody (it stays
//!    outstanding) and recorded for the yield, except on a root-only subnet (4b, below), where it
//!    is recycled and 0 is recorded; the miner share withheld by MinerBurned is recycled
//!    or burned and MinerBurned is written from it; root's alpha is held (none), or sold (root,
//!    root-miner) less what validators keep of it, which stays outstanding as their stake (sim.rs
//!    RootPart); in root-miner the miners' held alpha is sold after root's sale; the owner cut is paid
//!    out (it stays outstanding); the pending gamma alpha is converted as mint_gamma_emission
//!    converts it (sold on d's pool, the TAO buys and burns the target's alpha). The schedule then
//!    moves as the chain moves it: LastEpochBlock
//!    and LastMechansimStepBlock = e, PendingEpochAt = 0, BlocksSinceLastStep = 0.
//!    The subnet's open longs pay the interest of the blocks since its last drain by a sale of their
//!    collateral into the pool (longs.rs).
//!    Each sale books its TAO as an outflow in the chain's credited flow, as the chain does, so it
//!    also retires that much recent buying (the discount of part 1); a gamma purchase books an inflow.
//! 4. The moving prices, in closed form for n blocks at the mean spot price p of the step (the price before
//!    the drain and the one after it, each for its blocks):
//!    m' = p + (m - p) x prod(1 - a_b), a_b the chain's per-block weight (stake_utils.rs),
//!    and the fast moving price the same way; then the root proportion and the oracle feed, once.
//!
//! What it leaves out, listed in meta.fast.left_out: the per-block cap on epochs (an epoch the
//! chain defers by a block or more is drained at its scheduled block), the gamma conversion's sale
//! floor, purchase ceiling and fee settlement, the hook's other per-block work (registration
//! prices, the basket flush, the root maps), which moves no forecast value, the lending hook but
//! for the interest of the longs (no position opens, closes or ends), and the epoch consensus: a subnet on Null consensus is
//! drained by the same rule as a Yuma subnet.
//!
//! Root-only subnets: a subnet whose last epoch, as the seed stores it, was
//! root-only (terms::root_only_last_epoch) has its validator pending recycled at each drain, as the
//! chain's distribute_emission recycles a root-only epoch's validator alpha (run_coinbase.rs).
//! The flags are read once from the seed state before the first step: ff runs no distribute fn, so
//! the two dividend maps the rule reads do not change. The last epoch is assumed to hold over the
//! forecast. Unless the seed marks both maps as read in full (paged_prefixes; a seed recorded
//! before 4b has no mark, a missing or cut-short map is not marked), no subnet is flagged and every
//! drain is as before.
//! The exact engine does not apply this.
//!
//! The root sell rule (`--root-sell`, the root and root-miner scenarios only): `all`, the default,
//! queues each step's root alpha whatever the chain's root sell flag, so the subnet's next drain
//! sells it; `chain-flag` queues it only while the flag is on and recycles it otherwise, as the
//! chain's emit_to_subnets does (run_coinbase.rs). The none scenario keeps the
//! chain's rule. meta.fast counts the steps with the flag off and the root alpha kept or recycled
//! in them.
//!
//! A comparison (`--compare`, compare.rs) puts two rules of the file of dtaostats.io in place of the chain's: how
//! part 1 splits the block emission, and what validators keep in part 3. Its result names them in
//! meta.comparison.

use super::*;
use crate::{emission, longs};
use subtensor_runtime_common::TaoBalance;

fn to_u64(x: U96F32) -> u64 {
    x.saturating_to_num::<u64>()
}

/// What the drain of subnet d records for the yield from its validator pending v: v; or, on a
/// root-only subnet, 0 after recycling v as the chain's distribute_emission does for a root-only
/// epoch (recycle_subnet_alpha, run_coinbase.rs: SubnetAlphaOut falls by v, alpha.rs).
fn validator_drained(d: NetUid, v: u64, root_only: bool) -> u64 {
    if !root_only {
        return v;
    }
    SubtensorModule::recycle_subnet_alpha(d, AlphaBalance::from(v));
    0
}

/// v += x, saturating, as the chain's storage mutations add.
fn add_alpha(v: &mut AlphaBalance, x: u64) {
    *v = AlphaBalance::from(alpha_u64(*v).saturating_add(x));
}

/// Where root alpha x of subnet d goes in a step (run_coinbase.rs emit_to_subnets): into
/// PendingRootAlphaDivs while the chain's root sell flag is on, else recycled as the chain recycles
/// it. With `keep` (the rule all, in the root-selling scenarios) it is queued whatever the flag, so
/// the subnet's next drain sells it. True when it was queued.
fn root_alpha_to(d: NetUid, x: u64, flag: bool, keep: bool) -> bool {
    if flag || keep {
        pallet_subtensor::PendingRootAlphaDivs::<Runtime>::mutate(d, |v| add_alpha(v, x));
        true
    } else {
        SubtensorModule::recycle_subnet_alpha(d, AlphaBalance::from(x));
        false
    }
}

/// Root's part of one block's validator slot (emission::root_part) with subnet d's alpha issuance taken
/// `ahead` below its current value. SubnetAlphaOut is lowered for the read and put back.
pub(super) fn root_part_behind(d: NetUid, alpha_out: U96F32, slot: u64, ahead: u64) -> u64 {
    use pallet_subtensor::SubnetAlphaOut;
    let now = SubnetAlphaOut::<Runtime>::get(d);
    SubnetAlphaOut::<Runtime>::insert(d, AlphaBalance::from(alpha_u64(now).saturating_sub(ahead)));
    let root = emission::root_part(d, alpha_out, slot);
    SubnetAlphaOut::<Runtime>::insert(d, now);
    root
}

/// The credited flow of a gamma purchase on `target` (credited_flow.rs flow_gamma, private to the
/// runtime): FlowNet, decayed to now, gains the TAO bought with and the burn bonus on it; no recent
/// buying is added. Written by the chain's own flow_borrow_repay, which adds an amount to FlowNet and
/// nothing else, up to a cap that the largest principal, opened now, puts out of reach (a
/// FlowCoverCapBps of 0 would leave it out).
fn flow_gamma(target: NetUid, tao: u64) {
    let bonus = u128::from(tao) * u128::from(pallet_subtensor::FlowBurnBonusBps::<Runtime>::get()) / 10_000;
    let credit = tao.saturating_add(u64::try_from(bonus).unwrap_or(u64::MAX));
    SubtensorModule::flow_borrow_repay(target, credit, u64::MAX, SubtensorModule::flow_clock());
}

/// The burns of nb blocks of the pool liquidity tax on the reserves (tao, alpha), f the tax fraction of
/// one block (pool_liquidity_tax_fraction_q64 as a fraction): 1 - (1 - f)^nb of each side, rounded
/// down, neither below `floor`, then the larger side cut so that both fall in the same proportion
/// (matched_burns, coinbase/pool_liquidity_tax.rs, private to the runtime), so the price stays.
fn tax_burns(tao: u64, alpha: u64, f: f64, nb: u64, floor: u64) -> (u64, u64) {
    if tao <= floor || alpha <= floor {
        return (0, 0);
    }
    let part = -(nb as f64 * (-f).ln_1p()).exp_m1();
    let want = |x: u64| ((x as f64 * part) as u64).min(x - floor);
    let (t, a) = (want(tao), want(alpha));
    let scale = |x: u64, num: u64, den: u64| u64::try_from(u128::from(x) * u128::from(num) / u128::from(den)).unwrap_or(u64::MAX);
    let (t, a) = if u128::from(t) * u128::from(alpha) <= u128::from(a) * u128::from(tao) {
        (t, scale(alpha, t, tao).min(alpha - floor))
    } else {
        (scale(tao, a, alpha).min(tao - floor), a)
    };
    if t == 0 || a == 0 { (0, 0) } else { (t, a) }
}

/// The per-block terms of one step, per subnet of the emit set.
struct Terms {
    tao_in: BTreeMap<NetUid, U96F32>,
    alpha_in: BTreeMap<NetUid, U96F32>,
    alpha_out: BTreeMap<NetUid, U96F32>,
    excess: BTreeMap<NetUid, U96F32>,
    root_sell_flag: bool,
}

/// Counts and amounts of a fast run, for meta.fast and the run checks.
#[derive(Default)]
struct Fast {
    steps: u64,
    epochs: u64,
    epochs_merged: u64,
    inject_calls: u64,
    gate_bar_reads: u64,
    /// The pool liquidity tax: TAO and alpha taken out of the pools.
    pool_tax_tao_rao: u128,
    pool_tax_alpha_rao: u128,
    gamma_pending_left: u64,
    gamma_converted: u64,
    gamma_failed: u64,
    gamma_alpha_sold: u128,
    root_sold: u64,
    root_sold_rao: u128,
    root_sold_tao_rao: u128,
    root_written_off_rao: u128,
    /// Root alpha that validators kept as stake.
    root_kept_rao: u128,
    root_carried: u64,
    miner_sold: u64,
    miner_sold_rao: u128,
    miner_sold_tao_rao: u128,
    miner_carried: u64,
    miner_withheld_rao: u128,
    server_held_rao: u128,
    root_held_rao: u128,
    /// Steps whose terms had the chain's root sell flag off, under either root sell rule.
    root_flag_off_steps: u64,
    /// Root alpha queued in those steps by the rule all (0 under chain-flag).
    root_flag_off_kept_rao: u128,
    /// Root alpha recycled in those steps, as the chain recycles it (chain-flag, or the none scenario).
    root_flag_off_recycled_rao: u128,
    /// The root-only rule could be read: the seed marks both dividend maps as read in full.
    root_only_known: bool,
    /// The subnets flagged root-only at the start, ascending.
    root_only_subnets: Vec<u16>,
    root_only_drains: u64,
    root_only_recycled_rao: u128,
    /// The interest of the open longs: the charges, the collateral sold for it and the TAO burned.
    long_charges: u64,
    long_alpha_sold_rao: u128,
    long_tao_burned_rao: u128,
    /// The gamma shares at the start: (subnet, target, share).
    gamma_pairs: Vec<(u16, u16, u64)>,
    errors: Vec<String>,
}

/// The length of the steps around the block at which the chain stops paying root, or starts again. One long step
/// there would put that block wrong, and with it the 4-week price of the subnets that pay out next to it.
const TURN_STEP: u64 = 20;
/// No more of them than this in one run: a sum that stays beside 1 for weeks must not turn seconds into minutes.
const TURN_STEPS: u32 = 200;

struct FastRun<'a> {
    a: &'a SimArgs,
    p: &'a Plan,
    non_root: Vec<NetUid>,
    mb_bits: BTreeMap<u16, u128>,
    /// The pool liquidity tax fraction of one block, from the setting at the start block (0 = off).
    tax_f: f64,
    next_epoch: BTreeMap<u16, u64>,
    /// The sum of the moving prices at the start of the last step, with its block.
    moving_seen: Option<(u64, f64)>,
    /// The steps that were cut to TURN_STEP so far.
    turn_steps: u32,
    /// The block of each subnet's last long interest charge.
    long_paid: BTreeMap<u16, u64>,
    unsold_r: BTreeMap<u16, u128>,
    unsold_s: BTreeMap<u16, u128>,
    /// `--compare old-sharing`: that split of the block emission, in place of the chain's.
    old_sharing: Option<compare::OldSharing>,
    /// The validator payouts, each with the alpha on stake that it is paid on, for the yield.
    payouts: Vec<Payout>,
    prices: BTreeMap<u32, BTreeMap<u16, f64>>,
    f: Fast,
}

impl FastRun<'_> {
    fn terms(&mut self) -> Terms {
        let e1 = SubtensorModule::calculate_block_emission().map(u64::from).unwrap_or(0);
        let view = emission::view();
        view.store_bar();
        let em = match &mut self.old_sharing {
            None => view.emissions(U96F32::saturating_from_num(e1)),
            Some(rule) => rule.emissions(&view.0.iter().map(|i| i.netuid).collect::<Vec<_>>(), e1),
        };
        let root_sell_flag = view.root_sell_flag();
        let (tao_in, alpha_in, alpha_out, excess) = SubtensorModule::get_subnet_terms(&em);
        Terms { tao_in, alpha_in, alpha_out, excess, root_sell_flag }
    }

    /// nb blocks of subnet d's coinbase at the step's terms: the injection and chain buy, then the
    /// alpha-out split of emit_to_subnets: one block's whole-rao split, times nb. Root's part of the
    /// validator slot falls as the subnet's alpha issuance grows; each block of the chain reads it after
    /// that block's own mint, so the step reads it at the mean issuance of its nb blocks (nb = 1: the
    /// chain's own order).
    fn accrue(&mut self, d: NetUid, nb: u64, tm: &Terms) {
        use pallet_subtensor::{
            PendingGammaEmission, PendingOwnerCut, PendingServerEmission, PendingValidatorEmission, SubnetAlphaOutEmission,
            SubnetOwnerCutAccrued,
        };
        if nb == 0 || !tm.alpha_out.contains_key(&d) {
            return;
        }
        let issued0 = alpha_u64(SubtensorModule::get_alpha_issuance(d));
        let s = U96F32::saturating_from_num(nb);
        let zero = U96F32::saturating_from_num(0);
        let get = |m: &BTreeMap<NetUid, U96F32>| m.get(&d).copied().unwrap_or(zero).saturating_mul(s);
        let (ti, ai, ex) = (get(&tm.tao_in), get(&tm.alpha_in), get(&tm.excess));
        let credit = SubtensorModule::mint_tao(TaoBalance::from(to_u64(ti).saturating_add(to_u64(ex))).into());
        let one = |v: U96F32| BTreeMap::from([(d, v)]);
        SubtensorModule::inject_and_maybe_swap(&[d], &one(ti), &one(ai), &one(ex), credit);
        self.f.inject_calls += 1;

        let per_block = tm.alpha_out.get(&d).copied().unwrap_or(zero);
        let slots = emission::alpha_slots(d, per_block);
        let created = slots.iter().fold(0u64, |a, x| a.saturating_add(*x));
        let n_blocks = |x: u64| x.saturating_mul(nb);
        let [burn, recycle, owner, _, server, gamma] = slots.map(n_blocks);
        SubnetAlphaOutEmission::<Runtime>::insert(d, AlphaBalance::from(created));
        SubtensorModule::resolve_to_alpha_out(SubtensorModule::mint_alpha(d, AlphaBalance::from(n_blocks(created))));
        SubtensorModule::burn_subnet_alpha(d, AlphaBalance::from(burn));
        SubtensorModule::recycle_subnet_alpha(d, AlphaBalance::from(recycle));
        let grown = alpha_u64(SubtensorModule::get_alpha_issuance(d)).saturating_sub(issued0);
        let ahead = u64::try_from(u128::from(grown) * u128::from(nb - 1) / (2 * u128::from(nb))).unwrap_or(0);
        let root = root_part_behind(d, per_block, slots[3], ahead);
        if owner > 0 {
            PendingOwnerCut::<Runtime>::mutate(d, |v| add_alpha(v, owner));
            SubnetOwnerCutAccrued::<Runtime>::mutate(d, |v| add_alpha(v, owner));
        }
        PendingServerEmission::<Runtime>::mutate(d, |v| add_alpha(v, server));
        if gamma > 0 {
            PendingGammaEmission::<Runtime>::mutate(d, |v| add_alpha(v, gamma));
        }
        PendingValidatorEmission::<Runtime>::mutate(d, |v| add_alpha(v, n_blocks(slots[3].saturating_sub(root))));
        let x = n_blocks(root);
        let keep = self.a.scenario.root_sells() && self.a.root_sell == RootSell::All;
        let queued = root_alpha_to(d, x, tm.root_sell_flag, keep);
        if !tm.root_sell_flag {
            if queued {
                self.f.root_flag_off_kept_rao += u128::from(x);
            } else {
                self.f.root_flag_off_recycled_rao += u128::from(x);
            }
        }
    }

    /// nb blocks of the pool liquidity tax on subnet d, as the chain's tax_subnet_pool books one block
    /// of it: the TAO leaves the subnet account (recycle_or_burn_tao), SubnetTAO and TotalStake; the
    /// alpha leaves SubnetAlphaIn and is recycled. Every subnet but root pays, emitting or not.
    fn pool_tax(&mut self, d: NetUid, nb: u64) {
        use frame_support::traits::{fungible::Inspect as _, tokens::{Fortitude, Preservation}};
        use pallet_subtensor::coinbase::pool_liquidity_tax::POOL_LIQUIDITY_TAX_FLOOR;
        use pallet_subtensor::{SubnetAlphaIn, SubnetAlphaOut, SubnetTAO, TotalStake};
        use sp_runtime::Saturating as _;
        if nb == 0 || self.tax_f <= 0.0 {
            return;
        }
        let (tao, alpha) = (u64::from(SubnetTAO::<Runtime>::get(d)), alpha_u64(SubnetAlphaIn::<Runtime>::get(d)));
        let (mut bt, mut ba) = tax_burns(tao, alpha, self.tax_f, nb, POOL_LIQUIDITY_TAX_FLOOR);
        let Some(account) = SubtensorModule::get_subnet_account_id(d) else { return };
        let free = u64::from(<Runtime as pallet_subtensor::Config>::Currency::reducible_balance(&account, Preservation::Preserve, Fortitude::Polite));
        if bt > free {
            bt = free;
            ba = u64::try_from(u128::from(alpha) * u128::from(bt) / u128::from(tao)).unwrap_or(u64::MAX);
        }
        if bt == 0 || ba == 0 || SubtensorModule::recycle_or_burn_tao(&account, TaoBalance::from(bt)).is_err() {
            return;
        }
        SubtensorModule::decrease_provided_tao_reserve(d, TaoBalance::from(bt));
        TotalStake::<Runtime>::mutate(|v| *v = (*v).saturating_sub(TaoBalance::from(bt)));
        SubtensorModule::decrease_provided_alpha_reserve(d, AlphaBalance::from(ba));
        SubnetAlphaOut::<Runtime>::mutate(d, |v| add_alpha(v, ba));
        SubtensorModule::recycle_subnet_alpha(d, AlphaBalance::from(ba));
        self.f.pool_tax_tao_rao += u128::from(bt);
        self.f.pool_tax_alpha_rao += u128::from(ba);
    }

    /// The drain of subnet d at its epoch block e: the exact engine's drain with its
    /// corrections, on everything pending up to e.
    fn drain(&mut self, d: NetUid, e: u64) {
        use pallet_subtensor::{
            BlocksSinceLastStep, LastEpochBlock, LastMechansimStepBlock, PendingEpochAt, PendingGammaEmission, PendingOwnerCut,
            PendingRootAlphaDivs, PendingServerEmission, PendingValidatorEmission, SubnetEpochIndex,
        };
        let n = u16::from(d);
        let take = alpha_u64;
        frame_system::Pallet::<Runtime>::set_block_number(u32::try_from(e).unwrap_or(u32::MAX));

        // Validator: drained into nobody; it stays outstanding. Recorded for the yield, with the alpha on
        // stake as it stands before the drain. A root-only subnet recycles it instead
        // (run_coinbase.rs distribute_emission) and records 0.
        let base_rao = self.p.on_stake_now(d);
        let v = take(PendingValidatorEmission::<Runtime>::take(d));
        let root_only = self.f.root_only_subnets.contains(&n);
        if root_only {
            self.f.root_only_drains += 1;
            self.f.root_only_recycled_rao += u128::from(v);
        }
        let drained = validator_drained(d, v, root_only);
        self.payouts.push(Payout { block: u32::try_from(e).unwrap_or(u32::MAX), netuid: n, paid_rao: drained, base_rao });

        // Server: the withheld share recycled or burned, MinerBurned written from it.
        let bucket = take(PendingServerEmission::<Runtime>::take(d));
        let bits = self.mb_bits.get(&n).copied().unwrap_or(0);
        let x = match miner_burn_amount(bits, bucket) {
            Ok(x) => x,
            Err(err) => {
                self.f.errors.push(format!("block {e} netuid {n}: the withheld share: {err}"));
                0
            }
        };
        let mb = U96F32::saturating_from_num(x).checked_div(U96F32::saturating_from_num(bucket)).unwrap_or_else(|| U96F32::saturating_from_num(0));
        pallet_subtensor::MinerBurned::<Runtime>::insert(d, mb);
        self.mb_bits.insert(n, mb.to_bits());
        match self.p.disposal.get(&n) {
            Some(Disposal::Recycle) => SubtensorModule::recycle_subnet_alpha(d, AlphaBalance::from(x)),
            _ => SubtensorModule::burn_subnet_alpha(d, AlphaBalance::from(x)),
        }
        self.f.miner_withheld_rao += u128::from(x);
        let kept = u128::from(bucket - x.min(bucket));
        if self.a.scenario == Scenario::RootMiner {
            *self.unsold_s.entry(n).or_default() += kept;
        } else {
            self.f.server_held_rao += kept;
        }

        // Root: sold at the drain (root, root-miner) but for what validators keep of it as stake, else held.
        let r = u128::from(take(PendingRootAlphaDivs::<Runtime>::take(d)));
        if self.a.scenario.root_sells() {
            let stays = self.p.root_parts.kept(n, r);
            self.f.root_kept_rao += stays;
            let lot = r - stays + self.unsold_r.remove(&n).unwrap_or(0);
            if lot > 0 {
                let lot64 = u64::try_from(lot).unwrap_or(u64::MAX);
                let terminal: sp_runtime::DispatchError = pallet_subtensor_swap::Error::<Runtime>::ReservesTooLow.into();
                match root_sell(d, lot64) {
                    Ok(tao) => {
                        self.f.root_sold += 1;
                        self.f.root_sold_rao += lot;
                        self.f.root_sold_tao_rao += u128::from(tao);
                    }
                    Err(e) if e == terminal => {
                        SubtensorModule::burn_subnet_alpha(d, AlphaBalance::from(lot64));
                        self.f.root_written_off_rao += lot;
                    }
                    Err(_) => {
                        *self.unsold_r.entry(n).or_default() += lot;
                        self.f.root_carried += 1;
                    }
                }
            }
        } else {
            self.f.root_held_rao += r;
        }

        // Miners (root-miner): their held alpha sold after root's sale.
        if self.a.scenario == Scenario::RootMiner {
            let lot = self.unsold_s.remove(&n).unwrap_or(0);
            if lot > 0 {
                match miner_sell(d, u64::try_from(lot).unwrap_or(u64::MAX)) {
                    Ok((tao, sold)) => {
                        let sold = u128::from(sold);
                        if lot > sold {
                            *self.unsold_s.entry(n).or_default() += lot - sold;
                            self.f.miner_carried += 1;
                        }
                        self.f.miner_sold += 1;
                        self.f.miner_sold_rao += sold;
                        self.f.miner_sold_tao_rao += u128::from(tao);
                    }
                    Err(_) => {
                        *self.unsold_s.entry(n).or_default() += lot;
                        self.f.miner_carried += 1;
                    }
                }
            }
        }

        // The longs of the subnet pay their interest since the last drain.
        let since = self.long_paid.insert(n, e).unwrap_or(u64::from(self.p.b0));
        let paid = longs::charge(d, e.saturating_sub(since));
        self.f.long_charges += u64::from(paid.alpha > 0);
        self.f.long_alpha_sold_rao += u128::from(paid.alpha);
        self.f.long_tao_burned_rao += u128::from(paid.tao);

        // The owner cut is paid out (it stays outstanding).
        PendingOwnerCut::<Runtime>::remove(d);
        self.gamma(d);
        if alpha_u64(PendingGammaEmission::<Runtime>::get(d)) > 0 {
            self.f.gamma_pending_left += 1;
        }
        LastEpochBlock::<Runtime>::insert(d, e);
        PendingEpochAt::<Runtime>::insert(d, 0);
        SubnetEpochIndex::<Runtime>::mutate(d, |i| *i = i.saturating_add(1));
        LastMechansimStepBlock::<Runtime>::insert(d, e);
        BlocksSinceLastStep::<Runtime>::insert(d, 0);
        self.f.epochs += 1;
    }

    /// The gamma conversion at d's drain, as the chain's mint_gamma_emission does it
    /// (subnets/gamma.rs, crate-private, so built from its pub pieces): the pending gamma
    /// alpha is allotted to d's gamma shares in proportion (the remainder stays pending); each
    /// share's alpha is sold on d's pool (fees on), recorded as a TAO outflow, and the TAO moves to
    /// the target's subnet account, buys the target's alpha (fees on, recorded as an inflow) and
    /// that alpha is burned. Left out: the sale floor and the purchase ceiling (the chain sells
    /// only as much as they allow and keeps the rest), the block author's fee settlement and the
    /// gamma deposit, which moves no price. All or nothing per share: a failure keeps its alpha.
    fn gamma(&mut self, d: NetUid) {
        use frame_support::storage::{TransactionOutcome, with_transaction};
        use pallet_subtensor::{PendingGammaEmission, SubnetGammaEmission, UnconvertedGammaEmission};
        let shares = SubnetGammaEmission::<Runtime>::get(d);
        let total = shares.iter().fold(0u64, |acc, (_, x)| acc.saturating_add(*x));
        let pending = alpha_u64(PendingGammaEmission::<Runtime>::get(d));
        if pending == 0 || total == 0 {
            return;
        }
        let mut allotted = 0u64;
        for (target, share) in shares.iter() {
            let alpha = u64::try_from(u128::from(pending) * u128::from(*share) / u128::from(total)).unwrap_or(u64::MAX);
            UnconvertedGammaEmission::<Runtime>::mutate(d, *target, |v| add_alpha(v, alpha));
            allotted = allotted.saturating_add(alpha);
        }
        PendingGammaEmission::<Runtime>::insert(d, AlphaBalance::from(pending.saturating_sub(allotted)));
        for (target, _) in shares.iter() {
            let target = *target;
            let un = alpha_u64(UnconvertedGammaEmission::<Runtime>::get(d, target));
            if un == 0 {
                continue;
            }
            let r = with_transaction(|| {
                let r = (|| -> Result<u64, sp_runtime::DispatchError> {
                    let sale = SubtensorModule::swap_alpha_for_tao(d, AlphaBalance::from(un), TaoBalance::from(1_000u64), false)?;
                    let sold = alpha_u64(sale.amount_paid_in).saturating_add(alpha_u64(sale.fee_paid));
                    let tao = sale.amount_paid_out;
                    SubtensorModule::flow_out(d, tao);
                    SubtensorModule::record_tao_outflow(d, tao);
                    let to = SubtensorModule::get_subnet_account_id(target).ok_or(pallet_subtensor::Error::<Runtime>::SubnetNotExists)?;
                    SubtensorModule::transfer_tao_from_subnet(d, &to, tao)?;
                    let buy = SubtensorModule::swap_tao_for_alpha(target, tao, TaoBalance::from(1_000_000_000_000_000u64), false)?;
                    flow_gamma(target, u64::from(buy.amount_paid_in));
                    SubtensorModule::record_tao_inflow(target, buy.amount_paid_in);
                    SubtensorModule::burn_subnet_alpha(target, buy.amount_paid_out);
                    Ok(sold)
                })();
                match r {
                    Ok(x) => TransactionOutcome::Commit(Ok(x)),
                    Err(e) => TransactionOutcome::Rollback(Err(e)),
                }
            });
            match r {
                Ok(sold) => {
                    let rest = un.saturating_sub(sold);
                    if rest == 0 {
                        UnconvertedGammaEmission::<Runtime>::remove(d, target);
                    } else {
                        UnconvertedGammaEmission::<Runtime>::insert(d, target, AlphaBalance::from(rest));
                    }
                    self.f.gamma_converted += 1;
                    self.f.gamma_alpha_sold += u128::from(sold);
                }
                Err(_) => self.f.gamma_failed += 1,
            }
        }
    }

    /// n, or TURN_STEP when the sum of the moving prices may cross 1 within twice n blocks, at its pace of the last step.
    fn up_to_the_turn(&mut self, t: u64, n: u64) -> u64 {
        let total = emission::moving_total();
        let pace = self.moving_seen.replace((t, total)).map_or(0.0, |(t0, before)| (total - before) / (t - t0) as f64);
        let ahead = total + pace * (2 * n) as f64;
        if (total > 1.0) == (ahead > 1.0) || self.turn_steps == TURN_STEPS {
            return n;
        }
        self.turn_steps += 1;
        n.min(TURN_STEP)
    }

    /// The moving prices after n blocks at the constant spot prices `spot` (stake_utils.rs, in closed
    /// form: every block moves the gap to a constant price by the same factor). Returns those from before.
    fn move_prices(&self, t: u64, n: u64, spot: &BTreeMap<NetUid, f64>) -> Vec<(NetUid, substrate_fixed::types::I96F32)> {
        use pallet_subtensor::{EMAPriceHalvingBlocks, FirstEmissionBlockNumber, SubnetMechanism, SubnetMovingAlpha, SubnetMovingPrice};
        use substrate_fixed::types::I96F32;
        let sma: f64 = SubnetMovingAlpha::<Runtime>::get().to_num::<f64>();
        let mut before = Vec::new();
        for &d in self.non_root.iter().filter(|d| SubnetMechanism::<Runtime>::get(**d) == 1) {
            let Some(first) = FirstEmissionBlockNumber::<Runtime>::get(d) else { continue };
            let start_call = first.saturating_sub(1) as f64;
            let h = EMAPriceHalvingBlocks::<Runtime>::get(d) as f64;
            let mut keep = 1.0f64;
            for blk in t + 1..=t + n {
                let b = (blk as f64 - start_call).max(0.0);
                keep *= 1.0 - sma * (b / (b + h));
            }
            let m = SubnetMovingPrice::<Runtime>::get(d);
            before.push((d, m));
            let pc = spot.get(&d).copied().unwrap_or(0.0).min(1.0);
            SubnetMovingPrice::<Runtime>::insert(d, I96F32::saturating_from_num(pc + (m.to_num::<f64>() - pc) * keep));
        }
        before
    }

    /// The fast moving prices after n blocks, the same way.
    fn move_fast_prices(&self, n: u64, spot: &BTreeMap<NetUid, f64>) {
        use pallet_subtensor::{SubnetFastMovingPrice, SubnetMechanism};
        use substrate_fixed::types::U64F64;
        let w_fast = std::f64::consts::LN_2 / (pallet_subtensor::BASKET_FAST_EMA_HALF_LIFE_BLOCKS.max(1) as f64);
        let keep_fast = (1.0 - w_fast).powf(n as f64);
        for &d in self.non_root.iter().filter(|d| SubnetMechanism::<Runtime>::get(**d) == 1) {
            let p = spot.get(&d).copied().unwrap_or(0.0);
            let fast = SubnetFastMovingPrice::<Runtime>::get(d).map(|f| f.to_num::<f64>()).unwrap_or(p);
            SubnetFastMovingPrice::<Runtime>::insert(d, U64F64::saturating_from_num((p + (fast - p) * keep_fast).max(0.0)));
        }
    }

    /// One step of n blocks after block t.
    fn step(&mut self, t: u64, n: u64) {
        frame_system::Pallet::<Runtime>::set_block_number(u32::try_from(t + 1).unwrap_or(u32::MAX));
        let price = |d: NetUid| node_subtensor_runtime::Swap::current_price(d).to_num::<f64>();
        let mut spot: BTreeMap<NetUid, f64> = self.non_root.iter().map(|d| (*d, price(*d))).collect();
        // The emission gate bar (EmissionGateBar): the chain's get_shares refreshes it only at a block
        // that is a multiple of EMISSION_BAR_UPDATE_INTERVAL (maybe_update_emission_gate_bar). Read at
        // block t + 1 alone, the terms would never meet such a block when t + 1 is off that grid,
        // and the bar would stay at the seed's value. So when the step holds one, the terms are read
        // at the first of them: the bar is refreshed once per step, from the step-start state.
        let iv = SubtensorModule::EMISSION_BAR_UPDATE_INTERVAL.max(1);
        let bar_block = (t + 1).div_ceil(iv) * iv;
        if bar_block <= t + n {
            frame_system::Pallet::<Runtime>::set_block_number(u32::try_from(bar_block).unwrap_or(u32::MAX));
            self.f.gate_bar_reads += 1;
        }
        // The shares follow the moving prices, and those drift through a long step: the terms are read at the ones
        // of its middle.
        let start = if n > 1 { self.move_prices(t, n / 2, &spot) } else { Vec::new() };
        let tm = self.terms();
        for (d, m) in start {
            pallet_subtensor::SubnetMovingPrice::<Runtime>::insert(d, m);
        }
        if !tm.root_sell_flag {
            self.f.root_flag_off_steps += 1;
        }
        frame_system::Pallet::<Runtime>::set_block_number(u32::try_from(t + 1).unwrap_or(u32::MAX));
        let end = t + n;
        // The part of the step's blocks that end at the price after the drain: a block counts with the price at its
        // end. With several epochs in the step, the mean over them. With none the price drifts evenly.
        let mut after = BTreeMap::new();
        let subnets = self.non_root.clone();
        for d in subnets {
            let du = u16::from(d);
            // The epoch blocks of d in (t, t+n]: drained once, at the last of them.
            let mut e_last = None;
            if let Some(&first) = self.next_epoch.get(&du) {
                if first <= end {
                    let tempo = u64::from(SubtensorModule::get_tempo(d)).max(1);
                    let m = (end - first) / tempo;
                    let last = first + m * tempo;
                    self.f.epochs_merged += m;
                    e_last = Some(last.max(t + 1));
                    after.insert(d, ((end + 1 - last.max(t + 1)) as f64 + (m * tempo) as f64 / 2.0) / n as f64);
                    self.next_epoch.insert(du, last + tempo);
                }
            }
            match e_last {
                Some(e) => {
                    frame_system::Pallet::<Runtime>::set_block_number(u32::try_from(t + 1).unwrap_or(u32::MAX));
                    // The tax of block e comes after its drain, as in the chain's block_step.
                    self.accrue(d, e - t, &tm);
                    self.pool_tax(d, e - t - 1);
                    self.drain(d, e);
                    frame_system::Pallet::<Runtime>::set_block_number(u32::try_from((e + 1).min(end)).unwrap_or(u32::MAX));
                    self.accrue(d, end - e, &tm);
                    self.pool_tax(d, end - e + 1);
                }
                None => {
                    self.accrue(d, n, &tm);
                    self.pool_tax(d, n);
                }
            }
        }
        frame_system::Pallet::<Runtime>::set_block_number(u32::try_from(end).unwrap_or(u32::MAX));
        for (d, p) in &mut spot {
            *p += (price(*d) - *p) * after.get(d).copied().unwrap_or((n + 1) as f64 / (2 * n) as f64);
        }
        self.move_prices(t, n, &spot);
        self.move_fast_prices(n, &spot);
        emission::refresh_root_prop();
        if self.a.oracle == Oracle::Maintained {
            if let Some(fh) = self.p.feed_h {
                let st = pallet_subtensor::TaoUsdPrice::<Runtime>::get().map(|s| Feed { accepted: s.accepted, feed: s.feed, fed_at: s.fed_at });
                match st.map(|s| feed_transition(&s, end, fh.feed)) {
                    Some(Ok(x)) => pallet_subtensor::TaoUsdPrice::<Runtime>::put(pallet_subtensor::TaoUsdPriceState {
                        accepted: x.accepted,
                        feed: x.feed,
                        fed_at: x.fed_at,
                    }),
                    Some(Err(e)) => self.f.errors.push(format!("block {end}: the oracle write: {e}")),
                    None => self.f.errors.push(format!("block {end}: the TAO/USD record is gone")),
                }
            }
        }
        self.f.steps += 1;
    }
}

fn meta(a: &SimArgs, p: &Plan, f: &Fast, hs: &[u32], complete: bool, blocks_run: u32, sim_s: f64, shas: &[String; 3]) -> Value {
    let v = &node_subtensor_runtime::VERSION;
    let (keep, why) = p.root_parts.meta(a.scenario);
    let mut m = json!({
        "complete": complete,
        "run_checks_pending": [],
        "sim_block": p.b0,
        "horizons": hs,
        "blocks": a.blocks,
        "blocks_run": blocks_run,
        "sim_s": (sim_s * 1000.0).round() / 1000.0,
        "scenario": a.scenario.name(),
        "root_sell_rule": root_sell_rule(a),
        "validators_keep_pct": keep,
        "validators_keep_reason": why,
        "engine": "fast",
        "step_k": a.step,
        "step_plan": a.step_plan(),
        "oracle": if a.oracle == Oracle::Maintained { "maintained" } else { "frozen" },
        "spec_version": v.spec_version,
        "chain_settings": p.settings,
        "seed_sha12": shas[0],
        "decls_sha12": shas[1],
        "bin_sha12": shas[2],
        "fast": {
            "steps": f.steps,
            "epochs_drained": f.epochs,
            "epoch_blocks_merged": f.epochs_merged,
            "inject_calls": f.inject_calls,
            "gate_bar_reads": f.gate_bar_reads,
            "pool_tax_tao": f.pool_tax_tao_rao.to_string(),
            "pool_tax_alpha": f.pool_tax_alpha_rao.to_string(),
            "long_interest_charges": f.long_charges,
            "long_interest_alpha_sold": f.long_alpha_sold_rao.to_string(),
            "long_interest_tao_burned": f.long_tao_burned_rao.to_string(),
            "gamma_pending_left": f.gamma_pending_left,
            "gamma_shares_converted": f.gamma_converted,
            "gamma_shares_failed": f.gamma_failed,
            "gamma_alpha_sold": f.gamma_alpha_sold.to_string(),
            "gamma_shares_at_start": f.gamma_pairs,
            "root_lots_sold": f.root_sold,
            "root_alpha_sold": f.root_sold_rao.to_string(),
            "root_tao_received": f.root_sold_tao_rao.to_string(),
            "root_alpha_written_off": f.root_written_off_rao.to_string(),
            "root_alpha_kept_by_validators": f.root_kept_rao.to_string(),
            "root_lots_carried": f.root_carried,
            "miner_lots_sold": f.miner_sold,
            "miner_alpha_sold": f.miner_sold_rao.to_string(),
            "miner_tao_received": f.miner_sold_tao_rao.to_string(),
            "miner_lots_carried": f.miner_carried,
            "miner_alpha_withheld": f.miner_withheld_rao.to_string(),
            "server_alpha_held": f.server_held_rao.to_string(),
            "root_alpha_held": f.root_held_rao.to_string(),
            "root_flag_off_steps": f.root_flag_off_steps,
            "root_flag_off_kept_rao": f.root_flag_off_kept_rao.to_string(),
            "root_flag_off_recycled_rao": f.root_flag_off_recycled_rao.to_string(),
            "root_only_state": if f.root_only_known { "known" } else { "unknown" },
            "root_only_subnets": f.root_only_subnets,
            "root_only_drains": f.root_only_drains,
            "root_only_alpha_recycled": f.root_only_recycled_rao.to_string(),
            "left_out": [
                "the per-block cap on epochs: a deferred epoch is drained at its scheduled block",
                "in the gamma conversion: the sale floor, the purchase ceiling and the author fee settlement",
                "the block hook's other work (registration prices, the basket flush, the root maps), which moves no forecast value",
                "the lending hook but for the interest of the open longs: no lending position opens, closes or ends",
                "the epoch consensus: a subnet on Null consensus (SubnetEpochConsensus) is drained by the same rule as a Yuma subnet; the chain's non-Yuma epoch rules are not modelled"
            ],
        },
    });
    if let Some(c) = &a.compare {
        m["comparison"] = c.meta();
    }
    m
}

fn result(a: &SimArgs, p: &Plan, r: &FastRun, hs: &[u32], complete: bool, blocks_run: u32, sim_s: f64, shas: &[String; 3]) -> Vec<u8> {
    let cells = readout(p.b0, hs, &p.s0, &r.payouts, &r.prices);
    let mut top = Map::new();
    top.insert("meta".into(), meta(a, p, &r.f, hs, complete, blocks_run, sim_s, shas));
    top.insert("subnets".into(), subnets_json(&cells, a.scenario.name()));
    let mut s = serde_json::to_string(&Value::Object(top)).expect("result json");
    s.push('\n');
    s.into_bytes()
}

/// The fast run, on the seeded state; writes the upto files, the drain log, the step CSV and the
/// final file, then exits (0, or 3 when a check failed).
#[allow(clippy::too_many_arguments)]
pub(super) fn run(a: &SimArgs, p: &Plan, ext: &mut Flat, label: &str, outd: &Path, shas: [String; 3], t_all: Instant, non_root: &[u16]) -> ! {
    let mut dlog = std::io::BufWriter::new(crate::open_new(&outd.join(format!("sim-{label}-drains.csv"))));
    writeln!(dlog, "block,netuid,item,drained_rao").expect("drain log header");
    let mut csv = std::io::BufWriter::new(crate::open_new(&outd.join(format!("sim-{label}-blocks.csv"))));
    writeln!(csv, "step_start,blocks,us,epochs_drained").expect("csv header");
    let b0 = u64::from(p.b0);
    let end = b0 + u64::from(a.blocks);
    let mut r = FastRun {
        a,
        p,
        non_root: non_root.iter().map(|n| NetUid::from(*n)).collect(),
        mb_bits: p.mb_bits.clone(),
        tax_f: 0.0,
        next_epoch: BTreeMap::new(),
        moving_seen: None,
        turn_steps: 0,
        long_paid: BTreeMap::new(),
        old_sharing: None,
        unsold_r: BTreeMap::new(),
        unsold_s: BTreeMap::new(),
        payouts: Vec::new(),
        prices: BTreeMap::from([(p.b0, p.p_b.clone())]),
        f: Fast::default(),
    };
    let t_loop = Instant::now();
    let mut written = Vec::new();
    ext.execute_with(|| {
        let q64 = SubtensorModule::pool_liquidity_tax_fraction_q64(SubtensorModule::get_pool_liquidity_tax_bps());
        r.tax_f = q64 as f64 / 2f64.powi(64);
        r.old_sharing = a.compare.filter(|c| c.old_sharing).map(|_| compare::OldSharing::new());
        // The root-only flags, once from the seed state: no step changes the maps they read.
        let flags: Vec<(u16, Option<bool>)> =
            non_root.iter().map(|&n| (n, crate::terms::root_only_last_epoch(NetUid::from(n), p.root_only_read))).collect();
        r.f.root_only_known = flags.iter().all(|(_, f)| f.is_some());
        r.f.root_only_subnets = flags.iter().filter(|(_, f)| *f == Some(true)).map(|(n, _)| *n).collect();
        for &n in non_root {
            if let Some(e) = SubtensorModule::get_next_epoch_start_block(NetUid::from(n)) {
                r.next_epoch.insert(n, e.max(b0 + 1));
            }
            for (target, share) in pallet_subtensor::SubnetGammaEmission::<Runtime>::get(NetUid::from(n)).iter() {
                r.f.gamma_pairs.push((n, u16::from(*target), *share));
            }
        }
        let mut t = b0;
        let mut next_h = 0usize;
        while t < end {
            let h_block = a.horizons.get(next_h).map(|h| b0 + u64::from(*h)).unwrap_or(end);
            // The step here: the finer ones near the start first, each up to its own end.
            let early = a.early.iter().find(|(until, _)| t - b0 < u64::from(*until));
            let (part_end, k) = early.map_or((end, a.step), |(until, k)| (b0 + u64::from(*until), *k));
            let n = r.up_to_the_turn(t, u64::from(k.max(1)).min(h_block - t).min(end - t).min(part_end - t));
            let (e0, c0) = (r.f.epochs, Instant::now());
            r.step(t, n);
            t += n;
            writeln!(csv, "{},{n},{},{}", t - n + 1, c0.elapsed().as_micros(), r.f.epochs - e0).expect("csv row");
            if t == h_block && next_h < a.horizons.len() {
                let tb = u32::try_from(t).expect("u32 block");
                r.prices.insert(tb, spot_prices(&p.emit));
                next_h += 1;
                let hs = &a.horizons[..next_h];
                let body = result(a, p, &r, hs, false, tb - p.b0, t_all.elapsed().as_secs_f64(), &shas);
                let path = outd.join(format!("sim-{label}.upto-{}.json", a.horizons[next_h - 1]));
                write_atomic(&path, &body);
                written.push(format!("INFO checkpoint horizon={} block={t} s={:.3} file={} sha12={}", a.horizons[next_h - 1], t_all.elapsed().as_secs_f64(), path.display(), crate::sha12(&body)));
            }
        }
    });
    for line in &written {
        println!("{line}");
    }
    for p in &r.payouts {
        writeln!(dlog, "{},{},validator,{}", p.block, p.netuid, p.paid_rao).expect("drain log row");
    }
    dlog.flush().expect("drain log flush");
    csv.flush().expect("csv flush");
    let loop_s = t_loop.elapsed().as_secs_f64();
    if let Some(p) = &a.state_dump {
        ext.execute_with(|| crate::dump_state(Path::new(p)));
    }
    if !r.f.errors.is_empty() {
        for e in r.f.errors.iter().take(20) {
            eprintln!("ERROR {e}");
        }
        eprintln!("ERROR the fast run found {} problem(s); no final file (exit 3)", r.f.errors.len());
        std::process::exit(3);
    }
    let body = result(a, p, &r, &a.horizons, true, a.blocks, t_all.elapsed().as_secs_f64(), &shas);
    let final_path = outd.join(format!("sim-{label}.json"));
    write_atomic(&final_path, &body);
    println!(
        "INFO simulate done engine=fast step={} steps={} epochs={} loop_s={loop_s:.3} s={:.3} file={} sha12={}",
        a.step_plan(),
        r.f.steps,
        r.f.epochs,
        t_all.elapsed().as_secs_f64(),
        final_path.display(),
        crate::sha12(&body)
    );
    std::process::exit(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_root_only_subnet_recycles_its_validator_alpha_and_drains_0() {
        use pallet_subtensor::SubnetAlphaOut;
        sp_io::TestExternalities::default().execute_with(|| {
            let d = NetUid::from(7);
            SubnetAlphaOut::<Runtime>::insert(d, AlphaBalance::from(10_000u64));
            // unflagged: as before, v recorded for the yield, SubnetAlphaOut as it was
            assert_eq!(validator_drained(d, 300, false), 300);
            assert_eq!(alpha_u64(SubnetAlphaOut::<Runtime>::get(d)), 10_000);
            // flagged: 0 recorded, SubnetAlphaOut falls by v
            assert_eq!(validator_drained(d, 300, true), 0);
            assert_eq!(alpha_u64(SubnetAlphaOut::<Runtime>::get(d)), 9_700);
            // flagged with nothing pending: nothing moves
            assert_eq!(validator_drained(d, 0, true), 0);
            assert_eq!(alpha_u64(SubnetAlphaOut::<Runtime>::get(d)), 9_700);
        });
    }

    #[test]
    fn the_pool_tax_of_n_blocks_is_n_taxes_of_one_block_and_keeps_the_price() {
        let f = SubtensorModule::pool_liquidity_tax_fraction_q64(1800) as f64 / 2f64.powi(64);
        let (tao0, alpha0) = (12_345_678_901_234u64, 987_654_321_098_765u64);
        // 1800 blocks one by one, as the chain takes them, against one burn of 1800 blocks.
        let (mut t, mut a) = (tao0, alpha0);
        for _ in 0..1800 {
            let (bt, ba) = tax_burns(t, a, f, 1, 1_000_000);
            t -= bt;
            a -= ba;
        }
        let (bt, ba) = tax_burns(tao0, alpha0, f, 1800, 1_000_000);
        assert!((tao0 - bt).abs_diff(t) < 4_000 && (alpha0 - ba).abs_diff(a) < 400_000, "{} {} vs {t} {a}", tao0 - bt, alpha0 - ba);
        let p = |t: u64, a: u64| t as f64 / a as f64;
        assert!((p(tao0 - bt, alpha0 - ba) / p(tao0, alpha0) - 1.0).abs() < 1e-9);
        // a year at 18 percent leaves 82 percent of both sides
        let blocks = u64::try_from(pallet_subtensor::staking::lending::BLOCKS_PER_YEAR).unwrap();
        let (bt, _) = tax_burns(tao0, alpha0, f, blocks, 1_000_000);
        assert!(((tao0 - bt) as f64 / tao0 as f64 - 0.82).abs() < 1e-6);
        // off, and a pool at the floor: nothing
        assert_eq!(tax_burns(tao0, alpha0, 0.0, 1800, 1_000_000), (0, 0));
        assert_eq!(tax_burns(1_000_000, alpha0, f, 1800, 1_000_000), (0, 0));
    }

    #[test]
    fn a_gamma_purchase_adds_its_tao_and_the_bonus_to_the_flow_and_no_recent_buying() {
        use pallet_subtensor::{FlowBurnBonusBps, FlowNet, FlowUnmatured};
        sp_io::TestExternalities::default().execute_with(|| {
            let d = NetUid::from(7);
            flow_gamma(d, 1_000); // no flow record yet: nothing, as on the chain
            assert!(!FlowNet::<Runtime>::contains_key(d));
            FlowNet::<Runtime>::insert(d, 500);
            FlowBurnBonusBps::<Runtime>::put(2_500);
            let before = FlowUnmatured::<Runtime>::get(d);
            flow_gamma(d, 1_000);
            assert_eq!(FlowNet::<Runtime>::get(d), 500 + 1_000 + 250);
            assert_eq!(FlowUnmatured::<Runtime>::get(d), before);
        });
    }

    #[test]
    fn root_alpha_is_queued_by_the_rule_all_whatever_the_flag() {
        use pallet_subtensor::{PendingRootAlphaDivs, SubnetAlphaOut};
        sp_io::TestExternalities::default().execute_with(|| {
            let d = NetUid::from(7);
            let pend = || alpha_u64(PendingRootAlphaDivs::<Runtime>::get(d));
            let out = || alpha_u64(SubnetAlphaOut::<Runtime>::get(d));
            SubnetAlphaOut::<Runtime>::insert(d, AlphaBalance::from(10_000u64));
            // flag on: queued under both rules, SubnetAlphaOut as it was
            assert!(root_alpha_to(d, 100, true, false));
            assert!(root_alpha_to(d, 100, true, true));
            assert_eq!((pend(), out()), (200, 10_000));
            // flag off, the rule all: queued, SubnetAlphaOut as it was
            assert!(root_alpha_to(d, 300, false, true));
            assert_eq!((pend(), out()), (500, 10_000));
            // flag off, chain-flag (or the none scenario): recycled as the chain recycles it, the pending as it was
            assert!(!root_alpha_to(d, 300, false, false));
            assert_eq!((pend(), out()), (500, 9_700));
        });
    }
}
