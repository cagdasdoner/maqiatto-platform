# Supporters with Independence: dedicated servers (plan)

Status: **ready for requests, set up by hand**. Nothing creates servers on AWS by itself yet.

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
  The address is the broker's own name; a patron without one picks it in the request form.
- **Control service**: `control/control/servers.py` (table `servers`, checks, states), the admin page's
  "Dedicated servers" section (stop, start, delete, and *Record* what exists while servers are set up by
  hand), and `server` in the API's `GET /v1/broker`.
- **Host**: `maqctl servers plan [id]` (`scripts/servers.py`) writes `servers/<id>/`: mosquitto.conf,
  passwd, acl, Caddyfile, cloud-init `user-data.yaml` and `aws-steps.sh` (the exact AWS CLI commands).
  None of it has run on a real server yet.

Until a patron asks: the request appears on the admin page, the operator runs `maqctl servers plan`,
creates the server with `aws-steps.sh` (or the Lightsail console), then records it as running with its IP.
`SERVERS_AUTOMATED=true` changes the page's promise from "1 business day" to "15 minutes"; set it only
when `servers.py apply` exists.

## What the patron gets

- A small cloud server of their own: its own public IP, nothing shared with other customers.
- `<name>.maqiatto.com` with its own certificate.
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
  - Caddy from its apt repository;
  - the agent (Python standard library) as a systemd service.
  All three are installed by cloud-init when the server is created.
- Lightsail firewall:
  - TCP 80, 443 and 1024-65535 from anywhere;
  - TCP 22 only from br5 (52.1.233.201), for updates.
- Daily snapshots use the Lightsail automatic snapshots add-on, which keeps the 7 most recent. They cost
  $0.05/GB-month of changed data, so cents per server.

## Who does what (the same split as the private brokers)

- **Control service** (no AWS access, like it has no Docker access) records the desired state in a new
  `servers` table:
  - member_id, name, state, ports, the API token's hash;
  - `applied_*` columns for the results.
- **Host side** `scripts/servers.py` runs from cron like `brokers-apply`. It uses AWS credentials from an
  IAM role attached to the br5 instance, so no keys are stored on disk. It:
  - creates the instance with cloud-init user data;
  - allocates and attaches a static IP;
  - sets the firewall and enables automatic snapshots;
  - creates the DNS record;
  - waits for the agent's `/api/v1/status`;
  - records the result.
  Deleting a server works in reverse.
- **IAM policy** (least privilege):
  - Lightsail instance, static IP, firewall and snapshot actions, limited to resources tagged
    `maqiatto=independence` where Lightsail supports tag conditions;
  - `route53:ChangeResourceRecordSets` on the maqiatto.com zone only.
- **Ending a membership.** This needs a decision, because a server costs money every hour. Suggestion:
  - stop the server 7 days after the membership ends;
  - after 30 days, delete it and keep its last snapshot for another 30 days.

## DNS

The wildcard `*.maqiatto.com` points at br5, so a dedicated server needs an A record of its own.
GoDaddy's DNS API is not open to small accounts.

**Recommended:** host the maqiatto.com zone on Route 53.
- Cost: $0.50/month, plus $0.40 per million queries.
- The domain stays registered at GoDaddy; only its nameservers change.
- Every existing record (root, www, br5, the wildcard, mail and SendGrid records) is copied first.
- `servers.py` then adds and removes `<name>.maqiatto.com` records.

**Alternative:** delegate only a sub-zone (for example `d.maqiatto.com`) to Route 53. The main zone stays
at GoDaddy, but names become `<name>.d.maqiatto.com`.

## Ports

The patron sets each listener's port: MQTT, MQTT over TLS, WebSocket and Secure WebSocket.
- Allowed: 1024-65535, which includes the standard 1883 and 8883. Each port must be unique.
- Fixed: 443 (Caddy: Secure WebSocket and the API) and 80 (certificates).
- A listener can be turned off.
- Changing a port restarts mosquitto, and clients reconnect.

## API

**Superseded by [api.md](api.md):** one central API at `https://api.maqiatto.com/v1/` for private
brokers and dedicated servers. The agent below is reachable only from br5. The rest of this section is the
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

## Build order (after the decisions above)

1. **AWS access.** Create the Route 53 zone and copy the records. Create the IAM role for br5 and attach
   it to the instance.
2. **Server.** Write the agent and the cloud-init setup, and test them on one Lightsail server
   (cents per hour).
3. **Automation.** Add `servers.py`, the control tables and the patron page.
4. **Launch.** Write the API reference for customers. Then rename and reprice the tier on Patreon.
