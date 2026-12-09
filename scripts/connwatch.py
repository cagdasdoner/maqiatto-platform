#!/usr/bin/env python3
"""Count MQTT connections per user on a tenant's broker (maqiatto.com = tenant "free") from its
connection log lines (CONNECTION_MESSAGES=true in tenants/<t>/tenant.env). Runs as the systemd
service maqiatto-connwatch@<tenant> (`maqctl connwatch-install <t>`).

Mosquitto 2.0 logs "New client connected from IP:port as CLIENTID (p2, c1, k60, u'USER')." after a
successful login, and one line when that client goes away ("Client CLIENTID disconnected.",
"Socket error on client CLIENTID, disconnecting.", ...). A client id is connected at most once: a new
connection with the same id replaces the old one without another log line. So the state is
{client id: user}, and every few seconds the counts go to the tenant's database:
  conn_counts (username, n)          connections now (users with n > 0); for the limit check
  conn_peaks  (day, username, peak)  highest count per user per UTC day; for choosing the limits
The state is saved in /var/lib/maqiatto/connwatch-<tenant>.json and resumed when this service
restarts. A restart of the broker starts from zero (every client reconnects).

Usage: connwatch.py <root> <tenant>                    follow the broker (the service)
       connwatch.py <root> <tenant> --report [days]    what limits would mean (default 7 days)
"""
import collections
import datetime
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time

ROOT, TENANT = os.path.abspath(sys.argv[1]), sys.argv[2]
CONTAINER = f"mq-{TENANT}-mosquitto-1"
STATE = f"/var/lib/maqiatto/connwatch-{TENANT}.json"
FLUSH_MIN, FLUSH_MAX = 5, 60   # seconds: write changes at most this often, everything at least this often

CONNECT = re.compile(r"New client connected from \S+ as (.+) \(p\d+, c\d+, k\d+(?:, u'(.*)')?\)\.$")
GONE = [re.compile(p) for p in (
    r"^Client (.+) disconnected\.$",
    r"^Client (.+) disconnected due to .+\.$",
    r"^Client (.+) disconnected, not authorised\.$",
    r"^Client (.+) disconnected: .+\.$",
    r"^Client (.+) closed its connection\.$",
    r"^Client (.+) has exceeded timeout, disconnecting\.$",
    r"^Client (.+) been disconnected by administrative action\.$",
    r"^Socket error on client (.+), disconnecting\.$",
    r"^Bad socket read/write on client (.+): .+$",
)]
MOSQ_TS = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d: ")

TABLES = """CREATE TABLE IF NOT EXISTS conn_counts (
    username VARCHAR(255) NOT NULL PRIMARY KEY, n INT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP) DEFAULT CHARSET=latin1;
CREATE TABLE IF NOT EXISTS conn_peaks (
    day DATE NOT NULL, username VARCHAR(255) NOT NULL, peak INT NOT NULL,
    PRIMARY KEY (day, username)) DEFAULT CHARSET=latin1;
"""


def log(msg):
    print(msg, flush=True)


def tenant_var(name):
    with open(f"{ROOT}/tenants/{TENANT}/tenant.env", encoding="utf-8") as f:
        for line in f:
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip()
    raise SystemExit(f"{name} missing in tenants/{TENANT}/tenant.env")


DB = tenant_var("MQTT_DB")
# The root password is expanded inside the MariaDB container, so it never appears in this host's
# process list.
MARIADB = ["docker", "exec", "-i", "maqiatto-core-mariadb-1",
           "sh", "-c", 'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" --batch --raw -N "$@"', "sh"]


def sql(query, *opts):
    r = subprocess.run(MARIADB + list(opts) + [DB, "-e", query], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=60)
    if r.returncode:
        raise RuntimeError(f"SQL failed: {r.stderr.strip()[:300]}")
    return [line.split("\t") for line in r.stdout.splitlines() if line]


def sq(value):
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def inspect():
    r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}} {{.State.StartedAt}}", CONTAINER],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    running, _, started = r.stdout.strip().partition(" ")
    return (running == "true", started) if r.returncode == 0 else (False, "")


class Counter:
    def __init__(self, started, clients, last_ts):
        self.started, self.last_ts = started, last_ts
        self.clients = dict(clients)                       # client id -> user
        self.n = collections.Counter(self.clients.values())
        self.peak = dict(self.n)                           # highest count per user since the last flush
        self.dirty, self.flushed = True, 0.0
        self.db = None

    def line(self, raw):
        ts, _, text = raw.rstrip("\n").partition(" ")
        text = MOSQ_TS.sub("", text)
        m = CONNECT.search(text)
        if m:
            cid, user = m.group(1), m.group(2)
            self.gone(cid)
            if user:
                self.clients[cid] = user
                self.n[user] += 1
                self.peak[user] = max(self.peak.get(user, 0), self.n[user])
            self.dirty = True
        else:
            for pattern in GONE:
                g = pattern.match(text)
                if g:
                    self.dirty |= self.gone(g.group(1))
                    break
        self.last_ts = ts

    def gone(self, cid):
        user = self.clients.pop(cid, None)
        if user is None:
            return False
        self.n[user] -= 1
        if self.n[user] <= 0:
            del self.n[user]
        return True

    def maybe_flush(self):
        age = time.monotonic() - self.flushed
        if (self.dirty and age >= FLUSH_MIN) or age >= FLUSH_MAX:
            self.flush()

    def flush(self):
        day = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        counts = ",".join(f"({sq(u)},{n})" for u, n in self.n.items())
        peaks = ",".join(f"('{day}',{sq(u)},{p})" for u, p in self.peak.items() if p > 0)
        stmt = "START TRANSACTION; DELETE FROM conn_counts;"
        if counts:
            stmt += f" INSERT INTO conn_counts (username, n) VALUES {counts};"
        stmt += " COMMIT;"
        if peaks:
            stmt += (f" INSERT INTO conn_peaks (day, username, peak) VALUES {peaks}"
                     " ON DUPLICATE KEY UPDATE peak = GREATEST(peak, VALUES(peak));")
        self.write(stmt + "\n")
        self.peak = dict(self.n)
        self.dirty, self.flushed = False, time.monotonic()
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        with open(STATE + ".new", "w", encoding="utf-8") as f:
            json.dump({"started": self.started, "last_ts": self.last_ts, "clients": self.clients}, f)
        os.chmod(STATE + ".new", 0o600)
        os.replace(STATE + ".new", STATE)

    def write(self, stmt):
        """One long-lived mysql client reads the statements, so a flush costs no new process."""
        for _ in range(2):
            if self.db is None or self.db.poll() is not None:
                self.db = subprocess.Popen(MARIADB + ["--force", DB], stdin=subprocess.PIPE,
                                           stdout=subprocess.DEVNULL, text=True)
            try:
                self.db.stdin.write(stmt)
                self.db.stdin.flush()
                return
            except (BrokenPipeError, OSError):
                self.db = None
        log("database client keeps failing; will retry at the next flush")

    def close(self):
        if self.db and self.db.poll() is None:
            self.db.stdin.close()
            self.db.wait(timeout=30)


def follow():
    sql(TABLES)
    while True:
        running, started = inspect()
        if not running:
            time.sleep(5)
            continue
        state = {}
        try:
            with open(STATE, encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, ValueError):
            pass
        if state.get("started") == started:
            c = Counter(started, state["clients"], state["last_ts"])
            log(f"{CONTAINER}: resuming at {c.last_ts} with {len(c.clients)} connection(s)")
        else:
            c = Counter(started, {}, started)
            log(f"{CONTAINER}: started at {started}; counting from zero")
        proc = subprocess.Popen(["docker", "logs", "-f", "-t", "--since", c.last_ts, CONTAINER],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                text=True, errors="replace")
        lines = queue.Queue(maxsize=10000)
        reader = threading.Thread(target=lambda: [lines.put(x) for x in proc.stdout] + [lines.put(None)],
                                  daemon=True)
        reader.start()
        while True:
            try:
                raw = lines.get(timeout=1)
            except queue.Empty:
                c.maybe_flush()
                continue
            if raw is None:
                break
            c.line(raw)
            c.maybe_flush()
        c.flush()
        c.close()
        proc.wait()
        log(f"{CONTAINER}: log stream ended; total {sum(c.n.values())} connection(s) of {len(c.n)} user(s)")
        time.sleep(2)


def report(days):
    now = sql("SELECT COUNT(*), COALESCE(SUM(n), 0), COALESCE(MAX(n), 0) FROM conn_counts")[0]
    rows = sql(f"SELECT c.username, MAX(c.peak), EXISTS (SELECT 1 FROM perks p WHERE p.username = c.username) "
               f"FROM conn_peaks c WHERE c.day > UTC_DATE() - INTERVAL {int(days)} DAY GROUP BY c.username")
    first = sql("SELECT MIN(day) FROM conn_peaks")[0][0]
    print(f"Now: {now[1]} connection(s) of {now[0]} user(s); most for one user: {now[2]}")
    print(f"Highest connections per user, last {days} day(s) (data since {first}):")
    groups = {"no perk": [int(r[1]) for r in rows if r[2] == "0"], "perk": [int(r[1]) for r in rows if r[2] == "1"]}
    buckets = [(1, 1), (2, 2), (3, 3), (4, 5), (6, 10), (11, 20), (21, 50), (51, 100), (101, 10 ** 9)]
    print(f"  {'peak':>9}  " + "  ".join(f"{g:>8}" for g in groups))
    for lo, hi in buckets:
        label = str(lo) if lo == hi else (f"{lo}-{hi}" if hi < 10 ** 9 else f">{lo - 1}")
        print(f"  {label:>9}  " + "  ".join(f"{sum(lo <= p <= hi for p in v):>8}" for v in groups.values()))
    print("Users a limit would have stopped at least once:")
    for limit in (3, 5, 10, 20, 50, 100):
        print(f"  limit {limit:>3}: " + ", ".join(f"{g} {sum(p > limit for p in v)}" for g, v in groups.items()))
    if "--users" in sys.argv:
        print("Highest peaks:")
        for r in sorted(rows, key=lambda r: -int(r[1]))[:15]:
            print(f"  {int(r[1]):>5}  {r[0]}" + ("  (perk)" if r[2] == "1" else ""))


if __name__ == "__main__":
    if "--report" in sys.argv:
        i = sys.argv.index("--report")
        report(int(sys.argv[i + 1]) if len(sys.argv) > i + 1 and sys.argv[i + 1].isdigit() else 7)
    else:
        follow()
