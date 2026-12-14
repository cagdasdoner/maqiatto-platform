"""Patreon -> database sync and customer-page creation."""
import datetime
import json
import logging
import queue
import secrets
import threading
import time

from . import accounts, brokers, config, mailer, patreon, servers, store

log = logging.getLogger("sync")
jobs = queue.Queue()
_perk_lock = threading.Lock()

# The "no topic prefix" perk applies on the public broker (its broker runs with ACL_MODE=prefix).
PERK_TENANT = "free"
# Patrons keep it while Patreon retries a declined payment; it goes when the membership ends.
PERK_STATUSES = ("active_patron", "declined_patron")


def _dt(value):
    if not value:
        return None
    d = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return d.astimezone(datetime.timezone.utc).replace(tzinfo=None) if d.tzinfo else d


def tiers():
    return {r["id"]: r for r in store.query("SELECT id, title, amount_cents FROM tiers")}


def save_tiers(tier_objs):
    for t in tier_objs:
        a = t["attributes"]
        store.execute("INSERT INTO tiers (id, title, amount_cents) VALUES (%s, %s, %s) "
                      "ON DUPLICATE KEY UPDATE title=VALUES(title), amount_cents=VALUES(amount_cents)",
                      (t["id"], a.get("title") or "", int(a.get("amount_cents") or 0)))


def pending_change(m, included):
    """(next_tier_id, ending) booked after the latest charge. will_pay_amount_cents can't be used:
    it is in the patron's own currency."""
    ids = [x["id"] for x in (((m.get("relationships") or {}).get("pledge_history") or {}).get("data") or [])]
    events = sorted((e for e in (included.get(("pledge-event", i)) for i in ids) if e and e.get("date")),
                    key=lambda e: e["date"])
    last_charge = max((e["date"] for e in events if e.get("type") == "subscription"), default="")
    next_tier, ending = None, 0
    for e in events:
        if e["date"] < last_charge:
            continue
        if e.get("type") == "pledge_downgrade":
            next_tier, ending = (str(e["tier_id"]) if e.get("tier_id") else None), 0
        elif e.get("type") == "pledge_delete":
            next_tier, ending = None, 1
        elif e.get("type") in ("pledge_upgrade", "pledge_start"):
            next_tier, ending = None, 0
    return next_tier, ending


def save_member(m, included=None, deleted=False):
    a = m.get("attributes", {}) or {}
    rel = m.get("relationships", {}) or {}
    known = tiers()
    tier_ids = [t["id"] for t in ((rel.get("currently_entitled_tiers") or {}).get("data") or [])]
    # Highest-priced entitled tier wins (a member can be entitled to Free plus a paid tier).
    tier_ids.sort(key=lambda i: (known.get(i) or {}).get("amount_cents", -1), reverse=True)
    user = (rel.get("user") or {}).get("data") or {}
    row = {
        "member_id": m["id"], "user_id": user.get("id"),
        "email": (a.get("email") or "").strip().lower() or None,
        "full_name": a.get("full_name"), "patron_status": a.get("patron_status"),
        "tier_id": tier_ids[0] if tier_ids else None,
        "entitled_cents": a.get("currently_entitled_amount_cents"),
        "will_pay_cents": a.get("will_pay_amount_cents"),
        "last_charge_status": a.get("last_charge_status"),
        "last_charge_date": _dt(a.get("last_charge_date")),
        "next_charge_date": _dt(a.get("next_charge_date")),
        "pledge_start": _dt(a.get("pledge_relationship_start")),
        "is_gifted": int(bool(a.get("is_gifted"))), "is_free_trial": int(bool(a.get("is_free_trial"))),
        "deleted": int(deleted),
    }
    row["next_tier_id"], row["ending"] = pending_change(m, included or {})
    cols = ", ".join(row)
    store.execute(f"INSERT INTO patrons ({cols}) VALUES ({', '.join(['%s'] * len(row))}) "
                  f"ON DUPLICATE KEY UPDATE " + ", ".join(f"{k}=VALUES({k})" for k in row if k != "member_id"),
                  tuple(row.values()))
    ensure_page(row)
    return row


def tenant_for(tier_id):
    return config.tier_tenants().get(str(tier_id)) if tier_id else None


def ensure_page(row):
    """Every active patron of a paid tier gets one private page."""
    tenant = tenant_for(row.get("tier_id"))
    if row.get("patron_status") != "active_patron" or not tenant:
        return None
    if store.query("SELECT 1 FROM pages WHERE member_id=%s", (row["member_id"],)):
        return None
    token = secrets.token_urlsafe(32)
    store.execute("INSERT IGNORE INTO pages (token, member_id, tenant) VALUES (%s, %s, %s)",
                  (token, row["member_id"], tenant))
    log.info("created customer page for member %s (%s)", row["member_id"], tenant)
    return token


def perk_account(r):
    """The patron's account on the public broker: the one linked on their page, else the one
    under the email they created their account with, else their Patreon email."""
    for email in (r.get("perk_email"), r.get("account_email"), r.get("email")):
        if email:
            user = accounts.lookup(PERK_TENANT, email)["broker_user"]
            if user:
                return email, user
    return None, None


def perk_eligible(r):
    tier = tiers().get(r.get("tier_id")) or {}
    return (not r.get("deleted") and r.get("patron_status") in PERK_STATUSES
            and (tier.get("amount_cents") or 0) > 0)


def sync_perks():
    """Make the perks rows with source='patreon' match the paying patrons. Rows added by hand
    (source='manual', maqctl perk) are never touched. Any lookup error aborts before changes."""
    with _perk_lock:
        want = {}
        for r in store.query("SELECT p.*, pg.perk_email, pg.account_email FROM patrons p "
                             "LEFT JOIN pages pg USING (member_id) WHERE p.deleted=0 AND p.patron_status IN %s",
                             (PERK_STATUSES,)):
            if perk_eligible(r):
                _, user = perk_account(r)
                if user:
                    want[user.lower()] = (user, r["member_id"])
        db = config.TENANTS[PERK_TENANT]["mqtt_db"]
        have = accounts.perks(PERK_TENANT)
        for key, (user, member_id) in want.items():
            row = have.get(key)
            if row is None:
                # A concurrent manual row wins; data errors still raise.
                store.execute(f"INSERT INTO `{db}`.perks (username, source, member_id) "
                              f"VALUES (%s, 'patreon', %s) ON DUPLICATE KEY UPDATE username=username",
                              (user, member_id))
                log.info("no-prefix perk granted for member %s", member_id)
            elif row["source"] == "patreon" and row["member_id"] != member_id:
                store.execute(f"UPDATE `{db}`.perks SET member_id=%s WHERE username=%s AND source='patreon'",
                              (member_id, row["username"]))
        for key, row in have.items():
            if row["source"] == "patreon" and key not in want:
                store.execute(f"DELETE FROM `{db}`.perks WHERE username=%s AND source='patreon'",
                              (row["username"],))
                log.info("no-prefix perk removed for member %s", row["member_id"])


def consider_mail(row):
    try:
        mailer.consider(row)
    except Exception:
        log.exception("mail check for member %s failed", row.get("member_id"))


def new_page_token(member_id):
    token = secrets.token_urlsafe(32)
    store.execute("UPDATE pages SET token=%s WHERE member_id=%s", (token, member_id))
    return token


def full_sync():
    patreon.maybe_refresh()
    camp, tier_objs = patreon.campaign()
    store.set_setting("campaign_id", camp["id"])
    save_tiers(tier_objs)
    n = 0
    for m, included in patreon.members(camp["id"]):
        consider_mail(save_member(m, included))
        n += 1
    sync_perks()
    brokers.sync_plans()
    servers.sync_memberships()
    # The audit log keeps 90 days, except bridge changes, which are kept for good: they record where a
    # broker connected to, in case of an abuse report.
    store.execute("DELETE FROM audit_log WHERE at < UTC_TIMESTAMP() - INTERVAL 90 DAY AND action NOT LIKE 'bridge.%%'")
    store.set_setting("last_sync", datetime.datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"))
    store.set_setting("last_sync_members", n)
    log.info("full sync: %d members", n)
    return n


def handle_event(event_id, event, member_id, payload):
    """Re-read the member from the API (authoritative); fall back to the webhook body if it is gone."""
    try:
        try:
            consider_mail(save_member(*patreon.member(member_id)))
        except patreon.PatreonError as e:
            if e.status != 404:
                raise
            save_member(payload.get("data") or {"id": member_id}, {}, deleted=True)
        sync_perks()
        brokers.sync_plans()
        servers.sync_memberships()
        store.execute("UPDATE events SET processed=1 WHERE id=%s", (event_id,))
    except Exception:
        log.exception("webhook event %s (%s) for member %s failed; next full sync will catch up",
                      event_id, event, member_id)


def worker():
    while True:
        job = jobs.get()
        if job == "sync":
            try:
                full_sync()
            except Exception:
                log.exception("full sync failed")
        else:
            handle_event(*job)


def scheduler():
    while True:
        jobs.put("sync")
        time.sleep(config.SYNC_HOURS * 3600)


def start_background():
    threading.Thread(target=worker, name="worker", daemon=True).start()
    threading.Thread(target=scheduler, name="scheduler", daemon=True).start()


def record_event(event, member_id, signature_ok, body):
    with store.connect() as c, c.cursor() as cur:
        cur.execute("INSERT INTO events (event, member_id, signature_ok, body) VALUES (%s, %s, %s, %s)",
                    (event, member_id, int(signature_ok), body[:1_000_000]))
        return cur.lastrowid


def parse_webhook(body):
    payload = json.loads(body)
    return payload, ((payload.get("data") or {}).get("id"))
