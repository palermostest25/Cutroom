FROM python:3.12-slim

# Debian's FFmpeg includes libx264/libx265 AND NVIDIA NVENC/NVDEC (used automatically on T1000/NVIDIA GPUs)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY cutroom ./cutroom
COPY web ./web
COPY server.py desktop.py ./

# World-writable mount points so TrueNAS SCALE `user: "568:568"` (apps) runs cleanly without permission errors
RUN mkdir -p /media /exports /state && chmod 1777 /media /exports /state

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    CUTROOM_HOST=0.0.0.0 \
    CUTROOM_PORT=8780 \
    CUTROOM_MEDIA_DIR=/media \
    CUTROOM_EXPORTS_DIR=/exports \
    CUTROOM_STATE_DIR=/state \
    CUTROOM_SERVER_MODE=true \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,video,utility

EXPOSE 8780
VOLUME ["/state"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('CUTROOM_PORT', '8780'), timeout=4)"]

CMD ["python", "server.py"]
