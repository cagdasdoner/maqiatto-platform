# maqiatto/mosquitto-base:<version>: mosquitto with the mosquitto-go-auth plugin, compiled from source.
# mosquitto/Dockerfile adds the MaQiaTTo template and entrypoint on top of it.
#
# Upstream go-auth was archived in 2025 and its last image (iegomez/mosquitto-go-auth:
# 3.0.0-mosquitto_2.0.18) stays on mosquitto 2.0.18, so this builds the same thing from source:
# its Dockerfile (tag 3.0.0) with a newer mosquitto, pinned and checksummed. Debian 12 like that
# image, so only mosquitto (and the Debian security updates) change.
# Stay on the 2.0 series: go-auth is untested on 2.1, which also deprecates password_file/acl_file.
#
# Compiling takes several minutes and about 1 GB of memory: build it on a PC, not on the broker host,
#   docker build --platform linux/amd64 -t maqiatto/mosquitto-base:2.0.23 mosquitto/base
#   docker save maqiatto/mosquitto-base:2.0.23 | gzip -1 | ssh <host> 'gunzip | sudo docker load'
ARG MOSQUITTO_VERSION=2.0.23
# Same hash as the official eclipse-mosquitto 2.0.23 image (docker/2.0-openssl/Dockerfile on master).
ARG MOSQUITTO_SHA256=dc815cbd9f27db2fa7fcb06390f7ec1d65b5300827f4c1c7402e62ce9cfd5660
ARG LWS_VERSION=4.2.2
ARG LWS_SHA256=c2ae635485b8ef8d383dee0aee29ad6272d4462e527d29d9af014ab4a2465cbd
# go-auth tag 3.0.0
ARG GOAUTH_COMMIT=2d2480add26eb4f1e7923a169e813228eb5c87eb

FROM debian:bookworm-slim AS mosquitto_builder
ARG MOSQUITTO_VERSION
ARG MOSQUITTO_SHA256
ARG LWS_VERSION
ARG LWS_SHA256
RUN set -ex; apt-get update; \
    apt-get install -y --no-install-recommends wget ca-certificates build-essential cmake libssl-dev libcjson-dev; \
    rm -rf /var/lib/apt/lists/*
# libwebsockets from source: Debian's is too old for mosquitto 2.x.
RUN set -ex; \
    wget -q https://github.com/warmcat/libwebsockets/archive/v${LWS_VERSION}.tar.gz -O /tmp/lws.tar.gz; \
    echo "${LWS_SHA256}  /tmp/lws.tar.gz" | sha256sum -c -; \
    mkdir -p /build/lws; tar --strip=1 -xf /tmp/lws.tar.gz -C /build/lws; rm /tmp/lws.tar.gz; \
    cd /build/lws; \
    cmake . -DCMAKE_BUILD_TYPE=MinSizeRel -DCMAKE_INSTALL_PREFIX=/usr -DLWS_IPV6=ON \
        -DLWS_WITHOUT_BUILTIN_GETIFADDRS=ON -DLWS_WITHOUT_CLIENT=ON -DLWS_WITHOUT_EXTENSIONS=ON \
        -DLWS_WITHOUT_TESTAPPS=ON -DLWS_WITH_HTTP2=OFF -DLWS_WITH_SHARED=OFF -DLWS_WITH_ZIP_FOPS=OFF \
        -DLWS_WITH_ZLIB=OFF -DLWS_WITH_EXTERNAL_POLL=ON; \
    make -j "$(nproc)"
RUN set -ex; \
    wget -q https://mosquitto.org/files/source/mosquitto-${MOSQUITTO_VERSION}.tar.gz -O /tmp/mosquitto.tar.gz; \
    echo "${MOSQUITTO_SHA256}  /tmp/mosquitto.tar.gz" | sha256sum -c -; \
    mkdir -p /build/mosquitto; tar --strip=1 -xf /tmp/mosquitto.tar.gz -C /build/mosquitto; \
    cd /build/mosquitto; \
    make -j "$(nproc)" CFLAGS="-Wall -O2 -I/build/lws/include" LDFLAGS="-L/build/lws/lib" \
        WITH_WEBSOCKETS=yes WITH_DOCS=no; \
    make install WITH_DOCS=no

FROM golang:1.24-bookworm AS go_auth_builder
ARG GOAUTH_COMMIT
ENV CGO_CFLAGS="-I/usr/local/include -fPIC" \
    CGO_LDFLAGS="-shared -Wl,-unresolved-symbols=ignore-all" \
    CGO_ENABLED=1
COPY --from=mosquitto_builder /usr/local/include/ /usr/local/include/
WORKDIR /app
RUN set -ex; \
    git init -q .; git remote add origin https://github.com/iegomez/mosquitto-go-auth.git; \
    git fetch -q --depth 1 origin "${GOAUTH_COMMIT}"; git checkout -q FETCH_HEAD; \
    go build -buildmode=c-archive go-auth.go; \
    go build -buildmode=c-shared -o go-auth.so

FROM debian:bookworm-slim
RUN set -ex; apt-get update; \
    apt-get install -y --no-install-recommends libc-ares2 openssl uuid tini libssl3 libcjson1 ca-certificates; \
    rm -rf /var/lib/apt/lists/*; \
    mkdir -p /var/lib/mosquitto /var/log/mosquitto; \
    groupadd mosquitto; useradd -s /sbin/nologin mosquitto -g mosquitto -d /var/lib/mosquitto; \
    chown -R mosquitto:mosquitto /var/log/mosquitto /var/lib/mosquitto
COPY --from=mosquitto_builder /usr/local/sbin/mosquitto /usr/sbin/mosquitto
COPY --from=mosquitto_builder /usr/local/lib/libmosquitto* /usr/local/lib/
COPY --from=mosquitto_builder /usr/local/bin/mosquitto_sub /usr/bin/mosquitto_sub
COPY --from=mosquitto_builder /usr/local/bin/mosquitto_pub /usr/bin/mosquitto_pub
COPY --from=go_auth_builder /app/go-auth.so /mosquitto/go-auth.so
RUN ldconfig

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["/usr/sbin/mosquitto", "-c", "/etc/mosquitto/mosquitto.conf"]
