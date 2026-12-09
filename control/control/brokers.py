"""Private brokers: one mosquitto container per new paying patron.

This service only records what should exist (tables brokers and broker_users in maqiatto_control).
It has no access to Docker: the host applies the records every minute (maqctl brokers-apply ->
scripts/brokers.py), so a compromise of this internet-facing service can't run containers.
"""
import base64
import hashlib
import logging
import os
import re
import socket

from . import config, store

log = logging.getLogger("brokers")
LOGIN_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,64}$")
MAX_LOGINS = 20
MAX_PACKET_MB = 1  # also in scripts/brokers.py


class BrokerError(Exception):
    pass


# Own names (Supporters with Identity): <name>.maqiatto.com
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


def has_identity(tier_id):
    return bool(tier_id) and str(tier_id) in config.identity_tiers()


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
    if not has_identity(tier_id):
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


def bump(broker_id):
    store.execute("UPDATE brokers SET version=version+1 WHERE id=%s", (broker_id,))


def create(member_id, tier_id, username, password, name=None):
    plan = plan_for(tier_id)
    if not plan:
        raise BrokerError("Your tier doesn't include a private broker.")
    check_login(username)
    check_password(password)
    if for_member(member_id):
        raise BrokerError("You already have a broker.")
    name = (name or "").strip().lower() or None
    if name:
        if not has_identity(tier_id):
            raise BrokerError("Your own name is part of a higher tier.")
        check_name(name)
    with store.connect() as c, c.cursor() as cur:
        cur.execute("INSERT INTO brokers (member_id, max_conn, mem_mb) VALUES (%s, %s, %s)",
                    (member_id, plan[0], plan[1]))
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
    return broker_id


def add_login(broker_id, username, password):
    check_login(username)
    check_password(password)
    if username in logins(broker_id):
        raise BrokerError("This login already exists. Use 'Change password' instead.")
    if len(logins(broker_id)) >= MAX_LOGINS:
        raise BrokerError(f"A broker can have at most {MAX_LOGINS} logins.")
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
    log.info("private broker %s set to %s", broker_id, state)


def sync_plans():
    """Follow tier changes (e.g. Identity -> Privileges): limits, and the own name, which only the
    Identity tiers include (it is held 30 days for the broker, so an upgrade can take it back).
    A patron whose tier no longer includes a broker keeps it, name included, until the admin stops
    it (no automatic disabling yet)."""
    for b in store.query("SELECT b.id, b.max_conn, b.mem_mb, b.name, p.tier_id FROM brokers b "
                         "JOIN patrons p USING (member_id) WHERE b.state IN ('active','stopped')"):
        plan = plan_for(b["tier_id"])
        if not plan:
            continue
        if (b["max_conn"], b["mem_mb"]) != plan:
            store.execute("UPDATE brokers SET max_conn=%s, mem_mb=%s, version=version+1 WHERE id=%s",
                          (plan[0], plan[1], b["id"]))
            log.info("private broker %s limits changed to %s", b["id"], plan)
        if b["name"] and not has_identity(b["tier_id"]):
            hold_name(b["name"], b["id"])
            store.execute("UPDATE brokers SET name=NULL, version=version+1 WHERE id=%s", (b["id"],))
            log.info("private broker %s lost its name %s (tier %s)", b["id"], b["name"], b["tier_id"])


def status(b):
    """-> (text, css class) for a broker row."""
    if b["state"] == "stopped":
        return ("Stopped", "bad") if b["applied_state"] == "stopped" else ("Stopping", "warn")
    if b["applied_state"] == "error":
        return "Not running right now. If this lasts more than a few minutes, please message us on Patreon.", "bad"
    if b["applied_state"] == "running" and b["applied_version"] == b["version"]:
        return "Running", "ok"
    if b["applied_state"] == "running":
        return "Running (your latest changes apply within a minute)", "ok"
    return "Starting: ready within a minute, then refresh this page", "warn"
