# steuy-Kundenportal: kleines Image, läuft ohne root, schreibt nur in /daten.
FROM python:3.13-slim AS bau
# Feste Version statt „latest“: Der Bau ist so jedes Mal derselbe
COPY --from=ghcr.io/astral-sh/uv:0.13.4 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --locked --no-dev --no-install-project

FROM python:3.13-slim
ENV PATH="/opt/venv/bin:$PATH" PYTHONUNBUFFERED=1 PORTAL_DATEN=/daten
WORKDIR /app
COPY --from=bau /opt/venv /opt/venv
COPY portal ./portal
RUN useradd --create-home --uid 1000 portal \
    && mkdir -p /daten \
    && chown portal:portal /daten
USER portal
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import sys, urllib.request; sys.exit(urllib.request.urlopen('http://127.0.0.1:8000/gesund', timeout=4).status != 200)"
# Ein Prozess mit Threads: Die Datenbank ist eine Datei (SQLite), und steuy wartet mit einer
# offenen Verbindung auf Ereignisse.
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "1", "--worker-class", "gthread", \
     "--threads", "8", "--timeout", "60", "--no-control-socket", "portal:create_app()"]
