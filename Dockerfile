# needlestack components image: web-api (default command) and catalog (python -m needlestack.catalog.server). Contracts ship inside: components validate at runtime.
# Targets: the default (last stage) for every component; `hls` adds ffmpeg for the hls component only (docs/hls.md).
FROM python:3.12-slim AS base
WORKDIR /app
RUN pip install --no-cache-dir "jsonschema>=4.18" "referencing>=0.30" "pillow>=10" "maxminddb>=2"   # pillow: intake photos; maxminddb: listener places ([public] geoip_db)
COPY contracts ./contracts
COPY src ./src
ENV PYTHONPATH=/app/src PYTHONUNBUFFERED=1 NEEDLESTACK_CONFIG=/config/needlestack.toml
EXPOSE 8080 8081 8085 8087 8094 8095
CMD ["python", "-m", "needlestack.webapi.server"]

FROM base AS hls
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
EXPOSE 8097
CMD ["python", "-m", "needlestack.hls.server", "--listen", "0.0.0.0:8097"]

FROM base
