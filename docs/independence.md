# Supporters with Independence: dedicated servers

Status: **automated** (`servers.py apply`, built and tested on real servers 2026-12-16). It acts only
while `SERVERS_AUTOMATED=true`; with it false, servers are set up by hand as below.

Built (2026-12-12):
- **Patron page** (tiers in `SERVER_TIERS`): a "Your dedicated server" card. The patron requests a server
  and later changes its settings there:
  - location (Lightsail regions, `servers.REGIONS`, narrowed by `SERVER_REGIONS`) and size
    (`SERVER_SIZES`, the first one included in the tier);
  - each listener on or off with its port, plus Secure WebSocket on 443 (always on);
  - who can connect (IP addresses and ranges, applied by the Lightsail firewall);
  - the daily snapshot hour;
  - broker settings: largest message, messages kept for an offline client, retained messages;
  - per-login topic permissions (`broker_users.topics`, written to mosquitto's `acl_file`).
  The address is `<name>.d.maqiatto.com`, from the broker's own name; a patron without one picks it in
  the request form.
- **Control service**: `control/control/servers.py` (table `servers`, checks, states), the admin page's
  "Dedicated servers" section (stop, start, delete, and *Record* what exists while servers are set up by
  hand), and `server` in the API's `GET /v1/broker`.
- **Host**: `maqctl servers plan [id]` (`scripts/servers.py`) writes `servers/<id>/`: mosquitto.conf,
  passwd, acl, Caddyfile, the launch script `user-data.sh` and `aws-steps.sh` (the exact AWS CLI commands),
  plus `aws-stop.sh` or `aws-delete.sh` when a server should be stopped or deleted.

Until a patron asks: the request appears on the admin page, the operator runs `maqctl servers plan`,
creates the server with `aws-steps.sh` (or the Lightsail console), then records it as running with its IP.
`SERVERS_AUTOMATED=true` (control/compose.yml) changes the page's promise from "1 business day" to
"15 minutes", hides the admin page's *Record* form, and lets `maqctl servers-apply` act.

Built 2026-12-16, **`servers.py apply`** (cron every minute, `maqctl servers-apply`, one at a time
through flock; log `/var/log/maqiatto-servers.log`). Each run compares every `servers` row with what
exists on AWS (found by the tags `maqiatto=independence` and `server=<id>`) and does the next step:
- **create**: static IP, DNS, instance with the launch script, firewall, daily snapshots. Ready in about
  2 minutes;
- **change**: writes mosquitto.conf, passwd, acl and bridge certificates over SSH (Lightsail's temporary
  SSH certificate, port 22 open only to the main host). Logins and topics reload mosquitto, listeners and
  bridges restart it. If mosquitto won't start with the new files, the previous ones go back and the
  error is recorded. Firewall changes go to Lightsail;
- **move** (another region or size): a new server `maqiatto-s<id>-v<version>` with its own IP. When it
  answers, mosquitto's stored data (retained messages, sessions) is copied from the old server, then the
  old one and its IP are deleted. The name follows the new IP, so clients reconnect once. Took 158 s;
- **stop / start**: 25 s each, then the settings are pushed again;
- **delete**: final snapshot (tag `kind=final`, `delete-after`, more than 10 minutes), delete the
  server, release its IP, remove the DNS record. Snapshots past their date are deleted hourly;
- **restore**: an active row whose server was deleted comes back from the newest final snapshot in that
  region, with a new IP; the snapshot is deleted once it runs.

While anything is in progress a run keeps going for about 40 seconds, 10 seconds apart. A server is
healthy when its listeners accept TCP and the TLS ones show a valid certificate for its name. Errors go
to `apply_error` and the patron sees "not running right now"; the same server is retried after 5
minutes or at once when its settings change. A server that worked before and stops answering gets
its settings pushed again, which also starts a broker that is down.

Alerts (SES, from `control/secrets.env`: `SES_SMTP_*`, `MAIL_FROM`, `ALERT_TO`) go to the operator for
ready, moved, restored, stopped, deleted and each new error, at most 30 a day. At most 10 servers
(`MAX_SERVERS`); more wait as errors until the limit is raised. State between runs:
`servers/state.json`.

Tested: `apply --test FILE` reads rows from a JSON file instead of the database and writes results back
to it, against real AWS.

## What the patron gets

- A small cloud server of their own: its own public IP, nothing shared with other customers.
- `<name>.d.maqiatto.com` with its own certificate.
- Mosquitto listening on ports the patron chooses (for example the standard 1883 and 8883), plus Secure
  WebSocket on 443.
- An HTTP API, and the same controls on their page, for logins and per-login topic permissions.
- A daily snapshot of the whole server, the last 7 kept.
- No connection limit beyond what the server can carry.

## Server

| | Lightsail $5 plan, nano (chosen) | EC2 `t4g.nano` |
|---|---|---|
| CPU / RAM / disk | 2 vCPU (burst), 512 MB, 20 GB SSD | 2 vCPU (burst), 512 MB, 8 GB gp3 |
| Public IPv4 | included (static IP free while attached) | $3.65/month |
| Data out | 1 TB/month included, then $0.09/GB | 100 GB/month free per account, then $0.09/GB |
| Price | **$5/month** | about $7.40/month |

Check the prices on the AWS pages before launch.

- Ubuntu 24.04 with a 1 GB swap file. **No Docker on the server**: on 512 MB, Docker would take about 100 MB.
  Instead the server runs:
  - mosquitto 2.0.x from the Mosquitto PPA;
  - Caddy from its apt repository (the certificate; a timer copies it to mosquitto).
  Both are installed by the launch script (`user-data.sh`) when the server is created. There is no agent:
  settings arrive over SSH from the main host, and the API is the central one ([api.md](api.md)). Lightsail
  runs user data as a shell script (it puts its own script in front), so it is not `#cloud-config`.
- Lightsail firewall:
  - TCP 80, 443 and 1024-65535 from anywhere;
  - TCP 22 only from the main host (52.1.233.201), for updates.
- Daily snapshots use the Lightsail automatic snapshots add-on, which keeps the 7 most recent. They cost
  $0.05/GB-month of changed data, so cents per server.

## Who does what (the same split as the private brokers)

- **Control service** (no AWS access, like it has no Docker access) records the desired state in a new
  `servers` table:
  - member_id, name, state, ports, the API token's hash;
  - `applied_*` columns for the results.
- **Host side** `scripts/servers.py` runs from cron like `brokers-apply`. It uses AWS credentials from an
  IAM role attached to the main host (EC2 instance "Maqiatto", i-0e7c3f2257850e731, the one machine that
  runs maqiatto.com, br5 and the control service), so no keys are stored on disk. It:
  - allocates a static IP and creates the DNS record first, so the name already points to the server
    when it boots and Caddy's certificate is issued at the first try;
  - creates the instance with the launch script as user data, then attaches the static IP;
  - sets the firewall and enables automatic snapshots;
  - waits until the listeners answer;
  - records the result.
  Measured 2026-12-16 (us-east-1, nano): fully ready in about 100 seconds. AWS steps 26 s, packages
  about 60 s, certificate 6 s, then mosquitto. The launch script runs under /bin/sh (Lightsail puts its
  own script in front of ours), and it restarts `ssh.service` so Lightsail's SSH logins work on 24.04.
  Deleting a server works in reverse.
- **IAM policy** (least privilege): [aws/servers-role-policy.json](aws/servers-role-policy.json).
  - Lightsail: read anything; create only servers tagged `maqiatto=independence`; start, stop, delete,
    firewall, snapshots and static IPs only on resources with that tag.
  - Route 53: A/AAAA records in the `d.maqiatto.com` zone only (zone Z079148538MIWQ44VCM1H), so the role can't
    touch maqiatto.com itself, its mail records or anything else in the account.
- **Ending a membership** (decided 2026-12-14; `servers.sync_memberships()` after every Patreon sync).
  When the membership no longer includes a server (ended, payment declined, or a lower tier):
  - the patron page says when the server is deleted and how long its snapshot is kept;
  - 7 days later a final manual snapshot is taken and the server is deleted (not stopped: Lightsail
    bills a stopped server like a running one, and deletes automatic snapshots with the server);
  - the snapshot is kept 30 more days (tag `delete-after`);
  - back in the tier within the 7 days: nothing changes. Back while the snapshot is kept: the server is
    created again from it (`create-instances-from-snapshot`), with a new IP address; its address
    `<name>.d.maqiatto.com` follows.

## DNS

Servers are named `<name>.d.maqiatto.com` (SERVER_DOMAIN). Only the sub-zone `d.maqiatto.com` is hosted
on Route 53; maqiatto.com stays at GoDaddy, whose DNS API isn't open to small accounts.
- Cost: $0.50/month for the zone, shared by all servers, plus $0.40 per million queries.
- GoDaddy gets four NS records named `d`, pointing at the zone's Route 53 name servers. They win over
  the `*.maqiatto.com` wildcard for `d` and every name under it.
- The patron's private broker keeps `<name>.maqiatto.com` on the main host, and both run side by side,
  so devices move to the server when the patron is ready.

## Ports

The patron sets each listener's port: MQTT, MQTT over TLS, WebSocket and Secure WebSocket.
- Allowed: 1024-65535, which includes the standard 1883 and 8883. Each port must be unique.
- Fixed: 443 (Caddy: Secure WebSocket and the API) and 80 (certificates).
- A listener can be turned off.
- Changing a port restarts mosquitto, and clients reconnect.

## API

**Superseded by [api.md](api.md):** one central API at `https://api.maqiatto.com/v1/` for private
brokers and dedicated servers. The per-server agent was not built. The rest of this section is the
first sketch, kept for reference.

Base URL: `https://<name>.maqiatto.com/api/v1/`. Every request sends `Authorization: Bearer <token>`.
- The token is shown once on the patron's page and can be replaced from there.
- The server and the control database store only its SHA-256.
- Answers are JSON. Errors look like `{"error": "..."}`.
- Changes apply at once: logins and topics through a mosquitto reload (SIGHUP), ports through a restart.

| Method | Path | Body | Result |
|---|---|---|---|
| GET | `/status` | | version, uptime, connected clients, listeners |
| GET | `/users` | | `[{username, topics: [{topic, access}]}]` |
| POST | `/users` | `{username, password, topics?}` | 201 |
| PUT | `/users/{username}/password` | `{password}` | 204 |
| DELETE | `/users/{username}` | | 204 |
| GET | `/users/{username}/topics` | | `[{topic, access}]` |
| POST | `/users/{username}/topics` | `{topic, access: read\|write\|readwrite}` | 201 |
| DELETE | `/users/{username}/topics?topic=<url-encoded>` | | 204 |
| GET | `/listeners` | | `{mqtt, mqtts, ws, wss}` (port or null) |
| PUT | `/listeners` | `{mqtt?, mqtts?, ws?, wss?}` | 200 with the new ports |

Rules for these values:
- Logins follow the private brokers' rules (`A-Z a-z 0-9 . _ @ + -`, at most 64 characters).
- Topics follow MQTT syntax (`#` only as the whole last level, `+` only as a whole level).
- Logins and topics are stored in mosquitto's `password_file` (`$7$` hashes) and `acl_file`.
- A new login can use no topics until some are added.

## Money, per server per month

Costs:
- AWS: Lightsail $5.00, snapshots about $0.10-0.50, Route 53 $0.50 shared by all servers.
- Patreon: about 8-13% plus $0.30 per payment, depending on the plan.

| Price | Patreon fees | AWS | Left |
|---|---|---|---|
| $19.90 | about $2.0-2.9 | about $5.5 | **about $11.5-12.4** |
| $24.90 | about $2.4-3.5 | about $5.5 | about $15.9-17.0 |

For comparison, Privileges at $9.90 leaves about $8.3-8.8 and costs almost nothing extra.

## Build order (done up to 3)

1. **AWS access.** Create the `d.maqiatto.com` zone and add its NS records at GoDaddy. Create the IAM
   role with [aws/servers-role-policy.json](aws/servers-role-policy.json) and attach it to the main host.
   Require IMDSv2 with hop limit 1 on that instance, so containers can't read the role's credentials.
2. **Server.** Write the agent and the launch script, and test them on one Lightsail server
   (cents per hour).
3. **Automation.** Add `servers.py`, the control tables and the patron page.
4. **Launch.** Write the API reference for customers. Then rename and reprice the tier on Patreon.
