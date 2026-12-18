"""Проверяет токены доступа Identity для публичного Object Storage API."""

from typing import Annotated, Literal
from uuid import UUID

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from pydantic import BaseModel, ConfigDict, Field

from app.core.storage import StorageSettings

MAX_TOKEN_LENGTH = 8192
NumericDate = Annotated[float, Field(strict=True, allow_inf_nan=False)]


class AccessClaims(BaseModel):
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)

    sub: UUID
    jti: UUID
    iat: NumericDate
    exp: NumericDate
    role: Literal["USER", "ADMIN"]


class AccessTokenVerifier:
    def __init__(self, settings: StorageSettings) -> None:
        self._keys: dict[str, RSAPublicKey] = {}
        for key_id, path in settings.jwt_public_keys.items():
            key = serialization.load_pem_public_key(path.read_bytes())
            if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
                raise ValueError(
                    "Access verification requires RSA public keys >= 2048 bits"
                )
            self._keys[key_id] = key
        self._settings = settings

    def actor(self, token: str) -> UUID | None:
        if not token or len(token) > MAX_TOKEN_LENGTH:
            return None
        try:
            header = jwt.get_unverified_header(token)
            key_id = header.get("kid")
            if (
                header.get("alg") != "RS256"
                or header.get("typ") != "at+jwt"
                or header.get("crit")
                or not isinstance(key_id, str)
                or key_id not in self._keys
            ):
                return None
            payload = jwt.decode(
                token,
                self._keys[key_id],
                algorithms=["RS256"],
                issuer=self._settings.jwt_issuer,
                audience=self._settings.jwt_audience,
                leeway=self._settings.jwt_clock_skew_seconds,
                options={"require": ["sub", "jti", "iat", "exp", "role", "iss", "aud"]},
            )
            claims = AccessClaims.model_validate(payload)
            return claims.sub if claims.exp > claims.iat else None
        except jwt.PyJWTError, TypeError, ValueError, OverflowError:
            return None
