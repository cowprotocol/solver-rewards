import struct
import unittest

from solders.hash import Hash
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.system_program import ID as SYSTEM_PROGRAM_ID
from solders.transaction import Transaction

from src.fetch.solana_payouts import SolanaTransfer
from src.fetch.solana_transfer_file import batch_transfers, skip_unpayable_transfers
from src.squads import (
    MAX_TRANSACTION_SIZE,
    PERMISSION_EXECUTE,
    PERMISSION_INITIATE,
    PERMISSION_VOTE,
    SQUADS_PROGRAM_ID,
    MultisigAccount,
    anchor_discriminator,
    batch_proposal_instructions,
    batch_transaction_pda,
    compile_vault_transaction_message,
    proposal_pda,
    sol_transfer_ix,
    transaction_pda,
    vault_pda,
)


class FakeRpc:
    """Stands in for `SolanaRpc` in `skip_unpayable_transfers`"""

    RENT_EXEMPT_MINIMUM = 890_880

    def __init__(self, accounts: dict[str, str]):
        self.accounts = accounts  # existing accounts and their owner

    def call(self, method, params):
        if method == "getMinimumBalanceForRentExemption":
            assert params == [0]
            return self.RENT_EXEMPT_MINIMUM
        assert method == "getAccountInfo"
        owner = self.accounts.get(params[0])
        return {"value": None if owner is None else {"owner": owner, "lamports": 1}}


MULTISIG = Pubkey.from_string("CrSbkzBtCgm5y2oqB7zCrcxKqtSLFsBSk8DiP1PHSXK2")
VAULT = Pubkey.from_string("AwardVwXauUJK8KNdsPij6i5qBoiZjtDPpXfTNkUrGVx")


def encode_multisig(
    threshold: int,
    transaction_index: int,
    members: list[tuple[Pubkey, int]],
    rent_collector: Pubkey | None,
) -> bytes:
    data = anchor_discriminator("Multisig", namespace="account")
    data += bytes(Pubkey.new_unique()) + bytes(Pubkey.default())
    data += struct.pack("<HIQQ", threshold, 0, transaction_index, 3)
    data += b"\x00" if rent_collector is None else b"\x01" + bytes(rent_collector)
    data += b"\xff"  # bump
    data += struct.pack("<I", len(members))
    for key, permissions in members:
        data += bytes(key) + bytes([permissions])
    return data


class TestSquads(unittest.TestCase):
    def test_discriminators_match_idl(self):
        # values from the Squads v4 IDL
        self.assertEqual(
            list(anchor_discriminator("vault_transaction_create")),
            [48, 250, 78, 168, 208, 226, 218, 211],
        )
        # same derivation, for the batch instructions
        self.assertEqual(
            list(anchor_discriminator("batch_create")),
            [194, 142, 141, 17, 55, 185, 20, 248],
        )
        self.assertEqual(
            list(anchor_discriminator("batch_add_transaction")),
            [89, 100, 224, 18, 69, 70, 54, 76],
        )
        self.assertEqual(
            list(anchor_discriminator("proposal_activate")),
            [11, 34, 92, 248, 154, 27, 51, 106],
        )
        self.assertEqual(
            list(anchor_discriminator("proposal_create")),
            [220, 60, 73, 224, 30, 108, 79, 159],
        )
        self.assertEqual(
            list(anchor_discriminator("Multisig", namespace="account")),
            [224, 116, 121, 186, 68, 161, 79, 236],
        )

    def test_payouts_vault(self):
        # vault 0 of the Solana payouts multisig, as shown in the Squads UI
        self.assertEqual(vault_pda(MULTISIG, 0), VAULT)

    def test_pdas(self):
        vault = vault_pda(MULTISIG, 0)
        self.assertEqual(
            vault,
            Pubkey.find_program_address(
                [b"multisig", bytes(MULTISIG), b"vault", b"\x00"], SQUADS_PROGRAM_ID
            )[0],
        )
        self.assertNotEqual(vault, vault_pda(MULTISIG, 1))
        self.assertNotEqual(transaction_pda(MULTISIG, 1), transaction_pda(MULTISIG, 2))
        self.assertNotEqual(transaction_pda(MULTISIG, 1), proposal_pda(MULTISIG, 1))
        self.assertNotEqual(
            batch_transaction_pda(MULTISIG, 1, 1), batch_transaction_pda(MULTISIG, 1, 2)
        )

    def test_decode_multisig(self):
        initiator, voter = Pubkey.new_unique(), Pubkey.new_unique()
        for rent_collector in [None, Pubkey.new_unique()]:
            account = MultisigAccount.decode(
                encode_multisig(
                    threshold=2,
                    transaction_index=41,
                    members=[
                        (initiator, PERMISSION_INITIATE),
                        (voter, PERMISSION_VOTE | PERMISSION_EXECUTE),
                    ],
                    rent_collector=rent_collector,
                )
            )
            self.assertEqual(account.threshold, 2)
            self.assertEqual(account.transaction_index, 41)
            self.assertEqual(len(account.members), 2)
            member = account.member(initiator)
            assert member is not None
            self.assertTrue(member.has_permission(PERMISSION_INITIATE))
            self.assertFalse(member.has_permission(PERMISSION_VOTE))
            self.assertIsNone(account.member(Pubkey.new_unique()))

    def test_decode_rejects_other_accounts(self):
        with self.assertRaises(ValueError):
            MultisigAccount.decode(bytes(200))

    def test_compile_vault_transaction_message(self):
        vault = vault_pda(MULTISIG, 0)
        r1, r2 = Pubkey.new_unique(), Pubkey.new_unique()
        message = compile_vault_transaction_message(
            vault,
            [
                sol_transfer_ix(vault, r1, 10**9),
                sol_transfer_ix(vault, r2, 5),
                sol_transfer_ix(vault, r1, 7),  # duplicate recipient
            ],
        )
        expected = bytes([1, 1, 2, 4])  # header and number of account keys
        expected += bytes(vault) + bytes(r1) + bytes(r2) + bytes(SYSTEM_PROGRAM_ID)
        expected += bytes([3])
        for recipient_index, lamports in [(1, 10**9), (2, 5), (1, 7)]:
            data = struct.pack("<IQ", 2, lamports)  # system transfer
            expected += bytes([3, 2, 0, recipient_index])
            expected += struct.pack("<H", len(data)) + data
        expected += bytes([0])  # no address table lookups
        self.assertEqual(message, expected)

    def test_compile_rejects_other_signers(self):
        vault = vault_pda(MULTISIG, 0)
        other = Pubkey.new_unique()
        with self.assertRaises(ValueError):
            compile_vault_transaction_message(vault, [sol_transfer_ix(other, vault, 1)])

    def test_batch_proposal_instructions(self):
        proposer = Pubkey.new_unique()
        vault = vault_pda(MULTISIG, 0)
        message = compile_vault_transaction_message(
            vault, [sol_transfer_ix(vault, Pubkey.new_unique(), 10**9)]
        )
        create, propose, add, activate = batch_proposal_instructions(
            MULTISIG, proposer, 28, 0, message, "memo"
        )
        batch = transaction_pda(MULTISIG, 28)
        proposal = proposal_pda(MULTISIG, 28)

        self.assertEqual(
            create.data,
            anchor_discriminator("batch_create")
            + bytes([0, 1])  # vault index, Some(memo)
            + struct.pack("<I", 4)
            + b"memo",
        )
        self.assertEqual(create.accounts[1].pubkey, batch)

        self.assertEqual(
            propose.data,
            anchor_discriminator("proposal_create")
            + struct.pack("<Q", 28)
            + b"\x01",  # draft
        )
        self.assertEqual(propose.accounts[1].pubkey, proposal)

        self.assertEqual(
            add.data,
            anchor_discriminator("batch_add_transaction")
            + b"\x00"  # no ephemeral signers
            + struct.pack("<I", len(message))
            + message,
        )
        self.assertEqual(
            [m.pubkey for m in add.accounts[:4]],
            [MULTISIG, proposal, batch, batch_transaction_pda(MULTISIG, 28, 1)],
        )
        self.assertTrue(add.accounts[2].is_writable and add.accounts[3].is_writable)

        self.assertEqual(activate.data, anchor_discriminator("proposal_activate"))
        self.assertEqual(
            [(m.pubkey, m.is_signer, m.is_writable) for m in activate.accounts],
            [(MULTISIG, False, False), (proposer, True, True), (proposal, False, True)],
        )

    def test_proposal_transaction_fits_for_max_batch(self):
        proposer = Keypair()
        vault = vault_pda(MULTISIG, 0)
        message = compile_vault_transaction_message(
            vault,
            [sol_transfer_ix(vault, Pubkey.new_unique(), 10**9) for _ in range(10)],
        )
        transaction = Transaction.new_signed_with_payer(
            batch_proposal_instructions(
                MULTISIG,
                proposer.pubkey(),
                1234,
                0,
                message,
                "Solver rewards 2026-12-15-to-2026-12-22 (10/10)",
            ),
            proposer.pubkey(),
            [proposer],
            Hash.default(),
        )
        self.assertLessEqual(len(bytes(transaction)), MAX_TRANSACTION_SIZE)

    def test_batch_transfers(self):
        recipient = str(Pubkey.new_unique())
        transfers = [SolanaTransfer(recipient, i + 1, "s") for i in range(23)]
        batches = batch_transfers(transfers, 10)
        self.assertEqual([len(b) for b in batches], [10, 10, 3])
        self.assertEqual([t for b in batches for t in b], transfers)
        self.assertEqual(batch_transfers([], 10), [])

    def test_skip_unpayable_transfers(self):
        wallet, empty, program_owned = (str(Pubkey.new_unique()) for _ in range(3))
        minimum = FakeRpc.RENT_EXEMPT_MINIMUM
        transfers = [
            SolanaTransfer(wallet, 1, "small to wallet"),  # kept
            SolanaTransfer(empty, minimum - 1, "small to empty"),  # skipped
            SolanaTransfer(empty, minimum, "minimum to empty"),  # kept
            SolanaTransfer(empty, 10**9, "large to empty"),  # kept
            SolanaTransfer(program_owned, 10**9, "to multisig account"),  # skipped
        ]
        rpc = FakeRpc(
            {wallet: str(SYSTEM_PROGRAM_ID), program_owned: str(SQUADS_PROGRAM_ID)}
        )
        kept = skip_unpayable_transfers(rpc, transfers)
        self.assertEqual(kept, [transfers[0], transfers[2], transfers[3]])


if __name__ == "__main__":
    unittest.main()
