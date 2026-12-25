# Build from the REPOSITORY ROOT so the uv-workspace packages land in the
# image (local-api depends on rules-engine and erpnext-adapter, which are
# not published to PyPI):
#   docker build -f apps/local-api/Dockerfile -t dukkan-local-api:latest .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Africa/Cairo
RUN ln -sf /usr/share/zoneinfo/Africa/Cairo /etc/localtime \
    && echo "Africa/Cairo" > /etc/timezone

WORKDIR /app

COPY packages/rules-engine /packages/rules-engine
COPY packages/erpnext-adapter /packages/erpnext-adapter
COPY apps/local-api/pyproject.toml ./
COPY apps/local-api/src ./src
RUN pip install --no-cache-dir /packages/rules-engine /packages/erpnext-adapter .

RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8100

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8100/health', timeout=2)"

CMD ["uvicorn", "local_api.main:app", "--host", "0.0.0.0", "--port", "8100"]
