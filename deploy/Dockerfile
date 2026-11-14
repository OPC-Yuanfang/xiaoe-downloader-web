FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 app \
    && mkdir -p /app /data /downloads \
    && chown app:app /app /data /downloads

WORKDIR /app
COPY --chown=app:app webapp/ ./webapp/
COPY --chown=app:app tools/download_replay.py ./tools/download_replay.py

# The image intentionally uses manual media URLs. Visible official-site login
# requires the desktop installation described in the root README.
USER app
EXPOSE 8765
VOLUME ["/data", "/downloads"]
CMD ["python", "-m", "webapp.server", "--host", "0.0.0.0", "--port", "8765", "--data-dir", "/data", "--output-dir", "/downloads"]
