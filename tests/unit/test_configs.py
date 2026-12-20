import subprocess
import sys
import unittest
from pathlib import Path

from dune_client.types import Address
from eth_typing import HexStr
from safe_eth.safe.multi_send import MultiSendTx, MultiSendOperation
import pytest
from web3 import Web3

from src import networks
from src.config import OverdraftConfig, Network, PaymentConfig
from src.verification import compare_output_files
from tests.constants import (
    ALL_NETWORKS,
    OVERDRAFTS_CONTRACT_ADDRESS,
)


@pytest.mark.parametrize("network", ALL_NETWORKS)
def test_config_serializes(network, monkeypatch):
    network = Network(network)
    overdraft_config = OverdraftConfig.from_network(network)
    match network:
        case (
            Network.MAINNET
            | Network.GNOSIS
            | Network.ARBITRUM_ONE
            | Network.BASE
            | Network.AVALANCHE
            | Network.POLYGON
            | Network.BNB
            | Network.PLASMA
            | Network.INK
            | Network.ROBINHOOD
        ):
            assert overdraft_config.contract_address == Address(
                OVERDRAFTS_CONTRACT_ADDRESS
            )


ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"
REPO_ROOT = Path(__file__).resolve().parents[2]


def test_verification_script_knows_every_network():
    assert sorted(compare_output_files.NETWORKS) == sorted(ALL_NETWORKS)
    assert sorted(compare_output_files.NETWORKS) == sorted(n.value for n in Network)
    assert sorted(compare_output_files.WRAPPED_NATIVE_TOKEN_ADDRESSES) == sorted(
        ALL_NETWORKS
    )
    assert set(networks.WRAPPED_NATIVE_TOKEN_ADDRESSES) == set(Network)


@pytest.mark.parametrize("network", ALL_NETWORKS)
def test_verification_script_uses_payment_config_values(network, monkeypatch):
    """The verification script and the payout script agree on the wrapped native token and
    on the minimum COW and native transfers of every network (issue #630)."""
    monkeypatch.setenv("PAYOUTS_SAFE_ADDRESS_MAINNET", ZERO_ADDRESS)
    monkeypatch.setenv("PAYOUTS_SAFE_ADDRESS", ZERO_ADDRESS)
    payment_config = PaymentConfig.from_network(Network(network))

    assert (
        compare_output_files.WRAPPED_NATIVE_TOKEN_ADDRESSES[network]
        == payment_config.wrapped_native_token_address.lower()
    )
    # the payout script counts in atoms, the verification script in whole tokens
    assert compare_output_files.MIN_COW_TRANSFER * 10**18 == (
        payment_config.min_cow_transfer
    )
    assert compare_output_files.MIN_NATIVE_TRANSFER * 10**18 == (
        payment_config.min_native_token_transfer
    )


def test_verification_script_imports_without_environment():
    """A plain CSV comparison must not need NODE_URL, a payout safe or any other variable:
    with an empty environment the script imports, and importing it loads neither src.config
    nor the packages src.config needs."""
    code = (
        "import sys\n"
        "from src.verification import compare_output_files as script\n"
        "loaded = sorted({'src.config', 'web3', 'dotenv', 'safe_eth'} & set(sys.modules))\n"
        "assert not loaded, loaded\n"
        "print(len(script.NETWORKS), script.MIN_COW_TRANSFER, script.MIN_NATIVE_TRANSFER)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env={},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["10", "1.0", "1e-12"]
