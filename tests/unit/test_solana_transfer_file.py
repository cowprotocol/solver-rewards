import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.config import Network, PaymentConfig
from src.fetch.solana_transfer_file import load_cow_proposer

SAFE_ADDRESS = "0xA03be496e67Ec29bC62F01a428683D7F9c204930"


@pytest.fixture(name="cow_proposer_env")
def fixture_cow_proposer_env(monkeypatch):
    monkeypatch.setenv("PAYOUTS_SAFE_ADDRESS_MAINNET", SAFE_ADDRESS)
    monkeypatch.setenv("NODE_URL_MAINNET", "http://localhost:8545")
    monkeypatch.setenv("PROPOSER_PK", "0x01")
    monkeypatch.delenv("PAYOUTS_SAFE_ADDRESS", raising=False)


def test_help_with_solana_network():
    """NETWORK=solana is not an EVM network, but must not break the Solana script"""
    result = subprocess.run(
        [sys.executable, "-m", "src.fetch.solana_transfer_file", "--help"],
        cwd=Path(__file__).parents[2],
        env={**os.environ, "NETWORK": "solana"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "--post-tx" in result.stdout


@pytest.mark.usefixtures("cow_proposer_env")
def test_cow_proposer_does_not_need_native_safe():
    proposer = load_cow_proposer()
    assert proposer.payment_config.payment_safe_address_cow == SAFE_ADDRESS


@pytest.mark.usefixtures("cow_proposer_env")
def test_native_safe_is_required_on_other_networks():
    with pytest.raises(ValueError):
        PaymentConfig.from_network(Network.GNOSIS)


@pytest.mark.usefixtures("cow_proposer_env")
@pytest.mark.parametrize("variable", ["NODE_URL_MAINNET", "PROPOSER_PK"])
def test_cow_proposer_missing_variable(monkeypatch, variable):
    monkeypatch.setenv(variable, "")
    with pytest.raises(ValueError, match=variable):
        load_cow_proposer()
