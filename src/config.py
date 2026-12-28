"""Config for solver accounting."""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from fractions import Fraction
from pathlib import Path

from eth_typing.evm import ChecksumAddress
from dotenv import load_dotenv
from dune_client.types import Address
from safe_eth.eth.ethereum_network import EthereumNetwork
from web3 import Web3

load_dotenv()


class Network(Enum):
    """Network class for networks supported by the accounting."""

    # As the script is proposing COW transfers for all chains on mainnet based on a nonce shift
    # that is chain-dependent
    MAINNET = "mainnet"
    BASE = "base"
    ARBITRUM_ONE = "arbitrum"
    BNB = "bnb"
    AVALANCHE = "avalanche"
    POLYGON = "polygon"
    GNOSIS = "gnosis"
    PLASMA = "plasma"
    INK = "ink"
    ROBINHOOD = "robinhood"


@dataclass(frozen=True)
class RewardConfig:
    """Configuration for reward mechanism."""

    reward_token_address: Address
    quote_reward_cow: int
    quote_reward_cap_native: int
    service_fee_factor: Fraction

    @staticmethod
    def from_network(network: Network) -> RewardConfig:
        """Initialize reward config for a given network."""
        service_fee_factor = Fraction(10, 100)
        reward_token_address = Address("0xDEf1CA1fb7FBcDC777520aa7f396b4E015F497aB")
        match network:
            case Network.MAINNET:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 7 * 10**14
            case Network.GNOSIS:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 15 * 10**16
            case Network.ARBITRUM_ONE:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 24 * 10**13
            case Network.BASE:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 24 * 10**13
            case Network.AVALANCHE:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 6 * 10**15
            case Network.POLYGON:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 6 * 10**17
            case Network.BNB:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 1 * 10**15
            case Network.PLASMA:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 6 * 10**17
            case Network.INK:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 3 * 10**13
            case Network.ROBINHOOD:
                quote_reward_cow = 6 * 10**18
                quote_reward_cap_native = 3 * 10**13
            case _:
                raise ValueError(f"No reward config set up for network {network}.")
        return RewardConfig(
            reward_token_address=reward_token_address,
            quote_reward_cow=quote_reward_cow,
            quote_reward_cap_native=quote_reward_cap_native,
            service_fee_factor=service_fee_factor,
        )


@dataclass(frozen=True)
class ProtocolFeeConfig:
    """Configuration for protocol and partner fees.

    Attributes:
    protocol_fee_safe -- address to forward protocol fees to
    """

    protocol_fee_safe: Address
    partners_with_wrapped_native_transfers: list[Address]

    @staticmethod
    def from_network(network: Network) -> ProtocolFeeConfig:
        """Initialize protocol fee config for a given network."""
        partners_with_wrapped_native_transfers: list[Address] = [
            Address("0x0A61B9F341a3ec8a8112D7dD6FBBC62B7FDF437e")
        ]
        match network:
            case Network.MAINNET:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case Network.GNOSIS:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case Network.ARBITRUM_ONE:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case Network.BASE:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case Network.AVALANCHE:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case Network.POLYGON:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case Network.BNB:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case Network.PLASMA:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case Network.INK:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case Network.ROBINHOOD:
                protocol_fee_safe = Address(
                    "0x22af3D38E50ddedeb7C47f36faB321eC3Bb72A76"
                )
            case _:
                raise ValueError(
                    f"No protocol fee safe config set up for network {network}."
                )

        return ProtocolFeeConfig(
            protocol_fee_safe=protocol_fee_safe,
            partners_with_wrapped_native_transfers=partners_with_wrapped_native_transfers,
        )


@dataclass(frozen=True)
class BufferAccountingConfig:
    """Configuration for buffer accounting."""

    send_buffers_to_rewards_address_pools: list[Address]

    @staticmethod
    def from_network() -> BufferAccountingConfig:
        """Initialize buffer accounting config for a given network."""
        send_buffers_to_rewards_address_pools = [
            Address(
                "0x5d4020b9261f01b6f8a45db929704b0ad6f5e9e6"
            ),  # CoW DAO bonding pool
            Address(
                "0x0deb0ae9c4399c51289adb1f3ed83557a56df657"
            ),  # Rizzolver bonding pool
            Address(
                "0x31ac3eb9bd408cc40d94f74d18877b416c2a5169"
            ),  # New Rizzolver bonding pool
            Address(
                "0x7719c9c0d35d460b00487a1744394e9525e8a42c"
            ),  # Fractal bonding pool
        ]

        return BufferAccountingConfig(
            send_buffers_to_rewards_address_pools=send_buffers_to_rewards_address_pools,
        )


@dataclass(frozen=True)
class HodlConfig:
    """Configuration for splitting COW rewards between reward target and a HODL safe.
    It only applies to solvers within the CoW DAO bonding pool; equivalently, for solvers
    with the service fee enabled. For these solvers, `hodl_share` of every COW transfer goes
    to the solver's HODL safe (from the analytics db view `hodl_safes_table`) and the rest
    to the reward target. Exception: Tsolver has no HODL safe and receives all of its COW
    at its reward target, even with the service fee enabled.
    """

    hodl_share: Fraction
    hodl_safes_table: str

    @staticmethod
    def from_network() -> HodlConfig:
        """Initialize HODL config."""
        return HodlConfig(
            hodl_share=Fraction(20, 100),
            hodl_safes_table="stg_hodl_safes",
        )


@dataclass(frozen=True)
class OrderbookConfig:
    """Configuration for orderbook fetcher"""

    analytics_db_url: str
    network_db_name: str
    schema: str

    @staticmethod
    def from_network(network: Network) -> OrderbookConfig:
        """Initialize orderbook config from environment variables."""
        analytics_db_url = os.environ.get("ANALYTICS_DB_URL", "")
        schema = "dbt"
        match network:
            case Network.MAINNET:
                network_db_name = "mainnet"
            case Network.GNOSIS:
                network_db_name = "xdai"
            case Network.ARBITRUM_ONE:
                network_db_name = "arbitrum-one"
            case Network.BASE:
                network_db_name = "base"
            case Network.AVALANCHE:
                network_db_name = "avalanche"
            case Network.POLYGON:
                network_db_name = "polygon"
            case Network.BNB:
                network_db_name = "bnb"
            case Network.PLASMA:
                network_db_name = "plasma"
            case Network.INK:
                network_db_name = "ink"
            case Network.ROBINHOOD:
                network_db_name = "robinhood"
            case _:
                raise ValueError(
                    f"No orderbook data base config set up for network {network}."
                )

        return OrderbookConfig(
            analytics_db_url=analytics_db_url,
            network_db_name=network_db_name,
            schema=schema,
        )


@dataclass(frozen=True)
class DuneConfig:
    """Configuration for DuneFetcher."""

    dune_api_key: str
    dune_blockchain: str

    @staticmethod
    def from_network(network: Network) -> DuneConfig:
        """Initialize dune config for a given network."""
        dune_api_key = os.environ.get("DUNE_API_KEY", "")
        match network:
            case Network.MAINNET:
                dune_blockchain = "ethereum"
            case Network.GNOSIS:
                dune_blockchain = "gnosis"
            case Network.ARBITRUM_ONE:
                dune_blockchain = "arbitrum"
            case Network.BASE:
                dune_blockchain = "base"
            case Network.AVALANCHE:
                dune_blockchain = "avalanche_c"
            case Network.POLYGON:
                dune_blockchain = "polygon"
            case Network.BNB:
                dune_blockchain = "bnb"
            case Network.PLASMA:
                dune_blockchain = "plasma"
            case Network.INK:
                dune_blockchain = "ink"
            case Network.ROBINHOOD:
                dune_blockchain = "robinhood"
            case _:
                raise ValueError(f"No dune config set up for network {network}.")

        return DuneConfig(dune_api_key=dune_api_key, dune_blockchain=dune_blockchain)


@dataclass(frozen=True)
class NodeConfig:
    """Configuration for web3 node."""

    node_url: str
    node_url_mainnet: str

    @staticmethod
    def from_env() -> NodeConfig:
        """Initialize node config from environment variables."""
        node_url = os.environ.get("NODE_URL", "")
        node_url_mainnet = os.environ.get("NODE_URL_MAINNET", "")
        return NodeConfig(node_url=node_url, node_url_mainnet=node_url_mainnet)


@dataclass(frozen=True)
class PaymentConfig:
    """Configuration of payment."""

    # pylint: disable=too-many-instance-attributes

    network: EthereumNetwork
    cow_token_address: Address
    payment_safe_address_cow: ChecksumAddress
    payment_safe_address_native: ChecksumAddress
    signing_key: str | None
    nonce_modifier: int
    safe_queue_url_cow: str
    safe_queue_url_native: str
    verification_docs_url: str
    wrapped_native_token_address: ChecksumAddress
    wrapped_eth_address: Address
    min_native_token_transfer: int
    min_cow_transfer: int

    @staticmethod
    def from_network(network: Network) -> PaymentConfig:
        """Initialize payment config for a given network."""
        # pylint: disable=too-many-locals,too-many-statements
        signing_key = os.getenv("PROPOSER_PK")
        if signing_key == "":
            signing_key = None

        docs_url = "https://www.notion.so/cownation/Solver-Payouts-3dfee64eb3d449ed8157a652cc817a8c"

        cow_token_address = Address("0xDEf1CA1fb7FBcDC777520aa7f396b4E015F497aB")
        payment_safe_address_cow = Web3.to_checksum_address(
            os.environ.get(
                "PAYOUTS_SAFE_ADDRESS_MAINNET",
                "",
            )
        )
        native_safe_address = os.environ.get("PAYOUTS_SAFE_ADDRESS", "")
        if not native_safe_address and network == Network.MAINNET:
            # Only on mainnet: on other networks, a missing address has to fail instead of
            # silently using the address of the mainnet Safe.
            native_safe_address = payment_safe_address_cow
        payment_safe_address_native = Web3.to_checksum_address(native_safe_address)

        # mainnet transaction nonces are increased by this modifier to allow for proposing
        # multiple transactions on mainnet
        nonce_modifier_dict = {
            network: idx for idx, network in enumerate(reversed(list(Network)), start=0)
        }
        nonce_modifier = int(
            os.environ.get(
                "NONCE_MODIFIER",
                nonce_modifier_dict[network],
            )
        )

        match network:
            case Network.MAINNET:
                payment_network = EthereumNetwork.MAINNET
                short_name = "eth"

                wrapped_native_token_address = Web3.to_checksum_address(
                    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
                )
                wrapped_eth_address = Address(
                    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 1 * 10**18  # 1 COW

            case Network.GNOSIS:
                payment_network = EthereumNetwork.GNOSIS
                short_name = "gno"

                wrapped_native_token_address = Web3.to_checksum_address(
                    "0xe91d153e0b41518a2ce8dd3d7944fa863463a97d"
                )
                wrapped_eth_address = Address(
                    "0x6a023ccd1ff6f2045c3309768ead9e68f978f6e1"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 10**18  # 1 COW

            case Network.ARBITRUM_ONE:
                payment_network = EthereumNetwork.ARBITRUM_ONE
                short_name = "arb1"

                wrapped_native_token_address = Web3.to_checksum_address(
                    "0x82af49447d8a07e3bd95bd0d56f35241523fbab1"
                )
                wrapped_eth_address = Address(
                    "0x82af49447d8a07e3bd95bd0d56f35241523fbab1"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 10**18  # 1 COW

            case Network.BASE:
                payment_network = EthereumNetwork.BASE
                short_name = "base"

                wrapped_native_token_address = Web3.to_checksum_address(
                    "0x4200000000000000000000000000000000000006"
                )
                wrapped_eth_address = Address(
                    "0x4200000000000000000000000000000000000006"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 10**18  # 1 COW

            case Network.AVALANCHE:
                payment_network = EthereumNetwork.AVALANCHE_C_CHAIN
                short_name = "avax"

                cow_token_address = Address(  # dummy address
                    "0x0000000000000000000000000000000000000006"
                )
                wrapped_native_token_address = Web3.to_checksum_address(  # wrapped AVAX
                    "0xB31f66AA3C1e785363F0875A1B74E27b85FD66c7"
                )
                wrapped_eth_address = Address(  # real address
                    "0x49D5c2BdFfac6CE2BFdB6640F4F80f226bc10bAB"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 10**18  # 1 COW

            case Network.POLYGON:
                payment_network = EthereumNetwork.POLYGON
                short_name = "matic"

                cow_token_address = Address(  # dummy address
                    "0x0000000000000000000000000000000000000006"
                )
                wrapped_native_token_address = Web3.to_checksum_address(  # wrapped POL
                    "0x0d500B1d8E8eF31E21C99d1Db9A6444d3ADf1270"
                )
                wrapped_eth_address = Address(  # real address
                    "0x7ceB23fD6bC0adD59E62ac25578270cFf1b9f619"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 10**18  # 1 COW

            case Network.BNB:
                payment_network = EthereumNetwork.BNB_SMART_CHAIN_MAINNET
                short_name = "bnb"

                cow_token_address = Address(  # dummy address
                    "0x0000000000000000000000000000000000000006"
                )
                wrapped_native_token_address = Web3.to_checksum_address(  # wrapped BNB
                    "0xbb4CdB9CBd36B01bD1cBaEBF2De08d9173bc095c"
                )
                wrapped_eth_address = Address(  # real address
                    "0x4db5a66e937a9f4473fa95b1caf1d1e1d62e29ea"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 10**18  # 1 COW

            case Network.PLASMA:
                payment_network = EthereumNetwork.PLASMA_MAINNET
                short_name = "plasma"

                cow_token_address = Address(  # dummy address
                    "0x0000000000000000000000000000000000000006"
                )
                wrapped_native_token_address = Web3.to_checksum_address(  # wrapped XPL
                    "0x6100e367285b01f48d07953803a2d8dca5d19873"
                )
                wrapped_eth_address = Address(  # real address
                    "0x9895d81bb462a195b4922ed7de0e3acd007c32cb"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 10**18  # 1 COW

            case Network.INK:
                payment_network = EthereumNetwork.INK
                short_name = "ink"

                cow_token_address = Address(  # dummy address
                    "0x0000000000000000000000000000000000000006"
                )
                wrapped_native_token_address = Web3.to_checksum_address(  # wrapped ETH
                    "0x4200000000000000000000000000000000000006"
                )
                wrapped_eth_address = Address(  # real address
                    "0x4200000000000000000000000000000000000006"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 10**18  # 1 COW

            case Network.ROBINHOOD:
                payment_network = EthereumNetwork.ROBINHOOD_CHAIN
                short_name = "robinhood"

                cow_token_address = Address(  # dummy address
                    "0x0000000000000000000000000000000000000006"
                )
                wrapped_native_token_address = Web3.to_checksum_address(  # wrapped ETH
                    "0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73"
                )
                wrapped_eth_address = Address(  # real address
                    "0x0Bd7D308f8E1639FAb988df18A8011f41EAcAD73"
                )
                min_native_token_transfer = 10**6
                min_cow_transfer = 10**18  # 1 COW
            case _:
                raise ValueError(f"No payment config set up for network {network}.")

        safe_queue_url_cow = (
            f"https://app.safe.global/transactions/queue?safe=eth:"
            f"{payment_safe_address_cow}"
        )

        safe_queue_url_native = (
            f"https://app.safe.global/transactions/queue?safe="
            f"{short_name}:{payment_safe_address_native}"
        )

        return PaymentConfig(
            network=payment_network,
            cow_token_address=cow_token_address,
            payment_safe_address_cow=payment_safe_address_cow,
            payment_safe_address_native=payment_safe_address_native,
            signing_key=signing_key,
            nonce_modifier=nonce_modifier,
            safe_queue_url_cow=safe_queue_url_cow,
            safe_queue_url_native=safe_queue_url_native,
            verification_docs_url=docs_url,
            wrapped_native_token_address=wrapped_native_token_address,
            wrapped_eth_address=wrapped_eth_address,
            min_native_token_transfer=min_native_token_transfer,
            min_cow_transfer=min_cow_transfer,
        )


@dataclass(frozen=True)
class IOConfig:
    """Configuration of input and output."""

    # pylint: disable=too-many-instance-attributes

    network: Network
    log_config_file: Path
    project_root_dir: Path
    query_dir: Path
    csv_output_dir: Path
    dashboard_dir: Path
    slack_channel: str | None
    slack_token: str | None

    @staticmethod
    def from_env() -> IOConfig:
        """Initialize io config from environment variables."""
        network = Network(os.getenv("NETWORK"))
        slack_channel = os.getenv("SLACK_CHANNEL", None)
        slack_token = os.getenv("SLACK_TOKEN", None)

        project_root_dir = Path(__file__).parent.parent
        file_out_dir = project_root_dir / Path("out")
        log_config_file = project_root_dir / Path("logging.conf")
        query_dir = project_root_dir / Path("queries")
        dashboard_dir = project_root_dir / Path("dashboards/solver-rewards-accounting")

        return IOConfig(
            network=network,
            project_root_dir=project_root_dir,
            log_config_file=log_config_file,
            query_dir=query_dir,
            csv_output_dir=file_out_dir,
            dashboard_dir=dashboard_dir,
            slack_channel=slack_channel,
            slack_token=slack_token,
        )


@dataclass(frozen=True)
class OverdraftConfig:
    """Configuration for the overdrafts management contract."""

    contract_address: Address

    @staticmethod
    def from_network(network: Network) -> OverdraftConfig:
        """Initialize overdraft config from environment variables."""
        match network:
            case (
                Network.MAINNET
                | Network.GNOSIS
                | Network.ARBITRUM_ONE
                | Network.BASE
                | Network.AVALANCHE
                | Network.POLYGON
                | Network.BNB
                | Network.PLASMA
                | Network.INK
                | Network.ROBINHOOD
            ):
                contract_address = Address("0x8Fd67Ea651329fD142D7Cfd8e90406F133F26E8a")
            case _:
                raise ValueError(f"No overdraft config set up for network {network}.")

        return OverdraftConfig(
            contract_address=contract_address,
        )


@dataclass(frozen=True)
class AccountingConfig:
    """Full configuration for solver accounting."""

    # pylint: disable=too-many-instance-attributes

    payment_config: PaymentConfig
    orderbook_config: OrderbookConfig
    dune_config: DuneConfig
    node_config: NodeConfig
    reward_config: RewardConfig
    protocol_fee_config: ProtocolFeeConfig
    buffer_accounting_config: BufferAccountingConfig
    hodl_config: HodlConfig
    io_config: IOConfig
    overdraft_config: OverdraftConfig

    @staticmethod
    def from_network(network: Network) -> AccountingConfig:
        """Initialize accounting config for a given network."""

        return AccountingConfig(
            payment_config=PaymentConfig.from_network(network),
            orderbook_config=OrderbookConfig.from_network(network),
            dune_config=DuneConfig.from_network(network),
            node_config=NodeConfig.from_env(),
            reward_config=RewardConfig.from_network(network),
            protocol_fee_config=ProtocolFeeConfig.from_network(network),
            buffer_accounting_config=BufferAccountingConfig.from_network(),
            hodl_config=HodlConfig.from_network(),
            io_config=IOConfig.from_env(),
            overdraft_config=OverdraftConfig.from_network(network),
        )


@dataclass(frozen=True)
class SolanaAccountingConfig:
    """Configuration for Solana solver accounting.

    Solana is deliberately not part of `Network`: its native token transfers do not use the
    EVM machinery (Safe multisends, overdrafts contract), and adding it to the enum would
    shift the default mainnet nonce modifiers of all other networks.

    Payouts follow the EVM logic: rewards are paid in COW on mainnet (proposed to the mainnet
    payouts Safe, like the COW transfers of the EVM networks), slippage and protocol/partner
    fees in SOL on Solana (proposed to the Squads multisig). Overdrafts are computed as in
    the dbt models of Solana (quote rewards count against them) and, as there is no overdrafts
    contract on Solana, only reported.
    """

    # pylint: disable=too-many-instance-attributes

    network_name: str
    analytics_db_url: str
    network_db_name: str
    schema: str
    table_name: str
    environments: tuple[str, ...]
    native_token_decimals: int
    min_native_token_transfer: int
    csv_output_dir: Path
    slack_channel: str | None
    slack_token: str | None
    rpc_url: str
    squads_multisig_address: str
    squads_vault_index: int
    squads_vault_address: str
    proposer_private_key: str | None
    proposer_keypair_path: Path | None
    max_transfers_per_proposal: int
    partner_fees_table: str
    dbt_solver_transfers_table: str
    protocol_fee_recipient: str
    cow_token_address: Address
    min_cow_transfer: int
    service_fee_factor: Fraction
    hodl_share: Fraction
    hodl_safes_db_name: str
    hodl_safes_table: str
    cow_nonce_modifier: int

    @property
    def squads_transactions_url(self) -> str:
        """Squads UI page listing the transactions of the multisig"""
        return f"https://app.squads.so/squads/{self.squads_vault_address}/transactions"

    @staticmethod
    def from_env() -> SolanaAccountingConfig:
        """Initialize Solana accounting config from environment variables."""
        project_root_dir = Path(__file__).parent.parent
        return SolanaAccountingConfig(
            network_name="solana",
            analytics_db_url=os.environ.get("ANALYTICS_DB_URL", ""),
            network_db_name="solana",
            schema="dbt",
            table_name="fct_solana_data_per_solver_and_accounting_period",
            environments=("prod",),  # there is no staging (barn) database on Solana
            native_token_decimals=9,  # amounts are in lamports
            min_native_token_transfer=10**4,  # 0.00001 SOL
            csv_output_dir=project_root_dir / Path("out"),
            slack_channel=os.getenv("SLACK_CHANNEL", None),
            slack_token=os.getenv("SLACK_TOKEN", None),
            rpc_url=os.getenv("SOLANA_NODE_URL", "https://api.mainnet-beta.solana.com"),
            # Squads v4 multisig account (shown in the settings of the Squads UI), and the
            # index and address of its vault holding the funds (the address in the UI's URLs)
            squads_multisig_address=os.getenv(
                "SOLANA_PAYOUTS_MULTISIG_ADDRESS",
                "CrSbkzBtCgm5y2oqB7zCrcxKqtSLFsBSk8DiP1PHSXK2",
            ),
            squads_vault_index=int(os.getenv("SOLANA_PAYOUTS_VAULT_INDEX", "0")),
            squads_vault_address=os.getenv(
                "SOLANA_PAYOUTS_VAULT_ADDRESS",
                "AwardVwXauUJK8KNdsPij6i5qBoiZjtDPpXfTNkUrGVx",
            ),
            # base58 secret key, as exported by Phantom/Backpack
            proposer_private_key=os.getenv("SOLANA_PROPOSER_PK") or None,
            # alternatively, a solana-keygen JSON keypair file
            proposer_keypair_path=(
                Path(os.environ["SOLANA_PROPOSER_KEYPAIR"]).expanduser()
                if os.getenv("SOLANA_PROPOSER_KEYPAIR")
                else None
            ),
            # keeps both the proposal and the later execution below the transaction
            # size limit of 1232 bytes
            max_transfers_per_proposal=10,
            partner_fees_table="fct_solana_partner_and_protocol_fees",
            # transfers as computed by dbt, to cross check the payouts computed here
            dbt_solver_transfers_table="fct_solana_accounting_period_solver_transfer",
            # receives the protocol fees (net of partner fees) and the partner fee cut
            protocol_fee_recipient=os.getenv(
                "SOLANA_PROTOCOL_FEE_RECIPIENT",
                "587C1h79Cht1q689DrUtWajBFPFLNh81azqYZCuB2GxD",
            ),
            # COW rewards are paid on mainnet, with the same parameters as on EVM networks
            cow_token_address=RewardConfig.from_network(
                Network.MAINNET
            ).reward_token_address,
            min_cow_transfer=10**18,  # 1 COW, as on EVM networks
            service_fee_factor=RewardConfig.from_network(
                Network.MAINNET
            ).service_fee_factor,
            hodl_share=HodlConfig.from_network().hodl_share,
            hodl_safes_db_name=OrderbookConfig.from_network(
                Network.MAINNET
            ).network_db_name,
            hodl_safes_table=HodlConfig.from_network().hodl_safes_table,
            # nonce of the COW transfers in the mainnet payouts Safe: current nonce plus
            # this modifier, after the transactions of the EVM networks (the mainnet run
            # uses modifiers 9 to 12). Not NONCE_MODIFIER: a value set for an EVM network
            # would put the Solana transaction in the slot of that network.
            cow_nonce_modifier=int(os.getenv("SOLANA_NONCE_MODIFIER", "13")),
        )


web3 = Web3(Web3.HTTPProvider(NodeConfig.from_env().node_url))
