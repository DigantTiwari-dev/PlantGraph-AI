# --- Stage 1: Build React + Vite Frontend (Same-Origin API Mode) ---
FROM node:20-alpine AS frontend-builder

WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm ci

COPY frontend/ ./
# Empty VITE_API_BASE_URL ensures frontend calls /api/* on the same origin
ENV VITE_API_BASE_URL=""
RUN npm run build

# --- Stage 2: FastAPI + Embedded Relate Runtime ---
FROM python:3.12-slim AS runtime

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    RELATE_STORAGE_MODE=file \
    RELATE_DB_PATH=/app/data/plantgraph.rl \
    CHECKPOINT_DB_PATH=/app/data/langgraph_checkpoints.db \
    UPLOAD_DIR=/app/data/uploads \
    SAMPLE_DATA_DIR=/app/sample_data \
    PORT=7860

# Optional local OCR binary so scanned P&ID fallback works out of the box if python libs are installed
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend/ /app/backend/
COPY sample_data/ /app/sample_data/
COPY --from=frontend-builder /app/frontend/dist /app/frontend/dist

RUN mkdir -p /app/data/uploads && chmod -R 777 /app/data

EXPOSE 7860

# Ensure persistent Relate store exists (seeded on fresh ephemeral disk) and run single worker for embedded Relate safety
CMD ["sh", "-c", "mkdir -p /app/data/uploads && python -c \"from app.database.relate_client import relate_client; from scripts.seed_dataset import seed_database; seed_database() if not relate_client.store_exists() else None\" && uvicorn app.main:app --app-dir /app/backend --host 0.0.0.0 --port ${PORT:-7860} --workers 1"]
