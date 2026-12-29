from __future__ import annotations

import base64
import json
import os
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.exceptions import ConflictResource
from app.services.agent_config_service import derive_config_signing_key

_VERSION = 1
_MAX_USERNAME_BYTES = 128
_MAX_SECRET_BYTES = 4096
_MAX_KEY_BYTES = 65536


class FileTransferAuthService:
    @staticmethod
    def _key(agent_id: str) -> bytes:
        encoded = derive_config_signing_key(agent_id)
        signing_key = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        return HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"targethub-file-transfer-auth:v1",
            info=b"file-transfer-auth-key",
        ).derive(signing_key)

    @staticmethod
    def _aad(agent_id: str, session_id: str, resource_id: str, protocol: str) -> bytes:
        return b"\0".join(
            (
                b"targethub-file-transfer-auth",
                str(_VERSION).encode(),
                agent_id.encode(),
                session_id.encode(),
                resource_id.encode(),
                protocol.encode(),
            )
        )

    @staticmethod
    def validate(protocol: str, auth: dict[str, Any]) -> dict[str, str]:
        if protocol not in {"ftp", "sftp"}:
            raise ConflictResource("File authentication supports only FTP and SFTP")
        common = {"username", "password", "private_key", "passphrase"}
        if set(auth) - common:
            raise ConflictResource("File authentication contains unsupported fields")
        username = auth.get("username")
        password = auth.get("password")
        private_key = auth.get("private_key")
        passphrase = auth.get("passphrase", "")
        if (
            not isinstance(username, str)
            or not username
            or len(username.encode("utf-8")) > _MAX_USERNAME_BYTES
        ):
            raise ConflictResource("File username must contain 1-128 bytes")
        if protocol == "ftp":
            if private_key is not None or passphrase:
                raise ConflictResource("FTP accepts password authentication only")
            if not isinstance(password, str) or not password:
                raise ConflictResource("FTP password is required")
        elif bool(password) == bool(private_key):
            raise ConflictResource("SFTP requires either password or private_key")
        if password is not None and (
            not isinstance(password, str)
            or not password
            or len(password.encode("utf-8")) > _MAX_SECRET_BYTES
        ):
            raise ConflictResource("File password must contain 1-4096 bytes")
        if private_key is not None and (
            not isinstance(private_key, str)
            or not private_key
            or len(private_key.encode("utf-8")) > _MAX_KEY_BYTES
        ):
            raise ConflictResource("SFTP private key must contain 1-65536 bytes")
        if not isinstance(passphrase, str) or len(passphrase.encode("utf-8")) > _MAX_SECRET_BYTES:
            raise ConflictResource("SFTP passphrase exceeds 4096 bytes")
        if password is not None:
            return {"username": username, "password": password}
        result = {"username": username, "private_key": str(private_key)}
        if passphrase:
            result["passphrase"] = passphrase
        return result

    @classmethod
    def seal(
        cls,
        *,
        agent_id: str,
        session_id: str,
        resource_id: str,
        protocol: str,
        auth: dict[str, Any],
    ) -> dict[str, str]:
        plaintext = json.dumps(
            cls.validate(protocol, auth), separators=(",", ":"), ensure_ascii=False
        ).encode()
        nonce = os.urandom(12)
        ciphertext = AESGCM(cls._key(agent_id)).encrypt(
            nonce,
            plaintext,
            cls._aad(agent_id, session_id, resource_id, protocol),
        )
        return {
            "v": str(_VERSION),
            "nonce_b64": base64.b64encode(nonce).decode(),
            "ciphertext_b64": base64.b64encode(ciphertext).decode(),
        }
