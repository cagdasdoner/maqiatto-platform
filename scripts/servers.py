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
    servers.py <root> apply         not built yet: needs AWS access (docs/independence.md, "Build order")

The files hold password hashes and bridge passwords, so the folder is root-only (0700).
Everything the control service checked is checked again here before it is written.
"""
import base64
import ipaddress
import json
import os
import re
import sys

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
    for u in s["users"]:
        if not hb.LOGIN_RE.match(u[0]) or not hb.HASH_RE.match(u[1]):
            bad.append(f"login {u[0]!r}")
    return bad


def allow(s):
    return [x for x in (s["allow"] or "").split(",") if x]


def render_conf(s):
    tls = f"certfile {CERT_DIR}/fullchain.pem\nkeyfile {CERT_DIR}/privkey.pem\n"
    listeners = []
    for key, extra in (("mqtt", ""), ("mqtts", tls), ("ws", "protocol websockets\n"),
                       ("wss", "protocol websockets\n" + tls)):
        if s[key] is not None:
            listeners.append(f"listener {int(s[key])}\n{extra}")
    bridges = "".join(hb.render_bridge({"id": s["broker_id"]}, br) for br in s["bridges"] if hb.valid_bridge(br))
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


def render_user_data(s, files):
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
    for br in s["bridges"]:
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


def render_aws_steps(s):
    """The AWS CLI commands that create this server. Printed for review; nothing here runs them yet."""
    name, region = f"maqiatto-s{int(s['id'])}", s["region"]
    nets = allow(s)
    v4 = [n for n in nets if ":" not in n] or (["0.0.0.0/0"] if not nets else [])
    v6 = [n for n in nets if ":" in n] or (["::/0"] if not nets else [])

    def port(p, cidrs=v4, ipv6=v6):
        return {"fromPort": p, "toPort": p, "protocol": "tcp", "cidrs": cidrs, "ipv6Cidrs": ipv6}

    ports = [port(80, ["0.0.0.0/0"], ["::/0"]), port(443), port(22, [f"{HOST_IP}/32"], [])]
    ports += [port(int(s[k])) for k in ("mqtt", "mqtts", "ws", "wss") if s[k] is not None]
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


def main():
    cmd = sys.argv[2] if len(sys.argv) > 2 else "plan"
    if cmd == "plan":
        only = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3].isdigit() else None
        return plan(only)
    if cmd == "apply":
        print("Not built yet: creating servers needs AWS access (IAM role on this instance and the Route 53 zone, "
              "docs/independence.md). Use `maqctl servers plan` and aws-steps.sh meanwhile.", file=sys.stderr)
        return 2
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
