# maqiatto/mosquitto: mosquitto + mosquitto-go-auth (MySQL/MariaDB backend, PBKDF2 hashes) with the
# MaQiaTTo config template and entrypoint. go-auth reads the PBKDF2$sha256$901$<salt>$<hash> strings that
# the web app and the old jpmens auth-plug produce, so existing broker passwords keep working.
# The compiled part is maqiatto/mosquitto-base (base/Dockerfile), built once off the host; this image
# only adds files, so `maqctl build` stays quick. maqctl tags it with MOSQUITTO_BASE as well as latest.
ARG MOSQUITTO_BASE=2.0.23
FROM maqiatto/mosquitto-base:${MOSQUITTO_BASE}

COPY mosquitto.conf.template /mosquitto/mosquitto.conf.template
COPY entrypoint.sh /mosquitto/entrypoint.sh
RUN chmod 0755 /mosquitto/entrypoint.sh

ENTRYPOINT ["/usr/bin/tini", "--", "/mosquitto/entrypoint.sh"]
