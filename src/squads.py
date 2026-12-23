"""Proposing transactions to a Squads v4 multisig on Solana.

This is the Solana counterpart of `src/multisend.py`. There is no Python SDK for Squads, so
the (small) subset of the Squads v4 program needed to propose SOL transfers is implemented
here. The transfers are proposed the way the Squads app proposes sends to several recipients
(so that it shows them as such): as a batch containing one transaction with all transfers.

1. `batch_create`: creates the batch as the next transaction of the multisig.
2. `proposal_create`: opens a draft proposal for the batch.
3. `batch_add_transaction`: adds the transaction (a message executed by the vault) to the
   batch, which is only possible while the proposal is a draft.
4. `proposal_activate`: activates the proposal, so members can vote on it in the Squads UI.

All four instructions are sent in a single Solana transaction, so either all of them succeed
or none. It is signed and paid for by the proposer, which has to be a member of the multisig
with the `Initiate` permission. It does not vote on the proposal, analogous to the proposer
(delegate) of the EVM Safes. Once approved, the batch is executed in a single transaction.

References:
- program: https://github.com/Squads-Protocol/v4/tree/main/programs/squads_multisig_program
- message serialization: `src/utils/small_vec.rs` and `src/instructions/batch_add_transaction.rs`
"""

from __future__ import annotations

import base64
import hashlib
import struct
import time
from dataclasses import dataclass
from typing import Any

import requests
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import ID as SYSTEM_PROGRAM_ID
from solders.system_program import TransferParams, transfer
from solders.transaction import Transaction

from src.logger import set_log

log = set_log(__name__)

SQUADS_PROGRAM_ID = Pubkey.from_string("SQDS4ep65T869zMMBKyuUq6aD6EgTu8psMjkvj52pCf")

# Maximal size of a serialized Solana transaction (IPv6 MTU minus headers)
MAX_TRANSACTION_SIZE = 1232

PERMISSION_INITIATE = 1
PERMISSION_VOTE = 2
PERMISSION_EXECUTE = 4


def anchor_discriminator(name: str, namespace: str = "global") -> bytes:
    """8 byte discriminator Anchor uses for instructions ("global") and accounts ("account")"""
    return hashlib.sha256(f"{namespace}:{name}".encode()).digest()[:8]


def vault_pda(multisig: Pubkey, vault_index: int) -> Pubkey:
    """Address of the vault (the account holding the funds) of the multisig"""
    return Pubkey.find_program_address(
        [b"multisig", bytes(multisig), b"vault", bytes([vault_index])],
        SQUADS_PROGRAM_ID,
    )[0]


def transaction_pda(multisig: Pubkey, transaction_index: int) -> Pubkey:
    """Address of the transaction account with the given index"""
    return Pubkey.find_program_address(
        [
            b"multisig",
            bytes(multisig),
            b"transaction",
            struct.pack("<Q", transaction_index),
        ],
        SQUADS_PROGRAM_ID,
    )[0]


def proposal_pda(multisig: Pubkey, transaction_index: int) -> Pubkey:
    """Address of the proposal account of the transaction with the given index"""
    return Pubkey.find_program_address(
        [
            b"multisig",
            bytes(multisig),
            b"transaction",
            struct.pack("<Q", transaction_index),
            b"proposal",
        ],
        SQUADS_PROGRAM_ID,
    )[0]


def batch_transaction_pda(
    multisig: Pubkey, batch_index: int, transaction_index: int
) -> Pubkey:
    """Address of the transaction with the given index (starting at 1) within a batch"""
    return Pubkey.find_program_address(
        [
            b"multisig",
            bytes(multisig),
            b"transaction",
            struct.pack("<Q", batch_index),
            b"batch_transaction",
            struct.pack("<I", transaction_index),
        ],
        SQUADS_PROGRAM_ID,
    )[0]


@dataclass(frozen=True)
class MultisigMember:
    """Member of a Squads multisig with its permission bit mask"""

    key: Pubkey
    permissions: int

    def has_permission(self, permission: int) -> bool:
        """Whether the member has the given permission (see PERMISSION_*)"""
        return self.permissions & permission == permission


@dataclass(frozen=True)
class MultisigAccount:
    """The fields of the on-chain `Multisig` account relevant for proposing"""

    threshold: int
    transaction_index: int
    members: list[MultisigMember]

    @staticmethod
    def decode(data: bytes) -> MultisigAccount:
        """Decodes the borsh serialized `Multisig` account.

        Layout: discriminator (8), create_key (32), config_authority (32), threshold (u16),
        time_lock (u32), transaction_index (u64), stale_transaction_index (u64),
        rent_collector (Option<Pubkey>), bump (u8), members (Vec<Member>)
        """
        if data[:8] != anchor_discriminator("Multisig", namespace="account"):
            raise ValueError("Account is not a Squads v4 multisig")
        offset = 8 + 32 + 32
        threshold, _time_lock, transaction_index, _stale_index = struct.unpack_from(
            "<HIQQ", data, offset
        )
        offset += 2 + 4 + 8 + 8
        offset += 1 + (32 if data[offset] == 1 else 0)  # rent_collector
        offset += 1  # bump
        (num_members,) = struct.unpack_from("<I", data, offset)
        offset += 4
        members = []
        for _ in range(num_members):
            key = Pubkey.from_bytes(data[offset : offset + 32])
            members.append(MultisigMember(key=key, permissions=data[offset + 32]))
            offset += 33
        return MultisigAccount(
            threshold=threshold, transaction_index=transaction_index, members=members
        )

    def member(self, key: Pubkey) -> MultisigMember | None:
        """Returns the member with the given key, if any"""
        return next((m for m in self.members if m.key == key), None)


def compile_vault_transaction_message(  # pylint: disable=too-many-locals
    vault: Pubkey, instructions: list[Instruction]
) -> bytes:
    """Compiles instructions executed by the vault into Squads' `TransactionMessage`.

    The format is similar to a legacy Solana message, but uses Squads' `SmallVec`
    encoding: lengths are prefixed by a u8 (u16 for instruction data) instead of a
    compact-u16, and there is neither a header nor a recent blockhash.
    """
    # account key -> (is_signer, is_writable), in order of first appearance, vault first
    keys: dict[Pubkey, tuple[bool, bool]] = {vault: (True, True)}

    def add(key: Pubkey, is_signer: bool, is_writable: bool) -> None:
        signer, writable = keys.get(key, (False, False))
        keys[key] = (signer or is_signer, writable or is_writable)

    for ix in instructions:
        add(ix.program_id, False, False)
        for meta in ix.accounts:
            add(meta.pubkey, meta.is_signer, meta.is_writable)

    signers = [k for k, (s, _) in keys.items() if s]
    if signers != [vault]:
        raise ValueError(f"Only the vault can sign vault transactions, got {signers}")

    def group(signer: bool, writable: bool) -> list[Pubkey]:
        return [k for k, flags in keys.items() if flags == (signer, writable)]

    writable_signers = group(True, True)
    readonly_signers = group(True, False)
    writable_non_signers = group(False, True)
    readonly_non_signers = group(False, False)
    account_keys = (
        writable_signers
        + readonly_signers
        + writable_non_signers
        + readonly_non_signers
    )
    index = {key: i for i, key in enumerate(account_keys)}
    if len(account_keys) > 255 or len(instructions) > 255:
        raise ValueError("Too many accounts or instructions for a vault transaction")

    out = bytearray(
        [
            len(writable_signers) + len(readonly_signers),
            len(writable_signers),
            len(writable_non_signers),
            len(account_keys),
        ]
    )
    for key in account_keys:
        out += bytes(key)
    out.append(len(instructions))
    for ix in instructions:
        out.append(index[ix.program_id])
        out.append(len(ix.accounts))
        out += bytes(index[meta.pubkey] for meta in ix.accounts)
        out += struct.pack("<H", len(ix.data))
        out += bytes(ix.data)
    out.append(0)  # no address lookup tables
    return bytes(out)


def _borsh_option_string(value: str | None) -> bytes:
    if value is None:
        return b"\x00"
    encoded = value.encode()
    return b"\x01" + struct.pack("<I", len(encoded)) + encoded


def batch_create_ix(
    multisig: Pubkey,
    creator: Pubkey,
    batch_index: int,
    vault_index: int,
    memo: str | None,
) -> Instruction:
    """`batch_create` instruction of the Squads v4 program"""
    data = (
        anchor_discriminator("batch_create")
        + bytes([vault_index])
        + _borsh_option_string(memo)
    )
    accounts = [
        AccountMeta(multisig, is_signer=False, is_writable=True),
        AccountMeta(
            transaction_pda(multisig, batch_index), is_signer=False, is_writable=True
        ),
        AccountMeta(creator, is_signer=True, is_writable=False),
        AccountMeta(creator, is_signer=True, is_writable=True),  # rent payer
        AccountMeta(SYSTEM_PROGRAM_ID, is_signer=False, is_writable=False),
    ]
    return Instruction(SQUADS_PROGRAM_ID, data, accounts)


def proposal_create_ix(
    multisig: Pubkey, creator: Pubkey, transaction_index: int, draft: bool
) -> Instruction:
    """`proposal_create` instruction of the Squads v4 program"""
    data = (
        anchor_discriminator("proposal_create")
        + struct.pack("<Q", transaction_index)
        + bytes([draft])
    )
    accounts = [
        AccountMeta(multisig, is_signer=False, is_writable=False),
        AccountMeta(
            proposal_pda(multisig, transaction_index),
            is_signer=False,
            is_writable=True,
        ),
        AccountMeta(creator, is_signer=True, is_writable=False),
        AccountMeta(creator, is_signer=True, is_writable=True),  # rent payer
        AccountMeta(SYSTEM_PROGRAM_ID, is_signer=False, is_writable=False),
    ]
    return Instruction(SQUADS_PROGRAM_ID, data, accounts)


def batch_add_transaction_ix(
    multisig: Pubkey, member: Pubkey, batch_index: int, message: bytes
) -> Instruction:
    """`batch_add_transaction` instruction of the Squads v4 program.

    Adds the first transaction to an empty batch; only the creator of the batch can add
    transactions, and only while its proposal is a draft.
    """
    data = (
        anchor_discriminator("batch_add_transaction")
        + b"\x00"  # no ephemeral signers
        + struct.pack("<I", len(message))
        + message
    )
    accounts = [
        AccountMeta(multisig, is_signer=False, is_writable=False),
        AccountMeta(
            proposal_pda(multisig, batch_index), is_signer=False, is_writable=False
        ),
        AccountMeta(
            transaction_pda(multisig, batch_index), is_signer=False, is_writable=True
        ),
        AccountMeta(
            batch_transaction_pda(multisig, batch_index, 1),
            is_signer=False,
            is_writable=True,
        ),
        AccountMeta(member, is_signer=True, is_writable=False),
        AccountMeta(member, is_signer=True, is_writable=True),  # rent payer
        AccountMeta(SYSTEM_PROGRAM_ID, is_signer=False, is_writable=False),
    ]
    return Instruction(SQUADS_PROGRAM_ID, data, accounts)


def proposal_activate_ix(
    multisig: Pubkey, member: Pubkey, transaction_index: int
) -> Instruction:
    """`proposal_activate` instruction of the Squads v4 program (draft -> active)"""
    accounts = [
        AccountMeta(multisig, is_signer=False, is_writable=False),
        AccountMeta(member, is_signer=True, is_writable=True),
        AccountMeta(
            proposal_pda(multisig, transaction_index),
            is_signer=False,
            is_writable=True,
        ),
    ]
    return Instruction(
        SQUADS_PROGRAM_ID, anchor_discriminator("proposal_activate"), accounts
    )


def batch_proposal_instructions(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    multisig: Pubkey,
    proposer: Pubkey,
    batch_index: int,
    vault_index: int,
    message: bytes,
    memo: str | None,
) -> list[Instruction]:
    """Instructions creating a batch with one transaction and an active proposal for it"""
    return [
        batch_create_ix(multisig, proposer, batch_index, vault_index, memo),
        proposal_create_ix(multisig, proposer, batch_index, draft=True),
        batch_add_transaction_ix(multisig, proposer, batch_index, message),
        proposal_activate_ix(multisig, proposer, batch_index),
    ]


def sol_transfer_ix(vault: Pubkey, recipient: Pubkey, lamports: int) -> Instruction:
    """System program transfer of `lamports` from the vault to `recipient`"""
    return transfer(
        TransferParams(from_pubkey=vault, to_pubkey=recipient, lamports=lamports)
    )


class SolanaRpc:
    """Minimal JSON-RPC client for the few calls needed to propose transactions"""

    def __init__(self, url: str, timeout: int = 30) -> None:
        self.url = url
        self.timeout = timeout

    def call(self, method: str, params: list[Any]) -> Any:
        """Performs a JSON-RPC call and returns its result"""
        response = requests.post(
            self.url,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=self.timeout,
        )
        response.raise_for_status()
        body = response.json()
        if "error" in body:
            raise RuntimeError(f"Solana RPC {method} failed: {body['error']}")
        return body["result"]

    def get_account(self, address: Pubkey) -> tuple[Pubkey, bytes]:
        """Returns owner and data of an account"""
        value = self.call(
            "getAccountInfo",
            [str(address), {"encoding": "base64", "commitment": "confirmed"}],
        )["value"]
        if value is None:
            raise ValueError(f"Account {address} does not exist")
        return Pubkey.from_string(value["owner"]), base64.b64decode(value["data"][0])

    def get_balance(self, address: Pubkey) -> int:
        """Balance of an account in lamports"""
        return int(
            self.call("getBalance", [str(address), {"commitment": "confirmed"}])[
                "value"
            ]
        )

    def get_latest_blockhash(self) -> Hash:
        """Latest blockhash, to be used in a new transaction"""
        value = self.call("getLatestBlockhash", [{"commitment": "confirmed"}])["value"]
        return Hash.from_string(value["blockhash"])

    def send_and_confirm(self, transaction: Transaction, timeout: int = 60) -> str:
        """Sends a signed transaction (with preflight) and waits for confirmation"""
        signature = self.call(
            "sendTransaction",
            [
                base64.b64encode(bytes(transaction)).decode(),
                {"encoding": "base64", "preflightCommitment": "confirmed"},
            ],
        )
        assert Signature.from_string(signature) == transaction.signatures[0]
        deadline = time.time() + timeout
        while time.time() < deadline:
            status = self.call("getSignatureStatuses", [[signature]])["value"][0]
            if status is not None:
                if status["err"] is not None:
                    raise RuntimeError(f"Transaction {signature} failed: {status}")
                if status["confirmationStatus"] in ("confirmed", "finalized"):
                    return str(signature)
            time.sleep(2)
        raise TimeoutError(f"Transaction {signature} not confirmed after {timeout}s")


def fetch_multisig(rpc: SolanaRpc, multisig: Pubkey) -> MultisigAccount:
    """Fetches and decodes a Squads v4 multisig account"""
    owner, data = rpc.get_account(multisig)
    if owner != SQUADS_PROGRAM_ID:
        raise ValueError(
            f"{multisig} is owned by {owner}, not the Squads v4 program. "
            "Make sure to use the multisig address and not the vault address."
        )
    return MultisigAccount.decode(data)


@dataclass(frozen=True)
class ProposedTransaction:
    """A vault transaction proposed to the multisig"""

    transaction_index: int
    signature: str | None  # None on dry runs


def propose_batch(  # pylint: disable=too-many-arguments
    rpc: SolanaRpc,
    *,
    multisig: Pubkey,
    vault_index: int,
    transaction_index: int,
    instructions: list[Instruction],
    proposer: Keypair,
    memo: str | None,
    dry_run: bool,
) -> ProposedTransaction:
    """Creates a batch with one transaction executing `instructions` and proposes it.

    `transaction_index` has to be the next index of the multisig (current index + 1),
    otherwise the program rejects the transaction, so there is no risk of overwriting.
    """
    vault = vault_pda(multisig, vault_index)
    message = compile_vault_transaction_message(vault, instructions)
    transaction = Transaction.new_signed_with_payer(
        batch_proposal_instructions(
            multisig, proposer.pubkey(), transaction_index, vault_index, message, memo
        ),
        proposer.pubkey(),
        [proposer],
        rpc.get_latest_blockhash() if not dry_run else Hash.default(),
    )
    size = len(bytes(transaction))
    if size > MAX_TRANSACTION_SIZE:
        raise ValueError(
            f"Proposal transaction too large ({size} > {MAX_TRANSACTION_SIZE} bytes). "
            "Reduce the number of transfers per proposal."
        )
    if dry_run:
        log.info(
            f"Dry run: not proposing transaction #{transaction_index} ({size} bytes)"
        )
        return ProposedTransaction(transaction_index, signature=None)

    signature = rpc.send_and_confirm(transaction)
    log.info(f"Proposed transaction #{transaction_index}: {signature}")
    return ProposedTransaction(transaction_index, signature=signature)
