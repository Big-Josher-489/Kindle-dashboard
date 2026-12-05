# Server for the e-ink dashboard. Runs anywhere Docker does (x86-64, Raspberry Pi/arm64, NAS).
#   docker compose up -d        (see docker-compose.yml; config.toml and .env are mounted)
FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 KD_VAR_DIR=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY dashboard ./dashboard
COPY fonts ./fonts
COPY kindle ./kindle
COPY config.example.toml ./
RUN useradd --system --uid 10001 dash && mkdir -p /data && chown dash /data
USER dash
EXPOSE 8765
HEALTHCHECK --interval=60s --timeout=5s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=4)" || exit 1
# config.toml must be mounted at /app/config.toml (see docker-compose.yml)
CMD ["python", "-m", "dashboard", "serve"]
