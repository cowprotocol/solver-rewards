"""Tests for src/verification/compare_output_files.py."""

import os
import textwrap
import unittest

from src.verification.compare_output_files import (
    DEFAULT_COW_THRESHOLD,
    DEFAULT_NATIVE_THRESHOLD,
    MIN_COW_TRANSFER,
    DuneReward,
    PartnerFee,
    Transfer,
    load_fee_summary,
    load_partner_fees,
    load_safe_transfers,
    compare_safe_exports,
    parse_amount,
)

_COW = "0xdef1ca1fb7fbcdc777520aa7f396b4e015f497ab"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

EXAMPLES_DIR = os.path.join(
    os.path.dirname(__file__), "..", "e2e", "2026-06-16-arbitrum"
)

_ARB_NATIVE_CSV = os.path.join(
    EXAMPLES_DIR,
    "transfers-arbitrum-2026-06-16 - transactions_export_42161_"
    "0x66331f0b9cb30d38779c786Bda5a3d57d12fbA50_1781886076501.csv.csv",
)
_MAINNET_COW_CSV = os.path.join(
    EXAMPLES_DIR,
    "transfers-mainnet-for-arbitrum-2026-06-16 - transactions_export_1_"
    "0xA03be496e67Ec29bC62F01a428683D7F9c204930_1781885784513.csv.csv",
)
_DUNE_CSV = os.path.join(EXAMPLES_DIR, "Period_Solver_Rewards.csv")


def _reward(
    name: str,
    solver: str,
    target: str,
    quote: float = 0.0,
    native: float = 0.0,
    cow: float = 0.0,
    overdraft: float = 0.0,
) -> DuneReward:
    return DuneReward(
        name=name,
        solver_address=solver.lower(),
        reward_target=target.lower(),
        quote_reward=quote,
        native_token_transfer=native,
        cow_transfer=cow,
        overdraft=overdraft,
    )


class _OverdraftEntry:
    """Minimal stand-in for decode_calldata.OverdraftEntry (duck-typed by compare_safe_exports)."""

    def __init__(self, account: str, amount: float):
        self.account = account.lower()
        self.amount = amount


def _cow_t(receiver: str, amount: float) -> Transfer:
    return Transfer(
        token_type="erc20",
        token_address=_COW,
        receiver=receiver.lower(),
        amount=amount,
    )


def _native_t(receiver: str, amount: float) -> Transfer:
    return Transfer(
        token_type="native",
        token_address="",
        receiver=receiver.lower(),
        amount=amount,
    )


# ---------------------------------------------------------------------------
# load_safe_transfers
# ---------------------------------------------------------------------------


class TestLoadSafeTransfers(unittest.TestCase):
    def _write_csv(self, content: str) -> str:
        import tempfile

        path = tempfile.mktemp(suffix=".csv")
        with open(path, "w") as f:
            f.write(textwrap.dedent(content))
        return path

    def test_filters_incoming_rows(self):
        """Rows where From Address != Safe Address must be skipped."""
        path = self._write_csv(
            """\
            Nonce,Safe Address,From Address,To Address,Transaction Hash,Contract Address,Amount,Asset Type,Asset Symbol,Created at,Executed at,Proposer Address,Executor Address,Note,Amount Gas,Gas token
            1,0xSafe,0xWETH,0xSafe,,, 5.0,native,ETH,,,,,,0,
            1,0xSafe,0xSafe,0xReceiver,,,5.0,native,ETH,,,,,,0,
            """
        )
        transfers = load_safe_transfers(path, _COW)
        self.assertEqual(len(transfers), 1)
        self.assertEqual(transfers[0].receiver, "0xreceiver")

    def test_filters_zero_address(self):
        """Rows with To Address == 0x000…000 (WETH burn) must be skipped."""
        zero = "0x" + "0" * 40
        path = self._write_csv(
            f"""\
            Nonce,Safe Address,From Address,To Address,Transaction Hash,Contract Address,Amount,Asset Type,Asset Symbol,Created at,Executed at,Proposer Address,Executor Address,Note,Amount Gas,Gas token
            1,0xSafe,0xSafe,{zero},,,6.0,erc20,WETH,,,,,,0,
            1,0xSafe,0xSafe,0xReceiver,,,3.0,native,ETH,,,,,,0,
            """
        )
        transfers = load_safe_transfers(path, _COW)
        self.assertEqual(len(transfers), 1)
        self.assertEqual(transfers[0].token_type, "native")

    def test_erc20_assigned_cow_token(self):
        """ERC-20 rows get the passed cow_token_address as their token address."""
        path = self._write_csv(
            """\
            Nonce,Safe Address,From Address,To Address,Transaction Hash,Contract Address,Amount,Asset Type,Asset Symbol,Created at,Executed at,Proposer Address,Executor Address,Note,Amount Gas,Gas token
            1,0xSafe,0xSafe,0xSolver,,,100.0,erc20,COW,,,,,,0,
            """
        )
        transfers = load_safe_transfers(path, _COW)
        self.assertEqual(len(transfers), 1)
        self.assertEqual(transfers[0].token_type, "erc20")
        self.assertEqual(transfers[0].token_address, _COW)
        self.assertAlmostEqual(transfers[0].amount, 100.0)

    def test_skips_empty_rows(self):
        """Rows with empty To Address or Amount must be skipped."""
        path = self._write_csv(
            """\
            Nonce,Safe Address,From Address,To Address,Transaction Hash,Contract Address,Amount,Asset Type,Asset Symbol,Created at,Executed at,Proposer Address,Executor Address,Note,Amount Gas,Gas token
            ,,,,,,,,,,,,,,,
            1,0xSafe,0xSafe,0xSolver,,,50.0,erc20,COW,,,,,,0,
            """
        )
        transfers = load_safe_transfers(path, _COW)
        self.assertEqual(len(transfers), 1)

    def test_real_arbitrum_safe_csv(self):
        """Parses the 2026-06-16 Arbitrum native Safe export.

        Expected: 9 outgoing native transfers (WETH burn to zero address and
        the incoming WETH-unwrap row are both excluded).
        """
        if not os.path.exists(_ARB_NATIVE_CSV):
            self.skipTest("Arbitrum Safe CSV not present")
        transfers = load_safe_transfers(_ARB_NATIVE_CSV, _COW)
        native = [t for t in transfers if t.token_type == "native"]
        erc20 = [t for t in transfers if t.token_type == "erc20"]
        self.assertEqual(len(native), 9)
        self.assertEqual(len(erc20), 0)

    def test_real_mainnet_cow_safe_csv(self):
        """Parses the 2026-06-16 mainnet COW Safe export.

        Expected: 31 outgoing ERC-20 COW transfers (empty trailing rows are
        excluded).
        """
        if not os.path.exists(_MAINNET_COW_CSV):
            self.skipTest("Mainnet COW Safe CSV not present")
        transfers = load_safe_transfers(_MAINNET_COW_CSV, _COW)
        self.assertEqual(len(transfers), 31)
        for t in transfers:
            self.assertEqual(t.token_type, "erc20")
            self.assertEqual(t.token_address, _COW)


# ---------------------------------------------------------------------------
# compare_safe_exports — unit tests with synthetic data
# ---------------------------------------------------------------------------


class TestCompareSafeExports(unittest.TestCase):
    def test_all_transfers_present_no_errors(self):
        rewards = [
            _reward("prod-A", "0xAA", "0xTA", quote=10.0, native=0.5, cow=100.0),
        ]
        cow_transfers = [_cow_t("0xTA", 10.0), _cow_t("0xTA", 100.0)]
        native_transfers = [_native_t("0xTA", 0.5)]

        report = compare_safe_exports(rewards, cow_transfers, native_transfers, _COW)

        self.assertEqual(report.errors, [])
        self.assertEqual(report.warnings, [])
        self.assertAlmostEqual(report.totals.quote, 10.0)
        self.assertAlmostEqual(report.totals.native, 0.5)
        self.assertAlmostEqual(report.totals.solve, 100.0)

    def test_missing_quote_cow_transfer_is_error(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", quote=10.0)]
        report = compare_safe_exports(rewards, [], [], _COW)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("missing quote reward", report.errors[0].message)

    def test_missing_solve_cow_transfer_is_error(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", cow=50.0)]
        report = compare_safe_exports(rewards, [], [], _COW)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("missing solve reward", report.errors[0].message)

    def test_missing_native_transfer_is_error(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", native=0.1)]
        report = compare_safe_exports(rewards, [], [], _COW)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("missing native transfer", report.errors[0].message)

    def test_missing_native_below_threshold_is_warning(self):
        rewards = [
            _reward("prod-A", "0xAA", "0xTA", native=DEFAULT_NATIVE_THRESHOLD * 0.5)
        ]
        report = compare_safe_exports(rewards, [], [], _COW)
        self.assertEqual(report.errors, [])
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("missing native transfer", report.warnings[0].message)

    def test_missing_cow_below_threshold_is_warning(self):
        # with the default threshold of 1 COW, a smaller reward is below the payout
        # minimum and skipped instead (see TestPayoutMinimum)
        rewards = [_reward("prod-A", "0xAA", "0xTA", cow=5.0)]
        report = compare_safe_exports(rewards, [], [], _COW, cow_threshold=10.0)
        self.assertEqual(report.errors, [])
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("missing solve reward", report.warnings[0].message)

    def test_native_below_threshold_is_matched(self):
        """A sub-threshold native reward is still matched, not left unmatched."""
        amount = DEFAULT_NATIVE_THRESHOLD * 0.5
        rewards = [_reward("prod-A", "0xAA", "0xTA", native=amount)]
        native_transfers = [_native_t("0xTA", amount)]

        report = compare_safe_exports(rewards, [], native_transfers, _COW)

        self.assertEqual(report.issues, [])
        self.assertEqual(report.unmatched_transfers, [])
        self.assertAlmostEqual(report.totals.native, amount)

    def test_cow_below_threshold_is_matched(self):
        amount = DEFAULT_COW_THRESHOLD * 0.5
        rewards = [_reward("prod-A", "0xAA", "0xTA", quote=amount)]
        cow_transfers = [_cow_t("0xTA", amount)]

        report = compare_safe_exports(rewards, cow_transfers, [], _COW)

        self.assertEqual(report.issues, [])
        self.assertEqual(report.unmatched_transfers, [])
        self.assertAlmostEqual(report.totals.quote, amount)

    def test_unmatched_native_transfer_below_threshold_is_warning(self):
        """A small native transfer with no matching Dune entry → unmatched warning."""
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        native_transfers = [_native_t("0xFEE", DEFAULT_NATIVE_THRESHOLD * 0.5)]

        report = compare_safe_exports(rewards, [], native_transfers, _COW)

        self.assertEqual(report.errors, [])
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("Unmatched transfer", report.warnings[0].message)
        self.assertEqual(report.unmatched_transfers, native_transfers)

    def test_unmatched_native_transfer_over_threshold_is_error(self):
        """A large native transfer with no matching Dune entry → unmatched error."""
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        native_transfers = [_native_t("0xFEE", 1.5)]

        report = compare_safe_exports(rewards, [], native_transfers, _COW)

        self.assertEqual(report.warnings, [])
        self.assertEqual(len(report.errors), 1)
        self.assertIn("Unmatched transfer", report.errors[0].message)
        self.assertEqual(report.unmatched_transfers, native_transfers)

    def test_wrong_token_address_is_error(self):
        wrong_token = "0x" + "ff" * 20
        rewards = [_reward("prod-A", "0xAA", "0xTA", cow=100.0)]
        cow_transfers = [
            Transfer(
                token_type="erc20",
                token_address=wrong_token,
                receiver="0xta",
                amount=100.0,
            )
        ]
        report = compare_safe_exports(rewards, cow_transfers, [], _COW)
        errors = [e.message for e in report.errors]
        self.assertTrue(any("uses token" in m for m in errors))

    def test_native_sent_to_solver_address_is_warning(self):
        solver = "0xsolveraddress"
        target = "0xrewardtarget"
        rewards = [_reward("prod-A", solver, target, native=0.1)]
        native_transfers = [_native_t(solver, 0.1)]

        report = compare_safe_exports(rewards, [], native_transfers, _COW)

        self.assertEqual(report.errors, [])
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("solver address", report.warnings[0].message)

    def test_shared_reward_target_distinguishes_by_amount(self):
        """Two solvers share a reward_target; transfers are matched by amount."""
        shared = "0xshared"
        rewards = [
            _reward("prod-A", "0xaa", shared, quote=100.0, cow=500.0),
            _reward("prod-B", "0xbb", shared, quote=200.0, cow=300.0),
        ]
        cow_transfers = [
            _cow_t(shared, 100.0),
            _cow_t(shared, 500.0),
            _cow_t(shared, 200.0),
            _cow_t(shared, 300.0),
        ]
        report = compare_safe_exports(rewards, cow_transfers, [], _COW)
        self.assertEqual(report.errors, [])
        self.assertAlmostEqual(report.totals.quote, 300.0)
        self.assertAlmostEqual(report.totals.solve, 800.0)

    def test_amount_within_tolerance_matches(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", cow=100.0)]
        # 1 part-per-million deviation — well within 0.01 % tolerance.
        cow_transfers = [_cow_t("0xTA", 100.0001)]
        report = compare_safe_exports(rewards, cow_transfers, [], _COW)
        self.assertEqual(report.errors, [])

    def test_overdraft_solver_zero_transfers_is_ok(self):
        """A solver with no expected transfers produces no errors."""
        rewards = [_reward("prod-A", "0xAA", "0xTA", quote=0.0, native=0.0, cow=0.0)]
        report = compare_safe_exports(rewards, [], [], _COW)
        self.assertEqual(report.errors, [])
        self.assertEqual(report.warnings, [])


# ---------------------------------------------------------------------------
# load_fee_summary
# ---------------------------------------------------------------------------


class TestLoadFeeSummary(unittest.TestCase):
    def _write_csv(self, content: str) -> str:
        import tempfile

        path = tempfile.mktemp(suffix=".csv")
        with open(path, "w") as f:
            f.write(textwrap.dedent(content))
        return path

    def test_parses_protocol_fee(self):
        path = self._write_csv(
            """\
            outgoing_native_token,protocol_fee_in_native_token,fees_native_token
            0,2.038193570744012,7.068761780931671
            """
        )
        summary = load_fee_summary(path)
        self.assertAlmostEqual(summary.protocol_fee, 2.038193570744012)

    def test_real_fees_csv(self):
        fees_path = os.path.join(
            os.path.dirname(__file__),
            "..",
            "e2e",
            "2026-06-16-arbitrum",
            "V3_Weekly_Cost_Coverage_Fees_-_Reimbursement.csv",
        )
        if not os.path.exists(fees_path):
            self.skipTest("Fees CSV not present")
        summary = load_fee_summary(fees_path)
        self.assertAlmostEqual(summary.protocol_fee, 2.038193570744012, places=6)


# ---------------------------------------------------------------------------
# compare_safe_exports — protocol fee verification
# ---------------------------------------------------------------------------


class TestCompareSafeExportsWithFees(unittest.TestCase):
    def test_protocol_fee_verified_and_removed_from_unmatched(self):
        protocol_safe = "0xdaosafe"
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        native_transfers = [
            _native_t(protocol_safe, 2.038),
            _native_t("0xpartner", DEFAULT_NATIVE_THRESHOLD * 0.5),
        ]
        report = compare_safe_exports(
            rewards,
            [],
            native_transfers,
            _COW,
            protocol_fee=2.038,
            protocol_fee_safe=protocol_safe,
        )
        self.assertEqual(report.errors, [])
        # Only the partner transfer should remain unmatched.
        self.assertEqual(len(report.unmatched_transfers), 1)
        self.assertEqual(report.unmatched_transfers[0].receiver, "0xpartner")

    def test_protocol_fee_amount_is_recorded_for_confirmation(self):
        protocol_safe = "0xdaosafe"
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        report = compare_safe_exports(
            rewards,
            [],
            [_native_t(protocol_safe, 2.038)],
            _COW,
            protocol_fee=2.038,
            protocol_fee_safe=protocol_safe,
        )
        self.assertAlmostEqual(report.protocol_fee, 2.038)

    def test_protocol_fee_is_none_when_check_does_not_run(self):
        report = compare_safe_exports([_reward("prod-A", "0xAA", "0xTA")], [], [], _COW)
        self.assertIsNone(report.protocol_fee)

    def test_unconfirmed_protocol_fee_is_zero_not_none(self):
        """A check that ran but found nothing must not look like a skipped check."""
        report = compare_safe_exports(
            [_reward("prod-A", "0xAA", "0xTA")],
            [],
            [],
            _COW,
            protocol_fee=2.038,
            protocol_fee_safe="0xdaosafe",
        )
        self.assertEqual(report.protocol_fee, 0.0)

    def test_missing_protocol_fee_is_error(self):
        protocol_safe = "0xdaosafe"
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        report = compare_safe_exports(
            rewards,
            [],
            [],
            _COW,
            protocol_fee=2.038,
            protocol_fee_safe=protocol_safe,
        )
        errors = [e.message for e in report.errors]
        self.assertTrue(any("Missing protocol fee" in m for m in errors))

    def test_remaining_transfer_to_protocol_safe_labeled_as_partner_tax(self):
        """A second transfer to the DAO safe (after protocol fee is matched) is labelled as partner fee tax."""
        protocol_safe = "0xdaosafe"
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        native_transfers = [
            _native_t(protocol_safe, 2.038),  # protocol fee
            _native_t(protocol_safe, DEFAULT_NATIVE_THRESHOLD * 0.5),  # partner fee tax
        ]
        report = compare_safe_exports(
            rewards,
            [],
            native_transfers,
            _COW,
            protocol_fee=2.038,
            protocol_fee_safe=protocol_safe,
        )
        self.assertEqual(report.errors, [])
        self.assertEqual(len(report.unmatched_transfers), 1)
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("partner fee tax", report.warnings[0].message)

    def test_large_remaining_transfer_to_protocol_safe_is_error(self):
        """A large second transfer to the DAO safe is an error, still labelled partner fee tax."""
        protocol_safe = "0xdaosafe"
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        native_transfers = [
            _native_t(protocol_safe, 2.038),  # protocol fee
            _native_t(protocol_safe, 0.648),  # partner fee tax
        ]
        report = compare_safe_exports(
            rewards,
            [],
            native_transfers,
            _COW,
            protocol_fee=2.038,
            protocol_fee_safe=protocol_safe,
        )
        self.assertEqual(report.warnings, [])
        self.assertEqual(len(report.errors), 1)
        self.assertIn("partner fee tax", report.errors[0].message)

    def test_without_fee_params_all_unmatched_are_generic_warnings(self):
        protocol_safe = "0xdaosafe"
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        native_transfers = [_native_t(protocol_safe, DEFAULT_NATIVE_THRESHOLD * 0.5)]
        report = compare_safe_exports(rewards, [], native_transfers, _COW)
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("Unmatched transfer", report.warnings[0].message)
        self.assertNotIn("partner fee tax", report.warnings[0].message)


# ---------------------------------------------------------------------------
# Integration test — 2026-06-16 Arbitrum real data
# ---------------------------------------------------------------------------


class TestArbitrum20260616Integration(unittest.TestCase):
    """Load real CSVs from tests/e2e/2026-06-16-arbitrum and verify them.

    The comparison is expected to find:
    - 0 COW-related errors (all 31 mainnet COW transfers match Dune entries).
    - 3 "missing native transfer" errors for prod-Sector, prod-Rizzolver, and
      prod-Kaisersolver (these solvers have native_token_transfer > threshold in
      Dune but no corresponding row in the Arbitrum Safe export).
    - 7 unmatched fee/partner transfers that are not part of the Dune
      solver-rewards data; no partner-fees data is available for this historical
      period, so 6 of them (all above the native threshold) are errors, and only
      the one dust-sized transfer remains a warning.
    """

    @classmethod
    def setUpClass(cls):
        for path in (_DUNE_CSV, _ARB_NATIVE_CSV, _MAINNET_COW_CSV):
            if not os.path.exists(path):
                raise unittest.SkipTest(f"Example CSV not present: {path}")

        from src.verification.compare_output_files import load_dune_rewards

        cls.dune_rewards = load_dune_rewards(_DUNE_CSV)
        cls.cow_transfers = load_safe_transfers(_MAINNET_COW_CSV, _COW)
        cls.native_transfers = load_safe_transfers(_ARB_NATIVE_CSV, _COW)
        cls.report = compare_safe_exports(
            cls.dune_rewards,
            cls.cow_transfers,
            cls.native_transfers,
            _COW,
        )

    def test_dune_csv_has_28_solvers(self):
        self.assertEqual(len(self.dune_rewards), 28)

    def test_mainnet_safe_has_31_cow_transfers(self):
        self.assertEqual(len(self.cow_transfers), 31)

    def test_arbitrum_safe_has_9_native_transfers(self):
        self.assertEqual(len(self.native_transfers), 9)

    def test_no_cow_errors(self):
        cow_errors = [
            e
            for e in self.report.errors
            if "quote reward" in e.message or "solve reward" in e.message
        ]
        self.assertEqual(cow_errors, [], msg=f"Unexpected COW errors: {cow_errors}")

    def test_exactly_three_missing_native_errors(self):
        """Sector, Rizzolver, and Kaisersolver have native in Dune but not in the Safe."""
        native_errors = [
            e for e in self.report.errors if "missing native transfer" in e.message
        ]
        self.assertEqual(len(native_errors), 3)
        names = {e.message.split(":")[0] for e in native_errors}
        self.assertEqual(names, {"prod-Sector", "prod-Rizzolver", "prod-Kaisersolver"})

    def test_total_error_count(self):
        """3 missing-native errors + 6 unmatched transfers above the native threshold."""
        self.assertEqual(len(self.report.errors), 9)

    def test_unmatched_transfers_are_fee_and_partner_transfers(self):
        """The 7 unmatched native transfers are DAO-safe and partner fee transfers."""
        self.assertEqual(len(self.report.unmatched_transfers), 7)
        for t in self.report.unmatched_transfers:
            self.assertEqual(t.token_type, "native")

    def test_only_dust_unmatched_transfer_is_a_warning(self):
        """Without partner-fees data, only the sub-threshold dust transfer stays a warning."""
        unmatched_warnings = [
            w for w in self.report.warnings if "Unmatched transfer" in w.message
        ]
        self.assertEqual(len(unmatched_warnings), 1)

    def test_six_unmatched_transfers_are_errors(self):
        """The 6 unmatched transfers above the native threshold are errors."""
        unmatched_errors = [
            e for e in self.report.errors if "Unmatched transfer" in e.message
        ]
        self.assertEqual(len(unmatched_errors), 6)

    def test_all_cow_transfers_accounted_for(self):
        """After matching, no COW transfers should remain unmatched."""
        unmatched_cow = [
            t for t in self.report.unmatched_transfers if t.token_type == "erc20"
        ]
        self.assertEqual(unmatched_cow, [])

    def test_cow_totals_are_positive(self):
        self.assertGreater(self.report.totals.quote, 0)
        self.assertGreater(self.report.totals.solve, 0)

    def test_native_solver_transfers_matched(self):
        """OKX and BitgetWallet native transfers should be matched (native total > 0)."""
        self.assertGreater(self.report.totals.native, 0)


# ---------------------------------------------------------------------------
# load_partner_fees
# ---------------------------------------------------------------------------


class TestLoadPartnerFees(unittest.TestCase):
    def _write_csv(self, content: str) -> str:
        import tempfile

        path = tempfile.mktemp(suffix=".csv")
        with open(path, "w") as f:
            f.write(textwrap.dedent(content))
        return path

    def test_parses_partner_fees(self):
        path = self._write_csv(
            """\
            partner_recipient,app_code,widget_app_code,partner_fee_part,cow_dao_partner_fee_part
            0x8025BAcF968aa82BDfE51B513123b55BFb0060D3,CoW Swap-SafeApp,,0.0791004198,0.0966782909
            0x942f9CE5D9a33a82F88D233AEb3292E680230348,Ambire,,0.0000134890,0.0000044963
            """
        )
        fees = load_partner_fees(path)
        self.assertEqual(len(fees), 2)
        self.assertEqual(
            fees[0].recipient, "0x8025bacf968aa82bdfe51b513123b55bfb0060d3"
        )
        self.assertEqual(fees[0].app_code, "CoW Swap-SafeApp")
        self.assertAlmostEqual(fees[0].partner_fee_part, 0.0791004198)
        self.assertAlmostEqual(fees[0].cow_dao_partner_fee_part, 0.0966782909)


# ---------------------------------------------------------------------------
# parse_amount / typed Dune API rows (not just CSV strings)
# ---------------------------------------------------------------------------


class TestParseAmount(unittest.TestCase):
    def test_parses_string(self):
        self.assertAlmostEqual(parse_amount("1.5"), 1.5)

    def test_parses_float(self):
        """Rows fetched directly from the Dune API come back with native JSON types,
        not strings the way csv.DictReader rows do."""
        self.assertAlmostEqual(parse_amount(1.5), 1.5)

    def test_parses_int(self):
        self.assertAlmostEqual(parse_amount(3), 3.0)

    def test_none_and_empty_string_are_zero(self):
        self.assertEqual(parse_amount(None), 0.0)
        self.assertEqual(parse_amount(""), 0.0)
        self.assertEqual(parse_amount("  "), 0.0)


class TestFromCsvRowWithTypedValues(unittest.TestCase):
    """DuneReward/PartnerFee.from_csv_row must also accept Dune-API-shaped rows,
    whose numeric fields are already float/int rather than str."""

    def test_dune_reward_from_typed_row(self):
        reward = DuneReward.from_csv_row(
            {
                "name": "prod-A",
                "solver_address": "0xAA",
                "reward_target": "0xTA",
                "quote_reward": 10.0,
                "native_token_transfer": 0.5,
                "solve_reward": 100,
                "overdraft": -0.2,
            }
        )
        self.assertAlmostEqual(reward.quote_reward, 10.0)
        self.assertAlmostEqual(reward.native_token_transfer, 0.5)
        self.assertAlmostEqual(reward.cow_transfer, 100.0)
        self.assertAlmostEqual(reward.overdraft, -0.2)

    def test_partner_fee_from_typed_row(self):
        fee = PartnerFee.from_csv_row(
            {
                "partner_recipient": "0xPartner",
                "app_code": "App1",
                "partner_fee_part": 0.1,
                "cow_dao_partner_fee_part": 0.02,
            }
        )
        self.assertAlmostEqual(fee.partner_fee_part, 0.1)
        self.assertAlmostEqual(fee.cow_dao_partner_fee_part, 0.02)


# ---------------------------------------------------------------------------
# compare_safe_exports — partner fee verification
# ---------------------------------------------------------------------------


class TestCompareSafeExportsWithPartnerFees(unittest.TestCase):
    def test_partner_fee_and_tax_verified_and_removed_from_unmatched(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        partner_fees = [
            PartnerFee("0xpartner1", "App1", 0.1, 0.02),
            PartnerFee("0xpartner2", "App2", 0.2, 0.03),
        ]
        native_transfers = [
            _native_t("0xpartner1", 0.1),
            _native_t("0xpartner2", 0.2),
            _native_t("0xdaosafe", 0.05),  # aggregate tax: 0.02 + 0.03
        ]
        report = compare_safe_exports(
            rewards,
            [],
            native_transfers,
            _COW,
            protocol_fee_safe="0xdaosafe",
            partner_fees=partner_fees,
        )
        self.assertEqual(report.errors, [])
        self.assertEqual(report.unmatched_transfers, [])

    def test_missing_partner_fee_transfer_is_error(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        partner_fees = [PartnerFee("0xpartner1", "App1", 0.1, 0.02)]
        report = compare_safe_exports(
            rewards,
            [],
            [],
            _COW,
            protocol_fee_safe="0xdaosafe",
            partner_fees=partner_fees,
        )
        errors = [e.message for e in report.errors]
        self.assertTrue(any("Missing partner fee transfer" in m for m in errors))
        self.assertTrue(any("partner fee tax" in m for m in errors))

    def test_partner_fee_totals_are_recorded_for_confirmation(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        partner_fees = [
            PartnerFee("0xpartner1", "App1", 0.1, 0.02),
            PartnerFee("0xpartner2", "App2", 0.2, 0.03),
        ]
        native_transfers = [
            _native_t("0xpartner1", 0.1),
            _native_t("0xpartner2", 0.2),
            _native_t("0xdaosafe", 0.05),
        ]
        report = compare_safe_exports(
            rewards,
            [],
            native_transfers,
            _COW,
            protocol_fee_safe="0xdaosafe",
            partner_fees=partner_fees,
        )
        self.assertAlmostEqual(report.partner_fees, 0.3)
        self.assertAlmostEqual(report.partner_fee_tax, 0.05)

    def test_partner_fee_totals_are_none_without_partner_data(self):
        report = compare_safe_exports([_reward("prod-A", "0xAA", "0xTA")], [], [], _COW)
        self.assertIsNone(report.partner_fees)
        self.assertIsNone(report.partner_fee_tax)

    def test_missing_partner_fee_below_threshold_is_warning(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        partner_fees = [
            PartnerFee("0xpartner1", "App1", DEFAULT_NATIVE_THRESHOLD * 0.5, 0.0)
        ]
        report = compare_safe_exports(
            rewards,
            [],
            [],
            _COW,
            protocol_fee_safe="0xdaosafe",
            partner_fees=partner_fees,
        )
        self.assertEqual(report.errors, [])
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("Missing partner fee transfer", report.warnings[0].message)

    def test_partner_fees_below_threshold_are_matched(self):
        """Small partner fees (several per recipient) and tax are all matched."""
        small = DEFAULT_NATIVE_THRESHOLD * 0.5
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        partner_fees = [
            PartnerFee("0xpartner1", "App1", small, small * 0.1),
            PartnerFee("0xpartner1", "App2", small * 0.3, small * 0.05),
        ]
        native_transfers = [
            _native_t("0xpartner1", small * 0.3),
            _native_t("0xpartner1", small),
            _native_t("0xdaosafe", small * 0.15),
        ]
        report = compare_safe_exports(
            rewards,
            [],
            native_transfers,
            _COW,
            protocol_fee_safe="0xdaosafe",
            partner_fees=partner_fees,
        )
        self.assertEqual(report.issues, [])
        self.assertEqual(report.unmatched_transfers, [])
        self.assertAlmostEqual(report.partner_fees, small * 1.3)
        self.assertAlmostEqual(report.partner_fee_tax, small * 0.15)


# ---------------------------------------------------------------------------
# compare_safe_exports — overdraft verification
# ---------------------------------------------------------------------------


class TestCompareSafeExportsWithOverdrafts(unittest.TestCase):
    def test_overdraft_matched_removes_from_unmatched_and_adds_to_totals(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", overdraft=-0.5)]
        entries = [_OverdraftEntry("0xAA", 0.5)]
        report = compare_safe_exports(rewards, [], [], _COW, overdraft_entries=entries)
        self.assertEqual(report.errors, [])
        self.assertAlmostEqual(report.totals.overdraft, 0.5)

    def test_missing_overdraft_is_error(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", overdraft=-0.5)]
        report = compare_safe_exports(rewards, [], [], _COW, overdraft_entries=[])
        errors = [e.message for e in report.errors]
        self.assertTrue(any("missing overdraft transaction" in m for m in errors))

    def test_unmatched_overdraft_over_threshold_is_error(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA")]
        entries = [_OverdraftEntry("0xunexpected", 0.5)]
        report = compare_safe_exports(rewards, [], [], _COW, overdraft_entries=entries)
        errors = [e.message for e in report.errors]
        self.assertTrue(any("Unmatched overdraft transaction" in m for m in errors))

    def test_missing_overdraft_below_threshold_is_warning(self):
        small = DEFAULT_NATIVE_THRESHOLD * 0.5
        rewards = [_reward("prod-A", "0xAA", "0xTA", overdraft=-small)]
        report = compare_safe_exports(rewards, [], [], _COW, overdraft_entries=[])
        self.assertEqual(report.errors, [])
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("missing overdraft transaction", report.warnings[0].message)

    def test_overdraft_below_threshold_is_matched(self):
        small = DEFAULT_NATIVE_THRESHOLD * 0.5
        rewards = [_reward("prod-A", "0xAA", "0xTA", overdraft=-small)]
        entries = [_OverdraftEntry("0xAA", small)]
        report = compare_safe_exports(rewards, [], [], _COW, overdraft_entries=entries)
        self.assertEqual(report.issues, [])
        self.assertAlmostEqual(report.totals.overdraft, small)

    def test_overdraft_entries_none_disables_overdraft_checks(self):
        """Without overdraft_entries, a reward's overdraft field is simply ignored."""
        rewards = [_reward("prod-A", "0xAA", "0xTA", overdraft=-0.5)]
        report = compare_safe_exports(rewards, [], [], _COW)
        self.assertEqual(report.errors, [])


# ---------------------------------------------------------------------------
# overdrafts withheld from native and COW transfers
# ---------------------------------------------------------------------------


class TestOverdraftDeductions(unittest.TestCase):
    RATE = 10_000.0  # COW per native token

    def _apply(self, rewards, outstanding):
        from src.verification.compare_output_files import apply_overdraft_deductions

        return apply_overdraft_deductions(rewards, outstanding, self.RATE)

    def test_rate_from_reimbursement_columns(self):
        from dataclasses import replace
        from src.verification.compare_output_files import cow_per_native_from_rewards

        rewards = [
            replace(
                _reward("prod-A", "0xaa", "0xta"),
                reimbursement_native_token=-0.5,
                reimbursement_cow=-5000.0,
            ),
            replace(
                _reward("prod-B", "0xbb", "0xtb"),
                reimbursement_native_token=0.1,
                reimbursement_cow=1000.1,
            ),
            replace(
                _reward("prod-C", "0xcc", "0xtc"),
                reimbursement_native_token=0.0,
                reimbursement_cow=0.0,
            ),
            replace(
                _reward("prod-D", "0xdd", "0xtd"),
                reimbursement_native_token=2.0,
                reimbursement_cow=20000.0,
            ),
        ]
        self.assertAlmostEqual(cow_per_native_from_rewards(rewards), 10_000.0)
        self.assertIsNone(cow_per_native_from_rewards(rewards[2:3]))

    def test_no_overdraft_leaves_rewards_unchanged(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=100, cow=500)]
        adjusted, repayments = self._apply(rewards, {})
        self.assertEqual(adjusted, rewards)
        self.assertEqual(repayments, {})

    def test_outstanding_overdraft_withheld_from_native_first(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=1000, cow=5000, native=0.3)]
        # owes 0.2 native, all taken from the native transfer
        (adjusted,), repayments = self._apply(rewards, {"0xaa": 0.2})
        self.assertAlmostEqual(adjusted.native_token_transfer, 0.1)
        self.assertAlmostEqual(adjusted.quote_reward, 1000)
        self.assertAlmostEqual(adjusted.cow_transfer, 5000)
        self.assertAlmostEqual(repayments["0xaa"], 0.2)

    def test_outstanding_overdraft_withheld_from_native_then_quote_then_solve(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=1000, cow=5000, native=0.3)]
        # owes 0.5 native: the native transfer of 0.3 and 0.2 native = 2000 COW, all of
        # the quote reward and 1000 of the solve reward
        (adjusted,), repayments = self._apply(rewards, {"0xaa": 0.5})
        self.assertAlmostEqual(adjusted.native_token_transfer, 0)
        self.assertAlmostEqual(adjusted.quote_reward, 0)
        self.assertAlmostEqual(adjusted.cow_transfer, 4000)
        self.assertAlmostEqual(repayments["0xaa"], 0.5)

    def test_outstanding_overdraft_withheld_from_quote_then_solve(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=1000, cow=5000)]
        # owes 0.2 native = 2000 COW: all of the quote reward and 1000 of the solve reward
        (adjusted,), repayments = self._apply(rewards, {"0xaa": 0.2})
        self.assertAlmostEqual(adjusted.quote_reward, 0)
        self.assertAlmostEqual(adjusted.cow_transfer, 4000)
        self.assertAlmostEqual(repayments["0xaa"], 0.2)

    def test_outstanding_overdraft_withheld_from_reward_target_then_hodl_safe(self):
        from dataclasses import replace

        reward = replace(
            _reward("prod-A", "0xaa", "0xta", quote=1000, cow=5000),
            hodl_address="0xhodl",
            quote_reward_to_reward_target=800,
            quote_reward_to_hodl_address=200,
            cow_transfer_to_reward_target=4000,
            cow_transfer_to_hodl_address=1000,
        )
        # owes 0.5 native = 5000 COW: as in the payout script, first the reward target
        # (quote 800, then solve 4000), then the HODL safe (quote 200)
        (adjusted,), repayments = self._apply([reward], {"0xaa": 0.5})
        self.assertAlmostEqual(adjusted.quote_to_reward_target, 0)
        self.assertAlmostEqual(adjusted.cow_to_reward_target, 0)
        self.assertAlmostEqual(adjusted.quote_reward_to_hodl_address, 0)
        self.assertAlmostEqual(adjusted.cow_transfer_to_hodl_address, 1000)
        self.assertAlmostEqual(adjusted.quote_reward, 0)
        self.assertAlmostEqual(adjusted.cow_transfer, 1000)
        self.assertAlmostEqual(repayments["0xaa"], 0.5)

    def test_overdraft_larger_than_cow_is_partly_repaid(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=1000, cow=0)]
        (adjusted,), repayments = self._apply(rewards, {"0xaa": 1.0})
        self.assertAlmostEqual(adjusted.quote_reward, 0)
        self.assertAlmostEqual(repayments["0xaa"], 0.1)

    def test_new_overdraft_netted_against_quote_reward(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=1000, overdraft=-1.0)]
        (adjusted,), repayments = self._apply(rewards, {})
        self.assertAlmostEqual(adjusted.quote_reward, 0)
        self.assertAlmostEqual(adjusted.overdraft, -0.9)
        self.assertEqual(repayments, {})

    def test_new_overdraft_covered_and_outstanding_repaid(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=3000, overdraft=-0.1)]
        (adjusted,), repayments = self._apply(rewards, {"0xaa": 0.1})
        self.assertAlmostEqual(adjusted.quote_reward, 1000)
        self.assertAlmostEqual(adjusted.overdraft, 0)
        self.assertAlmostEqual(repayments["0xaa"], 0.1)

    def test_dust_overdraft_not_withheld(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=1000)]
        adjusted, repayments = self._apply(rewards, {"0xaa": 3e-18})
        self.assertEqual(adjusted, rewards)
        self.assertEqual(repayments, {})

    def test_compare_with_deductions_is_valid(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=1000, cow=5000)]
        adjusted, repayments = self._apply(rewards, {"0xaa": 0.2})
        report = compare_safe_exports(
            adjusted,
            [_cow_t("0xta", 4000)],
            [],
            _COW,
            overdraft_entries=[],
            repayment_entries=[_OverdraftEntry("0xaa", 0.2)],
            expected_repayments=repayments,
        )
        self.assertTrue(report.is_valid, [str(i) for i in report.issues])
        self.assertAlmostEqual(report.totals.overdraft_repaid, 0.2)

    def test_full_transfer_without_deduction_is_error(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=1000, cow=5000)]
        adjusted, repayments = self._apply(rewards, {"0xaa": 0.2})
        # the payout pays the rewards in full although the solver has an overdraft
        report = compare_safe_exports(
            adjusted,
            [_cow_t("0xta", 1000), _cow_t("0xta", 5000)],
            [],
            _COW,
            overdraft_entries=[],
            repayment_entries=[],
            expected_repayments=repayments,
        )
        errors = [str(e) for e in report.errors]
        self.assertTrue(any("missing overdraft repayment" in m for m in errors), errors)
        self.assertTrue(any("off by" in m or "Unmatched" in m for m in errors), errors)

    def test_wrong_or_unexpected_repayment_is_error(self):
        rewards = [_reward("prod-A", "0xaa", "0xta", quote=1000, cow=5000)]
        adjusted, repayments = self._apply(rewards, {"0xaa": 0.2})
        report = compare_safe_exports(
            adjusted,
            [_cow_t("0xta", 4000)],
            [],
            _COW,
            overdraft_entries=[],
            repayment_entries=[
                _OverdraftEntry("0xaa", 0.3),
                _OverdraftEntry("0xbb", 1e-9),
            ],
            expected_repayments=repayments,
        )
        errors = [str(e) for e in report.errors]
        self.assertTrue(
            any("overdraft repayment for 0xaa is off by" in m for m in errors), errors
        )
        self.assertTrue(
            any("Unexpected overdraft repayment" in m for m in errors), errors
        )


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# compare_safe_exports — payout minimum, differing amounts, wrapped native
# ---------------------------------------------------------------------------

_WRAPPED = "0xb31f66aa3c1e785363f0875a1b74e27b85fd66c7"


def _wrapped_t(receiver: str, amount: float) -> Transfer:
    return Transfer(
        token_type="native",
        token_address=_WRAPPED,
        receiver=receiver.lower(),
        amount=amount,
    )


class TestPayoutMinimum(unittest.TestCase):
    """The payout script does not send COW transfers below 1 COW."""

    def test_missing_cow_below_minimum_is_skipped(self):
        rewards = [
            _reward("prod-A", "0xAA", "0xTA", quote=0.4, cow=MIN_COW_TRANSFER * 0.5)
        ]
        report = compare_safe_exports(rewards, [], [], _COW)
        self.assertEqual(report.issues, [])
        self.assertEqual(len(report.skipped_below_minimum), 2)
        self.assertIn("missing quote reward", report.skipped_below_minimum[0])

    def test_cow_below_minimum_that_was_sent_is_still_matched(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", cow=0.5)]
        report = compare_safe_exports(rewards, [_cow_t("0xTA", 0.5)], [], _COW)
        self.assertEqual(report.issues, [])
        self.assertEqual(report.skipped_below_minimum, [])
        self.assertAlmostEqual(report.totals.solve, 0.5)

    def test_cow_at_minimum_is_checked(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", cow=MIN_COW_TRANSFER)]
        report = compare_safe_exports(rewards, [], [], _COW)
        self.assertEqual(len(report.warnings), 1)
        self.assertEqual(report.skipped_below_minimum, [])

    def test_below_minimum_is_not_paired_with_other_transfer(self):
        """A never-sent sub-minimum reward must not claim another transfer."""
        rewards = [_reward("prod-A", "0xAA", "0xTA", quote=0.5)]
        report = compare_safe_exports(rewards, [_cow_t("0xTA", 50.0)], [], _COW)
        self.assertEqual(len(report.unmatched_transfers), 1)
        self.assertEqual(len(report.errors), 1)
        self.assertIn("Unmatched transfer", report.errors[0].message)


class TestDifferingAmounts(unittest.TestCase):
    """A transfer sent with a different amount is reported as one difference."""

    def test_differing_native_transfer_reports_difference(self):
        # prod-Helixbox on avalanche: sent ~0.93 AVAX less than Dune reports
        expected, sent = 2.5, 2.5 - 0.9324031771947929
        rewards = [_reward("prod-Helixbox", "0xAA", "0xTA", native=expected)]
        report = compare_safe_exports(rewards, [], [_native_t("0xTA", sent)], _COW)

        self.assertEqual(len(report.issues), 1)
        [error] = report.errors
        self.assertIn(
            "prod-Helixbox: native transfer to 0xta is off by -0.932403", error.message
        )
        self.assertIn(f"expected {expected}, sent {sent}", error.message)
        self.assertEqual(report.unmatched_transfers, [])
        self.assertAlmostEqual(report.totals.native, sent)

    def test_difference_below_threshold_is_warning(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", native=1.0)]
        # beyond the 0.01% tolerance, but the difference is below the native threshold
        transfers = [_native_t("0xTA", 1.0 + DEFAULT_NATIVE_THRESHOLD * 0.5)]
        report = compare_safe_exports(rewards, [], transfers, _COW)
        self.assertEqual(report.errors, [])
        self.assertEqual(len(report.warnings), 1)
        self.assertIn("is off by +0.0005", report.warnings[0].message)

    def test_differing_cow_transfer_reports_difference(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", cow=100.0)]
        report = compare_safe_exports(rewards, [_cow_t("0xTA", 90.0)], [], _COW)
        [error] = report.errors
        self.assertIn(
            "solve reward transfer (COW) to 0xta is off by -10", error.message
        )

    def test_difference_does_not_take_another_rewards_exact_match(self):
        """Quote and solve go to the same target: the exact solve match is kept and
        only the leftover transfer is paired with the quote reward."""
        rewards = [_reward("prod-A", "0xAA", "0xTA", quote=10.0, cow=20.0)]
        cow_transfers = [_cow_t("0xTA", 20.0), _cow_t("0xTA", 12.0)]
        report = compare_safe_exports(rewards, cow_transfers, [], _COW)
        [error] = report.errors
        self.assertIn("quote reward transfer (COW) to 0xta is off by +2", error.message)
        self.assertAlmostEqual(report.totals.solve, 20.0)
        self.assertAlmostEqual(report.totals.quote, 12.0)

    def test_transfer_to_other_receiver_is_still_missing_and_unmatched(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", native=1.0)]
        report = compare_safe_exports(rewards, [], [_native_t("0xOTHER", 0.5)], _COW)
        messages = [issue.message for issue in report.errors]
        self.assertEqual(len(messages), 2)
        self.assertIn("missing native transfer", messages[0])
        self.assertIn("Unmatched transfer", messages[1])

    def test_differing_protocol_fee_is_reported_but_not_confirmed(self):
        report = compare_safe_exports(
            [],
            [],
            [_native_t("0xdaosafe", 1.5)],
            _COW,
            protocol_fee=2.0,
            protocol_fee_safe="0xdaosafe",
        )
        [error] = report.errors
        self.assertIn(
            "Protocol fee transfer to 0xdaosafe is off by -0.5", error.message
        )
        self.assertEqual(report.protocol_fee, 0.0)

    def test_differing_overdraft_reports_difference(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", overdraft=-2.0)]
        report = compare_safe_exports(
            rewards, [], [], _COW, overdraft_entries=[_OverdraftEntry("0xAA", 1.0)]
        )
        [error] = report.errors
        self.assertIn("overdraft transaction for 0xaa is off by -1", error.message)
        self.assertAlmostEqual(report.totals.overdraft, 1.0)


class TestWrappedNativeTransfers(unittest.TestCase):
    """The payout script sends fees in the wrapped native token (e.g. WETH)."""

    def test_fees_paid_in_wrapped_native_are_matched(self):
        partner_fees = [PartnerFee("0xpartner1", "App1", 0.4, 0.1)]
        native_transfers = [
            _wrapped_t("0xdaosafe", 2.0),  # protocol fee
            _wrapped_t("0xdaosafe", 0.1),  # partner fee tax
            _wrapped_t("0xpartner1", 0.4),  # partner fee
        ]
        report = compare_safe_exports(
            [],
            [],
            native_transfers,
            _COW,
            protocol_fee=2.0,
            protocol_fee_safe="0xdaosafe",
            partner_fees=partner_fees,
        )
        self.assertEqual(report.issues, [])
        self.assertEqual(report.unmatched_transfers, [])
        self.assertAlmostEqual(report.protocol_fee, 2.0)
        self.assertAlmostEqual(report.partner_fees, 0.4)
        self.assertAlmostEqual(report.partner_fee_tax, 0.1)

    def test_solver_reward_paid_in_wrapped_native_is_warning(self):
        rewards = [_reward("prod-A", "0xAA", "0xTA", native=1.0)]
        report = compare_safe_exports(rewards, [], [_wrapped_t("0xTA", 1.0)], _COW)
        self.assertEqual(report.errors, [])
        [warning] = report.warnings
        self.assertIn("paid in wrapped native token", warning.message)

    def test_wrapped_native_transfer_str(self):
        self.assertEqual(
            str(_wrapped_t("0xTA", 1.5)),
            f"wrapped native transfer of 1.5 ({_WRAPPED}) to 0xta",
        )


# ---------------------------------------------------------------------------
# CIP-94: COW rewards split between reward target and HODL safe
# ---------------------------------------------------------------------------


class TestHodlSplit(unittest.TestCase):
    SOLVER = "0x" + "1" * 40
    TARGET = "0x" + "2" * 40
    HODL = "0x" + "3" * 40

    def _hodl_reward(self) -> DuneReward:
        return DuneReward.from_csv_row(
            {
                "name": "prod-solver",
                "solver_address": self.SOLVER,
                "reward_target": self.TARGET,
                "hodl_address": self.HODL,
                "quote_reward": "100",
                "quote_reward_to_reward_address": "80",
                "quote_reward_to_hodl_address": "20",
                "native_token_transfer": "0",
                "solve_reward": "1000",
                "solve_reward_to_reward_address": "800",
                "solve_reward_to_hodl_address": "200",
                "overdraft": "",
            }
        )

    def _compare(self, rewards, cow_transfers):
        return compare_safe_exports(rewards, cow_transfers, [], _COW)

    def test_split_transfers_match(self):
        report = self._compare(
            [self._hodl_reward()],
            [
                _cow_t(self.TARGET, 80),
                _cow_t(self.HODL, 20),
                _cow_t(self.TARGET, 800),
                _cow_t(self.HODL, 200),
            ],
        )
        self.assertEqual(report.issues, [])
        self.assertAlmostEqual(report.totals.quote, 100)
        self.assertAlmostEqual(report.totals.solve, 1000)
        self.assertAlmostEqual(report.totals.hodl, 220)

    def test_missing_hodl_transfer_is_error(self):
        report = self._compare(
            [self._hodl_reward()],
            [_cow_t(self.TARGET, 80), _cow_t(self.HODL, 20), _cow_t(self.TARGET, 800)],
        )
        self.assertEqual(len(report.errors), 1)
        self.assertIn("HODL safe", report.errors[0].message)
        self.assertIn("200", report.errors[0].message)

    def test_unsplit_transfer_is_error(self):
        """Paying the full amount to the reward target is no longer valid."""
        report = self._compare(
            [self._hodl_reward()],
            [_cow_t(self.TARGET, 100), _cow_t(self.TARGET, 1000)],
        )
        self.assertFalse(report.is_valid)

    def test_without_split_columns_all_goes_to_reward_target(self):
        reward = DuneReward.from_csv_row(
            {
                "name": "prod-solver",
                "solver_address": self.SOLVER,
                "reward_target": self.TARGET,
                "quote_reward": "100",
                "solve_reward": "1000",
            }
        )
        report = self._compare(
            [reward], [_cow_t(self.TARGET, 100), _cow_t(self.TARGET, 1000)]
        )
        self.assertEqual(report.issues, [])
        self.assertEqual(report.totals.hodl, 0)

    def test_null_hodl_columns_from_dune_api(self):
        """Solvers without a HODL safe: Dune returns null hodl columns."""
        reward = DuneReward.from_csv_row(
            {
                "name": "prod-solver",
                "solver_address": self.SOLVER,
                "reward_target": self.TARGET,
                "hodl_address": None,
                "quote_reward": 100.0,
                "quote_reward_to_reward_address": 100.0,
                "quote_reward_to_hodl_address": None,
                "solve_reward": 1000.0,
                "solve_reward_to_reward_address": 1000.0,
                "solve_reward_to_hodl_address": None,
            }
        )
        report = self._compare(
            [reward], [_cow_t(self.TARGET, 100), _cow_t(self.TARGET, 1000)]
        )
        self.assertEqual(report.issues, [])

    def test_column_names_from_before_the_rename_are_read(self):
        reward = DuneReward.from_csv_row(
            {
                "name": "prod-solver",
                "solver_address": self.SOLVER,
                "reward_target": self.TARGET,
                "hodl_address": self.HODL,
                "quote_reward": "100",
                "quote_reward_to_reward_target": "80",
                "quote_reward_to_hodl_address": "20",
                "cow_transfer": "1000",
                "cow_transfer_to_reward_target": "800",
                "cow_transfer_to_hodl_address": "200",
            }
        )
        self.assertEqual(reward, self._hodl_reward())

    def test_hodl_amount_without_address_is_error(self):
        reward = DuneReward.from_csv_row(
            {
                "name": "prod-solver",
                "solver_address": self.SOLVER,
                "reward_target": self.TARGET,
                "solve_reward": "1000",
                "solve_reward_to_reward_address": "800",
                "solve_reward_to_hodl_address": "200",
            }
        )
        report = self._compare([reward], [_cow_t(self.TARGET, 800)])
        self.assertEqual(len(report.errors), 1)
        self.assertIn("no HODL safe address", report.errors[0].message)
