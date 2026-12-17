"""Private brokers: one mosquitto container per new paying patron.

This service only records what should exist (tables brokers and broker_users in maqiatto_control).
It has no access to Docker: the host applies the records every minute (maqctl brokers-apply ->
scripts/brokers.py), so a compromise of this internet-facing service can't run containers.
"""
import base64
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import time

from . import config, store

log = logging.getLogger("brokers")
LOGIN_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,64}$")
MAX_LOGINS = 20
MAX_PACKET_MB = 1  # also in scripts/brokers.py


class BrokerError(Exception):
    pass


# Own names (tiers in NAME_TIERS): <name>.maqiatto.com
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
RESERVED = set("""www br5 mail email smtp imap pop pop3 mx ns ftp sftp webmail autodiscover autoconfig cpanel
    api app apps admin administrator root host server broker brokers mqtt mqtts ws wss tls ssl status dashboard
    panel portal login logout signup register account accounts auth oauth sso support help docs doc blog news
    shop store pay billing dev test staging stage beta demo free paid dedicated private public internal
    patreon control maqiatto cdn static assets media files download downloads vpn git monitor metrics grafana
    secure security abuse postmaster hostmaster webmaster noc localhost example invalid m mobile web""".split())
NAME_CHANGE_DAYS = 7
NAME_HOLD_DAYS = 30


def mosquitto_hash(password):
    """mosquitto 2.x password_file format: $7$ = PBKDF2-HMAC-SHA512, 101 iterations, 12-byte salt."""
    salt = os.urandom(12)
    dk = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, 101, 64)
    return f"$7$101${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def check_password(password):
    if not 8 <= len(password) <= 128:
        raise BrokerError("The password must be 8 to 128 characters long.")


def check_login(username):
    if not LOGIN_RE.match(username):
        raise BrokerError("A login name is 1 to 64 characters: letters, digits and . _ @ + -")


def has_names(tier_id):
    return bool(tier_id) and str(tier_id) in config.name_tiers()


def fqdn(name):
    return f"{name}.{config.NAME_DOMAIN}"


def check_name(name, broker_id=None):
    """Raise BrokerError unless name is a free, valid own name (for broker_id, if it has one)."""
    if not 3 <= len(name) <= 30 or not NAME_RE.match(name):
        raise BrokerError("A name is 3 to 30 characters: lowercase letters, digits and single hyphens "
                          "(not at the start or end).")
    if name in RESERVED or name.startswith("xn--") or re.fullmatch(r"(br|ns|mx|mail|smtp)\d*", name):
        raise BrokerError("This name is reserved. Please choose another one.")
    taken = store.query("SELECT id FROM brokers WHERE name=%s", (name,))
    if taken and taken[0]["id"] != broker_id:
        raise BrokerError("This name is already taken. Please choose another one.")
    held = store.query("SELECT broker_id FROM name_holds WHERE name=%s AND until > UTC_TIMESTAMP()", (name,))
    if held and held[0]["broker_id"] != broker_id:
        raise BrokerError("This name was in use recently. Please choose another one.")
    # A name with its own DNS record elsewhere (not the wildcard) is in use for something else.
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(fqdn(name), None, socket.AF_INET)}
    except socket.gaierror:
        addrs = set()
    if addrs and addrs != {config.PRIVATE_PUBLIC_IP}:
        raise BrokerError("This name is already in use. Please choose another one.")


def hold_name(name, broker_id):
    store.execute("INSERT INTO name_holds (name, broker_id, until) VALUES (%s, %s, UTC_TIMESTAMP() + INTERVAL "
                  f"{NAME_HOLD_DAYS} DAY) ON DUPLICATE KEY UPDATE broker_id=VALUES(broker_id), until=VALUES(until)",
                  (name, broker_id))


def set_name(broker, tier_id, name):
    if not has_names(tier_id):
        raise BrokerError("Your own name is part of a higher tier.")
    name = name.strip().lower()
    if name == broker["name"]:
        return
    if broker["name"] and store.query("SELECT 1 FROM brokers WHERE id=%s AND name_set_at > UTC_TIMESTAMP() - "
                                      f"INTERVAL {NAME_CHANGE_DAYS} DAY", (broker["id"],)):
        raise BrokerError(f"The name can be changed once every {NAME_CHANGE_DAYS} days.")
    check_name(name, broker["id"])
    if broker["name"]:
        hold_name(broker["name"], broker["id"])
    store.execute("UPDATE brokers SET name=%s, name_set_at=UTC_TIMESTAMP(), version=version+1 WHERE id=%s",
                  (name, broker["id"]))
    signal()
    log.info("private broker %s named %s", broker["id"], name)


def plan_for(tier_id):
    """(max connections per port, memory MB) for a tier that gets a private broker, else None."""
    return config.private_plans().get(str(tier_id)) if tier_id else None


def for_member(member_id):
    rows = store.query("SELECT * FROM brokers WHERE member_id=%s", (member_id,))
    return rows[0] if rows else None


def logins(broker_id):
    return [r["username"] for r in
            store.query("SELECT username FROM broker_users WHERE broker_id=%s ORDER BY created_at, username",
                        (broker_id,))]


def signal():
    """Tell the host to apply now (a systemd path unit watches this file). Without it, cron applies
    within a minute."""
    try:
        with open(config.SIGNAL_FILE, "w") as f:
            f.write(str(time.time()))
    except OSError as err:
        log.warning("could not signal the host: %s", err)


def bump(broker_id):
    store.execute("UPDATE brokers SET version=version+1 WHERE id=%s", (broker_id,))
    signal()


def tier_of(broker_id):
    rows = store.query("SELECT p.tier_id FROM brokers b JOIN patrons p USING (member_id) WHERE b.id=%s", (broker_id,))
    return rows[0]["tier_id"] if rows else None


def limit(broker_id, key, default):
    """A per-tier limit from PLAN_LIMITS; 0 = none."""
    value = config.plan_limits(tier_of(broker_id)).get(key)
    return default if value is None else int(value)


def max_logins(broker_id):
    return limit(broker_id, "logins", MAX_LOGINS)


def audit(broker_id, source, action, target=None, result="ok", ip=None):
    """Record a change to a broker (page, api:<token id> or admin). Never record secret values."""
    try:
        store.execute("INSERT INTO audit_log (broker_id, source, ip, action, target, result) "
                      "VALUES (%s, %s, %s, %s, %s, %s)",
                      (broker_id, source[:32], ip, action[:40], (target or "")[:255] or None, str(result)[:255]))
    except Exception:
        log.exception("audit log write failed")


def recent_changes(broker_id, n=100):
    return store.query("SELECT at, source, ip, action, target, result FROM audit_log WHERE broker_id=%s "
                       "ORDER BY id DESC LIMIT %s", (broker_id, int(n)))


def create(member_id, tier_id, username, password, name=None, shared=True):
    """shared=False: the broker runs only on the patron's dedicated server (see store.py, brokers.shared)."""
    plan = plan_for(tier_id)
    if not plan:
        raise BrokerError("Your tier doesn't include a private broker.")
    check_login(username)
    check_password(password)
    if for_member(member_id):
        raise BrokerError("You already have a broker.")
    name = (name or "").strip().lower() or None
    if name:
        if not has_names(tier_id):
            raise BrokerError("Your own name is part of a higher tier.")
        check_name(name)
    with store.connect() as c, c.cursor() as cur:
        cur.execute("INSERT INTO brokers (member_id, max_conn, mem_mb, shared) VALUES (%s, %s, %s, %s)",
                    (member_id, plan[0], plan[1], 1 if shared else 0))
        broker_id = cur.lastrowid
        if broker_id > config.MAX_BROKERS:
            cur.execute("DELETE FROM brokers WHERE id=%s", (broker_id,))
            log.error("no free broker slot (id %s > %s)", broker_id, config.MAX_BROKERS)
            raise BrokerError("No broker can be created right now. Please contact us on Patreon.")
        try:
            cur.execute("INSERT INTO broker_users (broker_id, username, pw_hash) VALUES (%s, %s, %s)",
                        (broker_id, username, mosquitto_hash(password)))
            if name:
                cur.execute("UPDATE brokers SET name=%s, name_set_at=UTC_TIMESTAMP() WHERE id=%s", (name, broker_id))
        except Exception:
            cur.execute("DELETE FROM brokers WHERE id=%s", (broker_id,))
            raise
    log.info("private broker %s created for member %s", broker_id, member_id)
    signal()
    return broker_id


def add_login(broker_id, username, password):
    check_login(username)
    check_password(password)
    if username in logins(broker_id):
        raise BrokerError("This login already exists. Use 'Change password' instead.")
    most = max_logins(broker_id)
    if most and len(logins(broker_id)) >= most:
        raise BrokerError(f"A broker can have at most {most} logins.")
    store.execute("INSERT INTO broker_users (broker_id, username, pw_hash) VALUES (%s, %s, %s)",
                  (broker_id, username, mosquitto_hash(password)))
    bump(broker_id)


def set_password(broker_id, username, password):
    check_password(password)
    if not store.execute("UPDATE broker_users SET pw_hash=%s WHERE broker_id=%s AND username=%s",
                         (mosquitto_hash(password), broker_id, username)):
        raise BrokerError("This login doesn't exist.")
    bump(broker_id)


def remove_login(broker_id, username):
    names = logins(broker_id)
    if username not in names:
        raise BrokerError("This login doesn't exist.")
    if len(names) == 1:
        raise BrokerError("A broker needs at least one login. Change its password instead.")
    store.execute("DELETE FROM broker_users WHERE broker_id=%s AND username=%s", (broker_id, username))
    bump(broker_id)


# --- Bridges: the broker connects out to another broker and copies chosen topics in or out. ---------
# Every check here is repeated where it matters on the host: scripts/brokers.py re-validates what it
# writes into mosquitto.conf, and an iptables rule stops the brokers (uid 1883) from opening
# connections to private, loopback and link-local addresses whatever DNS says later.
MAX_BRIDGES = 3
MAX_BRIDGE_TOPICS = 10
MAX_BRIDGE_CHANGES_PER_DAY = 30   # every change restarts the broker
HOST_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9._:@-]{1,64}$")
SECRET_RE = re.compile(r"^[\x21-\x7e]{1,512}$")          # printable ASCII, no spaces (mosquitto.conf)
TOPIC_TEXT_RE = re.compile(r"^[^\s\"\x00-\x1f\x7f]{1,200}$")   # no whitespace, quotes or control characters
BLOCKED_PORTS = {0, 22, 23, 25, 53, 110, 111, 135, 139, 143, 445, 465, 587, 993, 995, 2049, 2375, 2376,
                 3306, 5432, 6379, 9200, 11211, 27017}
PEM_CERT_RE = re.compile(r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----")
PEM_KEY_RE = re.compile(r"^-----BEGIN (RSA |EC )?PRIVATE KEY-----[A-Za-z0-9+/=\s]+-----END (RSA |EC )?PRIVATE KEY-----$")
_bridge_changes = {}


def bridges(broker_id):
    out = store.query("SELECT * FROM broker_bridges WHERE broker_id=%s ORDER BY id", (broker_id,))
    for b in out:
        b["topics"] = json.loads(b["topics"] or "[]")
    return out


def check_filter(topic, what):
    if not TOPIC_TEXT_RE.match(topic):
        raise BrokerError(f"{what} '{topic[:40]}': 1 to 200 characters, without spaces or quotes.")
    if topic.startswith("$"):
        raise BrokerError(f"{what} '{topic[:40]}': topics starting with $ can't be bridged.")
    levels = topic.split("/")
    for i, level in enumerate(levels):
        if ("#" in level and (level != "#" or i != len(levels) - 1)) or ("+" in level and level != "+"):
            raise BrokerError(f"{what} '{topic[:40]}': # only as the whole last level, + only as a whole level.")


def check_prefix(prefix, what):
    if prefix and (not TOPIC_TEXT_RE.match(prefix) or "#" in prefix or "+" in prefix or prefix.startswith("$")
                   or len(prefix) > 100):
        raise BrokerError(f"{what} '{prefix[:40]}': up to 100 characters, no wildcards, spaces, quotes or leading $.")


def filters_overlap(a, b):
    """True if some topic matches both MQTT filters."""
    x, y = a.split("/"), b.split("/")
    for i in range(max(len(x), len(y))):
        p, q = (x[i] if i < len(x) else None), (y[i] if i < len(y) else None)
        if p == "#" or q == "#":
            return True
        if p is None or q is None:
            return False
        if p != q and p != "+" and q != "+":
            return False
    return True


def check_bridge_host(host, port):
    if not HOST_RE.match(host) or host.replace(".", "").isdigit() and host.count(".") != 3:
        raise BrokerError("The host is a name like broker.example.com or an IPv4 address.")
    if not 1 <= port <= 65535 or port in BLOCKED_PORTS:
        raise BrokerError("This port can't be used for a bridge.")
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)}
    except socket.gaierror:
        raise BrokerError(f"{host} can't be found (DNS).") from None
    if not addrs or any(not ipaddress.ip_address(a).is_global for a in addrs):
        raise BrokerError("Bridges can only reach public internet addresses.")


def parse_bridge_topics(form):
    rules = []
    for i in range(MAX_BRIDGE_TOPICS):
        topic = (form.get(f"topic_{i}") or "").strip()
        if not topic:
            continue
        direction = form.get(f"dir_{i}") or "out"
        if direction not in ("out", "in"):
            raise BrokerError("Direction is out (to the other broker) or in (from it).")
        qos = int(form.get(f"qos_{i}") or 0) if (form.get(f"qos_{i}") or "0").isdigit() else -1
        if qos not in (0, 1, 2):
            raise BrokerError("QoS is 0, 1 or 2.")
        local, remote = (form.get(f"local_{i}") or "").strip(), (form.get(f"remote_{i}") or "").strip()
        check_filter(topic, "Topic")
        check_prefix(local, "Prefix here")
        check_prefix(remote, "Prefix there")
        rules.append({"dir": direction, "topic": topic, "qos": qos, "local": local, "remote": remote})
    if not rules:
        raise BrokerError("Add at least one topic to bridge.")
    return rules


def check_loops(rules_by_bridge):
    """A message sent out must never come back in: on one remote broker, no 'in' filter may overlap an
    'out' filter (seen from the remote side, after prefixes). Bridges to the same host:port count as one."""
    outs = [(k, r["remote"] + r["topic"]) for k, rules in rules_by_bridge for r in rules if r["dir"] == "out"]
    ins = [(k, r["remote"] + r["topic"]) for k, rules in rules_by_bridge for r in rules if r["dir"] == "in"]
    for _, o in outs:
        for _, i in ins:
            if filters_overlap(o, i):
                raise BrokerError(f"'{i}' (in) overlaps '{o}' (out) on the other broker: messages would go round "
                                  f"in a loop. Use different topics for each direction.")


def check_pem(form):
    ca, cert, key = ((form.get(k) or "").strip().replace("\r\n", "\n") for k in ("b_ca", "b_cert", "b_key"))
    if ca and (len(ca) > 16000 or not PEM_CERT_RE.search(ca) or PEM_CERT_RE.sub("", ca).strip()):
        raise BrokerError("The CA certificate must be one or more PEM certificates (-----BEGIN CERTIFICATE-----).")
    if bool(cert) != bool(key):
        raise BrokerError("A client certificate needs its private key, and the other way round.")
    if cert and (len(cert) > 16000 or not PEM_CERT_RE.search(cert) or PEM_CERT_RE.sub("", cert).strip()):
        raise BrokerError("The client certificate must be a PEM certificate (-----BEGIN CERTIFICATE-----).")
    if key and (len(key) > 8000 or not PEM_KEY_RE.match(key)):
        raise BrokerError("The private key must be an unencrypted PEM key (-----BEGIN PRIVATE KEY-----).")
    return ca or None, cert or None, key or None


def _count_change(broker_id):
    now = time.time()
    recent = [t for t in _bridge_changes.get(broker_id, []) if now - t < 86400]
    most = limit(broker_id, "restarts_per_day", MAX_BRIDGE_CHANGES_PER_DAY)
    if most and len(recent) >= most:
        raise BrokerError("Too many bridge changes today. Please try again tomorrow.")
    _bridge_changes[broker_id] = recent + [now]


def save_bridge(broker, form):
    """Add (no bridge_id) or change a bridge from the patron's form. -> the bridge id."""
    bid = int(form["bridge_id"]) if (form.get("bridge_id") or "").isdigit() else None
    existing = {b["id"]: b for b in bridges(broker["id"])}
    old = existing.get(bid) if bid else None
    if bid and not old:
        raise BrokerError("This bridge doesn't exist.")
    if not bid and len(existing) >= MAX_BRIDGES:
        raise BrokerError(f"A broker can have at most {MAX_BRIDGES} bridges.")
    if form.get("b_agree") != "1":
        raise BrokerError("Please confirm that you own the other broker or have permission to connect to it.")
    label = (form.get("b_label") or "").strip()[:40]
    host = (form.get("b_host") or "").strip().lower().rstrip(".")
    port = int(form.get("b_port")) if (form.get("b_port") or "").isdigit() else 0
    tls = form.get("b_tls") == "1"
    user = (form.get("b_user") or "").strip()
    password = form.get("b_pass") or ""
    client_id = (form.get("b_clientid") or "").strip()
    check_bridge_host(host, port)
    if user and not SECRET_RE.match(user):
        raise BrokerError("The remote login is up to 512 characters, without spaces.")
    if password and not SECRET_RE.match(password):
        raise BrokerError("The remote password is up to 512 characters, without spaces.")
    if not user:
        password = ""
    elif not password and old and old["remote_user"]:
        password = old["remote_password"] or ""     # left empty: keep the saved one
    if client_id and not CLIENT_ID_RE.match(client_id):
        raise BrokerError("The client id is 1 to 64 characters: letters, digits and . _ : @ -")
    rules = parse_bridge_topics(form)
    others = [(b["id"], b["topics"]) for b in existing.values()
              if b["id"] != bid and (b["host"], b["port"]) == (host, port)]
    check_loops(others + [("new", rules)])
    ca, cert, key = check_pem(form)
    if old and not form.get("b_clear_cert"):
        ca = ca or old["ca_pem"]
        if not cert:
            cert, key = old["cert_pem"], old["key_pem"]
    if (ca or cert) and not tls:
        raise BrokerError("Certificates need TLS: tick 'Use TLS'.")
    _count_change(broker["id"])
    values = (label, host, port, int(tls), user or None, password or None, client_id or None, ca, cert, key,
              json.dumps(rules))
    if old:
        store.execute("UPDATE broker_bridges SET label=%s, host=%s, port=%s, tls=%s, remote_user=%s, "
                      "remote_password=%s, client_id=%s, ca_pem=%s, cert_pem=%s, key_pem=%s, topics=%s, "
                      "state=NULL, detail=NULL WHERE id=%s AND broker_id=%s", values + (bid, broker["id"]))
    else:
        with store.connect() as c, c.cursor() as cur:
            cur.execute("INSERT INTO broker_bridges (label, host, port, tls, remote_user, remote_password, "
                        "client_id, ca_pem, cert_pem, key_pem, topics, broker_id) VALUES "
                        "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", values + (broker["id"],))
            bid = cur.lastrowid
    bump(broker["id"])
    log.info("private broker %s bridge %s saved (%s:%s)", broker["id"], bid, host, port)
    return bid


def remove_bridge(broker_id, bridge_id):
    _count_change(broker_id)
    if not store.execute("DELETE FROM broker_bridges WHERE id=%s AND broker_id=%s", (bridge_id, broker_id)):
        raise BrokerError("This bridge doesn't exist.")
    bump(broker_id)
    log.info("private broker %s bridge %s removed", broker_id, bridge_id)


def bridge_status(b, broker):
    """-> (text, css class) for a bridge row."""
    if broker["state"] != "active":
        return "Off while your broker is stopped", "warn"
    if b["state"] == "connected":
        return "Connected", "ok"
    if b["state"] == "disconnected":
        return "Not connected: " + (b["detail"] or "the other broker can't be reached (wrong host or port, or it "
                                    "refused the connection). Retrying."), "bad"
    if broker["applied_version"] != broker["version"]:
        return "Starting: your broker restarts with this bridge in a few seconds", "warn"
    return "Waiting for the first status (within a minute)", "warn"


def set_state(broker_id, state):
    """Admin: active (start), stopped (stop, keep data), deleted (remove container and data)."""
    if state not in ("active", "stopped", "deleted"):
        raise BrokerError("bad state")
    if state == "deleted" and store.query("SELECT 1 FROM brokers WHERE id=%s AND state='active'", (broker_id,)):
        raise BrokerError("Stop the broker before deleting it.")
    if state == "deleted":
        for r in store.query("SELECT name FROM brokers WHERE id=%s AND name IS NOT NULL", (broker_id,)):
            hold_name(r["name"], broker_id)
    store.execute("UPDATE brokers SET state=%s, version=version+1 WHERE id=%s", (state, broker_id))
    signal()
    log.info("private broker %s set to %s", broker_id, state)


def sync_plans():
    """Follow tier changes: limits, and the own name, which only the tiers in NAME_TIERS include
    (it is held 30 days for the broker, so an upgrade can take it back).
    A patron whose tier no longer includes a broker keeps it, name included, until the admin stops
    it (no automatic disabling yet)."""
    changed = False
    for b in store.query("SELECT b.id, b.max_conn, b.mem_mb, b.name, b.shared, p.tier_id FROM brokers b "
                         "JOIN patrons p USING (member_id) WHERE b.state IN ('active','stopped')"):
        plan = plan_for(b["tier_id"])
        if not plan:
            continue
        if not b["shared"] and str(b["tier_id"]) not in config.server_tiers():
            # A lower tier without a server: the broker runs on the shared host again, at the same
            # logins (the server itself is deleted later, see servers.sync_memberships).
            store.execute("UPDATE brokers SET shared=1, version=version+1 WHERE id=%s", (b["id"],))
            log.info("private broker %s moves to the shared host (tier %s)", b["id"], b["tier_id"])
            changed = True
        if (b["max_conn"], b["mem_mb"]) != plan:
            store.execute("UPDATE brokers SET max_conn=%s, mem_mb=%s, version=version+1 WHERE id=%s",
                          (plan[0], plan[1], b["id"]))
            log.info("private broker %s limits changed to %s", b["id"], plan)
            changed = True
        if b["name"] and not has_names(b["tier_id"]):
            hold_name(b["name"], b["id"])
            store.execute("UPDATE brokers SET name=NULL, version=version+1 WHERE id=%s", (b["id"],))
            log.info("private broker %s lost its name %s (tier %s)", b["id"], b["name"], b["tier_id"])
            changed = True
    if changed:
        signal()


def status(b):
    """-> (text, css class) for a broker row."""
    if b["state"] == "active" and not b.get("shared", 1):
        return "On the dedicated server only", "ok"
    if b["state"] == "stopped":
        return ("Stopped", "bad") if b["applied_state"] == "stopped" else ("Stopping", "warn")
    if b["applied_state"] == "error":
        return "Not running right now. If this lasts more than a few minutes, please message us on Patreon.", "bad"
    if b["applied_state"] == "running" and b["applied_version"] == b["version"]:
        return "Running", "ok"
    if b["applied_state"] == "running":
        return "Running (your latest changes apply within a minute)", "ok"
    return "Starting: ready within a minute, then refresh this page", "warn"
