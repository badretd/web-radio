# Deploying Web Radio at `erjanff.eu.org`

This guide deploys Web Radio on an Ubuntu 26.04 LTS server using Docker Compose
for PostgreSQL, FastAPI, and the internal Nginx proxy. Caddy runs on the host,
owns public ports 80 and 443, provisions HTTPS certificates automatically, and
forwards requests to the private Docker endpoint at `127.0.0.1:8080`.

```text
Internet
   |
   +-- :80/:443 --> Caddy --> 127.0.0.1:8080 --> Nginx --> FastAPI
                                                        |
                                                        +--> PostgreSQL
```

## 1. Prepare the server

Connect over SSH and update the system:

```bash
ssh root@YOUR_SERVER_IP
apt update
apt upgrade -y
apt install -y git curl ca-certificates gnupg ufw openssl dnsutils
timedatectl set-ntp true
```

Optionally select the server timezone:

```bash
timedatectl set-timezone Asia/Yekaterinburg
timedatectl status
```

The station's configured IANA timezone controls schedule display; server time
still needs to remain synchronized for TLS, playback, and logging.

## 2. Configure the firewall

Allow SSH and web traffic before enabling UFW:

```bash
ufw allow OpenSSH
ufw allow 80/tcp
ufw allow 443/tcp
ufw enable
ufw status
```

Allow the same ports in the hosting provider's firewall or security group. Do
not expose PostgreSQL, FastAPI, port 8000, or the private proxy port 8080.

## 3. Configure DNS

Create an A record in the DNS control panel:

| Type | Name | Value |
| --- | --- | --- |
| A | `erjanff.eu.org` | The server's public IPv4 address |

Only create an AAAA record when the server has working public IPv6 connectivity.
A broken AAAA record can cause intermittent connections and failed certificate
validation.

Verify propagation:

```bash
dig +short A erjanff.eu.org
dig +short AAAA erjanff.eu.org
dig @1.1.1.1 +short A erjanff.eu.org
```

The A record must return the server's public IPv4 address.

## 4. Install Docker Engine and Compose

Remove conflicting packages if present:

```bash
apt remove -y docker.io docker-compose docker-compose-v2 docker-doc podman-docker containerd runc
```

Add Docker's key and Ubuntu repository:

```bash
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc

. /etc/os-release
tee /etc/apt/sources.list.d/docker.sources >/dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: ${UBUNTU_CODENAME:-$VERSION_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/docker.asc
EOF
```

Refresh APT and verify that Docker has an installation candidate:

```bash
apt update
apt-cache policy docker-ce
```

On Ubuntu 26.04, the repository suite should be `resolute`. Do not proceed if
`apt-cache policy docker-ce` shows `Candidate: (none)`; inspect the output of
`apt update` and `/etc/apt/sources.list.d/docker.sources` first.

Install Docker:

```bash
apt install -y \
  docker-ce \
  docker-ce-cli \
  containerd.io \
  docker-buildx-plugin \
  docker-compose-plugin

systemctl enable --now docker
systemctl status docker --no-pager
docker run --rm hello-world
docker compose version
```

## 5. Install Caddy

Install Caddy from its official Debian/Ubuntu repository:

```bash
apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
  | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
  | tee /etc/apt/sources.list.d/caddy-stable.list
chmod o+r /usr/share/keyrings/caddy-stable-archive-keyring.gpg
chmod o+r /etc/apt/sources.list.d/caddy-stable.list
apt update
apt install -y caddy
systemctl status caddy --no-pager
```

## 6. Clone the application

```bash
mkdir -p /opt/web-radio
git clone YOUR_REPOSITORY_URL /opt/web-radio
cd /opt/web-radio
```

For a private repository, use a read-only SSH deploy key rather than storing a
personal password on the server.

## 7. Create production secrets

```bash
cd /opt/web-radio
cp .env.example .env
openssl rand -hex 32
openssl rand -hex 32
nano .env
```

Use the two outputs as separate secrets:

```dotenv
POSTGRES_PASSWORD=PASTE_FIRST_RANDOM_VALUE_HERE
WEB_RADIO_REFRESH_HASH_KEY=PASTE_SECOND_RANDOM_VALUE_HERE
WEB_RADIO_REGISTRATION_OPEN=true
```

Hexadecimal values are URL-safe, which matters because the database password is
embedded in a SQLAlchemy connection URL. Protect the file:

```bash
chmod 600 .env
```

Never commit `.env` or expose its contents in logs.

## 8. Put Compose into HTTPS production mode

Edit `/opt/web-radio/compose.yaml`. In `app.environment`, replace:

```yaml
WEB_RADIO_ENVIRONMENT: production-http
WEB_RADIO_SECURE_COOKIES: "false"
WEB_RADIO_ALLOWED_ORIGINS: "[]"
```

with:

```yaml
WEB_RADIO_ENVIRONMENT: production
WEB_RADIO_SECURE_COOKIES: "true"
WEB_RADIO_ALLOWED_ORIGINS: '["https://erjanff.eu.org"]'
```

In `web.ports`, replace:

```yaml
ports:
  - "80:80"
```

with:

```yaml
ports:
  - "127.0.0.1:8080:80"
```

Validate the finished configuration:

```bash
cd /opt/web-radio
docker compose config
```

## 9. Configure internal Nginx

Replace `/opt/web-radio/docker/nginx.conf` with:

```nginx
server {
    listen 80 default_server;
    server_name erjanff.eu.org;

    client_max_body_size 3g;

    location / {
        proxy_pass http://app:8000;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;

        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        proxy_request_buffering off;
    }
}
```

Caddy terminates TLS before sending an internal HTTP request. The fixed
`X-Forwarded-Proto https` header tells FastAPI that the original connection was
secure. Port 8080 must remain bound only to `127.0.0.1` for this configuration.

## 10. Start the Docker stack

```bash
cd /opt/web-radio
docker compose up -d --build
docker compose ps
docker compose logs -f app
```

Press Ctrl+C to stop following logs. The containers continue running. The
application entrypoint automatically runs `alembic upgrade head`, including the
broadcast-control migration.

Verify the private endpoint:

```bash
curl -i http://127.0.0.1:8080/health/ready
curl -I http://127.0.0.1:8080/
ss -lntp | grep 8080
```

The listening address must be `127.0.0.1:8080`, not `0.0.0.0:8080`.

## 11. Configure HTTPS with Caddy

Replace `/etc/caddy/Caddyfile` with:

```caddy
erjanff.eu.org {
    encode zstd gzip

    reverse_proxy 127.0.0.1:8080

    header {
        Strict-Transport-Security "max-age=31536000; includeSubDomains"
        X-Content-Type-Options "nosniff"
        Referrer-Policy "strict-origin-when-cross-origin"
        -Server
    }

    log {
        output file /var/log/caddy/web-radio-access.log {
            roll_size 50MiB
            roll_keep 10
            roll_keep_for 720h
        }
        format json
    }
}
```

Create the log file, validate the configuration, and reload Caddy:

```bash
install -o caddy -g caddy -m 0640 /dev/null /var/log/caddy/web-radio-access.log
caddy validate --config /etc/caddy/Caddyfile
systemctl reload caddy
systemctl status caddy --no-pager
journalctl -u caddy -n 100 --no-pager
```

Caddy will obtain and renew a certificate automatically when DNS is correct and
ports 80 and 443 are publicly reachable.

## 12. Verify the public deployment

```bash
curl -i https://erjanff.eu.org/health/ready
curl -I https://erjanff.eu.org/
curl -I http://erjanff.eu.org/
```

HTTP should redirect to HTTPS. Inspect the certificate:

```bash
openssl s_client \
  -connect erjanff.eu.org:443 \
  -servername erjanff.eu.org </dev/null 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates
```

Open:

```text
https://erjanff.eu.org/
https://erjanff.eu.org/admin
```

## 13. Create the owner and close registration

In Studio, create the owner account with a password of at least 12 characters.
Save the one-time recovery key in a password manager, then sign in.

Afterward, edit `/opt/web-radio/.env`:

```dotenv
WEB_RADIO_REGISTRATION_OPEN=false
```

Apply it:

```bash
cd /opt/web-radio
docker compose up -d
docker compose ps
```

Invited users can accept an invitation from a logged-in CLI profile:

```bash
web-radio-player \
  --server https://erjanff.eu.org \
  invitation-accept "INVITATION_TOKEN_OR_URL"
```

## 14. Configure the station

In Studio:

1. Create a station.
2. Open Settings.
3. Choose a URL slug.
4. Set an IANA timezone such as `Asia/Yekaterinburg`.
5. Enable the public browser player.
6. Save the station.
7. Upload the audio catalog and confirm playback rights.
8. Build a schedule using Track, Loop, Entire Catalog, and Pause blocks.
9. Select Go live to begin the schedule from now.

The station controls provide Next Track, Skip Ahead, Stop, and Resume Broadcast.

## 15. Configure backups

Back up both PostgreSQL and `/app/data`, which contains uploaded audio and the
JWT/offline signing keys:

```bash
mkdir -p /var/backups/web-radio
chmod 700 /var/backups/web-radio
nano /usr/local/sbin/backup-web-radio
```

Script contents:

```bash
#!/usr/bin/env bash
set -euo pipefail

PROJECT=/opt/web-radio
DEST=/var/backups/web-radio
STAMP=$(date -u +%Y%m%d-%H%M%S)

cd "$PROJECT"

docker compose exec -T db \
  pg_dump -U web_radio -d web_radio -Fc \
  > "$DEST/database-$STAMP.dump"

docker compose exec -T app \
  tar -czf - -C /app/data . \
  > "$DEST/app-data-$STAMP.tar.gz"

find "$DEST" -type f -mtime +14 -delete
```

Install and test it:

```bash
chmod 700 /usr/local/sbin/backup-web-radio
/usr/local/sbin/backup-web-radio
ls -lh /var/backups/web-radio
```

Create `/etc/systemd/system/web-radio-backup.service`:

```ini
[Unit]
Description=Back up Web Radio database and application data
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/backup-web-radio
```

Create `/etc/systemd/system/web-radio-backup.timer`:

```ini
[Unit]
Description=Run Web Radio backup every day

[Timer]
OnCalendar=*-*-* 03:15:00
Persistent=true
RandomizedDelaySec=900

[Install]
WantedBy=timers.target
```

Enable the timer:

```bash
systemctl daemon-reload
systemctl enable --now web-radio-backup.timer
systemctl list-timers web-radio-backup.timer
```

Copy backups to encrypted off-site storage. Backups on the same VPS do not
protect against disk failure, provider loss, or server compromise.

## 16. Monitoring and maintenance

Useful commands:

```bash
cd /opt/web-radio
docker compose ps
docker compose logs -f app
docker compose logs -f web
docker compose logs -f db
journalctl -u caddy -f
tail -f /var/log/caddy/web-radio-access.log
curl -fsS https://erjanff.eu.org/health/live
curl -fsS https://erjanff.eu.org/health/ready
df -h
docker system df
```

Purge expired playback events periodically:

```bash
cd /opt/web-radio
docker compose exec -T app web-radio-purge-events
```

Never run `docker compose down -v` on the production deployment. The `-v`
option deletes the PostgreSQL and application-data volumes.

## 17. Deploy updates

Back up first:

```bash
/usr/local/sbin/backup-web-radio
```

Then update and rebuild:

```bash
cd /opt/web-radio
git status
git pull --ff-only
docker compose build
docker compose up -d
docker compose logs -f app
```

Verify the release:

```bash
docker compose ps
curl -fsS https://erjanff.eu.org/health/ready
curl -I https://erjanff.eu.org/
```

Also sign in to Studio, inspect the catalog and station timezone, publish or
resume the schedule, and test playback in a private browser window.

## 18. Troubleshooting

### Docker packages have no installation candidate

Check the Ubuntu codename, repository, and package candidate:

```bash
cat /etc/os-release
cat /etc/apt/sources.list.d/docker.sources
apt update
apt-cache policy docker-ce
```

Ubuntu 26.04 uses the `resolute` suite. Installation is ready only when
`apt-cache policy docker-ce` displays a candidate version.

### Caddy cannot obtain a certificate

```bash
dig +short A erjanff.eu.org
dig +short AAAA erjanff.eu.org
ss -lntp | grep -E ':80|:443'
ufw status
journalctl -u caddy -n 200 --no-pager
```

Check for incorrect DNS, a broken AAAA record, blocked ports, or another process
already using ports 80 or 443.

### The public site returns 502

```bash
curl -i http://127.0.0.1:8080/health/ready
cd /opt/web-radio
docker compose ps
docker compose logs --tail=200 app
docker compose logs --tail=100 web
```

### Browser login does not persist

Confirm that the browser uses `https://erjanff.eu.org`, secure cookies are
enabled, and internal Nginx passes `X-Forwarded-Proto https`.

### Upload fails with HTTP 413

Internal Nginx permits 3 GB per request, while the application separately
enforces `WEB_RADIO_UPLOAD_MAX_FILE_BYTES` and
`WEB_RADIO_UPLOAD_MAX_TOTAL_BYTES`. Adjust the relevant limits deliberately.

### Port 80 is already occupied

```bash
ss -lntp | grep ':80'
```

Only Caddy should own public ports 80 and 443. The Compose `web` service must be
bound to `127.0.0.1:8080`.

