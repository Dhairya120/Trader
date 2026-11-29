# Build from the repository root so config/ and data/ are included:
#   docker build -f backend/Dockerfile -t market-terminal-backend .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY backend ./backend
COPY config ./config
COPY data ./data

# Editable install keeps module __file__ paths under /app/backend so repo-root
# config/ and data/ paths (Path(__file__).resolve().parents[2]) stay intact.
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -e ./backend

EXPOSE 5000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT:-5000}/health" || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-5000}"]
