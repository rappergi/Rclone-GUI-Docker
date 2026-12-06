# Multi-arch Dockerfile (native linux/arm64 for Raspberry Pi 4 & linux/amd64 for PC)
FROM rclone/rclone:latest AS rclone-bin

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Ho_Chi_Minh \
    CONFIG_DIR=/config \
    DATA_DIR=/data \
    HOST_SA_DIR=/host_sa \
    PORT=8080

# Install minimal system packages (ca-certificates for Google Drive HTTPS, tzdata for Cron timezone)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    tzdata \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# Copy official rclone binary matching target CPU architecture (arm64 on Pi 4 / amd64 on PC)
COPY --from=rclone-bin /usr/local/bin/rclone /usr/local/bin/rclone

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /config/sa /config/logs /data /host_sa

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8080\")}/api/health', timeout=4)" || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
