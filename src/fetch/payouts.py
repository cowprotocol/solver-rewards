"""Logic for Post CIP 20 Solver Payout Calculation"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from math import ceil, floor

import numpy as np
import pandas as pd
from dune_client.types import Address
from pandas import DataFrame, Series

from src.config import AccountingConfig
from src.fetch.dune import DuneFetcher
from src.fetch.overdrafts import fetch_outstanding_overdrafts
from src.logger import log_saver, set_log
from src.models.accounting_period import AccountingPeriod
from src.models.overdraft import Overdraft, OverdraftRepayment
from src.models.token import Token
from src.models.transfer import Transfer
from src.pg_client import MultiInstanceDBFetcher
from src.utils.print_store import Category

log = set_log(__name__)

TSOLVER_NAME = "Tsolver"
TSOLVER_REWARD_TARGET = Address("0x1aaaa287890837c8326dd1fedd2308e8a4e89290")
ENVIRONMENT_PREFIXES = ("prod-", "barn-")

SOLVER_PAYOUTS_COLUMNS = [
    "solver",
    "solver_name",
    "primary_reward_eth",
    "primary_reward_cow",
    "consistency_reward_eth",
    "consistency_reward_cow",
    "quote_reward_cow",
    "protocol_fee_eth",
    "network_fee_eth",
    "slippage_eth",
    "reward_target",
    "buffer_accounting_target",
    "reward_token_address",
    "service_fee",
    "hodl_safe_address",
    "hodl_share",
]
PARTNER_PAYOUTS_COLUMNS = ["partner", "partner_fee_eth", "partner_fee_tax"]


@dataclass
class PeriodPayouts:
    """Dataclass to keep track of reimbursements, rewards and solver overdrafts"""

    overdrafts: list[Overdraft]
    # ETH Reimbursements & COW Rewards
    transfers: list[Transfer]
    # Overdraft repayments, withheld from the transfers above
    overdraft_repayments: list[OverdraftRepayment] = field(default_factory=list)


class RewardAndPenaltyDatum:  # pylint: disable=too-many-instance-attributes
    """
    All pertinent information and functionality related to individual solver payout (or overdraft)
    """

    def __init__(  # pylint: disable=too-many-arguments, too-many-positional-arguments
        self,
        solver: Address,
        solver_name: str,
        reward_target: Address,  # recipient address of rewards
        buffer_accounting_target: Address,  # recipient address of net buffer changes
        primary_reward_eth: int,
        consistency_reward_eth: int,
        slippage_eth: int,
        primary_reward_cow: int,
        consistency_reward_cow: int,
        quote_reward_cow: int,
        service_fee: Fraction,
        reward_token_address: Address,
        hodl_safe_address: Address | None = None,
        hodl_share: Fraction = Fraction(0),
    ):

        assert quote_reward_cow >= 0, "invalid quote_reward_cow"
        assert 0 <= hodl_share <= 1, f"invalid hodl_share {hodl_share}"
        assert (
            hodl_share == 0 or hodl_safe_address is not None
        ), f"Solver {solver_name} has hodl_share {hodl_share} but no HODL safe"
        if solver_name and strip_environment_prefix(solver_name) == TSOLVER_NAME:
            assert reward_target == TSOLVER_REWARD_TARGET, (
                f"{TSOLVER_NAME} reward target must be {TSOLVER_REWARD_TARGET}, "
                f"got {reward_target}"
            )
            assert (
                hodl_safe_address is None and hodl_share == 0
            ), f"{TSOLVER_NAME} must not have a HODL safe"

        self.solver = solver
        self.solver_name = solver_name
        self.reward_target = reward_target
        self.buffer_accounting_target = buffer_accounting_target
        self.slippage_eth = slippage_eth
        self.primary_reward_eth = primary_reward_eth
        self.primary_reward_cow = primary_reward_cow
        self.consistency_reward_eth = consistency_reward_eth
        self.consistency_reward_cow = consistency_reward_cow
        self.quote_reward_cow = quote_reward_cow
        self.service_fee = service_fee
        self.reward_token_address = reward_token_address
        self.hodl_safe_address = hodl_safe_address
        self.hodl_share = hodl_share

    @classmethod
    def from_series(cls, frame: Series) -> RewardAndPenaltyDatum:
        """Constructor from row in Dataframe"""
        slippage = int(frame["slippage_eth"]) + int(frame["network_fee_eth"])
        solver = frame["solver"]
        reward_target = frame["reward_target"]
        if pd.isna(reward_target):
            log.warning(
                f"Solver {solver} without reward_target. "
                f"Using solver submission address instead."
            )
            reward_target = solver

        buffer_accounting_target = frame["buffer_accounting_target"]
        if pd.isna(buffer_accounting_target):
            log.warning(
                f"Solver {solver} without buffer_accounting_target. "
                f"Using solver submission address instead."
            )
            buffer_accounting_target = solver

        return cls(
            solver=Address(solver),
            solver_name=frame["solver_name"],
            reward_target=Address(reward_target),
            buffer_accounting_target=Address(buffer_accounting_target),
            slippage_eth=slippage,
            primary_reward_eth=int(frame["primary_reward_eth"]),
            primary_reward_cow=int(frame["primary_reward_cow"]),
            consistency_reward_eth=int(frame["consistency_reward_eth"]),
            consistency_reward_cow=int(frame["consistency_reward_cow"]),
            quote_reward_cow=int(frame["quote_reward_cow"]),
            service_fee=Fraction(frame["service_fee"]),
            reward_token_address=Address(frame["reward_token_address"]),
            hodl_safe_address=(
                None
                if pd.isna(frame["hodl_safe_address"])
                else Address(frame["hodl_safe_address"])
            ),
            hodl_share=Fraction(frame["hodl_share"]),
        )

    def total_outgoing_eth(self) -> int:
        """Total outgoing amount (including slippage) for the payout."""
        return self.total_eth_reward() + self.slippage_eth

    def total_cow_reward(self) -> int:
        """Total outgoing COW token reward"""
        raw_solver_competition_cow_reward = (
            self.primary_reward_cow + self.consistency_reward_cow
        )
        return (
            int(self.reward_scaling() * raw_solver_competition_cow_reward)
            if raw_solver_competition_cow_reward > 0
            else raw_solver_competition_cow_reward
        )

    def total_eth_reward(self) -> int:
        """Total outgoing ETH reward"""
        raw_solver_competition_eth_reward = (
            self.primary_reward_eth + self.consistency_reward_eth
        )
        return (
            int(self.reward_scaling() * raw_solver_competition_eth_reward)
            if raw_solver_competition_eth_reward > 0
            else raw_solver_competition_eth_reward
        )

    def reward_scaling(self) -> Fraction:
        """Scaling factor for service fee
        The reward is multiplied by this factor"""
        return 1 - self.service_fee

    def is_overdraft(self) -> bool:
        """
        True if the solver's complete combined data results in a net negative
        """
        return self.total_outgoing_eth() < 0

    def cow_transfers(self, amount_wei: int) -> list[Transfer]:
        """COW transfers for a reward of `amount_wei`.

        If the solver has a HODL safe, `hodl_share` of the amount goes to the HODL safe and
        the remainder to the reward target. Otherwise everything goes to the reward target.
        Raises AssertionError if `amount_wei` is not positive.
        """
        assert amount_wei > 0, f"Can't construct non-positive transfer of {amount_wei}"
        token = Token(self.reward_token_address, 18)  # remove magic constant
        hodl_amount = int(amount_wei * self.hodl_share) if self.hodl_safe_address else 0
        result = []
        if amount_wei - hodl_amount > 0:
            result.append(
                Transfer(
                    token=token,
                    recipient=self.reward_target,
                    amount_wei=amount_wei - hodl_amount,
                )
            )
        if hodl_amount > 0:
            assert self.hodl_safe_address is not None
            result.append(
                Transfer(
                    token=token,
                    recipient=self.hodl_safe_address,
                    amount_wei=hodl_amount,
                )
            )
        return result

    def as_payouts(self) -> list[Transfer]:
        """
        Isolating the logic of how solvers are paid out according to their
            execution costs, rewards and slippage
        """
        quote_reward_cow = int(self.reward_scaling() * self.quote_reward_cow)
        result = []
        if quote_reward_cow > 0:
            result += self.cow_transfers(quote_reward_cow)
        if self.is_overdraft():
            return result

        total_eth_reward = int(self.total_eth_reward())
        total_cow_reward = int(self.total_cow_reward())

        reimbursement_eth = int(self.slippage_eth)
        # We do not have access to token conversion here, but we do have other converted values
        # x_eth:x_cow = y_eth:y_cow --> y_cow = y_eth * x_cow / x_eth
        reimbursement_cow = (
            (reimbursement_eth * total_cow_reward) // total_eth_reward
            if total_eth_reward != 0
            else 0
        )
        if reimbursement_eth > 0 > total_cow_reward:
            # If the total payment is positive but the total rewards are negative,
            # pay the total payment in ETH. The total payment corresponds to reimbursement,
            # reduced by the negative reward.
            # Note that;
            # reimbursement_eth + reward_eth
            # = self.total_eth_reward() + self.exec_cost + self.slippage_eth
            # = self.payment_eth + self.slippage_eth
            # = self.total_outgoing_eth()
            # >= 0 (because not self.is_overdraft())
            try:
                result.append(
                    Transfer(
                        token=None,
                        recipient=self.buffer_accounting_target,
                        amount_wei=reimbursement_eth + total_eth_reward,
                    )
                )
            except AssertionError:
                log.warning(
                    f"Invalid ETH Transfer {self.solver} "
                    f"with amount={reimbursement_eth + total_eth_reward}"
                )

            return result

        if reimbursement_eth < 0 < total_cow_reward:
            # If the total payment is positive but the total reimbursement is negative,
            # pay the total payment in COW. The total payment corresponds to a payment of rewards,
            # reduced by the negative reimbursement.
            try:
                result += self.cow_transfers(reimbursement_cow + total_cow_reward)
            except AssertionError:
                log.warning(
                    f"Invalid COW Transfer {self.solver} "
                    f"with amount={reimbursement_cow + total_cow_reward}"
                )

            return result

        try:
            result.append(
                Transfer(
                    token=None,
                    recipient=self.buffer_accounting_target,
                    amount_wei=reimbursement_eth,
                )
            )
        except AssertionError:
            log.warning(
                f"Invalid ETH Transfer {self.solver} with amount={reimbursement_eth}"
            )
        try:
            result += self.cow_transfers(total_cow_reward)
        except AssertionError:
            log.warning(
                f"Invalid COW Transfer {self.solver} with amount={total_cow_reward}"
            )

        return result


@dataclass(frozen=True)
class OverdraftDeduction:
    """Result of withholding an overdraft from the transfers of one solver."""

    # The transfers that are still paid out
    transfers: list[Transfer]
    # The part of the overdraft that is repaid, in wei of the native token
    repaid_wei: int
    # The amount of the native token withheld from the transfers
    withheld_native_wei: int
    # The amount of COW withheld from the transfers
    withheld_cow_wei: int


@dataclass(frozen=True)
class SolverSettlement:
    """Transfers of one solver and the change of its overdraft in the contract."""

    transfers: list[Transfer]
    overdraft: Overdraft | None = None
    repayment: OverdraftRepayment | None = None


def withhold_from_transfers(
    transfers: list[Transfer],
    owed_wei: int,
    exchange_rate: Fraction,
    min_transfer: int,
    min_repayment: int,
) -> tuple[list[Transfer], int, int]:
    """Withhold an amount owed in the native token from the transfers of one token.

    The transfers are reduced in the order given until `owed_wei` is covered or
    nothing is left to withhold. `exchange_rate` is the number of tokens equivalent
    to one unit of the native token. Transfers below `min_transfer` are never paid
    out, so nothing is withheld from them. Nothing is withheld at all if that would
    be less than `min_transfer`, or repay less than `min_repayment`.

    Returns the transfers that are still paid out, the amount withheld from the
    transfers, and the amount repaid with it in wei of the native token.
    """
    outstanding_wei = owed_wei
    withheld_wei = 0
    remaining_transfers: list[Transfer] = []
    for transfer in transfers:
        if transfer.amount_wei < min_transfer:
            remaining_transfers.append(transfer)
            continue
        transfer_value_wei = floor(transfer.amount_wei / exchange_rate)
        if outstanding_wei >= transfer_value_wei:
            withheld = transfer.amount_wei
            outstanding_wei -= transfer_value_wei
        else:
            # Rounded up
            withheld = ceil(outstanding_wei * exchange_rate)
            outstanding_wei = 0
        withheld_wei += withheld
        if transfer.amount_wei > withheld:
            remaining_transfers.append(
                Transfer(
                    token=transfer.token,
                    recipient=transfer.recipient,
                    amount_wei=transfer.amount_wei - withheld,
                )
            )

    repaid_wei = owed_wei - outstanding_wei
    if withheld_wei < min_transfer or repaid_wei < min_repayment:
        return transfers, 0, 0
    return remaining_transfers, withheld_wei, repaid_wei


def deduct_overdraft(
    transfers: list[Transfer],
    overdraft_wei: int,
    exchange_rate_native_to_cow: Fraction,
    config: AccountingConfig,
) -> OverdraftDeduction:
    """Withhold an overdraft from the transfers of one solver.

    Native token transfers are reduced first, then COW transfers, each in the order
    given, until the overdraft is covered or nothing is left to withhold. COW is
    valued in the native token at `exchange_rate_native_to_cow`. Transfers below the
    minimum transfer amount of their token are never paid out, so nothing is
    withheld from them.

    Nothing is withheld from the transfers of a token if that would be less than the
    minimum transfer amount of that token, or repay less than the minimum native
    token transfer.

    Parameters
    ----------
    transfers : list[Transfer]
        All transfers of one solver. Their token is either None (native token) or
        the reward token (COW).
    overdraft_wei : int
        The overdraft of the solver in wei of the native token.
    exchange_rate_native_to_cow : Fraction
        Number of COW tokens equivalent to one unit of the native token.
    config : AccountingConfig
        Configuration with the minimum transfer amounts.

    Raises
    ------
    ValueError
        If the overdraft is negative or the exchange rate is not positive.
    """
    if overdraft_wei < 0:
        raise ValueError(f"Invalid overdraft {overdraft_wei}")
    if exchange_rate_native_to_cow <= 0:
        raise ValueError(f"Invalid exchange rate {exchange_rate_native_to_cow}")

    min_native_transfer = config.payment_config.min_native_token_transfer
    native_transfers, withheld_native_wei, repaid_native_wei = withhold_from_transfers(
        [transfer for transfer in transfers if transfer.token is None],
        overdraft_wei,
        Fraction(1),
        min_native_transfer,
        min_native_transfer,
    )
    cow_transfers, withheld_cow_wei, repaid_cow_wei = withhold_from_transfers(
        [transfer for transfer in transfers if transfer.token is not None],
        overdraft_wei - repaid_native_wei,
        exchange_rate_native_to_cow,
        config.payment_config.min_cow_transfer,
        min_native_transfer,
    )
    return OverdraftDeduction(
        native_transfers + cow_transfers,
        repaid_wei=repaid_native_wei + repaid_cow_wei,
        withheld_native_wei=withheld_native_wei,
        withheld_cow_wei=withheld_cow_wei,
    )


def settle_overdraft(
    payout_datum: RewardAndPenaltyDatum,
    outstanding_overdraft_wei: int,
    exchange_rate_native_to_cow: Fraction,
    period: AccountingPeriod,
    config: AccountingConfig,
) -> SolverSettlement:
    """Transfers and overdraft change of one solver.

    The overdraft of the solver is its outstanding overdraft (the balance in the
    overdrafts contract) plus the overdraft of this accounting period, if any. It is
    withheld from the transfers of the solver as far as they cover it, see
    `deduct_overdraft`: first from the native token transfers, then from the COW
    transfers to the reward target, then from the COW transfers to the HODL safe. The
    share of the HODL safe is the share of the COW rewards before the overdraft is
    withheld, so an outstanding overdraft does not reduce what goes to the HODL safe
    as long as the other transfers cover it. The balance in the overdrafts contract
    then has to change by the overdraft of this period minus the amount repaid: an
    increase is an Overdraft, a decrease an OverdraftRepayment. A repayment below the
    minimum native token transfer is not made.
    """
    transfers = payout_datum.as_payouts()
    new_overdraft_wei = (
        -int(payout_datum.total_outgoing_eth()) if payout_datum.is_overdraft() else 0
    )
    total_overdraft_wei = outstanding_overdraft_wei + new_overdraft_wei
    if total_overdraft_wei == 0:
        return SolverSettlement(transfers)

    deduction = deduct_overdraft(
        sorted(
            transfers,
            key=lambda transfer: transfer.recipient == payout_datum.hodl_safe_address,
        ),
        total_overdraft_wei,
        exchange_rate_native_to_cow,
        config,
    )
    transfers = deduction.transfers
    balance_change_wei = new_overdraft_wei - deduction.repaid_wei
    if balance_change_wei > 0:
        return SolverSettlement(
            transfers,
            overdraft=Overdraft(
                period=period,
                account=payout_datum.solver,
                name=payout_datum.solver_name,
                wei=balance_change_wei,
            ),
        )
    if -balance_change_wei >= config.payment_config.min_native_token_transfer:
        return SolverSettlement(
            transfers,
            repayment=OverdraftRepayment(
                period=period,
                account=payout_datum.solver,
                name=payout_datum.solver_name,
                wei=-balance_change_wei,
                withheld_native_wei=deduction.withheld_native_wei,
                withheld_cow_wei=deduction.withheld_cow_wei,
            ),
        )
    return SolverSettlement(transfers)


def prepare_payouts(  # pylint: disable=too-many-locals, too-many-arguments, too-many-positional-arguments
    solver_payouts: DataFrame,
    partner_payouts: DataFrame,
    period: AccountingPeriod,
    config: AccountingConfig,
    outstanding_overdrafts: dict[Address, int],
    exchange_rate_native_to_cow: Fraction,
) -> PeriodPayouts:
    """Prepare payouts.

    Prepares and calculates payouts for solvers and partners based on the input data.

    Parameters
    ----------
    solver_payouts : DataFrame
        Data frame containing payout information for solvers. The expected columns are defined by
        `SOLVER_PAYOUTS_COLUMNS`.

    partner_payouts : DataFrame
        Data frame containing payout information for partners. The expected columns are defined by
        `PARTNER_PAYOUTS_COLUMNS`.

    period : AccountingPeriod
        The current accounting period for which the payouts are being prepared.

    config : AccountingConfig
        Configuration object that contains payout-related settings, such as protocol fee
        configurations.

    outstanding_overdrafts : dict[Address, int]
        Outstanding overdraft per solver address, in wei of the native token, as stored
        in the overdrafts contract before this accounting period is settled. They are
        withheld from the transfers of the solver.

    exchange_rate_native_to_cow : Fraction
        Number of COW tokens equivalent to one unit of the native token. Used to
        withhold overdrafts from COW transfers.

    Returns
    -------
    PeriodPayouts
        An object containing the prepared overdrafts, overdraft repayments and transfers
        based on the input data.

    Raises
    ------
    AssertionError
        If the columns in the solver_payouts or partner_payouts DataFrame do not match the required
        columns.

    Notes
    -----
    - Overdrafts are calculated for solvers whose outgoing payouts exceed available balances.
    - An overdraft of a solver (outstanding or from this period) is withheld from the
        native token and COW transfers of that solver. The overdrafts contract is
        updated with the net change: a new overdraft or a repayment.
    - Transfers are constructed for batch and quote rewards, protocol fee payouts, partner payouts,
        and adjusted for any applicable taxes.
    - All transfers and overdrafts are accumulated and returned as part of the result.
    """

    assert set(SOLVER_PAYOUTS_COLUMNS) == set(solver_payouts.columns)
    assert set(PARTNER_PAYOUTS_COLUMNS) == set(partner_payouts.columns)

    overdrafts: list[Overdraft] = []
    overdraft_repayments: list[OverdraftRepayment] = []
    transfers: list[Transfer] = []
    for _, payment in solver_payouts.iterrows():
        payout_datum = RewardAndPenaltyDatum.from_series(payment)
        settlement = settle_overdraft(
            payout_datum,
            outstanding_overdrafts.get(payout_datum.solver, 0),
            exchange_rate_native_to_cow,
            period,
            config,
        )
        if settlement.overdraft is not None:
            print(f"Solver Overdraft! {settlement.overdraft}")
            overdrafts.append(settlement.overdraft)
        if settlement.repayment is not None:
            overdraft_repayments.append(settlement.repayment)
        transfers += settlement.transfers

    total_protocol_fee = int(solver_payouts["protocol_fee_eth"].sum())
    total_partner_fee = int(partner_payouts["partner_fee_eth"].sum())
    total_partner_fee_taxed = sum(
        int(row["partner_fee_eth"] * (1 - row["partner_fee_tax"]))
        for _, row in partner_payouts.iterrows()
    )
    total_partner_fee_tax = total_partner_fee - total_partner_fee_taxed

    net_protocol_fee = total_protocol_fee - total_partner_fee

    wrapped_native_token = Token(config.payment_config.wrapped_native_token_address, 18)
    if net_protocol_fee > 0:
        transfers.append(
            Transfer(
                token=wrapped_native_token,
                recipient=config.protocol_fee_config.protocol_fee_safe,
                amount_wei=net_protocol_fee,
            )
        )
    if total_partner_fee_tax > 0:
        transfers.append(
            Transfer(
                token=wrapped_native_token,
                recipient=config.protocol_fee_config.protocol_fee_safe,
                amount_wei=total_partner_fee_tax,
            )
        )
    for _, row in partner_payouts.iterrows():
        partner = row["partner"]
        partner_fee = int(row["partner_fee_eth"] * (1 - row["partner_fee_tax"]))
        assert partner_fee >= 0, f"Can't construct negative transfer of {partner_fee}"
        if partner_fee > 0 and Address(partner) != Address(
            "0x81BA8A2b895D30280bca199C2Ff75f3F058d4C6c"
        ):
            if (
                Address(partner)
                in config.protocol_fee_config.partners_with_wrapped_native_transfers
            ):
                target_token = wrapped_native_token
            else:
                target_token = None
            transfers.append(
                Transfer(
                    token=target_token,
                    recipient=Address(partner),
                    amount_wei=partner_fee,
                )
            )

    return PeriodPayouts(overdrafts, transfers, overdraft_repayments)


def compute_solver_payouts(
    data_per_solver: DataFrame, config: AccountingConfig, hodl_safes: DataFrame
) -> DataFrame:
    """Compute solver payouts.

    Information on solvers is combined with data on rewards, protocol fees, and buffer accounting to
    compute solver payouts.

    Parameters
    ----------
    data_per_solver : DataFrame
        Contains information about solver accounting.
    config : AccountingConfig
        Configuration object containing reward and payment settings, including token addresses.
    hodl_safes : DataFrame
        HODL safes of solvers, as returned by `MultiInstanceDBFetcher.get_hodl_safes`.

    Returns
    -------
    solver_payouts : DataFrame
        A consolidated DataFrame with solver payout information, including rewards, fees, and other
        accounting details. Merges and processes input DataFrames with applied default values and
        normalized fields.
        Missing values are set to zero or some other reasonable default value.
        The columns are SOLVER_PAYOUTS_COLUMNS:
        - solver : str
            "0x"-prefixed hex representation of the submission address of a solver.
        - solver_name : str
            Name of a solver.
        - primary_reward_eth : int
            Reward for settling batches in wei.
        - primary_reward_cow : int
            Reward for settling batches in wei.
        - consistency_reward_eth: int
            Reward for being consistent throughout the week in wei
        - consistency_reward_cow: int
            Reward for being consistent throughout the week in atoms of COW
        - quote_reward_cow : int
            Reward for providing quotes in atoms of COW.
        - protocol_fee_eth : int
            Protocol fee of a solver for settling batches in wei.
        - network_fee_eth : int
            Network fees in wei of a solver for settling batches.
        - slippage_eth : int
            Slippage in wei accrued by a solver in settling batches.
        - reward_target : str
            "0x"-prefixed hex representation of the reward target of a solver. All
            rewards are sent to this address.
        - buffer_accounting_target : str
            "0x"-prefixed hex representation of the buffer accounting target address of a solver.
            Results of the buffer accounting are sent to this address. It is equal to `solver` or
            `reward_target`.
        - reward_token_address : str
            "0x"-prefixed hex representation of the reward token contract address.
        - service_fee : Fraction
            The fraction of rewards which need to be paid to the CoW DAO.
        - hodl_safe_address : str | None
            "0x"-prefixed hex representation of the HODL safe of a solver with the service
            fee enabled, None for other solvers.
        - hodl_share : Fraction
            The fraction of COW transfers sent to `hodl_safe_address` instead of
            `reward_target`. Zero for solvers without a HODL safe.
    """
    solver_payouts = DataFrame(columns=SOLVER_PAYOUTS_COLUMNS, dtype=object)
    solver_payouts["solver"] = data_per_solver["solver"]
    solver_payouts["solver_name"] = data_per_solver["solver_name"]
    solver_payouts["primary_reward_eth"] = (
        data_per_solver["sum_batch_reward_native"].fillna(0).astype(object)
    )
    solver_payouts["primary_reward_cow"] = (
        data_per_solver["sum_batch_reward_cow"].fillna(0).astype(object)
    )
    solver_payouts["consistency_reward_eth"] = (
        data_per_solver["consistency_reward_native"].fillna(0).astype(object)
    )
    solver_payouts["consistency_reward_cow"] = (
        data_per_solver["consistency_reward_cow"].fillna(0).astype(object)
    )
    solver_payouts["quote_reward_cow"] = (
        data_per_solver["sum_quote_reward_cow"].fillna(0).astype(object)
    )
    solver_payouts["protocol_fee_eth"] = (
        data_per_solver["sum_protocol_fee_native"].fillna(0).astype(object)
    )
    solver_payouts["network_fee_eth"] = (
        data_per_solver["sum_network_fee_native"].fillna(0).astype(object)
    )
    solver_payouts["slippage_eth"] = (
        data_per_solver["sum_slippage_native"].fillna(0).astype(object)
    )
    solver_payouts["reward_target"] = data_per_solver["reward_target"]

    send_buffers_to_rewards_address_pools_addresses = [
        pool.address
        for pool in config.buffer_accounting_config.send_buffers_to_rewards_address_pools
    ]
    solver_payouts["buffer_accounting_target"] = np.where(
        data_per_solver["pool_address"].isin(
            send_buffers_to_rewards_address_pools_addresses
        ),
        data_per_solver["reward_target"],
        data_per_solver["solver"],
    )
    solver_payouts["reward_token_address"] = str(
        config.reward_config.reward_token_address
    )
    solver_payouts["service_fee"] = (
        data_per_solver["service_fee_enabled"] * config.reward_config.service_fee_factor
    )

    # Tsolver is exempt from the HODL split: the service fee still applies, but the
    # remaining COW goes entirely to the reward target.
    solver_payouts["hodl_safe_address"] = [
        (
            find_hodl_safe(name, reward_target, hodl_safes)
            if pd.notna(service_fee_enabled)
            and bool(service_fee_enabled)
            and strip_environment_prefix(name) != TSOLVER_NAME
            else None
        )
        for name, reward_target, service_fee_enabled in zip(
            data_per_solver["solver_name"],
            data_per_solver["reward_target"],
            data_per_solver["service_fee_enabled"],
        )
    ]
    solver_payouts["hodl_share"] = [
        config.hodl_config.hodl_share if safe is not None else Fraction(0)
        for safe in solver_payouts["hodl_safe_address"]
    ]

    solver_payouts = solver_payouts.sort_values(by="solver")

    assert set(solver_payouts.columns) == set(SOLVER_PAYOUTS_COLUMNS)

    return solver_payouts


def strip_environment_prefix(solver_name: str) -> str:
    """Remove the "prod-"/"barn-" prefix from a solver name, if present."""
    for prefix in ENVIRONMENT_PREFIXES:
        if solver_name.startswith(prefix):
            return solver_name[len(prefix) :]
    return solver_name


def _unique_hodl_safe(matches: DataFrame, description: str) -> str | None:
    """The single HODL safe among `matches`, None if there is none."""
    safes = set(matches["hodl_safe_address"].dropna().str.lower())
    if len(safes) > 1:
        raise ValueError(
            f"Multiple HODL safes found for {description}: {sorted(safes)}"
        )
    return safes.pop() if safes else None


def find_hodl_safe(
    solver_name: str, reward_target: str | None, hodl_safes: DataFrame
) -> str:
    """HODL safe of a solver.

    First matches the solver name (lowercased, with and without the "prod-"/"barn-" prefix)
    against `solver_name_lowercase`. If that fails, matches the reward target. Raises
    ValueError if no HODL safe is found or a match is ambiguous.
    """
    names = {solver_name.lower(), strip_environment_prefix(solver_name).lower()}
    by_name = hodl_safes[hodl_safes["solver_name_lowercase"].str.lower().isin(names)]
    safe = _unique_hodl_safe(by_name, f"solver name {solver_name}")
    if safe is not None:
        return safe

    if reward_target is not None and not pd.isna(reward_target):
        by_target = hodl_safes[
            hodl_safes["reward_target"].str.lower() == reward_target.lower()
        ]
        safe = _unique_hodl_safe(by_target, f"reward target {reward_target}")
        if safe is not None:
            log.info(
                f"HODL safe of {solver_name} matched by reward target {reward_target}."
            )
            return safe

    raise ValueError(
        f"Solver {solver_name} (reward target {reward_target}) has the service fee enabled "
        f"but no HODL safe could be matched by name or reward target."
    )


def compute_partner_payouts(partner_and_protocol_fees: DataFrame) -> DataFrame:
    """Combine partner fee information into partner fee payouts.

    Returns
    -------
    DataFrame
    """
    partner_payouts = DataFrame(columns=PARTNER_PAYOUTS_COLUMNS, dtype=object)
    partner_payouts["partner"] = partner_and_protocol_fees["partner_fee_recipient"]
    partner_payouts["partner_fee_eth"] = partner_and_protocol_fees[
        "sum_partner_fee_native"
    ]
    partner_payouts["partner_fee_tax"] = partner_and_protocol_fees["partner_fee_cut"]

    partner_payouts = partner_payouts[partner_payouts["partner"].notnull()]

    partner_payouts = partner_payouts.sort_values(by="partner")

    return partner_payouts


def summarize_payments(  # pylint: disable=too-many-locals
    solver_payouts: DataFrame,
    partner_payouts: DataFrame,
    exchange_rate_native_to_cow: Fraction,
    config: AccountingConfig,
) -> None:
    """Summarize payment information.

    Summarizes payment information, calculating various fees and rewards, and outputs a detailed
    payment breakdown log.

    The log is written to the global variable `log_saver`.

    Parameters
    ----------
    solver_payouts : DataFrame
        Contains payout details from solvers, including primary rewards, quote rewards, protocol
        fees, slippage, and network fees.

    partner_payouts : DataFrame
        Contains partner-related payout details such as partner fees and associated tax information.

    exchange_rate_native_to_cow : Fraction
        Exchange rate that defines the number of COW tokens equivalent to one unit of the native
        token.

    exchange_rate_native_to_eth : Fraction
        Exchange rate that defines the number of ETH tokens equivalent to one unit of the native
        token.

    config : AccountingConfig
        Configuration object containing payment parameters such as minimum acceptable native token
        transfer and COW transfer thresholds.
    """
    performance_reward = solver_payouts["primary_reward_cow"].sum()
    consistency_reward = solver_payouts["consistency_reward_cow"].sum()
    quote_reward = solver_payouts["quote_reward_cow"].sum()
    protocol_fee = solver_payouts["protocol_fee_eth"].sum()
    service_fee = sum(
        solver_payouts["service_fee"]
        * (
            solver_payouts["primary_reward_cow"]
            + solver_payouts["consistency_reward_cow"]
            + solver_payouts["quote_reward_cow"]
        )
    )
    partner_fee = partner_payouts["partner_fee_eth"].sum()
    partner_fee_taxed = sum(
        row["partner_fee_eth"] * (1 - row["partner_fee_tax"])
        for _, row in partner_payouts.iterrows()
    )
    partner_fee_tax = partner_fee - partner_fee_taxed
    slippage = solver_payouts["slippage_eth"].sum()
    network_fee = solver_payouts["network_fee_eth"].sum()

    min_native_token_transfer = config.payment_config.min_native_token_transfer
    min_cow_transfer = config.payment_config.min_cow_transfer

    log_saver.print(
        "Payment breakdown:\n"
        f"Performance Reward (before fee): {performance_reward / 10 ** 18:.4f}\n"
        f"Consistency Reward (before fee): {consistency_reward / 10 ** 18:.4f}\n"
        f"Quote Reward (before fee): {quote_reward / 10 ** 18:.4f}\n"
        f"CoW DAO Service Fees: {service_fee / 10 ** 18:.4f}\n"
        f"Protocol Fees (excluding partner fees): {(protocol_fee - partner_fee) / 10 ** 18:.4f}\n"
        f"Partner Fees (after tax): {(partner_fee - partner_fee_tax) / 10 ** 18:.4f}\n"
        f"Partner Fees Tax: {partner_fee_tax / 10 ** 18:.4f}\n"
        f"Network Fees: {network_fee / 10**18:.4f}\n"
        f"Slippage: {slippage / 10**18:.4f}\n\n"
        f"Exchange rate native token to COW: {exchange_rate_native_to_cow:.4f} COW/native token\n"
        f"Minimum native token transfer: {min_native_token_transfer / 10**18} units\n"
        f"Minimum COW transfer: {min_cow_transfer / 10**18} units\n",
        category=Category.TOTALS,
    )


def construct_payouts(
    orderbook: MultiInstanceDBFetcher,
    dune: DuneFetcher,
    config: AccountingConfig,
) -> PeriodPayouts:
    """Construct payouts by combining data from multiple sources.

    Parameters
    ----------
    orderbook : MultiInstanceDBFetcher
        Fetcher for analytics database providing batch and quote data.
    dune : DuneFetcher
        Fetcher for querying Dune to retrieve various metrics.
    config : AccountingConfig
        Configuration object containing all settings relevant to accounting.

    Returns
    -------
    list[Transfer]
        A list of Transfer objects representing the payouts.

    Notes
    -----
    Overdrafts are set and managed by an external contract. The outstanding overdraft of
    a solver is read from that contract and withheld from the transfers of the solver.
    """
    # pylint: disable=too-many-locals

    data_per_solver = orderbook.get_data_per_solver(
        accounting_period=dune.period, config=config
    )
    partner_and_protocol_fees = orderbook.get_partner_and_protocol_fees(
        accounting_period=dune.period, config=config
    )
    hodl_safes = orderbook.get_hodl_safes(config)
    solver_payouts = compute_solver_payouts(data_per_solver, config, hodl_safes)
    partner_payouts = compute_partner_payouts(partner_and_protocol_fees)
    exchange_rate_native_to_cow = Fraction(
        1 / data_per_solver.iloc[0]["conversion_rate_cow_to_native"]
    )

    summarize_payments(
        solver_payouts,
        partner_payouts,
        exchange_rate_native_to_cow,
        config,
    )

    outstanding_overdrafts = fetch_outstanding_overdrafts(
        [Address(solver) for solver in solver_payouts["solver"]], config
    )
    for solver, wei in outstanding_overdrafts.items():
        log_saver.print(
            f"Outstanding overdraft of solver {solver}: {wei / 10**18} native token units",
            Category.OVERDRAFT,
        )

    payouts = prepare_payouts(
        solver_payouts,
        partner_payouts,
        dune.period,
        config,
        outstanding_overdrafts=outstanding_overdrafts,
        exchange_rate_native_to_cow=exchange_rate_native_to_cow,
    )

    for overdraft in payouts.overdrafts:
        log_saver.print(str(overdraft), Category.OVERDRAFT)
    for repayment in payouts.overdraft_repayments:
        log_saver.print(str(repayment), Category.OVERDRAFT)
    return payouts
