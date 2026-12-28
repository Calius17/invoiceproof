FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml alembic.ini ./
RUN mkdir -p app /data/uploads && pip install -e ".[dev]"

ENV OMP_THREAD_LIMIT=1

COPY docker-compose.yml .env.example ./
COPY alembic ./alembic
COPY app ./app
COPY samples ./samples
COPY scripts ./scripts
COPY tests ./tests

EXPOSE 8000

CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
