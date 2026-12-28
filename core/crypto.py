from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


class CryptoManager:
    """Fernet symmetric encryption manager backed by storage/.secret.key."""

    def __init__(self, key_path: str | Path) -> None:
        self.key_path = Path(key_path)
        self._fernet = Fernet(self._load_or_create_key())

    def _load_or_create_key(self) -> bytes:
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        if self.key_path.exists():
            raw = self.key_path.read_bytes().strip()
            if raw:
                return raw
        key = Fernet.generate_key()
        self.key_path.write_bytes(key)
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:
            pass
        return key

    def encrypt(self, plaintext: str | None) -> str | None:
        if plaintext is None:
            return None
        token = self._fernet.encrypt(plaintext.encode("utf-8"))
        return token.decode("ascii")

    def decrypt(self, ciphertext: str | None) -> str | None:
        if ciphertext is None:
            return None
        try:
            plain = self._fernet.decrypt(ciphertext.encode("ascii"))
            return plain.decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("Failed to decrypt value with current secret key") from exc

    def encrypt_json(self, payload: Any) -> str | None:
        if payload is None:
            return None
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return self.encrypt(serialized)

    def decrypt_json(self, ciphertext: str | None) -> Any:
        if ciphertext is None:
            return None
        raw = self.decrypt(ciphertext)
        if raw is None:
            return None
        return json.loads(raw)
