# syntax=docker/dockerfile:1

# ============================================================
# Stage 1: Builder — compile/build dependencies only
# ============================================================
FROM supersunho/steamcmd-arm64:latest@sha256:cb079c6104a9b1f07c86e283fb3111e78490e30e11142619a3d4bfc6ea21d7b5 AS builder

USER root
ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3.12 \
    python3.12-venv \
    python3.12-dev \
    python-is-python3 \
    pip \
    build-essential \
    libyaml-dev \
    curl \
    ca-certificates \
    jq \
    && rm -rf /var/lib/apt/lists/*

# Create virtual environment and install Python dependencies
WORKDIR /app
COPY requirements.txt ./
RUN python3 -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir "setuptools>=61.0" wheel && \
    /opt/venv/bin/pip install --no-cache-dir -r requirements.txt && \
    /opt/venv/bin/python -c "import yaml, aiohttp, structlog"

# Download rcon-cli in builder stage (pinned 1.10.0 + sha256; avoids curl/wget in runtime)
ARG RCON_CLI_SHA256=7005f21fc2a0ca05247ec7851fdaa17ad1442d5188e5d5b8cd5aaf7e545b9591
RUN curl -fsSL -o /tmp/rcon-cli.tar.gz \
        "https://github.com/itzg/rcon-cli/releases/download/1.10.0/rcon-cli_1.10.0_linux_arm64.tar.gz" && \
    echo "${RCON_CLI_SHA256}  /tmp/rcon-cli.tar.gz" | sha256sum -c - && \
    cd /tmp && \
    tar -xzf rcon-cli.tar.gz rcon-cli && \
    chmod +x rcon-cli && mv rcon-cli /usr/local/bin/rcon-cli && \
    rm -rf /tmp/rcon-cli* /tmp/LICENSE /tmp/README.md

# Build project wheel for console scripts (palworld-backup, palworld-health, etc.)
COPY pyproject.toml README.md LICENSE ./
COPY src/ ./src/
COPY config/ ./config/
COPY scripts/ ./scripts/
RUN /opt/venv/bin/pip install --no-deps --no-build-isolation . && \
    /opt/venv/bin/pip wheel --no-deps --no-build-isolation -w /opt/wheels .

# Belt-and-braces cleanup of the builder layer so the COPY --from=builder
# statements below cannot accidentally pull in /tmp residue (downloaded
# archives, unzipped binaries, pip caches). Anything genuinely needed by
# the runtime image has been copied to /usr/local/bin or /opt/wheels by now.
RUN rm -rf /tmp/rcon-cli* /tmp/LICENSE /tmp/README.md /tmp/*.tar.gz \
              /root/.cache \
    && find /tmp -mindepth 1 -delete 2>/dev/null || true

# ============================================================
# Stage 2: Runtime — minimal production image
# ============================================================
FROM supersunho/steamcmd-arm64:latest@sha256:cb079c6104a9b1f07c86e283fb3111e78490e30e11142619a3d4bfc6ea21d7b5

LABEL maintainer="supersunho" \
      version="1.1.10" \
      description="Palworld Dedicated Server with FEX emulation for ARM64" \
      architecture="arm64" \
      base-image="supersunho/steamcmd-arm64:latest@sha256:cb079c6104a9b1f07c86e283fb3111e78490e30e11142619a3d4bfc6ea21d7b5"

USER root
ENV DEBIAN_FRONTEND=noninteractive

# Install runtime dependencies only (no build-essential, python3.12-dev, libyaml-dev)
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3.12 \
    python3.12-venv \
    python-is-python3 \
    pip \
    procps \
    tar \
    gzip \
    cron \
    supervisor \
    jq \
    gosu \
    && apt-get purge -y --auto-remove curl wget \
    && rm -rf /var/lib/apt/lists/*

# Remove passwordless sudo for steam inherited from the base image.
# Keep /etc/sudoers.d/fex (used by FEX) untouched.
RUN rm -f /etc/sudoers.d/steam && \
    gpasswd -d steam sudo

# Copy Python virtual environment from builder stage
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /usr/local/bin/rcon-cli /usr/local/bin/rcon-cli
# Copy and install the project wheel for console scripts
COPY --from=builder /opt/wheels/ /tmp/wheels/
RUN /opt/venv/bin/pip install --no-deps /tmp/wheels/*.whl && rm -rf /tmp/wheels

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    PIP_NO_CACHE_DIR=1 \
    \
    SERVER_NAME="Palworld Server" \
    MAX_PLAYERS=32 \
    SERVER_PORT=8211 \
    REST_API_PORT=8212 \
    RCON_PORT=25575 \
    \
    BACKUP_ENABLED=true \
    CHECK_VERSION_UPDATE=true \
    REST_API_ENABLED=true \
    REST_API_TLS_ENABLED=false \
    MONITORING_MODE=logs \
    DISCORD_ENABLED=false \
    \
    LOG_LEVEL=INFO \
    BACKUP_INTERVAL=3600 \
    BACKUP_RETENTION_DAYS=7 \
    PUID=1002 \
    PGID=1002 \
    \
    # Supervisor ENV_ prefixed variables (required by palworld.conf)
    ENV_USE_PERFORMANCE_THREADS=true \
    ENV_QUERY_PORT=27018 \
    ENV_RCON_ENABLED=true \
    ENV_REST_API_ENABLED=true \
    ENV_LOG_LEVEL=INFO \
    ENV_HEALTH_CHECK_INTERVAL=60 \
    ENV_HEALTH_CHECK_ENABLED=true \
    ENV_BACKUP_INTERVAL=3600 \
    ENV_BACKUP_RETENTION_DAYS=7

RUN mkdir -p /app /home/steam/palworld_server/Pal/Saved/Config/LinuxServer /home/steam/backups /home/steam/logs/palworld /etc/supervisor/conf.d

WORKDIR /app
COPY --from=builder /app/requirements.txt ./
COPY src/ ./src/
COPY config/ ./config/
COPY scripts/ ./scripts/
COPY docker/supervisor/ /etc/supervisor/conf.d/
COPY docker/entrypoint.sh /entrypoint.sh
COPY --chmod=755 scripts/healthcheck.py /usr/local/bin/healthcheck

# Verify: config loading + Python package imports + console scripts
RUN python -c "from src.config_loader import get_config; get_config()" && \
    python -c "import yaml, aiohttp, structlog; yaml.safe_load(open('config/default.yaml'))" && \
    python -c "from importlib.metadata import entry_points; eps = entry_points(group='console_scripts'); print([e.name for e in eps if 'palworld' in e.name])" && \
    cd /tmp && /opt/venv/bin/python -c "from src.config_loader import get_config; cfg = get_config(); print('installed wheel config OK:', cfg.server.port, cfg.server.max_players)" && \
    /opt/venv/bin/palworld-backup restore --help > /dev/null

# /app stays root-owned and is not writable by steam; only steam's home
# directories are owned by steam. PYTHONDONTWRITEBYTECODE=1 avoids writes
# into /app/src when the server runs as steam.
RUN chown -R steam:steam /home/steam && \
    chmod +x /entrypoint.sh /usr/local/bin/healthcheck && \
    chmod 755 /home/steam/palworld_server \
    /home/steam/backups \
    /home/steam/logs

EXPOSE ${SERVER_PORT}/udp \
       27018/udp \
       ${REST_API_PORT}/tcp \
       ${RCON_PORT}/tcp

HEALTHCHECK --interval=30s --timeout=10s --retries=3 --start-period=5m \
    CMD /usr/local/bin/healthcheck || exit 1

# Container will start as root to fix permissions and then drop to steam user via gosu
WORKDIR /home/steam

ENTRYPOINT ["/entrypoint.sh"]
CMD ["--start-server"]
