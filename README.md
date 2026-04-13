# Telegram Escrow Bot

This service runs a Telegram escrow bot with:

- `aiogram` for the bot flow
- `FastAPI` for health checks and Alchemy webhooks
- `PostgreSQL` for persistence
- encrypted trade wallet secrets
- real on-chain funding detection and payout release for an EVM stablecoin flow

## Production Flow

1. Buyer creates a trade.
2. Seller accepts after configuring a payout address.
3. Buyer confirms with PIN.
4. The service creates a unique deposit wallet for that trade and registers it with Alchemy Address Activity webhooks.
5. When the deposit arrives on-chain, the webhook marks the trade as `FUNDED`.
6. Buyer completes with PIN.
7. The service sponsors gas if needed and transfers the ERC20 balance to the seller payout address.

This production version does not export raw claim wallets to the seller by default. It sends the payout directly to the seller payout address instead.

## Local Run

1. Copy `.env.example` to `.env`.
2. Fill in all required secrets and URLs.
3. Start the stack:

```bash
docker compose up --build
```

The app listens on `http://localhost:8000`.

## Required Secrets

- `BOT_TOKEN`
- `DATABASE_URL`
- `PUBLIC_BASE_URL`
- `TREASURY_PRIVATE_KEY`
- `SECRET_ENCRYPTION_KEY`
- `ALCHEMY_AUTH_TOKEN`
- `RPC_URL`

## Notes

- The example environment uses `USDC (Base)`.
- `ALCHEMY_WEBHOOK_ID` and `ALCHEMY_WEBHOOK_SIGNING_KEY` may be left blank on first deploy. The service will create and persist them on the first confirmed trade address registration.
- `PUBLIC_BASE_URL` must be the public HTTPS origin that Alchemy can reach for `/webhooks/alchemy`.
