"""Tests for withholding overdrafts from solver payouts."""

from fractions import Fraction

import pandas as pd
import pytest
from dune_client.types import Address
from safe_eth.safe.multi_send import MultiSendOperation
from web3 import Web3

from src.abis.load import overdraftsmanager
from src.config import AccountingConfig, Network
from src.fetch import transfer_file
from src.fetch.payouts import (
    PARTNER_PAYOUTS_COLUMNS,
    SOLVER_PAYOUTS_COLUMNS,
    OverdraftDeduction,
    deduct_overdraft,
    prepare_payouts,
)
from src.models.accounting_period import AccountingPeriod
from src.models.overdraft import Overdraft, OverdraftRepayment
from src.models.token import Token
from src.models.transfer import Transfer
from tests.constants import OVERDRAFTS_CONTRACT_ADDRESS

ETH = 10**18
COW = 10**18
RATE = Fraction(10_000)  # COW per native token
SOLVER = Address("0x0000000000000000000000000000000000000001")
REWARD_TARGET = Address("0x0000000000000000000000000000000000000002")
OTHER_SOLVER = Address("0x0000000000000000000000000000000000000003")
HODL_SAFE = Address("0x0000000000000000000000000000000000000004")
PERIOD = AccountingPeriod("2026-11-24")


@pytest.fixture(name="config")
def fixture_config() -> AccountingConfig:
    return AccountingConfig.from_network(Network.MAINNET)


@pytest.fixture(name="cow")
def fixture_cow(config) -> Token:
    return Token(config.reward_config.reward_token_address, 18)


def solver_row(config, solver=SOLVER, **values) -> dict:
    row = {
        "solver": str(solver),
        "solver_name": "prod-solver",
        "primary_reward_eth": 0,
        "primary_reward_cow": 0,
        "consistency_reward_eth": 0,
        "consistency_reward_cow": 0,
        "quote_reward_cow": 0,
        "protocol_fee_eth": 0,
        "network_fee_eth": 0,
        "slippage_eth": 0,
        "reward_target": str(REWARD_TARGET),
        "buffer_accounting_target": str(solver),
        "reward_token_address": str(config.reward_config.reward_token_address),
        "service_fee": Fraction(0),
        "hodl_safe_address": None,
        "hodl_share": Fraction(0),
    }
    row.update(values)
    return row


def payouts(config, rows, outstanding):
    return prepare_payouts(
        pd.DataFrame(rows, columns=SOLVER_PAYOUTS_COLUMNS).astype(object),
        pd.DataFrame(columns=PARTNER_PAYOUTS_COLUMNS),
        PERIOD,
        config,
        outstanding_overdrafts=outstanding,
        exchange_rate_native_to_cow=RATE,
    )


def amounts(transfers) -> dict:
    """Total amount per (recipient, is_native)."""
    result: dict = {}
    for t in transfers:
        key = (t.recipient, t.token is None)
        result[key] = result.get(key, 0) + t.amount_wei
    return result


def unchanged(transfers: list[Transfer]) -> OverdraftDeduction:
    return OverdraftDeduction(
        transfers, repaid_wei=0, withheld_native_wei=0, withheld_cow_wei=0
    )


# ---------------------------------------------------------------- deduct_overdraft


def test_deduct_from_native_first(config, cow):
    cow_transfer = Transfer(cow, REWARD_TARGET, 5_000 * COW)
    transfers = [cow_transfer, Transfer(None, SOLVER, 1 * ETH)]
    # 0.2 native owed, all taken from the native transfer; the COW transfer is not touched
    result = deduct_overdraft(transfers, 2 * ETH // 10, RATE, config)
    assert result.repaid_wei == result.withheld_native_wei == 2 * ETH // 10
    assert result.withheld_cow_wei == 0
    assert cow_transfer in result.transfers
    assert amounts(result.transfers) == {
        (SOLVER, True): 8 * ETH // 10,
        (REWARD_TARGET, False): 5_000 * COW,
    }


def test_deduct_from_cow_only(config, cow):
    transfers = [Transfer(cow, REWARD_TARGET, 5_000 * COW)]
    # 0.2 native owed = 2000 COW
    result = deduct_overdraft(transfers, 2 * ETH // 10, RATE, config)
    assert (result.repaid_wei, result.withheld_cow_wei) == (2 * ETH // 10, 2_000 * COW)
    assert result.withheld_native_wei == 0
    assert amounts(result.transfers) == {(REWARD_TARGET, False): 3_000 * COW}


def test_deduct_from_cow_after_native(config, cow):
    transfers = [
        Transfer(cow, REWARD_TARGET, 5_000 * COW),
        Transfer(None, SOLVER, 1 * ETH),
    ]
    # 1.2 native owed: the native transfer of 1 and 0.2 native = 2000 COW
    result = deduct_overdraft(transfers, 12 * ETH // 10, RATE, config)
    assert result.repaid_wei == 12 * ETH // 10
    assert (result.withheld_native_wei, result.withheld_cow_wei) == (ETH, 2_000 * COW)
    assert amounts(result.transfers) == {(REWARD_TARGET, False): 3_000 * COW}


def test_deduct_overdraft_larger_than_transfers(config, cow):
    transfers = [
        Transfer(None, SOLVER, 1 * ETH),
        Transfer(cow, REWARD_TARGET, 1_000 * COW),
        Transfer(cow, REWARD_TARGET, 4_000 * COW),
    ]
    result = deduct_overdraft(transfers, 10 * ETH, RATE, config)
    assert result.transfers == []
    assert result.repaid_wei == 15 * ETH // 10
    assert (result.withheld_native_wei, result.withheld_cow_wei) == (ETH, 5_000 * COW)


def test_deduct_rounding_never_repays_more_than_withheld(config, cow):
    rate = Fraction(1 / 0.000123456789)  # as built from the float conversion rate
    transfers = [Transfer(cow, REWARD_TARGET, 1_234_567_890_123_456_789_012)]
    for overdraft in [10**15 + 1, 10**17 + 3, 10**30]:
        result = deduct_overdraft(transfers, overdraft, rate, config)
        repaid, withheld = result.repaid_wei, result.withheld_cow_wei
        assert 0 < repaid <= overdraft
        # The withheld COW covers the repaid amount, up to rounding of 1 atom
        assert withheld / rate >= repaid
        assert (withheld - 1) / rate < repaid + 1
        left = sum(t.amount_wei for t in result.transfers)
        assert left + withheld == transfers[0].amount_wei


def test_deduct_skips_transfers_below_minimum(config, cow):
    min_cow = config.payment_config.min_cow_transfer
    min_native = config.payment_config.min_native_token_transfer
    transfers = [
        Transfer(None, SOLVER, min_native - 1),
        Transfer(cow, REWARD_TARGET, min_cow - 1),
    ]
    assert deduct_overdraft(transfers, 10 * ETH, RATE, config) == unchanged(transfers)


def test_deduct_nothing_from_cow_below_minimum(config, cow):
    min_cow = config.payment_config.min_cow_transfer
    cow_transfer = Transfer(cow, REWARD_TARGET, 5_000 * COW)
    transfers = [Transfer(None, SOLVER, 1 * ETH), cow_transfer]
    # what is left after the native transfer is worth just under the minimum COW
    # transfer: the native transfer is withheld, the COW transfer is not touched
    overdraft = ETH + int((min_cow - 1) / RATE)
    result = deduct_overdraft(transfers, overdraft, RATE, config)
    assert result.transfers == [cow_transfer]
    assert result.repaid_wei == result.withheld_native_wei == ETH
    assert result.withheld_cow_wei == 0


def test_deduct_nothing_below_minimum_repayment(config, cow):
    min_cow = config.payment_config.min_cow_transfer
    transfers = [Transfer(cow, REWARD_TARGET, 5_000 * COW)]
    # an overdraft worth just under the minimum COW transfer is not withheld
    overdraft = int((min_cow - 1) / RATE)
    assert deduct_overdraft(transfers, overdraft, RATE, config) == unchanged(transfers)
    assert deduct_overdraft(transfers, 3, RATE, config) == unchanged(transfers)
    # at the minimum it is
    overdraft = int(min_cow / RATE)
    result = deduct_overdraft(transfers, overdraft, RATE, config)
    assert (result.repaid_wei, result.withheld_cow_wei) == (overdraft, min_cow)
    assert amounts(result.transfers) == {(REWARD_TARGET, False): 5_000 * COW - min_cow}


def test_deduct_nothing_owed(config, cow):
    transfers = [Transfer(cow, REWARD_TARGET, 5_000 * COW)]
    assert deduct_overdraft(transfers, 0, RATE, config) == unchanged(transfers)


# ---------------------------------------------------------------- prepare_payouts


def test_no_overdraft_is_unchanged(config):
    row = solver_row(
        config,
        primary_reward_eth=ETH,
        primary_reward_cow=10_000 * COW,
        slippage_eth=ETH,
    )
    result = payouts(config, [row], {})
    assert result.overdrafts == [] and result.overdraft_repayments == []
    assert amounts(result.transfers) == {
        (SOLVER, True): ETH,
        (REWARD_TARGET, False): 10_000 * COW,
    }


def test_outstanding_overdraft_fully_repaid(config):
    row = solver_row(
        config,
        primary_reward_eth=ETH,
        primary_reward_cow=10_000 * COW,
        quote_reward_cow=1_000 * COW,
        slippage_eth=ETH // 2,
    )
    # owes 0.3 native, taken from the native transfer of 0.5; COW rewards unchanged
    result = payouts(config, [row], {SOLVER: 3 * ETH // 10})
    assert result.overdrafts == []
    assert amounts(result.transfers) == {
        (SOLVER, True): 2 * ETH // 10,
        (REWARD_TARGET, False): 11_000 * COW,
    }
    (repayment,) = result.overdraft_repayments
    assert repayment.account == SOLVER
    assert repayment.wei == repayment.withheld_native_wei == 3 * ETH // 10
    assert repayment.withheld_cow_wei == 0


def test_outstanding_overdraft_repaid_from_native_and_cow(config):
    row = solver_row(
        config,
        primary_reward_eth=ETH,
        primary_reward_cow=10_000 * COW,
        quote_reward_cow=1_000 * COW,
        slippage_eth=ETH // 2,
    )
    # owes 1 native: the native transfer of 0.5 and 5000 COW of the 11000 COW rewards
    result = payouts(config, [row], {SOLVER: ETH})
    assert result.overdrafts == []
    assert amounts(result.transfers) == {(REWARD_TARGET, False): 6_000 * COW}
    (repayment,) = result.overdraft_repayments
    assert repayment.wei == ETH
    assert repayment.withheld_native_wei == ETH // 2
    assert repayment.withheld_cow_wei == 5_000 * COW


def test_outstanding_overdraft_partially_repaid(config):
    row = solver_row(config, quote_reward_cow=1_000 * COW, slippage_eth=ETH)
    result = payouts(config, [row], {SOLVER: 2 * ETH})
    assert result.transfers == []
    assert result.overdrafts == []
    (repayment,) = result.overdraft_repayments
    # the native transfer of 1 and 1000 COW worth 0.1 native; 0.9 stay outstanding
    # in the contract
    assert repayment.wei == 11 * ETH // 10


def hodl_row(config) -> dict:
    return solver_row(
        config,
        primary_reward_eth=ETH,
        primary_reward_cow=10_000 * COW,
        quote_reward_cow=1_000 * COW,
        slippage_eth=ETH // 2,
        hodl_safe_address=str(HODL_SAFE),
        hodl_share=Fraction(20, 100),
    )


def test_overdraft_is_withheld_from_the_reward_target_first(config):
    # owes 1 native: the native transfer of 0.5 and 5000 COW, all taken from the 8800
    # COW of the reward target; the HODL safe keeps 20% of the 11000 COW
    result = payouts(config, [hodl_row(config)], {SOLVER: ETH})
    assert amounts(result.transfers) == {
        (REWARD_TARGET, False): 3_800 * COW,
        (HODL_SAFE, False): 2_200 * COW,
    }
    (repayment,) = result.overdraft_repayments
    assert repayment.wei == ETH
    assert repayment.withheld_native_wei == ETH // 2
    assert repayment.withheld_cow_wei == 5_000 * COW


def test_overdraft_larger_than_reward_target_transfers_reduces_hodl(config):
    # owes 1.45 native: the native transfer of 0.5 and 9500 COW, the 8800 COW of the
    # reward target and 700 COW of the 2200 COW of the HODL safe
    result = payouts(config, [hodl_row(config)], {SOLVER: 145 * ETH // 100})
    assert amounts(result.transfers) == {(HODL_SAFE, False): 1_500 * COW}
    (repayment,) = result.overdraft_repayments
    assert repayment.wei == 145 * ETH // 100
    assert repayment.withheld_native_wei == ETH // 2
    assert repayment.withheld_cow_wei == 9_500 * COW


def test_hodl_split_without_overdraft_is_unchanged(config):
    row = solver_row(
        config,
        primary_reward_eth=ETH,
        primary_reward_cow=10_000 * COW,
        slippage_eth=ETH,
        hodl_safe_address=str(HODL_SAFE),
        hodl_share=Fraction(20, 100),
    )
    result = payouts(config, [row], {})
    assert amounts(result.transfers) == {
        (SOLVER, True): ETH,
        (REWARD_TARGET, False): 8_000 * COW,
        (HODL_SAFE, False): 2_000 * COW,
    }


def test_only_the_solver_with_overdraft_is_affected(config):
    rows = [
        solver_row(config, quote_reward_cow=1_000 * COW),
        solver_row(config, solver=OTHER_SOLVER, quote_reward_cow=1_000 * COW),
    ]
    # both solvers share a reward target; only one of them has an overdraft
    result = payouts(config, rows, {SOLVER: ETH})
    assert amounts(result.transfers) == {(REWARD_TARGET, False): 1_000 * COW}
    assert [r.account for r in result.overdraft_repayments] == [SOLVER]


def test_new_overdraft_reduced_by_quote_reward(config):
    # slippage of -1 native this period, and a quote reward worth 0.1 native
    row = solver_row(config, slippage_eth=-ETH, quote_reward_cow=1_000 * COW)
    result = payouts(config, [row], {})
    assert result.transfers == [] and result.overdraft_repayments == []
    (overdraft,) = result.overdrafts
    assert overdraft.account == SOLVER
    assert overdraft.wei == 9 * ETH // 10


def test_new_overdraft_covered_by_quote_reward(config):
    row = solver_row(config, slippage_eth=-ETH // 10, quote_reward_cow=3_000 * COW)
    # also owes 0.1 from before: 0.2 in total = 2000 COW, of which 0.1 is repaid
    # to the contract; the new overdraft never has to be added
    result = payouts(config, [row], {SOLVER: ETH // 10})
    assert result.overdrafts == []
    assert amounts(result.transfers) == {(REWARD_TARGET, False): 1_000 * COW}
    (repayment,) = result.overdraft_repayments
    assert repayment.wei == ETH // 10


def test_new_overdraft_without_transfers(config):
    row = solver_row(config, slippage_eth=-ETH)
    result = payouts(config, [row], {SOLVER: 2 * ETH})
    assert result.transfers == [] and result.overdraft_repayments == []
    (overdraft,) = result.overdrafts
    assert overdraft.wei == ETH  # only this period is added to the contract


def test_dust_overdraft_is_not_repaid(config):
    row = solver_row(config, quote_reward_cow=1_000 * COW)
    result = payouts(config, [row], {SOLVER: 3})  # 3 wei outstanding
    assert result.overdrafts == [] and result.overdraft_repayments == []
    assert amounts(result.transfers) == {(REWARD_TARGET, False): 1_000 * COW}


def test_repayment_never_exceeds_outstanding_overdraft(config):
    row = solver_row(
        config,
        primary_reward_eth=ETH,
        primary_reward_cow=10_000 * COW,
        slippage_eth=ETH,
    )
    for outstanding in [ETH // 1000, ETH // 3, ETH, 3 * ETH]:
        result = payouts(config, [row], {SOLVER: outstanding})
        (repayment,) = result.overdraft_repayments
        assert 0 < repayment.wei <= outstanding


# ---------------------------------------------------------------- transactions


def test_repayment_as_multisend_tx(monkeypatch):
    monkeypatch.setenv("NETWORK", "mainnet")
    repayment = OverdraftRepayment(
        PERIOD,
        SOLVER,
        "prod-solver",
        wei=123,
        withheld_native_wei=0,
        withheld_cow_wei=0,
    )
    tx = repayment.as_multisend_tx()
    assert tx.operation == MultiSendOperation.CALL
    assert tx.to == Web3.to_checksum_address(OVERDRAFTS_CONTRACT_ADDRESS)
    assert tx.value == 123
    function, params = overdraftsmanager().decode_function_input(tx.data)
    assert function.fn_name == "payOverdraft"
    assert params == {"solver": Web3.to_checksum_address(SOLVER.address)}


def test_native_reserve_for_repayments(config, monkeypatch):
    repayments = [
        OverdraftRepayment(
            PERIOD, SOLVER, "a", wei=5 * ETH, withheld_native_wei=0, withheld_cow_wei=0
        ),
        OverdraftRepayment(
            PERIOD,
            OTHER_SOLVER,
            "b",
            wei=2 * ETH,
            withheld_native_wei=0,
            withheld_cow_wei=0,
        ),
    ]
    reserve = transfer_file.native_reserve_for_repayments
    assert reserve([], config) == 0

    # repayments come back to the payment safe: the largest one has to be available
    payment_safe = Address(config.payment_config.payment_safe_address_native)
    monkeypatch.setattr(
        transfer_file, "fetch_overdraft_payouts_safe", lambda _: payment_safe
    )
    assert reserve(repayments, config) == 5 * ETH

    # repayments go elsewhere: all of them are needed
    monkeypatch.setattr(
        transfer_file, "fetch_overdraft_payouts_safe", lambda _: OTHER_SOLVER
    )
    assert reserve(repayments, config) == 7 * ETH


def test_manual_propose_writes_overdraft_calls(config, monkeypatch):
    written = {}

    class FakeFileIO:
        def __init__(self, _path):
            pass

        def write_csv(self, data, name):
            written[name] = data

    monkeypatch.setattr(transfer_file, "FileIO", FakeFileIO)
    transfer_file.manual_propose(
        transfers_cow=[],
        transfers_native=[],
        overdrafts=[Overdraft(PERIOD, SOLVER, "a", wei=3 * ETH)],
        overdraft_repayments=[
            OverdraftRepayment(
                PERIOD,
                OTHER_SOLVER,
                "b",
                wei=2 * ETH,
                withheld_native_wei=0,
                withheld_cow_wei=0,
            )
        ],
        period=PERIOD,
        config=config,
    )
    assert written[f"overdrafts-mainnet-{PERIOD}.csv"] == [
        {"function": "addOverdraft", "solver": SOLVER.address, "amount_wei": 3 * ETH},
        {
            "function": "payOverdraft",
            "solver": OTHER_SOLVER.address,
            "amount_wei": 2 * ETH,
        },
    ]
