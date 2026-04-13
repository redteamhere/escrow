from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import httpx
from eth_account import Account
from web3 import Web3
from web3.contract import Contract
from web3.exceptions import TransactionNotFound

from security import SecretBox, safe_equals

if TYPE_CHECKING:
    from config import Settings
    from database import Database


LOGGER = logging.getLogger(__name__)

ERC20_ABI: list[dict[str, Any]] = [
    {
        "constant": True,
        "inputs": [{"name": "_owner", "type": "address"}],
        "name": "balanceOf",
        "outputs": [{"name": "balance", "type": "uint256"}],
        "payable": False,
        "stateMutability": "view",
        "type": "function",
    },
    {
        "constant": False,
        "inputs": [
            {"name": "_to", "type": "address"},
            {"name": "_value", "type": "uint256"},
        ],
        "name": "transfer",
        "outputs": [{"name": "", "type": "bool"}],
        "payable": False,
        "stateMutability": "nonpayable",
        "type": "function",
    },
]


@dataclass(slots=True)
class TradeWallet:
    address: str
    encrypted_private_key: str
    encrypted_mnemonic: str | None


class PaymentService:
    """Handles wallet generation, Alchemy webhook registration, and escrow payout release."""

    def __init__(self, settings: "Settings", db: "Database", secret_box: SecretBox) -> None:
        self.settings = settings
        self.db = db
        self.secret_box = secret_box
        self._w3 = Web3(Web3.HTTPProvider(self.settings.rpc_url.get_secret_value()))
        self._token_contract = self._w3.eth.contract(
            address=self.checksum(self.settings.token_contract_address),
            abi=ERC20_ABI,
        )
        self._treasury_account = Account.from_key(
            self.settings.treasury_private_key.get_secret_value()
        )

    @staticmethod
    def checksum(address: str) -> str:
        return Web3.to_checksum_address(address)

    @staticmethod
    def normalize(address: str) -> str:
        return address.lower()

    def generate_trade_wallet(self) -> TradeWallet:
        mnemonic: str | None = None
        if self.settings.generate_trade_mnemonics:
            Account.enable_unaudited_hdwallet_features()
            account, mnemonic = Account.create_with_mnemonic()
        else:
            account = Account.create()

        private_key = account.key.hex()
        return TradeWallet(
            address=account.address,
            encrypted_private_key=self.secret_box.encrypt(private_key),
            encrypted_mnemonic=self.secret_box.encrypt(mnemonic) if mnemonic else None,
        )

    async def register_trade_address(self, address: str) -> None:
        webhook_id = await self._resolve_webhook_id()
        async with httpx.AsyncClient(timeout=20.0) as client:
            if webhook_id is None:
                payload = {
                    "network": self.settings.alchemy_network,
                    "webhook_type": "ADDRESS_ACTIVITY",
                    "webhook_url": self.settings.webhook_url,
                    "addresses": [address],
                }
                response = await client.post(
                    "https://dashboard.alchemy.com/api/create-webhook",
                    headers=self._alchemy_headers(),
                    json=payload,
                )
                response.raise_for_status()
                data = response.json()
                created = data.get("data", data)
                webhook_id = str(created["id"])
                await self.db.set_service_setting("alchemy_webhook_id", webhook_id)

                signing_key = created.get("signing_key")
                if signing_key:
                    await self.db.set_service_setting("alchemy_webhook_signing_key", signing_key)
                return

            payload = {
                "webhook_id": webhook_id,
                "addresses_to_add": [address],
                "addresses_to_remove": [],
            }
            response = await client.patch(
                "https://dashboard.alchemy.com/api/update-webhook-addresses",
                headers=self._alchemy_headers(),
                json=payload,
            )
            response.raise_for_status()

    async def unregister_trade_address(self, address: str) -> None:
        webhook_id = await self._resolve_webhook_id()
        if webhook_id is None:
            return

        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.patch(
                "https://dashboard.alchemy.com/api/update-webhook-addresses",
                headers=self._alchemy_headers(),
                json={
                    "webhook_id": webhook_id,
                    "addresses_to_add": [],
                    "addresses_to_remove": [address],
                },
            )
            if response.is_error:
                LOGGER.warning("Failed to unregister deposit address %s: %s", address, response.text)

    async def validate_webhook_signature(self, body: bytes, signature: str | None) -> bool:
        if not signature:
            return False

        signing_key = await self._resolve_signing_key()
        if not signing_key:
            return False

        digest = hmac.new(
            signing_key.encode("utf-8"),
            body,
            hashlib.sha256,
        ).hexdigest()
        return safe_equals(digest, signature)

    async def process_alchemy_payload(self, payload: dict[str, Any]) -> list[int]:
        event_id = str(payload.get("id") or "")
        if not event_id:
            return []

        claimed = await self.db.claim_webhook_event(event_id, payload)
        if not claimed:
            return []

        funded_trade_ids: list[int] = []
        activities = payload.get("event", {}).get("activity", [])
        for activity in activities:
            to_address = activity.get("toAddress")
            if not to_address:
                continue

            trade = await self.db.get_trade_by_deposit_address(str(to_address))
            if trade is None:
                continue

            raw_contract = activity.get("rawContract") or {}
            contract_address = raw_contract.get("address")
            if not contract_address:
                continue

            if self.normalize(str(contract_address)) != self.normalize(
                self.settings.token_contract_address
            ):
                continue

            paid_amount = self._activity_amount(activity)
            expected_amount = Decimal(str(trade["amount"]))
            tolerance = Decimal(str(self.settings.min_confirmed_amount_tolerance))
            if paid_amount + tolerance < expected_amount:
                continue

            tx_hash = str(activity.get("hash") or "")
            if not tx_hash:
                continue

            marked = await self.db.mark_trade_funded_if_pending(
                int(trade["id"]),
                paid_amount=paid_amount,
                deposit_tx_hash=tx_hash,
            )
            if marked:
                funded_trade_ids.append(int(trade["id"]))

        return funded_trade_ids

    async def release_trade(self, trade: dict[str, Any], seller_payout_address: str) -> str:
        deposit_private_key = self.secret_box.decrypt(str(trade["encrypted_deposit_private_key"]))
        deposit_account = Account.from_key(deposit_private_key)
        seller_address = self.checksum(seller_payout_address)
        amount = Decimal(str(trade["paid_amount"] or trade["amount"]))

        await asyncio.to_thread(self._sponsor_gas_if_needed, deposit_account.address)
        tx_hash = await asyncio.to_thread(
            self._transfer_erc20_from_trade_wallet,
            deposit_account,
            seller_address,
            amount,
        )
        await self.unregister_trade_address(str(trade["deposit_address"]))
        return tx_hash

    def _transfer_erc20_from_trade_wallet(
        self,
        deposit_account: Any,
        seller_payout_address: str,
        amount: Decimal,
    ) -> str:
        token_units = self._to_token_units(amount)
        token_balance = self._token_balance_of(deposit_account.address)
        if token_balance < token_units:
            raise RuntimeError("Trade wallet balance is lower than expected payout amount")

        transaction = self._token_contract.functions.transfer(
            seller_payout_address,
            token_units,
        ).build_transaction(
            {
                "from": deposit_account.address,
                "chainId": self.settings.chain_id,
                "nonce": self._w3.eth.get_transaction_count(deposit_account.address),
                **self._fee_fields(),
            }
        )
        if "gas" not in transaction:
            transaction["gas"] = self._w3.eth.estimate_gas(transaction)

        signed = deposit_account.sign_transaction(transaction)
        tx_hash = self._w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = self._wait_for_receipt(tx_hash.hex())
        if receipt["status"] != 1:
            raise RuntimeError("ERC20 payout transaction reverted on-chain")
        return tx_hash.hex()

    def _sponsor_gas_if_needed(self, address: str) -> None:
        current_balance = self._w3.eth.get_balance(address)
        required_balance = self._w3.to_wei(self.settings.gas_sponsor_amount_eth, "ether")
        if current_balance >= required_balance:
            return

        transaction = {
            "from": self._treasury_account.address,
            "to": self.checksum(address),
            "value": required_balance - current_balance,
            "chainId": self.settings.chain_id,
            "nonce": self._w3.eth.get_transaction_count(self._treasury_account.address),
            "gas": 21_000,
            **self._fee_fields(),
        }
        signed = self._treasury_account.sign_transaction(transaction)
        tx_hash = self._w3.eth.send_raw_transaction(signed.raw_transaction)
        receipt = self._wait_for_receipt(tx_hash.hex())
        if receipt["status"] != 1:
            raise RuntimeError("Gas sponsorship transfer failed")

    def _wait_for_receipt(self, tx_hash: str) -> Any:
        try:
            return self._w3.eth.wait_for_transaction_receipt(tx_hash, timeout=180)
        except TransactionNotFound as error:
            raise RuntimeError(f"Transaction was not found on-chain: {tx_hash}") from error

    def _fee_fields(self) -> dict[str, int]:
        latest_block = self._w3.eth.get_block("latest")
        base_fee = latest_block.get("baseFeePerGas")
        if base_fee is None:
            return {"gasPrice": self._w3.eth.gas_price}

        priority_fee = self._w3.to_wei(1, "gwei")
        max_fee = int(base_fee) * 2 + priority_fee
        return {
            "maxFeePerGas": max_fee,
            "maxPriorityFeePerGas": priority_fee,
        }

    def _token_balance_of(self, address: str) -> int:
        return int(self._token_contract.functions.balanceOf(self.checksum(address)).call())

    def _to_token_units(self, amount: Decimal) -> int:
        scale = Decimal(10) ** self.settings.token_decimals
        return int((amount * scale).to_integral_value())

    def _activity_amount(self, activity: dict[str, Any]) -> Decimal:
        raw_value = str(activity.get("rawContract", {}).get("rawValue", "0x0"))
        decimals = int(activity.get("rawContract", {}).get("decimals") or self.settings.token_decimals)
        value = Decimal(int(raw_value, 16)) / (Decimal(10) ** decimals)
        return value.quantize(Decimal("0.000001"))

    async def _resolve_webhook_id(self) -> str | None:
        cached = await self.db.get_service_setting("alchemy_webhook_id")
        if cached:
            return cached
        if self.settings.alchemy_webhook_id:
            return self.settings.alchemy_webhook_id
        return None

    async def _resolve_signing_key(self) -> str | None:
        cached = await self.db.get_service_setting("alchemy_webhook_signing_key")
        if cached:
            return cached
        if self.settings.alchemy_webhook_signing_key:
            return self.settings.alchemy_webhook_signing_key.get_secret_value()
        return None

    def _alchemy_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Alchemy-Token": self.settings.alchemy_auth_token.get_secret_value(),
        }
