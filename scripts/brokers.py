#!/usr/bin/env python3
"""Apply the private brokers recorded by the control service (maqiatto_control.brokers and
broker_users) to Docker on this host. Run as root by `maqctl brokers-apply` (cron, every minute);
`maqctl brokers` shows the current state.

Broker n is the container mqc-<n>: eclipse-mosquitto on the host network, listening on br5's
private IP on ports PORT_BASE + n*PORT_STEP + 0..3 (MQTT, MQTT over TLS, WebSocket, Secure
WebSocket) with br5's Let's Encrypt certificate. Its files are in <root>/brokers/<n>/:
config/ (mosquitto.conf, passwd, certs/; read-only in the container) and data/ (persistence).

The control service never touches Docker; this script is the only part that does. It prints a
line only when it changes something.
"""
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

ROOT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("-")
                       else os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
IMAGE = "eclipse-mosquitto:2.0.22"
PORT_BASE, PORT_STEP = 20000, 10   # same as control/control/config.py
CERT_TENANT = "dedicated"          # brokers are reached as br5.maqiatto.com, on br5's IP
MAX_PACKET = 1024 * 1024           # same as MAX_PACKET_MB in control/control/brokers.py
UID = GID = 1883                   # the mosquitto user inside the image
BASE = os.path.join(ROOT, "brokers")
LOGIN_RE = re.compile(r"^[A-Za-z0-9._@+-]{1,64}$")
HASH_RE = re.compile(r"^\$7\$101\$[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=]+$")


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
    mc = int(b["max_conn"])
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
            f"log_dest stdout\nlog_type error\nlog_type warning\nlog_timestamp true\n"
            f"log_timestamp_format %Y-%m-%dT%H:%M:%S\nconnection_messages false\n")


def render_passwd(b):
    lines = [f"{u}:{h}\n" for u, h in sorted(b["users"]) if LOGIN_RE.match(u) and HASH_RE.match(h)]
    return "".join(lines)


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
    pw_changed = write_if_changed(f"{d}/config/passwd", render_passwd(b).encode(), UID, GID, 0o600)
    c = inspect(name)
    if c is None or changed or c["Config"]["Labels"].get("maqiatto.spec") != spec(b)[2]:
        run(b, d)
        log(f"{name}: {'started' if c is None else 'restarted with new settings'}")
        return check_running(name)
    if not c["State"]["Running"]:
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


def load():
    out = sql("SELECT JSON_OBJECT('id', b.id, 'state', b.state, 'max_conn', b.max_conn, 'mem_mb', b.mem_mb, "
              "'version', b.version, 'applied_version', b.applied_version, 'applied_state', b.applied_state, "
              "'apply_error', b.apply_error, 'users', (SELECT JSON_ARRAYAGG(JSON_ARRAY(u.username, u.pw_hash)) "
              "FROM broker_users u WHERE u.broker_id = b.id)) FROM brokers b ORDER BY b.id")
    rows = []
    for line in out.splitlines():
        if line.strip():
            b = json.loads(line)
            users = b.get("users") or []
            b["users"] = [tuple(u) for u in (json.loads(users) if isinstance(users, str) else users)]
            rows.append(b)
    return rows


def apply():
    rows = load()
    ip = env_file(f"{ROOT}/tenants/{CERT_TENANT}/tenant.env")["BIND_IP"]
    certs = {}
    for fname in ("fullchain.pem", "privkey.pem"):
        with open(f"{ROOT}/tenants/{CERT_TENANT}/certs/{fname}", "rb") as f:
            certs[fname] = f.read()
    os.makedirs(BASE, exist_ok=True)
    updates = []
    for b in rows:
        try:
            state, err = {"active": lambda: apply_active(b, ip, certs), "stopped": lambda: apply_stopped(b),
                          "deleted": lambda: apply_deleted(b)}[b["state"]]()
        except Exception as exc:  # one broker's problem must not block the others
            state, err = "error", str(exc)[:300]
        if err and err != b["apply_error"]:
            log(f"mqc-{b['id']}: ERROR {err}")
        if state == "deleted":
            updates.append(f"DELETE FROM broker_users WHERE broker_id={int(b['id'])}; DELETE FROM brokers "
                           f"WHERE id={int(b['id'])} AND state='deleted' AND version={int(b['version'])};")
        elif (state, b["version"], err) != (b["applied_state"], b["applied_version"], b["apply_error"]):
            updates.append(f"UPDATE brokers SET applied_state={sq(state)}, applied_version={int(b['version'])}, "
                           f"applied_at=UTC_TIMESTAMP(), apply_error={sq(err)} WHERE id={int(b['id'])};")
    # Containers whose broker no longer exists in the database (its data directory is kept).
    known = {str(b["id"]) for b in rows}
    listed = docker("ps", "-a", "--filter", "label=maqiatto.broker", "--format", '{{.Label "maqiatto.broker"}}')
    for bid in listed.stdout.split():
        if bid not in known:
            docker("rm", "-f", f"mqc-{bid}")
            log(f"mqc-{bid}: removed (no longer in the database; data kept in {BASE}/{bid})")
    if updates:
        sql(" ".join(updates))


def status():
    rows = load()
    print(f"{'#':>4}  {'ports':<11}  {'wanted':<8} {'applied':<16} {'container':<10} logins")
    for b in rows:
        c = inspect(f"mqc-{b['id']}")
        cstate = "-" if c is None else ("running" if c["State"]["Running"] else c["State"]["Status"])
        p = ports(b["id"])
        applied = f"{b['applied_state']} v{b['applied_version']}/{b['version']}"
        print(f"{b['id']:>4}  {p[0]}-{p[3]}  {b['state']:<8} {applied:<16} {cstate:<10} {len(b['users'])}")
        if b["apply_error"]:
            print(f"      error: {b['apply_error']}")
    if not rows:
        print("no private brokers")


if __name__ == "__main__":
    status() if "--status" in sys.argv else apply()
