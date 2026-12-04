FROM node:24-bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PIPELINE_HOME=/data \
    HF_HOME=/data/cache/huggingface \
    PORT=3000

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates ffmpeg make python3 python3-venv fonts-noto-core \
    libasound2 libatk-bridge2.0-0 libatk1.0-0 libcairo2 libcups2 libdbus-1-3 \
    libdrm2 libgbm1 libglib2.0-0 libgtk-3-0 libnspr4 libnss3 libpango-1.0-0 \
    libx11-6 libxcb1 libxcomposite1 libxdamage1 libxext6 libxfixes3 libxkbcommon0 \
    libxrandr2 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV NODE_USE_ENV_PROXY=1
COPY renderer/package.json renderer/package-lock.json ./renderer/
RUN --mount=type=secret,id=proxy_ca \
    if [ -f /run/secrets/proxy_ca ]; then \
      export NODE_EXTRA_CA_CERTS=/run/secrets/proxy_ca npm_config_cafile=/run/secrets/proxy_ca; \
    fi && npm ci --prefix renderer --no-audit --no-fund && npm run --prefix renderer browser
RUN python3 -m venv /opt/venv
ARG INSTALL_MMS=1
ARG INSTALL_ALIGNMENT=1
RUN --mount=type=bind,source=.,target=/source --mount=type=secret,id=proxy_ca \
    cp -a /source/. /app/ && \
    if [ -f /run/secrets/proxy_ca ]; then export PIP_CERT=/run/secrets/proxy_ca; fi && \
    pip install --no-cache-dir '.[dev,web,azure]' && \
    if [ "$INSTALL_MMS" = 1 ]; then \
    pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu 'torch>=2.6,<3' && \
    pip install --no-cache-dir '.[mms]'; \
    fi && \
    if [ "$INSTALL_ALIGNMENT" = 1 ]; then pip install --no-cache-dir '.[alignment]'; fi && \
    mkdir -p /data && chown -R node:node /app /data
USER node
EXPOSE 3000
CMD ["python", "-m", "web.app"]
