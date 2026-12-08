FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

COPY agent/requirements.txt ./agent/requirements.txt
COPY web/requirements.txt ./web/requirements.txt
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r web/requirements.txt

COPY agent/ ./agent/
COPY web/ ./web/
COPY data/ ./data/

EXPOSE 8080

CMD ["sh", "-c", "uvicorn web.server:app --host 0.0.0.0 --port ${PORT:-8080}"]
