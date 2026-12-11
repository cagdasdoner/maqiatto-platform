"""Mail to members through Amazon SES (SMTP with STARTTLS).

Three mails, each sent at most once per member (table mail_log):
  welcome_paid     active patrons of a tier above $3.30: how to reach their page and set up their broker
  thanks_benefits  active patrons of the $3.30 tier: thank you, and what the higher tiers add
  invite_free      followers of the free tier: what the paid tiers add
The two invitations carry a one-click unsubscribe (mail_optout).

Mode (setting mail_mode, changed on the admin page):
  off   nothing is sent (the default)
  test  every mail goes to the admin's test address instead (setting mail_test_to), marked [TEST]
  on    mails go to members
Members who existed when mail was first set up are recorded as 'baseline': they get nothing
automatically. The admin page can send them a kind's mail on purpose, except the free invitation
(NO_CAMPAIGN): the operator decided on 2026-12-10 that existing free followers are not invited.
"""
import email.message
import email.utils
import hashlib
import hmac
import logging
import queue
import secrets
import smtplib
import ssl
import threading
import time
import urllib.parse

from . import config, store

log = logging.getLogger("mail")
KINDS = ("welcome_paid", "thanks_benefits", "invite_free")
NO_CAMPAIGN = {"invite_free"}   # never sent to existing (baseline) members, only to new free followers
BENEFITS_MAX_CENTS = 330           # $3.30 and below: the "thanks" mail; above: the welcome mail
SEND_GAP = 1.0                     # seconds between mails (SES sending rate)
_queue = queue.Queue()


class MailError(Exception):
    pass


# ---------- settings
def mode():
    return store.get_setting("mail_mode", "off")


def _key():
    key = store.get_setting("mail_key")
    if not key:
        store.execute("INSERT IGNORE INTO settings (k, v) VALUES ('mail_key', %s)", (secrets.token_hex(32),))
        key = store.get_setting("mail_key")
    return key.encode()


def unsubscribe_url(member_id):
    sig = hmac.new(_key(), member_id.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{config.PUBLIC_BASE}/patreon/unsubscribe?" + urllib.parse.urlencode({"m": member_id, "s": sig})


def unsubscribe_ok(member_id, sig):
    good = hmac.new(_key(), (member_id or "").encode(), hashlib.sha256).hexdigest()[:32]
    return bool(member_id) and hmac.compare_digest(good, sig or "")


def unsubscribe(member_id):
    store.execute("INSERT IGNORE INTO mail_optout (member_id) VALUES (%s)", (member_id,))
    log.info("member %s unsubscribed", member_id)


# ---------- who gets what
def _tiers():
    return {r["id"]: r for r in store.query("SELECT id, title, amount_cents FROM tiers")}


def kind_for(row, tiers=None):
    """The mail a member qualifies for now, or None."""
    if row.get("deleted") or not row.get("email"):
        return None
    tiers = tiers if tiers is not None else _tiers()
    cents = (tiers.get(row.get("tier_id")) or {}).get("amount_cents") or 0
    status = row.get("patron_status")
    if status == "active_patron" and cents > BENEFITS_MAX_CENTS:
        return "welcome_paid"
    if status == "active_patron" and cents > 0:
        return "thanks_benefits"
    if status is None and cents == 0:
        return "invite_free"
    return None


def _done(member_id):
    return {r["kind"]: r["status"] for r in store.query("SELECT kind, status FROM mail_log WHERE member_id=%s",
                                                        (member_id,))}


def _record(member_id, kind, status, detail=None):
    store.execute("INSERT INTO mail_log (member_id, kind, status, detail) VALUES (%s, %s, %s, %s) "
                  "ON DUPLICATE KEY UPDATE status=VALUES(status), detail=VALUES(detail)",
                  (member_id, kind, status, (detail or "")[:300] or None))


def baseline():
    """Once, when mail is first set up: existing members get nothing automatically."""
    if store.get_setting("mail_baseline_at"):
        return
    tiers = _tiers()
    n = 0
    for row in store.query("SELECT * FROM patrons"):
        kind = kind_for(row, tiers)
        if kind:
            store.execute("INSERT IGNORE INTO mail_log (member_id, kind, status) VALUES (%s, %s, 'baseline')",
                          (row["member_id"], kind))
            n += 1
    store.set_setting("mail_baseline_at", time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()))
    log.info("mail baseline: %d existing members get no automatic mail", n)


def consider(row):
    """After a member changed (webhook, sync, sign-in): queue the mail they now qualify for, once."""
    if mode() == "off":
        return
    kind = kind_for(row)
    if not kind:
        return
    done = _done(row["member_id"])
    # 'test' (sent to the admin's address) still gets the real mail once mail is on.
    if done.get(kind) in ("sent", "baseline", "skipped") or (done.get(kind) == "test" and mode() == "test"):
        return
    # Don't thank or invite someone who already got a paid tier's welcome.
    if kind != "welcome_paid" and done.get("welcome_paid") in ("sent", "baseline"):
        return
    if kind == "invite_free" and done.get("thanks_benefits") in ("sent", "baseline"):
        return
    _queue.put((row["member_id"], kind, None))


def campaign(kind):
    """Admin: send kind's mail to the members recorded as 'baseline' for it who still qualify. -> count."""
    if kind not in KINDS:
        raise MailError("unknown kind")
    if kind in NO_CAMPAIGN:
        raise MailError("existing free followers are not invited")
    if mode() == "off":
        raise MailError("mail is off")
    tiers, n = _tiers(), 0
    for row in store.query("SELECT p.* FROM patrons p JOIN mail_log m USING (member_id) "
                           "WHERE m.kind=%s AND m.status='baseline'", (kind,)):
        if kind_for(row, tiers) == kind:
            _queue.put((row["member_id"], kind, None))
            n += 1
    log.info("campaign %s: %d mails queued", kind, n)
    return n


def campaign_size(kind):
    if kind in NO_CAMPAIGN:
        return 0
    tiers = _tiers()
    return sum(1 for row in store.query("SELECT p.* FROM patrons p JOIN mail_log m USING (member_id) "
                                        "WHERE m.kind=%s AND m.status='baseline'", (kind,))
               if kind_for(row, tiers) == kind)


def send_test(kind, to):
    """Admin: one mail of this kind to `to`, filled in with sample values. Raises MailError."""
    sample = {"member_id": "sample", "full_name": "Sample Patron", "tier_id": None, "email": to}
    msg = compose(kind, sample, _tiers())
    msg.replace_header("Subject", "[TEST] " + msg["Subject"])
    _smtp_send(msg, to)


# ---------- texts
def _tier_lines(tiers):
    paid = sorted((t for t in tiers.values() if t["amount_cents"] > 0), key=lambda t: t["amount_cents"])
    perks = {}
    for t in paid:
        if t["amount_cents"] <= BENEFITS_MAX_CENTS:
            perks[t["id"]] = "topics without the email prefix on the free broker maqiatto.com"
        elif config.plan_limits(t["id"]).get("api_per_min") == 0:
            perks[t["id"]] = ("everything in the tier below, with no limits on connections or API use, "
                              "and a dedicated server of your own, in the location you choose, as soon as it is ready")
        else:
            perks[t["id"]] = ("your own private MQTT broker: only your logins connect to it, your own address "
                              "<name>.maqiatto.com with Secure WebSocket on port 443, bridges to other brokers "
                              "(AWS IoT, HiveMQ Cloud, your own servers), an HTTP API and nightly backups")
    return [(t["title"], f"${t['amount_cents'] / 100:.2f}", perks[t["id"]]) for t in paid]


def compose(kind, row, tiers):
    first = ((row.get("full_name") or "").split(" ") or [""])[0].strip() or "there"
    tier = (tiers.get(row.get("tier_id")) or {}).get("title") or "paid"
    login = config.PUBLIC_BASE + "/patreon/login"
    join = config.PATREON_PAGE + "/membership"
    lines = _tier_lines(tiers)
    unsub = unsubscribe_url(row["member_id"]) if kind != "welcome_paid" else None
    if kind == "welcome_paid":
        subject = "Your MaQiaTTo membership: set up your own broker"
        paras = [f"Hi {first},",
                 f"Thank you for supporting MaQiaTTo on the {tier} tier!",
                 "Your membership includes your own private MQTT broker: only your logins can connect to it, "
                 "and every topic is yours, wildcards included. You can give it its own address "
                 "(<name>.maqiatto.com, with Secure WebSocket on port 443), bridge it to other brokers, "
                 "manage it with an HTTP API, and it is backed up every night.",
                 f"Set it up in a minute: open {login} and sign in with Patreon. Your page shows your broker's "
                 f"host and ports, and you choose its first login there. If you already have an account on "
                 f"br5.maqiatto.com, the same page shows it.",
                 "Questions? Reply to this mail or message us on Patreon."]
    elif kind == "thanks_benefits":
        subject = "Thank you for supporting MaQiaTTo"
        higher = [x for x in lines if x[0] != tier]
        paras = [f"Hi {first},",
                 f"Thank you for supporting MaQiaTTo on the {tier} tier! Your support keeps the free public "
                 f"broker running for everyone.",
                 "Your perk: topics without the email prefix on maqiatto.com, for example home/#. If your "
                 f"maqiatto.com account uses another email than Patreon, link it on your page: {login}",
                 "Need more? The higher tiers add:"
                 + "".join(f"\n- {title} ({price}/month): {text}" for title, price, text in higher),
                 f"You can change your tier at any time on Patreon: {join}",
                 "Questions? Reply to this mail or message us on Patreon."]
    elif kind == "invite_free":
        subject = "Your own MQTT broker on MaQiaTTo"
        paras = [f"Hi {first},",
                 "Thanks for following MaQiaTTo on Patreon! The public broker at maqiatto.com is free, and it is "
                 "shared by thousands of users.",
                 "For unlimited and uninterrupted access, our paid tiers give you more:"
                 + "".join(f"\n- {title} ({price}/month): {text}" for title, price, text in lines),
                 f"Join on Patreon: {join}",
                 "Questions? Reply to this mail or message us on Patreon."]
    else:
        raise MailError("unknown kind")
    text = ("\n\n".join(paras) + "\n\n-- \nMaQiaTTo, https://maqiatto.com\n"
            f"Terms of Use: {config.PUBLIC_BASE}/patreon/terms\n")
    if unsub:
        text += f"You get this because you follow MaQiaTTo on Patreon. Unsubscribe: {unsub}\n"
    msg = email.message.EmailMessage()
    msg["Subject"] = subject
    msg["From"] = config.MAIL_FROM
    msg["To"] = row["email"]
    if config.MAIL_REPLY_TO:
        msg["Reply-To"] = config.MAIL_REPLY_TO
    msg["Date"] = email.utils.formatdate(usegmt=True)
    msg["Message-ID"] = email.utils.make_msgid(domain="maqiatto.com")
    if unsub:
        msg["List-Unsubscribe"] = f"<{unsub}>"
        msg["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    msg.set_content(text)
    msg.add_alternative(_html(paras, unsub), subtype="html")
    return msg


def _html(paras, unsub):
    import html as h
    out = []
    for p in paras:
        first, *items = p.split("\n- ")
        block = f"<p>{_links(h.escape(first))}</p>"
        if items:
            block += "<ul>" + "".join(f"<li>{_links(h.escape(i))}</li>" for i in items) + "</ul>"
        out.append(block)
    foot = ("<p style='color:#777;font-size:12px'>MaQiaTTo, <a href='https://maqiatto.com'>maqiatto.com</a> &middot; "
            f"<a href='{h.escape(config.PUBLIC_BASE)}/patreon/terms'>Terms of Use</a>")
    if unsub:
        foot += (f"<br>You get this because you follow MaQiaTTo on Patreon. "
                 f"<a href='{h.escape(unsub)}'>Unsubscribe</a>")
    return ("<!doctype html><html><body style='font:15px/1.5 system-ui,sans-serif;color:#1d2330;max-width:600px'>"
            + "".join(out) + foot + "</p></body></html>")


def _links(text):
    import re
    return re.sub(r"(https://[^\s<]+[^\s<.,:;)])", r"<a href='\1'>\1</a>", text)


# ---------- sending
def _smtp_send(msg, to):
    if not config.SES_SMTP_HOST:
        raise MailError("SES_SMTP_HOST is not set")
    user, pw = config.smtp_login()
    try:
        with smtplib.SMTP(config.SES_SMTP_HOST, config.SES_SMTP_PORT, timeout=30) as s:
            s.starttls(context=ssl.create_default_context())
            if user:
                s.login(user, pw)
            s.send_message(msg, to_addrs=[to])
    except (smtplib.SMTPException, OSError) as err:
        raise MailError(f"{type(err).__name__}: {err}"[:300]) from None


def deliver(member_id, kind):
    """Send one member's mail now (worker thread). Records the result in mail_log."""
    rows = store.query("SELECT * FROM patrons WHERE member_id=%s", (member_id,))
    if not rows:
        return
    row, m = rows[0], mode()
    if m == "off" or kind_for(row) != kind:   # off now, or the member changed while the mail waited in the queue
        return
    if store.query("SELECT 1 FROM mail_optout WHERE member_id=%s", (member_id,)) and kind != "welcome_paid":
        return _record(member_id, kind, "skipped", "unsubscribed")
    if row["email"].endswith(".invalid"):
        return _record(member_id, kind, "skipped", "test member")
    msg = compose(kind, row, _tiers())
    to = row["email"]
    if m == "test":
        to = store.get_setting("mail_test_to", "")
        if not to:
            return _record(member_id, kind, "failed", "test mode without a test address")
        msg.replace_header("Subject", "[TEST] " + msg["Subject"])
    try:
        _smtp_send(msg, to)
    except MailError as err:
        log.warning("mail %s to member %s failed: %s", kind, member_id, err)
        return _record(member_id, kind, "failed", str(err))
    _record(member_id, kind, "test" if m == "test" else "sent")
    log.info("mail %s sent for member %s%s", kind, member_id, " (test address)" if m == "test" else "")


def worker():
    while True:
        member_id, kind, _ = _queue.get()
        try:
            deliver(member_id, kind)
        except Exception:
            log.exception("mail %s for member %s failed", kind, member_id)
        time.sleep(SEND_GAP)


def start():
    try:
        baseline()
    except Exception:
        log.exception("mail baseline failed")
    threading.Thread(target=worker, name="mail", daemon=True).start()


def counts():
    return store.query("SELECT kind, status, COUNT(*) n FROM mail_log GROUP BY 1, 2 ORDER BY 1, 2")
