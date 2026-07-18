import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .config import Settings


password_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)
DUMMY_PASSWORD_HASH = password_hasher.hash("not-a-real-user-password")


def normalize_email(email: str) -> str:
    return email.strip().casefold()


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    candidate = password_hash or DUMMY_PASSWORD_HASH
    try:
        valid = password_hasher.verify(candidate, password)
    except (VerifyMismatchError, InvalidHashError):
        valid = False
    return valid and password_hash is not None


def load_or_create_signing_key(path: Path) -> Ed25519PrivateKey:
    if path.exists():
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("JWT key must be an Ed25519 private key")
        return key
    path.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return key


class TokenManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.private_key = load_or_create_signing_key(settings.jwt_key_path)
        self.public_key = self.private_key.public_key()

    def create_access_token(self, user_id: str, session_id: str, device_id: str) -> str:
        now = datetime.now(timezone.utc)
        expires = now + timedelta(minutes=self.settings.access_token_minutes)
        payload = {
            "sub": user_id,
            "session_id": session_id,
            "device_id": device_id,
            "iat": now,
            "exp": expires,
            "iss": self.settings.jwt_issuer,
            "aud": self.settings.jwt_audience,
            "type": "access",
        }
        return jwt.encode(
            payload,
            self.private_key,
            algorithm="EdDSA",
            headers={"kid": self.settings.jwt_key_id},
        )

    def decode_access_token(self, token: str) -> dict:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "EdDSA" or header.get("kid") != self.settings.jwt_key_id:
            raise jwt.InvalidTokenError("Unrecognized signing key")
        payload = jwt.decode(
            token,
            self.public_key,
            algorithms=["EdDSA"],
            issuer=self.settings.jwt_issuer,
            audience=self.settings.jwt_audience,
            options={"require": ["sub", "session_id", "device_id", "iat", "exp", "iss", "aud", "type"]},
        )
        if payload["type"] != "access":
            raise jwt.InvalidTokenError("Wrong token type")
        return payload


class OfflineTokenManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.private_key = load_or_create_signing_key(settings.offline_key_path)
        self.public_key = self.private_key.public_key()

    def public_pem(self) -> str:
        return self.public_key.public_bytes(serialization.Encoding.PEM,
                                            serialization.PublicFormat.SubjectPublicKeyInfo).decode()

    def create(self, *, station_id: str, device_id: str, revision_id: str,
               allowed_from: datetime, allowed_to: datetime) -> str:
        now = datetime.now(timezone.utc)
        return jwt.encode({
            "station_id": station_id, "device_id": device_id, "revision_id": revision_id,
            "allowed_from": allowed_from.isoformat(), "allowed_to": allowed_to.isoformat(), "iat": now,
            "exp": allowed_to, "iss": self.settings.jwt_issuer, "aud": "web-radio-offline",
            "type": "offline",
        }, self.private_key, algorithm="EdDSA", headers={"kid": "offline-primary"})

    def decode(self, token: str) -> dict:
        return jwt.decode(token, self.public_key, algorithms=["EdDSA"], issuer=self.settings.jwt_issuer,
                          audience="web-radio-offline", options={"require": ["station_id", "device_id",
                          "revision_id", "allowed_from", "allowed_to", "exp", "type"]})


def new_opaque_token() -> str:
    return secrets.token_urlsafe(32)


def keyed_token_hash(token: str, key: str) -> str:
    return hmac.new(key.encode(), token.encode(), hashlib.sha256).hexdigest()
