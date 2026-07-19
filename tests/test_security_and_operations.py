import sqlite3
import sys
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from server.app import cli
from server.app.config import Settings
from server.app.rate_limit import FixedWindowLimiter
from server.app.security import TokenManager, keyed_token_hash, load_or_create_signing_key, verify_password


def test_token_manager_round_trip_and_key_reload(settings):
    manager = TokenManager(settings)
    ids = [str(uuid.uuid4()) for _ in range(3)]
    token = manager.create_access_token(*ids)
    claims = manager.decode_access_token(token)
    assert [claims["sub"], claims["session_id"], claims["device_id"]] == ids
    assert TokenManager(settings).decode_access_token(token)["sub"] == ids[0]


def test_token_manager_rejects_wrong_key_id_and_type(settings):
    manager = TokenManager(settings)
    payload = {
        "sub": str(uuid.uuid4()), "session_id": str(uuid.uuid4()), "device_id": str(uuid.uuid4()),
        "iat": 1_700_000_000, "exp": 2_000_000_000, "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience, "type": "refresh",
    }
    wrong_kid = jwt.encode(payload, manager.private_key, algorithm="EdDSA", headers={"kid": "other"})
    with pytest.raises(jwt.InvalidTokenError, match="signing key"):
        manager.decode_access_token(wrong_kid)
    wrong_type = jwt.encode(payload, manager.private_key, algorithm="EdDSA", headers={"kid": settings.jwt_key_id})
    with pytest.raises(jwt.InvalidTokenError, match="Wrong token type"):
        manager.decode_access_token(wrong_type)


def test_signing_key_rejects_non_ed25519_key(tmp_path):
    path = tmp_path / "rsa.pem"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    with pytest.raises(ValueError, match="Ed25519"):
        load_or_create_signing_key(path)


def test_password_invalid_hash_and_keyed_hash():
    assert verify_password("not-an-argon-hash", "password") is False
    assert keyed_token_hash("token", "key") == keyed_token_hash("token", "key")
    assert keyed_token_hash("token", "key") != keyed_token_hash("other", "key")


def test_fixed_window_limiter_expires_entries(monkeypatch):
    times = iter([0.0, 1.0, 11.0])
    monkeypatch.setattr("server.app.rate_limit.time.monotonic", lambda: next(times))
    limiter = FixedWindowLimiter(attempts=1, window_seconds=10)
    assert limiter.allow("key") is True
    assert limiter.allow("key") is False
    assert limiter.allow("key") is True


def test_postgresql_backup_command(tmp_path, monkeypatch, capsys):
    destination = tmp_path / "nested" / "backup.dump"
    settings = Settings(database_url="postgresql+psycopg://radio:secret@db/radio",
                        jwt_key_path=tmp_path / "key.pem",
                        refresh_hash_key="a-long-enough-test-key")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["web-radio-backup", str(destination)])
    called = {}
    def run(command, check):
        called["command"] = command
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"PGDMP")
    monkeypatch.setattr(cli.subprocess, "run", run)
    cli.backup()
    assert called["command"][0] == "pg_dump"
    assert called["command"][2].startswith("postgresql://")
    assert destination.read_bytes() == b"PGDMP"
    assert "Backup created:" in capsys.readouterr().out


@pytest.mark.parametrize("database_url,destination_kind,error", [
    ("sqlite:///{source}", "new", "requires PostgreSQL"),
    ("postgresql://localhost/radio", "existing", "already exists"),
])
def test_backup_command_rejects_invalid_targets(tmp_path, monkeypatch, database_url, destination_kind, error):
    source = tmp_path / "source.db"
    source.touch()
    destination = tmp_path / "destination.dump"
    if destination_kind == "existing":
        destination.touch()
    url = database_url.format(source=source)
    settings = Settings(database_url=url, jwt_key_path=tmp_path / "key.pem", refresh_hash_key="a-long-enough-test-key")
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    monkeypatch.setattr(sys, "argv", ["web-radio-backup", str(destination)])
    with pytest.raises(SystemExit):
        cli.backup()
