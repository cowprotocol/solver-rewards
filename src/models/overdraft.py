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

    `overdraft_wei` is the overdraft of the solver in the overdrafts contract,
    `payment_wei` the part of it that is repaid.
    """

    period: AccountingPeriod
    account: Address
    name: str
    overdraft_wei: int
    payment_wei: int

    @property
    def new_overdraft_wei(self) -> int:
        """Overdraft of the solver after the repayment"""
        return self.overdraft_wei - self.payment_wei

    @property
    def eth(self) -> float:
        """Returns the payment in units"""
        return self.payment_wei / 10**18

    def as_multisend_tx(self) -> MultiSendTx:
        """Converts OverdraftRepayment into encoded MultiSendTx bytes.

        `overrideBalance` sets the overdraft of the solver to the amount given. No
        native token is sent.
        """
        return MultiSendTx(
            operation=MultiSendOperation.CALL,
            to=_overdrafts_contract_address(),
            value=0,
            data=OVERDRAFTS_CONTRACT.encode_abi(
                abi_element_identifier="overrideBalance",
                args=[
                    Web3.to_checksum_address(self.account.address),
                    self.new_overdraft_wei,
                ],
            ),
        )

    def __str__(self) -> str:
        return (
            f"OverdraftRepayment(solver={self.account} ({self.name}),"
            f"period={self.period},repaid={self.eth} native token units)"
        )
