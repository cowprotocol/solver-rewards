"""Service fees reported in the solver payment breakdown."""

from fractions import Fraction

import pandas as pd
import pytest

from src.config import AccountingConfig, Network
from src.fetch.payouts import PARTNER_PAYOUTS_COLUMNS, summarize_payments
from src.utils.print_store import Category, PrintStore

COW = 10**18
FEE = Fraction(1, 10)


@pytest.mark.parametrize(
    "rewards, expected",
    [
        pytest.param([(100, 20, 30, FEE)], "15.0000", id="all-rewards"),
        pytest.param([(-100, 20, 30, FEE)], "3.0000", id="penalty-with-quotes"),
        pytest.param([(-20, 50, 0, FEE)], "3.0000", id="net-competition-reward"),
        pytest.param([(-20, 20, 0, FEE)], "0.0000", id="break-even"),
        pytest.param(
            [(100, 0, 0, FEE), (-50, 0, 0, FEE), (100, 0, 10, Fraction(0))],
            "10.0000",
            id="no-netting-between-solvers",
        ),
    ],
)
def test_service_fee_summary(monkeypatch, rewards, expected):
    """A penalty cannot offset fees on quotes or another solver's rewards."""
    log = PrintStore()
    monkeypatch.setattr("src.fetch.payouts.log_saver", log)
    solvers = pd.DataFrame(
        [
            {
                "primary_reward_cow": primary * COW,
                "consistency_reward_cow": consistency * COW,
                "quote_reward_cow": quote * COW,
                "service_fee": fee,
                "protocol_fee_eth": 0,
                "slippage_eth": 0,
                "network_fee_eth": 0,
            }
            for primary, consistency, quote, fee in rewards
        ],
        dtype=object,
    )
    summarize_payments(
        solvers,
        pd.DataFrame(columns=PARTNER_PAYOUTS_COLUMNS),
        Fraction(1),
        AccountingConfig.from_network(Network.MAINNET),
    )
    assert (
        f"CoW DAO Service Fees: {expected}"
        in log.get_value(Category.TOTALS).splitlines()
    )
