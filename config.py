from __future__ import annotations

from functools import lru_cache

from pydantic import AnyHttpUrl, Field, SecretStr, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    bot_token: SecretStr = Field(alias="BOT_TOKEN")
    admin_id: int = Field(alias="ADMIN_ID")
    database_url: SecretStr = Field(alias="DATABASE_URL")

    app_host: str = Field(default="0.0.0.0", alias="APP_HOST")
    app_port: int = Field(default=8000, alias="APP_PORT")
    public_base_url: AnyHttpUrl = Field(alias="PUBLIC_BASE_URL")

    instructions_url: AnyHttpUrl = Field(alias="INSTRUCTIONS_URL")
    our_chat_url: AnyHttpUrl = Field(alias="OUR_CHAT_URL")
    forum_url: AnyHttpUrl = Field(alias="FORUM_URL")

    chain_label: str = Field(default="USDC (Base)", alias="CHAIN_LABEL")
    token_symbol: str = Field(default="USDC", alias="TOKEN_SYMBOL")
    token_decimals: int = Field(default=6, alias="TOKEN_DECIMALS")
    token_contract_address: str = Field(alias="TOKEN_CONTRACT_ADDRESS")
    rpc_url: SecretStr = Field(alias="RPC_URL")
    chain_id: int = Field(alias="CHAIN_ID")

    treasury_private_key: SecretStr = Field(alias="TREASURY_PRIVATE_KEY")
    secret_encryption_key: SecretStr = Field(alias="SECRET_ENCRYPTION_KEY")

    alchemy_auth_token: SecretStr = Field(alias="ALCHEMY_AUTH_TOKEN")
    alchemy_network: str = Field(alias="ALCHEMY_NETWORK")
    alchemy_webhook_id: str | None = Field(default=None, alias="ALCHEMY_WEBHOOK_ID")
    alchemy_webhook_signing_key: SecretStr | None = Field(
        default=None, alias="ALCHEMY_WEBHOOK_SIGNING_KEY"
    )

    gas_sponsor_amount_eth: float = Field(default=0.00003, alias="GAS_SPONSOR_AMOUNT_ETH")
    min_confirmed_amount_tolerance: float = Field(
        default=0.000001, alias="MIN_CONFIRMED_AMOUNT_TOLERANCE"
    )
    max_db_pool_size: int = Field(default=10, alias="MAX_DB_POOL_SIZE")
    generate_trade_mnemonics: bool = Field(default=False, alias="GENERATE_TRADE_MNEMONICS")

    @computed_field
    @property
    def webhook_url(self) -> str:
        return f"{str(self.public_base_url).rstrip('/')}/webhooks/alchemy"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
