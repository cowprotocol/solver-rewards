"""Overdraft Class"""

from __future__ import annotations

import os
from dataclasses import dataclass

from dune_client.types import Address
from eth_typing.evm import ChecksumAddress
from safe_eth.safe.multi_send import MultiSendOperation, MultiSendTx
from web3 import Web3
from src.abis.load import overdraftsmanager
from src.models.accounting_period import AccountingPeriod
from src.config import OverdraftConfig, Network

OVERDRAFTS_CONTRACT = overdraftsmanager()


def _overdrafts_contract_address() -> ChecksumAddress:
    """Address of the overdrafts contract on the network set in NETWORK."""
    config = OverdraftConfig.from_network(Network(os.getenv("NETWORK")))
    return Web3.to_checksum_address(config.contract_address.address)


@dataclass
class Overdraft:
    """
    Contains the data for a solver's overdraft;
    Namely, overdraft = |transfer - negative slippage| when the difference is negative
    """

    period: AccountingPeriod
    account: Address
    name: str
    wei: int

    @property
    def eth(self) -> float:
        """Returns amount in units"""
        return self.wei / 10**18

    def as_multisend_tx(self) -> MultiSendTx:
        """Converts Overdraft into encoded MultiSendTx bytes"""
        return MultiSendTx(
            operation=MultiSendOperation.CALL,
            to=_overdrafts_contract_address(),
            value=0,
            data=OVERDRAFTS_CONTRACT.encode_abi(
                abi_element_identifier="addOverdraft",
                args=[Web3.to_checksum_address(self.account.address), self.wei],
            ),
        )

    def __str__(self) -> str:
        return (
            f"Overdraft(solver={self.account} ({self.name}),"
            f"period={self.period},owed={self.eth} native token units)"
        )


@dataclass
class OverdraftRepayment:
    """
    Repayment of a solver's overdraft, withheld from the solver's transfers.

    `wei` is the amount by which the overdraft in the overdrafts contract is reduced.
    `withheld_native_wei` is the amount of the native token and `withheld_cow_wei` the
    amount of COW withheld from the transfers of the solver.
    """

    period: AccountingPeriod
    account: Address
    name: str
    wei: int
    withheld_native_wei: int
    withheld_cow_wei: int

    @property
    def withheld_native(self) -> float:
        """Returns the withheld native token in units"""
        return self.withheld_native_wei / 10**18

    @property
    def withheld_cow(self) -> float:
        """Returns the withheld COW in units"""
        return self.withheld_cow_wei / 10**18

    @property
    def eth(self) -> float:
        """Returns amount in units"""
        return self.wei / 10**18

    def as_multisend_tx(self) -> MultiSendTx:
        """Converts OverdraftRepayment into encoded MultiSendTx bytes.

        `payOverdraft` reduces the overdraft of the solver by the value sent. It reverts
        if the value is larger than the overdraft of the solver.
        """
        return MultiSendTx(
            operation=MultiSendOperation.CALL,
            to=_overdrafts_contract_address(),
            value=self.wei,
            data=OVERDRAFTS_CONTRACT.encode_abi(
                abi_element_identifier="payOverdraft",
                args=[Web3.to_checksum_address(self.account.address)],
            ),
        )

    def __str__(self) -> str:
        return (
            f"OverdraftRepayment(solver={self.account} ({self.name}),"
            f"period={self.period},repaid={self.eth} native token units,"
            f"withheld={self.withheld_native} native token units and "
            f"{self.withheld_cow} COW)"
        )
