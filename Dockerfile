FROM python:3.12-slim

WORKDIR /app

# trickle: userspace bandwidth shaper, used to cap download speed so a large
# pull doesn't saturate the whole LAN (hf_transfer's parallel-connection
# downloader will happily use all available bandwidth otherwise).
RUN apt-get update \
    && apt-get install -y --no-install-recommends trickle \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY hfmirror/ ./hfmirror/

ENV PYTHONUNBUFFERED=1
ENV NAS_PATH=/models
ENV DATA_DIR=/data

EXPOSE 8420

# --workers 1 keeps the in-memory job store in a single process (this is a small
# homelab tool, not a multi-user service). --threads lets it handle the UI polling
# requests concurrently with a background pull job.
CMD ["gunicorn", "--bind", "0.0.0.0:8420", "--workers", "1", "--threads", "4", \
     "--timeout", "0", "hfmirror.app:app"]
