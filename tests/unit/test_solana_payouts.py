import unittest

import pandas as pd
from dune_client.types import Address
from solders.pubkey import Pubkey

from src.config import SolanaAccountingConfig
from src.fetch.solana_payouts import (
    SolanaTransfer,
    compute_fee_transfers,
    compute_solver_payouts,
    cross_check_with_dbt,
)
from src.models.accounting_period import AccountingPeriod

# 2**30 COW atoms per lamport: exact in floating point, so expected amounts are exact
RATE_COW_TO_NATIVE = 2.0**-30
COW_PER_LAMPORT = 2**30
COW = 10**18


def solver_row(name: str, *, service_fee: bool = False, **values) -> dict:
    """A row of the Solana per-solver data; rewards default to 0"""
    row = {
        "solver_base58": str(Pubkey.new_unique()),
        "solver_name": name,
        "reward_target": "0x" + bytes(Pubkey.new_unique())[:20].hex(),
        "solana_reward_target_base58": str(Pubkey.new_unique()),
        "sum_batch_reward_native": 0,
        "sum_batch_reward_cow": 0,
        "consistency_reward_native": 0,
        "consistency_reward_cow": 0,
        "sum_quote_reward_cow": float("nan"),  # missing values are 0, as on EVM
        "sum_protocol_fee_native": 0,
        "sum_slippage_native": 0,
        "service_fee_enabled": service_fee,
        "conversion_rate_cow_to_native": RATE_COW_TO_NATIVE,
    }
    row.update(values)
    return row


class TestSolanaPayouts(unittest.TestCase):
    def setUp(self) -> None:
        self.config = SolanaAccountingConfig.from_env()
        self.period = AccountingPeriod("2026-12-15")
        self.hodl_safe = "0x" + "11" * 20
        self.hodl_safes = pd.DataFrame(
            {
                "solver_name_lowercase": ["grafiks"],
                "hodl_safe_address": [self.hodl_safe],
                "reward_target": ["0x" + "22" * 20],
            }
        )

    def compute(self, *rows: dict):
        return compute_solver_payouts(
            pd.DataFrame(list(rows)), self.period, self.config, self.hodl_safes
        )

    def test_slippage_in_sol_rewards_in_cow(self):
        row = solver_row(
            "prod-Fractal",
            sum_slippage_native=10**7,
            sum_batch_reward_native=3 * COW // COW_PER_LAMPORT,
            sum_batch_reward_cow=3 * COW,
            consistency_reward_native=COW // COW_PER_LAMPORT,
            consistency_reward_cow=COW,
            sum_quote_reward_cow=2 * COW,  # above the minimum COW transfer
        )
        payouts = self.compute(row)
        self.assertEqual(
            payouts.native_transfers,
            [SolanaTransfer(row["solana_reward_target_base58"], 10**7, "prod-Fractal")],
        )
        # quote reward and the other rewards in one transfer, as in dbt
        self.assertEqual(
            [(str(t.recipient), t.amount_wei) for t in payouts.cow_transfers],
            [(str(Address(row["reward_target"])), 6 * COW)],
        )
        self.assertEqual(payouts.overdrafts, [])

    def test_service_fee_and_hodl_split(self):
        row = solver_row(
            "prod-Grafiks",
            service_fee=True,
            sum_slippage_native=10**6,
            sum_batch_reward_native=10 * COW // COW_PER_LAMPORT,
            sum_batch_reward_cow=10 * COW,
        )
        payouts = self.compute(row)
        after_fee = int(10 * COW * (1 - self.config.service_fee_factor))
        hodl = int(after_fee * self.config.hodl_share)
        cow = {(str(t.recipient), t.amount_wei) for t in payouts.cow_transfers}
        self.assertEqual(
            cow,
            {
                (str(Address(row["reward_target"])), after_fee - hodl),
                (str(Address(self.hodl_safe)), hodl),
            },
        )

    def test_minimum_cow_transfer_applies_to_total(self):
        # as in dbt: a quote reward and a HODL share below 1 COW are paid, as the total
        # of the solver is above the minimum
        row = solver_row(
            "prod-Grafiks",
            service_fee=True,
            sum_slippage_native=10**6,
            sum_batch_reward_native=2 * COW // COW_PER_LAMPORT,
            sum_batch_reward_cow=2 * COW,
            sum_quote_reward_cow=COW // 10,
        )
        payouts = self.compute(row)
        scaling = 1 - self.config.service_fee_factor
        rewards, quote = int(2 * COW * scaling), int(COW // 10 * scaling)
        hodl = int(rewards * self.config.hodl_share) + int(
            quote * self.config.hodl_share
        )
        self.assertLess(hodl, COW)  # HODL share below the minimum, but paid
        self.assertEqual(
            {(str(t.recipient), t.amount_wei) for t in payouts.cow_transfers},
            {
                (str(Address(row["reward_target"])), rewards + quote - hodl),
                (str(Address(self.hodl_safe)), hodl),
            },
        )

    def test_service_fee_without_hodl_safe_fails(self):
        row = solver_row("prod-Unknown", service_fee=True, sum_slippage_native=10**6)
        with self.assertRaises(ValueError):
            self.compute(row)

    def test_overdraft_quote_rewards_count_against_it(self):
        # as in dbt: the quote rewards are not paid, their SOL value reduces the overdraft
        quote = COW // 2
        row = solver_row(
            "prod-Jupiter",
            sum_slippage_native=-(10**9),
            sum_batch_reward_native=10**6,
            sum_batch_reward_cow=10**6 * COW_PER_LAMPORT,
            sum_quote_reward_cow=quote,
        )
        payouts = self.compute(row)
        self.assertEqual(payouts.native_transfers, [])
        self.assertEqual(payouts.cow_transfers, [])
        self.assertEqual(
            [o.lamports for o in payouts.overdrafts],
            [((10**9 - 10**6) * COW_PER_LAMPORT - quote) // COW_PER_LAMPORT],
        )

    def test_overdraft_covered_by_quote_rewards(self):
        # quote rewards worth more than the negative total: the rest is paid in COW
        quote = 5 * COW
        row = solver_row(
            "prod-Jupiter",
            sum_slippage_native=-(10**9),
            sum_batch_reward_native=10**6,
            sum_batch_reward_cow=10**6 * COW_PER_LAMPORT,
            sum_quote_reward_cow=quote,
        )
        payouts = self.compute(row)
        self.assertEqual(payouts.native_transfers, [])
        self.assertEqual(
            [t.amount_wei for t in payouts.cow_transfers],
            [quote - (10**9 - 10**6) * COW_PER_LAMPORT],
        )
        self.assertEqual(payouts.overdrafts, [])

    def test_negative_slippage_reduces_cow_after_fee(self):
        # the service fee is taken from the full rewards, not from the net amount
        row = solver_row(
            "prod-Grafiks",
            service_fee=True,
            sum_slippage_native=-(10**9),
            sum_batch_reward_cow=8 * COW,
            sum_quote_reward_cow=2 * COW,
        )
        payouts = self.compute(row)
        after_fee = int(10 * COW * (1 - self.config.service_fee_factor))
        self.assertEqual(payouts.native_transfers, [])
        self.assertEqual(
            sum(t.amount_wei for t in payouts.cow_transfers),
            after_fee - 10**9 * COW_PER_LAMPORT,
        )
        self.assertEqual(payouts.overdrafts, [])

    def test_negative_rewards_reduce_slippage(self):
        # quote rewards are netted with the other rewards, they are not paid in COW. There
        # is no service fee, as the sum of the rewards is negative.
        row = solver_row(
            "prod-Grafiks",
            service_fee=True,
            sum_slippage_native=10**9,
            sum_batch_reward_cow=-(10**8) * COW_PER_LAMPORT,
            sum_quote_reward_cow=4 * 10**7 * COW_PER_LAMPORT,
        )
        payouts = self.compute(row)
        self.assertEqual(
            [t.amount_lamports for t in payouts.native_transfers],
            [10**9 - 10**8 + 4 * 10**7],
        )
        self.assertEqual(payouts.cow_transfers, [])
        self.assertEqual(payouts.overdrafts, [])

    def test_quote_rewards_outweigh_negative_rewards(self):
        # the rewards are positive in total: slippage is paid in SOL, and the service fee
        # is taken from the total
        row = solver_row(
            "prod-Grafiks",
            service_fee=True,
            sum_slippage_native=10**9,
            sum_batch_reward_cow=-2 * COW,
            sum_quote_reward_cow=12 * COW,
        )
        payouts = self.compute(row)
        self.assertEqual([t.amount_lamports for t in payouts.native_transfers], [10**9])
        self.assertEqual(
            sum(t.amount_wei for t in payouts.cow_transfers),
            int(10 * COW * (1 - self.config.service_fee_factor)),
        )

    def test_negative_rewards_exceed_slippage(self):
        row = solver_row(
            "prod-Jupiter",
            sum_slippage_native=10**7,
            sum_batch_reward_cow=-(10**8) * COW_PER_LAMPORT,
        )
        payouts = self.compute(row)
        self.assertEqual(payouts.native_transfers, [])
        self.assertEqual(payouts.cow_transfers, [])
        self.assertEqual([o.lamports for o in payouts.overdrafts], [9 * 10**7])

    def test_overdraft_without_quote_rewards(self):
        row = solver_row("prod-Jupiter", sum_slippage_native=-(10**9))
        payouts = self.compute(row)
        self.assertEqual(payouts.native_transfers, [])
        self.assertEqual(payouts.cow_transfers, [])
        self.assertEqual([o.lamports for o in payouts.overdrafts], [10**9])

    def test_transfers_below_minimum_are_dropped(self):
        row = solver_row(
            "prod-Asao",
            sum_slippage_native=self.config.min_native_token_transfer - 1,
            sum_quote_reward_cow=COW // 2,
        )
        payouts = self.compute(row)
        self.assertEqual(payouts.native_transfers, [])
        self.assertEqual(payouts.cow_transfers, [])

    def test_fee_transfers(self):
        data = pd.DataFrame(
            [
                solver_row("a", sum_protocol_fee_native=6 * 10**7),
                solver_row("b", sum_protocol_fee_native=4 * 10**7),
            ]
        )
        partner = str(Pubkey.new_unique())
        partner_fees = pd.DataFrame(
            {
                "partner_fee_recipient_base58": [partner, None],
                "app_code": ["Partner", "CoW Swap"],
                "sum_partner_fee_native": [2 * 10**7, 0],
                "partner_fee_cut": [0.5, None],
            }
        )
        recipient = self.config.protocol_fee_recipient
        self.assertEqual(
            compute_fee_transfers(data, partner_fees, self.config),
            [
                SolanaTransfer(recipient, 8 * 10**7, "protocol fee"),
                SolanaTransfer(recipient, 10**7, "partner fee cut"),
                SolanaTransfer(partner, 10**7, "partner fee (Partner)"),
            ],
        )

    def test_cross_check_with_dbt(self):
        row = solver_row(
            "prod-Fractal",
            sum_slippage_native=10**7,
            sum_batch_reward_native=3 * COW // COW_PER_LAMPORT,
            sum_batch_reward_cow=3 * COW,
        )
        payouts = self.compute(row)
        dbt = pd.DataFrame(
            [
                {
                    "solver_base58": row["solver_base58"],
                    "total_native_transfer": 1.0e7,
                    "total_cow_transfer": 3.0e18,
                    "overdraft": False,
                    "overdraft_amount": 0.0,
                    "native_transfer_recipient_base58": row[
                        "solana_reward_target_base58"
                    ],
                }
            ]
        )
        self.assertEqual(cross_check_with_dbt(payouts.solver_payouts, dbt), [])

        dbt.loc[0, "total_cow_transfer"] = 2.0e18
        differences = cross_check_with_dbt(payouts.solver_payouts, dbt)
        self.assertEqual(len(differences), 1)
        self.assertIn("COW", differences[0])


if __name__ == "__main__":
    unittest.main()
