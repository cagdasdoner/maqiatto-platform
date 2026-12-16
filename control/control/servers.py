"""Dedicated servers (tiers in SERVER_TIERS): a small cloud server of the patron's own, in the AWS
location they choose, running their broker (docs/independence.md).

Like brokers.py, this service only records what should exist (table servers, and per-login topic
permissions in broker_users.topics). It has no AWS access: the host-side scripts/servers.py reads the
records and creates, changes or removes the servers, and writes the results to applied_*. Until that
runs automatically (SERVERS_AUTOMATED), the operator sets servers up by hand from the admin page.

A server runs its patron's broker: the same logins and bridges, at its own address
<name>.d.maqiatto.com (SERVER_DOMAIN). The private broker on the main host keeps running at
<name>.maqiatto.com, so devices move over when the patron is ready.

When the membership no longer includes a server (ended, declined payment, lower tier), the server is
deleted after DELETE_AFTER_DAYS, and a final snapshot of it kept KEEP_SNAPSHOT_DAYS more (a stopped
Lightsail server costs as much as a running one). A patron who comes back while the snapshot is kept
gets the server back from it, with a new IP address (sync_memberships, run after each sync).
"""
import datetime
import ipaddress
import json
import logging
import os
import re

from . import brokers, config, store

log = logging.getLogger("servers")
BrokerError = brokers.BrokerError

# AWS Lightsail regions a patron can choose. SERVER_REGIONS (comma list of codes) narrows it; the
# host script checks each against `aws lightsail get-regions` before creating anything.
REGIONS = [
    ("North America", [("us-east-1", "Virginia, USA"), ("us-east-2", "Ohio, USA"), ("us-west-2", "Oregon, USA"),
                       ("ca-central-1", "Montreal, Canada")]),
    ("Europe", [("eu-west-1", "Ireland"), ("eu-west-2", "London, UK"), ("eu-west-3", "Paris, France"),
                ("eu-central-1", "Frankfurt, Germany"), ("eu-north-1", "Stockholm, Sweden")]),
    ("Asia Pacific", [("ap-south-1", "Mumbai, India"), ("ap-southeast-1", "Singapore"),
                      ("ap-southeast-3", "Jakarta, Indonesia"), ("ap-northeast-1", "Tokyo, Japan"),
                      ("ap-northeast-2", "Seoul, South Korea"), ("ap-southeast-2", "Sydney, Australia")]),
]
# Lightsail bundles: code -> (label, what it has). SERVER_SIZES (comma list) says which a patron can
# pick; the first is the default and the one included in the tier.
SIZES = {
    "nano_3_0": ("Nano", "2 vCPUs (burst), 512 MB memory, 20 GB SSD, 1 TB transfer a month"),
    "micro_3_0": ("Micro", "2 vCPUs (burst), 1 GB memory, 40 GB SSD, 2 TB transfer a month"),
    "small_3_0": ("Small", "2 vCPUs (burst), 2 GB memory, 60 GB SSD, 3 TB transfer a month"),
}
LISTENERS = (("mqtt", "MQTT", 1883), ("mqtts", "MQTT over TLS", 8883), ("ws", "WebSocket", 8080),
             ("wss", "Secure WebSocket", 8443))
FIXED_PORTS = {22, 80, 443}            # SSH (from the main host only), certificates, Secure WebSocket
MESSAGE_MB = (1, 4, 16)                # a 512 MB server can't hold many larger messages
QUEUED = (100, 1000, 10000, 100000)
MAX_ALLOW = 20
MAX_TOPIC_RULES = 50
REGION_CHANGE_DAYS = 7
ACCESS = ("read", "write", "readwrite")
DELETE_AFTER_DAYS = 7
KEEP_SNAPSHOT_DAYS = 30


def region_names():
    allowed = {c.strip() for c in os.environ.get("SERVER_REGIONS", "").split(",") if c.strip()}
    return {code: f"{city} ({code})" for _, items in REGIONS for code, city in items
            if not allowed or code in allowed}


def size_codes():
    picked = [c.strip() for c in os.environ.get("SERVER_SIZES", "nano_3_0").split(",") if c.strip() in SIZES]
    return picked or ["nano_3_0"]


def has_server(tier_id):
    return bool(tier_id) and str(tier_id) in config.server_tiers()


def automated():
    return config.SERVERS_AUTOMATED


def fqdn(name):
    return f"{name}.{config.SERVER_DOMAIN}"


def for_broker(broker_id):
    rows = store.query("SELECT * FROM servers WHERE broker_id=%s AND state <> 'deleted'", (broker_id,))
    if not rows:
        return None
    s = rows[0]
    s["allow"] = [x for x in (s["allow_from"] or "").split(",") if x]
    return s


def ports(s):
    """{key: port or None} of a server's listeners (443 is always on, for Secure WebSocket)."""
    return {k: s[f"{k}_port"] for k, _, _ in LISTENERS}


# ---------- checks (scripts/servers.py repeats them before writing anything to a server)

def parse_settings(form, old=None):
    """The setup / settings form -> a dict of columns. Raises BrokerError with a message for the patron."""
    regions = region_names()
    region = (form.get("s_region") or (old or {}).get("region") or "").strip()
    if region not in regions:
        raise BrokerError("Please choose a location from the list.")
    size = (form.get("s_size") or (old or {}).get("size") or size_codes()[0]).strip()
    if size not in size_codes():
        raise BrokerError("Please choose a server size from the list.")
    out = {"region": region, "size": size}
    used = {}
    for key, label, _ in LISTENERS:
        on = form.get(f"s_{key}_on") == "1"
        raw = (form.get(f"s_{key}_port") or "").strip()
        if not on:
            out[f"{key}_port"] = None
            continue
        if not raw.isdigit() or not 1024 <= int(raw) <= 65535:
            raise BrokerError(f"{label}: the port is a number from 1024 to 65535.")
        port = int(raw)
        if port in FIXED_PORTS:
            raise BrokerError(f"{label}: port {port} is used by the server itself. Please choose another one.")
        if port in used:
            raise BrokerError(f"{label} and {used[port]} can't share port {port}.")
        used[port] = label
        out[f"{key}_port"] = port
    out["allow_from"] = ",".join(parse_allow(form.get("s_allow") or "")) or None
    hour = (form.get("s_snapshot") or "3").strip()
    if not hour.isdigit() or not 0 <= int(hour) <= 23:
        raise BrokerError("The snapshot time is an hour from 0 to 23 (UTC).")
    out["snapshot_hour"] = int(hour)
    mb = (form.get("s_message_mb") or "1").strip()
    if not mb.isdigit() or int(mb) not in MESSAGE_MB:
        raise BrokerError("Please choose a message size from the list.")
    out["message_mb"] = int(mb)
    queued = (form.get("s_queued") or "1000").strip()
    if not queued.isdigit() or int(queued) not in QUEUED:
        raise BrokerError("Please choose a queue size from the list.")
    out["queued_messages"] = int(queued)
    out["retain"] = int(form.get("s_retain") == "1")
    return out


def parse_allow(text):
    """'Who can connect': IPv4/IPv6 addresses or ranges, one per line or comma separated. Empty = anyone."""
    nets = []
    for part in re.split(r"[\s,]+", text.strip()):
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise BrokerError(f"'{part[:50]}' is not an IP address or range like 81.2.69.0/24.") from None
        if not net.is_global:
            raise BrokerError(f"{net} is a private or reserved range: only public addresses reach the server.")
        if net.prefixlen == 0:
            continue                      # 0.0.0.0/0 = anyone, the same as leaving the box empty
        if str(net) not in nets:
            nets.append(str(net))
    if len(nets) > MAX_ALLOW:
        raise BrokerError(f"At most {MAX_ALLOW} addresses or ranges.")
    return nets


def parse_topics(text):
    """Topic permissions of one login: one rule a line, '<read|write|readwrite> <topic filter>'.
    Empty = every topic. -> list or None."""
    rules = []
    for n, line in enumerate(text.replace("\r\n", "\n").split("\n"), 1):
        line = line.strip()
        if not line:
            continue
        bits = line.split(None, 1)
        if len(bits) != 2 or bits[0].lower() not in ACCESS:
            raise BrokerError(f"Line {n}: write 'read', 'write' or 'readwrite', a space and a topic, "
                              f"for example 'read sensors/#'.")
        topic = bits[1].strip()
        brokers.check_filter(topic, f"Line {n}")
        rule = {"topic": topic, "access": bits[0].lower()}
        if rule not in rules:
            rules.append(rule)
    if len(rules) > MAX_TOPIC_RULES:
        raise BrokerError(f"A login can have at most {MAX_TOPIC_RULES} topic rules.")
    return rules or None


def topics_text(rules):
    return "\n".join(f"{r['access']} {r['topic']}" for r in rules or [])


# ---------- changes

def _bump(server_id):
    store.execute("UPDATE servers SET version=version+1 WHERE id=%s", (server_id,))
    brokers.signal()


def request(broker, tier_id, form):
    """The patron asks for their server. -> server id."""
    if not has_server(tier_id):
        raise BrokerError("A dedicated server is part of a higher tier.")
    if broker["state"] != "active":
        raise BrokerError("Your broker is stopped. Please contact us on Patreon.")
    if for_broker(broker["id"]):
        raise BrokerError("You already have a server.")
    if form.get("s_agree") != "1":
        raise BrokerError("Please confirm that you have read how the move works.")
    values = parse_settings(form)
    if not broker["name"]:
        name = (form.get("name") or "").strip().lower()
        if not name:
            raise BrokerError("Your server needs its own address. Please choose a name.")
        brokers.set_name(broker, tier_id, name)
    cols = list(values)
    if store.query("SELECT 1 FROM servers WHERE broker_id=%s AND state='deleted' AND applied_state IS NOT NULL "
                   "AND applied_state <> 'deleted'", (broker["id"],)):
        raise BrokerError("Your previous server is still being removed. Please try again in an hour.")
    with store.connect() as c, c.cursor() as cur:
        cur.execute("DELETE FROM servers WHERE broker_id=%s AND state='deleted'", (broker["id"],))
        cur.execute(f"INSERT INTO servers (broker_id, {', '.join(cols)}, region_set_at) VALUES "
                    f"(%s, {', '.join(['%s'] * len(cols))}, UTC_TIMESTAMP())", [broker["id"]] + [values[k] for k in cols])
        sid = cur.lastrowid
    brokers.signal()
    log.info("dedicated server %s requested for broker %s in %s", sid, broker["id"], values["region"])
    return sid


def change(server, form):
    """New settings from the patron's page. -> list of what changed (for the audit log and message)."""
    values = parse_settings(form, server)
    changed = [k for k, v in values.items() if server.get(k) != v]
    if not changed:
        return []
    if "region" in changed:
        if server["applied_state"] not in ("running", None) and server["applied_region"]:
            raise BrokerError("Your server is busy (being set up or moved). Please try again later.")
        if server["applied_region"] and server["region_set_at"] and store.query(
                "SELECT 1 FROM servers WHERE id=%s AND region_set_at > UTC_TIMESTAMP() - INTERVAL "
                f"{REGION_CHANGE_DAYS} DAY", (server["id"],)):
            raise BrokerError(f"The location can be changed once every {REGION_CHANGE_DAYS} days.")
        if form.get("s_move_ok") != "1" and server["applied_region"]:
            raise BrokerError("Moving to another location changes the server's IP address. Please tick the box "
                              "to confirm.")
    sets = ", ".join(f"{k}=%s" for k in changed) + (", region_set_at=UTC_TIMESTAMP()" if "region" in changed else "")
    store.execute(f"UPDATE servers SET {sets}, version=version+1 WHERE id=%s", [values[k] for k in changed] + [server["id"]])
    brokers.signal()
    log.info("dedicated server %s changed: %s", server["id"], ", ".join(changed))
    return changed


def set_topics(broker_id, username, text):
    rules = parse_topics(text)
    if not store.execute("UPDATE broker_users SET topics=%s WHERE broker_id=%s AND username=%s",
                         (json.dumps(rules) if rules else None, broker_id, username)):
        if username not in brokers.logins(broker_id):
            raise BrokerError("This login doesn't exist.")
    brokers.bump(broker_id)
    s = for_broker(broker_id)
    if s:
        _bump(s["id"])
    return rules


def login_topics(broker_id):
    return {r["username"]: json.loads(r["topics"]) if r["topics"] else None for r in
            store.query("SELECT username, topics FROM broker_users WHERE broker_id=%s ORDER BY created_at, username",
                        (broker_id,))}


def set_state(server_id, state):
    """Admin: active, stopped (the server is stopped, its IP and data kept, still billed), deleted."""
    if state not in ("active", "stopped", "deleted"):
        raise BrokerError("bad state")
    extra = (", lapsed_at=NULL" if state == "active" else "") + (
        f", keep_snapshot_until=UTC_DATE() + INTERVAL {KEEP_SNAPSHOT_DAYS} DAY" if state == "deleted" else "")
    store.execute(f"UPDATE servers SET state=%s, auto_state=0{extra}, version=version+1 WHERE id=%s",
                  (state, server_id))
    brokers.signal()
    log.info("dedicated server %s set to %s", server_id, state)


# ---------- membership ends

def entitled(row):
    """row: patrons columns (patron_status, tier_id, deleted). A server needs a paid-up membership in a
    tier of SERVER_TIERS; a declined payment counts as lapsed."""
    return bool(row.get("patron_status") == "active_patron" and not row.get("deleted")
                and has_server(row.get("tier_id")))


def lapse_dates(s):
    """-> (delete date, last day its snapshot is kept) of a lapsed server, or None."""
    if not s.get("lapsed_at"):
        return None
    delete = s["lapsed_at"] + datetime.timedelta(days=DELETE_AFTER_DAYS)
    return delete, delete + datetime.timedelta(days=KEEP_SNAPSHOT_DAYS)


def restoring(s):
    """Wanted again after a deletion, and its final snapshot is still kept: created from that snapshot."""
    return bool(s["state"] == "active" and s.get("applied_state") == "deleted" and s.get("keep_snapshot_until"))


def sync_memberships(now=None):
    """After each Patreon sync: start the clock on servers whose membership no longer includes one,
    delete them when it runs out, and undo it when the patron comes back (from the final snapshot while
    it is kept). -> changes made."""
    now = now or datetime.datetime.utcnow()
    done = []
    for r in store.query("SELECT s.id, s.state, s.lapsed_at, s.auto_state, s.keep_snapshot_until, p.patron_status, "
                         "p.tier_id, p.deleted FROM servers s JOIN brokers b ON b.id=s.broker_id "
                         "LEFT JOIN patrons p ON p.member_id=b.member_id WHERE s.state <> 'deleted' OR "
                         "(s.auto_state=1 AND s.keep_snapshot_until >= UTC_DATE())"):
        if entitled(r):
            if r["state"] == "deleted":
                store.execute("UPDATE servers SET state='active', lapsed_at=NULL, auto_state=0, version=version+1 "
                              "WHERE id=%s", (r["id"],))
                done.append((r["id"], "restored"))
            elif r["lapsed_at"]:
                store.execute("UPDATE servers SET lapsed_at=NULL WHERE id=%s", (r["id"],))
                done.append((r["id"], "kept"))
            continue
        if r["state"] == "deleted":
            continue
        if not r["lapsed_at"]:
            store.execute("UPDATE servers SET lapsed_at=%s WHERE id=%s", (now.replace(microsecond=0), r["id"]))
            done.append((r["id"], "lapsed"))
        elif now >= lapse_dates(r)[0]:
            store.execute(f"UPDATE servers SET state='deleted', auto_state=1, keep_snapshot_until=UTC_DATE() + "
                          f"INTERVAL {KEEP_SNAPSHOT_DAYS} DAY, version=version+1 WHERE id=%s", (r["id"],))
            done.append((r["id"], "deleted"))
    for sid, what in done:
        log.info("dedicated server %s: membership check -> %s", sid, what)
    if any(what in ("restored", "deleted") for _, what in done):
        brokers.signal()
    return done


def admin_applied(server_id, applied_state, ip, error):
    """While servers are set up by hand: the admin records what exists."""
    if applied_state not in ("creating", "running", "moving", "stopped", "deleting", "deleted", "error", ""):
        raise BrokerError("bad applied state")
    if ip:
        try:
            if not ipaddress.ip_address(ip).is_global:
                raise ValueError
        except ValueError:
            raise BrokerError("The IP must be a public address.") from None
    store.execute("UPDATE servers SET applied_state=%s, public_ip=COALESCE(%s, public_ip), apply_error=%s, "
                  "applied_version=CASE WHEN %s='running' THEN version ELSE applied_version END, "
                  "applied_region=CASE WHEN %s='running' THEN region ELSE applied_region END, "
                  "keep_snapshot_until=CASE WHEN %s='running' THEN NULL ELSE keep_snapshot_until END, "
                  "applied_at=UTC_TIMESTAMP() WHERE id=%s",
                  (applied_state or None, ip or None, (error or "")[:500] or None, applied_state, applied_state, applied_state,
                   server_id))


def status(s):
    """-> (text, css class) for the server's badge."""
    if s["state"] == "stopped":
        return ("Stopped", "bad") if s["applied_state"] == "stopped" else ("Stopping", "warn")
    if s["applied_state"] == "error":
        return "Not running right now. We have been told and are looking into it.", "bad"
    if restoring(s):
        return "Coming back from its snapshot, with a new IP address", "warn"
    if s["applied_state"] == "moving":
        return "Moving to its new location. Your broker keeps running meanwhile; clients reconnect once when it is done.", "warn"
    if s["applied_state"] == "running":
        if s["applied_version"] != s["version"]:
            return "Running (your latest changes apply within a few minutes)", "ok"
        return "Running", "ok"
    if s["applied_state"] == "creating":
        return "Being created: usually ready within 15 minutes", "warn"
    if automated():
        return "Requested: being set up within 15 minutes", "warn"
    return "Requested: we set it up within 1 business day and message you on Patreon", "warn"


def view(s, name=None):
    """For the API's GET /v1/broker (no secrets in it)."""
    regions = region_names()
    out = {"state": s["state"], "status": s["applied_state"] or "requested", "address": fqdn(name) if name else None,
           "region": s["region"], "location": regions.get(s["region"], s["region"]), "size": s["size"],
           "ip": s["public_ip"], "ports": {k: v for k, v in ports(s).items()}, "wss_443": True,
           "allow_from": s["allow"] or None, "snapshot_hour_utc": s["snapshot_hour"],
           "message_bytes": s["message_mb"] * 1024 * 1024, "queued_messages": s["queued_messages"],
           "retain": bool(s["retain"]), "version": s["version"], "applied_version": s["applied_version"],
           "membership_ended": None}
    dates = lapse_dates(s)
    if dates:
        out["membership_ended"] = {"since": s["lapsed_at"].strftime("%Y-%m-%d"),
                                   "deleted_on": dates[0].strftime("%Y-%m-%d"),
                                   "snapshot_kept_until": dates[1].strftime("%Y-%m-%d")}
    return out
