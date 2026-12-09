FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CUTROOM_HOST=0.0.0.0 \
    CUTROOM_PORT=8780 \
    CUTROOM_STATE_DIR=/state \
    CUTROOM_EXPORTS_DIR=/exports \
    CUTROOM_SERVER_MODE=true \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,video,utility

# FFmpeg + DejaVu fonts for crisp burned-in ASS captions
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    fonts-dejavu-core \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY cutroom ./cutroom
COPY web ./web
COPY server.py desktop.py ./

RUN mkdir -p /media /exports /state

EXPOSE 8780

HEALTHCHECK --interval=20s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8780/api/health || exit 1

CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8780"]
