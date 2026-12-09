# Patron API (design)

Status: **design, nothing built yet**. It replaces the per-server API sketched in `independence.md`.

## Who gets what

| | Privileges (private broker on br5) | Independence (own server) |
|---|---|---|
| Broker status: state, host, ports, limits, connected clients | yes | yes, plus CPU, memory and disk |
| Logins: list, add, change a password, remove | yes | yes |
| Bridges: list with status, add, change, remove | yes | yes |
| Topic permissions per login (read / write / readwrite) | no: every login may use every topic | yes |
| Listener ports | no: fixed slots | yes |
| Audit log of API and page changes | yes | yes |

Benefits patrons (one account on br5) get no API.

**Decision needed:** whether Privileges gets the API at all. Recommended: yes. It costs nothing extra, it
lets the API ship and be tested now, before any Independence server exists, and per-login topic
permissions and own ports still make Independence the bigger plan.

## One central API

`https://api.maqiatto.com/v1/`: a Caddy site (the wildcard DNS record already covers the name) in front of
a new `api.py` in the control service.
- The control service already owns the desired state of every broker, so the API writes the same tables
  as the patron page, through the same functions in `control/brokers.py`. Every rule is checked in one
  place, the host re-checks what it writes, and the bridges' egress filter applies as usual.
- Independence servers don't expose an API of their own. Their agent listens only to br5: the server's
  firewall allows br5's IP only, and br5 authenticates with a per-server secret. One public endpoint means
  one place for authentication, rate limits and the audit log, and nothing to attack on customers' servers.
- The API changes nothing that the patron page couldn't change, and the page can do everything the API can.

## Authentication

- **Tokens.** The patron creates tokens on their page, up to 5 per broker, each with:
  - a name;
  - scopes;
  - an optional expiry date.
- **Token format:** `mqa_` + 43 random URL-safe characters (256 bits).
  - The prefix makes leaked tokens easy to find. It can later be registered with GitHub secret scanning.
  - The token is shown once. Only its SHA-256 is stored: the token is random, so a slow hash isn't needed.
  - The page shows when and from which IP each token was last used.
  - Revoking a token takes effect at once.
- **Requests** send `Authorization: Bearer mqa_...`. The token decides which broker is used, so no URL
  contains a broker id. Ids in URLs can't point to another patron's broker.
- **Scopes:**
  - `read`: status, lists and the audit log;
  - `logins`: add, change a password, remove;
  - `bridges`: add, change, remove (each change restarts the broker);
  - `topics` and `listeners`: Independence only.

  A token can't create or change tokens. Only the page can, and the page is opened through the patron's
  Patreon link, later through Sign in with Patreon.
- **Membership.** While a membership is not active, only `read` works. Writes answer
  `403 membership_inactive`.
- **Kill switches:**
  - the admin page can turn the API off for one broker;
  - `API_ENABLED=false` turns it off for everyone.

## Limits and abuse

| What | Limit | Answer |
|---|---|---|
| Requests per token | 60 per minute (bursts of 20) | `429`, `Retry-After` |
| Writes per token | 20 per minute | `429` |
| Failed authentication per IP | 20 per 10 minutes, then blocked for 15 minutes | `401`, then `429` |
| Bridge changes (they restart the broker) | 30 per broker per day, shared with the page | `429 too_many_changes` |
| Request body | 64 KB, `Content-Type: application/json` only | `413` / `415` |
| Logins per broker | as on the page (`MAX_LOGINS`) | `409` |

- Unknown fields in a request are refused, not ignored, so a typo doesn't silently change nothing.
- Passwords (login passwords, a bridge's remote password, private keys) are write-only. No answer ever
  contains them.
- Logs never contain the `Authorization` header or request bodies. The audit log records who, what and
  the result, never the values.
- No CORS: the API is meant for servers and scripts. A token in a web page would be visible to anyone who
  opens the page.
- HTTPS only (Caddy, TLS 1.2+, HSTS). Plain HTTP gets no redirect, so a token sent over it fails instead
  of being sent twice.

## Applying changes

- Private brokers are applied by the host's `brokers-apply`, today once a minute. That is too slow for an
  API. Plan: a small host loop (systemd) that checks every 3 seconds whether any broker's `version` is ahead
  of its `applied_version`, and runs the apply when one is.
  - Logins then apply in about 3 seconds (mosquitto reloads them on SIGHUP, without a restart).
  - Bridges apply in about 5 seconds (with a restart).
- Writes answer `202 Accepted` with the broker's new `version`. `GET /v1/broker` shows `applied_version`, so
  a script can wait until its change is live.
- **Lost updates.** `GET` answers carry `ETag: "<version>"`, and writes may send `If-Match`. If the broker
  changed in between, the answer is `412`.

## Endpoints (v1)

Answers are JSON. Errors are `{"error": {"code": "login_exists", "message": "..."}}`, with codes that won't
change.

| Method | Path | Scope | Body | Answer |
|---|---|---|---|---|
| GET | `/v1/broker` | read | | state, host, ports, name, limits, `version`, `applied_version`, connected clients, last backup |
| GET | `/v1/broker/logins` | read | | `[{"username"}]` |
| POST | `/v1/broker/logins` | logins | `{"username", "password"}` | 201 |
| PUT | `/v1/broker/logins/{username}/password` | logins | `{"password"}` | 202 |
| DELETE | `/v1/broker/logins/{username}` | logins | | 202 (`409` for the last login) |
| GET | `/v1/broker/bridges` | read | | `[{"id", "label", "host", "port", "tls", "username", "topics", "state", "detail"}]` |
| POST | `/v1/broker/bridges` | bridges | as GET without id and status, plus `password`, `ca`, `cert`, `key` | 202 with `id` |
| PUT | `/v1/broker/bridges/{id}` | bridges | the same; fields left out are kept | 202 |
| DELETE | `/v1/broker/bridges/{id}` | bridges | | 202 |
| GET | `/v1/audit?limit=100` | read | | the most recent changes, from the page and the API |
| GET | `/v1/token` | any | | this token's name, scopes, expiry |

Independence only:

| Method | Path | Scope | Body | Answer |
|---|---|---|---|---|
| GET | `/v1/broker/logins/{username}/topics` | read | | `[{"topic", "access"}]` |
| PUT | `/v1/broker/logins/{username}/topics` | topics | the whole list, at most 50 entries | 202 |
| GET | `/v1/broker/listeners` | read | | `{"mqtt", "mqtts", "ws", "wss"}`: a port, or null when off |
| PUT | `/v1/broker/listeners` | listeners | the same | 202 (restarts mosquitto) |

- Topic permissions are replaced as a whole list (`PUT`). That makes a call safe to repeat, and avoids
  URL-encoding `#` and `+` in paths.
- Values follow the rules the page already uses:
  - logins: `A-Z a-z 0-9 . _ @ + -`, at most 64 characters;
  - passwords: 8 to 128 characters;
  - bridges: everything in the README's Bridges section;
  - ports: 1024-65535 and unique, except 443 and 80.
- `v1` only ever gets additions. Anything else waits for `v2`, announced at least 3 months ahead.

## Data

- `api_tokens`:
  - `id`, `broker_id`, `name`, `token_sha256` (unique), `scopes`;
  - `created_at`, `expires_at`, `last_used_at`, `last_used_ip`, `revoked_at`.
- `audit_log`:
  - `id`, `broker_id`, `at`;
  - `source`: `page`, `api:<token id>` or `admin`;
  - `ip`, `action`, `target`, `result`.
  - Kept 90 days. The page writes to it as well, so the patron sees every change in one place.

## Later

- **Webhooks** (bridge connected or disconnected, a login changed), signed with HMAC like Patreon's. They
  would leave br5 through the same kind of egress filter as the bridges.
- An OpenAPI file and a short guide with `curl` and Python examples, on the docs site.

## Build order

1. Tokens and the audit log on the patron page, `api.maqiatto.com` in Caddy, and the `read` endpoints.
2. Logins and bridges writes, rate limits, `ETag`, and the 3-second apply loop.
3. The Independence endpoints, together with the agent, once the servers exist.
4. The customer guide.
