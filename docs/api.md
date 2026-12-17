# Patron API

Status: **live** for private brokers (Privileges and Independence) since 2026-12-10, at
`https://api.maqiatto.com/v1/`. The customer reference is the page at `https://api.maqiatto.com/`
(`api_docs_page()` in `control/web.py`). This file is the operator's view: how it works and why.
The Independence-only endpoints (bottom) are still a design: they wait for the dedicated servers.

## Who gets what

| | Privileges (private broker on br5) | Independence |
|---|---|---|
| Broker status: state, host, ports, limits, connected clients | yes | yes |
| Logins: list, add, change a password, remove | yes | yes |
| Bridges: list with status, add, change, remove | yes | yes |
| Audit log of API and page changes | yes | yes |
| Requests | 60 a minute, 20 of them writes | no limit (safety stop: 1200 a minute) |
| Bridge changes (they restart the broker) | 30 a day, shared with the page | no limit |
| Active tokens | 3 | 10 |
| Logins | 20 | no limit |
| Connections per port / memory | 1000 / 96 MB | no limit / 128 MB |
| Later, with the dedicated servers: topic permissions per login, own listener ports | no | yes |

- Benefits patrons (one account on br5) and free followers get no API.
- The tier numbers live in `control/compose.yml`: `PLAN_LIMITS` (API, logins, bridge changes; `0` = no
  limit) and `PRIVATE_PLANS` (connections, memory). Changing them needs only `maqctl control-up`; brokers
  pick up new connection and memory limits within seconds (`sync_plans`).
- "No limit" still has the safety stop `API_SAFETY_PER_MIN` (1200 a minute per broker) and the 128 MB
  memory cap: every private broker shares one t3.small.

## One central API

A Caddy site, `api.maqiatto.com` (the wildcard DNS record covers it), in front of `control/api.py` in the
control service.
- Only `/` (the reference page) and `/v1/*` reach the control service. Everything else answers a JSON 404,
  and plain HTTP answers `403 https_required` with no redirect, so a token sent over HTTP fails instead of
  being sent twice. HSTS is on. Request bodies over 64 KB are refused.
- The API writes the same tables as the patron page, through the same functions in `control/brokers.py`.
  Every rule is checked in one place, the host re-checks what it writes, and the bridges' egress filter
  applies as usual. The API can do nothing the page can't.
- Independence servers will not expose an API of their own: their agent will listen only to the main host.

## Authentication

- **Tokens** are made and revoked only on the patron page. Each one has a name, scopes and an expiry
  (30, 90 or 365 days, or never).
- **Format:** `mqa_` + 43 random URL-safe characters (256 bits). The prefix makes leaked tokens easy to
  find; it can later be registered with GitHub secret scanning.
  - The token is shown once. Only its SHA-256 is stored (the token is random, so a slow hash isn't needed).
  - The page shows when and from which IP each token was last used. Revoking takes effect at once.
- **Requests** send `Authorization: Bearer mqa_...`. The token decides the broker, so no URL holds a
  broker id that could point at someone else's broker.
- **Scopes:** `read` (always: status, lists, audit log), `logins`, `bridges`. A token can't make tokens.
- **Membership.** When a membership ends, `read` still works and writes answer `403 membership_inactive`.
  A tier without the API (after a downgrade) answers `403 plan_has_no_api`.
- **Failed authentication:** 20 from one IP within 10 minutes block that IP for the rest of the window
  (`429 too_many_failures`), good tokens included. The client IP is Caddy's `X-Forwarded-For`, which Caddy
  sets itself (it ignores one sent by the client).
- **Kill switches:**
  - one broker: *API off* on the admin page (`brokers.api_off`). Its tokens answer `403 api_off` at once
    and the page can't make new ones; the patron keeps the page and the broker. Audited as `api.off`.
  - everyone: `API_ENABLED=false` in `control/compose.yml` and `maqctl control-up`. Every API request
    answers `503 api_disabled`; the pages keep working.

## Limits and abuse

| What | Limit | Answer |
|---|---|---|
| Requests per broker (all its tokens together) | per tier, see above; sliding 60-second window | `429 rate_limited`, `Retry-After` |
| Writes per broker (every authenticated POST, PUT or DELETE) | per tier | `429 rate_limited` |
| Bridge changes | per tier, per day, shared with the page | `429 too_many_changes` |
| Failed authentication per IP | 20 per 10 minutes | `401`, then `429 too_many_failures` |
| Request body | 64 KB, `Content-Type: application/json` only | `413` / `415` |
| Tokens, logins, bridges per broker | per tier / 3 bridges | `409 limit_reached` |

- Limits count per broker, not per token, so more tokens don't buy more requests.
- Counters live in the control service's memory: a restart (`control-up`) resets them.
- Unknown fields in a request are refused (`unknown_field`), so a typo doesn't silently change nothing.
- Every bridge request needs `"permission": true`, the API's form of the page's required tick: the patron
  owns the other broker or has permission to connect to it, and accepts the Terms of Use. Refused bridges
  are recorded too (`bridge.refused`).
- Passwords, keys and certificates are write-only. No answer contains them.
- The access log has no query strings, `Authorization` headers or bodies. The audit log records who,
  what and the result, never the values.
- No CORS (`OPTIONS` answers 405): the API is for servers and scripts.

## Applying changes

- The control service touches `run/control/brokers` (mounted at `/signal`) after every change. On the
  host, `maqiatto-brokers-now.path` notices and runs `brokers.py --now` (under the same lock as the
  per-minute `brokers-apply`, and again while changes keep coming). Measured: a new broker running 2.6 s
  after it was made, a login live in 1.2 s, a plan change applied in 2.4 s.
- Logins reload with SIGHUP; bridges, connection and memory limits restart the broker.
- Writes answer `202` (`201` for adds) with the broker's new `version`; `GET /v1/broker` shows
  `applied_version`, so a script can wait until its change is live.
- **Lost updates:** `GET /v1/broker` sends `ETag: "<version>"`; a write with an older `If-Match` answers
  `412 version_changed`.

## Endpoints (v1)

Errors are `{"error": {"code": "...", "message": "..."}}`; codes don't change.

| Method | Path | Scope | Body | Answer |
|---|---|---|---|---|
| GET | `/v1/token` | any | | this token's name, scopes, broker, expiry |
| GET | `/v1/broker` | read | | id, state, status, `shared_host` (false for Barista brokers, which run only on their dedicated server: then host, ports and `wss_443` are null), host, name, ports, limits, `version`, `applied_version`, `clients_connected`, last backup, `server` (the dedicated server: address, location, IP, listeners, settings, and `membership_ended` with its delete date and how long its snapshot is kept; null without one) |
| GET | `/v1/broker/logins` | read | | `[{"username"}]` |
| POST | `/v1/broker/logins` | logins | `{"username", "password"}` | 201 |
| PUT | `/v1/broker/logins/{username}/password` | logins | `{"password"}` | 202 |
| DELETE | `/v1/broker/logins/{username}` | logins | | 202 (`409` for the last login) |
| GET | `/v1/broker/bridges` | read | | bridges with `state` and `detail`, no secrets |
| GET | `/v1/broker/bridges/{id}` | read | | one bridge |
| POST | `/v1/broker/bridges` | bridges | `host`, `port`, `topics`, `permission: true`, optional `label`, `tls`, `username`, `password`, `client_id`, `ca`, `cert`, `key` | 201 with `id` |
| PUT | `/v1/broker/bridges/{id}` | bridges | the same, `permission: true`; fields left out are kept | 202 |
| DELETE | `/v1/broker/bridges/{id}` | bridges | | 202 |
| GET | `/v1/audit?limit=100` | read | | the most recent changes, from the page, the API and the admin |

- Values follow the page's rules: logins `A-Z a-z 0-9 . _ @ + -` (at most 64), passwords 8 to 128
  characters, bridges as in the README's Bridges section.
- `v1` only ever gets additions. Anything else waits for `v2`, announced at least 3 months ahead.

Independence only, **not built yet** (with the dedicated servers):

| Method | Path | Scope | Body | Answer |
|---|---|---|---|---|
| GET / PUT | `/v1/broker/logins/{username}/topics` | read / topics | the whole list, at most 50 entries | 202 |
| GET / PUT | `/v1/broker/listeners` | read / listeners | `{"mqtt", "mqtts", "ws", "wss"}`: a port, or null | 202 (restarts mosquitto) |

## Data

- `api_tokens`: `id`, `broker_id`, `name`, `token_sha256` (unique), `scopes`, `created_at`, `expires_at`,
  `last_used_at`, `last_used_ip`, `revoked_at`.
- `audit_log`: `id`, `broker_id`, `at`, `source` (`page`, `api:<token id>` or `admin`), `ip`, `action`,
  `target`, `result`. Kept 90 days, except `bridge.*` entries (added, changed, removed, refused), which
  are kept for good: a permanent record of where each broker was connected, and who agreed to it.
- `brokers.clients` / `clients_at`: connected clients (bridges not counted), read by the host every minute.
- `brokers.api_off`: the admin's kill switch.

## Later

- Webhooks (bridge connected or disconnected, a login changed), signed with HMAC like Patreon's.
- An OpenAPI file and Python examples.
- The Independence endpoints above.
