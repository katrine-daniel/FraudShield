FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    FRAUDSHIELD_HOST=0.0.0.0 \
    FRAUDSHIELD_DATA_DIR=/data

WORKDIR /app
COPY pyproject.toml README.md ./
COPY fraudshield ./fraudshield
COPY web ./web
RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 fraudshield \
    && mkdir -p /data && chown fraudshield /data

USER fraudshield
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=120s \
  CMD python -c "import urllib.request,json,sys; s=json.load(urllib.request.urlopen('http://127.0.0.1:8000/health'))['status']; sys.exit(0 if s=='ok' else 1)"
CMD ["python", "-m", "fraudshield"]
