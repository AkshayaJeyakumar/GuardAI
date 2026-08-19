# ─────────────────────────────────────────────────────────────────────────────
# GuardAI — Dockerfile
# Build:   docker build -t guardai .
# Run:     docker run -p 8000:8000 guardai
# Compose: docker compose up --build
# ─────────────────────────────────────────────────────────────────────────────

# Use the official slim Python 3.12 image as the base.
# 'slim' omits unnecessary build tools, reducing the final image size.
FROM python:3.12-slim

# ── Metadata ──────────────────────────────────────────────────────────────────
LABEL org.opencontainers.image.title="GuardAI"
LABEL org.opencontainers.image.description="Runtime AI action guardrail — PS-3.1"
LABEL org.opencontainers.image.version="1.0.0"

# ── Environment ───────────────────────────────────────────────────────────────
# Prevent Python from writing .pyc files (keeps container clean).
ENV PYTHONDONTWRITEBYTECODE=1
# Prevent Python from buffering stdout/stderr (logs are immediately visible).
ENV PYTHONUNBUFFERED=1

# ── Default runtime configuration (override via docker-compose or -e flags) ──
# Run in mock LLM mode by default — no API key required.
ENV LLM_MODE=mock
# Enable demo reset endpoint by default (safe for evaluation/demo).
ENV DEMO_MODE=true
# Allow the dashboard to be reached from any origin inside the container.
# Override with your real domain in production.
ENV CORS_ORIGINS="http://localhost:8000,http://127.0.0.1:8000"

# ── Working directory ─────────────────────────────────────────────────────────
WORKDIR /app

# ── Install Python dependencies ───────────────────────────────────────────────
# Copy requirements first to leverage Docker layer caching:
# a code change won't invalidate the pip install layer.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ── Copy application source ───────────────────────────────────────────────────
COPY backend/   ./backend/
COPY frontend/  ./frontend/
COPY policies/  ./policies/

# ── Data directory for SQLite ─────────────────────────────────────────────────
# The database is created automatically on first startup (see database.py).
# Mount a host volume here to persist data across container restarts:
#   docker run -v $(pwd)/data:/app/data guardai
RUN mkdir -p /app/data

# ── Expose port ───────────────────────────────────────────────────────────────
EXPOSE 8000

# ── Health check ──────────────────────────────────────────────────────────────
# Docker will mark the container as (un)healthy based on this probe.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" \
  || exit 1

# ── Start the application ─────────────────────────────────────────────────────
# --host 0.0.0.0  : listen on all interfaces (required inside Docker)
# --port 8000     : default port (matches EXPOSE above)
# --workers 1     : single worker for SQLite compatibility
CMD ["python", "-m", "uvicorn", "backend.main:app", \
     "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
