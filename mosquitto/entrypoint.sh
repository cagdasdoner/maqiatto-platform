#!/bin/sh
# Renders the per-tenant mosquitto.conf from the template and environment, installs the
# TLS certificate with ownership the broker can read after it drops root, then starts it.
set -eu

: "${MQTT_DB:?}" "${BROKER_DB_USER:?}" "${BROKER_DB_PASS:?}"
DB_HOST="${DB_HOST:-mariadb}"
DB_PORT="${DB_PORT:-3306}"
CONNECTION_MESSAGES="${CONNECTION_MESSAGES:-false}"

mkdir -p /etc/mosquitto /mosquitto/certs
sed -e "s|@MQTT_DB@|${MQTT_DB}|g" \
    -e "s|@BROKER_DB_USER@|${BROKER_DB_USER}|g" \
    -e "s|@BROKER_DB_PASS@|${BROKER_DB_PASS}|g" \
    -e "s|@DB_HOST@|${DB_HOST}|g" \
    -e "s|@DB_PORT@|${DB_PORT}|g" \
    -e "s|@CONNECTION_MESSAGES@|${CONNECTION_MESSAGES}|g" \
    /mosquitto/mosquitto.conf.template > /etc/mosquitto/mosquitto.conf
chmod 0640 /etc/mosquitto/mosquitto.conf
chown root:mosquitto /etc/mosquitto/mosquitto.conf

# Host-managed certs are mounted read-only at /certs-src (fullchain.pem + privkey.pem).
cp /certs-src/fullchain.pem /mosquitto/certs/fullchain.pem
cp /certs-src/privkey.pem /mosquitto/certs/privkey.pem
chown -R mosquitto:mosquitto /mosquitto/certs /var/lib/mosquitto
chmod 0600 /mosquitto/certs/privkey.pem
chmod 0700 /var/lib/mosquitto
[ ! -f /var/lib/mosquitto/mosquitto.db ] || chmod 0600 /var/lib/mosquitto/mosquitto.db

exec /usr/sbin/mosquitto -c /etc/mosquitto/mosquitto.conf
