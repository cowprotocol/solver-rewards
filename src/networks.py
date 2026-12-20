"""Networks and the per-network constants that need no environment.

Everything here is a plain value: importing this module reads no environment variable, loads
no .env file and pulls in no third-party package. That is what lets both the payout script
(src.config) and the verification script (src.verification.compare_output_files, which must
run for a plain CSV comparison without NODE_URL and friends) take these values from one
place.
"""

from enum import Enum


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


# Wrapped native token per network. The payout script sends the protocol fee, the partner fee
# tax and the fees of partners in ProtocolFeeConfig.partners_with_wrapped_native_transfers in
# this token, as ERC-20 transfers inside the native-transfer multisend.
WRAPPED_NATIVE_TOKEN_ADDRESSES: dict[Network, str] = {
    Network.MAINNET: "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",
    Network.GNOSIS: "0xe91d153e0b41518a2ce8dd3d7944fa863463a97d",
    Network.ARBITRUM_ONE: "0x82af49447d8a07e3bd95bd0d56f35241523fbab1",
    Network.BASE: "0x4200000000000000000000000000000000000006",
    Network.AVALANCHE: "0xb31f66aa3c1e785363f0875a1b74e27b85fd66c7",  # wrapped AVAX
    Network.POLYGON: "0x0d500b1d8e8ef31e21c99d1db9a6444d3adf1270",  # wrapped POL
    Network.BNB: "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c",  # wrapped BNB
    Network.PLASMA: "0x6100e367285b01f48d07953803a2d8dca5d19873",  # wrapped XPL
    Network.INK: "0x4200000000000000000000000000000000000006",  # wrapped ETH
    Network.ROBINHOOD: "0x0bd7d308f8e1639fab988df18a8011f41eacad73",  # wrapped ETH
}

# The payout script drops transfers below these amounts instead of sending them. Both are in
# atoms (18 decimals for COW and for every native token) and are the same on every network.
MIN_COW_TRANSFER = 10**18  # 1 COW
MIN_NATIVE_TOKEN_TRANSFER = 10**6
