# The remoteos server as a Home Assistant app (#162). The Supervisor builds this on the device, from this
# folder only, so the source comes from the GitHub release that config.yaml names (BUILD_VERSION).
# https://developers.home-assistant.io/docs/apps/configuration#app-dockerfile
#
# Python's own image, not ghcr.io/home-assistant/base: that one adds s6-overlay and bashio, and this app
# is one process that the Supervisor already watches. Python 3.12 is the version CI tests and audits.
FROM docker.io/library/python:3.12.16-alpine3.25@sha256:5d6f524024bca435ef0e1202bdc601fa883718491fc0a53bd139d08aeef2d419 AS base

FROM base AS build
ARG BUILD_VERSION
# CI builds a commit that has no release yet, through this argument. The Supervisor never sets it.
ARG REMOTEOS_SOURCE=https://github.com/zbynekdrlik/remoteos-mcp/archive/refs/tags/v${BUILD_VERSION}.tar.gz
# Wheels only: a package that has none fails here instead of compiling on a small device.
# The last line refuses a source whose version is not the one the app shows.
RUN set -eu -o pipefail; \
    : "${BUILD_VERSION:?the Supervisor passes the version of config.yaml}"; \
    mkdir /src; \
    wget -q -O - "$REMOTEOS_SOURCE" | tar -xz -C /src --strip-components=1; \
    python -m venv --without-pip /opt/remoteos-mcp-venv; \
    pip --python /opt/remoteos-mcp-venv/bin/python install --no-cache-dir --disable-pip-version-check \
        --only-binary=:all: -c /src/constraints.txt /src; \
    installed=$(/opt/remoteos-mcp-venv/bin/python -c 'import remoteos; print(remoteos.__version__)'); \
    [ "$installed" = "$BUILD_VERSION" ] \
        || { echo "the source is remoteos $installed, config.yaml says $BUILD_VERSION" >&2; exit 1; }

FROM base
ARG BUILD_VERSION
ARG BUILD_ARCH=amd64
# bash is the Shell tool's shell; docker and curl (the Supervisor API) are for its commands.
# The marker tells the server that it is this app (src/remoteos/ha_app.py).
RUN apk add --no-cache bash curl docker-cli \
    && mkdir -p /etc/remoteos-mcp \
    && touch /etc/remoteos-mcp/home-assistant-app
COPY --from=build /opt/remoteos-mcp-venv /opt/remoteos-mcp-venv
COPY --chmod=755 run.sh /run.sh
# No /data here: run.sh takes a missing /data as "not started by the Supervisor".
LABEL \
    io.hass.version="${BUILD_VERSION}" \
    io.hass.type="app" \
    io.hass.arch="${BUILD_ARCH}"
CMD ["/run.sh"]
