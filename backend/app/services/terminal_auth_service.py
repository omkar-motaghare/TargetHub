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

_ENVELOPE_VERSION = 1
_MAX_USERNAME_BYTES = 128
_MAX_SECRET_BYTES = 4096
_MAX_KEY_BYTES = 65536


class TerminalAuthService:
    @staticmethod
    def _key(agent_id: str) -> bytes:
        encoded = derive_config_signing_key(agent_id)
        signing_key = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        return HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=b"targethub-terminal-auth:v1",
            info=b"terminal-auth-key",
        ).derive(signing_key)

    @staticmethod
    def _aad(
        *,
        agent_id: str,
        session_id: str,
        resource_id: str,
        protocol: str,
    ) -> bytes:
        return b"\0".join(
            (
                b"targethub-terminal-auth",
                str(_ENVELOPE_VERSION).encode(),
                agent_id.encode(),
                session_id.encode(),
                resource_id.encode(),
                protocol.encode(),
            )
        )

    @staticmethod
    def validate(protocol: str, auth: dict[str, Any] | None) -> dict[str, str]:
        if protocol == "telnet":
            if auth not in (None, {}):
                raise ConflictResource("Telnet does not accept authentication material")
            return {}
        if protocol != "ssh" or not isinstance(auth, dict):
            raise ConflictResource("SSH authentication is required")
        common = {"username", "method"}
        method = auth.get("method")
        if method == "password":
            expected = common | {"password"}
        elif method == "private_key":
            expected = common | {"private_key", "passphrase"}
        elif method == "prompt":
            expected = common
        else:
            raise ConflictResource("SSH authentication method must be password, private_key or prompt")
        if set(auth) != expected and not (
            method == "private_key" and set(auth) == common | {"private_key"}
        ):
            raise ConflictResource("SSH authentication contains unsupported fields")
        username = auth.get("username")
        if (
            not isinstance(username, str)
            or not username
            or len(username.encode("utf-8")) > _MAX_USERNAME_BYTES
        ):
            raise ConflictResource("SSH username must contain 1-128 bytes")
        if method == "password":
            secret = auth.get("password")
            if (
                not isinstance(secret, str)
                or not secret
                or len(secret.encode("utf-8")) > _MAX_SECRET_BYTES
            ):
                raise ConflictResource("SSH password must contain 1-4096 bytes")
            return {"username": username, "method": method, "password": secret}
        if method == "prompt":
            return {"username": username, "method": method}
        private_key = auth.get("private_key")
        passphrase = auth.get("passphrase", "")
        if (
            not isinstance(private_key, str)
            or not private_key
            or len(private_key.encode("utf-8")) > _MAX_KEY_BYTES
        ):
            raise ConflictResource("SSH private key must contain 1-65536 bytes")
        if not isinstance(passphrase, str) or len(passphrase.encode("utf-8")) > _MAX_SECRET_BYTES:
            raise ConflictResource("SSH passphrase exceeds 4096 bytes")
        result = {"username": username, "method": method, "private_key": private_key}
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
        auth: dict[str, Any] | None,
    ) -> dict[str, str] | None:
        body = cls.validate(protocol, auth)
        if protocol == "telnet":
            return None
        plaintext = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode()
        nonce = os.urandom(12)
        ciphertext = AESGCM(cls._key(agent_id)).encrypt(
            nonce,
            plaintext,
            cls._aad(
                agent_id=agent_id,
                session_id=session_id,
                resource_id=resource_id,
                protocol=protocol,
            ),
        )
        return {
            "v": str(_ENVELOPE_VERSION),
            "nonce_b64": base64.b64encode(nonce).decode(),
            "ciphertext_b64": base64.b64encode(ciphertext).decode(),
        }
