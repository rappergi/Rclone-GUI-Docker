# Multi-arch Dockerfile (tương thích native linux/arm64 cho Raspberry Pi 4 & linux/amd64 cho Windows/PC)
FROM rclone/rclone:latest AS rclone-bin

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Ho_Chi_Minh \
    CONFIG_DIR=/config \
    DATA_DIR=/data \
    PORT=8080

# Cài đặt các gói hệ thống tối thiểu (ca-certificates bắt buộc cho Google Drive HTTPS, tzdata cho múi giờ Cron)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    tzdata \
    curl \
    && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

# Chép binary rclone chính thức đúng kiến trúc CPU (arm64 trên Pi 4 / amd64 trên PC)
COPY --from=rclone-bin /usr/local/bin/rclone /usr/local/bin/rclone

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

RUN mkdir -p /config/sa /config/logs /data

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT}/api/health || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
