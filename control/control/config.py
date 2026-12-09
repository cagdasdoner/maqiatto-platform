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


# Private brokers: one mosquitto container per new paying patron, on br5's address with its own block
# of ports. Broker n listens on PORT_BASE + n*PORT_STEP + offset. scripts/brokers.py (host side)
# uses the same numbers.
PRIVATE_HOST = os.environ.get("PRIVATE_HOST", "br5.maqiatto.com")
PORT_BASE, PORT_STEP, MAX_BROKERS = 20000, 10, 999
PORT_KINDS = (("MQTT", 0), ("MQTT over TLS", 1), ("WebSocket", 2), ("Secure WebSocket", 3))


def broker_ports(broker_id):
    return {name: PORT_BASE + broker_id * PORT_STEP + offset for name, offset in PORT_KINDS}


# Supporters with Identity: their broker can have its own name <name>.NAME_DOMAIN. DNS has a wildcard
# record pointing at br5's public IP; Caddy gets each name's certificate and passes Secure WebSocket
# on port 443 to the broker.
NAME_DOMAIN = os.environ.get("NAME_DOMAIN", "maqiatto.com")
PRIVATE_PUBLIC_IP = os.environ.get("PRIVATE_PUBLIC_IP", "52.1.233.201")


def identity_tiers():
    return {t.strip() for t in os.environ.get("IDENTITY_TIERS", "").split(",") if t.strip()}


def private_plans():
    """PRIVATE_PLANS=4722389:250:48,... -> {tier: (max connections per port, memory MB)}. The tiers
    listed here get a private broker instead of an account on the shared br5 broker."""
    out = {}
    for part in os.environ.get("PRIVATE_PLANS", "").split(","):
        bits = [b.strip() for b in part.split(":")]
        if len(bits) == 3 and bits[1].isdigit() and bits[2].isdigit():
            out[bits[0]] = (int(bits[1]), int(bits[2]))
    return out


def patreon_seed():
    """Initial Patreon credentials; after the first token refresh the database copy is used."""
    return {k: os.environ.get(k, "") for k in (
        "PATREON_CLIENT_ID", "PATREON_CLIENT_SECRET",
        "PATREON_CREATOR_ACCESS_TOKEN", "PATREON_CREATOR_REFRESH_TOKEN")}
