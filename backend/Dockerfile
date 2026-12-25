# Retrivex API and worker. The build context is the repository root (see Dockerfile.dockerignore):
# the API reads `bench/results` and the demo seed reads `samples`, both found from the source
# path, so the image keeps the repository layout under /app.
FROM python:3.12-slim AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore \
    UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
RUN pip install --no-cache-dir uv==0.11.5
WORKDIR /app/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --no-cache
COPY backend/alembic.ini ./
COPY backend/src ./src
RUN uv sync --frozen --no-dev --no-cache

FROM python:3.12-slim
ENV PATH=/app/backend/.venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    RETRIVEX_UPLOAD_DIR=/data/uploads
RUN useradd --system --uid 10001 --user-group --no-create-home retrivex \
    && install -d -o 10001 -g 10001 /data /data/uploads
COPY --from=build /app/backend /app/backend
COPY bench /app/bench
COPY samples /app/samples
WORKDIR /app/backend
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=30s --start-interval=2s --retries=6 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health/ready', timeout=4)"]
# One worker process: the sign-in throttle, rate limit and upload slots are kept per process.
# Open event streams would hold a shutdown forever, so it is bounded.
CMD ["sh", "-c", "exec uvicorn retrivex.main:app --host 0.0.0.0 --port 8000 --no-proxy-headers --workers ${RETRIVEX_WEB_CONCURRENCY:-1} --timeout-graceful-shutdown 20"]
