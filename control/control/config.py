"""Settings for the MaQiaTTo control service, read from the environment (control/secrets.env)."""
import json
import os


def env(name, default=None):
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise SystemExit(f"missing setting: {name}")
    return value


# The main site: patron pages, sign-in, terms and the links in mails use it. br5.maqiatto.com redirects
# its old /p/* and /patreon/* links here (Caddy) and still takes the Patreon webhook.
PUBLIC_BASE = os.environ.get("PUBLIC_BASE", "https://maqiatto.com").rstrip("/")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8090"))
SYNC_HOURS = float(os.environ.get("SYNC_HOURS", "6"))
USER_AGENT = "MaQiaTTo-control/1.0"

DB = dict(host=os.environ.get("DB_HOST", "mariadb"), user=os.environ.get("DB_USER", "control"),
          database=os.environ.get("DB_NAME", "maqiatto_control"))


def db_password():
    return env("CONTROL_DB_PASS")


def mongo_uri():
    return env("CONTROL_MONGO_URI")


def admin_password():
    return env("ADMIN_PASSWORD")


ADMIN_USER = os.environ.get("ADMIN_USER", "admin")

# Where each tenant's accounts live and how its customers connect.
TENANTS = {
    "free": {
        "label": "MaQiaTTo public broker",
        "site": "https://maqiatto.com",
        "broker_host": "maqiatto.com",
        "mongo_db": "maqiatto_free",
        "mqtt_db": "mqtt_free",
    },
    "dedicated": {
        "label": "MaQiaTTo paid broker",
        "site": "https://br5.maqiatto.com",
        "broker_host": "br5.maqiatto.com",
        "mongo_db": "maqiatto_dedicated",
        "mqtt_db": "mqtt_dedicated",
    },
}
PORTS = {"MQTT": 1883, "MQTT over TLS": 3883, "WebSocket": 8883, "Secure WebSocket": 4883}


def tier_tenants():
    """TIER_TENANT=4722388:free,4722389:dedicated -> {"4722388": "free", ...}"""
    out = {}
    for part in os.environ.get("TIER_TENANT", "").split(","):
        if ":" in part:
            tier, tenant = part.split(":", 1)
            if tenant.strip() in TENANTS:
                out[tier.strip()] = tenant.strip()
    return out


# Private brokers: one mosquitto container per new paying patron, on br5's address with its own block
# of ports. Broker n listens on PORT_BASE + n*PORT_STEP + offset. scripts/brokers.py (host side)
# uses the same numbers.
PRIVATE_HOST = os.environ.get("PRIVATE_HOST", "br5.maqiatto.com")
PORT_BASE, PORT_STEP, MAX_BROKERS = 20000, 10, 999
PORT_KINDS = (("MQTT", 0), ("MQTT over TLS", 1), ("WebSocket", 2), ("Secure WebSocket", 3))


def broker_ports(broker_id):
    return {name: PORT_BASE + broker_id * PORT_STEP + offset for name, offset in PORT_KINDS}


# Tiers in NAME_TIERS: their broker can have its own name <name>.NAME_DOMAIN. DNS has a wildcard
# record pointing at the host's public IP (br5's); Caddy gets each name's certificate and passes Secure WebSocket
# on port 443 to the broker.
NAME_DOMAIN = os.environ.get("NAME_DOMAIN", "maqiatto.com")
PRIVATE_PUBLIC_IP = os.environ.get("PRIVATE_PUBLIC_IP", "52.1.233.201")


def name_tiers():
    return {t.strip() for t in os.environ.get("NAME_TIERS", "").split(",") if t.strip()}


def server_tiers():
    """SERVER_TIERS=5176328: tiers whose patrons can have a dedicated server (control/servers.py)."""
    return {t.strip() for t in os.environ.get("SERVER_TIERS", "").split(",") if t.strip()}


# True once scripts/servers.py creates servers by itself; until then the admin sets them up by hand
# and the patron page says it takes up to a business day.
SERVERS_AUTOMATED = os.environ.get("SERVERS_AUTOMATED", "false").strip().lower() in ("true", "1", "yes", "on")
# Dedicated servers get <name>.SERVER_DOMAIN: a sub-zone delegated to Route 53 (docs/independence.md),
# so the main maqiatto.com zone stays at GoDaddy and the AWS role can only touch server records.
SERVER_DOMAIN = os.environ.get("SERVER_DOMAIN", "d.maqiatto.com")


def private_plans():
    """PRIVATE_PLANS=4722389:250:48,... -> {tier: (max connections per port, memory MB)}. The tiers
    listed here get a private broker instead of an account on the shared br5 broker."""
    out = {}
    for part in os.environ.get("PRIVATE_PLANS", "").split(","):
        bits = [b.strip() for b in part.split(":")]
        if len(bits) == 3 and bits[1].isdigit() and bits[2].isdigit():
            out[bits[0]] = (int(bits[1]), int(bits[2]))
    return out


def plan_limits(tier_id):
    """API and broker limits of a tier, from PLAN_LIMITS (JSON {tier: {...}}); {} if the tier has none.
    Keys: api (bool), api_per_min, api_writes_per_min, restarts_per_day, tokens, logins; 0 = no limit."""
    try:
        plans = json.loads(os.environ.get("PLAN_LIMITS", "") or "{}")
    except ValueError:
        return {}
    return plans.get(str(tier_id), {}) if tier_id else {}


# Patron API (docs/api.md). Requests reach the control service through Caddy's api.maqiatto.com site.
API_BASE = os.environ.get("API_BASE", "https://api.maqiatto.com").rstrip("/")
# A token without a per-minute limit (0) still stops at this, so one runaway script can't slow down
# everyone's pages.
API_SAFETY_PER_MIN = 1200
# Kill switch for everyone: API_ENABLED=false answers every API request with 503 (the pages keep working).
API_ENABLED = os.environ.get("API_ENABLED", "true").strip().lower() not in ("false", "0", "no", "off")

# Sign in with Patreon: this exact URI must be registered in the Patreon client's settings. Sign-in
# starts on its host (the state cookie has to come back to the same host); the patron then lands on
# PUBLIC_BASE.
OAUTH_REDIRECT = os.environ.get("OAUTH_REDIRECT", "") or PUBLIC_BASE + "/patreon/oauth/callback"
OAUTH_HOST = OAUTH_REDIRECT.split("/")[2].lower()
PATREON_PAGE = "https://www.patreon.com/maqiatto"

# Mail through Amazon SES (SMTP, STARTTLS). Nothing is sent while SES_SMTP_HOST is empty.
SES_SMTP_HOST = os.environ.get("SES_SMTP_HOST", "")
SES_SMTP_PORT = int(os.environ.get("SES_SMTP_PORT", "587") or 587)
MAIL_FROM = os.environ.get("MAIL_FROM", "MaQiaTTo <no-reply@maqiatto.com>")
MAIL_REPLY_TO = os.environ.get("MAIL_REPLY_TO", "")


def smtp_login():
    return os.environ.get("SES_SMTP_USER", ""), os.environ.get("SES_SMTP_PASS", "")


# The host watches this file (systemd path unit) and applies broker changes at once; cron still
# applies them every minute if the signal is lost.
SIGNAL_FILE = os.environ.get("SIGNAL_FILE", "/signal/brokers")


def patreon_seed():
    """Initial Patreon credentials; after the first token refresh the database copy is used."""
    return {k: os.environ.get(k, "") for k in (
        "PATREON_CLIENT_ID", "PATREON_CLIENT_SECRET",
        "PATREON_CREATOR_ACCESS_TOKEN", "PATREON_CREATOR_REFRESH_TOKEN")}
