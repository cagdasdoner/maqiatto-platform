# Mosquitto 2.0.18 with the mosquitto-go-auth plugin (MySQL/MariaDB backend, PBKDF2 hashes).
# go-auth reads the PBKDF2$sha256$901$<salt>$<hash> strings that the web app and the old
# jpmens auth-plug produce, so existing broker passwords keep working.
# Note: upstream go-auth was archived in 2025; this is its final release.
FROM iegomez/mosquitto-go-auth:3.0.0-mosquitto_2.0.18

COPY mosquitto.conf.template /mosquitto/mosquitto.conf.template
COPY entrypoint.sh /mosquitto/entrypoint.sh
RUN chmod 0755 /mosquitto/entrypoint.sh

ENTRYPOINT ["/usr/bin/tini", "--", "/mosquitto/entrypoint.sh"]
