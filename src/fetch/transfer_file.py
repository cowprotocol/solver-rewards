"""
Script to generate the CSV Airdrop file for Solver Rewards over an Accounting Period
"""

from __future__ import annotations

import os
import ssl
from dataclasses import asdict
from fractions import Fraction
import urllib.parse

import certifi
from dune_client.client import DuneClient
from dune_client.file.interface import FileIO
from dune_client.types import Address
from eth_typing import URI
from safe_eth.eth.ethereum_client import EthereumClient
from safe_eth.eth.ethereum_network import EthereumNetwork
from slack.web.client import WebClient

from src.config import AccountingConfig, Network
from src.fetch.dune import DuneFetcher
from src.fetch.overdrafts import fetch_overdraft_payouts_safe
from src.fetch.payouts import construct_payouts
from src.logger import log_saver, set_log
from src.models.accounting_period import AccountingPeriod
from src.models.transfer import Transfer, CSVTransfer
from src.models.overdraft import Overdraft, OverdraftRepayment
from src.multisend import (
    post_empty_transaction,
    post_multisend,
    prepend_unwrap_if_necessary,
)
from src.models.token import Token
from src.pg_client import MultiInstanceDBFetcher
from src.slack_utils import post_to_slack
from src.utils.print_store import Category, PrintStore
from src.utils.script_args import generic_script_init

log = set_log(__name__)


def dashboard_url(period: AccountingPeriod, config: AccountingConfig) -> str:
    """Returns a link to the solver accounting dashboard.s"""
    base = "https://dune.com/cowprotocol/"
    slug = "cow-solver-rewards"
    # reward parameters
    decimals_native_token = 18  # this could be fetched from a node
    decimals_cow = 18  # this could be fetched from a node
    quote_reward = Fraction(config.reward_config.quote_reward_cow, 10**decimals_cow)
    quote_cap_native_token = Fraction(
        config.reward_config.quote_reward_cap_native, 10**decimals_native_token
    )
    query = (
        f"?start_time={period.start}&end_time={period.end}"
        f"&blockchain={config.dune_config.dune_blockchain}"
        f"&quote_reward={quote_reward:g}"
        f"&quote_cap_native_token={quote_cap_native_token:g}"
    )
    return base + urllib.parse.quote_plus(slug + query, safe="=&?")


def manual_propose(  # pylint: disable=too-many-arguments, too-many-positional-arguments
    transfers_cow: list[Transfer],
    transfers_native: list[Transfer],
    overdrafts: list[Overdraft],
    overdraft_repayments: list[OverdraftRepayment],
    period: AccountingPeriod,
    config: AccountingConfig,
    send_to_slack: bool = False,
    slack_client: WebClient | None = None,
    log_saver_obj: PrintStore | None = None,
) -> None:
    """
    Entry point to manual creation of rewards payout transaction.
    This function generates the CSV transfer file to be pasted into the COW Safe app,
    and a CSV file with the calls to make on the overdrafts contract: `addOverdraft`
    with the amount as argument, `payOverdraft` with the amount as value.
    """

    csv_transfers_cow = [asdict(CSVTransfer.from_transfer(t)) for t in transfers_cow]
    FileIO(config.io_config.csv_output_dir).write_csv(
        csv_transfers_cow,
        f"transfers-{config.io_config.network.value}-{period}-COW.csv",
    )

    csv_transfers_native = [
        asdict(CSVTransfer.from_transfer(t)) for t in transfers_native
    ]
    FileIO(config.io_config.csv_output_dir).write_csv(
        csv_transfers_native,
        f"transfers-{config.io_config.network.value}-{period}-NATIVE.csv",
    )

    csv_overdrafts = [
        {"function": "addOverdraft", "solver": o.account.address, "amount_wei": o.wei}
        for o in overdrafts
    ] + [
        {"function": "payOverdraft", "solver": r.account.address, "amount_wei": r.wei}
        for r in overdraft_repayments
    ]
    FileIO(config.io_config.csv_output_dir).write_csv(
        csv_overdrafts,
        f"overdrafts-{config.io_config.network.value}-{period}.csv",
    )

    print(Transfer.summarize(transfers_cow + transfers_native))
    print(
        f"Overdrafts: {len(overdrafts)} new, {len(overdraft_repayments)} repaid from "
        "COW withheld in the transfers above."
    )
    print("Please cross check these results with the dashboard linked above.\n")

    if send_to_slack:
        slack_channel = config.io_config.slack_channel
        assert slack_channel is not None

        post_to_slack(
            slack_client,  # type: ignore
            channel=slack_channel,
            message=(
                f"""Solver Rewards dry-run results for network {config.dune_config.dune_blockchain}
                More details in thread"""
            ),
            sub_messages=log_saver_obj.get_values(),  # type: ignore
        )


def native_reserve_for_repayments(
    overdraft_repayments: list[OverdraftRepayment], config: AccountingConfig
) -> int:
    """Native token balance the payment safe needs for the overdraft repayments.

    A repayment sends its amount in the native token to the overdrafts contract, which
    forwards it to its payouts safe. If that is the payment safe itself, each repayment
    comes back immediately and the safe only needs the largest one. Otherwise it needs
    their sum.
    """
    if not overdraft_repayments:
        return 0
    repayments = [repayment.wei for repayment in overdraft_repayments]
    payment_safe = Address(config.payment_config.payment_safe_address_native)
    overdraft_payouts_safe = fetch_overdraft_payouts_safe(config)
    if overdraft_payouts_safe == payment_safe:
        return max(repayments)
    log.warning(
        f"Overdraft repayments go to {overdraft_payouts_safe}, "
        f"not to the payment safe {payment_safe}."
    )
    return sum(repayments)


def auto_propose(  # pylint: disable=too-many-arguments, too-many-positional-arguments
    transfers_cow: list[Transfer],
    transfers_native: list[Transfer],
    overdrafts: list[Overdraft],
    overdraft_repayments: list[OverdraftRepayment],
    log_saver_obj: PrintStore,
    slack_client: WebClient,
    dry_run: bool,
    config: AccountingConfig,
) -> None:
    # pylint: disable=too-many-locals
    """
    Entry point auto creation of rewards payout transaction.
    This function encodes the multisend of reward transfers and posts
    the transaction to the COW TEAM SAFE from the proposer account.
    It also posts a separate transaction in the overdrafts contract
    that updates the relevant entries by adding this week's overdrafts and
    by repaying the overdrafts withheld from the COW transfers of solvers.
    """

    # Check for required env vars early
    # so not to wait for query execution to realize it's not available.
    signing_key = config.payment_config.signing_key
    assert signing_key is not None

    client_mainnet = EthereumClient(URI(config.node_config.node_url_mainnet))
    client = EthereumClient(URI(config.node_config.node_url))

    log_saver_obj.print(
        Transfer.summarize(transfers_cow + transfers_native), category=Category.TOTALS
    )

    transactions_cow = prepend_unwrap_if_necessary(
        client_mainnet,
        config.payment_config.payment_safe_address_cow,
        wrapped_native_token=config.payment_config.wrapped_native_token_address,
        transactions=[t.as_multisend_tx() for t in transfers_cow],
        skip_validation=True,
        wrapped_amount=None,
    )

    wrapped_native_token = Token(config.payment_config.wrapped_native_token_address, 18)
    wrapped_amount = 0
    for t in transfers_native:
        if t.token == wrapped_native_token:
            wrapped_amount += t.amount_wei

    # Overdraft repayments are paid in the native token by the overdrafts
    # transaction, which is executed after the native transfers. The unwrap of the
    # native transfers transaction therefore has to cover them as well.
    native_transfer_txs = [t.as_multisend_tx() for t in transfers_native]
    transactions_native = prepend_unwrap_if_necessary(
        client,
        config.payment_config.payment_safe_address_native,
        wrapped_native_token=config.payment_config.wrapped_native_token_address,
        transactions=native_transfer_txs,
        skip_validation=True,
        wrapped_amount=wrapped_amount,
        eth_needed=sum(tx.value for tx in native_transfer_txs)
        + native_reserve_for_repayments(overdraft_repayments, config),
    )

    ovedrafts_txs = [ov.as_multisend_tx() for ov in overdrafts] + [
        r.as_multisend_tx() for r in overdraft_repayments
    ]

    if len(transactions_native) > len(transfers_native):
        log_saver_obj.print("Prepended WETH unwrap", Category.GENERAL)
    if overdraft_repayments:
        log_saver_obj.print(
            f"The overdrafts transaction repays {len(overdraft_repayments)} "
            f"overdraft(s), {sum(r.wei for r in overdraft_repayments) / 10**18} native "
            "token units in total, withheld from the COW transfers of these solvers.",
            Category.OVERDRAFT,
        )

    log_saver_obj.print(
        "Instructions for verifying the payout transaction can be found at\n"
        f"{config.payment_config.verification_docs_url}",
        category=Category.GENERAL,
    )

    if not dry_run:
        slack_channel = config.io_config.slack_channel
        assert slack_channel is not None

        nonce_cow = post_multisend(
            safe_address=config.payment_config.payment_safe_address_cow,
            transactions=transactions_cow,
            network=EthereumNetwork.MAINNET,
            signing_key=signing_key,
            client=client_mainnet,
            nonce_modifier=config.payment_config.nonce_modifier,
        )

        nonce_modifier_empty = (  # Adds empty nonce to allow for wrapping/unwrapping
            config.payment_config.nonce_modifier + 1
            if config.payment_config.network == EthereumNetwork.MAINNET
            else 0
        )

        nonce_empty = post_empty_transaction(
            safe_address=config.payment_config.payment_safe_address_native,
            network=config.payment_config.network,
            signing_key=signing_key,
            client=client,
            nonce_modifier=nonce_modifier_empty,
        )

        nonce_modifier_native_transfer = nonce_modifier_empty + 1

        nonce_native = post_multisend(
            safe_address=config.payment_config.payment_safe_address_native,
            transactions=transactions_native,
            network=config.payment_config.network,
            signing_key=signing_key,
            client=client,
            nonce_modifier=nonce_modifier_native_transfer,
        )

        nonce_modifier_overdrafts = nonce_modifier_empty + (
            2 if nonce_native is not None else 1
        )

        nonce_overdrafts = post_multisend(
            safe_address=config.payment_config.payment_safe_address_native,
            transactions=ovedrafts_txs,
            network=config.payment_config.network,
            signing_key=signing_key,
            client=client,
            nonce_modifier=nonce_modifier_overdrafts,
        )

        post_to_slack(
            slack_client,
            channel=slack_channel,
            message=(
                f"""Solver Rewards transactions for network {config.dune_config.dune_blockchain}
                pending signatures:\n
                COW transfers on mainnet with nonce {nonce_cow},
                see {config.payment_config.safe_queue_url_cow}.\n
                Empty tx reserved on {config.dune_config.dune_blockchain} with nonce
                {nonce_empty},
                see {config.payment_config.safe_queue_url_native}.\n
                Native transfers on {config.dune_config.dune_blockchain} with nonce {nonce_native},
                see {config.payment_config.safe_queue_url_native}.\n
                Overdrafts ({len(overdrafts)} new, {len(overdraft_repayments)} repaid) on
                {config.dune_config.dune_blockchain} with nonce {nonce_overdrafts},
                see {config.payment_config.safe_queue_url_native}.\n
                More details in thread"""
            ),
            sub_messages=log_saver_obj.get_values(),
        )


def main() -> None:
    """Generate transfers for an accounting period"""

    args = generic_script_init(description="Fetch Complete Reimbursement")

    config = AccountingConfig.from_network(Network(os.environ["NETWORK"]))

    accounting_period = AccountingPeriod(args.start)

    orderbook = MultiInstanceDBFetcher()
    dune = DuneFetcher(
        dune=DuneClient(config.dune_config.dune_api_key),
        blockchain=config.dune_config.dune_blockchain,
        period=accounting_period,
    )

    log.info(
        f"Blockrange for accounting period {accounting_period} is from {dune.start_block} to "
        f"{dune.end_block}."
    )

    log_saver.print(
        f"The data aggregated can be visualized at\n{dashboard_url(accounting_period, config)}",
        category=Category.GENERAL,
    )

    payout_temp = construct_payouts(
        orderbook=orderbook,
        dune=dune,
        config=config,
    )  # this is a PeriodPayouts object now

    payout_transfers_temp = payout_temp.transfers
    payout_overdrafts = payout_temp.overdrafts
    payout_overdraft_repayments = payout_temp.overdraft_repayments

    payout_transfers_cow = []
    payout_transfers_native = []
    wrapped_native_token = Token(config.payment_config.wrapped_native_token_address, 18)
    for tr in payout_transfers_temp:
        if tr.token is None or tr.token == wrapped_native_token:
            if tr.amount_wei >= config.payment_config.min_native_token_transfer:
                payout_transfers_native.append(tr)
        else:
            if tr.amount_wei >= config.payment_config.min_cow_transfer:
                payout_transfers_cow.append(tr)

    if args.post_tx:
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        ssl_context.verify_mode = ssl.CERT_REQUIRED
        slack_client = WebClient(
            token=config.io_config.slack_token,
            # https://stackoverflow.com/questions/59808346/python-3-slack-client-ssl-sslcertverificationerror
            ssl=ssl_context,
        )
        auto_propose(
            transfers_cow=payout_transfers_cow,
            transfers_native=payout_transfers_native,
            overdrafts=payout_overdrafts,
            overdraft_repayments=payout_overdraft_repayments,
            log_saver_obj=log_saver,
            slack_client=slack_client,
            dry_run=args.dry_run,
            config=config,
        )
    elif args.send_to_slack:
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        ssl_context.verify_mode = ssl.CERT_REQUIRED
        slack_client = WebClient(
            token=config.io_config.slack_token,
            # https://stackoverflow.com/questions/59808346/python-3-slack-client-ssl-sslcertverificationerror
            ssl=ssl_context,
        )
        manual_propose(
            transfers_cow=payout_transfers_cow,
            transfers_native=payout_transfers_native,
            overdrafts=payout_overdrafts,
            overdraft_repayments=payout_overdraft_repayments,
            period=dune.period,
            config=config,
            send_to_slack=args.send_to_slack,
            slack_client=slack_client,
            log_saver_obj=log_saver,
        )
    else:
        manual_propose(
            transfers_cow=payout_transfers_cow,
            transfers_native=payout_transfers_native,
            overdrafts=payout_overdrafts,
            overdraft_repayments=payout_overdraft_repayments,
            period=dune.period,
            config=config,
        )


if __name__ == "__main__":
    main()
