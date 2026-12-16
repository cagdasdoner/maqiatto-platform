# MaQiaTTo container platform

Runs several isolated MQTT brokers ("tenants") on one host. Today: **free** (maqiatto.com) and
**dedicated** (br5.maqiatto.com) on the shared EC2 host **i-0e7c3f2257850e731** (us-east-1, t3.small,
Ubuntu 24.04, SSH key `maqiattoAWST3Small.pem`), deployed at `/opt/maqiatto`; `maqctl` is on the
PATH there (`sudo maqctl ...`).

Both tenants use the standard ports. Each binds them on its own private IP (`BIND_IP` in
`tenant.env`) with its own Elastic IP and DNS name. New paying patrons get a **private broker**
instead (one small container each, on br5's IP with its own block of ports; see below), so they
need no extra IP or DNS name.

```
                 :80/:443                          per-tenant host ports
 internet ──► caddy (TLS, auto Let's Encrypt) ─► <t>-web:8080      <t>-mosquitto ◄── MQTT clients
                     │ certs synced by maqctl certsync ───────────────────┘
                     │
   shared core:  mariadb (schema + 2 users per tenant)   mongo (db + user per tenant)
```

| Tenant | Website | Private IP → public IP | MQTT / WS / MQTTS / WSS | MariaDB schema | Mongo DB |
|---|---|---|---|---|---|
| dedicated | br5.maqiatto.com | 172.31.18.47 (primary) → 52.1.233.201 | 1883 / 8883 / 3883 / 4883 | mqtt_dedicated | maqiatto_dedicated |
| free | maqiatto.com, www | 172.31.27.13 (secondary) → 52.22.201.156 | 1883 / 8883 / 3883 / 4883 | mqtt_free | maqiatto_free |

## Layout
- `app/` – the web app (hackathon-starter fork), one image for every tenant. Behaviour differences are env flags
  (`RUN_DEDICATED`, `SHOW_SIGNUP`, `SHOW_BROKER_STATS`, public host/ports).
- `mosquitto/` – mosquitto 2.0.23 + mosquitto-go-auth 3.0.0 (MySQL backend, reads the existing `PBKDF2$sha256$901$…` hashes).
  `base/` compiles both (`maqiatto/mosquitto-base:<version>`, built off the host); the image on top only adds the
  template and entrypoint. See "Broker upgrade to 2.0.23".
- `core/` – caddy, mariadb 10.11, mongo 4.4 (4.4 because the app's Mongo drivers need the legacy wire protocol).
- `tenant/compose.yml` – template for one tenant (broker + web), started as compose project `mq-<tenant>`.
- `control/` – Patreon service (Python): webhook + sync, patrons' private pages, admin overview. See below.
- `tenants/<name>/` – `tenant.env` (ports, limits, flags), `site.caddy`; generated on the server and git-ignored:
  `secrets.env`, `app.env` (legacy mail/OAuth keys), `certs/`.

## Day-to-day
```
sudo maqctl ps free                 # status
sudo maqctl logs free mosquitto     # last 100 log lines
sudo maqctl restart free web
sudo maqctl backup                  # also runs nightly (02:41), kept 7 days in /var/backups/maqiatto
sudo maqctl certsync                # also runs every 6 h; restarts a broker only when its cert changed
```
Deploying code changes: copy the changed files to `/opt/maqiatto/...`, `sudo maqctl build`, `sudo maqctl up <t>`.

## Patreon control service (`control/`)
Compose project `maqiatto-control`, reached through Caddy on maqiatto.com, the main site (`PUBLIC_BASE`;
`www` sends these paths to it). br5.maqiatto.com answers `/p/*` and `/patreon/*` with a 308 to the same
path on maqiatto.com, except the webhook and the sign-in paths, which it still passes to the service
(both are registered at Patreon on br5):
- `/patreon/webhook` – Patreon webhook (all `members:*` triggers, HMAC-MD5 signed). Each event re-reads the
  member from the API. A full sync also runs at start-up and every 6 h.
- `/p/<token>` – each active paying patron's private page: tier, status, a change booked for the next billing
  date (from the pledge history), and their broker. Tiers in `PRIVATE_PLANS` (Privileges, Independence)
  create and manage a private broker there; patrons who already had a br5 account keep seeing it. Benefits
  patrons create a maqiatto.com account there (`TIER_TENANT` maps tiers to tenants). Nothing is disabled
  automatically yet.
- `/patreon/join` – where br5's `/signup` and `/register` redirect (Caddy, to maqiatto.com). Signup on br5 is closed;
  paid accounts are created only from patrons' private pages. maqiatto.com signup stays open.
- `/patreon/login` → Patreon → `/patreon/oauth/callback` – **Sign in with Patreon** (below).
- `/patreon/unsubscribe` – one-click unsubscribe from the invitation mails (below).
- `/patreon/terms` – the Terms of Use, with the Acceptable Use rules and the privacy notice
  (`control/control/terms.py`; change `UPDATED` with the text). `maqiatto.com/terms`, `br5.maqiatto.com/terms`
  and `api.maqiatto.com/terms` redirect there (Caddy). Every control page links it in its footer, and so do
  the mails, the broker and token forms, the bridge tick, the API reference, the websites' footer and the
  maqiatto.com signup form (`app/views`).
- `/patreon/admin` – admin overview: patrons, linked accounts, page links (copy and send via Patreon),
  private brokers (stop / start / delete, API off / on), mail, and the latest webhook events. HTTP Basic:
  `admin` / `ADMIN_PASSWORD` from `control/secrets.env`.
- `https://api.maqiatto.com/` and `/v1/*` – the patron API (`docs/api.md`), a Caddy site of its own.

Data lives in MariaDB `maqiatto_control`, which is in the nightly backup. In the tenants' broker schemas
the `control` DB user may only read, insert and delete in `users`, and read and write `perks` (see below).
`control` in Mongo has readWrite on the tenants' web databases.
```
sudo maqctl control-init patreon.env  # first time: secrets, DB + Mongo users (file holds the PATREON_* keys)
sudo maqctl control-up                # build + (re)start after code changes
sudo maqctl control-webhook           # register/repair the Patreon webhook (stores its secret)
sudo docker exec maqiatto-control-control-1 python -m control status
```
Patreon tokens: the service refreshes the creator token itself and keeps it in the DB. After that, the
copies in your local `.env` are stale. Note: `will_pay_amount_cents` is in the patron's own currency, so
don't compare it with tier prices.

### Sign in with Patreon
Patrons and followers open `https://maqiatto.com/patreon/login` instead of keeping their page link.
- OAuth 2 with the same Patreon client (scope `identity` only). The redirect URI is
  `https://maqiatto.com/patreon/oauth/callback` (registered in the client's settings, next to the older
  br5 one). `OAUTH_REDIRECT` in control/compose.yml can override it; sign-in starts on that URI's host
  (`/patreon/login` elsewhere, e.g. on br5, redirects there) and ends on the patron's page. A random
  `state` in a short-lived cookie (`mq_oauth`, path `/patreon/oauth`, HttpOnly, Secure, SameSite=Lax)
  must match, or the callback answers 400.
- The callback reads the user's id and memberships of our campaign, refreshes those members from the
  creator API (so a pledge made a minute ago counts), and finds the patron by `patrons.user_id`. A paying
  patron is sent to their page; a free follower or a stranger gets the tiers and the join link. Nothing
  from the sign-in is stored besides what the member sync stores anyway, and Patreon's access token is
  dropped at once.

### Mail (Amazon SES)
The service sends three mails, each at most once per member (`mail_log`):
- `welcome_paid` – tiers above $3.30: how to sign in and set up the private broker.
- `thanks_benefits` – the $3.30 tier: thanks, the perk, and what the higher tiers add.
- `invite_free` – free followers: the paid tiers, for unlimited and uninterrupted access.

How it works:
- SMTP with STARTTLS to the SES Mail Manager ingress endpoint (`SES_SMTP_HOST`, `SES_SMTP_PORT`,
  `SES_SMTP_USER`, `SES_SMTP_PASS` and optionally `MAIL_FROM` / `MAIL_REPLY_TO` in `control/secrets.env`).
  Its rule set must have a "send to internet" action, and the From domain must be a verified SES
  identity, or mail is accepted but never delivered.
- The mode is set on the admin page: **off** (default: nothing is sent), **test** (every mail goes to the
  admin's test address, subject `[TEST]`), **on**. The admin page also sends one sample of each mail.
- The members who existed when mail was set up (2026-12-10: 152) are recorded as `baseline` and get
  nothing automatically. The admin page can send one kind to them as a campaign, once, except the free
  invitation: existing free followers are never invited (operator's decision, 2026-12-10; `NO_CAMPAIGN`).
- New members get theirs when the webhook or the sync sees them qualify. A mail waiting in the queue is
  dropped if the member no longer qualifies (an upgrade, a cancellation). Nobody gets a thank-you or an
  invitation after a welcome.
- The two invitations carry `List-Unsubscribe` (one-click, RFC 8058) and a link signed with HMAC
  (`mail_key` setting). Opening the link only asks; the POST unsubscribes (`mail_optout`). Members on
  `.invalid` addresses are never mailed.
- `sudo docker exec maqiatto-control-control-1 python -m control mail-test <kind> <address>` sends a sample
  from the command line (`success@simulator.amazonses.com` reaches no one).

### Patron perk on the free broker: topics without the email prefix
On maqiatto.com every topic is stored as `<email>/<topic>`, and wildcards already work inside that prefix.
Paying patrons (any paid tier, while active or while Patreon retries a declined payment) may also use
topics without the prefix:
- The free broker runs with `ACL_MODE=prefix` (`tenants/free/tenant.env`, rendered by
  `mosquitto/entrypoint.sh`). A listed topic outside `<username>/` only works while the user is in
  `mqtt_free.perks`. Removing the row switches those topics off without deleting them.
- The control service keeps the `source='patreon'` rows in step: after every full sync and webhook event,
  and when a patron opens their page. The account is the one linked on the page, else the one created
  there, else the one under the Patreon email. Patrons whose maqiatto.com account uses another email link
  it on their page (password check, 5 failed tries per 15 min).
- Rows added by hand are `source='manual'` and the service never touches them:
  `sudo maqctl perk free list|add <user>|del <user>`. The `metrics` user (`$SYS/#`) and one old
  pre-Patreon account are manual.
- The website (`/configure`) enforces the rules for unprefixed topics: the first level must be a literal
  (no `#`/`+`), no `@`, no leading `$`, and not used by another user, so nobody can reach other users'
  topics. `#` only alone as the last level and `+` only as a whole level, for everyone.
- Deleting a topic on `/configure` now deletes only the caller's row. It used to delete the first row with
  that topic text, whoever owned it.

### Connections per user on the free broker (measuring; limits come next)
Decided 2026-12-10: every user of maqiatto.com gets a limit on simultaneous connections, with a higher
one for patrons (perk). The numbers will be set from measurements; nothing is enforced yet.
- `tenants/free/tenant.env` has `CONNECTION_MESSAGES=true`, so the broker logs every login and
  disconnect. The service `maqiatto-connwatch@free` (`scripts/connwatch.py`, installed with
  `maqctl connwatch-install free`) follows those lines. Every few seconds it writes the counts to
  `mqtt_free.conn_counts` (now) and `mqtt_free.conn_peaks` (highest per user per UTC day). Its state is in
  `/var/lib/maqiatto/connwatch-free.json`; a broker restart starts from zero, because every client
  reconnects then. The connect lines are at log level notice (`log_type notice` in the template).
- At the current traffic the broker writes about 14 log lines a second, mostly from devices fighting
  over the same client id. Docker keeps 3 × 10 MB, about 2-3 hours. A watcher that is down longer than
  that misses lines and may count gone clients until the next broker restart. On 2026-12-10, the
  watcher's total stayed within about 10 of the broker's TCP connections; the rest were logins still
  in progress.
- `sudo maqctl connections free [days] [--users]` shows the distribution, and how many users each limit
  would have stopped (with and without the perk).
- The plan for enforcing: the broker's user query also checks `conn_counts` against the user's limit, so a
  login over the limit is refused. Connections that are already open are never cut.

### Topic rule on br5
br5 has no prefixes, so since 2026-12-09 `/configure` applies the same first-level rule there (without the `@`
check): no wildcard first level, no leading `$`, and a first level used by another account is refused, so no
br5 account can read another's traffic. First levels that two accounts already shared keep working for both.

### Private brokers (`mqc-<n>`)
Every new patron of a tier in `PRIVATE_PLANS` (`control/compose.yml`, `tier:connections per port:MB`) gets
their own broker instead of an account on the shared br5 broker:
- Broker *n* is the container `mqc-<n>` (`eclipse-mosquitto:2.0.23`, host network) listening on br5's private
  IP, so clients use `br5.maqiatto.com` with its Let's Encrypt certificate. Ports: `20000 + 10n` MQTT,
  `+1` MQTT over TLS, `+2` WebSocket, `+3` Secure WebSocket (n = 1..999; broker 1 = 20010-20013). Slots
  are never reused. **The EC2 security group must allow TCP 20000-29999.**
- Patrons create the broker and manage its logins on their page (passwords are stored only as mosquitto
  `$7$` hashes). Every login may use every topic of its own broker. Limits: Privileges 1000 connections
  per port and 96 MB; Independence (until its dedicated servers exist) no connection limit and 128 MB;
  messages up to 1 MB. Logins, API and bridge-change limits per tier are in `PLAN_LIMITS`. A tier change
  adjusts the limits within seconds.
- The control service only records what should exist (tables `brokers`, `broker_users`); it has no Docker
  access. The host applies it (`scripts/brokers.py`): it writes `/opt/maqiatto/brokers/<n>/config/`
  (mosquitto.conf, passwd, a copy of br5's certificate) and `data/`, starts/restarts containers, reloads
  logins with SIGHUP, and records the result (`applied_*`). It logs only changes, to
  `/var/log/maqiatto-brokers.log`.
  - **At once:** after every change the control service touches `run/control/brokers` (its only window on
    the host, mounted at `/signal`); `maqiatto-brokers-now.path` runs `brokers.py --now`. A new broker runs
    about 3 seconds after the patron clicks.
  - **Every minute:** cron runs `maqctl brokers-apply` anyway (same lock), which also reads bridge status
    and connected clients and restarts the brokers within a minute of a renewed br5 certificate.
  - Both units are installed by `maqctl cron-install`.
- Containers run without capabilities except SETUID/SETGID, `no-new-privileges`, 64 processes, 0.25-0.5 CPU.
  An idle broker uses about 3 MB.
- `sudo maqctl brokers` lists them. Stopping or deleting is done on the admin page (delete needs a
  stopped broker and removes its stored messages).

### Own names (`<name>.maqiatto.com`, tiers in `NAME_TIERS`)
Patrons of these tiers (Privileges, Independence) can give their broker a name, when creating it or later
on their page.
- DNS: one wildcard record `*.maqiatto.com A 52.1.233.201` (GoDaddy) covers every name; records that
  exist (`www`, `br5`, ...) take precedence over it. Nothing is created per name. A name whose DNS points
  anywhere but br5's IP is refused, as are reserved words (`RESERVED` in `control/brokers.py`), `xn--`
  and `br<n>`/`ns<n>`/`mx<n>`. Names: 3-30 characters, `a-z 0-9` and single hyphens.
- `brokers-apply` writes one Caddy site per named broker to `/opt/maqiatto/brokers/caddy/brokers.caddy`
  (imported by `core/Caddyfile`) and reloads Caddy; a reload that fails restores the old file. Caddy gets the
  name's certificate by HTTP-01 (Let's Encrypt, a few seconds) and proxies `wss://<name>/mqtt` on port 443
  to the broker's WebSocket port. Plain HTTPS on the name shows a one-line help text.
- Mosquitto has no SNI, so once the name's certificate exists in `core/caddy-data`, the next apply puts it
  on the broker's own TLS ports (MQTT over TLS, Secure WebSocket) and records `name_applied`; until then the
  page keeps showing `br5.maqiatto.com`. Caddy renews the certificate, and the broker restarts with it.
- A name can change once every 7 days. A name that is given up (rename, delete, or a move to a tier
  without names) is held for 30 days (`name_holds`): nobody else can take it, the same broker can take it
  back. Patrons who end their membership keep it, like the broker itself.
- Let's Encrypt allows 50 new certificates per week for maqiatto.com; renewals are exempt.

### Backups of private brokers
The nightly `maqctl backup` also saves every private broker's `data/` (mosquitto.db: retained messages,
sessions, queued messages) as `/var/backups/maqiatto/<stamp>/brokers/mqc-<n>.tar.gz`, kept 7 days like
the rest, and records `brokers.backup_at` (shown on the patron's page). Logins and names are in the
control database dump of the same night. Restoring is done on request:

```bash
sudo maqctl broker-restore 1                  # list broker 1's backups
sudo maqctl broker-restore 1 20261211-0241    # stop, swap data/, start; old data in data.before-restore
```

### Bridges of private brokers
Patrons can connect their broker to up to 3 other MQTT brokers (their own servers, AWS IoT, HiveMQ Cloud...)
and copy up to 10 topic filters each, **out** (published here, sent there) or **in** (there to here), with a
prefix on either side. Table `broker_bridges`; each becomes a `connection b<id>` section in the broker's
mosquitto.conf, so saving a bridge restarts the broker.
- MQTT 3.1.1, clean session, `try_private false`, retry 10-120 s. TLS checks the other broker's
  certificate against the system CAs, or a CA the patron pastes; client certificate + key (unencrypted
  PEM) for AWS IoT and the like, written to `brokers/<n>/config/bridges/b<id>/` (uid 1883, 0600).
- No "both" direction, and on one host:port no `in` filter may overlap an `out` filter after prefixes:
  with `try_private false` the other broker can't tell a bridge from a client, so either would loop.
- The web form refuses private, loopback and link-local targets (every address the name resolves to must
  be public IPv4), ports such as 22/25/53/3306, `$` topics, wildcards in prefixes, and any space, quote or
  control character (nothing typed can add a line to mosquitto.conf; `scripts/brokers.py` checks again).
  30 bridge changes per broker per day on Privileges.
- Saving a bridge needs a tick (the API: `"permission": true`): the patron owns the other broker or has
  permission to connect to it, and accepts the Terms of Use. Every bridge change, and every refused
  attempt, stays in `audit_log` for good (other entries: 90 days), with the time, source and IP.
- **Egress filter:** DNS can change after the check, so iptables decides, not the form. Chain
  `MAQIATTO-BROKERS` (filter `OUTPUT`, uid 1883 = the brokers' mosquitto user, NEW connections only)
  rejects 0/8, 10/8, 100.64/10, 127/8 (except DNS to 127.0.0.53), 169.254/16 (AWS metadata), 172.16/12
  (the VPC and Docker networks), 192.0.0/24, 192.168/16, 198.18/15 and 224/3, and all IPv6. Replies to
  clients aren't NEW, and the tenant brokers run in Docker's own network, so neither is affected. iptables
  rules are not persistent: `maqiatto-egress.service` (installed by `maqctl cron-install`) sets the chain at
  boot before Docker, and every `brokers-apply` checks it; if it can't be set, bridges are left out of
  every config.
- **Status:** each broker has a hidden login `maqiatto!status` (password in `brokers/<n>/status.json`,
  root only; `!` can't be in a patron's login). Each minute `brokers-apply` reads the retained
  `$SYS/maqiatto/bridge/b<id>/state` (1 connected / 0 not; clients can't publish to `$SYS`) and takes the
  reason from the broker's log (wrong login, certificate, TLS, refused...), then stores it in
  `broker_bridges.state/detail` for the patron's page.
- The remote password is stored as typed (the bridge has to send it); the page never shows it back.

## Adding a tenant (a full broker + website of its own)
1. `cp -r tenants/dedicated tenants/<name>`; edit `tenant.env` (unique `TENANT`, schema/db names, host,
   and either a free `BIND_IP` (new private IP, see "Extra IP" below) or a unique set of ports).
2. Put the app settings in `tenants/<name>/app.env` (at minimum `SESSION_SECRET`).
3. `sudo maqctl tenant-init <name>` → `sudo maqctl up <name>` → open the ports in the security group.
4. For a website: DNS → this host, `site.caddy.off` → adjust host name → `sudo maqctl site-enable <name>`.

Each tenant gets its own MariaDB users (app: read/write, broker: read-only) and Mongo user, its own
CPU/memory limits and its own broker process. Tenants share one Docker network.

## Extra IP for a tenant
1. EC2 console (us-east-1) → the instance → Actions → Networking → Manage IP addresses → eth0 →
   Assign new IP address (leave it automatic) → Save. Note the new private IP.
2. Elastic IPs → Allocate → Associate → Instance = this host (i-0e7c3f2257850e731), Private IP = the new one.
3. On the host: `sudo maqctl add-ip <private-ip>` (configures it now and at boot), put it in
   `BIND_IP=` of the tenant, `sudo maqctl up <tenant>`.

## Broker upgrade to 2.0.23 (2026-12-16)
Mosquitto 2.0.23 (released 2026-11-17 with 2.1.4) carries the security fixes of 2.0.19 and 2.0.21 (a memory
leak any logged-in client can trigger with crafted SUBSCRIBEs, a further fix for CVE-2023-28366, a bridge
crash), the secure websockets fixes of 2.0.22, and crash fixes for OpenSSL and persistence in 2.0.23. We stay
on the 2.0 series: 2.1 rewrote websockets (2.1.3 fixed a remote-code-execution bug in it, 2.1.4 a password
regression of 2.1.3), deprecates `password_file`/`acl_file`, and go-auth, archived upstream, is untested there.
- go-auth's last image stops at mosquitto 2.0.18, so `mosquitto/base/Dockerfile` builds the same plugin
  (tag 3.0.0, pinned commit) against 2.0.23 (sha256 as the official image), on Debian 12 as before.
  Build it on a PC and load it on the host:
  ```
  docker build --platform linux/amd64 -t maqiatto/mosquitto-base:2.0.23 mosquitto/base
  docker save maqiatto/mosquitto-base:2.0.23 | gzip -1 | ssh <host> 'gunzip | sudo docker load'
  sudo maqctl build        # on the host: maqiatto/mosquitto:latest and :2.0.23 (quick, adds files only)
  ```
- Tenants use `maqiatto/mosquitto:${BROKER_TAG:-latest}`. Rollback: `BROKER_TAG=2.0.18` in tenant.env,
  `sudo maqctl up <t> mosquitto` (the old image is kept as `maqiatto/mosquitto:2.0.18`).
- Done: **dedicated** at 16:20 UTC and **free** at 16:36 UTC (e2e 14/14 and 16/16; about 95% of clients back
  within a minute). Private brokers: `scripts/brokers.py` IMAGE is `eclipse-mosquitto:2.0.23` (tested: logins,
  TLS, WS/WSS, bridge).
- Since 2.0.20 the broker checks the MQTT v5 Response Topic of every stored message and refuses to start
  ("Couldn't open database") if one is invalid. Free's mosquitto.db had one: a retained message on
  one user's `<email>/dev/available/` from an MQTTX client, with an empty Response Topic and Content Type.
  At 16:34 UTC it was republished with the same payload (`offline`), retained, without properties, by a
  temporary superuser (deleted). **Before any future upgrade, test-load a copy of each tenant's mosquitto.db
  with the new version** (a sandbox container on the `maqiatto` network plus `BROKER=... IMG=... e2e.sh`).
- Behaviour change for clients: 2.0.20+ disconnects a client that publishes with an invalid (e.g. empty)
  Response Topic, as MQTT 5 requires. Old MQTTX versions did that.
- `scripts/e2e.sh` takes `BROKER=<alias> IMG=<image>` to test a sandbox broker, and checks the perk rule on
  `ACL_MODE=prefix` tenants.

## Migration history (done)
- 2026-11-12: dedicated (11:47 UTC) and free (11:53 UTC) moved from their legacy servers (br5 in
  sa-east-1, the old free host in eu-west-3) to this host. DNS: br5.maqiatto.com -> 52.1.233.201,
  maqiatto.com and www -> 52.22.201.156. The old servers forwarded client ports here until 20:18 UTC.
- 2026-11-13: both legacy servers and their AWS accounts closed. The one-off migration and rollback
  scripts were removed; there is no rollback target any more.
- The original exports from the legacy databases are kept in `/opt/maqiatto/migration/<tenant>-<stamp>/`.
- Test suite: `sudo /opt/maqiatto/scripts/e2e.sh <tenant>` (needs the tenant running).

## Behaviour changes vs. the old servers
- MQTT TLS (3883/4883) now presents a real Let's Encrypt RSA certificate. Clients that pinned the old
  self-signed `ca.crt` must switch to the system CA store. TLS 1.2+ is required.
- Offline persistent sessions expire after 14 days (`persistent_client_expiration`); the old broker kept them forever.
  Sessions imported from the old brokers had no stored expiry and caused "received null username" ACL
  log floods. On 2026-12-08 the ones that never reconnected (5,948 dedicated, 14,320 free) were cleared
  by connecting once with each client id and a clean session; their ~140k queued messages were dropped.
- Connection log messages are off by default (`CONNECTION_MESSAGES=false` in tenant.env).
- The app no longer logs signup passwords.
- Both brokers are served from N. Virginia (free was in Paris, dedicated in São Paulo).
