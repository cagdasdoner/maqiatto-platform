"""Sign in with Patreon (OAuth 2, scope 'identity').

The member is matched by their Patreon user id (patrons.user_id), which Patreon doesn't mask; names
and emails can be hidden or missing. The access token is used once to read the identity and is not
kept. No session is created: a patron with a private page is sent to it.
"""
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from . import brokers, config, patreon, service, store

log = logging.getLogger("oauth")
AUTHORIZE_URL = "https://www.patreon.com/oauth2/authorize"


class OAuthError(Exception):
    pass


def authorize_url(state):
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": config.patreon_seed()["PATREON_CLIENT_ID"],
        "redirect_uri": config.OAUTH_REDIRECT, "scope": "identity", "state": state})


def _post_token(code):
    seed = config.patreon_seed()
    body = urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": code, "redirect_uri": config.OAUTH_REDIRECT,
        "client_id": seed["PATREON_CLIENT_ID"], "client_secret": seed["PATREON_CLIENT_SECRET"]}).encode()
    req = urllib.request.Request(patreon.TOKEN_URL, data=body, method="POST", headers={
        "User-Agent": config.USER_AGENT, "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)["access_token"]
    except urllib.error.HTTPError as err:
        raise OAuthError(f"token exchange: HTTP {err.code}") from None
    except (OSError, ValueError, KeyError) as err:
        raise OAuthError(f"token exchange: {type(err).__name__}") from None


def _identity(access_token):
    """-> (user id, first name or None, [member ids in our campaign])"""
    params = {"include": "memberships,memberships.campaign", "fields[user]": "first_name",
              "fields[member]": "patron_status"}
    req = urllib.request.Request(patreon.API + "/identity?" + urllib.parse.urlencode(params, safe="[],"),
                                 headers={"Authorization": "Bearer " + access_token,
                                          "User-Agent": config.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r)
    except urllib.error.HTTPError as err:
        raise OAuthError(f"identity: HTTP {err.code}") from None
    except (OSError, ValueError) as err:
        raise OAuthError(f"identity: {type(err).__name__}") from None
    user = data.get("data") or {}
    campaign = store.get_setting("campaign_id")
    members = []
    for m in (user.get("relationships", {}).get("memberships", {}).get("data") or []):
        inc = next((i for i in data.get("included", []) if i.get("type") == "member" and i.get("id") == m.get("id")),
                   {})
        camp = (((inc.get("relationships") or {}).get("campaign") or {}).get("data") or {}).get("id")
        if not camp or not campaign or str(camp) == str(campaign):
            members.append(m["id"])
    return str(user.get("id") or ""), (user.get("attributes") or {}).get("first_name"), members


def sign_in(code):
    """-> dict(user_id, first_name, member (patrons row or None), token (page token or None))."""
    user_id, first_name, member_ids = _identity(_post_token(code))
    if not user_id:
        raise OAuthError("identity without a user id")
    # Refresh the membership from the creator API: the webhook may have been missed, and a page is
    # created here for a patron who just joined.
    for mid in member_ids:
        try:
            row = service.save_member(*patreon.member(mid))
            service.consider_mail(row)
        except Exception:
            log.exception("sign-in: could not refresh member %s", mid)
    if member_ids:
        try:
            service.sync_perks()
            brokers.sync_plans()
        except Exception:
            log.exception("sign-in: perk/plan sync failed")
    rows = store.query("SELECT p.*, pg.token FROM patrons p LEFT JOIN pages pg USING (member_id) "
                       "WHERE p.user_id=%s OR p.member_id IN %s ORDER BY p.deleted, pg.token IS NULL, p.updated_at DESC",
                       (user_id, tuple(member_ids) or ("",)))
    row = rows[0] if rows else None
    log.info("sign-in with Patreon: user %s, member %s, page %s", user_id, row and row["member_id"],
             "yes" if row and row["token"] else "no")
    return {"user_id": user_id, "first_name": first_name, "member": row, "token": row and row["token"]}
