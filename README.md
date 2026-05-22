# Telegram Escrow Bot

A self-hosted Telegram escrow service backed by a real EVM on-chain stablecoin flow. Buyers and sellers negotiate trades inside Telegram; funds are locked in a per-trade deposit wallet and released on-chain only after the buyer confirms with a PIN.

Data is stored in plain JSON files — no database server required.

## Features

- Emoji CAPTCHA + 6-digit PIN onboarding for every user
- Multi-step trade creation flow (description, amount, deadline)
- Per-trade isolated deposit wallets (private keys encrypted at rest)
- Automatic on-chain funding detection via Alchemy Address Activity webhooks
- PIN-guarded buyer confirmation and buyer release
- Dispute escalation with admin notification
- User profile, deal dashboard, and payout address management
- Health-check endpoint (`GET /healthz`)
- JSON file storage — runs anywhere Python runs, no external database

## Tech Stack

| Layer | Library |
|---|---|
| Telegram bot | aiogram 3 |
| Web server | FastAPI + Uvicorn |
| Storage | JSON files (no database server needed) |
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

## Running on Windows RDP

**1. Install Python 3.11+**

Download from https://python.org and make sure "Add to PATH" is checked during install.

**2. Clone the repo**

```bat
git clone https://github.com/redteamhere/escrow.git
cd escrow
```

**3. Configure environment**

```bat
copy .env.example .env
```

Open `.env` in Notepad and fill in your values (see [Environment Variables](#environment-variables)).

**4. Start the bot**

Double-click `start.bat` or run from the terminal:

```bat
start.bat
```

This installs all dependencies and launches the bot. Data is saved in a `data\` folder that is created automatically on first run.

**5. Expose the webhook endpoint (for Alchemy)**

Alchemy needs to reach `/webhooks/alchemy` over HTTPS. On a Windows RDP without a domain, use [ngrok](https://ngrok.com):

```bat
ngrok http 8000
```

Copy the `https://xxxx.ngrok.io` URL and set it as `PUBLIC_BASE_URL` in `.env`.

## Data Storage

All data is stored in JSON files under the `data\` folder:

| File | Contents |
|---|---|
| `data\users.json` | User accounts, PINs (hashed), payout addresses |
| `data\trades.json` | All trades and their state |
| `data\settings.json` | Alchemy webhook ID and signing key |
| `data\webhook_events.json` | Processed webhook event IDs (idempotency) |

Back up the `data\` folder regularly. Wallet private keys inside `trades.json` are Fernet-encrypted with your `SECRET_ENCRYPTION_KEY`.

## Environment Variables

Copy `.env.example` to `.env` and set the following:

| Variable | Default | Description |
|---|---|---|
| `BOT_TOKEN` | required | Telegram bot token from @BotFather |
| `ADMIN_ID` | required | Telegram user ID of the admin account |
| `APP_HOST` | `0.0.0.0` | Host to bind |
| `APP_PORT` | `8000` | Port to bind |
| `PUBLIC_BASE_URL` | `http://localhost:8000` | Public HTTPS URL for Alchemy webhooks |
| `INSTRUCTIONS_URL` | `https://t.me/` | URL linked from the Help menu |
| `OUR_CHAT_URL` | `https://t.me/` | Telegram support chat URL |
| `FORUM_URL` | `https://t.me/` | Telegram public forum URL |
| `CHAIN_LABEL` | `USDC (Base)` | Human-readable chain label shown in trades |
| `TOKEN_SYMBOL` | `USDC` | Token ticker |
| `TOKEN_DECIMALS` | `6` | Token decimals |
| `TOKEN_CONTRACT_ADDRESS` | required | ERC-20 contract address |
| `RPC_URL` | required | Alchemy/Base JSON-RPC endpoint |
| `CHAIN_ID` | `8453` | EVM chain ID |
| `TREASURY_PRIVATE_KEY` | required | Hot wallet private key for gas sponsorship |
| `SECRET_ENCRYPTION_KEY` | required | Fernet key for encrypting trade wallet keys |
| `ALCHEMY_AUTH_TOKEN` | required | Alchemy webhook auth token |
| `ALCHEMY_NETWORK` | `BASE_MAINNET` | Alchemy network name |
| `ALCHEMY_WEBHOOK_ID` | — | Leave blank — auto-created on first trade |
| `ALCHEMY_WEBHOOK_SIGNING_KEY` | — | Leave blank — auto-created on first trade |
| `GAS_SPONSOR_AMOUNT_ETH` | `0.00003` | ETH sent to deposit wallet to cover gas |
| `MIN_CONFIRMED_AMOUNT_TOLERANCE` | `0.000001` | Acceptable deposit shortfall |
| `GENERATE_TRADE_MNEMONICS` | `false` | Also store BIP-39 mnemonics |

Generate `SECRET_ENCRYPTION_KEY`:
```bat
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

## Project Structure

```
main.py          — bot handlers, FSM flows, FastAPI app, Alchemy webhook
config.py        — pydantic-settings configuration model
database.py      — JSON file storage layer
payments.py      — wallet generation, Alchemy webhook management, on-chain payout
security.py      — Fernet secret box, bcrypt PIN hashing/verification
start.bat        — Windows one-click launcher
data\            — created automatically on first run (back this up!)
```

## Security Notes

- Trade wallet private keys are encrypted with Fernet before being written to disk.
- User PINs are hashed with bcrypt and never stored in plaintext.
- The Alchemy webhook signature is validated on every incoming request.
- The treasury private key is used only to sponsor gas — keep it funded with a small ETH balance only.
- Keep your `SECRET_ENCRYPTION_KEY` and `TREASURY_PRIVATE_KEY` safe — losing them means losing access to funded trade wallets.

## License

MIT
