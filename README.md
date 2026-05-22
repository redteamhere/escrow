# Telegram Escrow Bot

A self-hosted Telegram escrow service backed by a real EVM on-chain stablecoin flow. Buyers and sellers negotiate trades inside Telegram; funds are locked in a per-trade deposit wallet and released on-chain only after the buyer confirms with a PIN.

## Features

- Emoji CAPTCHA + 6-digit PIN onboarding for every user
- Multi-step trade creation flow (description, amount, deadline)
- Per-trade isolated deposit wallets (private keys encrypted at rest)
- Automatic on-chain funding detection via Alchemy Address Activity webhooks
- PIN-guarded buyer confirmation and buyer release
- Dispute escalation with admin notification
- User profile, deal dashboard, and payout address management
- Health-check endpoint (`GET /healthz`)
- Ready-to-deploy via Docker Compose, Railway, or Render

## Tech Stack

| Layer | Library |
|---|---|
| Telegram bot | aiogram 3 |
| Web server | FastAPI + Uvicorn |
| Database | PostgreSQL (psycopg 3 async pool) |
| Blockchain | web3.py (EVM / ERC-20) |
| On-chain events | Alchemy Address Activity webhooks |
| Secret storage | Fernet symmetric encryption (cryptography) |
| PIN hashing | bcrypt |
| Config | pydantic-settings |

## Trade Lifecycle

```
Buyer searches seller
        |
Buyer creates trade (description, amount, deadline)
        |
Seller accepts (must have payout address set)
        |
Buyer confirms with PIN  →  unique deposit wallet generated
        |
Buyer sends funds on-chain to deposit wallet
        |
Alchemy webhook fires  →  trade marked FUNDED
        |
Buyer completes with PIN  →  ERC-20 transferred to seller payout address
```

Either party can raise a dispute at any point before completion. Disputed trades are frozen and escalated to the admin.

## Quick Start (Docker Compose)

**1. Clone and configure**

```bash
git clone https://github.com/redteamhere/escrow.git
cd escrow
cp .env.example .env
```

Edit `.env` and fill in all required values (see [Environment Variables](#environment-variables) below).

**2. Generate a secret encryption key**

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Paste the output as `SECRET_ENCRYPTION_KEY` in `.env`.

**3. Start the stack**

```bash
docker compose up --build
```

The bot starts polling and the API listens on `http://localhost:8000`.

## Environment Variables

Copy `.env.example` to `.env` and set the following:

| Variable | Description |
|---|---|
| `BOT_TOKEN` | Telegram bot token from @BotFather |
| `ADMIN_ID` | Telegram user ID of the admin account |
| `DATABASE_URL` | PostgreSQL connection string |
| `APP_HOST` | Host to bind (default `0.0.0.0`) |
| `APP_PORT` | Port to bind (default `8000`) |
| `PUBLIC_BASE_URL` | Public HTTPS URL reachable by Alchemy webhooks |
| `INSTRUCTIONS_URL` | URL linked from the Help menu |
| `OUR_CHAT_URL` | Telegram support chat URL |
| `FORUM_URL` | Telegram public forum URL |
| `CHAIN_LABEL` | Human-readable chain label shown in trades (e.g. `USDC (Base)`) |
| `TOKEN_SYMBOL` | Token ticker (e.g. `USDC`) |
| `TOKEN_DECIMALS` | Token decimals (e.g. `6` for USDC) |
| `TOKEN_CONTRACT_ADDRESS` | ERC-20 contract address |
| `RPC_URL` | Alchemy (or other) JSON-RPC endpoint |
| `CHAIN_ID` | EVM chain ID (e.g. `8453` for Base Mainnet) |
| `TREASURY_PRIVATE_KEY` | Hot wallet private key used to sponsor gas for payouts |
| `SECRET_ENCRYPTION_KEY` | Fernet key for encrypting trade wallet private keys |
| `ALCHEMY_AUTH_TOKEN` | Alchemy webhook auth token |
| `ALCHEMY_NETWORK` | Alchemy network name (e.g. `BASE_MAINNET`) |
| `ALCHEMY_WEBHOOK_ID` | Leave blank on first deploy — auto-created on first trade |
| `ALCHEMY_WEBHOOK_SIGNING_KEY` | Leave blank on first deploy — auto-created on first trade |
| `GAS_SPONSOR_AMOUNT_ETH` | ETH sent to deposit wallet before payout to cover gas |
| `MIN_CONFIRMED_AMOUNT_TOLERANCE` | Minimum acceptable deposit shortfall (float) |
| `MAX_DB_POOL_SIZE` | PostgreSQL connection pool size |
| `GENERATE_TRADE_MNEMONICS` | Set `true` to also store BIP-39 mnemonics (default `false`) |

## Deployment

### Railway

A `railway.json` is included. Set all environment variables in the Railway dashboard and deploy directly from this repository.

### Render

A `render.yaml` is included. Connect the repository in the Render dashboard, set environment variables, and deploy.

### Manual

```bash
pip install -r requirements.txt
python main.py
```

Requires Python 3.11+ and a running PostgreSQL instance.

## Project Structure

```
main.py          — bot handlers, FSM flows, FastAPI app, Alchemy webhook
config.py        — pydantic-settings configuration model
database.py      — async PostgreSQL access layer
payments.py      — wallet generation, Alchemy webhook management, on-chain payout
security.py      — Fernet secret box, bcrypt PIN hashing/verification
Dockerfile
docker-compose.yml
.env.example
```

## Security Notes

- Trade wallet private keys are encrypted with Fernet before being stored in the database.
- User PINs are hashed with bcrypt and never stored in plaintext.
- The Alchemy webhook signature is validated on every incoming request.
- The treasury private key is used only to sponsor gas — keep it funded with a small ETH balance only.

## License

MIT
