"""MariaDB storage for the control service (schema maqiatto_control)."""
import contextlib
import pymysql

from . import config

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS settings (
        k VARCHAR(64) PRIMARY KEY,
        v TEXT NOT NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS tiers (
        id VARCHAR(32) PRIMARY KEY,
        title VARCHAR(255) NOT NULL,
        amount_cents INT NOT NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP)""",
    """CREATE TABLE IF NOT EXISTS patrons (
        member_id VARCHAR(64) PRIMARY KEY,
        user_id VARCHAR(32),
        email VARCHAR(255),
        full_name VARCHAR(255),
        patron_status VARCHAR(32),
        tier_id VARCHAR(32),
        entitled_cents INT,
        will_pay_cents INT,
        last_charge_status VARCHAR(32),
        last_charge_date DATETIME NULL,
        next_charge_date DATETIME NULL,
        pledge_start DATETIME NULL,
        is_gifted TINYINT NOT NULL DEFAULT 0,
        is_free_trial TINYINT NOT NULL DEFAULT 0,
        deleted TINYINT NOT NULL DEFAULT 0,
        first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        KEY patrons_email (email))""",
    """CREATE TABLE IF NOT EXISTS pages (
        token CHAR(43) PRIMARY KEY,
        member_id VARCHAR(64) NOT NULL UNIQUE,
        tenant VARCHAR(32) NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_viewed_at DATETIME NULL,
        account_email VARCHAR(255) NULL,
        account_created_at DATETIME NULL)""",
    """CREATE TABLE IF NOT EXISTS events (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        received_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        event VARCHAR(64),
        member_id VARCHAR(64),
        signature_ok TINYINT NOT NULL,
        processed TINYINT NOT NULL DEFAULT 0,
        body MEDIUMTEXT)""",
    # Change booked for the next billing date (from pledge history): a lower tier, or the end.
    "ALTER TABLE patrons ADD COLUMN IF NOT EXISTS next_tier_id VARCHAR(32) NULL",
    "ALTER TABLE patrons ADD COLUMN IF NOT EXISTS ending TINYINT NOT NULL DEFAULT 0",
    # The maqiatto.com account a patron linked on their page for the "no prefix" perk, when it
    # isn't under their Patreon email.
    "ALTER TABLE pages ADD COLUMN IF NOT EXISTS perk_email VARCHAR(255) NULL",
    "ALTER TABLE pages ADD COLUMN IF NOT EXISTS perk_linked_at DATETIME NULL",
    # Private brokers. The id is the port slot and is never reused. state is what should be
    # (active/stopped/deleted); version goes up on every change, and the host-side applier
    # (maqctl brokers-apply) records what it did in applied_*.
    """CREATE TABLE IF NOT EXISTS brokers (
        id INT AUTO_INCREMENT PRIMARY KEY,
        member_id VARCHAR(64) NOT NULL UNIQUE,
        state VARCHAR(16) NOT NULL DEFAULT 'active',
        max_conn INT NOT NULL,
        mem_mb INT NOT NULL,
        version INT NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        applied_version INT NULL,
        applied_state VARCHAR(16) NULL,
        applied_at DATETIME NULL,
        apply_error VARCHAR(500) NULL)""",
    """CREATE TABLE IF NOT EXISTS broker_users (
        broker_id INT NOT NULL,
        username VARCHAR(64) NOT NULL,
        pw_hash VARCHAR(255) NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (broker_id, username))""",
    # Own names (tiers in NAME_TIERS). name_applied = the name whose certificate the broker uses now.
    "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS name VARCHAR(63) NULL UNIQUE",
    "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS name_set_at DATETIME NULL",
    "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS name_applied VARCHAR(63) NULL",
    # A name given up stays reserved for its broker for 30 days, so devices still using it can't
    # reach someone else's broker on port 443.
    """CREATE TABLE IF NOT EXISTS name_holds (
        name VARCHAR(63) PRIMARY KEY,
        broker_id INT NOT NULL,
        until DATETIME NOT NULL)""",
    # Set by the nightly `maqctl backup` (host) when it saved the broker's data.
    "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS backup_at DATETIME NULL",
    # Bridges of private brokers. remote_password must be readable (mosquitto needs it in its config);
    # it is never shown again. topics: JSON [{dir: out|in, topic, qos, local, remote}].
    # state/detail are written by the host (scripts/brokers.py) from the broker's own status topic.
    """CREATE TABLE IF NOT EXISTS broker_bridges (
        id INT AUTO_INCREMENT PRIMARY KEY,
        broker_id INT NOT NULL,
        label VARCHAR(40) NOT NULL DEFAULT '',
        host VARCHAR(253) NOT NULL,
        port INT NOT NULL,
        tls TINYINT(1) NOT NULL DEFAULT 1,
        remote_user VARCHAR(512) NULL,
        remote_password VARCHAR(512) NULL,
        client_id VARCHAR(64) NULL,
        ca_pem TEXT NULL,
        cert_pem TEXT NULL,
        key_pem TEXT NULL,
        topics TEXT NOT NULL,
        state VARCHAR(16) NULL,
        detail VARCHAR(300) NULL,
        state_at DATETIME NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        KEY (broker_id))""",
    # Clients connected to a private broker, read by the host each minute ($SYS/broker/clients/connected).
    "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS clients INT NULL",
    "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS clients_at DATETIME NULL",
    # The broker's other $SYS figures (JSON, see scripts/brokers.py SYS_STATS) and a day of samples a minute.
    "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS stats TEXT NULL",
    """CREATE TABLE IF NOT EXISTS broker_stats (
        broker_id INT NOT NULL,
        at DATETIME NOT NULL,
        clients INT NULL,
        msg_in FLOAT NULL,
        msg_out FLOAT NULL,
        KEY (broker_id, at))""",
    # The admin's API kill switch for one broker: its tokens are refused, and no new ones can be made.
    "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS api_off TINYINT NOT NULL DEFAULT 0",
    # 0: the broker runs only on the patron's dedicated server (tiers in SERVER_TIERS): no container
    # mqc-<n> and no name site on the main host. Set to 1 when the tier no longer includes a server.
    "ALTER TABLE brokers ADD COLUMN IF NOT EXISTS shared TINYINT NOT NULL DEFAULT 1",
    # Patron API (docs/api.md): tokens are stored as SHA-256 only; scopes is a comma list.
    """CREATE TABLE IF NOT EXISTS api_tokens (
        id INT AUTO_INCREMENT PRIMARY KEY,
        broker_id INT NOT NULL,
        name VARCHAR(40) NOT NULL,
        token_sha256 CHAR(64) NOT NULL UNIQUE,
        scopes VARCHAR(100) NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        expires_at DATETIME NULL,
        last_used_at DATETIME NULL,
        last_used_ip VARCHAR(45) NULL,
        revoked_at DATETIME NULL,
        KEY (broker_id))""",
    # Every change to a private broker, from the page, the API or the admin. Kept 90 days.
    """CREATE TABLE IF NOT EXISTS audit_log (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        broker_id INT NOT NULL,
        at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        source VARCHAR(32) NOT NULL,
        ip VARCHAR(45) NULL,
        action VARCHAR(40) NOT NULL,
        target VARCHAR(255) NULL,
        result VARCHAR(255) NOT NULL DEFAULT 'ok',
        KEY (broker_id, at))""",
    # Mail (SES). One row per member and kind: baseline (existing member when mail started; nothing
    # sent automatically), sent, test, failed or skipped.
    """CREATE TABLE IF NOT EXISTS mail_log (
        member_id VARCHAR(64) NOT NULL,
        kind VARCHAR(32) NOT NULL,
        status VARCHAR(16) NOT NULL,
        detail VARCHAR(300) NULL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        PRIMARY KEY (member_id, kind))""",
    """CREATE TABLE IF NOT EXISTS mail_optout (
        member_id VARCHAR(64) PRIMARY KEY,
        at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)""",
    # Dedicated servers (control/control/servers.py, docs/independence.md).
    # One row per broker that has (or asked for) a dedicated server. state is what should be
    # (active/stopped/deleted); version goes up on every change. applied_* is written by the host
    # (or the admin page while servers are set up by hand): applied_state is creating, running,
    # moving, stopped, deleted or error. When the membership no longer includes a server, lapsed_at
    # records since when; servers.sync_memberships() deletes it after 7 days (auto_state=1), keeping a
    # final snapshot until keep_snapshot_until; a patron back before then gets it restored from it.
    """CREATE TABLE IF NOT EXISTS servers (
        id INT AUTO_INCREMENT PRIMARY KEY,
        broker_id INT NOT NULL UNIQUE,
        state VARCHAR(16) NOT NULL DEFAULT 'active',
        region VARCHAR(32) NOT NULL,
        size VARCHAR(32) NOT NULL,
        mqtt_port INT NULL,
        mqtts_port INT NULL,
        ws_port INT NULL,
        wss_port INT NULL,
        allow_from TEXT NULL,
        snapshot_hour TINYINT NOT NULL DEFAULT 3,
        message_mb INT NOT NULL DEFAULT 1,
        queued_messages INT NOT NULL DEFAULT 1000,
        retain TINYINT(1) NOT NULL DEFAULT 1,
        version INT NOT NULL DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        region_set_at DATETIME NULL,
        applied_version INT NULL,
        applied_state VARCHAR(16) NULL,
        applied_region VARCHAR(32) NULL,
        applied_at DATETIME NULL,
        apply_error VARCHAR(500) NULL,
        public_ip VARCHAR(45) NULL,
        snapshot_at DATETIME NULL,
        lapsed_at DATETIME NULL,
        auto_state TINYINT NOT NULL DEFAULT 0,
        keep_snapshot_until DATE NULL)""",
    # Per-login topic permissions, used on dedicated servers (mosquitto acl_file). JSON
    # [{"topic", "access": read|write|readwrite}]; NULL = every topic.
    "ALTER TABLE broker_users ADD COLUMN IF NOT EXISTS topics TEXT NULL",
]


@contextlib.contextmanager
def connect(database=config.DB["database"]):
    conn = pymysql.connect(host=config.DB["host"], user=config.DB["user"], password=config.db_password(),
                           database=database, autocommit=True, charset="utf8mb4",
                           cursorclass=pymysql.cursors.DictCursor, connect_timeout=10)
    try:
        yield conn
    finally:
        conn.close()


def query(sql, args=None, database=config.DB["database"]):
    with connect(database) as c, c.cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchall()


def execute(sql, args=None, database=config.DB["database"]):
    with connect(database) as c, c.cursor() as cur:
        return cur.execute(sql, args)


def init_schema():
    for stmt in SCHEMA:
        execute(stmt)


def get_setting(key, default=None):
    rows = query("SELECT v FROM settings WHERE k=%s", (key,))
    return rows[0]["v"] if rows else default


def set_setting(key, value):
    execute("INSERT INTO settings (k, v) VALUES (%s, %s) ON DUPLICATE KEY UPDATE v=VALUES(v)", (key, str(value)))
