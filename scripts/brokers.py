#!/usr/bin/env python3
"""Apply the private brokers recorded by the control service (maqiatto_control.brokers and
broker_users) to Docker on this host. Run as root by `maqctl brokers-apply` (cron, every minute);
`maqctl brokers` shows the current state.

Broker n is the container mqc-<n>: eclipse-mosquitto on the host network, listening on br5's
private IP on ports PORT_BASE + n*PORT_STEP + 0..3 (MQTT, MQTT over TLS, WebSocket, Secure
WebSocket) with br5's Let's Encrypt certificate. Its files are in <root>/brokers/<n>/:
config/ (mosquitto.conf, passwd, certs/; read-only in the container) and data/ (persistence).

Brokers with their own name (tiers in NAME_TIERS) also get a Caddy site <name>.maqiatto.com
(written to <root>/brokers/caddy/brokers.caddy, imported by core/Caddyfile): Caddy obtains the name's
certificate and passes Secure WebSocket on port 443 to the broker. Once the certificate is in Caddy's
storage the broker's TLS ports use it instead of br5's.

Bridges (table broker_bridges) become `connection b<id>` sections in the broker's config; client
certificates go to config/bridges/b<id>/. Each broker also has a hidden login (STATUS_USER, password in
<root>/brokers/<n>/status.json) that this script uses to read the bridges' retained status topics
$SYS/maqiatto/bridge/b<id>/state; the broker's log gives the reason when a bridge is down. An iptables
chain (MAQIATTO-BROKERS) stops the brokers (uid 1883) from opening connections to private, loopback and
link-local addresses, so a bridge can only reach the public internet, whatever DNS says later.

The control service never touches Docker; this script is the only part that does. It prints a
line only when it changes something.
"""
import base64
import glob
import datetime
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
import time

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-")
                       else os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
IMAGE = "eclipse-mosquitto:2.0.23"
PORT_BASE, PORT_STEP = 20000, 10   # same as control/control/config.py
CERT_TENANT = "dedicated"          # brokers are reached as br5.maqiatto.com, on br5's IP
MAX_PACKET = 1024 * 1024           # same as MAX_PACKET_MB in control/control/brokers.py
UID = GID = 1883                   # the mosquitto user inside the image
BASE = os.path.join(ROOT, "brokers")
LOGIN_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,64}$")
HASH_RE = re.compile(r"^\$7\$101\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+$")
NAME_DOMAIN = "maqiatto.com"       # same as NAME_DOMAIN in control/control/config.py
NAME_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
CADDY_FILE = os.path.join(BASE, "caddy", "brokers.caddy")
# Bridges: the same rules as control/control/brokers.py, checked again before anything is written.
HOST_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
                     r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9._:@-]{1,64}$")
SECRET_RE = re.compile(r"^[\x21-\x7e]{1,512}$")
TOPIC_TEXT_RE = re.compile(r"^[^\s\"\x00-\x1f\x7f]{1,200}$")
PEM_RE = re.compile(r"^-----BEGIN [A-Z ]+-----[A-Za-z0-9+/=\s-]+-----END [A-Z ]+-----\s*$")
STATUS_USER = "maqiatto!status"   # '!' is not allowed in patrons' logins, so it can't clash with one
STATE_TOPIC = "$SYS/maqiatto/bridge/b{}/state"
# More of the broker's own $SYS figures, for the patron page's Activity card: $SYS/broker/<topic> -> key.
SYS_STATS = {"load/messages/received/1min": "msg_in", "load/messages/sent/1min": "msg_out",
             "load/bytes/received/1min": "bytes_in", "load/bytes/sent/1min": "bytes_out",
             "subscriptions/count": "subscriptions", "retained messages/count": "retained", "uptime": "uptime"}
EGRESS_CHAIN = "MAQIATTO-BROKERS"
EGRESS_V4 = [["-d", "127.0.0.53/32", "-p", "udp", "--dport", "53", "-j", "RETURN"],   # DNS (systemd-resolved)
             ["-d", "127.0.0.53/32", "-p", "tcp", "--dport", "53", "-j", "RETURN"]] + [
    ["-d", net, "-j", "REJECT"] for net in ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
                                            "169.254.0.0/16", "172.16.0.0/12", "192.0.0.0/24", "192.168.0.0/16",
                                            "198.18.0.0/15", "224.0.0.0/3")]
EGRESS_V6 = [["-j", "REJECT"]]   # this host has no IPv6 route to the internet
EGRESS_OK = True                  # False when the filter couldn't be set: no bridges are written then
FRESH = set()                     # brokers (re)started in this run: their bridges are still connecting


def log(msg):
    print(f"{datetime.datetime.now(datetime.timezone.utc):%Y-%m-%dT%H:%M:%SZ} {msg}", flush=True)


def env_file(path):
    out = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def sql(query):
    pw = env_file(f"{ROOT}/core/.env")["MARIADB_ROOT_PASSWORD"]
    r = subprocess.run(["docker", "compose", "-f", f"{ROOT}/core/compose.yml", "--env-file", f"{ROOT}/core/.env",
                        "exec", "-T", "mariadb", "mariadb", "-uroot", f"-p{pw}", "--batch", "--raw", "-N",
                        "maqiatto_control", "-e", query],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    if r.returncode:
        raise RuntimeError(f"SQL failed: {r.stderr.strip()[:300]}")
    return r.stdout


def sq(value):
    if value is None:
        return "NULL"
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)


def inspect(name):
    r = docker("inspect", name)
    return json.loads(r.stdout)[0] if r.returncode == 0 else None


def ensure(path, uid, gid, mode):
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def write_if_changed(path, data, uid, gid, mode):
    """Atomically replace path with data. -> True if the content changed."""
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                ensure(path, uid, gid, mode)
                return False
    except FileNotFoundError:
        pass
    tmp = path + ".new"
    with open(tmp, "wb") as f:
        f.write(data)
    ensure(tmp, uid, gid, mode)
    os.replace(tmp, path)
    return True


def ports(broker_id):
    p = PORT_BASE + broker_id * PORT_STEP
    return p, p + 1, p + 2, p + 3


def render_conf(b, ip):
    mqtt, mqtts, ws, wss = ports(b["id"])
    mc = int(b["max_conn"]) if int(b["max_conn"]) > 0 else -1   # 0 in the database = no limit
    tls = "certfile /mosquitto/config/certs/fullchain.pem\nkeyfile /mosquitto/config/certs/privkey.pem\n"
    return (f"# MaQiaTTo private broker {b['id']}. Written by maqctl brokers-apply from the control\n"
            f"# database; changes here are overwritten.\n"
            f"per_listener_settings false\nallow_anonymous false\npassword_file /mosquitto/config/passwd\n\n"
            f"listener {mqtt} {ip}\nmax_connections {mc}\n"
            f"listener {mqtts} {ip}\n{tls}max_connections {mc}\n"
            f"listener {ws} {ip}\nprotocol websockets\nmax_connections {mc}\n"
            f"listener {wss} {ip}\nprotocol websockets\n{tls}max_connections {mc}\n\n"
            f"max_packet_size {MAX_PACKET}\nmax_queued_messages 1000\n"
            f"persistence true\npersistence_location /mosquitto/data/\nautosave_interval 300\n"
            f"persistent_client_expiration 14d\n\n"
            f"log_dest stdout\nlog_type error\nlog_type warning\nlog_type notice\nlog_timestamp true\n"
            f"log_timestamp_format %Y-%m-%dT%H:%M:%S\nconnection_messages false\n"
            + "".join(render_bridge(b, br) for br in b["bridges"] if EGRESS_OK and valid_bridge(br)))


def valid_bridge(br):
    """Nothing reaches mosquitto.conf unless it is one safe token (no spaces, quotes or line breaks)."""
    try:
        ok = (HOST_RE.match(br["host"]) and 1 <= int(br["port"]) <= 65535 and br["topics"]
              and (not br.get("user") or SECRET_RE.match(br["user"]))
              and (not br.get("password") or SECRET_RE.match(br["password"]))
              and (not br.get("client_id") or CLIENT_ID_RE.match(br["client_id"]))
              and all(not br.get(k) or PEM_RE.match(br[k]) for k in ("ca", "cert", "key")))
        for r in br["topics"]:
            ok = (ok and r["dir"] in ("in", "out") and int(r["qos"]) in (0, 1, 2) and TOPIC_TEXT_RE.match(r["topic"])
                  and all(not r[k] or TOPIC_TEXT_RE.match(r[k]) for k in ("local", "remote")))
        return bool(ok)
    except (KeyError, TypeError, ValueError):
        return False


def render_bridge(b, br):
    i = int(br["id"])
    files = f"/mosquitto/config/bridges/b{i}"
    client_id = br.get("client_id") or f"maqiatto-{int(b['id'])}-{i}"
    lines = [f"connection b{i}", f"address {br['host']}:{int(br['port'])}", f"remote_clientid {client_id}",
             f"local_clientid maqiatto.bridge.{i}", "cleansession true", "keepalive_interval 60",
             "restart_timeout 10 120", "start_type automatic", "try_private false", "notifications true",
             "notifications_local_only true", f"notification_topic {STATE_TOPIC.format(i)}",
             "bridge_protocol_version mqttv311"]
    if br.get("user"):
        lines.append(f"remote_username {br['user']}")
        if br.get("password"):
            lines.append(f"remote_password {br['password']}")
    if br.get("tls"):
        lines.append(f"bridge_cafile {files}/ca.pem" if br.get("ca")
                     else "bridge_cafile /etc/ssl/certs/ca-certificates.crt")
        lines.append("bridge_insecure false")
        if br.get("cert") and br.get("key"):
            lines += [f"bridge_certfile {files}/cert.pem", f"bridge_keyfile {files}/key.pem"]
    empty = '""'
    for r in br["topics"]:
        lines.append(f"topic {r['topic']} {r['dir']} {int(r['qos'])} {r['local'] or empty} {r['remote'] or empty}")
    return "\n" + "\n".join(lines) + "\n"


def bridge_files(b):
    """{relative path under config/: bytes} for the bridges' certificates."""
    out = {}
    for br in b["bridges"]:
        if not valid_bridge(br) or not br.get("tls"):
            continue
        for kind in ("ca", "cert", "key"):
            if br.get(kind) and (kind == "ca" or (br.get("cert") and br.get("key"))):
                out[f"bridges/b{int(br['id'])}/{kind}.pem"] = (br[kind].strip() + "\n").encode()
    return out


def mosquitto_hash(password):
    salt = os.urandom(12)
    dk = hashlib.pbkdf2_hmac("sha512", password.encode(), salt, 101, 64)
    return "$7$101$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def status_login(d):
    """The broker's hidden status login: {password, hash}, made once and kept in <d>/status.json."""
    path = os.path.join(d, "status.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        pw = base64.urlsafe_b64encode(os.urandom(24)).decode()
        data = {"password": pw, "hash": mosquitto_hash(pw)}
        write_if_changed(path, json.dumps(data).encode(), 0, 0, 0o600)
        return data


def render_passwd(b, status):
    lines = [f"{u}:{h}\n" for u, h in sorted(b["users"]) if LOGIN_RE.match(u) and HASH_RE.match(h)]
    return "".join(lines) + f"{STATUS_USER}:{status['hash']}\n"


def spec(b):
    mem = int(b["mem_mb"])
    cpus = "0.25" if mem <= 48 else "0.5"
    return mem, cpus, hashlib.sha256(f"{IMAGE}|{mem}|{cpus}".encode()).hexdigest()[:12]


def run(b, d):
    mem, cpus, digest = spec(b)
    name = f"mqc-{b['id']}"
    docker("rm", "-f", name)
    r = docker("run", "-d", "--name", name, "--label", f"maqiatto.broker={b['id']}",
               "--label", f"maqiatto.spec={digest}", "--restart", "unless-stopped", "--network", "host",
               "--memory", f"{mem}m", "--memory-swap", f"{mem}m", "--cpus", cpus, "--pids-limit", "64",
               "--cap-drop", "ALL", "--cap-add", "SETUID", "--cap-add", "SETGID",
               "--security-opt", "no-new-privileges", "--log-opt", "max-size=1m", "--log-opt", "max-file=2",
               "-v", f"{d}/config:/mosquitto/config:ro", "-v", f"{d}/data:/mosquitto/data",
               "--entrypoint", "/usr/sbin/mosquitto", IMAGE, "-c", "/mosquitto/config/mosquitto.conf")
    if r.returncode:
        raise RuntimeError(r.stderr.strip()[:300])


def check_running(name):
    time.sleep(1.5)
    c = inspect(name)
    if c and c["State"]["Running"]:
        return "running", None
    tail = docker("logs", "--tail", "3", name)
    return "error", ((tail.stdout + tail.stderr).strip() or "container is not running")[:300]


def name_cert(name):
    """The certificate Caddy obtained for <name>.maqiatto.com, as {file: bytes}, or None yet."""
    fqdn = f"{name}.{NAME_DOMAIN}"
    found = glob.glob(f"{ROOT}/core/caddy-data/caddy/certificates/*/{fqdn}/{fqdn}.crt")
    if not found or not os.path.exists(found[0][:-4] + ".key"):
        return None
    with open(found[0], "rb") as crt, open(found[0][:-4] + ".key", "rb") as key:
        return {"fullchain.pem": crt.read(), "privkey.pem": key.read()}


def caddy(*args):
    return subprocess.run(["docker", "compose", "-f", f"{ROOT}/core/compose.yml", "--env-file", f"{ROOT}/core/.env",
                           "exec", "-T", "caddy", "caddy", *args], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=60)


def apply_caddy(rows, ip):
    """Write the Caddy sites of named brokers; reload Caddy if they changed. -> error text or None."""
    sites = ["# Written by maqctl brokers-apply: own names of private brokers. Changes here are overwritten.\n"]
    for b in rows:
        name = b.get("name")
        if name and NAME_RE.match(name) and b["state"] in ("active", "stopped") and b.get("shared", 1):
            fqdn, ws = f"{name}.{NAME_DOMAIN}", ports(b["id"])[2]
            sites.append(f"{fqdn} {{\n\t@ws header_regexp Connection (?i)upgrade\n\thandle @ws {{\n"
                         f"\t\treverse_proxy {ip}:{ws}\n\t}}\n\thandle {{\n\t\trespond \"MaQiaTTo broker {fqdn}. "
                         f"Connect with MQTT over WebSocket: wss://{fqdn}/mqtt\" 200\n\t}}\n}}\n")
    data = "\n".join(sites).encode()
    os.makedirs(os.path.dirname(CADDY_FILE), exist_ok=True)
    try:
        with open(CADDY_FILE, "rb") as f:
            old = f.read()
    except FileNotFoundError:
        old = None
    if old == data:
        return None
    write_if_changed(CADDY_FILE, data, 0, 0, 0o644)
    r = caddy("reload", "--config", "/etc/caddy/Caddyfile")
    if r.returncode:
        if old is not None:
            write_if_changed(CADDY_FILE, old, 0, 0, 0o644)
        err = (r.stderr.strip().splitlines() or ["caddy reload failed"])[-1][:300]
        log(f"caddy: reload failed, kept the previous sites: {err}")
        return err
    log(f"caddy: reloaded with {len(sites) - 1} broker name(s)")
    return None


def apply_active(b, ip, certs):
    d = os.path.join(BASE, str(b["id"]))
    name = f"mqc-{b['id']}"
    for sub, uid, gid, mode in (("", 0, 0, 0o755), ("config", 0, GID, 0o750), ("config/certs", UID, GID, 0o700),
                                ("data", UID, GID, 0o700)):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
        ensure(os.path.join(d, sub), uid, gid, mode)
    changed = write_if_changed(f"{d}/config/mosquitto.conf", render_conf(b, ip).encode(), 0, GID, 0o640)
    for fname, data in certs.items():
        changed |= write_if_changed(f"{d}/config/certs/{fname}", data, UID, GID, 0o600)
    wanted = bridge_files(b)
    for rel, data in wanted.items():
        os.makedirs(os.path.dirname(f"{d}/config/{rel}"), exist_ok=True)
        ensure(f"{d}/config/bridges", 0, GID, 0o750)
        ensure(os.path.dirname(f"{d}/config/{rel}"), UID, GID, 0o700)
        changed |= write_if_changed(f"{d}/config/{rel}", data, UID, GID, 0o600)
    for old in glob.glob(f"{d}/config/bridges/b*/*.pem"):
        if os.path.relpath(old, f"{d}/config").replace(os.sep, "/") not in wanted:
            os.remove(old)
            changed = True
    pw_changed = write_if_changed(f"{d}/config/passwd", render_passwd(b, status_login(d)).encode(), UID, GID, 0o600)
    c = inspect(name)
    if c is None or changed or c["Config"]["Labels"].get("maqiatto.spec") != spec(b)[2]:
        FRESH.add(b["id"])
        run(b, d)
        log(f"{name}: {'started' if c is None else 'restarted with new settings'}")
        return check_running(name)
    if not c["State"]["Running"]:
        FRESH.add(b["id"])
        docker("start", name)
        log(f"{name}: started again")
        return check_running(name)
    if pw_changed:
        docker("kill", "-s", "HUP", name)
        log(f"{name}: logins reloaded")
    return "running", None


def apply_stopped(b):
    name = f"mqc-{b['id']}"
    c = inspect(name)
    if c and c["State"]["Running"]:
        docker("stop", "-t", "10", name)
        log(f"{name}: stopped")
    return "stopped", None


def apply_deleted(b):
    name = f"mqc-{b['id']}"
    if inspect(name):
        docker("rm", "-f", name)
    d = os.path.join(BASE, str(b["id"]))
    if os.path.isdir(d):
        shutil.rmtree(d)
    log(f"{name}: deleted with its data")
    return "deleted", None


def apply_server_only(b):
    """A broker of a dedicated-server tier (brokers.shared = 0) runs only on that server: no container here."""
    name = f"mqc-{b['id']}"
    if inspect(name):
        docker("rm", "-f", name)
        log(f"{name}: removed, the broker runs on its dedicated server")
    return "server", None


def load():
    out = sql("SELECT JSON_OBJECT('id', b.id, 'state', b.state, 'max_conn', b.max_conn, 'mem_mb', b.mem_mb, "
              "'version', b.version, 'applied_version', b.applied_version, 'applied_state', b.applied_state, "
              "'name', b.name, 'name_applied', b.name_applied, 'shared', b.shared, "
              "'apply_error', b.apply_error, 'users', (SELECT JSON_ARRAYAGG(JSON_ARRAY(u.username, u.pw_hash)) "
              "FROM broker_users u WHERE u.broker_id = b.id), "
              "'bridges', (SELECT JSON_ARRAYAGG(JSON_OBJECT('id', x.id, 'host', x.host, 'port', x.port, "
              "'tls', x.tls, 'user', x.remote_user, 'password', x.remote_password, 'client_id', x.client_id, "
              "'ca', x.ca_pem, 'cert', x.cert_pem, 'key', x.key_pem, 'topics', x.topics, 'state', x.state, "
              "'detail', x.detail)) FROM broker_bridges x WHERE x.broker_id = b.id)) FROM brokers b ORDER BY b.id")
    rows = []
    for line in out.splitlines():
        if line.strip():
            b = json.loads(line)
            users = b.get("users") or []
            b["users"] = [tuple(u) for u in (json.loads(users) if isinstance(users, str) else users)]
            bridges = b.get("bridges") or []
            bridges = json.loads(bridges) if isinstance(bridges, str) else bridges
            for br in bridges:
                try:
                    br["topics"] = json.loads(br["topics"]) if isinstance(br["topics"], str) else br["topics"]
                except ValueError:
                    br["topics"] = []
            b["bridges"] = sorted(bridges, key=lambda br: int(br["id"]))
            rows.append(b)
    return rows


# --- Bridge status -------------------------------------------------------------------------------
def _mqtt_str(text):
    data = text.encode()
    return struct.pack("!H", len(data)) + data


def _mqtt_packet(ptype, body):
    n, rl = len(body), b""
    while True:
        digit, n = n % 128, n // 128
        rl += bytes([digit | (0x80 if n else 0)])
        if not n:
            return bytes([ptype]) + rl + body


def _mqtt_read(sock):
    def exact(n):
        out = b""
        while len(out) < n:
            chunk = sock.recv(n - len(out))
            if not chunk:
                raise ConnectionError("closed")
            out += chunk
        return out
    head = exact(1)[0]
    mult = length = 0
    while True:
        byte = exact(1)[0]
        length += (byte & 127) << (7 * mult)
        mult += 1
        if not byte & 128:
            return head, exact(length)


def read_states(b, ip, password):
    """The retained bridge states on broker b ({bridge id: '1' or '0'}) and its connected clients
    (key 'clients'), read with its status login."""
    sock = socket.create_connection((ip, ports(b["id"])[0]), timeout=3)
    try:
        cid = "maqiatto-status-" + os.urandom(4).hex()
        sock.sendall(_mqtt_packet(0x10, _mqtt_str("MQTT") + bytes([4, 0xC2]) + struct.pack("!H", 30)
                                  + _mqtt_str(cid) + _mqtt_str(STATUS_USER) + _mqtt_str(password)))
        ptype, body = _mqtt_read(sock)
        if ptype != 0x20 or body[1] != 0:
            raise RuntimeError("status login refused")
        sock.sendall(_mqtt_packet(0x82, struct.pack("!H", 1) + _mqtt_str("$SYS/maqiatto/bridge/+/state") + b"\x00"
                                  + _mqtt_str("$SYS/broker/clients/connected") + b"\x00"
                                  + b"".join(_mqtt_str("$SYS/broker/" + t) + b"\x00" for t in SYS_STATS)))
        sock.settimeout(0.5)   # the retained states arrive right after SUBACK
        states = {}
        while True:
            try:
                ptype, body = _mqtt_read(sock)
            except socket.timeout:
                break
            if ptype & 0xF0 == 0x30:
                n = struct.unpack("!H", body[:2])[0]
                topic, payload = body[2:2 + n].decode("utf-8", "replace"), body[2 + n:].decode("utf-8", "replace")
                m = re.match(r"^\$SYS/maqiatto/bridge/b(\d+)/state$", topic)
                if m:
                    states[int(m.group(1))] = payload
                elif topic == "$SYS/broker/clients/connected" and payload.strip().isdigit():
                    states["clients"] = int(payload)
                elif topic[12:] in SYS_STATS:
                    states.setdefault("sys", {})[SYS_STATS[topic[12:]]] = payload.strip()[:40]
        sock.sendall(b"\xe0\x00")
        return states
    finally:
        sock.close()


ERROR_TEXT = [
    (re.compile(r"not authori[sz]ed|bad user name or password", re.I),
     "the other broker refused the login. Check the login and password there."),
    (re.compile(r"identifier rejected", re.I), "the other broker refused the client id."),
    (re.compile(r"certificate verify failed|unable to get local issuer|self.signed", re.I),
     "its TLS certificate couldn't be verified. Check the host name, or add its CA certificate."),
    (re.compile(r"wrong version number|unexpected eof|record layer|packet length too long", re.I),
     "TLS failed. Is TLS really used on this port?"),
    (re.compile(r"Connection refused", re.I), "the other broker refused the connection. Check the port."),
    (re.compile(r"Name or service not known|name resolution|nodename nor servname", re.I),
     "the host name can't be found."),
    (re.compile(r"unacceptable protocol version", re.I), "the other broker doesn't accept MQTT 3.1.1."),
    (re.compile(r"Network is unreachable|No route to host|Connection timed out", re.I),
     "the other broker can't be reached."),
]
LOG_CONNECTING = re.compile(r"Connecting bridge b(\d+) \(")
LOG_ERROR = re.compile(r"(Connection Refused: .+|Error creating bridge: .+|OpenSSL Error\[\d+\]: .+|Error: .+)$")


def bridge_errors(name):
    """{bridge id: friendly reason} from the broker's log: the first error after each bridge's latest
    connection attempt (mosquitto doesn't name the bridge in its error lines)."""
    r = docker("logs", "--since", "10m", name)
    current, errors = None, {}
    for line in (r.stdout + r.stderr).splitlines():
        m = LOG_CONNECTING.search(line)
        if m:
            current = int(m.group(1))
            errors.pop(current, None)
            continue
        m = LOG_ERROR.search(line)
        if m and current is not None and current not in errors:
            raw = m.group(1)
            errors[current] = next((text for rx, text in ERROR_TEXT if rx.search(raw)), raw[:200])
    return errors


def bridge_updates(b, ip):
    """SQL that records the connected clients, and each bridge's state and reason when they changed."""
    if b["state"] != "active":
        return []
    d = os.path.join(BASE, str(b["id"]))
    try:
        states = read_states(b, ip, status_login(d)["password"])
    except (OSError, RuntimeError, ConnectionError, ValueError):
        return []   # the broker is starting or restarting: try again next minute
    out = []
    if "clients" in states:
        # Bridges are counted by mosquitto as clients: leave out the connected ones.
        n = max(0, states["clients"] - sum(1 for k, v in states.items() if k != "clients" and v == "1"))
        figures = {k: v for k, v in states.get("sys", {}).items() if re.fullmatch(r"[0-9.]+( seconds)?", v)}
        figures = {k: float(v.split()[0]) for k, v in figures.items()}
        figures["clients"] = n
        out.append(f"UPDATE brokers SET clients={n}, clients_at=UTC_TIMESTAMP(), stats={sq(json.dumps(figures))} "
                   f"WHERE id={int(b['id'])};")
        # One sample a minute, kept a day, for the Activity charts.
        mi, mo = (figures.get(k) for k in ("msg_in", "msg_out"))
        out.append(f"INSERT INTO broker_stats (broker_id, at, clients, msg_in, msg_out) VALUES ({int(b['id'])}, "
                   f"UTC_TIMESTAMP(), {n}, {'NULL' if mi is None else mi}, {'NULL' if mo is None else mo}); "
                   f"DELETE FROM broker_stats WHERE broker_id={int(b['id'])} AND at < UTC_TIMESTAMP() - INTERVAL 1 DAY;")
    if not b["bridges"]:
        return out
    errors = bridge_errors(f"mqc-{b['id']}")
    for br in b["bridges"]:
        i = int(br["id"])
        if not valid_bridge(br):
            state, detail = "disconnected", "its settings are not valid. Please save the bridge again."
        elif states.get(i) == "1":
            state, detail = "connected", None
        elif states.get(i) == "0":
            state, detail = "disconnected", errors.get(i)
        else:
            continue
        if (state, detail) != (br.get("state"), br.get("detail")):
            out.append(f"UPDATE broker_bridges SET state={sq(state)}, detail={sq(detail)}, state_at=UTC_TIMESTAMP() "
                       f"WHERE id={i};")
    return out


# --- Egress filter --------------------------------------------------------------------------------
def egress():
    """Make sure the brokers (uid 1883, host network) can't open connections to private, loopback or
    link-local addresses (AWS metadata, the Docker networks, the database...). Replies to incoming
    connections are not NEW, so clients are not affected. Runs every minute and at boot."""
    for tool, rules in (("iptables", EGRESS_V4), ("ip6tables", EGRESS_V6)):
        run_ = lambda *a: subprocess.run([tool, "-w", "10", *a], capture_output=True, text=True,  # noqa: E731
                                         stdin=subprocess.DEVNULL, timeout=30)
        listed = run_("-S", EGRESS_CHAIN)
        if listed.returncode != 0 or len(listed.stdout.splitlines()) != len(rules) + 1 or any(
                run_("-C", EGRESS_CHAIN, *rule).returncode for rule in rules):
            run_("-N", EGRESS_CHAIN)
            run_("-F", EGRESS_CHAIN)
            for rule in rules:
                r = run_("-A", EGRESS_CHAIN, *rule)
                if r.returncode:
                    raise RuntimeError(f"{tool}: {r.stderr.strip()[:200]}")
            log(f"{tool}: egress filter for the private brokers set")
        jump = ["-m", "owner", "--uid-owner", str(UID), "-m", "conntrack", "--ctstate", "NEW", "-j", EGRESS_CHAIN]
        if run_("-C", "OUTPUT", *jump).returncode:
            r = run_("-I", "OUTPUT", "1", *jump)
            if r.returncode:
                raise RuntimeError(f"{tool}: {r.stderr.strip()[:200]}")
            log(f"{tool}: OUTPUT now sends the brokers' new connections through {EGRESS_CHAIN}")


def apply():
    global EGRESS_OK
    EGRESS_OK = True
    FRESH.clear()
    try:
        egress()
    except Exception as exc:  # without the filter, bridges are left out of every broker's config
        EGRESS_OK = False
        log(f"ERROR egress filter: {exc}; bridges are off until it can be set")
    rows = load()
    ip = env_file(f"{ROOT}/tenants/{CERT_TENANT}/tenant.env")["BIND_IP"]
    certs = {}
    for fname in ("fullchain.pem", "privkey.pem"):
        with open(f"{ROOT}/tenants/{CERT_TENANT}/certs/{fname}", "rb") as f:
            certs[fname] = f.read()
    os.makedirs(BASE, exist_ok=True)
    caddy_err = apply_caddy(rows, ip)
    updates = []
    for b in rows:
        own = (name_cert(b["name"]) if b.get("name") and NAME_RE.match(b["name"]) and b.get("shared", 1)
               else None)
        name_applied = b["name"] if own else None
        try:
            if b["state"] == "active" and not b.get("shared", 1):
                state, err = apply_server_only(b)
            else:
                state, err = {"active": lambda: apply_active(b, ip, own or certs), "stopped": lambda: apply_stopped(b),
                              "deleted": lambda: apply_deleted(b)}[b["state"]]()
        except Exception as exc:  # one broker's problem must not block the others
            state, err = "error", str(exc)[:300]
        if caddy_err and b.get("name") and not err:
            err = f"name site: {caddy_err}"
        if err and err != b["apply_error"]:
            log(f"mqc-{b['id']}: ERROR {err}")
        if state == "deleted":
            updates.append(f"DELETE FROM broker_users WHERE broker_id={int(b['id'])}; DELETE FROM broker_bridges "
                           f"WHERE broker_id={int(b['id'])}; DELETE FROM brokers "
                           f"WHERE id={int(b['id'])} AND state='deleted' AND version={int(b['version'])};")
            continue
        if ((state, b["version"], err, name_applied) !=
                (b["applied_state"], b["applied_version"], b["apply_error"], b.get("name_applied"))):
            updates.append(f"UPDATE brokers SET applied_state={sq(state)}, applied_version={int(b['version'])}, "
                           f"applied_at=UTC_TIMESTAMP(), apply_error={sq(err)}, name_applied={sq(name_applied)} "
                           f"WHERE id={int(b['id'])};")
        if state == "running" and b["id"] not in FRESH and EGRESS_OK:
            try:
                updates += bridge_updates(b, ip)
            except Exception as exc:  # status is informative only
                log(f"mqc-{b['id']}: bridge status not read: {exc}")
    # Containers whose broker no longer exists in the database (its data directory is kept).
    known = {str(b["id"]) for b in rows}
    listed = docker("ps", "-a", "--filter", "label=maqiatto.broker", "--format", '{{.Label "maqiatto.broker"}}')
    for bid in listed.stdout.split():
        if bid not in known:
            docker("rm", "-f", f"mqc-{bid}")
            log(f"mqc-{bid}: removed (no longer in the database; data kept in {BASE}/{bid})")
    if updates:
        sql(" ".join(updates))


def apply_now(signal):
    """maqiatto-brokers-now.service, started when the control service touches `signal` after a change.
    Waits for a running apply (cron), then applies until no new signal came in meanwhile."""
    import fcntl

    def mtime():
        try:
            return os.stat(signal).st_mtime_ns
        except OSError:
            return 0
    with open("/run/lock/maqiatto-brokers.lock", "a") as lock:
        deadline = time.time() + 90
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline:
                    return
                time.sleep(0.2)
        for _ in range(5):
            seen = mtime()
            apply()
            if mtime() == seen:
                return


def backup(out):
    """Nightly, from `maqctl backup`: save each private broker's data (mosquitto.db: retained messages,
    sessions, queued messages) as <out>/brokers/mqc-<n>.tar.gz and record backup_at. Logins and names
    are in the control database, which `maqctl backup` dumps too. Mosquitto writes mosquitto.db.new and
    renames it, so the file read here is always complete (at most autosave_interval old)."""
    dest = os.path.join(out, "brokers")
    os.makedirs(dest, mode=0o700, exist_ok=True)
    saved = []
    for b in load():
        data = os.path.join(BASE, str(b["id"]), "data")
        if b["state"] == "deleted" or not os.path.isdir(data):
            continue
        path = os.path.join(dest, f"mqc-{b['id']}.tar.gz")
        try:
            with tarfile.open(path + ".new", "w:gz") as tar:
                for f in sorted(os.listdir(data)):
                    full = os.path.join(data, f)
                    if os.path.isfile(full) and not os.path.islink(full) and not f.endswith(".new"):
                        tar.add(full, arcname=f)
            os.chmod(path + ".new", 0o600)
            os.replace(path + ".new", path)
            saved.append(int(b["id"]))
        except Exception as exc:  # one broker's problem must not stop the others
            log(f"mqc-{b['id']}: BACKUP FAILED {exc}")
    if saved:
        sql(f"UPDATE brokers SET backup_at=UTC_TIMESTAMP() WHERE id IN ({','.join(map(str, saved))})")
    print(f"private brokers saved: {len(saved)}")


def restore(broker_id, archive):
    """`maqctl broker-restore`: replace broker n's data with a backup. The broker is stopped while the
    files are swapped; its data from before the restore is kept in <root>/brokers/<n>/data.before-restore."""
    name, d = f"mqc-{broker_id}", os.path.join(BASE, str(broker_id))
    data, prev = os.path.join(d, "data"), os.path.join(d, "data.before-restore")
    if not os.path.isdir(data):
        sys.exit(f"broker {broker_id} has no data directory on this host")
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for m in members:
            if not m.isfile() or "/" in m.name or m.name.startswith("."):
                sys.exit(f"unexpected entry in {archive}: {m.name!r}")
        c = inspect(name)
        running = bool(c and c["State"]["Running"])
        if running:
            docker("stop", "-t", "10", name)
        shutil.rmtree(prev, ignore_errors=True)
        os.rename(data, prev)
        os.mkdir(data)
        ensure(data, UID, GID, 0o700)
        for m in members:
            target = os.path.join(data, m.name)
            with tar.extractfile(m) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            ensure(target, UID, GID, 0o600)
    if running:
        docker("start", name)
    log(f"{name}: data restored from {archive} ({len(members)} file(s)); previous data in {prev}"
        + ("" if running else "; the broker was not running and was left stopped"))


def status():
    rows = load()
    print(f"{'#':>4}  {'ports':<11}  {'wanted':<8} {'applied':<16} {'container':<10} logins name")
    for b in rows:
        c = inspect(f"mqc-{b['id']}")
        cstate = "-" if c is None else ("running" if c["State"]["Running"] else c["State"]["Status"])
        p = ports(b["id"])
        applied = f"{b['applied_state']} v{b['applied_version']}/{b['version']}"
        name = f"{b['name']}.{NAME_DOMAIN}" + ("" if b.get("name_applied") == b["name"] else " (cert pending)") \
            if b.get("name") else ""
        print(f"{b['id']:>4}  {p[0]}-{p[3]}  {b['state']:<8} {applied:<16} {cstate:<10} {len(b['users']):<6} {name}")
        if b["apply_error"]:
            print(f"      error: {b['apply_error']}")
    if not rows:
        print("no private brokers")


if __name__ == "__main__":
    if "--status" in sys.argv:
        status()
    elif "--backup" in sys.argv:
        backup(sys.argv[sys.argv.index("--backup") + 1])
    elif "--restore" in sys.argv:
        i = sys.argv.index("--restore")
        restore(int(sys.argv[i + 1]), sys.argv[i + 2])
    elif "--egress" in sys.argv:
        egress()
    elif "--now" in sys.argv:
        apply_now(sys.argv[sys.argv.index("--now") + 1])
    else:
        apply()
