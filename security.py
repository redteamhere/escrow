from __future__ import annotations

import asyncio
from hmac import compare_digest

import bcrypt
from cryptography.fernet import Fernet


class SecretBox:
    """Encrypts sensitive wallet material before it is persisted."""

    def __init__(self, encryption_key: str) -> None:
        self._fernet = Fernet(encryption_key.encode("utf-8"))

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: str) -> str:
        return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")


async def hash_pin(pin: str) -> str:
    def _hash() -> str:
        return bcrypt.hashpw(pin.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    return await asyncio.to_thread(_hash)


async def verify_pin(pin: str, pin_hash: str) -> bool:
    def _check() -> bool:
        return bcrypt.checkpw(pin.encode("utf-8"), pin_hash.encode("utf-8"))

    return await asyncio.to_thread(_check)


def safe_equals(left: str, right: str) -> bool:
    return compare_digest(left.encode("utf-8"), right.encode("utf-8"))
