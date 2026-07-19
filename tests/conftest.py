from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from server.app import api, dependencies
from server.app.config import Settings, get_settings
from server.app.db import Base, get_db
from server.app.main import app
from server.app.rate_limit import FixedWindowLimiter
from server.app.security import TokenManager


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        jwt_key_path=tmp_path / "jwt.pem",
        refresh_hash_key="test-refresh-hash-key-32-bytes-long",
        allowed_origins=["https://radio.test"],
        secure_cookies=False,
        login_attempts=20,
        audio_storage_path=tmp_path / "audio",
    )


@pytest.fixture
def db_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")

    @event.listens_for(engine, "connect")
    def pragmas(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    yield factory
    engine.dispose()


@pytest.fixture
def client(settings, db_factory, monkeypatch) -> Iterator[TestClient]:
    manager = TokenManager(settings)

    def override_db() -> Iterator[Session]:
        with db_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: settings
    monkeypatch.setattr(api, "token_manager", manager)
    monkeypatch.setattr(dependencies, "token_manager", manager)
    monkeypatch.setattr(api, "login_limiter", FixedWindowLimiter(20, 300))
    monkeypatch.setattr(api, "accept_limiter", FixedWindowLimiter(20, 300))
    monkeypatch.setattr(api, "register_limiter", FixedWindowLimiter(20, 300))
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def account(client):
    counter = 0

    def create(email: str | None = None):
        nonlocal counter
        counter += 1
        email = email or f"user{counter}@example.com"
        password = "correct horse battery staple"
        response = client.post("/api/v1/auth/register", json={"email": email, "password": password})
        assert response.status_code == 201
        login = client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": password, "device_label": f"Device {counter}", "platform": "test"},
        )
        assert login.status_code == 200
        tokens = login.json()
        return {"email": email, "password": password, "tokens": tokens, "headers": {"Authorization": f"Bearer {tokens['access_token']}"}}

    return create


@pytest.fixture
def station(client, account):
    owner = account("owner@example.com")
    response = client.post(
        "/api/v1/stations",
        headers=owner["headers"],
        json={"name": "Test Radio", "timezone": "UTC", "retention_days": 30},
    )
    assert response.status_code == 201
    return owner, response.json()
