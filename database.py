from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


class Database:
    """Async PostgreSQL wrapper for users, trades, and webhook idempotency."""

    def __init__(self, database_url: str, max_pool_size: int = 10) -> None:
        self._pool = AsyncConnectionPool(
            conninfo=database_url,
            kwargs={"row_factory": dict_row},
            min_size=1,
            max_size=max_pool_size,
            open=False,
        )

    async def open(self) -> None:
        await self._pool.open()

    async def close(self) -> None:
        await self._pool.close()

    async def init(self) -> None:
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id BIGSERIAL PRIMARY KEY,
                        telegram_id BIGINT NOT NULL UNIQUE,
                        username TEXT,
                        pin_hash TEXT,
                        status TEXT NOT NULL DEFAULT 'User',
                        rating NUMERIC(3, 2) NOT NULL DEFAULT 0.0,
                        deposit_balance NUMERIC(20, 8) NOT NULL DEFAULT 0,
                        purchases_count INTEGER NOT NULL DEFAULT 0,
                        purchases_total NUMERIC(20, 8) NOT NULL DEFAULT 0,
                        sales_count INTEGER NOT NULL DEFAULT 0,
                        sales_total NUMERIC(20, 8) NOT NULL DEFAULT 0,
                        captcha_passed BOOLEAN NOT NULL DEFAULT FALSE,
                        payout_address TEXT,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );

                    CREATE TABLE IF NOT EXISTS trades (
                        id BIGSERIAL PRIMARY KEY,
                        buyer_id BIGINT NOT NULL REFERENCES users(id),
                        seller_id BIGINT NOT NULL REFERENCES users(id),
                        description TEXT NOT NULL,
                        amount NUMERIC(20, 8) NOT NULL,
                        asset_symbol TEXT NOT NULL,
                        asset_contract_address TEXT NOT NULL,
                        asset_decimals INTEGER NOT NULL,
                        network TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'CREATED'
                            CHECK (
                                status IN (
                                    'CREATED',
                                    'FUNDED',
                                    'RELEASING',
                                    'COMPLETED',
                                    'DISPUTED'
                                )
                            ),
                        deadline TEXT NOT NULL,
                        seller_accepted BOOLEAN NOT NULL DEFAULT FALSE,
                        buyer_confirmed BOOLEAN NOT NULL DEFAULT FALSE,
                        deposit_address TEXT,
                        encrypted_deposit_private_key TEXT,
                        encrypted_deposit_mnemonic TEXT,
                        payout_address TEXT,
                        deposit_tx_hash TEXT,
                        payout_tx_hash TEXT,
                        paid_amount NUMERIC(20, 8) NOT NULL DEFAULT 0,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );

                    CREATE TABLE IF NOT EXISTS webhook_events (
                        event_id TEXT PRIMARY KEY,
                        payload JSONB NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );

                    CREATE TABLE IF NOT EXISTS service_settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );

                    CREATE INDEX IF NOT EXISTS idx_users_telegram_id
                        ON users(telegram_id);
                    CREATE INDEX IF NOT EXISTS idx_users_username
                        ON users(LOWER(username));
                    CREATE INDEX IF NOT EXISTS idx_trades_buyer_id
                        ON trades(buyer_id);
                    CREATE INDEX IF NOT EXISTS idx_trades_seller_id
                        ON trades(seller_id);
                    CREATE INDEX IF NOT EXISTS idx_trades_status
                        ON trades(status);
                    CREATE INDEX IF NOT EXISTS idx_trades_deposit_address
                        ON trades(LOWER(deposit_address));
                    """
                )
            await connection.commit()

    async def _fetchone(self, query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(query, params)
                row = await cursor.fetchone()
            await connection.commit()
        return row

    async def _fetchall(self, query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(query, params)
                rows = await cursor.fetchall()
            await connection.commit()
        return rows

    async def _execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(query, params)
            await connection.commit()

    async def upsert_user(self, telegram_id: int, username: str | None) -> dict[str, Any]:
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    """
                    INSERT INTO users (telegram_id, username)
                    VALUES (%s, %s)
                    ON CONFLICT (telegram_id) DO UPDATE SET
                        username = EXCLUDED.username,
                        updated_at = NOW()
                    RETURNING *
                    """,
                    (telegram_id, username),
                )
                row = await cursor.fetchone()
            await connection.commit()
        if row is None:
            raise RuntimeError("Failed to upsert user")
        return row

    async def get_user_by_telegram_id(self, telegram_id: int) -> dict[str, Any] | None:
        return await self._fetchone(
            "SELECT * FROM users WHERE telegram_id = %s",
            (telegram_id,),
        )

    async def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        return await self._fetchone(
            "SELECT * FROM users WHERE id = %s",
            (user_id,),
        )

    async def find_user(self, query: str) -> dict[str, Any] | None:
        normalized = query.strip().lstrip("@")
        if normalized.isdigit():
            row = await self.get_user_by_telegram_id(int(normalized))
            if row is not None:
                return row

        return await self._fetchone(
            "SELECT * FROM users WHERE LOWER(COALESCE(username, '')) = LOWER(%s)",
            (normalized,),
        )

    async def mark_captcha_passed(self, telegram_id: int) -> None:
        await self._execute(
            """
            UPDATE users
            SET captcha_passed = TRUE,
                updated_at = NOW()
            WHERE telegram_id = %s
            """,
            (telegram_id,),
        )

    async def set_user_pin_hash(self, telegram_id: int, pin_hash: str) -> None:
        await self._execute(
            """
            UPDATE users
            SET pin_hash = %s,
                updated_at = NOW()
            WHERE telegram_id = %s
            """,
            (pin_hash, telegram_id),
        )

    async def set_user_payout_address(self, telegram_id: int, payout_address: str) -> None:
        await self._execute(
            """
            UPDATE users
            SET payout_address = %s,
                updated_at = NOW()
            WHERE telegram_id = %s
            """,
            (payout_address, telegram_id),
        )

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
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    """
                    INSERT INTO trades (
                        buyer_id,
                        seller_id,
                        description,
                        amount,
                        deadline,
                        asset_symbol,
                        asset_contract_address,
                        asset_decimals,
                        network
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        buyer_id,
                        seller_id,
                        description,
                        amount,
                        deadline,
                        asset_symbol,
                        asset_contract_address,
                        asset_decimals,
                        network,
                    ),
                )
                row = await cursor.fetchone()
            await connection.commit()
        if row is None:
            raise RuntimeError("Trade insert failed")
        return int(row["id"])

    async def get_trade(self, trade_id: int) -> dict[str, Any] | None:
        return await self._fetchone(
            """
            SELECT
                t.*,
                buyer.username AS buyer_username,
                buyer.telegram_id AS buyer_telegram_id,
                seller.username AS seller_username,
                seller.telegram_id AS seller_telegram_id,
                seller.payout_address AS seller_default_payout_address
            FROM trades t
            JOIN users buyer ON buyer.id = t.buyer_id
            JOIN users seller ON seller.id = t.seller_id
            WHERE t.id = %s
            """,
            (trade_id,),
        )

    async def get_trade_by_deposit_address(self, deposit_address: str) -> dict[str, Any] | None:
        return await self._fetchone(
            """
            SELECT
                t.*,
                buyer.username AS buyer_username,
                buyer.telegram_id AS buyer_telegram_id,
                seller.username AS seller_username,
                seller.telegram_id AS seller_telegram_id,
                seller.payout_address AS seller_default_payout_address
            FROM trades t
            JOIN users buyer ON buyer.id = t.buyer_id
            JOIN users seller ON seller.id = t.seller_id
            WHERE LOWER(t.deposit_address) = LOWER(%s)
            """,
            (deposit_address,),
        )

    async def list_user_trades(self, user_id: int, limit: int = 8) -> list[dict[str, Any]]:
        return await self._fetchall(
            """
            SELECT
                t.*,
                buyer.username AS buyer_username,
                seller.username AS seller_username
            FROM trades t
            JOIN users buyer ON buyer.id = t.buyer_id
            JOIN users seller ON seller.id = t.seller_id
            WHERE t.buyer_id = %s OR t.seller_id = %s
            ORDER BY t.updated_at DESC, t.id DESC
            LIMIT %s
            """,
            (user_id, user_id, limit),
        )

    async def get_trade_dashboard(self, user_id: int) -> dict[str, Any]:
        row = await self._fetchone(
            """
            SELECT
                COALESCE(SUM(amount), 0) AS total_amount,
                COUNT(*) AS deal_count,
                COALESCE(SUM(CASE WHEN seller_id = %s THEN 1 ELSE 0 END), 0) AS sales_count,
                COALESCE(SUM(CASE WHEN buyer_id = %s THEN 1 ELSE 0 END), 0) AS purchases_count,
                COALESCE(
                    SUM(
                        CASE
                            WHEN status = 'CREATED' AND buyer_confirmed = TRUE THEN 1
                            ELSE 0
                        END
                    ),
                    0
                ) AS pending_payments
            FROM trades
            WHERE buyer_id = %s OR seller_id = %s
            """,
            (user_id, user_id, user_id, user_id),
        )
        if row is None:
            raise RuntimeError("Dashboard query returned no row")
        return row

    async def accept_trade(self, trade_id: int) -> None:
        await self._execute(
            """
            UPDATE trades
            SET seller_accepted = TRUE,
                updated_at = NOW()
            WHERE id = %s
            """,
            (trade_id,),
        )

    async def attach_trade_wallet(
        self,
        trade_id: int,
        deposit_address: str,
        encrypted_private_key: str,
        encrypted_mnemonic: str | None,
        payout_address: str,
    ) -> None:
        await self._execute(
            """
            UPDATE trades
            SET buyer_confirmed = TRUE,
                deposit_address = %s,
                encrypted_deposit_private_key = %s,
                encrypted_deposit_mnemonic = %s,
                payout_address = %s,
                updated_at = NOW()
            WHERE id = %s
            """,
            (
                deposit_address,
                encrypted_private_key,
                encrypted_mnemonic,
                payout_address,
                trade_id,
            ),
        )

    async def mark_trade_funded_if_pending(
        self,
        trade_id: int,
        paid_amount: Decimal,
        deposit_tx_hash: str,
    ) -> bool:
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    """
                    UPDATE trades
                    SET status = 'FUNDED',
                        paid_amount = %s,
                        deposit_tx_hash = %s,
                        updated_at = NOW()
                    WHERE id = %s
                      AND status = 'CREATED'
                      AND seller_accepted = TRUE
                      AND buyer_confirmed = TRUE
                      AND deposit_tx_hash IS NULL
                    RETURNING id
                    """,
                    (paid_amount, deposit_tx_hash, trade_id),
                )
                row = await cursor.fetchone()
            await connection.commit()
        return row is not None

    async def mark_trade_releasing(self, trade_id: int) -> bool:
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    """
                    UPDATE trades
                    SET status = 'RELEASING',
                        updated_at = NOW()
                    WHERE id = %s
                      AND status = 'FUNDED'
                    RETURNING id
                    """,
                    (trade_id,),
                )
                row = await cursor.fetchone()
            await connection.commit()
        return row is not None

    async def reset_trade_to_funded(self, trade_id: int) -> None:
        await self._execute(
            """
            UPDATE trades
            SET status = 'FUNDED',
                updated_at = NOW()
            WHERE id = %s
            """,
            (trade_id,),
        )

    async def mark_trade_completed(self, trade_id: int, payout_tx_hash: str) -> bool:
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    """
                    SELECT buyer_id, seller_id, amount, status
                    FROM trades
                    WHERE id = %s
                    """,
                    (trade_id,),
                )
                trade = await cursor.fetchone()
                if trade is None or trade["status"] not in {"FUNDED", "RELEASING"}:
                    await connection.rollback()
                    return False

                amount = Decimal(str(trade["amount"]))

                await cursor.execute(
                    """
                    UPDATE trades
                    SET status = 'COMPLETED',
                        payout_tx_hash = %s,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (payout_tx_hash, trade_id),
                )
                await cursor.execute(
                    """
                    UPDATE users
                    SET purchases_count = purchases_count + 1,
                        purchases_total = purchases_total + %s,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (amount, int(trade["buyer_id"])),
                )
                await cursor.execute(
                    """
                    UPDATE users
                    SET sales_count = sales_count + 1,
                        sales_total = sales_total + %s,
                        updated_at = NOW()
                    WHERE id = %s
                    """,
                    (amount, int(trade["seller_id"])),
                )
            await connection.commit()
        return True

    async def mark_trade_disputed(self, trade_id: int) -> None:
        await self._execute(
            """
            UPDATE trades
            SET status = 'DISPUTED',
                updated_at = NOW()
            WHERE id = %s
            """,
            (trade_id,),
        )

    async def claim_webhook_event(self, event_id: str, payload: dict[str, Any]) -> bool:
        async with self._pool.connection() as connection:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    """
                    INSERT INTO webhook_events (event_id, payload)
                    VALUES (%s, %s::jsonb)
                    ON CONFLICT (event_id) DO NOTHING
                    RETURNING event_id
                    """,
                    (event_id, json.dumps(payload)),
                )
                row = await cursor.fetchone()
            await connection.commit()
        return row is not None

    async def get_service_setting(self, key: str) -> str | None:
        row = await self._fetchone(
            "SELECT value FROM service_settings WHERE key = %s",
            (key,),
        )
        return None if row is None else str(row["value"])

    async def set_service_setting(self, key: str, value: str) -> None:
        await self._execute(
            """
            INSERT INTO service_settings (key, value)
            VALUES (%s, %s)
            ON CONFLICT (key) DO UPDATE SET
                value = EXCLUDED.value,
                updated_at = NOW()
            """,
            (key, value),
        )
