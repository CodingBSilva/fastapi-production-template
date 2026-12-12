# =====================================================================
# Stage 1: Build dependencies
# =====================================================================
FROM python:3.12-slim AS builder

WORKDIR /build

# Build tools in case a dependency has to compile native code. They stay in this
# stage and never reach the runtime image.
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Copied on its own so the dependency layer is cached until the pins change,
# not on every source edit.
COPY requirements.txt .

# A virtual environment can be copied into the runtime stage as one folder.
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
RUN pip install --no-cache-dir -r requirements.txt

# =====================================================================
# Stage 2: Production runtime
# =====================================================================
FROM python:3.12-slim AS runner

# No .pyc files (read-only friendly, smaller) and unbuffered output so log
# lines appear immediately instead of when a buffer fills.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    PATH="/opt/venv/bin:$PATH"

# Security: run as a non-root system user (no login shell, no home directory).
RUN groupadd -r appgroup && useradd -r -g appgroup -s /sbin/nologin appuser

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv

COPY --chown=appuser:appgroup app /app/app
COPY --chown=appuser:appgroup gunicorn.conf.py /app/gunicorn.conf.py
COPY --chown=appuser:appgroup healthcheck.py /app/healthcheck.py
COPY --chown=appuser:appgroup entrypoint.sh /app/entrypoint.sh

# Strip Windows line endings (CRLF would break the shebang) and make executable.
RUN sed -i 's/\r$//' /app/entrypoint.sh && chmod +x /app/entrypoint.sh

EXPOSE 8000

USER appuser

# Liveness only: a failing dependency should not mark the container unhealthy.
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD ["python", "/app/healthcheck.py"]

ENTRYPOINT ["/app/entrypoint.sh"]
