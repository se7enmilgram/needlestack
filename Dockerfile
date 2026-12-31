# needlestack components image: web-api (default command) and catalog (python -m needlestack.catalog.server). Contracts ship inside: components validate at runtime.
# Targets: the default (last stage) for every component; `hls` adds ffmpeg and numpy for hls, relay, archive and sessions;
# `publisher` adds git + ssh for a git (Pages) target, and a user (uid PUBLISHER_UID) that owns the work tree.
FROM python:3.12-slim AS base
WORKDIR /app
RUN pip install --no-cache-dir "jsonschema>=4.18" "referencing>=0.30" "tomlkit>=0.12" "pillow>=10" "maxminddb>=2" "paho-mqtt>=2"   # pillow: intake photos; maxminddb: listener places ([public] geoip_db); paho-mqtt: the mqtt component
COPY contracts ./contracts
COPY src ./src
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1 NEEDLESTACK_CONFIG=/config/needlestack.toml
EXPOSE 8080 8081 8085 8087 8094 8095
CMD ["python", "-m", "needlestack.webapi.server"]

FROM base AS hls
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir "numpy>=1.26"
EXPOSE 8083 8089 8097 8098
CMD ["python", "-m", "needlestack.hls.server", "--listen", "0.0.0.0:8097"]

FROM base AS publisher
ARG PUBLISHER_UID=1000
RUN apt-get update && apt-get install -y --no-install-recommends git openssh-client && rm -rf /var/lib/apt/lists/* \
    && useradd -u ${PUBLISHER_UID} -m needlestack
EXPOSE 8099
CMD ["python", "-m", "needlestack.publisher", "--listen", "0.0.0.0:8099"]

FROM base
