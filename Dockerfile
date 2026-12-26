FROM node:24-bookworm-slim AS javascript
FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/videodrop
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=javascript /usr/local/bin/node /usr/local/bin/node
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && node --version && ffmpeg -version >/dev/null
FROM runtime AS app
RUN mkdir -p /data && chown 65532:65532 /data
COPY app.py links.py engine.py hosted_youtube.py catalog.py queue_store.py web.py guarded.py ./
COPY static/ static/
USER 65532:65532
CMD ["python","web.py"]
