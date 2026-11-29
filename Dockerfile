# solver-cf · Dockerfile · Debian bookworm + Python 3.12 + Node 22 + Chromium
# One image, one process tree: uvicorn spawns worker/browser_worker.js, which
# drives the distro Chromium over CDP. No browser download — the distro package
# is smaller and already carries every shared lib Chromium needs.
FROM python:3.12-slim-bookworm

ARG TARGETARCH=amd64
ARG NODE_VERSION=22.11.0

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    NODE_ENV=production

# chromium pulls its own runtime deps; fonts-liberation keeps canvas text from
# rendering as tofu, which some challenge widgets measure.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      chromium \
      ca-certificates \
      curl \
      xz-utils \
      fonts-liberation \
      fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

# Node from the official tarball: bookworm's nodejs is 18, and the worker reads
# fetch/AbortSignal APIs that are only fully wired on 20+.
RUN ARCH=$( [ "$TARGETARCH" = "arm64" ] && echo arm64 || echo x64 ) \
 && curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${ARCH}.tar.xz" \
    | tar -xJ -C /usr/local --strip-components=1 \
 && node --version

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY package.json ./
RUN npm install --omit=dev --no-audit --no-fund

COPY app ./app
COPY worker ./worker
COPY scripts ./scripts
COPY solve.py pool.py diag_turnstile.js ./

ENV CHROME_PATH=/usr/bin/chromium \
    PLAYWRIGHT_CORE_PATH=/app/node_modules/playwright-core \
    HOST=0.0.0.0 \
    PORT=8080 \
    WORKER_HEADLESS=1 \
    WORKER_IDLE_CLOSE_MS=60000 \
    SOLVER_ALLOW_UNAUTHENTICATED=1

RUN chmod +x scripts/boot.sh

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python3 -c "import os,urllib.request;p=os.getenv('PORT','8080');urllib.request.urlopen('http://127.0.0.1:'+p+'/livez',timeout=4)" || exit 1

CMD ["./scripts/boot.sh"]
