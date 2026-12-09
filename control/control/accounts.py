"""Website accounts (MongoDB, like the web app's signup) and broker logins (MariaDB, for go-auth)."""
import base64
import datetime
import hashlib
import os
import threading

import bcrypt
import pymongo

from . import config, store

_client = None
_client_lock = threading.Lock()


class AccountError(Exception):
    pass


def mongo():
    global _client
    with _client_lock:
        if _client is None:
            _client = pymongo.MongoClient(config.mongo_uri(), serverSelectionTimeoutMS=5000)
        return _client


def pbkdf2(password):
    """Same format as the web app's ConvertToPBKDF2: the base64 salt *string* is the PBKDF2 salt."""
    salt = base64.b64encode(os.urandom(12)).decode()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 901, 24)
    return f"PBKDF2$sha256$901${salt}${base64.b64encode(dk).decode()}"


def lookup(tenant, email):
    """-> {"site": bool, "broker_user": str|None} for this email on the tenant."""
    t = config.TENANTS[tenant]
    email = (email or "").strip().lower()
    if not email:
        return {"site": False, "broker_user": None}
    doc = mongo()[t["mongo_db"]]["users"].find_one({"email": email}, {"brokerUser": 1})
    broker_user = (doc or {}).get("brokerUser") or (email if doc else None)
    rows = store.query(f"SELECT username FROM `{t['mqtt_db']}`.users WHERE username=%s",
                       (broker_user or email,))
    return {"site": bool(doc), "broker_user": rows[0]["username"] if rows else None}


def verify(tenant, email, password):
    """Check a website login (bcrypt, as the web app stores it) -> the account's broker username."""
    t = config.TENANTS[tenant]
    email = (email or "").strip().lower()
    doc = mongo()[t["mongo_db"]]["users"].find_one({"email": email}, {"password": 1, "brokerUser": 1})
    stored = (doc or {}).get("password") or ""
    try:
        ok = bool(stored) and bcrypt.checkpw(password.encode(), stored.encode())
    except ValueError:
        ok = False
    if not ok:
        raise AccountError("bad-login")
    found = lookup(tenant, email)
    if not found["broker_user"]:
        raise AccountError("no-broker-user")
    return found["broker_user"]


def perks(tenant):
    """{lowercased username: row} of the tenant's perks table (users exempt from the topic prefix)."""
    db = config.TENANTS[tenant]["mqtt_db"]
    return {r["username"].lower(): r for r in
            store.query(f"SELECT username, source, member_id FROM `{db}`.perks")}


def create(tenant, email, password):
    """Create the website account and the broker login (username = email, changeable on the site)."""
    t = config.TENANTS[tenant]
    email = email.strip().lower()
    users = mongo()[t["mongo_db"]]["users"]
    if users.find_one({"email": email}, {"_id": 1}):
        raise AccountError("exists")
    if store.query(f"SELECT 1 FROM `{t['mqtt_db']}`.users WHERE username=%s", (email,)):
        raise AccountError("broker-exists")
    now = datetime.datetime.now(datetime.timezone.utc)
    doc = {"email": email,
           "password": bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=10, prefix=b"2a")).decode(),
           "brokerUser": email, "tokens": [], "profile": {}, "createdAt": now, "updatedAt": now, "__v": 0}
    inserted = users.insert_one(doc).inserted_id
    try:
        store.execute(f"INSERT INTO `{t['mqtt_db']}`.users (username, pw, super) VALUES (%s, %s, 0)",
                      (email, pbkdf2(password)))
    except Exception:
        users.delete_one({"_id": inserted})
        raise
    return email
