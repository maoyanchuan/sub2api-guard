FROM python:3.12-alpine

# Install Node.js (>=20) and git so we can pull upstream HoneyMeta/ccfingerprint IQ probes
RUN apk add --no-cache nodejs npm git

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    STATE_FILE=/data/state.json \
    CCFP_DIR=/opt/ccfingerprint \
    WEB_PORT=8090

RUN mkdir -p /data /opt \
    && git clone --depth 1 https://github.com/HoneyMeta/ccfingerprint.git /opt/ccfingerprint \
    && cd /opt/ccfingerprint \
    && npm install --omit=dev --no-audit --no-fund

COPY app/ /app/app/

EXPOSE 8090
ENTRYPOINT ["python", "-m", "app.main"]
