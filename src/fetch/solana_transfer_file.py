"""
Script to generate the CSV transfer file for Solana solver payouts over an accounting period.

Usage:
    python -m src.fetch.solana_transfer_file --start 2026-12-02 [--send-to-slack]
    python -m src.fetch.solana_transfer_file --start 2026-12-02 --post-tx [--dry-run]

Only slippage is paid out on Solana. Transfers are always written to a CSV file. With
--post-tx they are also proposed to the Squads payouts multisig (requires
`SOLANA_PROPOSER_PK` or `SOLANA_PROPOSER_KEYPAIR`), in batches of at most
`max_transfers_per_proposal` transfers; with --dry-run the proposals are only built and
checked. When proposing, transfers which would fail on execution (below the rent exempt
minimum to an empty account) are skipped and reported, and left out of the CSV file so that
it matches the proposals. Negative slippage is reported as overdraft (in the Slack thread when
--send-to-slack or --post-tx is set).
"""

from __future__ import annotations

import ssl
import urllib.parse

import certifi
from dune_client.file.interface import FileIO
from slack.web.client import WebClient
from solders.keypair import Keypair
from solders.pubkey import Pubkey

from src.config import SolanaAccountingConfig
from src.fetch.solana_payouts import SolanaTransfer, construct_solana_payouts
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


def write_transfer_file(
    transfers: list[SolanaTransfer],
    period: AccountingPeriod,
    config: SolanaAccountingConfig,
) -> str:
    """Writes the transfers to a CSV file and returns the file name."""
    file_name = f"transfers-{config.network_name}-{period}-NATIVE.csv"
    FileIO(config.csv_output_dir).write_csv(
        [t.as_csv_row() for t in transfers], file_name
    )
    log.info(f"Wrote {len(transfers)} transfers to {config.csv_output_dir / file_name}")
    return file_name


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


def skip_unfundable_transfers(
    rpc: SolanaRpc, transfers: list[SolanaTransfer]
) -> list[SolanaTransfer]:
    """Removes and reports transfers which would fail because they can't fund a new account.

    A transfer to an account without balance has to be at least the rent exempt minimum,
    otherwise it fails on execution, and with it all other transfers of the proposal. Such
    transfers are skipped (like transfers below the minimum transfer) instead of blocking
    the payouts of all other solvers.
    """
    rent_exempt_minimum = int(rpc.call("getMinimumBalanceForRentExemption", [0]))
    kept = []
    for transfer in transfers:
        if (
            transfer.amount_lamports < rent_exempt_minimum
            and rpc.get_balance(Pubkey.from_string(transfer.recipient)) == 0
        ):
            log_saver.print(
                f"WARNING: skipping transfer of {transfer.amount} SOL to "
                f"{transfer.recipient} ({transfer.solver_name}): below the rent exempt "
                f"minimum of {rent_exempt_minimum} lamports and the recipient account "
                "is empty, so the transfer would fail on execution.",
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


def post_results_to_slack(
    config: SolanaAccountingConfig,
    period: AccountingPeriod,
    file_name: str,
    transfers: list[SolanaTransfer],
    proposals: list[ProposedTransaction] | None,
) -> None:
    """Posts summary, overdrafts, CSV content and (if any) the proposals to Slack"""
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
            f"Transfers proposed as Squads transaction(s) {indices}, pending "
            f"signatures: {config.squads_transactions_url}\n"
        )
    message += "More details in thread"

    post_to_slack(
        slack_client,
        channel=config.slack_channel,
        message=message,
        sub_messages={
            **log_saver.get_values(),
            # post the exact content of the CSV file so it can be copied from Slack
            file_name: (
                (config.csv_output_dir / file_name).read_text()
                if transfers
                else "No transfers."
            ),
        },
    )


def main() -> None:
    """Generate Solana transfers for an accounting period and optionally propose them"""
    args = generic_script_init(description="Fetch Solana Solver Payouts")
    config = SolanaAccountingConfig.from_env()
    period = AccountingPeriod(args.start)

    # fail early, before waiting for the data, if proposing is not possible
    proposer = load_proposer(config) if args.post_tx else None

    print(f"The data aggregated can be visualized at\n{dashboard_url(period)}\n")
    payouts = construct_solana_payouts(period, config)
    transfers = payouts.transfers
    if proposer is not None:
        # before writing the CSV file, so that it matches the proposals
        transfers = skip_unfundable_transfers(SolanaRpc(config.rpc_url), transfers)
    file_name = write_transfer_file(transfers, period, config)
    print("Please cross check these results before executing the transfers.\n")

    proposals = None
    if proposer is not None and transfers:
        proposals = propose_transfers(
            transfers, period, config, proposer, dry_run=args.dry_run
        )
        if args.dry_run:
            print(f"Dry run: {len(proposals)} proposal(s) built, nothing sent.")
        else:
            print(
                f"Proposed {len(proposals)} transaction(s), see "
                f"{config.squads_transactions_url}"
            )

    if (args.send_to_slack or args.post_tx) and not args.dry_run:
        post_results_to_slack(config, period, file_name, transfers, proposals)


if __name__ == "__main__":
    main()
