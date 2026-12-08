"""Patreon API v2 client using the creator's tokens. Refreshed tokens are kept in the settings table."""
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config, store

API = "https://www.patreon.com/api/oauth2/v2"
TOKEN_URL = "https://www.patreon.com/api/oauth2/token"
WEBHOOK_TRIGGERS = ["members:create", "members:update", "members:delete",
                    "members:pledge:create", "members:pledge:update", "members:pledge:delete"]
MEMBER_FIELDS = ("email,full_name,patron_status,last_charge_status,last_charge_date,next_charge_date,"
                 "pledge_relationship_start,currently_entitled_amount_cents,will_pay_amount_cents,"
                 "is_gifted,is_free_trial")
PLEDGE_EVENT_FIELDS = "type,date,tier_id,tier_title"
log = logging.getLogger("patreon")
_lock = threading.Lock()


class PatreonError(Exception):
    def __init__(self, status, body):
        super().__init__(f"Patreon API {status}: {body[:300]}")
        self.status = status


def seed_tokens():
    """Copy the initial tokens from the environment into the database, once."""
    seed = config.patreon_seed()
    if not store.get_setting("patreon_access_token") and seed["PATREON_CREATOR_ACCESS_TOKEN"]:
        store.set_setting("patreon_access_token", seed["PATREON_CREATOR_ACCESS_TOKEN"])
        store.set_setting("patreon_refresh_token", seed["PATREON_CREATOR_REFRESH_TOKEN"])


def refresh_tokens():
    with _lock:
        seed = config.patreon_seed()
        body = urllib.parse.urlencode({
            "grant_type": "refresh_token",
            "refresh_token": store.get_setting("patreon_refresh_token", ""),
            "client_id": seed["PATREON_CLIENT_ID"],
            "client_secret": seed["PATREON_CLIENT_SECRET"],
        }).encode()
        req = urllib.request.Request(TOKEN_URL, data=body, method="POST", headers={
            "User-Agent": config.USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            raise PatreonError(e.code, e.read().decode("utf-8", "replace"))
        store.set_setting("patreon_access_token", data["access_token"])
        store.set_setting("patreon_refresh_token", data["refresh_token"])
        store.set_setting("patreon_token_expires", int(time.time()) + int(data.get("expires_in", 0)))
        log.info("Patreon tokens refreshed")


def _request(method, path, params=None, payload=None, retried=False):
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params, safe="[],:")
    headers = {"Authorization": "Bearer " + store.get_setting("patreon_access_token", ""),
               "User-Agent": config.USER_AGENT}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if e.code == 401 and not retried:
            refresh_tokens()
            return _request(method, path, params, payload, retried=True)
        if e.code == 429 and not retried:
            time.sleep(min(int(e.headers.get("Retry-After") or 5), 60))
            return _request(method, path, params, payload, retried=True)
        raise PatreonError(e.code, body)


def maybe_refresh():
    """Refresh ahead of expiry (only known after the first refresh)."""
    expires = int(store.get_setting("patreon_token_expires", "0") or 0)
    if expires and expires - time.time() < 7 * 86400:
        refresh_tokens()


def campaign():
    data = _request("GET", "/campaigns", {"include": "tiers",
                                          "fields[campaign]": "creation_name,patron_count",
                                          "fields[tier]": "title,amount_cents"})
    camp = data["data"][0]
    tiers = [t for t in data.get("included", []) if t["type"] == "tier"]
    return camp, tiers


def members(campaign_id):
    cursor = None
    while True:
        params = {"include": "currently_entitled_tiers,user,pledge_history", "fields[member]": MEMBER_FIELDS,
                  "fields[tier]": "title,amount_cents", "fields[pledge-event]": PLEDGE_EVENT_FIELDS,
                  "page[count]": "500"}
        if cursor:
            params["page[cursor]"] = cursor
        page = _request("GET", f"/campaigns/{campaign_id}/members", params)
        included = {(i["type"], i["id"]): i.get("attributes") or {} for i in page.get("included", [])}
        for m in page["data"]:
            yield m, included
        cursor = page.get("meta", {}).get("pagination", {}).get("cursors", {}).get("next")
        if not cursor:
            return


def member(member_id):
    data = _request("GET", f"/members/{urllib.parse.quote(member_id)}",
                    {"include": "currently_entitled_tiers,user,pledge_history", "fields[member]": MEMBER_FIELDS,
                     "fields[pledge-event]": PLEDGE_EVENT_FIELDS})
    included = {(i["type"], i["id"]): i.get("attributes") or {} for i in data.get("included", [])}
    return data["data"], included


def webhooks():
    data = _request("GET", "/webhooks", {"fields[webhook]": "uri,triggers,secret,paused,"
                                                           "num_consecutive_times_failed,last_attempted_at"})
    return data.get("data", [])


def ensure_webhook(uri, campaign_id):
    """Create or update the webhook for uri; returns (id, secret)."""
    for w in webhooks():
        a = w["attributes"]
        if a.get("uri") == uri:
            if sorted(a.get("triggers") or []) != sorted(WEBHOOK_TRIGGERS) or a.get("paused"):
                _request("PATCH", f"/webhooks/{w['id']}", payload={"data": {
                    "id": w["id"], "type": "webhook",
                    "attributes": {"triggers": WEBHOOK_TRIGGERS, "uri": uri, "paused": "false"}}})
            return w["id"], a.get("secret")
    data = _request("POST", "/webhooks", payload={"data": {
        "type": "webhook",
        "attributes": {"triggers": WEBHOOK_TRIGGERS, "uri": uri},
        "relationships": {"campaign": {"data": {"type": "campaign", "id": str(campaign_id)}}}}})
    w = data["data"]
    return w["id"], w["attributes"].get("secret")
