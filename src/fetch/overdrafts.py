"""Read solver overdrafts from the overdrafts management contract."""

from __future__ import annotations

from dune_client.types import Address
from web3 import Web3
from web3.contract import Contract

from src.abis.load import overdraftsmanager
from src.config import AccountingConfig
from src.logger import set_log

log = set_log(__name__)


def _overdrafts_contract(config: AccountingConfig) -> Contract:
    """The overdrafts contract of the network of `config`, bound to the node at NODE_URL."""
    node_url = config.node_config.node_url
    if not node_url:
        raise ValueError("NODE_URL must be set to read from the overdrafts contract.")
    contract = overdraftsmanager(
        Web3(Web3.HTTPProvider(node_url)),
        Web3.to_checksum_address(config.overdraft_config.contract_address.address),
    )
    assert isinstance(contract, Contract)
    return contract


def fetch_outstanding_overdrafts(
    solvers: list[Address], config: AccountingConfig
) -> dict[Address, int]:
    """Outstanding overdraft of each solver, in wei of the native token.

    Solvers without an overdraft are left out.
    """
    contract = _overdrafts_contract(config)
    overdrafts: dict[Address, int] = {}
    for solver in solvers:
        balance = int(
            contract.functions.solverOverdraftBalance(
                Web3.to_checksum_address(solver.address)
            ).call()
        )
        if balance > 0:
            overdrafts[solver] = balance
    log.info(f"Found outstanding overdrafts for {len(overdrafts)} solver(s).")
    return overdrafts


def fetch_overdraft_payouts_safe(config: AccountingConfig) -> Address:
    """The address the overdrafts contract forwards overdraft repayments to."""
    contract = _overdrafts_contract(config)
    return Address(contract.functions.PayoutsSafeAddress().call())
