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

from . import config, store

log = logging.getLogger("brokers")
LOGIN_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,64}$")
MAX_LOGINS = 20
MAX_PACKET_MB = 1  # also in scripts/brokers.py


class BrokerError(Exception):
    pass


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


def create(member_id, tier_id, username, password):
    plan = plan_for(tier_id)
    if not plan:
        raise BrokerError("Your tier doesn't include a private broker.")
    check_login(username)
    check_password(password)
    if for_member(member_id):
        raise BrokerError("You already have a broker.")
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
    store.execute("UPDATE brokers SET state=%s, version=version+1 WHERE id=%s", (state, broker_id))
    log.info("private broker %s set to %s", broker_id, state)


def sync_plans():
    """Follow tier changes (e.g. Independence -> Privileges) in the limits. A patron whose tier no
    longer includes a broker keeps it until the admin stops it (no automatic disabling yet)."""
    for b in store.query("SELECT b.id, b.max_conn, b.mem_mb, p.tier_id FROM brokers b "
                         "JOIN patrons p USING (member_id) WHERE b.state='active'"):
        plan = plan_for(b["tier_id"])
        if plan and (b["max_conn"], b["mem_mb"]) != plan:
            store.execute("UPDATE brokers SET max_conn=%s, mem_mb=%s, version=version+1 WHERE id=%s",
                          (plan[0], plan[1], b["id"]))
            log.info("private broker %s limits changed to %s", b["id"], plan)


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
