#!/usr/bin/env python3
"""Dedicated servers (docs/independence.md), host side. Run as root by `maqctl servers ...`.

The control service records what patrons asked for (maqiatto_control.servers, with their broker's
logins, topic permissions and bridges). This script turns a record into everything a server needs:

    <root>/servers/<id>/mosquitto.conf   the broker's config (listeners, limits, bridges)
    <root>/servers/<id>/passwd           logins ($7$ hashes, as stored by the control service)
    <root>/servers/<id>/acl              topic permissions per login
    <root>/servers/<id>/Caddyfile        <name>.d.maqiatto.com: certificate, Secure WebSocket on 443
    <root>/servers/<id>/user-data.sh     launch script: installs mosquitto and Caddy and writes the files above
    <root>/servers/<id>/aws-steps.sh     the AWS commands that create the server (not run by this script)
    <root>/servers/<id>/aws-stop.sh      ... that stop it (wanted state 'stopped')
    <root>/servers/<id>/aws-delete.sh    ... that take a final snapshot and delete it (wanted state 'deleted')

Commands:
    servers.py <root> plan [id]     write the files above and print a summary (no secrets, no AWS calls)
    servers.py <root> apply         create, change, move, stop, delete and restore the servers on AWS
                                    (only while SERVERS_AUTOMATED is true; cron through `maqctl servers-apply`)
    servers.py <root> apply --test FILE   the same with rows from a JSON file, results written back to it

The files hold password hashes and bridge passwords, so the folder is root-only (0700).
Everything the control service checked is checked again here before it is written.
"""
import base64
import datetime
import ipaddress
import json
import os
import re
import shutil
import smtplib
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from email.message import EmailMessage

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import brokers as hb  # noqa: E402  (scripts/brokers.py: SQL access and the bridge config)

ROOT = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(HERE, "..")
hb.ROOT = ROOT
BASE = os.path.join(ROOT, "servers")
SERVER_DOMAIN = "d.maqiatto.com"   # same as SERVER_DOMAIN in control/control/config.py (a Route 53 zone)
HOST_IP = "52.1.233.201"          # this host: SSH to the servers only from here (same as PRIVATE_PUBLIC_IP)
REGION_RE = re.compile(r"^[a-z]{2}-[a-z]+-\d$")
SIZES = {"nano_3_0", "micro_3_0", "small_3_0"}      # same as control/control/servers.py SIZES
FIXED_PORTS = {22, 80, 443}
ACCESS = {"read", "write", "readwrite"}
WS_LOCAL = 9001                    # Caddy passes Secure WebSocket on 443 to this local listener
CERT_DIR = "/etc/mosquitto/certs"
BLUEPRINT = "ubuntu_24_04"


def load():
    out = hb.sql(
        "SELECT JSON_OBJECT('id', s.id, 'broker_id', s.broker_id, 'state', s.state, 'region', s.region, "
        "'size', s.size, 'mqtt', s.mqtt_port, 'mqtts', s.mqtts_port, 'ws', s.ws_port, 'wss', s.wss_port, "
        "'allow', s.allow_from, 'snapshot_hour', s.snapshot_hour, 'message_mb', s.message_mb, "
        "'queued', s.queued_messages, 'retain', s.retain, 'version', s.version, "
        "'applied_version', s.applied_version, 'applied_state', s.applied_state, "
        "'applied_region', s.applied_region, 'public_ip', s.public_ip, 'name', b.name, "
        "'keep_snapshot_until', s.keep_snapshot_until, "
        "'users', (SELECT JSON_ARRAYAGG(JSON_ARRAY(u.username, u.pw_hash, u.topics)) FROM broker_users u "
        "WHERE u.broker_id = b.id)) FROM servers s JOIN brokers b ON b.id = s.broker_id ORDER BY s.id")
    rows = []
    bridges = {b["id"]: b["bridges"] for b in hb.load()}
    for line in out.splitlines():
        if line.strip():
            s = json.loads(line)
            users = s.get("users") or []
            s["users"] = [tuple(u) for u in (json.loads(users) if isinstance(users, str) else users)]
            s["bridges"] = bridges.get(s["broker_id"], [])
            rows.append(s)
    return rows


def check(s):
    """-> list of problems; the server isn't planned while there are any."""
    bad = []
    if not REGION_RE.match(s["region"] or ""):
        bad.append(f"region {s['region']!r}")
    if s["size"] not in SIZES:
        bad.append(f"size {s['size']!r}")
    if not s["name"] or not hb.NAME_RE.match(s["name"]):
        bad.append("no own name")
    seen = set()
    for k in ("mqtt", "mqtts", "ws", "wss"):
        p = s[k]
        if p is None:
            continue
        if not 1024 <= int(p) <= 65535 or int(p) in FIXED_PORTS or int(p) in seen or int(p) == WS_LOCAL:
            bad.append(f"{k} port {p}")
        seen.add(int(p))
    for net in allow(s):
        try:
            if not ipaddress.ip_network(net).is_global:
                bad.append(f"allow {net}")
        except ValueError:
            bad.append(f"allow {net!r}")
    names = set()
    for u in s["users"]:
        if not hb.LOGIN_RE.match(u[0]) or not hb.HASH_RE.match(u[1]) or u[0] in names:
            bad.append(f"login {u[0]!r}")               # a name twice stops mosquitto from starting
        names.add(u[0])
    return bad


def allow(s):
    return [x for x in (s["allow"] or "").split(",") if x]


def render_conf(s, bridges=True):
    tls = f"certfile {CERT_DIR}/fullchain.pem\nkeyfile {CERT_DIR}/privkey.pem\n"
    listeners = []
    for key, extra in (("mqtt", ""), ("mqtts", tls), ("ws", "protocol websockets\n"),
                       ("wss", "protocol websockets\n" + tls)):
        if s[key] is not None:
            listeners.append(f"listener {int(s[key])}\n{extra}")
    bridges = "".join(hb.render_bridge({"id": s["broker_id"]}, br) for br in s["bridges"]
                      if hb.valid_bridge(br)) if bridges else ""
    bridges = bridges.replace("/mosquitto/config/", "/etc/mosquitto/")
    return (f"# MaQiaTTo dedicated server {s['id']} ({s['name']}.{SERVER_DOMAIN}). Written by scripts/servers.py from\n"
            f"# the control database; changes here are overwritten.\n"
            f"per_listener_settings false\nallow_anonymous false\n"
            f"password_file /etc/mosquitto/passwd\nacl_file /etc/mosquitto/acl\n\n"
            + "".join(listeners)
            + f"# Secure WebSocket on 443 arrives through Caddy\nlistener {WS_LOCAL} 127.0.0.1\nprotocol websockets\n\n"
            f"max_packet_size {int(s['message_mb']) * 1024 * 1024}\nmax_queued_messages {int(s['queued'])}\n"
            f"retain_available {'true' if s['retain'] else 'false'}\n"
            f"persistence true\npersistence_location /var/lib/mosquitto/\nautosave_interval 300\n"
            f"persistent_client_expiration 14d\n\n"
            f"log_dest syslog\nlog_type error\nlog_type warning\nlog_type notice\nconnection_messages false\n"
            + bridges)


def render_passwd(s):
    return "".join(f"{u}:{h}\n" for u, h, _ in s["users"])


def render_acl(s):
    out = ["# Topic permissions per login. Written by scripts/servers.py.\n"]
    for user, _, topics in s["users"]:
        rules = json.loads(topics) if isinstance(topics, str) and topics else (topics or None)
        out.append(f"\nuser {user}\n")
        if not rules:
            out.append("topic readwrite #\n")
            continue
        for r in rules:
            if r.get("access") in ACCESS and hb.TOPIC_TEXT_RE.match(r.get("topic") or ""):
                out.append(f"topic {r['access']} {r['topic']}\n")
    return "".join(out)


def render_caddy(s):
    # RSA like the main host (core/Caddyfile): its chain ends at ISRG Root X1, which devices trust.
    # Caddy's default ECDSA certificate chains through newer roots that many clients lack.
    return ("{\n\tkey_type rsa2048\n}\n\n"
            f"{s['name']}.{SERVER_DOMAIN} {{\n"
            f"\treverse_proxy 127.0.0.1:{WS_LOCAL}\n"
            f"}}\n")


CADDY_CERTS = "/var/lib/caddy/.local/share/caddy/certificates/acme-v02.api.letsencrypt.org-directory"
CERTSYNC = f"""#!/bin/sh
# Copy Caddy's certificate for this server's name to mosquitto and reload it when it changed.
set -e
NAME="$1"
SRC="{CADDY_CERTS}/$NAME"
[ -f "$SRC/$NAME.crt" ] || exit 0
install -d -m 0750 -o root -g mosquitto /etc/mosquitto/certs
if ! cmp -s "$SRC/$NAME.crt" /etc/mosquitto/certs/fullchain.pem; then
  install -m 0640 -o root -g mosquitto "$SRC/$NAME.crt" /etc/mosquitto/certs/fullchain.pem
  install -m 0640 -o root -g mosquitto "$SRC/$NAME.key" /etc/mosquitto/certs/privkey.pem
  systemctl restart mosquitto
fi
systemctl is-active -q mosquitto || systemctl start mosquitto
"""


def render_user_data(s, files, bridges=True):
    """Launch script for Ubuntu 24.04. Lightsail runs user data as a shell script (it puts its own
    script in front, so #cloud-config is not read, and the whole runs under /bin/sh: no bash here):
    swap, mosquitto (PPA), Caddy (its apt repository), the files; mosquitto gets Caddy's certificate
    as soon as it is issued, and a 5-minute timer hands it over again after renewals. No Docker: 512 MB is
    too small for it. Safe to run again (a server restored from a snapshot runs it once more).
    Files travel base64-encoded, so nothing in them can end a here-document, and nothing is echoed
    to the server's cloud-init log."""
    fqdn = f"{s['name']}.{SERVER_DOMAIN}"
    put = []

    def block(path, content, mode, group="root"):
        data = base64.b64encode(content.encode()).decode()
        put.append(f"install -d -m 0755 \"$(dirname {path})\"\n"
                   f"echo '{data}' | base64 -d > {path}.new\n"
                   f"chown root:{group} {path}.new && chmod {mode} {path}.new && mv {path}.new {path}\n")

    block("/etc/mosquitto/mosquitto.conf", files["mosquitto.conf"], "0640", "mosquitto")
    block("/etc/mosquitto/passwd", files["passwd"], "0640", "mosquitto")
    block("/etc/mosquitto/acl", files["acl"], "0640", "mosquitto")
    block("/etc/caddy/Caddyfile", files["Caddyfile"], "0644")
    block("/usr/local/sbin/maqiatto-certsync", CERTSYNC, "0755")
    block("/etc/systemd/system/maqiatto-certsync.service",
          f"[Unit]\nDescription=Copy the certificate to mosquitto\n[Service]\nType=oneshot\n"
          f"ExecStart=/usr/local/sbin/maqiatto-certsync {fqdn}\n", "0644")
    block("/etc/systemd/system/maqiatto-certsync.timer",
          "[Unit]\nDescription=Copy the certificate to mosquitto\n[Timer]\nOnBootSec=1min\n"
          "OnUnitActiveSec=5min\n[Install]\nWantedBy=timers.target\n", "0644")
    for br in (s["bridges"] if bridges else []):
        for kind in ("ca", "cert", "key"):
            if br.get(kind) and hb.valid_bridge(br):
                block(f"/etc/mosquitto/bridges/b{int(br['id'])}/{kind}.pem", br[kind], "0640", "mosquitto")
    return ("#!/bin/sh\n"
            f"# MaQiaTTo dedicated server {s['id']} ({fqdn}), version {s['version']}\n"
            "set -eu\nexport DEBIAN_FRONTEND=noninteractive\n"
            "# Lightsail's own part registers its SSH certificate authority, then restarts sshd.service,\n"
            "# which Ubuntu 24.04 calls ssh.service: restart it here, or Lightsail's SSH logins are refused.\n"
            "systemctl try-restart ssh.service || true\n"
            "if [ ! -f /swapfile ]; then\n"
            "  fallocate -l 1G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null\n"
            "  echo '/swapfile none swap sw 0 0' >> /etc/fstab\nfi\n"
            "swapon /swapfile 2>/dev/null || true\n"
            "apt-get -o DPkg::Lock::Timeout=600 update -q\n"
            "apt-get -o DPkg::Lock::Timeout=600 install -y -q debian-keyring debian-archive-keyring apt-transport-https curl gnupg "
            "unattended-upgrades software-properties-common\n"
            "add-apt-repository -y ppa:mosquitto-dev/mosquitto-ppa\n"
            "curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor --yes -o "
            "/usr/share/keyrings/caddy-stable-archive-keyring.gpg\n"
            "curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt -o "
            "/etc/apt/sources.list.d/caddy-stable.list\n"
            "apt-get -o DPkg::Lock::Timeout=600 update -q\n"
            "apt-get -o DPkg::Lock::Timeout=600 install -y -q -o Dpkg::Options::=--force-confold mosquitto caddy\n"
            "systemctl stop mosquitto\n"
            + "".join(put) +
            "systemctl daemon-reload\n"
            "systemctl enable mosquitto caddy\n"
            "# Caddy asks Let's Encrypt for the certificate as soon as it starts, and each failed try makes\n"
            "# it wait longer before the next. So first wait (at most 10 minutes) until the name points here.\n"
            "for i in $(seq 120); do\n"
            "  ME=$(curl -s --max-time 5 https://checkip.amazonaws.com || true)\n"
            f"  [ -n \"$ME\" ] && getent ahostsv4 {fqdn} | grep -qw \"$ME\" && break\n"
            "  sleep 5\ndone\n"
            "systemctl restart caddy\n"
            "# mosquitto starts once it has the certificate: hand it over as soon as Caddy has it (the timer\n"
            "# does it after renewals, and here if this takes longer than 5 minutes).\n"
            f"for i in $(seq 60); do [ -f {CADDY_CERTS}/{fqdn}/{fqdn}.crt ] && break; sleep 5; done\n"
            f"/usr/local/sbin/maqiatto-certsync {fqdn} || true\n"
            "systemctl enable --now maqiatto-certsync.timer\n"
            "echo 'maqiatto: setup done'\n")


def port_infos(s):
    """The Lightsail firewall: 80 from anywhere (certificates), 22 from this host only, 443 and the
    patron's listeners from their allowed addresses (anyone if none). This host can always reach the
    listeners too, for the health checks."""
    nets = allow(s)
    v4 = [n for n in nets if ":" not in n]
    v6 = [n for n in nets if ":" in n]
    if nets:
        v4 = v4 + [f"{HOST_IP}/32"] if f"{HOST_IP}/32" not in v4 else v4
    else:
        v4, v6 = ["0.0.0.0/0"], ["::/0"]

    def port(p, cidrs=v4, ipv6=v6):
        return {"fromPort": p, "toPort": p, "protocol": "tcp", "cidrs": cidrs, "ipv6Cidrs": ipv6}

    ports = [port(80, ["0.0.0.0/0"], ["::/0"]), port(443), port(22, [f"{HOST_IP}/32"], [])]
    return ports + [port(int(s[k])) for k in ("mqtt", "mqtts", "ws", "wss") if s[k] is not None]


def render_aws_steps(s):
    """The AWS CLI commands that create this server, for doing it by hand (`apply` does the same itself)."""
    name, region = f"maqiatto-s{int(s['id'])}", s["region"]
    ports = port_infos(s)
    fqdn = f"{s['name']}.{SERVER_DOMAIN}"
    change = {"Changes": [{"Action": "UPSERT", "ResourceRecordSet": {
        "Name": fqdn, "Type": "A", "TTL": 60, "ResourceRecords": [{"Value": "IPADDR"}]}}]}
    snapshot = {"addOnType": "AutoSnapshot",
                "autoSnapshotAddOnRequest": {"snapshotTimeOfDay": f"{int(s['snapshot_hour']):02d}:00"}}
    restore = (s["state"] == "active" and s["applied_state"] == "deleted" and s.get("keep_snapshot_until")
               and s.get("applied_region"))
    if restore:
        region = s["applied_region"]          # the final snapshot is there; the launch script rewrites the config
        create = (f"aws lightsail create-instances-from-snapshot --region $R --instance-names $N --availability-zone "
                  f"${{R}}a --instance-snapshot-name $N-final --bundle-id {s['size']} --user-data file://user-data.sh "
                  f"--tags key=maqiatto,value=independence key=server,value={int(s['id'])}\n")
    else:
        create = (f"aws lightsail create-instances --region $R --instance-names $N --availability-zone ${{R}}a "
                  f"--blueprint-id {BLUEPRINT} --bundle-id {s['size']} --user-data file://user-data.sh "
                  f"--tags key=maqiatto,value=independence key=server,value={int(s['id'])}\n")
    return (f"#!/bin/sh\n# Dedicated server {s['id']} ({fqdn}) in {region}"
            + (f", restored from its final snapshot {name}-final" if restore else "")
            + ". Review, then run step by step.\n"
            f"# Needs: the AWS role (docs/aws/servers-role-policy.json) and ZONE_ID ({SERVER_DOMAIN} on Route 53).\nset -e\n"
            f"R={region}\nN={name}\n"
            "# The address and its DNS name first: the name points to the server before it boots, so its\n"
            "# certificate is issued at the first try.\n"
            f"aws lightsail allocate-static-ip --region $R --static-ip-name $N-ip\n"
            f"aws lightsail tag-resource --region $R --resource-name $N-ip --tags key=maqiatto,value=independence\n"
            f"IP=$(aws lightsail get-static-ip --region $R --static-ip-name $N-ip --query staticIp.ipAddress --output text)\n"
            f"CHANGE='{json.dumps(change)}'\n"
            f"aws route53 change-resource-record-sets --hosted-zone-id \"$ZONE_ID\" --change-batch "
            f"\"$(printf '%s' \"$CHANGE\" | sed \"s/IPADDR/$IP/\")\"\n"
            + create +
            f"until [ \"$(aws lightsail get-instance-state --region $R --instance-name $N --query state.name "
            f"--output text)\" = running ]; do sleep 5; done\n"
            f"aws lightsail attach-static-ip --region $R --static-ip-name $N-ip --instance-name $N\n"
            f"aws lightsail put-instance-public-ports --region $R --instance-name $N --port-infos "
            f"'{json.dumps(ports)}'\n"
            f"aws lightsail enable-add-on --region $R --resource-name $N --add-on-request "
            f"'{json.dumps(snapshot)}'\n"
            f"echo \"Server $N: $IP. Then record it on the admin page (state running, IP $IP).\"\n")


def _record_change(action):
    """Route 53 change for this server's A record; the current value is read first (DELETE needs it)."""
    return ("IP=$(aws route53 list-resource-record-sets --hosted-zone-id \"$ZONE_ID\" --query "
            "\"ResourceRecordSets[?Name=='$FQDN.' && Type=='A'].ResourceRecords[0].Value\" --output text)\n"
            f"CHANGE='{json.dumps({'Changes': [{'Action': action, 'ResourceRecordSet': {'Name': 'FQDN', 'Type': 'A', 'TTL': 60, 'ResourceRecords': [{'Value': 'IPADDR'}]}}]})}'\n"
            "[ -n \"$IP\" ] && [ \"$IP\" != None ] && aws route53 change-resource-record-sets --hosted-zone-id \"$ZONE_ID\" "
            "--change-batch \"$(printf '%s' \"$CHANGE\" | sed \"s/IPADDR/$IP/; s/FQDN/$FQDN/\")\"\n")


def render_aws_stop(s):
    """Stop the server: its disk, static IP and DNS record stay, so Start brings it back as it was."""
    name, region = f"maqiatto-s{int(s['id'])}", s["applied_region"] or s["region"]
    return (f"#!/bin/sh\n# Stop dedicated server {s['id']} in {region}. Then record it on the admin page (stopped).\n"
            f"set -e\nR={region}\nN={name}\n"
            f"aws lightsail stop-instance --region $R --instance-name $N\n")


def render_aws_delete(s):
    """Final snapshot (kept until keep_snapshot_until), then the server, its static IP and its DNS record go.
    Lightsail deletes automatic snapshots with the server, so the final one is a manual snapshot."""
    name, region = f"maqiatto-s{int(s['id'])}", s["applied_region"] or s["region"]
    keep = str(s.get("keep_snapshot_until") or "")[:10] or "(30 days from today)"
    return (f"#!/bin/sh\n# Delete dedicated server {s['id']} in {region}, keeping a final snapshot until {keep}.\n"
            f"# Needs ZONE_ID (Route 53, {SERVER_DOMAIN}). Then record it on the admin page (deleted).\nset -e\n"
            f"R={region}\nN={name}\nFQDN={s['name']}.{SERVER_DOMAIN}\n"
            f"aws lightsail create-instance-snapshot --region $R --instance-name $N --instance-snapshot-name $N-final "
            f"--tags key=maqiatto,value=independence key=delete-after,value={keep if keep[:1].isdigit() else 'set-me'}\n"
            f"until [ \"$(aws lightsail get-instance-snapshot --region $R --instance-snapshot-name $N-final --query "
            f"instanceSnapshot.state --output text)\" = available ]; do sleep 15; done\n"
            f"aws lightsail delete-instance --region $R --instance-name $N --force-delete-add-ons\n"
            f"aws lightsail release-static-ip --region $R --static-ip-name $N-ip\n"
            + _record_change("DELETE")
            + f"echo \"Deleted $N. Delete snapshot $N-final after {keep}.\"\n")


def write(path, data, mode=0o600):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(data)
    os.chmod(path, mode)


def plan(only=None):
    rows = [s for s in load() if s["state"] != "deleted" or (s["applied_state"] not in (None, "deleted"))]
    if only is not None:
        rows = [s for s in rows if int(s["id"]) == only]
    if not rows:
        print("No dedicated servers to plan.")
        return 0
    os.makedirs(BASE, mode=0o700, exist_ok=True)
    os.chmod(BASE, 0o700)
    for s in rows:
        head = (f"server {s['id']}: {s['name'] or '?'}.{SERVER_DOMAIN}, {s['region']}, {s['size']}, wanted "
                f"{s['state']}, exists {s['applied_state'] or 'nothing yet'} (v{s['applied_version']}/{s['version']})")
        problems = check(s)
        if problems:
            print(f"{head}\n  NOT PLANNED: {'; '.join(problems)}")
            continue
        d = os.path.join(BASE, str(int(s["id"])))
        files = {"mosquitto.conf": render_conf(s), "passwd": render_passwd(s), "acl": render_acl(s),
                 "Caddyfile": render_caddy(s)}
        files["user-data.sh"] = render_user_data(s, files)
        files["aws-steps.sh"] = render_aws_steps(s)
        if s["state"] == "stopped":
            files["aws-stop.sh"] = render_aws_stop(s)
        if s["state"] == "deleted":
            files["aws-delete.sh"] = render_aws_delete(s)
        for fname, data in files.items():
            write(os.path.join(d, fname), data, 0o700 if fname.endswith(".sh") else 0o600)
        listeners = ", ".join(f"{k} {s[k]}" for k in ("mqtt", "mqtts", "ws", "wss") if s[k] is not None)
        size = len(files["user-data.sh"].encode())
        print(f"{head}\n  listeners: {listeners or 'none'} + wss 443; from: {', '.join(allow(s)) or 'anyone'}; "
              f"snapshot {int(s['snapshot_hour']):02d}:00 UTC\n  logins {len(s['users'])}, bridges "
              f"{len(s['bridges'])}; files in {d}\n  user data {size} bytes"
              + (" (over Lightsail's 16 KB: copy the bridge certificates over SSH instead)" if size > 16000 else ""))
        todo = {"stopped": "aws-stop.sh", "deleted": "aws-delete.sh"}.get(s["state"])
        if todo and s["applied_state"] not in (None, s["state"]):
            print(f"  to do: {todo}")
    return 0


# ---------- apply: creates, changes, moves, stops and deletes the servers on AWS

ZONE_ID = "Z079148538MIWQ44VCM1H"   # the Route 53 zone of SERVER_DOMAIN (docs/aws/servers-role-policy.json)
MAX_SERVERS = 10                     # never more servers than this, whatever the database says
SETUP_MINUTES = 20                   # a new server that doesn't answer by then is reported as an error
RETRY_MINUTES = 5                    # a server whose last step failed is tried again after this
SNAPSHOT_HOURS = 3                   # a final snapshot not ready by then is reported as an error
ALERTS_PER_DAY = 30
USER_DATA_MAX = 16000                # Lightsail's limit is 16 KB
STATE_FILE = os.path.join(BASE, "state.json")   # between runs: last errors, alerts sent, regions used
AWS_CLI = shutil.which("aws") or "/snap/bin/aws"
TEST = None                          # apply --test FILE: rows from FILE, results written back to it


class AwsError(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def aws(*args, region=None, timeout=180):
    cmd = [AWS_CLI, *args, "--output", "json"] + (["--region", region] if region else [])
    r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout)
    if r.returncode:
        err = r.stderr.strip()
        m = re.search(r"\((\w+)\) when calling", err)
        raise AwsError(m.group(1) if m else "Error", err[-400:])
    return json.loads(r.stdout) if r.stdout.strip() else {}


def aws_get(*args, region=None):
    """Like aws(), but None when the thing doesn't exist."""
    try:
        return aws(*args, region=region)
    except AwsError as exc:
        if exc.code in ("NotFoundException", "DoesNotExist"):
            return None
        raise


def tags(obj):
    return {t.get("key"): t.get("value") for t in obj.get("tags", [])}


def when(text):
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def instances(s, regions):
    """This server's Lightsail instances (tag server=<id>) in the given regions."""
    out = []
    for region in sorted(r for r in regions if r):
        token = None
        while True:
            r = aws("lightsail", "get-instances", *(["--page-token", token] if token else []), region=region)
            for i in r.get("instances", []):
                t = tags(i)
                if t.get("maqiatto") == "independence" and t.get("server") == str(int(s["id"])):
                    out.append({"name": i["name"], "region": region, "state": i["state"]["name"],
                                "bundle": i["bundleId"], "ip": i.get("publicIpAddress"),
                                "static": bool(i.get("isStaticIp")), "created": when(i["createdAt"]),
                                "addons": i.get("addOns") or []})
            token = r.get("nextPageToken")
            if not token:
                break
    return out


def snapshots(s, region):
    """Final snapshots of this server in a region, newest first."""
    out = []
    for snap in aws("lightsail", "get-instance-snapshots", region=region).get("instanceSnapshots", []):
        t = tags(snap)
        if t.get("maqiatto") == "independence" and t.get("server") == str(int(s["id"])) and t.get("kind") == "final":
            out.append({"name": snap["name"], "state": snap["state"], "created": when(snap["createdAt"]),
                        "region": region})
    return sorted(out, key=lambda x: x["created"], reverse=True)


def static_ip(name, region):
    r = aws_get("lightsail", "get-static-ip", "--static-ip-name", name, region=region)
    return r["staticIp"] if r else None


def release_ip(name, region):
    if static_ip(name, region):
        aws("lightsail", "release-static-ip", "--static-ip-name", name, region=region)


def dns_get(fqdn):
    r = aws("route53", "list-resource-record-sets", "--hosted-zone-id", ZONE_ID, "--start-record-name", fqdn,
            "--start-record-type", "A", "--max-items", "1")
    for rr in r.get("ResourceRecordSets", []):
        if rr["Name"].rstrip(".") == fqdn and rr["Type"] == "A":
            return rr["ResourceRecords"][0]["Value"]
    return None


def dns_change(fqdn, ip, action="UPSERT"):
    batch = {"Changes": [{"Action": action, "ResourceRecordSet": {
        "Name": fqdn, "Type": "A", "TTL": 60, "ResourceRecords": [{"Value": ip}]}}]}
    aws("route53", "change-resource-record-sets", "--hosted-zone-id", ZONE_ID, "--change-batch", json.dumps(batch))


def health(s, ip):
    """-> problems seen from this host: every listener answers, and the certificate is valid on 443 and
    on MQTT over TLS."""
    fqdn = f"{s['name']}.{SERVER_DOMAIN}"
    bad = []
    for k in ("mqtt", "ws"):
        if s[k] is not None:
            try:
                socket.create_connection((ip, int(s[k])), timeout=5).close()
            except OSError as exc:
                bad.append(f"{k} port {s[k]}: {type(exc).__name__}")
    for k, p in (("wss 443", 443), ("mqtts", s["mqtts"]), ("wss", s["wss"])):
        if p is None:
            continue
        try:
            with socket.create_connection((ip, int(p)), timeout=5) as sock:
                with ssl.create_default_context().wrap_socket(sock, server_hostname=fqdn):
                    pass
        except (OSError, ssl.SSLError) as exc:
            bad.append(f"{k} port {p}: {type(exc).__name__}: {str(exc)[:80]}")
    return bad


def ssh(s, inst, script, timeout=300):
    """Run `script` as root on the server, with a short-lived login from Lightsail (no key stored)."""
    d = tempfile.mkdtemp(prefix="maqiatto-ssh-")
    try:
        a = aws("lightsail", "get-instance-access-details", "--instance-name", inst["name"], "--protocol", "ssh",
                region=inst["region"])["accessDetails"]
        key = os.path.join(d, "key")
        write(key, a["privateKey"])
        write(key + "-cert.pub", a["certKey"])
        known = os.path.join(BASE, str(int(s["id"])), f"known_hosts-{inst['name']}-{int(inst['created'].timestamp())}")
        os.makedirs(os.path.dirname(known), mode=0o700, exist_ok=True)
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
                            "-o", f"UserKnownHostsFile={known}", "-o", "ConnectTimeout=15", "-o", "LogLevel=ERROR",
                            "-i", key, f"{a['username']}@{a['ipAddress']}", "sudo sh -s"],
                           input=script, capture_output=True, text=True, timeout=timeout)
        if r.returncode:
            raise RuntimeError(f"ssh to {inst['name']}: {(r.stderr or r.stdout).strip()[-300:]}")
        return r.stdout
    finally:
        shutil.rmtree(d, ignore_errors=True)


def render_push(s):
    """Shell script that brings a running server's broker settings up to date: logins and topics with a
    reload, listeners and bridges with a restart (clients reconnect). It starts a broker that is down, and
    if mosquitto will not run with the new files it puts the previous ones back and fails with the reason."""
    def put(path, content, mode, group):
        data = base64.b64encode(content.encode()).decode()
        return (f"install -d -m 0755 \"$(dirname {path})\"\n"
                f"echo '{data}' | base64 -d > {path}.new\n"
                f"chown root:{group} {path}.new && chmod {mode} {path}.new\n"
                f"if cmp -s {path}.new {path}; then rm -f {path}.new; else cp -p {path} {path}.prev 2>/dev/null || true; "
                f"mv {path}.new {path}; CHANGED=\"$CHANGED {path}\"; ")
    out = ["set -eu\nRESTART=\nRELOAD=\nCHANGED=\n",
           put("/etc/mosquitto/mosquitto.conf", render_conf(s), "0640", "mosquitto") + "RESTART=1; fi\n",
           put("/etc/mosquitto/passwd", render_passwd(s), "0640", "mosquitto") + "RELOAD=1; fi\n",
           put("/etc/mosquitto/acl", render_acl(s), "0640", "mosquitto") + "RELOAD=1; fi\n"]
    for br in s["bridges"]:
        for kind in ("ca", "cert", "key"):
            if br.get(kind) and hb.valid_bridge(br):
                out.append(put(f"/etc/mosquitto/bridges/b{int(br['id'])}/{kind}.pem", br[kind], "0640", "mosquitto")
                           + "RESTART=1; fi\n")
    out.append("systemctl is-active -q mosquitto || RESTART=1\n"
               "if [ -n \"$RESTART\" ]; then systemctl reset-failed mosquitto || true; systemctl restart mosquitto || true\n"
               "elif [ -n \"$RELOAD\" ]; then systemctl reload mosquitto || systemctl restart mosquitto || true; fi\n"
               "sleep 2\n"
               "if ! systemctl is-active -q mosquitto; then\n"
               "  WHY=$(journalctl -u mosquitto -n 30 --no-pager -o cat | grep -i error | tail -n 1)\n"
               "  for f in $CHANGED; do if [ -f $f.prev ]; then mv $f.prev $f; else rm -f $f; fi; done\n"
               "  systemctl reset-failed mosquitto || true; systemctl restart mosquitto || true\n"
               "  echo \"mosquitto refused the new settings, the previous ones are back: $WHY\" >&2; exit 1\n"
               "fi\n"
               "for f in $CHANGED; do rm -f $f.prev; done\n"
               "echo \"pushed restart=${RESTART:-0} reload=${RELOAD:-0}\"\n")
    return "".join(out)


def migrate_data(s, old, new):
    """A move: the broker's stored data (retained messages, sessions) goes from the old server to the
    new one. The old broker stops first, so its clients reconnect, now to the new address."""
    got = ssh(s, old, "set -eu\nsystemctl stop mosquitto\nF=/var/lib/mosquitto/mosquitto.db\n"
                      "if [ -f $F ]; then base64 -w0 $F; fi\n")
    data = got.strip()
    if not data:
        return "no stored data to move"
    if not re.fullmatch(r"[A-Za-z0-9+/=]+", data):
        raise RuntimeError("stored data from the old server is not base64")
    ssh(s, new, "set -eu\nsystemctl stop mosquitto\nF=/var/lib/mosquitto/mosquitto.db\n"
                f"base64 -d > $F.new <<'EOF'\n{data}\nEOF\n"
                "chown mosquitto:mosquitto $F.new && chmod 0600 $F.new && mv $F.new $F\nsystemctl start mosquitto\n")
    return f"moved {len(data) * 3 // 4} bytes of stored data"


def create(s, name, region, snapshot=None):
    """Static IP and DNS name first (the certificate then comes at the first try), then the server."""
    fqdn = f"{s['name']}.{SERVER_DOMAIN}"
    ipname = f"{name}-ip"
    if not static_ip(ipname, region):
        aws("lightsail", "allocate-static-ip", "--static-ip-name", ipname, region=region)
        aws("lightsail", "tag-resource", "--resource-name", ipname, "--tags",
            "key=maqiatto,value=independence", f"key=server,value={int(s['id'])}", region=region)
    ip = static_ip(ipname, region)["ipAddress"]
    if dns_get(fqdn) != ip:
        dns_change(fqdn, ip)
    files = {"mosquitto.conf": render_conf(s), "passwd": render_passwd(s), "acl": render_acl(s),
             "Caddyfile": render_caddy(s)}
    data = render_user_data(s, files)
    if len(data.encode()) > USER_DATA_MAX:         # bridge certificates: pushed over SSH once it runs
        files["mosquitto.conf"] = render_conf(s, bridges=False)
        data = render_user_data(s, files, bridges=False)
    path = os.path.join(BASE, str(int(s["id"])), "user-data.sh")
    write(path, data, 0o700)
    common = ["--instance-names", name, "--availability-zone", f"{region}a", "--bundle-id", s["size"],
              "--user-data", f"file://{path}", "--tags", "key=maqiatto,value=independence",
              f"key=server,value={int(s['id'])}"]
    if snapshot:
        aws("lightsail", "create-instances-from-snapshot", "--instance-snapshot-name", snapshot, *common, region=region)
    else:
        aws("lightsail", "create-instances", "--blueprint-id", BLUEPRINT, *common, region=region)
    return ip


def finish_setup(s, inst):
    """Firewall and daily snapshots: after the server runs, and again after each change. Lightsail
    refuses to enable the snapshots again at the same time, so that is asked only when it differs."""
    aws("lightsail", "put-instance-public-ports", "--instance-name", inst["name"], "--port-infos",
        json.dumps(port_infos(s)), region=inst["region"])
    hour = f"{int(s['snapshot_hour']):02d}:00"
    now_on = [a for a in inst["addons"] if a.get("name") == "AutoSnapshot" and a.get("status") in ("Enabled", "Enabling")]
    if not now_on or now_on[0].get("snapshotTimeOfDay") != hour:
        aws("lightsail", "enable-add-on", "--resource-name", inst["name"], "--add-on-request", json.dumps(
            {"addOnType": "AutoSnapshot", "autoSnapshotAddOnRequest": {"snapshotTimeOfDay": hour}}),
            region=inst["region"])


class Result:
    """What one run found and did for a server: the applied_* values to record, and a note for the log."""
    def __init__(self, state, error=None, note=None, running=False, ip=None, done=None):
        self.state, self.error, self.note, self.running, self.ip, self.done = state, error, note, running, ip, done


def apply_deleted(s, found, fqdn):
    if not found:
        regions = {s.get("applied_region"), s["region"]}
        for region in filter(None, regions):
            for ipn in aws("lightsail", "get-static-ips", region=region).get("staticIps", []):
                if re.fullmatch(rf"maqiatto-s{int(s['id'])}(-v\d+)?-ip", ipn["name"]):
                    aws("lightsail", "release-static-ip", "--static-ip-name", ipn["name"], region=region)
        ip = dns_get(fqdn)
        if ip:
            dns_change(fqdn, ip, "DELETE")
        return Result("deleted", done="deleted" if s["applied_state"] not in (None, "deleted") else None)
    keep = str(s.get("keep_snapshot_until") or (now() + datetime.timedelta(days=30)).date())[:10]
    notes = []
    for inst in found:
        snap = f"{inst['name']}-final-v{int(s['version'])}"
        info = aws_get("lightsail", "get-instance-snapshot", "--instance-snapshot-name", snap, region=inst["region"])
        if info is None:
            aws("lightsail", "create-instance-snapshot", "--instance-name", inst["name"], "--instance-snapshot-name", snap,
                "--tags", "key=maqiatto,value=independence", f"key=server,value={int(s['id'])}", "key=kind,value=final",
                f"key=delete-after,value={keep}", region=inst["region"])
            notes.append(f"final snapshot {snap} started")
            continue
        state = info["instanceSnapshot"]["state"]
        if state == "error":
            raise RuntimeError(f"final snapshot {snap} failed; the server is kept")
        if state != "available":
            if now() - when(info["instanceSnapshot"]["createdAt"]) > datetime.timedelta(hours=SNAPSHOT_HOURS):
                raise RuntimeError(f"final snapshot {snap} still {state} after {SNAPSHOT_HOURS} hours")
            notes.append(f"final snapshot {snap} {state}")
            continue
        aws("lightsail", "delete-instance", "--instance-name", inst["name"], "--force-delete-add-ons",
            region=inst["region"])
        notes.append(f"deleted {inst['name']} (snapshot {snap} kept until {keep})")
    return Result("deleting", note="; ".join(notes))


def apply_stopped(s, found):
    inst = next((i for i in found if i["region"] == (s.get("applied_region") or s["region"])), None)
    if not inst:
        return Result("stopped")
    if inst["state"] == "running":
        aws("lightsail", "stop-instance", "--instance-name", inst["name"], region=inst["region"])
        return Result(s["applied_state"], note=f"stopping {inst['name']}")
    if inst["state"] == "stopped":
        return Result("stopped", done="stopped" if s["applied_state"] != "stopped" else None)
    return Result(s["applied_state"], note=f"{inst['name']} is {inst['state']}")


def apply_active(s, found, fqdn, mem):
    sid = int(s["id"])
    target = [i for i in found if i["region"] == s["region"] and i["bundle"] == s["size"]]
    old = [i for i in found if i not in target]
    if len(target) > 1:
        raise RuntimeError(f"two servers match ({', '.join(i['name'] for i in target)}): sort it out by hand")
    if not target:
        restore = None
        if s["applied_state"] == "deleted" and not old and s.get("applied_region"):
            snaps = [x for x in snapshots(s, s["applied_region"]) if x["state"] == "available"]
            restore = snaps[0] if snaps else None
        region = restore["region"] if restore else s["region"]
        taken = {i["name"] for i in found if i["region"] == region}
        name = f"maqiatto-s{sid}" if f"maqiatto-s{sid}" not in taken and not old else f"maqiatto-s{sid}-v{int(s['version'])}"
        ip = create(s, name, region, restore["name"] if restore else None)
        mem["restoring"] = restore["name"] if restore else None
        how = f"from snapshot {restore['name']}" if restore else "new"
        return Result("moving" if old else "creating", note=f"creating {name} in {region} ({how}), IP {ip}")
    inst = target[0]
    age = now() - inst["created"]
    if inst["state"] in ("pending", "starting", "rebooting", "stopping"):
        if age > datetime.timedelta(minutes=SETUP_MINUTES) and inst["state"] == "pending":
            raise RuntimeError(f"{inst['name']} still {inst['state']} after {SETUP_MINUTES} minutes")
        return Result(s["applied_state"] if s["applied_state"] in ("creating", "moving", "running") else "creating",
                      note=f"{inst['name']} is {inst['state']}")
    if inst["state"] == "stopped":
        aws("lightsail", "start-instance", "--instance-name", inst["name"], region=inst["region"])
        return Result(s["applied_state"], note=f"starting {inst['name']}")
    if inst["state"] != "running":
        raise RuntimeError(f"{inst['name']} is {inst['state']}")
    ipname = f"{inst['name']}-ip"
    sip = static_ip(ipname, inst["region"])
    if not sip:
        raise RuntimeError(f"static IP {ipname} is missing")
    if not sip.get("isAttached") or sip.get("attachedTo") != inst["name"]:
        aws("lightsail", "attach-static-ip", "--static-ip-name", ipname, "--instance-name", inst["name"],
            region=inst["region"])
    ip = sip["ipAddress"]
    if dns_get(fqdn) != ip:
        dns_change(fqdn, ip)
    key = f"{inst['name']}:{int(s['version'])}"
    if mem.get("setup") != key:                       # firewall and snapshots: once per server and change
        finish_setup(s, inst)
        mem["setup"] = key
    bad = health(s, ip)
    due = s["applied_version"] != s["version"] or s["applied_state"] != "running"
    worked = s["applied_state"] in ("running", "error") and not old
    if bad and not (worked and due):                  # a due push also starts a broker that is down
        if worked:                                    # it worked before: report, don't wait
            raise RuntimeError("not answering: " + "; ".join(bad))
        if age > datetime.timedelta(minutes=SETUP_MINUTES):
            raise RuntimeError(f"not answering {SETUP_MINUTES} minutes after it was created: " + "; ".join(bad))
        return Result(s["applied_state"] if s["applied_state"] in ("creating", "moving") else "creating",
                      note="waiting for it to answer: " + "; ".join(bad), ip=ip)
    if old:
        notes = []
        for o in old:
            if o["state"] == "running":
                try:
                    notes.append(migrate_data(s, o, inst))
                except Exception as exc:   # the move goes on; the stored data stays in the old server's snapshots
                    notes.append(f"stored data not moved: {str(exc)[:200]}")
            aws("lightsail", "delete-instance", "--instance-name", o["name"], "--force-delete-add-ons", region=o["region"])
            release_ip(f"{o['name']}-ip", o["region"])
            notes.append(f"deleted the old server {o['name']} in {o['region']}")
        return Result("moving", note="; ".join(notes), ip=ip)
    if due:
        out = ssh(s, inst, render_push(s)).strip().splitlines()
        bad = health(s, ip) if bad or "restart=1" in (out[-1] if out else "") else []
        if bad:
            time.sleep(5)
            bad = health(s, ip)
        if bad:
            raise RuntimeError("not answering after the settings changed: " + "; ".join(bad))
        restored = mem.pop("restoring", None)
        if restored:                                  # its final snapshot did its job
            aws_get("lightsail", "delete-instance-snapshot", "--instance-snapshot-name", restored, region=inst["region"])
        first = s["applied_state"] in (None, "creating", "moving", "deleted", "error")
        return Result("running", running=True, ip=ip, note=f"settings v{s['version']} applied ({out[-1] if out else ''})",
                      done=("restored" if restored else "moved" if s["applied_state"] == "moving" else "ready")
                      if first else None)
    return Result("running", running=True, ip=ip)


def record(s, res):
    """Write the result to the database (or the test file) when it differs from what is there."""
    new = {"applied_state": res.state, "apply_error": res.error}
    if res.ip:
        new["public_ip"] = res.ip
    if res.state == "deleted":
        new["public_ip"] = None
    if res.running:
        new.update({"applied_version": int(s["version"]), "applied_region": s["region"]})
    if all(s.get(k) == v for k, v in new.items()):
        return
    if TEST:
        s.update(new)
        if res.running:
            s["keep_snapshot_until"] = None
        return
    sets = [f"{k}={hb.sq(v)}" for k, v in new.items()] + ["applied_at=UTC_TIMESTAMP()"]
    if res.running:
        sets.append("keep_snapshot_until=NULL")
    hb.sql(f"UPDATE servers SET {', '.join(sets)} WHERE id={int(s['id'])}")


def alert(mem, subject, text):
    """Email the operator (ALERT_TO in control/secrets.env, through SES). A few a day at most."""
    day = now().strftime("%Y-%m-%d")
    sent = mem.setdefault("alerts", {})
    if sent.get("day") != day:
        sent.clear()
        sent["day"] = day
    if sent.get("n", 0) >= ALERTS_PER_DAY:
        return
    sent["n"] = sent.get("n", 0) + 1
    if TEST:
        hb.log(f"ALERT (test, not sent): {subject}")
        return
    try:
        env = hb.env_file(f"{ROOT}/control/secrets.env")
        to = env.get("ALERT_TO")
        if not to or not env.get("SES_SMTP_HOST"):
            return
        msg = EmailMessage()
        msg["Subject"] = f"MaQiaTTo servers: {subject}"
        msg["From"] = env.get("MAIL_FROM") or "MaQiaTTo <no-reply@maqiatto.com>"
        msg["To"] = to
        msg.set_content(text + "\n\nAdmin page: https://maqiatto.com/patreon/admin\n")
        with smtplib.SMTP(env["SES_SMTP_HOST"], int(env.get("SES_SMTP_PORT") or 587), timeout=30) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(env["SES_SMTP_USER"], env["SES_SMTP_PASS"])
            smtp.send_message(msg)
    except Exception as exc:  # an alert that can't be sent must not stop the servers' work
        hb.log(f"alert not sent: {type(exc).__name__}: {str(exc)[:200]}")


def cleanup_snapshots(mem):
    """Hourly: final snapshots past their delete-after date go (only ours: tag maqiatto=independence)."""
    if mem.get("cleanup_at", 0) > time.time() - 3600:
        return
    mem["cleanup_at"] = time.time()
    today = now().strftime("%Y-%m-%d")
    for region in sorted(set(mem.get("regions", []))):
        for snap in aws("lightsail", "get-instance-snapshots", region=region).get("instanceSnapshots", []):
            t = tags(snap)
            if (t.get("maqiatto") == "independence" and t.get("kind") == "final" and snap["state"] == "available"
                    and re.fullmatch(r"\d{4}-\d\d-\d\d", t.get("delete-after", "")) and t["delete-after"] < today):
                aws("lightsail", "delete-instance-snapshot", "--instance-snapshot-name", snap["name"], region=region)
                hb.log(f"deleted snapshot {snap['name']} in {region} (kept until {t['delete-after']})")


def automated():
    """SERVERS_AUTOMATED in control/compose.yml switches this on, for the pages and this job together."""
    try:
        with open(os.path.join(ROOT, "control", "compose.yml"), encoding="utf-8") as f:
            m = re.search(r"^\s*SERVERS_AUTOMATED:\s*\"?(\w+)", f.read(), re.M)
        return bool(m) and m.group(1).lower() in ("true", "1", "yes", "on")
    except OSError:
        return False


BUSY = ("creating", "moving", "deleting")


def apply():
    """Passes 10 seconds apart while a server is being created, moved or deleted (at most 50 seconds:
    cron starts the next run a minute later)."""
    if not TEST and not automated():
        return 0
    os.makedirs(BASE, mode=0o700, exist_ok=True)
    try:
        mem = json.load(open(STATE_FILE, encoding="utf-8"))
    except (OSError, ValueError):
        mem = {}
    start = time.time()
    rows = json.load(open(TEST, encoding="utf-8")) if TEST else load()
    while True:
        apply_pass(rows, mem)
        write(STATE_FILE, json.dumps(mem, indent=1, default=str))
        if TEST:
            write(TEST, json.dumps(rows, indent=1, default=str))
        if time.time() - start > 40 or not any(s["applied_state"] in BUSY or (s["state"] == "active" and
                                                s["applied_state"] in (None, "deleted")) for s in rows):
            break
        time.sleep(10)
        rows = json.load(open(TEST, encoding="utf-8")) if TEST else load()
    return 0


def apply_pass(rows, mem):
    wanted = [int(s["id"]) for s in rows if s["state"] != "deleted"]
    for s in rows:
        sid = int(s["id"])
        if s["state"] == "deleted" and s["applied_state"] == "deleted":
            continue
        m = mem.setdefault("servers", {}).setdefault(str(sid), {})
        if m.get("error_at", 0) > time.time() - RETRY_MINUTES * 60 and m.get("error_version") == s["version"]:
            continue
        mem.setdefault("regions", [])
        mem["regions"] = sorted(set(mem["regions"]) | {r for r in (s["region"], s.get("applied_region")) if r})
        fqdn = f"{s['name']}.{SERVER_DOMAIN}"
        try:
            problems = check(s)
            if problems:
                raise RuntimeError("settings not valid: " + "; ".join(problems))
            if s["state"] != "deleted" and wanted.index(sid) >= MAX_SERVERS:
                raise RuntimeError(f"more than {MAX_SERVERS} servers wanted: raise MAX_SERVERS in scripts/servers.py")
            found = instances(s, {s["region"], s.get("applied_region")})
            if s["state"] == "deleted":
                res = apply_deleted(s, found, fqdn)
            elif s["state"] == "stopped":
                res = apply_stopped(s, found)
            else:
                res = apply_active(s, found, fqdn, m)
            m.pop("error_at", None)
            m.pop("error", None)
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}" if not isinstance(exc, (RuntimeError, AwsError)) else str(exc)
            err = err[:480]
            state = s["applied_state"]
            if state in (None, "creating", "moving") or (state == "running" and "not answering" in err):
                state = "error"
            res = Result(state, error=err)
            m["error_at"], m["error_version"] = time.time(), s["version"]
            if m.get("error") != err:
                m["error"] = err
                hb.log(f"server {sid} ({fqdn}): ERROR {err}")
                alert(mem, f"server {sid} needs a look", f"Server {sid} ({fqdn}, {s['region']}): {err}\n\n"
                      f"The job tries again every {RETRY_MINUTES} minutes, and at once after a change.")
        if res.note and res.note != m.get("note"):        # the same "waiting ..." is logged once
            hb.log(f"server {sid} ({fqdn}): {res.note}")
        m["note"] = res.note
        if res.done:
            hb.log(f"server {sid} ({fqdn}): {res.done}")
            alert(mem, f"server {sid} {res.done}", f"Server {sid} ({fqdn}) in {s['region']} is {res.done}"
                  + (f", IP {res.ip}." if res.ip else "."))
        record(s, res)
    try:
        cleanup_snapshots(mem)
    except Exception as exc:
        hb.log(f"snapshot cleanup: {exc}")


def main():
    global TEST, BASE, STATE_FILE
    cmd = sys.argv[2] if len(sys.argv) > 2 else "plan"
    if cmd == "plan":
        only = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3].isdigit() else None
        return plan(only)
    if cmd == "apply":
        if len(sys.argv) > 4 and sys.argv[3] == "--test":
            TEST = os.path.abspath(sys.argv[4])
            BASE = os.path.join(os.path.dirname(TEST), "servers")
            STATE_FILE = os.path.join(BASE, "state.json")
        return apply()
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
