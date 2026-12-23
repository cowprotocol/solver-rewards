import unittest
from unittest.mock import MagicMock, patch

from dune_client.types import Address
from eth_typing import URI
from safe_eth.eth import EthereumClient

from src.abis.load import weth9
from src.config import Network, PaymentConfig
from src.fetch.transfer_file import Transfer
from src.models.token import Token
from src.multisend import build_encoded_multisend, prepend_unwrap_if_necessary


class TestMultiSend(unittest.TestCase):
    def setUp(self) -> None:
        node_url = "https://ethereum-rpc.publicnode.com"
        self.client = EthereumClient(URI(node_url))
        self.payment_config = PaymentConfig.from_network(Network.MAINNET)

    def test_prepend_unwrap(self):
        safe_address = self.payment_config.payment_safe_address_native
        eth_balance = self.client.get_balance(safe_address)
        weth = weth9(self.client.w3, self.payment_config.wrapped_native_token_address)

        weth_unwrap_amount = 1
        transactions = [
            Transfer(
                token=None,
                recipient=Address.zero(),
                amount_wei=eth_balance
                + weth_unwrap_amount,  # More ETH than account has!
            ).as_multisend_tx()
        ]
        transactions = prepend_unwrap_if_necessary(
            self.client,
            safe_address,
            transactions,
            self.payment_config.wrapped_native_token_address,
            skip_validation=True,
            wrapped_amount=0,
        )

        self.assertEqual(2, len(transactions))
        unwrap = transactions[0]
        self.assertEqual(weth.address, unwrap.to)

        unwrap_method_id = "0x2e1a7d4d"
        # 32-byte hex encoding of weth balance
        hex_weth_unwrap_amount = hex(weth_unwrap_amount)[2:].rjust(64, "0")
        self.assertEqual(
            f"{unwrap_method_id.lstrip('0x')}{hex_weth_unwrap_amount}",
            unwrap.data.hex().lstrip("0x"),
        )

    def test_prepend_unwrap_error(self):
        many_eth = 99999999 * 10**18
        safe_address = self.payment_config.payment_safe_address_native
        big_native_transfer = Transfer(
            token=None, recipient=Address.zero(), amount_wei=many_eth
        ).as_multisend_tx()

        with self.assertRaises(ValueError):
            # Nobody has that much ETH!
            prepend_unwrap_if_necessary(
                client=self.client,
                safe_address=safe_address,
                transactions=[big_native_transfer],
                wrapped_native_token=self.payment_config.wrapped_native_token_address,
                wrapped_amount=0,
            )

    def test_multisend_encoding(self):
        receiver = Address("0xde786877a10dbb7eba25a4da65aecf47654f08ab")
        cow_token = Token(self.payment_config.cow_token_address)
        self.assertEqual(
            build_encoded_multisend([], client=self.client),
            bytes.fromhex(
                "8d80ff0a"  # MethodID
                "0000000000000000000000000000000000000000000000000000000000000020"
                "0000000000000000000000000000000000000000000000000000000000000000",
            ),
        )

        native_transfer = Transfer(
            token=None, recipient=receiver, amount_wei=16
        ).as_multisend_tx()
        self.assertEqual(
            build_encoded_multisend([native_transfer], client=self.client),
            bytes.fromhex(
                "8d80ff0a"  # MethodID
                "0000000000000000000000000000000000000000000000000000000000000020"
                "0000000000000000000000000000000000000000000000000000000000000055"
                "00de786877a10dbb7eba25a4da65aecf47654f08ab0000000000000000000000"
                "0000000000000000000000000000000000000000100000000000000000000000"
                "0000000000000000000000000000000000000000000000000000000000000000",
            ),
        )
        erc20_transfer = Transfer(
            token=cow_token,
            recipient=receiver,
            amount_wei=15,
        ).as_multisend_tx()
        self.assertEqual(
            build_encoded_multisend([erc20_transfer], client=self.client),
            bytes.fromhex(
                "8d80ff0a"  # MethodID
                "0000000000000000000000000000000000000000000000000000000000000020"
                "0000000000000000000000000000000000000000000000000000000000000099"
                "00def1ca1fb7fbcdc777520aa7f396b4e015f497ab0000000000000000000000"
                "0000000000000000000000000000000000000000000000000000000000000000"
                "000000000000000000000000000000000000000044a9059cbb00000000000000"
                "0000000000de786877a10dbb7eba25a4da65aecf47654f08ab00000000000000"
                "0000000000000000000000000000000000000000000000000f00000000000000",
            ),
        )
        self.assertEqual(
            build_encoded_multisend(
                [erc20_transfer, native_transfer], client=self.client
            ),
            bytes.fromhex(
                "8d80ff0a"  # MethodID
                "0000000000000000000000000000000000000000000000000000000000000020"
                "00000000000000000000000000000000000000000000000000000000000000ee"
                "00def1ca1fb7fbcdc777520aa7f396b4e015f497ab0000000000000000000000"
                "0000000000000000000000000000000000000000000000000000000000000000"
                "000000000000000000000000000000000000000044a9059cbb00000000000000"
                "0000000000de786877a10dbb7eba25a4da65aecf47654f08ab00000000000000"
                "0000000000000000000000000000000000000000000000000f00de786877a10d"
                "bb7eba25a4da65aecf47654f08ab000000000000000000000000000000000000"
                "0000000000000000000000000010000000000000000000000000000000000000"
                "0000000000000000000000000000000000000000000000000000000000000000",
            ),
        )
        print(
            build_encoded_multisend(
                [native_transfer, erc20_transfer], client=self.client
            ),
        )
        self.assertEqual(
            build_encoded_multisend(
                [native_transfer, erc20_transfer], client=self.client
            ),
            bytes.fromhex(
                "8d80ff0a"  # MethodID
                "0000000000000000000000000000000000000000000000000000000000000020"
                "00000000000000000000000000000000000000000000000000000000000000ee"
                "00de786877a10dbb7eba25a4da65aecf47654f08ab0000000000000000000000"
                "0000000000000000000000000000000000000000100000000000000000000000"
                "00000000000000000000000000000000000000000000def1ca1fb7fbcdc77752"
                "0aa7f396b4e015f497ab00000000000000000000000000000000000000000000"
                "0000000000000000000000000000000000000000000000000000000000000000"
                "00000000000000000044a9059cbb000000000000000000000000de786877a10d"
                "bb7eba25a4da65aecf47654f08ab000000000000000000000000000000000000"
                "000000000000000000000000000f000000000000000000000000000000000000",
            ),
        )


class TestUnwrapWithWrappedTransfers(unittest.TestCase):
    """Payouts of 10 ETH, plus WETH transfers, from a safe with mocked balances"""

    def setUp(self) -> None:
        config = PaymentConfig.from_network(Network.MAINNET)
        self.safe_address = config.payment_safe_address_native
        self.weth_address = config.wrapped_native_token_address

    def prepend_unwrap(
        self, eth: int, weth: int, wrapped: int, skip_validation: bool = False
    ):
        client = MagicMock()
        client.get_balance.return_value = eth * 10**18
        weth_contract = MagicMock(address=self.weth_address)
        weth_contract.functions.balanceOf.return_value.call.return_value = weth * 10**18
        weth_contract.encode_abi.return_value = b""
        transactions = [
            Transfer(
                token=None, recipient=Address.zero(), amount_wei=10 * 10**18
            ).as_multisend_tx(),
            Transfer(
                token=Token(self.weth_address, 18),
                recipient=Address.zero(),
                amount_wei=wrapped * 10**18,
            ).as_multisend_tx(),
        ]
        with patch("src.multisend.weth9", return_value=weth_contract):
            result = prepend_unwrap_if_necessary(
                client,
                self.safe_address,
                transactions,
                self.weth_address,
                skip_validation=skip_validation,
                wrapped_amount=wrapped * 10**18,
            )
        return result, weth_contract

    def test_missing_weth_includes_wrapped_transfers(self):
        # 5 WETH to unwrap + 3 WETH to transfer
        for weth, missing in [(6, "2.0"), (2, "6.0")]:
            with self.subTest(weth=weth):
                with self.assertRaisesRegex(ValueError, f"Additional {missing} WETH"):
                    self.prepend_unwrap(eth=5, weth=weth, wrapped=3)

    def test_missing_weth_without_unwrap(self):
        with self.assertRaisesRegex(ValueError, "Additional 4.0 WETH"):
            self.prepend_unwrap(eth=100, weth=1, wrapped=5)

        with self.assertLogs("src.multisend", "WARNING") as logs:
            transactions, _ = self.prepend_unwrap(
                eth=100, weth=1, wrapped=5, skip_validation=True
            )
        self.assertIn("Additional 4.0 WETH", logs.output[0])
        self.assertEqual(2, len(transactions))  # nothing to unwrap

    def test_sufficient_balance(self):
        transactions, weth_contract = self.prepend_unwrap(eth=5, weth=8, wrapped=3)
        self.assertEqual(3, len(transactions))
        weth_contract.encode_abi.assert_called_once_with(
            abi_element_identifier="withdraw", args=[5 * 10**18]
        )

        transactions, _ = self.prepend_unwrap(eth=10, weth=3, wrapped=3)
        self.assertEqual(2, len(transactions))


if __name__ == "__main__":
    unittest.main()
