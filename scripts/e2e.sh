#!/usr/bin/env bash
# End-to-end checks for one tenant, run on the host. Usage: e2e.sh <tenant>
# BROKER=<network alias> and IMG=<image> test another broker against the tenant's database and
# website, e.g. a sandbox container of a new image (the website checks still use the tenant's own broker).
set -u
T="${1:-free}"
WEB="mq-$T-web-1"; BROKER="${BROKER:-$T-mosquitto}"; IMG="${IMG:-maqiatto/mosquitto}"
CORE="docker compose -f /opt/maqiatto/core/compose.yml --env-file /opt/maqiatto/core/.env"
DB=$(. /opt/maqiatto/tenants/$T/tenant.env; echo $MQTT_DB)
ROOTPW=$(. /opt/maqiatto/core/.env; echo $MARIADB_ROOT_PASSWORD)
U="e2e-$(date +%s)"; PW="pw-$(openssl rand -hex 6)"
pass=0; fail=0
ok()  { echo "PASS  $1"; pass=$((pass+1)); }
bad() { echo "FAIL  $1"; fail=$((fail+1)); }
sql() { $CORE exec -T mariadb mariadb -uroot -p"$ROOTPW" "$DB" -N -e "$1" </dev/null; }
node_in_web() { docker exec "$WEB" node -e "$1" "${@:2}" </dev/null; }

# 1. create the MQTT user with the app's own code path (hashing + app DB grant)
node_in_web "require('./controllers/mqtt').addMosquittoUser(process.argv[1], process.argv[2]); setTimeout(()=>process.exit(0), 3000)" "$U" "$PW" >/dev/null 2>&1
[[ "$(sql "SELECT COUNT(*) FROM users WHERE username='$U' AND pw LIKE 'PBKDF2\$sha256\$901\$%'")" == 1 ]] \
  && ok "app created PBKDF2 user via ${T}_app grant" || bad "app user creation"
sql "INSERT INTO acls (username, topic, rw) VALUES ('$U', '$U/#', 2)"

mq() { docker run --rm --network maqiatto --entrypoint "$1" "$IMG" "${@:2}" </dev/null 2>&1; }

# 2. TCP pub/sub on own topic
docker run -d --name e2e-sub --network maqiatto --entrypoint mosquitto_sub "$IMG" \
  -h "$BROKER" -p 1883 -u "$U" -P "$PW" -t "$U/#" -C 1 -W 15 -v >/dev/null
sleep 2
mq mosquitto_pub -h "$BROKER" -p 1883 -u "$U" -P "$PW" -t "$U/test" -m hello >/dev/null
docker wait e2e-sub >/dev/null
[[ "$(docker logs e2e-sub 2>&1)" == "$U/test hello" ]] && ok "TCP 1883 pub/sub on own topic" || bad "TCP pub/sub: $(docker logs e2e-sub 2>&1)"
docker rm -f e2e-sub >/dev/null

# 3. wrong password rejected
out=$(mq mosquitto_pub -h "$BROKER" -p 1883 -u "$U" -P wrong -t "$U/x" -m x)
[[ "$out" == *"not authorised"* || "$out" == *"Not authorized"* ]] && ok "wrong password rejected" || bad "wrong password: $out"

# 4. subscription outside ACL denied (granted qos 128)
out=$(mq mosquitto_sub -h "$BROKER" -p 1883 -u "$U" -P "$PW" -t "someone-else/#" -C 1 -W 3 -d)
[[ "$out" == *"Subscribed (mid: 1): 128"* ]] && ok "foreign topic subscription denied" || bad "ACL deny: $out"

# 4b. ACL_MODE=prefix: a listed topic outside "<username>/" works only while the user has a perk
if [[ "$(. /opt/maqiatto/tenants/$T/tenant.env; echo "${ACL_MODE:-open}")" == prefix ]]; then
  NP="$U-noprefix"
  sql "INSERT INTO acls (username, topic, rw) VALUES ('$U', '$NP/#', 2)"
  out=$(mq mosquitto_sub -h "$BROKER" -p 1883 -u "$U" -P "$PW" -t "$NP/#" -C 1 -W 3 -d)
  [[ "$out" == *"Subscribed (mid: 1): 128"* ]] && ok "unprefixed topic denied without perk" || bad "no-perk deny: $out"
  sql "INSERT INTO perks (username, source) VALUES ('$U', 'e2e')"
  out=$(mq mosquitto_sub -h "$BROKER" -p 1883 -u "$U" -P "$PW" -t "$NP/#" -C 1 -W 3 -d)
  [[ "$out" == *"Subscribed (mid: 1): 0"* ]] && ok "unprefixed topic allowed with perk" || bad "perk allow: $out"
  sql "DELETE FROM perks WHERE username='$U'"
fi

# 5. legacy account created by the old system (metrics / $SYS)
out=$(mq mosquitto_sub -h "$BROKER" -p 1883 -u metrics -P metrics -t '$SYS/broker/clients/connected' -C 1 -W 15)
[[ "$out" =~ ^[0-9]+$ ]] && ok "legacy hash account (metrics) reads \$SYS: $out clients" || bad "metrics: $out"

# 6. TLS / WS / WSS with a real MQTT client (mqtt.js inside the web container)
for url in "mqtts://$BROKER:3883" "ws://$BROKER:8883" "wss://$BROKER:4883"; do
  out=$(node_in_web "
    const c = require('mqtt').connect(process.argv[1], {username: process.argv[2], password: process.argv[3], rejectUnauthorized: false});
    const t = process.argv[2] + '/proto';
    c.on('connect', () => c.subscribe(t, () => c.publish(t, 'ping')));
    c.on('message', (tp, m) => { console.log('OK ' + m); process.exit(0); });
    c.on('error', e => { console.log('ERR ' + e.message); process.exit(1); });
    setTimeout(() => { console.log('TIMEOUT'); process.exit(1); }, 10000);" "$url" "$U" "$PW")
  [[ "$out" == "OK ping" ]] && ok "pub/sub over $url" || bad "$url: $out"
done

# 7. TLS certificate presented on 3883
subj=$(echo | docker run --rm -i --network maqiatto --entrypoint openssl "$IMG" s_client -connect "$BROKER:3883" 2>/dev/null | openssl x509 -noout -subject -enddate 2>/dev/null | tr '\n' ' ')
[[ -n "$subj" ]] && ok "TLS 3883 serves: $subj" || bad "TLS cert read"

# 8. website pages (as if proxied over https)
for p in / /login /monitor /connect /features; do
  out=$(node_in_web "
    require('http').get({host: 'localhost', port: 8080, path: process.argv[1], headers: {'X-Forwarded-Proto': 'https', Host: 'test.local'}}, r => {
      let b = ''; r.on('data', d => b += d); r.on('end', () => {
        const up = /data-broker=\x22UP/.test(b) ? ' broker=UP' : '';
        const port = (b.match(/data-tcp-port=\x22(\d+)/) || [])[1];
        console.log(r.statusCode + up + (port ? ' tcpPort=' + port : ''));
      });
    }).on('error', e => console.log('ERR ' + e.message));" "$p")
  [[ "$out" == 200* ]] && ok "GET $p -> $out" || bad "GET $p -> $out"
done

# cleanup test identity
sql "DELETE FROM acls WHERE username='$U'; DELETE FROM perks WHERE username='$U'; DELETE FROM users WHERE username='$U';"
echo "---- $pass passed, $fail failed"
