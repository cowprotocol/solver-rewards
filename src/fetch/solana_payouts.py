"""Logic for Solana solver payouts.

On Solana there are currently no COW rewards, no protocol/partner fees and no service fee.
Solvers are only reimbursed for their slippage (in lamports). Solvers with negative slippage
are recorded as overdrafts; since there is no overdraft contract on Solana, these are only
reported (e.g. on Slack) and not settled on-chain.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
from pandas import DataFrame, Series

from src.config import SolanaAccountingConfig
from src.logger import log_saver, set_log
from src.models.accounting_period import AccountingPeriod
from src.pg_client import fetch_analytics_db_table
from src.utils.print_store import Category

log = set_log(__name__)

BASE58_ALPHABET = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")

# Columns which have to be zero (or missing) as long as only slippage is paid on Solana.
# If any of them is non-zero, the payout logic needs to be extended.
UNSUPPORTED_REWARD_COLUMNS = [
    "total_native_reward",
    "total_cow_reward",
    "total_cow_reward_including_fee",
    "sum_quote_reward_cow",
    "sum_batch_reward_native",
    "sum_batch_reward_cow",
    "consistency_reward_native",
    "consistency_reward_cow",
    "sum_protocol_fee_native",
]


def is_base58_address(address: str) -> bool:
    """Light-weight sanity check for a base58 encoded Solana public key."""
    return 32 <= len(address) <= 44 and set(address) <= BASE58_ALPHABET


@dataclass(frozen=True)
class SolanaTransfer:
    """Native SOL transfer"""

    recipient: str
    amount_lamports: int
    solver_name: str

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
    """Negative slippage of a solver. Only recorded, not settled on-chain."""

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


@dataclass
class SolanaPeriodPayouts:
    """Transfers and overdrafts of an accounting period on Solana"""

    transfers: list[SolanaTransfer]
    overdrafts: list[SolanaOverdraft]


def fetch_solana_data_per_solver(
    period: AccountingPeriod, config: SolanaAccountingConfig
) -> DataFrame:
    """Fetches per-solver data for the accounting period from the Solana analytics db."""
    return fetch_analytics_db_table(
        db_url=config.analytics_db_url,
        network_db_name=config.network_db_name,
        schema=config.schema,
        table_name=config.table_name,
        accounting_period=period,
        environments=config.environments,
    )


def check_no_unsupported_rewards(data_per_solver: DataFrame) -> None:
    """Fail if the data contains rewards or fees which are not paid out by this script.

    Only slippage is paid out on Solana. If the database starts reporting rewards or fees
    before this script supports them, we stop instead of silently not paying them.
    """
    non_zero: dict[str, float] = {}
    for column in UNSUPPORTED_REWARD_COLUMNS:
        if column not in data_per_solver.columns:
            continue
        values = pd.to_numeric(data_per_solver[column], errors="coerce").fillna(0)
        if (values != 0).any():
            non_zero[column] = values.sum()
    if non_zero:
        raise ValueError(
            "Unsupported rewards/fees found in Solana data (only slippage is paid out): "
            + ", ".join(f"{col} (sum {total})" for col, total in non_zero.items())
        )


def _recipient(row: Series) -> str:
    solver = row["solver_base58"]
    reward_target = row.get("solana_reward_target_base58")
    if reward_target is None or pd.isna(reward_target) or reward_target == "":
        log.warning(
            f"Solver {solver} without solana_reward_target. "
            f"Using solver address instead."
        )
        return str(solver)
    return str(reward_target)


def compute_solana_payouts(
    data_per_solver: DataFrame,
    period: AccountingPeriod,
    config: SolanaAccountingConfig,
) -> SolanaPeriodPayouts:
    """Turns per-solver slippage (in lamports) into transfers and overdrafts.

    - positive slippage >= min transfer: SOL transfer to the solana reward target
      (falls back to the solver address)
    - positive slippage < min transfer: skipped
    - negative slippage: recorded as overdraft
    """
    transfers: list[SolanaTransfer] = []
    overdrafts: list[SolanaOverdraft] = []

    for _, row in data_per_solver.sort_values(by="solver_base58").iterrows():
        solver = row["solver_base58"]
        assert isinstance(solver, str) and is_base58_address(
            solver
        ), f"Invalid solver_base58 {solver!r} for solver {row.get('solver_name')}"
        name = str(row.get("solver_name") or "")

        raw_slippage = row["sum_slippage_native"]
        slippage = 0 if pd.isna(raw_slippage) else int(round(float(raw_slippage)))

        if slippage < 0:
            overdraft = SolanaOverdraft(
                period=period, solver=solver, name=name, lamports=-slippage
            )
            overdrafts.append(overdraft)
        elif slippage >= config.min_native_token_transfer:
            transfers.append(
                SolanaTransfer(
                    recipient=_recipient(row),
                    amount_lamports=slippage,
                    solver_name=name,
                )
            )
        elif slippage > 0:
            log.info(
                f"Skipping transfer of {slippage} lamports to {solver} ({name}): "
                f"below minimum of {config.min_native_token_transfer}"
            )

        # cross check with overdraft flag computed in the database
        db_overdraft = row.get("overdraft")
        if db_overdraft is not None and not pd.isna(db_overdraft):
            if bool(db_overdraft) != (slippage < 0):
                log_saver.print(
                    f"WARNING: overdraft mismatch for solver {solver} ({name}): "
                    f"db says {bool(db_overdraft)}, slippage is {slippage} lamports.",
                    Category.GENERAL,
                )

    return SolanaPeriodPayouts(transfers=transfers, overdrafts=overdrafts)


def summarize_solana_payouts(
    data_per_solver: DataFrame,
    payouts: SolanaPeriodPayouts,
    config: SolanaAccountingConfig,
) -> None:
    """Writes the payment breakdown and overdrafts to `log_saver`."""
    decimals = config.native_token_decimals
    slippage = pd.to_numeric(data_per_solver["sum_slippage_native"]).fillna(0)
    total_transfers = sum(t.amount_lamports for t in payouts.transfers)
    total_overdrafts = sum(o.lamports for o in payouts.overdrafts)

    log_saver.print(
        "Payment breakdown (Solana, slippage only):\n"
        f"Number of solvers: {len(data_per_solver)}\n"
        f"Positive slippage: {slippage[slippage > 0].sum() / 10**decimals:.6f} SOL\n"
        f"Negative slippage: {slippage[slippage < 0].sum() / 10**decimals:.6f} SOL\n"
        f"Total SOL funds needed: {total_transfers / 10**decimals:.6f} SOL "
        f"({len(payouts.transfers)} transfers)\n"
        f"Total overdrafts: {total_overdrafts / 10**decimals:.6f} SOL "
        f"({len(payouts.overdrafts)} solvers)\n"
        f"Minimum SOL transfer: {config.min_native_token_transfer / 10**decimals} SOL\n",
        category=Category.TOTALS,
    )

    if payouts.overdrafts:
        for overdraft in payouts.overdrafts:
            log_saver.print(str(overdraft), Category.OVERDRAFT)
    else:
        log_saver.print("No overdrafts.", Category.OVERDRAFT)


def construct_solana_payouts(
    period: AccountingPeriod, config: SolanaAccountingConfig
) -> SolanaPeriodPayouts:
    """Fetch data, compute transfers and overdrafts and summarize them."""
    data_per_solver = fetch_solana_data_per_solver(period, config)
    assert len(data_per_solver) > 0, f"No Solana solver data found for {period}"

    check_no_unsupported_rewards(data_per_solver)
    payouts = compute_solana_payouts(data_per_solver, period, config)
    summarize_solana_payouts(data_per_solver, payouts, config)
    return payouts
