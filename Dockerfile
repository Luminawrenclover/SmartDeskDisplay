FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY server/ ./server/

ENV PORT=8000 \
    GATEWAY_BIND=0.0.0.0 \
    SMARTDESK_DATA_DIR=/app/data \
    PYTHONUNBUFFERED=1

VOLUME ["/app/data"]
EXPOSE 8000 18000/udp

CMD ["python3", "server/app.py"]
