# Authentication and access control

## Chosen design

Use password-based user accounts initially, short-lived signed JWT access tokens,
and rotating opaque refresh tokens. JWTs are useful for inexpensive API checks;
opaque refresh tokens make session revocation straightforward. Do not store
long-lived JWTs or put station roles into tokens for offline authorization because
membership can change.

Access tokens last 10 minutes and contain `sub`, `session_id`, `device_id`, `iat`,
`exp`, `iss`, and `aud`. The API loads current station membership for protected
operations. Use asymmetric signing (Ed25519/EdDSA) with a `kid` header so keys can
rotate. Validate algorithm, issuer, audience, timestamps, and token type.

Refresh tokens are random 256-bit values, stored only as a keyed hash in the
database. Rotate on every use. Reuse of an already-rotated token revokes the whole
session family. Browser refresh tokens live in `Secure`, `HttpOnly`, `SameSite`
cookies; native players store them in the operating system credential vault.

## Login and devices

Passwords are hashed with Argon2id using parameters benchmarked for the server.
Apply per-account and per-IP login throttles without revealing whether an account
exists. Owners and admins SHOULD enable TOTP or WebAuthn; require a second factor
for destructive membership and signing-key actions when implemented.

Each native installation registers a device. Sessions are individually visible
and revocable. A device ID is not a secret and is never accepted without a valid
token. Do not use browser local storage for refresh tokens.

## Authorization

Authorization is station-scoped role-based access control with explicit ownership
checks. The server—not the UI—enforces every rule.

| Capability | Owner | Admin | Scheduler | Listener |
| --- | :---: | :---: | :---: | :---: |
| Listen and download schedules | yes | yes | yes | yes |
| Submit own playback events | yes | yes | yes | yes |
| Edit/publish schedules | yes | yes | yes | no |
| Import/publish catalog | yes | yes | no | no |
| View station metrics | yes | yes | no | own only |
| Invite/remove members | yes | yes | no | no |
| Change roles/retention/station owner | yes | no | no | no |

Admins cannot promote anyone to owner or remove the owner. A station must always
have exactly one owner. All privileged changes create immutable audit records.

## Invitations and recovery

Invitations are single-use random tokens, stored hashed, scoped to a station and
role, and expire after 48 hours. Invitation acceptance and account recovery are
rate-limited.

Account registration returns a high-entropy recovery key exactly once. Users
must store it in a password manager or another secure offline location. Recovery
requires the normalized account email, the recovery key, and a new password; it
revokes every active session and rotates the key. The service deliberately does
not depend on email verification or email-based password reset.

## Offline authorization

The signed offline entitlement described in `playback-and-sync.md` is separate
from an access token and grants only playback of a specific downloaded revision.
It cannot call APIs. Keep its lifetime short, bind it to a device, and rotate the
offline-signing key independently from API keys.

## Security baseline

- TLS is required outside localhost; secrets never appear in URLs or logs.
- Mutating cookie-authenticated routes require CSRF protection.
- CORS uses an explicit origin allowlist and never combines wildcard origins with
  credentials.
- Return generic authorization errors and prevent cross-station object lookup.
- Audit login, refresh reuse, invitations, role changes, catalog publication, and
  schedule publication.
- Back up keys securely and document rotation before production use.
