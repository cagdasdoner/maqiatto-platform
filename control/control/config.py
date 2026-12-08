"""Settings for the MaQiaTTo control service, read from the environment (control/secrets.env)."""
import os


def env(name, default=None):
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise SystemExit(f"missing setting: {name}")
    return value


PUBLIC_BASE = os.environ.get("PUBLIC_BASE", "https://br5.maqiatto.com").rstrip("/")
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


def patreon_seed():
    """Initial Patreon credentials; after the first token refresh the database copy is used."""
    return {k: os.environ.get(k, "") for k in (
        "PATREON_CLIENT_ID", "PATREON_CLIENT_SECRET",
        "PATREON_CREATOR_ACCESS_TOKEN", "PATREON_CREATOR_REFRESH_TOKEN")}
