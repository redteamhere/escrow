from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

DATA_DIR = Path("data")
_USERS_FILE = DATA_DIR / "users.json"
_TRADES_FILE = DATA_DIR / "trades.json"
_SETTINGS_FILE = DATA_DIR / "settings.json"
_WEBHOOK_EVENTS_FILE = DATA_DIR / "webhook_events.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load(path: Path) -> Any:
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _save(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    tmp.replace(path)


class Database:
    """JSON file-backed store with the same async interface as the PostgreSQL version."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()

    async def open(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def init(self) -> None:
        async with self._lock:
            DATA_DIR.mkdir(exist_ok=True)
            if not _USERS_FILE.exists():
                _save(_USERS_FILE, {"next_id": 1, "records": []})
            if not _TRADES_FILE.exists():
                _save(_TRADES_FILE, {"next_id": 1, "records": []})
            if not _SETTINGS_FILE.exists():
                _save(_SETTINGS_FILE, {})
            if not _WEBHOOK_EVENTS_FILE.exists():
                _save(_WEBHOOK_EVENTS_FILE, [])

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load_users(self) -> dict:
        return _load(_USERS_FILE) or {"next_id": 1, "records": []}

    def _save_users(self, data: dict) -> None:
        _save(_USERS_FILE, data)

    def _load_trades(self) -> dict:
        return _load(_TRADES_FILE) or {"next_id": 1, "records": []}

    def _save_trades(self, data: dict) -> None:
        _save(_TRADES_FILE, data)

    def _load_settings(self) -> dict:
        return _load(_SETTINGS_FILE) or {}

    def _save_settings(self, data: dict) -> None:
        _save(_SETTINGS_FILE, data)

    def _load_webhook_events(self) -> list:
        return _load(_WEBHOOK_EVENTS_FILE) or []

    def _save_webhook_events(self, data: list) -> None:
        _save(_WEBHOOK_EVENTS_FILE, data)

    def _enrich_trade(self, trade: dict, users_data: dict) -> dict:
        users = {u["id"]: u for u in users_data["records"]}
        buyer = users.get(trade["buyer_id"], {})
        seller = users.get(trade["seller_id"], {})
        result = dict(trade)
        result["buyer_username"] = buyer.get("username")
        result["buyer_telegram_id"] = buyer.get("telegram_id")
        result["seller_username"] = seller.get("username")
        result["seller_telegram_id"] = seller.get("telegram_id")
        result["seller_default_payout_address"] = seller.get("payout_address")
        return result

    # ------------------------------------------------------------------
    # Users
    # ------------------------------------------------------------------

    async def upsert_user(self, telegram_id: int, username: str | None) -> dict[str, Any]:
        async with self._lock:
            data = self._load_users()
            for user in data["records"]:
                if user["telegram_id"] == telegram_id:
                    user["username"] = username
                    user["updated_at"] = _now()
                    self._save_users(data)
                    return dict(user)

            user: dict[str, Any] = {
                "id": data["next_id"],
                "telegram_id": telegram_id,
                "username": username,
                "pin_hash": None,
                "status": "User",
                "rating": "0.00",
                "deposit_balance": "0",
                "purchases_count": 0,
                "purchases_total": "0",
                "sales_count": 0,
                "sales_total": "0",
                "captcha_passed": False,
                "payout_address": None,
                "created_at": _now(),
                "updated_at": _now(),
            }
            data["next_id"] += 1
            data["records"].append(user)
            self._save_users(data)
            return dict(user)

    async def get_user_by_telegram_id(self, telegram_id: int) -> dict[str, Any] | None:
        async with self._lock:
            data = self._load_users()
            for user in data["records"]:
                if user["telegram_id"] == telegram_id:
                    return dict(user)
            return None

    async def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        async with self._lock:
            data = self._load_users()
            for user in data["records"]:
                if user["id"] == user_id:
                    return dict(user)
            return None

    async def find_user(self, query: str) -> dict[str, Any] | None:
        normalized = query.strip().lstrip("@")
        async with self._lock:
            data = self._load_users()
            if normalized.isdigit():
                tid = int(normalized)
                for user in data["records"]:
                    if user["telegram_id"] == tid:
                        return dict(user)
            nl = normalized.lower()
            for user in data["records"]:
                if (user.get("username") or "").lower() == nl:
                    return dict(user)
            return None

    async def mark_captcha_passed(self, telegram_id: int) -> None:
        async with self._lock:
            data = self._load_users()
            for user in data["records"]:
                if user["telegram_id"] == telegram_id:
                    user["captcha_passed"] = True
                    user["updated_at"] = _now()
                    break
            self._save_users(data)

    async def set_user_pin_hash(self, telegram_id: int, pin_hash: str) -> None:
        async with self._lock:
            data = self._load_users()
            for user in data["records"]:
                if user["telegram_id"] == telegram_id:
                    user["pin_hash"] = pin_hash
                    user["updated_at"] = _now()
                    break
            self._save_users(data)

    async def set_user_payout_address(self, telegram_id: int, payout_address: str) -> None:
        async with self._lock:
            data = self._load_users()
            for user in data["records"]:
                if user["telegram_id"] == telegram_id:
                    user["payout_address"] = payout_address
                    user["updated_at"] = _now()
                    break
            self._save_users(data)

    # ------------------------------------------------------------------
    # Trades
    # ------------------------------------------------------------------

    async def create_trade(
        self,
        buyer_id: int,
        seller_id: int,
        description: str,
        amount: Decimal,
        deadline: str,
        asset_symbol: str,
        asset_contract_address: str,
        asset_decimals: int,
        network: str,
    ) -> int:
        async with self._lock:
            data = self._load_trades()
            trade: dict[str, Any] = {
                "id": data["next_id"],
                "buyer_id": buyer_id,
                "seller_id": seller_id,
                "description": description,
                "amount": str(amount),
                "asset_symbol": asset_symbol,
                "asset_contract_address": asset_contract_address,
                "asset_decimals": asset_decimals,
                "network": network,
                "status": "CREATED",
                "deadline": deadline,
                "seller_accepted": False,
                "buyer_confirmed": False,
                "deposit_address": None,
                "encrypted_deposit_private_key": None,
                "encrypted_deposit_mnemonic": None,
                "payout_address": None,
                "deposit_tx_hash": None,
                "payout_tx_hash": None,
                "paid_amount": "0",
                "created_at": _now(),
                "updated_at": _now(),
            }
            trade_id = data["next_id"]
            data["next_id"] += 1
            data["records"].append(trade)
            self._save_trades(data)
            return trade_id

    async def get_trade(self, trade_id: int) -> dict[str, Any] | None:
        async with self._lock:
            trades_data = self._load_trades()
            users_data = self._load_users()
            for trade in trades_data["records"]:
                if trade["id"] == trade_id:
                    return self._enrich_trade(trade, users_data)
            return None

    async def get_trade_by_deposit_address(self, deposit_address: str) -> dict[str, Any] | None:
        normalized = deposit_address.lower()
        async with self._lock:
            trades_data = self._load_trades()
            users_data = self._load_users()
            for trade in trades_data["records"]:
                if (trade.get("deposit_address") or "").lower() == normalized:
                    return self._enrich_trade(trade, users_data)
            return None

    async def list_user_trades(self, user_id: int, limit: int = 8) -> list[dict[str, Any]]:
        async with self._lock:
            trades_data = self._load_trades()
            users_data = self._load_users()
            trades = [
                t for t in trades_data["records"]
                if t["buyer_id"] == user_id or t["seller_id"] == user_id
            ]
            trades.sort(key=lambda t: (t["updated_at"], t["id"]), reverse=True)
            return [self._enrich_trade(t, users_data) for t in trades[:limit]]

    async def get_trade_dashboard(self, user_id: int) -> dict[str, Any]:
        async with self._lock:
            records = self._load_trades()["records"]
            user_trades = [
                t for t in records
                if t["buyer_id"] == user_id or t["seller_id"] == user_id
            ]
            total_amount = sum(Decimal(str(t["amount"])) for t in user_trades)
            return {
                "total_amount": str(total_amount),
                "deal_count": len(user_trades),
                "sales_count": sum(1 for t in user_trades if t["seller_id"] == user_id),
                "purchases_count": sum(1 for t in user_trades if t["buyer_id"] == user_id),
                "pending_payments": sum(
                    1 for t in user_trades
                    if t["status"] == "CREATED" and t["buyer_confirmed"]
                ),
            }

    async def accept_trade(self, trade_id: int) -> None:
        async with self._lock:
            data = self._load_trades()
            for trade in data["records"]:
                if trade["id"] == trade_id:
                    trade["seller_accepted"] = True
                    trade["updated_at"] = _now()
                    break
            self._save_trades(data)

    async def attach_trade_wallet(
        self,
        trade_id: int,
        deposit_address: str,
        encrypted_private_key: str,
        encrypted_mnemonic: str | None,
        payout_address: str,
    ) -> None:
        async with self._lock:
            data = self._load_trades()
            for trade in data["records"]:
                if trade["id"] == trade_id:
                    trade["buyer_confirmed"] = True
                    trade["deposit_address"] = deposit_address
                    trade["encrypted_deposit_private_key"] = encrypted_private_key
                    trade["encrypted_deposit_mnemonic"] = encrypted_mnemonic
                    trade["payout_address"] = payout_address
                    trade["updated_at"] = _now()
                    break
            self._save_trades(data)

    async def mark_trade_funded_if_pending(
        self,
        trade_id: int,
        paid_amount: Decimal,
        deposit_tx_hash: str,
    ) -> bool:
        async with self._lock:
            data = self._load_trades()
            for trade in data["records"]:
                if trade["id"] == trade_id:
                    if (
                        trade["status"] == "CREATED"
                        and trade["seller_accepted"]
                        and trade["buyer_confirmed"]
                        and not trade["deposit_tx_hash"]
                    ):
                        trade["status"] = "FUNDED"
                        trade["paid_amount"] = str(paid_amount)
                        trade["deposit_tx_hash"] = deposit_tx_hash
                        trade["updated_at"] = _now()
                        self._save_trades(data)
                        return True
                    return False
            return False

    async def mark_trade_releasing(self, trade_id: int) -> bool:
        async with self._lock:
            data = self._load_trades()
            for trade in data["records"]:
                if trade["id"] == trade_id:
                    if trade["status"] == "FUNDED":
                        trade["status"] = "RELEASING"
                        trade["updated_at"] = _now()
                        self._save_trades(data)
                        return True
                    return False
            return False

    async def reset_trade_to_funded(self, trade_id: int) -> None:
        async with self._lock:
            data = self._load_trades()
            for trade in data["records"]:
                if trade["id"] == trade_id:
                    trade["status"] = "FUNDED"
                    trade["updated_at"] = _now()
                    break
            self._save_trades(data)

    async def mark_trade_completed(self, trade_id: int, payout_tx_hash: str) -> bool:
        async with self._lock:
            trades_data = self._load_trades()
            users_data = self._load_users()

            trade = next((t for t in trades_data["records"] if t["id"] == trade_id), None)
            if trade is None or trade["status"] not in {"FUNDED", "RELEASING"}:
                return False

            amount = Decimal(str(trade["amount"]))
            trade["status"] = "COMPLETED"
            trade["payout_tx_hash"] = payout_tx_hash
            trade["updated_at"] = _now()

            for user in users_data["records"]:
                if user["id"] == trade["buyer_id"]:
                    user["purchases_count"] = int(user["purchases_count"]) + 1
                    user["purchases_total"] = str(Decimal(str(user["purchases_total"])) + amount)
                    user["updated_at"] = _now()
                if user["id"] == trade["seller_id"]:
                    user["sales_count"] = int(user["sales_count"]) + 1
                    user["sales_total"] = str(Decimal(str(user["sales_total"])) + amount)
                    user["updated_at"] = _now()

            self._save_trades(trades_data)
            self._save_users(users_data)
            return True

    async def mark_trade_disputed(self, trade_id: int) -> None:
        async with self._lock:
            data = self._load_trades()
            for trade in data["records"]:
                if trade["id"] == trade_id:
                    trade["status"] = "DISPUTED"
                    trade["updated_at"] = _now()
                    break
            self._save_trades(data)

    # ------------------------------------------------------------------
    # Webhook idempotency
    # ------------------------------------------------------------------

    async def claim_webhook_event(self, event_id: str, payload: dict[str, Any]) -> bool:
        async with self._lock:
            events = self._load_webhook_events()
            if event_id in events:
                return False
            events.append(event_id)
            self._save_webhook_events(events)
            return True

    # ------------------------------------------------------------------
    # Service settings (Alchemy webhook ID / signing key)
    # ------------------------------------------------------------------

    async def get_service_setting(self, key: str) -> str | None:
        async with self._lock:
            return self._load_settings().get(key)

    async def set_service_setting(self, key: str, value: str) -> None:
        async with self._lock:
            data = self._load_settings()
            data[key] = value
            self._save_settings(data)
