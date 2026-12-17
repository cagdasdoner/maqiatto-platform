"""Patron API, https://api.maqiatto.com/v1/ (docs/api.md).

A token belongs to one private broker and carries scopes (read, logins, bridges). Only its SHA-256 is
stored. Every change goes through the same functions as the patron page (control/brokers.py), so the
same checks apply, and it is written to the audit log. Limits per tier come from PLAN_LIMITS.
"""
import collections
import datetime
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import urllib.parse

from . import brokers, config, servers, service, store

log = logging.getLogger("api")
SCOPES = ("read", "logins", "bridges")
TOKEN_RE = re.compile(r"^mqa_[A-Za-z0-9_-]{43}$")
MAX_BODY = 65_536
EXPIRY_DAYS = (30, 90, 365, 0)          # 0 = never
AUTH_FAILS, AUTH_WINDOW = 20, 600       # failed authentications per IP per 10 minutes, then 429
_hits = collections.defaultdict(collections.deque)
_lock = threading.Lock()


class ApiError(Exception):
    def __init__(self, status, code, message, headers=None):
        super().__init__(message)
        self.status, self.code, self.headers = status, code, headers or {}


# ---------- tokens (managed on the patron page only)
def _sha(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def create_token(broker_id, name, scopes, days):
    name = (name or "").strip()[:40] or "token"
    scopes = [s for s in SCOPES if s in set(scopes) | {"read"}]
    days = int(days) if str(days).isdigit() and int(days) in EXPIRY_DAYS else 90
    if store.query("SELECT 1 FROM brokers WHERE id=%s AND api_off=1", (broker_id,)):
        raise brokers.BrokerError("The API is turned off for this broker. Please contact us.")
    most = brokers.limit(broker_id, "tokens", 3)
    active = store.query("SELECT COUNT(*) n FROM api_tokens WHERE broker_id=%s AND revoked_at IS NULL AND "
                         "(expires_at IS NULL OR expires_at > UTC_TIMESTAMP())", (broker_id,))[0]["n"]
    if most and active >= most:
        raise brokers.BrokerError(f"You can have at most {most} active tokens. Revoke one first.")
    raw = "mqa_" + secrets.token_urlsafe(32)
    store.execute("INSERT INTO api_tokens (broker_id, name, token_sha256, scopes, expires_at) VALUES "
                  "(%s, %s, %s, %s, " + ("UTC_TIMESTAMP() + INTERVAL %s DAY)" if days else "%s)"),
                  (broker_id, name, _sha(raw), ",".join(scopes), days or None))
    return raw


def tokens(broker_id):
    return store.query("SELECT id, name, scopes, created_at, expires_at, last_used_at, last_used_ip, "
                       "expires_at IS NOT NULL AND expires_at <= UTC_TIMESTAMP() AS expired FROM api_tokens "
                       "WHERE broker_id=%s AND revoked_at IS NULL ORDER BY id", (broker_id,))


def revoke_token(broker_id, token_id):
    if not store.execute("UPDATE api_tokens SET revoked_at=UTC_TIMESTAMP() WHERE id=%s AND broker_id=%s "
                         "AND revoked_at IS NULL", (token_id, broker_id)):
        raise brokers.BrokerError("This token doesn't exist.")


def has_api(tier_id):
    return bool(config.plan_limits(tier_id).get("api"))


# ---------- limits
def _over(key, most, window=60):
    """Count one hit for key; -> seconds to wait if more than `most` hits in `window`, else 0."""
    now = time.monotonic()
    with _lock:
        q = _hits[key]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= most:
            return int(window - (now - q[0])) + 1
        q.append(now)
        return 0


def _auth_failed(ip):
    with _lock:
        _hits["fail:" + ip].append(time.monotonic())


def _auth_blocked(ip):
    now = time.monotonic()
    with _lock:
        q = _hits["fail:" + ip]
        while q and now - q[0] > AUTH_WINDOW:
            q.popleft()
        return len(q) >= AUTH_FAILS


# ---------- request handling
def authenticate(header, ip):
    if _auth_blocked(ip):
        raise ApiError(429, "too_many_failures", "Too many failed authentications. Try again in 10 minutes.",
                       {"Retry-After": str(AUTH_WINDOW)})
    raw = header[7:].strip() if header.startswith("Bearer ") else ""
    if not TOKEN_RE.match(raw):
        _auth_failed(ip)
        raise ApiError(401, "unauthorized", "Send 'Authorization: Bearer <token>'. Tokens are made on your page.",
                       {"WWW-Authenticate": 'Bearer realm="maqiatto"'})
    rows = store.query("SELECT t.*, b.member_id, b.state AS broker_state, b.api_off FROM api_tokens t JOIN brokers b "
                       "ON b.id=t.broker_id WHERE t.token_sha256=%s AND t.revoked_at IS NULL", (_sha(raw),))
    t = rows[0] if rows else None
    if not t or t["broker_state"] == "deleted" or (t["expires_at"] and t["expires_at"] <= datetime.datetime.utcnow()):
        _auth_failed(ip)
        raise ApiError(401, "unauthorized", "This token is not valid (revoked, expired or unknown).",
                       {"WWW-Authenticate": 'Bearer realm="maqiatto", error="invalid_token"'})
    if t["api_off"]:
        raise ApiError(403, "api_off", "The API is turned off for this broker. Please contact us.")
    patron = (store.query("SELECT * FROM patrons WHERE member_id=%s", (t["member_id"],)) or [None])[0]
    if not patron or not has_api(patron["tier_id"]):
        raise ApiError(403, "plan_has_no_api", "Your Patreon tier doesn't include the API.")
    now = datetime.datetime.utcnow()
    if not t["last_used_at"] or (now - t["last_used_at"]).total_seconds() > 60 or t["last_used_ip"] != ip:
        store.execute("UPDATE api_tokens SET last_used_at=UTC_TIMESTAMP(), last_used_ip=%s WHERE id=%s", (ip, t["id"]))
    return {"token": t, "patron": patron, "scopes": set(t["scopes"].split(",")),
            "limits": config.plan_limits(patron["tier_id"]), "ip": ip}


def _rate(ctx, write):
    """Counted per broker, not per token: more tokens don't buy more requests."""
    bid, lim = ctx["token"]["broker_id"], ctx["limits"]
    per_min = int(lim.get("api_per_min") or 0) or config.API_SAFETY_PER_MIN
    wait = _over(f"r:{bid}", per_min)
    if not wait and write and int(lim.get("api_writes_per_min") or 0):
        wait = _over(f"w:{bid}", int(lim["api_writes_per_min"]))
    if wait:
        raise ApiError(429, "rate_limited", "Too many requests for this broker (all its tokens together). Slow down.",
                       {"Retry-After": str(wait)})


def _need(ctx, scope, write=False):
    if scope not in ctx["scopes"]:
        raise ApiError(403, "missing_scope", f"This token doesn't have the '{scope}' scope.")
    if write:
        p = ctx["patron"]
        if p["deleted"] or p["patron_status"] not in service.PERK_STATUSES:
            raise ApiError(403, "membership_inactive", "Your membership is not active: the API is read-only.")


def _broker(ctx):
    b = (store.query("SELECT * FROM brokers WHERE id=%s", (ctx["token"]["broker_id"],)) or [None])[0]
    if not b or b["state"] == "deleted":
        raise ApiError(404, "not_found", "Your broker doesn't exist any more.")
    return b


def _check_etag(b, headers):
    want = headers.get("If-Match")
    if want and want.strip() not in ("*", f'"{b["version"]}"'):
        raise ApiError(412, "version_changed", "Your broker changed since you read it (If-Match). Read it again.")


def _json(headers, body):
    if not (headers.get("Content-Type") or "").split(";")[0].strip().lower() == "application/json":
        raise ApiError(415, "unsupported_media_type", "Send JSON with 'Content-Type: application/json'.")
    try:
        data = json.loads(body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "invalid_json", "The body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise ApiError(400, "invalid_json", "The body must be a JSON object.")
    return data


def _fields(data, allowed, required=()):
    unknown = sorted(set(data) - set(allowed))
    if unknown:
        raise ApiError(400, "unknown_field", f"Unknown field(s): {', '.join(unknown)}.")
    missing = [k for k in required if data.get(k) in (None, "")]
    if missing:
        raise ApiError(400, "missing_field", f"Missing field(s): {', '.join(missing)}.")
    for k, v in data.items():
        kind = allowed[k]
        if v is not None and not (isinstance(v, kind) and not (kind is int and isinstance(v, bool))):
            raise ApiError(400, "invalid_type", f"'{k}' must be {kind.__name__}.")
    return data


def _broker_error(err):
    text = str(err)
    if "doesn't exist" in text:
        return ApiError(404, "not_found", text)
    if "already exists" in text:
        return ApiError(409, "conflict", text)
    if "at most" in text or "at least one login" in text:
        return ApiError(409, "limit_reached", text)
    if "Too many" in text:
        return ApiError(429, "too_many_changes", text)
    return ApiError(400, "invalid", text)


def _iso(d):
    return d.strftime("%Y-%m-%dT%H:%M:%SZ") if d else None


def _limit_or_none(value):
    return None if not value else int(value)


def broker_view(b, ctx):
    server = servers.for_broker(b["id"])
    ports = config.broker_ports(b["id"])
    named = bool(b["name"]) and b["name_applied"] == b["name"]
    shared = bool(b.get("shared", 1))   # False: the broker runs only on its dedicated server ("server")
    lim = ctx["limits"]
    return {
        "id": b["id"], "state": b["state"], "status": b["applied_state"], "error": b["apply_error"],
        "version": b["version"], "applied_version": b["applied_version"],
        "applied": b["applied_version"] == b["version"] and b["applied_state"] in ("running", "stopped"),
        "shared_host": shared, "name": b["name"],
        "host": (brokers.fqdn(b["name"]) if named else config.PRIVATE_HOST) if shared else None,
        "ports": {"mqtt": ports["MQTT"], "mqtts": ports["MQTT over TLS"], "ws": ports["WebSocket"],
                  "wss": ports["Secure WebSocket"]} if shared else None,
        "wss_443": f"wss://{brokers.fqdn(b['name'])}/mqtt" if named and shared else None,
        "clients_connected": b.get("clients"), "clients_at": _iso(b.get("clients_at")),
        "last_backup": _iso(b.get("backup_at")),
        "limits": {"connections_per_port": _limit_or_none(b["max_conn"]), "memory_mb": b["mem_mb"],
                   "message_bytes": brokers.MAX_PACKET_MB * 1024 * 1024,
                   "logins": _limit_or_none(brokers.max_logins(b["id"])), "bridges": brokers.MAX_BRIDGES,
                   "requests_per_minute": _limit_or_none(lim.get("api_per_min")),
                   "writes_per_minute": _limit_or_none(lim.get("api_writes_per_min")),
                   "bridge_changes_per_day": _limit_or_none(lim.get("restarts_per_day"))},
        "server": servers.view(server, b["name"]) if server else None,
    }


def bridge_view(br, b):
    text, _ = brokers.bridge_status(br, b)
    return {"id": br["id"], "label": br["label"], "host": br["host"], "port": br["port"], "tls": bool(br["tls"]),
            "username": br["remote_user"], "client_id": br["client_id"] or f"maqiatto-{b['id']}-{br['id']}",
            "has_password": bool(br["remote_password"]), "has_ca": bool(br["ca_pem"]),
            "has_client_certificate": bool(br["cert_pem"]), "topics": br["topics"],
            "state": br["state"] or "pending", "detail": text, "state_at": _iso(br["state_at"])}


BRIDGE_FIELDS = {"label": str, "host": str, "port": int, "tls": bool, "username": str, "password": str,
                 "client_id": str, "topics": list, "ca": str, "cert": str, "key": str, "clear_certificates": bool,
                 "permission": bool}


def bridge_form(data, old=None):
    """JSON bridge -> the page form's fields (brokers.save_bridge). Fields left out keep old values."""
    def pick(k, old_key, default=""):
        if k in data and data[k] is not None:
            return data[k]
        return (old or {}).get(old_key, default) if old else default
    topics = data["topics"] if data.get("topics") is not None else (old or {}).get("topics") or []
    if len(topics) > brokers.MAX_BRIDGE_TOPICS:
        raise ApiError(400, "invalid", f"At most {brokers.MAX_BRIDGE_TOPICS} topics per bridge.")
    form = {"b_label": pick("label", "label"), "b_host": pick("host", "host"), "b_port": str(pick("port", "port", "")),
            "b_tls": "1" if pick("tls", "tls", True) else "", "b_user": pick("username", "remote_user") or "",
            "b_pass": data.get("password") or "", "b_clientid": pick("client_id", "client_id") or "",
            "b_ca": data.get("ca") or "", "b_cert": data.get("cert") or "", "b_key": data.get("key") or "",
            "b_clear_cert": "1" if data.get("clear_certificates") else ""}
    for i, t in enumerate(topics):
        if not isinstance(t, dict) or set(t) - {"dir", "topic", "qos", "local", "remote"}:
            raise ApiError(400, "invalid", "Each topic is {dir, topic, qos, local, remote}.")
        if not isinstance(t.get("topic"), str) or not t.get("topic"):
            raise ApiError(400, "invalid", "Each topic needs a 'topic' string.")
        if not isinstance(t.get("qos", 0), int) or isinstance(t.get("qos", 0), bool):
            raise ApiError(400, "invalid", "'qos' is 0, 1 or 2.")
        for k in ("dir", "local", "remote"):
            if t.get(k) is not None and not isinstance(t[k], str):
                raise ApiError(400, "invalid", f"'{k}' must be a string.")
        form.update({f"dir_{i}": t.get("dir") or "out", f"topic_{i}": t["topic"], f"qos_{i}": str(t.get("qos", 0)),
                     f"local_{i}": t.get("local") or "", f"remote_{i}": t.get("remote") or ""})
    if old:
        form["bridge_id"] = str(old["id"])
    return form


ROUTES = [
    ("GET", r"/v1/token", "token"), ("GET", r"/v1/broker", "broker"),
    ("GET", r"/v1/broker/logins", "logins"), ("POST", r"/v1/broker/logins", "login_add"),
    ("PUT", r"/v1/broker/logins/(?P<user>[^/]{1,64})/password", "login_password"),
    ("DELETE", r"/v1/broker/logins/(?P<user>[^/]{1,64})", "login_remove"),
    ("GET", r"/v1/broker/bridges", "bridges"), ("POST", r"/v1/broker/bridges", "bridge_add"),
    ("GET", r"/v1/broker/bridges/(?P<id>\d{1,9})", "bridge"),
    ("PUT", r"/v1/broker/bridges/(?P<id>\d{1,9})", "bridge_change"),
    ("DELETE", r"/v1/broker/bridges/(?P<id>\d{1,9})", "bridge_remove"),
    ("GET", r"/v1/audit", "audit"),
]


def handle(method, path, query, headers, body, ip):
    """-> (status, JSON-able body or None, extra headers). Never raises."""
    try:
        match, allowed = None, []
        for m, rx, name in ROUTES:
            g = re.fullmatch(rx, path)
            if g:
                allowed.append(m)
                if m == method:
                    match = (name, {k: urllib.parse.unquote(v) for k, v in g.groupdict().items()})
        if not allowed:
            raise ApiError(404, "not_found", "No such endpoint. See https://api.maqiatto.com/ for the list.")
        if not match:
            raise ApiError(405, "method_not_allowed", f"Use {', '.join(sorted(set(allowed)))}.",
                           {"Allow": ", ".join(sorted(set(allowed)))})
        if not config.API_ENABLED:
            raise ApiError(503, "api_disabled", "The API is turned off for maintenance. Please try again later.",
                           {"Retry-After": "600"})
        ctx = authenticate(headers.get("Authorization") or "", ip)
        name, args = match
        write = method != "GET"
        _rate(ctx, write)
        return globals()["ep_" + name](ctx, args, query, headers, body)
    except ApiError as err:
        return err.status, {"error": {"code": err.code, "message": str(err)}}, err.headers
    except Exception:
        log.exception("API %s %s failed", method, path)
        return 500, {"error": {"code": "internal", "message": "Something went wrong. Please try again later."}}, {}


def _changed(ctx, b, action, target, status=202):
    brokers.audit(b["id"], f"api:{ctx['token']['id']}", action, target, ip=ctx["ip"])
    b2 = _broker(ctx)
    return status, {"ok": True, "version": b2["version"], "applied_version": b2["applied_version"]}, {
        "ETag": f'"{b2["version"]}"'}


# ---------- endpoints
def ep_token(ctx, args, query, headers, body):
    t = ctx["token"]
    return 200, {"name": t["name"], "scopes": sorted(ctx["scopes"]), "broker_id": t["broker_id"],
                 "created_at": _iso(t["created_at"]), "expires_at": _iso(t["expires_at"])}, {}


def ep_broker(ctx, args, query, headers, body):
    _need(ctx, "read")
    b = _broker(ctx)
    return 200, broker_view(b, ctx), {"ETag": f'"{b["version"]}"'}


def ep_logins(ctx, args, query, headers, body):
    _need(ctx, "read")
    return 200, [{"username": u} for u in brokers.logins(_broker(ctx)["id"])], {}


def ep_login_add(ctx, args, query, headers, body):
    _need(ctx, "logins", write=True)
    data = _fields(_json(headers, body), {"username": str, "password": str}, ("username", "password"))
    b = _broker(ctx)
    _check_etag(b, headers)
    try:
        brokers.add_login(b["id"], data["username"], data["password"])
    except brokers.BrokerError as err:
        raise _broker_error(err) from None
    return _changed(ctx, b, "login.add", data["username"], 201)


def ep_login_password(ctx, args, query, headers, body):
    _need(ctx, "logins", write=True)
    data = _fields(_json(headers, body), {"password": str}, ("password",))
    b = _broker(ctx)
    _check_etag(b, headers)
    try:
        brokers.set_password(b["id"], args["user"], data["password"])
    except brokers.BrokerError as err:
        raise _broker_error(err) from None
    return _changed(ctx, b, "login.password", args["user"])


def ep_login_remove(ctx, args, query, headers, body):
    _need(ctx, "logins", write=True)
    b = _broker(ctx)
    _check_etag(b, headers)
    try:
        brokers.remove_login(b["id"], args["user"])
    except brokers.BrokerError as err:
        raise _broker_error(err) from None
    return _changed(ctx, b, "login.remove", args["user"])


def ep_bridges(ctx, args, query, headers, body):
    _need(ctx, "read")
    b = _broker(ctx)
    return 200, [bridge_view(br, b) for br in brokers.bridges(b["id"])], {}


def _bridge(b, bid):
    br = next((x for x in brokers.bridges(b["id"]) if x["id"] == int(bid)), None)
    if not br:
        raise ApiError(404, "not_found", "This bridge doesn't exist.")
    return br


def ep_bridge(ctx, args, query, headers, body):
    _need(ctx, "read")
    b = _broker(ctx)
    return 200, bridge_view(_bridge(b, args["id"]), b), {}


def _save_bridge(ctx, b, data, form, action):
    # The page's required tick: "I own the other broker or have permission to connect to it."
    if data.get("permission") is not True:
        raise ApiError(400, "permission_required", "Send \"permission\": true to confirm that you own the other "
                       "broker or have permission to connect to it (Terms of Use).")
    form["b_agree"] = "1"
    try:
        bid = brokers.save_bridge(b, form)
    except brokers.BrokerError as err:
        brokers.audit(b["id"], f"api:{ctx['token']['id']}", "bridge.refused",
                      f"{form['b_host'][:200]}:{form['b_port'][:5]}", str(err), ip=ctx["ip"])
        raise _broker_error(err) from None
    br = _bridge(b, bid)
    return bid, _changed(ctx, b, action, f"#{bid} {br['host']}:{br['port']}")


def ep_bridge_add(ctx, args, query, headers, body):
    _need(ctx, "bridges", write=True)
    data = _fields(_json(headers, body), BRIDGE_FIELDS, ("host", "port", "topics"))
    b = _broker(ctx)
    _check_etag(b, headers)
    bid, (status, out, extra) = _save_bridge(ctx, b, data, bridge_form(data), "bridge.add")
    out["id"] = bid
    return 201, out, extra


def ep_bridge_change(ctx, args, query, headers, body):
    _need(ctx, "bridges", write=True)
    data = _fields(_json(headers, body), BRIDGE_FIELDS)
    b = _broker(ctx)
    _check_etag(b, headers)
    old = _bridge(b, args["id"])
    _, result = _save_bridge(ctx, b, data, bridge_form(data, old), "bridge.change")
    return result


def ep_bridge_remove(ctx, args, query, headers, body):
    _need(ctx, "bridges", write=True)
    b = _broker(ctx)
    _check_etag(b, headers)
    old = _bridge(b, args["id"])
    try:
        brokers.remove_bridge(b["id"], old["id"])
    except brokers.BrokerError as err:
        raise _broker_error(err) from None
    return _changed(ctx, b, "bridge.remove", f"#{old['id']} {old['host']}:{old['port']}")


def ep_audit(ctx, args, query, headers, body):
    _need(ctx, "read")
    n = query.get("limit", ["100"])[0]
    n = min(max(int(n), 1), 500) if n.isdigit() else 100
    rows = brokers.recent_changes(_broker(ctx)["id"], n)
    return 200, [{"at": _iso(r["at"]), "source": r["source"], "ip": r["ip"], "action": r["action"],
                  "target": r["target"], "result": r["result"]} for r in rows], {}
