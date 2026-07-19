import uuid
from datetime import timedelta

from sqlalchemy import select, update

from server.app.models import AuditEvent, Invitation, LoginSession, Membership, RefreshToken, Role, User, utcnow


def error_code(response):
    return response.json()["error"]["code"]


def test_health_and_validation_error(client):
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ok"}
    response = client.post("/api/v1/auth/register", json={"email": "bad", "password": "short"})
    assert response.status_code == 422
    assert error_code(response) == "validation_error"
    assert response.headers["x-request-id"]


def test_registration_normalizes_email_and_rejects_duplicate(client):
    body = {"email": " Owner@Example.COM ", "password": "correct horse battery staple"}
    assert client.post("/api/v1/auth/register", json=body).json()["email"] == "owner@example.com"
    duplicate = client.post("/api/v1/auth/register", json=body)
    assert duplicate.status_code == 409
    assert error_code(duplicate) == "account_exists"


def test_recovery_key_rotates_password_key_and_sessions(client):
    created = client.post("/api/v1/auth/register", json={
        "email": "recover@example.com", "password": "first password is long enough"})
    assert created.status_code == 201
    key = created.json()["recovery_key"]
    login = client.post("/api/v1/auth/login", json={"email": "recover@example.com",
        "password": "first password is long enough", "device_label": "Browser", "platform": "web"})
    assert login.status_code == 200
    recovered = client.post("/api/v1/auth/recover", json={"email": "recover@example.com",
        "recovery_key": key, "new_password": "replacement password is long"})
    assert recovered.status_code == 200
    replacement = recovered.json()["recovery_key"]
    assert replacement != key
    assert error_code(client.post("/api/v1/auth/refresh", json={
        "refresh_token": login.json()["refresh_token"]})) == "invalid_refresh_token"
    assert client.post("/api/v1/auth/recover", json={"email": "recover@example.com",
        "recovery_key": key, "new_password": "another replacement password"}).status_code == 400
    assert client.post("/api/v1/auth/login", json={"email": "recover@example.com",
        "password": "replacement password is long", "device_label": "Browser", "platform": "web"}).status_code == 200


def test_login_rejects_unknown_user_and_bad_password(client, account):
    user = account()
    for email, password in (("missing@example.com", "anything at all"), (user["email"], "wrong password")):
        response = client.post("/api/v1/auth/login", json={"email": email, "password": password, "device_label": "PC", "platform": "test"})
        assert response.status_code == 401
        assert error_code(response) == "invalid_credentials"


def test_authentication_required_and_invalid_token(client):
    assert error_code(client.get("/api/v1/me")) == "authentication_required"
    response = client.get("/api/v1/me", headers={"Authorization": "Bearer nonsense"})
    assert response.status_code == 401
    assert error_code(response) == "invalid_token"


def test_me_lists_memberships_and_devices(client, station):
    owner, created = station
    response = client.get("/api/v1/me", headers=owner["headers"])
    assert response.status_code == 200
    assert response.json()["memberships"] == [{"station_id": created["id"], "station_name": "Test Radio", "role": "owner"}]
    assert response.json()["devices"][0]["label"] == "Device 1"


def test_station_timezone_and_cross_station_access(client, account, station):
    owner, created = station
    invalid = client.post("/api/v1/stations", headers=owner["headers"], json={"name": "Bad", "timezone": "Not/AZone"})
    assert invalid.status_code == 422
    outsider = account("outsider@example.com")
    hidden = client.get(f"/api/v1/stations/{created['id']}", headers=outsider["headers"])
    missing = client.get(f"/api/v1/stations/{uuid.uuid4()}", headers=outsider["headers"])
    assert hidden.status_code == missing.status_code == 404
    assert error_code(hidden) == error_code(missing)
    assert error_code(hidden) == "station_not_found"


def test_invitation_workflow_and_single_use(client, account, station):
    owner, created = station
    invitation = client.post(f"/api/v1/stations/{created['id']}/invitations", headers=owner["headers"], json={"role": "listener"})
    listener = account("listener@example.com")
    accepted = client.post("/api/v1/invitations/accept", headers=listener["headers"], json={"token": invitation.json()["token"]})
    assert accepted.status_code == 200
    assert accepted.json()["role"] == "listener"
    reused = client.post("/api/v1/invitations/accept", headers=listener["headers"], json={"token": invitation.json()["token"]})
    assert reused.status_code == 400
    assert error_code(reused) == "invalid_invitation"
    second = client.post(f"/api/v1/stations/{created['id']}/invitations", headers=owner["headers"], json={"role": "listener"})
    duplicate = client.post("/api/v1/invitations/accept", headers=listener["headers"], json={"token": second.json()["token"]})
    assert duplicate.status_code == 409
    assert error_code(duplicate) == "already_a_member"


def test_invitation_permissions(client, account, station, db_factory):
    owner, created = station
    owner_role = client.post(f"/api/v1/stations/{created['id']}/invitations", headers=owner["headers"], json={"role": "owner"})
    assert error_code(owner_role) == "role_not_assignable"
    admin = account("admin@example.com")
    with db_factory() as db:
        admin_user = db.scalar(select(User).where(User.email == admin["email"]))
        db.add(Membership(station_id=uuid.UUID(created["id"]), user_id=admin_user.id, role=Role.admin))
        db.commit()
    forbidden = client.post(f"/api/v1/stations/{created['id']}/invitations", headers=admin["headers"], json={"role": "admin"})
    assert forbidden.status_code == 403
    assert error_code(forbidden) == "role_not_assignable"


def test_invalid_expired_and_duplicate_membership_invitations(client, account, station, db_factory):
    owner, created = station
    listener = account("listener2@example.com")
    bad = client.post("/api/v1/invitations/accept", headers=listener["headers"], json={"token": "x" * 32})
    assert error_code(bad) == "invalid_invitation"
    invite = client.post(f"/api/v1/stations/{created['id']}/invitations", headers=owner["headers"], json={"role": "listener"}).json()
    with db_factory() as db:
        invitation = db.get(Invitation, uuid.UUID(invite["id"]))
        invitation.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert error_code(client.post("/api/v1/invitations/accept", headers=listener["headers"], json={"token": invite["token"]})) == "invalid_invitation"


def test_refresh_rotation_and_reuse_revokes_family(client, account, db_factory):
    user = account()
    first = user["tokens"]["refresh_token"]
    rotated = client.post("/api/v1/auth/refresh", json={"refresh_token": first})
    assert rotated.status_code == 200
    reuse = client.post("/api/v1/auth/refresh", json={"refresh_token": first})
    assert reuse.status_code == 401
    assert error_code(reuse) == "refresh_token_reused"
    assert error_code(client.post("/api/v1/auth/refresh", json={"refresh_token": rotated.json()["refresh_token"]})) == "invalid_refresh_token"
    with db_factory() as db:
        assert db.scalar(select(AuditEvent).where(AuditEvent.action == "auth.refresh_reuse")) is not None


def test_refresh_cookie_requires_allowed_origin(client, account):
    account()
    denied = client.post("/api/v1/auth/refresh", json={})
    assert denied.status_code == 403
    assert error_code(denied) == "csrf_check_failed"
    allowed = client.post("/api/v1/auth/refresh", json={}, headers={"Origin": "https://radio.test"})
    assert allowed.status_code == 200


def test_missing_and_expired_refresh_tokens(client, account, db_factory):
    assert error_code(client.post("/api/v1/auth/refresh", json={})) == "invalid_refresh_token"
    assert error_code(client.post("/api/v1/auth/refresh", json={"refresh_token": "unknown"})) == "invalid_refresh_token"
    user = account()
    with db_factory() as db:
        session = db.scalars(select(LoginSession).order_by(LoginSession.created_at.desc())).first()
        session.expires_at = utcnow() - timedelta(days=1)
        db.execute(update(RefreshToken).where(RefreshToken.session_id == session.id).values(expires_at=session.expires_at))
        db.commit()
    response = client.post("/api/v1/auth/refresh", json={"refresh_token": user["tokens"]["refresh_token"]})
    assert error_code(response) == "invalid_refresh_token"


def test_session_and_device_revocation(client, account):
    user = account()
    me = client.get("/api/v1/me", headers=user["headers"]).json()
    device_id = me["devices"][0]["id"]
    missing_session = client.delete(f"/api/v1/me/sessions/{uuid.uuid4()}", headers=user["headers"])
    assert error_code(missing_session) == "session_not_found"
    missing_device = client.delete(f"/api/v1/me/devices/{uuid.uuid4()}", headers=user["headers"])
    assert error_code(missing_device) == "device_not_found"
    assert client.delete(f"/api/v1/me/devices/{device_id}", headers=user["headers"]).status_code == 204
    assert error_code(client.post("/api/v1/auth/refresh", json={"refresh_token": user["tokens"]["refresh_token"]})) == "invalid_refresh_token"


def test_logout_and_owned_session_revocation(client, account, db_factory):
    user = account()
    with db_factory() as db:
        session_id = db.scalars(select(LoginSession).order_by(LoginSession.created_at.desc())).first().id
    assert client.delete(f"/api/v1/me/sessions/{session_id}", headers=user["headers"]).status_code == 204
    assert error_code(client.post("/api/v1/auth/refresh", json={"refresh_token": user["tokens"]["refresh_token"]})) == "invalid_refresh_token"
    second = account("second@example.com")
    response = client.post("/api/v1/auth/logout", headers=second["headers"])
    assert response.status_code == 204
    assert error_code(client.post("/api/v1/auth/refresh", json={"refresh_token": second["tokens"]["refresh_token"]})) == "invalid_refresh_token"


def test_station_get_and_throttles(client, account, station, monkeypatch):
    from server.app import api

    owner, created = station
    assert client.get(f"/api/v1/stations/{created['id']}", headers=owner["headers"]).json()["role"] == "owner"
    listener = account("throttled@example.com")
    invitation = client.post(f"/api/v1/stations/{created['id']}/invitations", headers=owner["headers"], json={"role": "listener"})

    class Deny:
        def allow(self, _key):
            return False

    monkeypatch.setattr(api, "login_limiter", Deny())
    login = client.post("/api/v1/auth/login", json={"email": owner["email"], "password": owner["password"], "device_label": "PC", "platform": "test"})
    assert login.status_code == 429
    assert error_code(login) == "login_throttled"
    monkeypatch.setattr(api, "accept_limiter", Deny())
    response = client.post("/api/v1/invitations/accept", headers=listener["headers"], json={"token": invitation.json()["token"]})
    assert response.status_code == 429
    assert error_code(response) == "invitation_throttled"


def test_framework_http_error_uses_envelope(client):
    response = client.get("/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "http_error"
