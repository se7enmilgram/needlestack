# needlestack components image: web-api (default command) and catalog (python -m needlestack.catalog.server). Contracts ship inside: components validate at runtime.
# Targets: the default (last stage) for every component; `hls` adds ffmpeg and numpy for hls, relay, archive and sessions;
# `publisher` adds git + ssh for a git (Pages) target.
# Every target runs as the user `needlestack`, uid NEEDLESTACK_UID (build arg, default 1000): the owner of the data
# directory (and of a publisher's git work tree). compose.yml passes the same uid as the build arg and `user:`.
FROM python:3.12-slim AS base
ARG NEEDLESTACK_UID=1000
WORKDIR /app
# pillow: intake photos; maxminddb: listener places ([public] geoip_db); paho-mqtt: the mqtt component
RUN pip install --no-cache-dir "jsonschema>=4.18" "referencing>=0.30" "tomlkit>=0.12" "pillow>=10" "maxminddb>=2" "paho-mqtt>=2" \
    && useradd -u ${NEEDLESTACK_UID} -m -s /usr/sbin/nologin needlestack
COPY contracts ./contracts
COPY src ./src
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 NEEDLESTACK_CONFIG=/config/needlestack.toml
EXPOSE 8080 8081 8085 8087 8088 8090 8092 8094 8095 8188 8189
USER ${NEEDLESTACK_UID}
CMD ["python", "-m", "needlestack.webapi.server"]

FROM base AS hls
ARG NEEDLESTACK_UID=1000
USER root
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "numpy>=1.26"
EXPOSE 8083 8089 8097 8098
USER ${NEEDLESTACK_UID}
CMD ["python", "-m", "needlestack.hls.server", "--listen", "0.0.0.0:8097"]

FROM base AS publisher
ARG NEEDLESTACK_UID=1000
USER root
RUN apt-get update && apt-get install -y --no-install-recommends git openssh-client && rm -rf /var/lib/apt/lists/*
EXPOSE 8099
USER ${NEEDLESTACK_UID}
CMD ["python", "-m", "needlestack.publisher", "--listen", "0.0.0.0:8099"]

FROM base
