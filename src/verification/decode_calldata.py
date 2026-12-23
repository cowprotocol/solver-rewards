"""Decode Safe multisend calldata (copied from the Safe UI) into transfer/overdraft data.

The solver-payout proposal posts three separate multisend transactions to the Safe
(see ``src.fetch.transfer_file.auto_propose``): a COW-transfer multisend on the mainnet
Safe, a native-token-transfer multisend on the network Safe, and an overdrafts multisend
on the network Safe. Rather than requiring a Safe UI "Transaction export" CSV (which does
not exist for the overdrafts call at all, since it isn't a token transfer), this module
lets the operator paste the raw calldata for each of those three transactions - either as
a bare hex string, or as the JSON transaction object the Safe UI exposes - and decodes it
directly using the same contract ABIs used to build the transactions in the first place.

Note: compare_output_files.py only imports this module lazily, inside functions, so this
never actually cycles at runtime; the module-level import back into it below is still
flagged statically.
"""

# pylint: disable=cyclic-import

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass

from safe_eth.safe.multi_send import MultiSend, MultiSendTx
from web3 import Web3

from src.abis.load import erc20, overdraftsmanager
from src.config import Network, OverdraftConfig
from src.verification.compare_output_files import Transfer

_ERC20 = erc20()
_OVERDRAFTS = overdraftsmanager()

_HEX = re.compile(r"(0[xX])?[0-9a-fA-F]+")


@dataclass(frozen=True)
class OverdraftEntry:
    """A decoded `addOverdraft(solver, amount)` or `overrideBalance(solver, amount)` call."""

    account: str
    wei: int

    @property
    def amount(self) -> float:
        """Overdraft amount in native token units."""
        return self.wei / 10**18


def extract_calldata(raw: str, label: str = "pasted") -> str:
    """Returns the multisend calldata hex string from pasted user input.

    Accepts either a bare hex calldata string (with or without "0x"), or the full
    Safe transaction JSON object (as copied from the Safe UI / tx-service), from
    which the "data" field is extracted. ``label`` names the input in errors.
    """
    raw = raw.strip()
    if not raw:
        raise ValueError(f"No {label} calldata provided")
    if _HEX.fullmatch(raw):
        return raw if raw[:2] in ("0x", "0X") else "0x" + raw
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = None
    if not isinstance(payload, dict):
        raise ValueError(
            f"The {label} input is neither hex calldata nor a Safe transaction JSON "
            f"object; it starts with: {raw[:80]!r}"
        )
    data = payload.get("data")
    if not isinstance(data, str):
        raise ValueError(f"The {label} JSON has no string 'data' field")
    return data


def _decode_erc20_transfer(data: bytes) -> dict | None:
    """The params of an ERC-20 `transfer(recipient, amount)` call, or None for any
    other call."""
    try:
        function, params = _ERC20.decode_function_input(data)
    except ValueError:
        return None
    if function.fn_name != "transfer":
        return None
    return dict(params)


def decode_transfers(
    raw: str,
    token_type: str,
    cow_token_address: str,
    wrapped_native_token_address: str = "",
) -> list[Transfer]:
    """Decodes a pasted COW-transfer or native-transfer multisend into a list of Transfer.

    token_type must be "erc20" (mainnet COW-transfer multisend) or "native"
    (network native-transfer multisend). A prepended WETH-unwrap call (present when
    the Safe's native balance needed topping up) is silently skipped, as it is not
    itself a payout.

    The native-transfer multisend also carries the payouts made in the wrapped native
    token (protocol fee, partner fee tax, and some partner fees) as ERC-20 transfers of
    `wrapped_native_token_address`. They are returned as native transfers with that token
    address (see Transfer.is_wrapped_native). ERC-20 transfers of any other token are
    returned as erc20 transfers of that token, so that they surface as unmatched.
    """
    if token_type not in ("erc20", "native"):
        raise ValueError(f"Unsupported token_type {token_type!r}")

    label = "COW-transfers" if token_type == "erc20" else "native-transfers"
    wrapped = wrapped_native_token_address.lower()
    transfers = []
    for tx in MultiSend.from_transaction_data(extract_calldata(raw, label)):
        if token_type == "native":
            if len(tx.data) == 0 and tx.value > 0:
                transfers.append(
                    Transfer(
                        token_type="native",
                        token_address="",
                        receiver=tx.to.lower(),
                        amount=tx.value / 10**18,
                    )
                )
                continue
            params = _decode_erc20_transfer(tx.data)
            if params is None:
                # an internal call (e.g. WETH withdraw) - not a payout, skip it.
                continue
            token = tx.to.lower()
            transfers.append(
                Transfer(
                    token_type="native" if token == wrapped else "erc20",
                    token_address=token,
                    receiver=params["recipient"].lower(),
                    amount=params["amount"] / 10**18,
                )
            )
        else:
            params = _decode_erc20_transfer(tx.data)
            if params is None:
                continue
            transfers.append(
                Transfer(
                    token_type="erc20",
                    token_address=cow_token_address,
                    receiver=params["recipient"].lower(),
                    amount=params["amount"] / 10**18,
                )
            )
    return transfers


def _decode_overdrafts_calls(
    raw: str, fn_name: str, network: str
) -> list[tuple[MultiSendTx, dict]]:
    """The calls of `fn_name` in a pasted overdrafts multisend, with their params.

    Raises ValueError if a call of the overdrafts contract interface goes to another
    address than the overdrafts contract of `network`.
    """
    contract_address = OverdraftConfig.from_network(
        Network(network)
    ).contract_address.address
    calls = []
    for tx in MultiSend.from_transaction_data(extract_calldata(raw, "overdrafts")):
        try:
            function, params = _OVERDRAFTS.decode_function_input(tx.data)
        except ValueError:
            continue
        if tx.to.lower() != contract_address.lower():
            raise ValueError(
                f"the overdrafts calldata calls {function.fn_name} on {tx.to}, which is "
                f"not the overdrafts contract {contract_address}"
            )
        if function.fn_name == fn_name:
            calls.append((tx, params))
    return calls


def decode_overdrafts(raw: str, network: str) -> list[OverdraftEntry]:
    """Decodes the `addOverdraft` calls of a pasted overdrafts multisend."""
    return [
        OverdraftEntry(account=params["solver"].lower(), wei=params["amount"])
        for _, params in _decode_overdrafts_calls(raw, "addOverdraft", network)
    ]


def decode_overdraft_repayments(
    raw: str, network: str, node_url: str | None, chain_id: int
) -> list[OverdraftEntry]:
    """Decodes the `overrideBalance` calls of a pasted overdrafts multisend.

    The amount of an entry is the repayment: the outstanding overdraft of the solver,
    read from the overdrafts contract through `node_url`, minus the overdraft that the
    call sets.

    Raises ValueError if there are such calls and no node is given.
    """
    calls = _decode_overdrafts_calls(raw, "overrideBalance", network)
    if not calls:
        return []
    if not node_url:
        raise ValueError(
            "the overdrafts calldata sets overdrafts (overrideBalance): pass a node "
            "as --node-url (or NODE_URL) to check them"
        )
    outstanding = fetch_outstanding_overdrafts(
        node_url, network, chain_id, [params["solver"] for _, params in calls]
    )
    return [
        OverdraftEntry(
            account=params["solver"].lower(),
            wei=round(outstanding.get(params["solver"].lower(), 0.0) * 10**18)
            - params["amount"],
        )
        for _, params in calls
    ]


def fetch_outstanding_overdrafts(
    node_url: str, network: str, chain_id: int, solver_addresses: list[str]
) -> dict[str, float]:
    """Outstanding overdraft of each solver in native token units.

    Read from the overdrafts contract of `network`; solvers without an overdraft
    are left out.

    Raises ValueError if the node is not a node of `network` (its chain id is not
    `chain_id`): the contract has the same address on every network.
    """
    web3 = Web3(Web3.HTTPProvider(node_url))
    if web3.eth.chain_id != chain_id:
        raise ValueError(
            f"the node has chain id {web3.eth.chain_id}, but {network} has chain id "
            f"{chain_id}: pass a node of {network} as --node-url (or NODE_URL)"
        )
    contract = overdraftsmanager(
        web3,
        Web3.to_checksum_address(
            OverdraftConfig.from_network(Network(network)).contract_address.address
        ),
    )
    overdrafts = {}
    for address in solver_addresses:
        if not address:
            continue
        balance = contract.functions.solverOverdraftBalance(
            Web3.to_checksum_address(address)
        ).call()
        if balance > 0:
            overdrafts[address.lower()] = balance / 10**18
    return overdrafts


def write_transfers_csv(transfers: list[Transfer], path: str) -> None:
    """Writes a list of Transfer to a combined transfers CSV (as read by load_transfers)."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f, fieldnames=["token_type", "token_address", "receiver", "amount"]
        )
        writer.writeheader()
        for t in transfers:
            writer.writerow(
                {
                    "token_type": t.token_type,
                    "token_address": t.token_address,
                    "receiver": t.receiver,
                    "amount": t.amount,
                }
            )


def write_overdrafts_csv(entries: list[OverdraftEntry], path: str) -> None:
    """Writes a list of OverdraftEntry to a CSV file."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["account", "wei", "amount"])
        writer.writeheader()
        for e in entries:
            writer.writerow({"account": e.account, "wei": e.wei, "amount": e.amount})
