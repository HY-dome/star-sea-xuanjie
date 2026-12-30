FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./
COPY data/v2.6/v2.6_migration_manifest.json ./data/v2.6/v2.6_migration_manifest.json
CMD ["uvicorn","main:app","--host","0.0.0.0","--port","8000"]
