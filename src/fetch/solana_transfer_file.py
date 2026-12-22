"""
Script to generate the CSV transfer file for Solana solver payouts over an accounting period.

Usage:
    python -m src.fetch.solana_transfer_file --start 2026-12-02 [--send-to-slack]
    python -m src.fetch.solana_transfer_file --start 2026-12-02 --post-tx [--dry-run]

Payouts are computed as on EVM networks (see `src/fetch/solana_payouts.py`): SOL transfers
(slippage, protocol and partner fees) on Solana and COW transfers (rewards) on mainnet. Both
are always written to CSV files. With --post-tx they are also proposed:

- the SOL transfers to the Squads payouts multisig (requires `SOLANA_PROPOSER_PK` or
  `SOLANA_PROPOSER_KEYPAIR`), in batches of at most `max_transfers_per_proposal` transfers;
- the COW transfers to the mainnet payouts Safe, like for the EVM networks (requires
  `PROPOSER_PK`, `NODE_URL_MAINNET`, `PAYOUTS_SAFE_ADDRESS_MAINNET` and `SAFE_API_KEY`), at
  the current nonce plus `SOLANA_NONCE_MODIFIER` (default 13).

With --dry-run the proposals are only built and checked. When proposing, SOL transfers which
would fail on execution or lock the SOL (below the rent exempt minimum to an empty account,
or to an account which is not a wallet) are skipped and reported, and left out of the CSV
file so that it matches the proposals. Overdrafts are reported in the Slack thread (when
--send-to-slack or --post-tx is set).
"""

from __future__ import annotations

import ssl
import urllib.parse
from dataclasses import asdict, dataclass

import certifi
from dune_client.file.interface import FileIO
from eth_typing import URI
from safe_eth.eth import EthereumClient
from safe_eth.eth.ethereum_network import EthereumNetwork
from slack.web.client import WebClient
from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.system_program import ID as SYSTEM_PROGRAM_ID

from src.config import Network, NodeConfig, PaymentConfig, SolanaAccountingConfig
from src.fetch.solana_payouts import SolanaTransfer, construct_solana_payouts
from src.models.transfer import CSVTransfer, Transfer
from src.multisend import post_multisend
from src.logger import log_saver, set_log
from src.models.accounting_period import AccountingPeriod
from src.slack_utils import post_to_slack
from src.squads import (
    PERMISSION_INITIATE,
    ProposedTransaction,
    SolanaRpc,
    fetch_multisig,
    propose_batch,
    sol_transfer_ix,
    vault_pda,
)
from src.utils.print_store import Category
from src.utils.script_args import generic_script_init

log = set_log(__name__)

DASHBOARD_URL = "https://dune.com/cowprotocol/cow-protocol-solana-solver-rewards"


def dashboard_url(period: AccountingPeriod) -> str:
    """Returns a link to the Solana solver rewards dashboard for the period."""
    query = urllib.parse.urlencode(
        {"start_time": str(period.start), "end_time": str(period.end)},
        quote_via=urllib.parse.quote,
    )
    return f"{DASHBOARD_URL}?{query}"


def write_transfer_files(
    native_transfers: list[SolanaTransfer],
    cow_transfers: list[Transfer],
    period: AccountingPeriod,
    config: SolanaAccountingConfig,
) -> tuple[str, str]:
    """Writes the SOL transfers (Solana) and the COW transfers (mainnet, in the format of
    the EVM networks) to CSV files and returns the file names."""
    native_file = f"transfers-{config.network_name}-{period}-NATIVE.csv"
    FileIO(config.csv_output_dir).write_csv(
        [t.as_csv_row() for t in native_transfers], native_file
    )
    cow_file = f"transfers-{config.network_name}-{period}-COW.csv"
    FileIO(config.csv_output_dir).write_csv(
        [asdict(CSVTransfer.from_transfer(t)) for t in cow_transfers], cow_file
    )
    log.info(
        f"Wrote {len(native_transfers)} SOL and {len(cow_transfers)} COW transfers "
        f"to {config.csv_output_dir}"
    )
    return native_file, cow_file


@dataclass(frozen=True)
class CowProposer:
    """What is needed to propose the COW transfers to the mainnet payouts Safe"""

    payment_config: PaymentConfig
    node_url_mainnet: str
    signing_key: str


def load_cow_proposer() -> CowProposer:
    """Mainnet payouts Safe and proposer, configured as for the EVM networks"""
    payment_config = PaymentConfig.from_network(Network.MAINNET)
    node_url_mainnet = NodeConfig.from_env().node_url_mainnet
    if payment_config.signing_key is None or not node_url_mainnet:
        raise ValueError(
            "Proposing the COW transfers on mainnet requires PROPOSER_PK and "
            "NODE_URL_MAINNET (and PAYOUTS_SAFE_ADDRESS_MAINNET, SAFE_API_KEY)."
        )
    return CowProposer(payment_config, node_url_mainnet, payment_config.signing_key)


def propose_cow_transfers(
    transfers: list[Transfer],
    proposer: CowProposer,
    config: SolanaAccountingConfig,
    dry_run: bool,
) -> int | None:
    """Proposes the COW transfers to the mainnet payouts Safe; returns the nonce"""
    if dry_run:
        print(
            f"Dry run: not proposing {len(transfers)} COW transfer(s) to "
            f"{proposer.payment_config.payment_safe_address_cow} "
            f"(nonce modifier {config.cow_nonce_modifier})."
        )
        return None
    return post_multisend(
        safe_address=proposer.payment_config.payment_safe_address_cow,
        network=EthereumNetwork.MAINNET,
        transactions=[t.as_multisend_tx() for t in transfers],
        client=EthereumClient(URI(proposer.node_url_mainnet)),
        signing_key=proposer.signing_key,
        nonce_modifier=config.cow_nonce_modifier,
    )


def load_proposer(config: SolanaAccountingConfig) -> Keypair:
    """Loads the proposer keypair from `SOLANA_PROPOSER_PK` or `SOLANA_PROPOSER_KEYPAIR`"""
    if config.proposer_private_key is not None:
        return Keypair.from_base58_string(config.proposer_private_key)
    if config.proposer_keypair_path is not None:
        return Keypair.from_json(config.proposer_keypair_path.read_text())
    raise ValueError(
        "Proposing requires SOLANA_PROPOSER_PK (base58 secret key) or "
        "SOLANA_PROPOSER_KEYPAIR (path to a solana-keygen JSON keypair file)."
    )


def batch_transfers(
    transfers: list[SolanaTransfer], batch_size: int
) -> list[list[SolanaTransfer]]:
    """Splits transfers into batches, one vault transaction per batch"""
    return [transfers[i : i + batch_size] for i in range(0, len(transfers), batch_size)]


def skip_unpayable_transfers(
    rpc: SolanaRpc, transfers: list[SolanaTransfer]
) -> list[SolanaTransfer]:
    """Removes and reports SOL transfers which would fail or lock the SOL.

    - A transfer to an account without balance has to be at least the rent exempt minimum,
      otherwise it fails on execution, and with it all other transfers of the proposal.
    - A transfer to an account which is not owned by the system program (e.g. a Squads
      multisig account instead of its vault, or a token account) would lock the SOL.

    Such transfers are skipped (like transfers below the minimum transfer) instead of
    blocking the payouts of all others.
    """
    rent_exempt_minimum = int(rpc.call("getMinimumBalanceForRentExemption", [0]))
    kept = []
    for transfer in transfers:
        account = rpc.call(
            "getAccountInfo",
            [
                transfer.recipient,
                {
                    "encoding": "base64",
                    "dataSlice": {"offset": 0, "length": 0},
                    "commitment": "confirmed",
                },
            ],
        )["value"]
        reason = None
        if account is not None and account["owner"] != str(SYSTEM_PROGRAM_ID):
            reason = (
                f"the recipient is owned by {account['owner']}, not the system program, "
                "so it is not a wallet and the SOL would be locked"
            )
        elif account is None and transfer.amount_lamports < rent_exempt_minimum:
            reason = (
                f"below the rent exempt minimum of {rent_exempt_minimum} lamports and the "
                "recipient account is empty, so the transfer would fail on execution"
            )
        if reason is not None:
            log_saver.print(
                f"WARNING: skipping transfer of {transfer.amount} SOL to "
                f"{transfer.recipient} ({transfer.solver_name}): {reason}.",
                Category.GENERAL,
            )
        else:
            kept.append(transfer)
    return kept


def propose_transfers(  # pylint: disable=too-many-locals
    transfers: list[SolanaTransfer],
    period: AccountingPeriod,
    config: SolanaAccountingConfig,
    proposer: Keypair,
    dry_run: bool,
) -> list[ProposedTransaction]:
    """Proposes the transfers to the Squads payouts multisig, in batches"""
    rpc = SolanaRpc(config.rpc_url)
    multisig_address = Pubkey.from_string(config.squads_multisig_address)
    multisig = fetch_multisig(rpc, multisig_address)
    member = multisig.member(proposer.pubkey())
    if member is None or not member.has_permission(PERMISSION_INITIATE):
        raise ValueError(
            f"Proposer {proposer.pubkey()} is not a member with `Initiate` "
            f"permission of the multisig {multisig_address}"
        )

    vault = vault_pda(multisig_address, config.squads_vault_index)
    if vault != Pubkey.from_string(config.squads_vault_address):
        raise ValueError(
            f"Vault {config.squads_vault_index} of multisig {multisig_address} is {vault}, "
            f"not the configured vault {config.squads_vault_address}"
        )
    total = sum(t.amount_lamports for t in transfers)
    balance = rpc.get_balance(vault)
    if balance < total:
        log_saver.print(
            f"WARNING: vault {vault} holds {balance / 10**9} SOL, "
            f"but the transfers need {total / 10**9} SOL.",
            Category.GENERAL,
        )

    batches = batch_transfers(transfers, config.max_transfers_per_proposal)
    proposals = []
    for i, batch in enumerate(batches, start=1):
        proposals.append(
            propose_batch(
                rpc,
                multisig=multisig_address,
                vault_index=config.squads_vault_index,
                transaction_index=multisig.transaction_index + i,
                instructions=[
                    sol_transfer_ix(
                        vault, Pubkey.from_string(t.recipient), t.amount_lamports
                    )
                    for t in batch
                ],
                proposer=proposer,
                memo=f"Solver rewards {period} ({i}/{len(batches)})",
                dry_run=dry_run,
            )
        )
    return proposals


def post_results_to_slack(  # pylint: disable=too-many-arguments
    config: SolanaAccountingConfig,
    period: AccountingPeriod,
    files: tuple[str, str],
    *,
    has_transfers: tuple[bool, bool],
    proposals: list[ProposedTransaction] | None,
    cow_nonce: int | None,
    cow_proposer: CowProposer | None,
) -> None:
    """Posts summary, overdrafts, CSV contents and (if any) the proposals to Slack"""
    assert config.slack_channel is not None, "SLACK_CHANNEL is not set"
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    ssl_context.verify_mode = ssl.CERT_REQUIRED
    slack_client = WebClient(token=config.slack_token, ssl=ssl_context)

    message = (
        f"Solver Rewards results for network {config.network_name} "
        f"for accounting period {period}.\n"
        f"Dashboard: {dashboard_url(period)}\n"
    )
    if proposals:
        indices = ", ".join(f"#{p.transaction_index}" for p in proposals)
        message += (
            f"SOL transfers proposed as Squads transaction(s) {indices}, pending "
            f"signatures: {config.squads_transactions_url}\n"
        )
    if cow_nonce is not None and cow_proposer is not None:
        message += (
            f"COW transfers on mainnet with nonce {cow_nonce}, pending signatures: "
            f"{cow_proposer.payment_config.safe_queue_url_cow}\n"
        )
    message += "More details in thread"

    post_to_slack(
        slack_client,
        channel=config.slack_channel,
        message=message,
        sub_messages={
            **log_saver.get_values(),
            # post the exact content of the CSV files so they can be copied from Slack
            **{
                file: (
                    (config.csv_output_dir / file).read_text()
                    if has_any
                    else "No transfers."
                )
                for file, has_any in zip(files, has_transfers)
            },
        },
    )


def main() -> None:
    """Generate Solana payouts for an accounting period and optionally propose them"""
    args = generic_script_init(description="Fetch Solana Solver Payouts")
    config = SolanaAccountingConfig.from_env()
    period = AccountingPeriod(args.start)

    # fail early, before waiting for the data, if proposing is not possible
    proposer = load_proposer(config) if args.post_tx else None
    cow_proposer = load_cow_proposer() if args.post_tx else None

    print(f"The data aggregated can be visualized at\n{dashboard_url(period)}\n")
    payouts = construct_solana_payouts(period, config)
    native_transfers = payouts.native_transfers
    if proposer is not None:
        # before writing the CSV file, so that it matches the proposals
        native_transfers = skip_unpayable_transfers(
            SolanaRpc(config.rpc_url), native_transfers
        )
    files = write_transfer_files(
        native_transfers, payouts.cow_transfers, period, config
    )
    print("Please cross check these results before executing the transfers.\n")

    cow_nonce = None
    if cow_proposer is not None and payouts.cow_transfers:
        cow_nonce = propose_cow_transfers(
            payouts.cow_transfers, cow_proposer, config, dry_run=args.dry_run
        )
        if cow_nonce is not None:
            print(
                f"Proposed COW transfers on mainnet with nonce {cow_nonce}, see "
                f"{cow_proposer.payment_config.safe_queue_url_cow}"
            )

    proposals = None
    if proposer is not None and native_transfers:
        proposals = propose_transfers(
            native_transfers, period, config, proposer, dry_run=args.dry_run
        )
        if args.dry_run:
            print(f"Dry run: {len(proposals)} SOL proposal(s) built, nothing sent.")
        else:
            print(
                f"Proposed {len(proposals)} SOL transaction(s), see "
                f"{config.squads_transactions_url}"
            )

    if (args.send_to_slack or args.post_tx) and not args.dry_run:
        post_results_to_slack(
            config,
            period,
            files,
            has_transfers=(bool(native_transfers), bool(payouts.cow_transfers)),
            proposals=proposals,
            cow_nonce=cow_nonce,
            cow_proposer=cow_proposer,
        )


if __name__ == "__main__":
    main()
