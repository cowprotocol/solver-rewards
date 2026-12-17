"""
Script to generate the CSV transfer file for Solana solver payouts over an accounting period.

Usage:
    python -m src.fetch.solana_transfer_file --start 2026-12-02 [--send-to-slack]

Only slippage is paid out on Solana. Transfers are written to a CSV file and executed
manually; negative slippage is reported as overdraft (in the Slack thread when
--send-to-slack is set).
"""

from __future__ import annotations

import ssl
import urllib.parse

import certifi
from dune_client.file.interface import FileIO
from slack.web.client import WebClient

from src.config import SolanaAccountingConfig
from src.fetch.solana_payouts import SolanaTransfer, construct_solana_payouts
from src.logger import log_saver, set_log
from src.models.accounting_period import AccountingPeriod
from src.slack_utils import post_to_slack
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


def main() -> None:
    """Generate Solana transfers for an accounting period"""
    args = generic_script_init(description="Fetch Solana Solver Payouts")
    if args.post_tx:
        raise NotImplementedError(
            "Posting transactions is not supported on Solana. "
            "Run without --post-tx to generate the CSV transfer file."
        )

    config = SolanaAccountingConfig.from_env()
    period = AccountingPeriod(args.start)

    print(f"The data aggregated can be visualized at\n{dashboard_url(period)}\n")
    payouts = construct_solana_payouts(period, config)
    file_name = write_transfer_file(payouts.transfers, period, config)
    print("Please cross check these results before executing the transfers.\n")

    if args.send_to_slack:
        assert config.slack_channel is not None, "SLACK_CHANNEL is not set"
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        ssl_context.verify_mode = ssl.CERT_REQUIRED
        slack_client = WebClient(token=config.slack_token, ssl=ssl_context)
        post_to_slack(
            slack_client,
            channel=config.slack_channel,
            message=(
                f"Solver Rewards results for network {config.network_name} "
                f"for accounting period {period}.\n"
                f"Dashboard: {dashboard_url(period)}\nMore details in thread"
            ),
            sub_messages={
                **log_saver.get_values(),
                # post the exact content of the CSV file so it can be copied from Slack
                file_name: (
                    (config.csv_output_dir / file_name).read_text()
                    if payouts.transfers
                    else "No transfers."
                ),
            },
        )


if __name__ == "__main__":
    main()
