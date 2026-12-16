FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8000 \
    MCP_PUBLIC_HOST=plexrequest.christofferbraun.com

WORKDIR /app

RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin arr

COPY pyproject.toml ./
COPY src ./src
COPY healthcheck.py ./healthcheck.py

RUN pip install --no-cache-dir .

USER arr
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD ["python", "/app/healthcheck.py"]

CMD ["arr-mcp"]

LABEL org.opencontainers.image.source="https://github.com/christofferbraun/arr_truenas" \
      org.opencontainers.image.description="MCP server for requesting movies and series from Sonarr and Radarr"
