"""Logic for Solana solver payouts.

The payouts are computed as in the dbt models of Solana
(`fct_solana_data_per_solver_and_accounting_period` and
`fct_solana_accounting_period_solver_transfer`), see `net_payout`:

- The rewards of a solver are the sum of its performance, consistency and quote rewards in
  COW. The service fee is taken from this sum, if it is positive. There is no service fee on
  slippage.
- If the value of rewards and slippage is negative in total, nothing is paid and the total is
  the overdraft. Otherwise, if one of the two is negative, it reduces the other one.

This differs from the EVM payouts (`src/fetch/payouts.py`), where quote rewards are paid
separately from the other rewards. The transfers are:

- COW (rewards, reduced by negative slippage) is paid on mainnet to the (EVM) reward target
  of the solver, with the HODL share to its HODL safe, like the COW transfers of the EVM
  networks.
- SOL (slippage, reduced by negative rewards) is paid on Solana to the Solana reward target
  of the solver (falling back to the solver address).
- Protocol fees (net of partner fees) and the partner fee cut are sent in SOL to the
  protocol fee recipient, partner fees (net of the cut) to the partners.

There is no overdrafts contract on Solana, so overdrafts are only reported and not carried
over to later accounting periods.
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

import pandas as pd
from dune_client.types import Address
from pandas import DataFrame, Series

from src.config import SolanaAccountingConfig
from src.fetch.payouts import RewardAndPenaltyDatum, find_hodl_safe
from src.logger import log_saver, set_log
from src.models.accounting_period import AccountingPeriod
from src.models.transfer import Transfer
from src.pg_client import bytearray2hex, fetch_analytics_db_table, fetch_hodl_safes
from src.utils.print_store import Category

log = set_log(__name__)

BASE58_ALPHABET = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")

# Native token transfers of a solver are made on Solana, to its Solana reward target. The
# EVM payout datum needs an (EVM) address for them, this is a placeholder.
SOLANA_NATIVE_RECIPIENT = Address.zero()


def is_base58_address(address: str) -> bool:
    """Light-weight sanity check for a base58 encoded Solana public key."""
    return 32 <= len(address) <= 44 and set(address) <= BASE58_ALPHABET


@dataclass(frozen=True)
class SolanaTransfer:
    """Native SOL transfer"""

    recipient: str
    amount_lamports: int
    solver_name: str  # or a description, e.g. "protocol fee"

    def __post_init__(self) -> None:
        assert (
            self.amount_lamports > 0
        ), f"Can't construct non-positive transfer of {self.amount_lamports}"
        assert is_base58_address(
            self.recipient
        ), f"Invalid Solana recipient {self.recipient}"

    @property
    def amount(self) -> float:
        """Transfer amount in SOL"""
        return self.amount_lamports / 10**9

    def as_csv_row(self) -> dict[str, str | int | float]:
        """Row of the CSV transfer file"""
        return {
            "token_type": "native",
            "token_address": "",
            "receiver": self.recipient,
            "amount": self.amount,
            "amount_lamports": self.amount_lamports,
            "solver_name": self.solver_name,
        }

    def __str__(self) -> str:
        return f"TransferSOL(receiver={self.recipient}, amount={self.amount})"


@dataclass(frozen=True)
class SolanaOverdraft:
    """Overdraft of a solver: the negative total of its rewards (after the service fee) and
    slippage in the accounting period (see `net_payout`).

    Only reported, as there is no overdrafts contract on Solana.
    """

    period: AccountingPeriod
    solver: str
    name: str
    lamports: int

    @property
    def amount(self) -> float:
        """Overdraft amount in SOL"""
        return self.lamports / 10**9

    def __str__(self) -> str:
        return (
            f"Overdraft(solver={self.solver} ({self.name}),"
            f"period={self.period},owed={self.amount} SOL)"
        )


@dataclass(frozen=True)
class SolverPayout:
    """Payout of one solver, before the minimum transfer amounts are applied"""

    solver: str
    name: str
    native_recipient: str
    native_lamports: int
    cow_atoms: int  # to the reward target and HODL safe
    new_overdraft_lamports: int  # overdraft of this period


@dataclass
class SolanaPeriodPayouts:
    """Transfers and overdrafts of an accounting period on Solana"""

    native_transfers: list[SolanaTransfer]  # on Solana
    cow_transfers: list[Transfer]  # on mainnet
    overdrafts: list[SolanaOverdraft]
    solver_payouts: list[SolverPayout]


def fetch_solana_data_per_solver(
    period: AccountingPeriod, config: SolanaAccountingConfig
) -> DataFrame:
    """Fetches per-solver data for the accounting period from the Solana analytics db."""
    data = fetch_analytics_db_table(
        db_url=config.analytics_db_url,
        network_db_name=config.network_db_name,
        schema=config.schema,
        table_name=config.table_name,
        accounting_period=period,
        environments=config.environments,
    )
    data["reward_target"] = data["reward_target"].apply(bytearray2hex)
    return data


def fetch_partner_fees(
    period: AccountingPeriod, config: SolanaAccountingConfig
) -> DataFrame:
    """Fetches protocol and partner fees per app for the accounting period."""
    return fetch_analytics_db_table(
        db_url=config.analytics_db_url,
        network_db_name=config.network_db_name,
        schema=config.schema,
        table_name=config.partner_fees_table,
        accounting_period=period,
        environments=config.environments,
    )


def fetch_dbt_solver_transfers(
    period: AccountingPeriod, config: SolanaAccountingConfig
) -> DataFrame:
    """Fetches the transfers per solver as computed by dbt, for cross checking."""
    return fetch_analytics_db_table(
        db_url=config.analytics_db_url,
        network_db_name=config.network_db_name,
        schema=config.schema,
        table_name=config.dbt_solver_transfers_table,
        accounting_period=period,
        environments=config.environments,
    )


def fetch_solana_hodl_safes(config: SolanaAccountingConfig) -> DataFrame:
    """HODL safes of solvers. They are on mainnet, like the COW rewards."""
    return fetch_hodl_safes(
        db_url=config.analytics_db_url,
        network_db_name=config.hodl_safes_db_name,
        schema=config.schema,
        table_name=config.hodl_safes_table,
    )


def _int(row: Series, column: str) -> int:
    """Integer value of a column of a row, 0 if missing (as `fillna(0)` on EVM)"""
    value = row.get(column)
    if value is None or pd.isna(value):
        return 0
    return int(value)


def _float(row: Series, column: str) -> float:
    """Float value of a column of a row, 0 if missing"""
    value = row.get(column)
    if value is None or pd.isna(value):
        return 0.0
    return float(value)


def _native_recipient(row: Series) -> str:
    solver = row["solver_base58"]
    reward_target = row.get("solana_reward_target_base58")
    if reward_target is None or pd.isna(reward_target) or reward_target == "":
        log.warning(
            f"Solver {solver} without solana_reward_target. "
            f"Using solver address instead."
        )
        return str(solver)
    return str(reward_target)


def solver_datum(
    row: Series, config: SolanaAccountingConfig, hodl_safes: DataFrame
) -> RewardAndPenaltyDatum:
    """The rewards, slippage and COW recipients of a Solana solver, in the EVM payout datum.

    Its EVM netting (`as_payouts`) is not used, see `net_payout`. The (EVM) reward target
    receives the COW. The recipient of native token transfers is not an EVM address,
    `SOLANA_NATIVE_RECIPIENT` is a placeholder for it. The
    solver address of the datum is only used in log messages; Solana solver addresses are
    not EVM addresses, so the reward target is used instead.
    """
    name = str(row.get("solver_name") or "")
    reward_target = row.get("reward_target")
    if reward_target is None or pd.isna(reward_target):
        raise ValueError(
            f"Solver {row['solver_base58']} ({name}) has no (EVM) reward target "
            "to receive COW rewards on mainnet."
        )
    enabled = row.get("service_fee_enabled")
    service_fee_enabled = enabled is not None and not pd.isna(enabled) and bool(enabled)
    hodl_safe = (
        find_hodl_safe(name, reward_target, hodl_safes) if service_fee_enabled else None
    )
    return RewardAndPenaltyDatum(
        solver=Address(reward_target),
        solver_name=name,
        reward_target=Address(reward_target),
        buffer_accounting_target=SOLANA_NATIVE_RECIPIENT,
        primary_reward_eth=_int(row, "sum_batch_reward_native"),
        consistency_reward_eth=_int(row, "consistency_reward_native"),
        # there are no network fees on Solana (they are 0 in the EVM data as well)
        slippage_eth=_int(row, "sum_slippage_native"),
        primary_reward_cow=_int(row, "sum_batch_reward_cow"),
        consistency_reward_cow=_int(row, "consistency_reward_cow"),
        quote_reward_cow=_int(row, "sum_quote_reward_cow"),
        service_fee=(
            Fraction(config.service_fee_factor) if service_fee_enabled else Fraction(0)
        ),
        reward_token_address=config.cow_token_address,
        hodl_safe_address=Address(hodl_safe) if hodl_safe is not None else None,
        hodl_share=config.hodl_share if hodl_safe is not None else Fraction(0),
    )


def exchange_rate_native_to_cow(data_per_solver: DataFrame) -> Fraction:
    """Number of COW atoms per lamport, as on EVM (atoms of COW per wei)"""
    rate = data_per_solver.iloc[0]["conversion_rate_cow_to_native"]
    if rate is None or pd.isna(rate) or rate <= 0:
        raise ValueError(f"Invalid conversion rate COW to SOL: {rate}")
    return Fraction(1 / rate)


def total_reward_cow(datum: RewardAndPenaltyDatum) -> int:
    """Performance, consistency and quote rewards in COW atoms, after the service fee.

    The service fee is taken from the sum of the rewards, and only if it is positive.
    """
    reward = (
        datum.primary_reward_cow + datum.consistency_reward_cow + datum.quote_reward_cow
    )
    return int(datum.reward_scaling() * reward) if reward > 0 else reward


def net_payout(datum: RewardAndPenaltyDatum, rate: Fraction) -> tuple[int, int, int]:
    """Payout in lamports, payout in COW atoms and overdraft in lamports of one solver.

    `rate` is the number of COW atoms per lamport. Rewards are paid in COW and slippage in
    SOL. If one of them is negative, it is converted and reduces the other one. If they are
    negative in total, nothing is paid and the total is the overdraft.
    """
    reward_cow = total_reward_cow(datum)
    slippage = datum.slippage_eth
    balance = reward_cow / rate + slippage  # in lamports, exact
    if balance < 0:
        return 0, 0, int(-balance)
    if reward_cow < 0:
        return int(balance), 0, 0
    if slippage < 0:
        return 0, int(reward_cow + slippage * rate), 0
    return slippage, reward_cow, 0


def merge_cow_transfers(transfers: list[Transfer], min_cow: int) -> list[Transfer]:
    """The COW transfers of one solver, one per recipient, as in the dbt models of Solana.

    The minimum transfer applies to the total of the solver: if it is below,
    nothing is paid, otherwise every part is paid, also a HODL share below the minimum. (On
    EVM, the minimum applies to each transfer separately.)
    """
    if sum(t.amount_wei for t in transfers) < min_cow:
        return []
    amounts: dict[Address, int] = {}
    for transfer in transfers:
        amounts[transfer.recipient] = (
            amounts.get(transfer.recipient, 0) + transfer.amount_wei
        )
    token = transfers[0].token
    return [
        Transfer(token=token, recipient=recipient, amount_wei=amount)
        for recipient, amount in amounts.items()
    ]


def compute_solver_payouts(  # pylint: disable=too-many-locals
    data_per_solver: DataFrame,
    period: AccountingPeriod,
    config: SolanaAccountingConfig,
    hodl_safes: DataFrame,
) -> SolanaPeriodPayouts:
    """Transfers and overdrafts of all solvers, see `net_payout`.

    SOL transfers below the minimum are dropped; COW transfers are merged per recipient and
    dropped if their total is below the minimum (see `merge_cow_transfers`). Overdrafts are
    only reported.
    """
    rate = exchange_rate_native_to_cow(data_per_solver)
    native_transfers: list[SolanaTransfer] = []
    cow_transfers: list[Transfer] = []
    overdrafts: list[SolanaOverdraft] = []
    solver_payouts: list[SolverPayout] = []

    for _, row in data_per_solver.sort_values(by="solver_base58").iterrows():
        solver = row["solver_base58"]
        assert isinstance(solver, str) and is_base58_address(
            solver
        ), f"Invalid solver_base58 {solver!r} for solver {row.get('solver_name')}"
        datum = solver_datum(row, config, hodl_safes)
        native_lamports, cow_atoms, new_overdraft = net_payout(datum, rate)

        native_recipient = _native_recipient(row)
        solver_cow = datum.cow_transfers(cow_atoms) if cow_atoms > 0 else []

        if native_lamports >= config.min_native_token_transfer:
            native_transfers.append(
                SolanaTransfer(native_recipient, native_lamports, datum.solver_name)
            )
        elif native_lamports > 0:
            log.info(
                f"Skipping transfer of {native_lamports} lamports to {native_recipient} "
                f"({datum.solver_name}): below minimum"
            )
        solver_cow = merge_cow_transfers(solver_cow, config.min_cow_transfer)
        cow_transfers += solver_cow

        if new_overdraft > 0:
            overdrafts.append(
                SolanaOverdraft(period, solver, datum.solver_name, new_overdraft)
            )

        solver_payouts.append(
            SolverPayout(
                solver=solver,
                name=datum.solver_name,
                native_recipient=native_recipient,
                native_lamports=(
                    native_lamports
                    if native_lamports >= config.min_native_token_transfer
                    else 0
                ),
                cow_atoms=sum(t.amount_wei for t in solver_cow),
                new_overdraft_lamports=new_overdraft,
            )
        )

    return SolanaPeriodPayouts(
        native_transfers, cow_transfers, overdrafts, solver_payouts
    )


def compute_fee_transfers(
    data_per_solver: DataFrame,
    partner_fees: DataFrame,
    config: SolanaAccountingConfig,
) -> list[SolanaTransfer]:
    """Protocol and partner fee transfers in SOL, as in `prepare_payouts` on EVM.

    The protocol fees of all solvers net of the partner fees, and the partner fee cut go to
    the protocol fee recipient; the partner fees net of the cut go to the partners.
    """
    partners = partner_fees[partner_fees["partner_fee_recipient_base58"].notnull()]
    if partners["partner_fee_cut"].isna().any():
        raise ValueError("Partner fee without partner_fee_cut in the partner fee data")

    total_protocol_fee = int(
        pd.to_numeric(data_per_solver["sum_protocol_fee_native"]).fillna(0).sum()
    )
    total_partner_fee = int(pd.to_numeric(partners["sum_partner_fee_native"]).sum())
    partner_transfers = [
        (
            str(row["partner_fee_recipient_base58"]),
            int(
                float(row["sum_partner_fee_native"])
                * (1 - float(row["partner_fee_cut"]))
            ),
            str(row.get("app_code") or ""),
        )
        for _, row in partners.iterrows()
    ]
    total_partner_fee_tax = total_partner_fee - sum(
        fee for _, fee, _ in partner_transfers
    )
    net_protocol_fee = total_protocol_fee - total_partner_fee

    transfers = []
    if net_protocol_fee > 0:
        transfers.append(
            SolanaTransfer(
                config.protocol_fee_recipient, net_protocol_fee, "protocol fee"
            )
        )
    if total_partner_fee_tax > 0:
        transfers.append(
            SolanaTransfer(
                config.protocol_fee_recipient, total_partner_fee_tax, "partner fee cut"
            )
        )
    for recipient, fee, app_code in partner_transfers:
        assert fee >= 0, f"Can't construct negative transfer of {fee}"
        if fee > 0:
            transfers.append(
                SolanaTransfer(recipient, fee, f"partner fee ({app_code})")
            )
    return [
        t for t in transfers if t.amount_lamports >= config.min_native_token_transfer
    ]


# Amounts are rounded to integers here (as on EVM) but are floating point numbers in dbt: an
# overdraft combines four of them, so it can differ by a few lamports.
LAMPORTS_TOLERANCE = 10


def _close(a: float, b: float, unit: float) -> bool:
    """Equal up to the precision of dbt's floating point numbers"""
    return abs(a - b) <= max(unit, 1e-9 * max(abs(a), abs(b)))


def cross_check_with_dbt(
    solver_payouts: list[SolverPayout], dbt_transfers: DataFrame
) -> list[str]:
    """Differences between the payouts computed here and those computed by dbt.

    Overdrafts and minimum transfers are applied as in dbt, so no differences are expected.
    """
    dbt = {str(row["solver_base58"]): row for _, row in dbt_transfers.iterrows()}
    differences = []
    for payout in solver_payouts:
        row = dbt.pop(payout.solver, None)
        label = f"{payout.solver} ({payout.name})"
        if row is None:
            differences.append(f"{label}: missing in dbt transfers")
            continue
        dbt_native = _float(row, "total_native_transfer")
        dbt_cow = _float(row, "total_cow_transfer")
        dbt_overdraft = (
            -_float(row, "overdraft_amount") if _float(row, "overdraft") else 0
        )
        if not _close(payout.native_lamports, dbt_native, LAMPORTS_TOLERANCE):
            differences.append(
                f"{label}: SOL {payout.native_lamports} lamports, dbt {dbt_native:.0f}"
            )
        if not _close(payout.cow_atoms, dbt_cow, 10**9):
            differences.append(
                f"{label}: COW {payout.cow_atoms / 10**18:.6f}, "
                f"dbt {dbt_cow / 10**18:.6f}"
            )
        if not _close(payout.new_overdraft_lamports, dbt_overdraft, LAMPORTS_TOLERANCE):
            differences.append(
                f"{label}: overdraft {payout.new_overdraft_lamports} lamports, "
                f"dbt {dbt_overdraft:.0f}"
            )
        dbt_recipient = row.get("native_transfer_recipient_base58")
        if payout.native_lamports > 0 and dbt_recipient != payout.native_recipient:
            differences.append(
                f"{label}: SOL recipient {payout.native_recipient}, dbt {dbt_recipient}"
            )
    differences += [f"{solver}: missing in the solver data" for solver in dbt]
    return differences


def summarize_solana_payouts(
    data_per_solver: DataFrame,
    partner_fees: DataFrame,
    payouts: SolanaPeriodPayouts,
    fee_transfers: list[SolanaTransfer],
    config: SolanaAccountingConfig,
) -> None:
    """Writes the payment breakdown and overdrafts to `log_saver`, as on EVM."""

    def total(column: str, frame: DataFrame = data_per_solver) -> float:
        if column not in frame.columns:
            return 0.0
        return float(pd.to_numeric(frame[column]).fillna(0).sum())

    # as in `total_reward_cow`: on the sum of the rewards of a solver, if it is positive
    rewards_cow = sum(
        pd.to_numeric(data_per_solver[column]).fillna(0)
        for column in [
            "sum_batch_reward_cow",
            "consistency_reward_cow",
            "sum_quote_reward_cow",
        ]
    )
    service_fee = float(config.service_fee_factor) * float(
        (
            rewards_cow.clip(lower=0)
            * data_per_solver["service_fee_enabled"].fillna(False).astype(bool)
        ).sum()
    )
    total_sol = sum(t.amount_lamports for t in payouts.native_transfers + fee_transfers)
    total_cow = sum(t.amount_wei for t in payouts.cow_transfers)
    rate = exchange_rate_native_to_cow(data_per_solver)

    log_saver.print(
        "Payment breakdown (Solana):\n"
        f"Performance Reward (before fee): {total('sum_batch_reward_cow') / 10**18:.4f} COW\n"
        f"Consistency Reward (before fee): {total('consistency_reward_cow') / 10**18:.4f} COW\n"
        f"Quote Reward (before fee): {total('sum_quote_reward_cow') / 10**18:.4f} COW\n"
        f"CoW DAO Service Fees: {service_fee / 10**18:.4f} COW\n"
        f"Protocol Fees (incl. partner fees): {total('sum_protocol_fee_native') / 10**9:.6f} SOL\n"
        f"Partner Fees: {total('sum_partner_fee_native', partner_fees) / 10**9:.6f} SOL\n"
        f"Slippage: {total('sum_slippage_native') / 10**9:.6f} SOL\n\n"
        f"Total SOL funds needed (Solana): {total_sol / 10**9:.6f} SOL "
        f"({len(payouts.native_transfers) + len(fee_transfers)} transfers)\n"
        f"Total COW funds needed (mainnet): {total_cow / 10**18:.4f} COW "
        f"({len(payouts.cow_transfers)} transfers)\n"
        f"Exchange rate SOL to COW: {float(rate) * 10**9 / 10**18:.4f} COW/SOL\n"
        f"Minimum SOL transfer: {config.min_native_token_transfer / 10**9} SOL\n"
        f"Minimum COW transfer: {config.min_cow_transfer / 10**18} COW\n",
        category=Category.TOTALS,
    )

    if payouts.overdrafts:
        for overdraft in payouts.overdrafts:
            log_saver.print(str(overdraft), Category.OVERDRAFT)
        log_saver.print(
            "There is no overdrafts contract on Solana: the overdrafts above are not "
            "carried over to later accounting periods.",
            Category.OVERDRAFT,
        )
    else:
        log_saver.print("No overdrafts.", Category.OVERDRAFT)


@dataclass
class SolanaPayouts:
    """All transfers of an accounting period: SOL on Solana, COW on mainnet"""

    native_transfers: list[SolanaTransfer]  # solvers, protocol and partner fees
    cow_transfers: list[Transfer]
    overdrafts: list[SolanaOverdraft]


def construct_solana_payouts(
    period: AccountingPeriod, config: SolanaAccountingConfig
) -> SolanaPayouts:
    """Fetch data, compute transfers and overdrafts, cross check and summarize them."""
    data_per_solver = fetch_solana_data_per_solver(period, config)
    assert len(data_per_solver) > 0, f"No Solana solver data found for {period}"
    partner_fees = fetch_partner_fees(period, config)
    hodl_safes = fetch_solana_hodl_safes(config)

    payouts = compute_solver_payouts(data_per_solver, period, config, hodl_safes)
    fee_transfers = compute_fee_transfers(data_per_solver, partner_fees, config)
    summarize_solana_payouts(
        data_per_solver, partner_fees, payouts, fee_transfers, config
    )

    differences = cross_check_with_dbt(
        payouts.solver_payouts, fetch_dbt_solver_transfers(period, config)
    )
    for difference in differences:
        log_saver.print(f"WARNING: differs from dbt: {difference}", Category.GENERAL)
    if not differences:
        log_saver.print(
            f"Cross check: the transfers of all {len(payouts.solver_payouts)} solvers "
            "match the transfers computed by dbt.",
            Category.GENERAL,
        )

    return SolanaPayouts(
        native_transfers=payouts.native_transfers + fee_transfers,
        cow_transfers=payouts.cow_transfers,
        overdrafts=payouts.overdrafts,
    )
