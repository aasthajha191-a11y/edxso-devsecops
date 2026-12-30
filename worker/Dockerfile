FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system workergroup && useradd --system --gid workergroup --create-home workeruser

WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY worker/ ./worker/

RUN chown -R workeruser:workergroup /app
USER workeruser

# Worker runs without exposing public ports; metrics HTTP server is bound inside internal docker network only
EXPOSE 9101

CMD ["celery", "-A", "worker.tasks:celery_app", "worker", "--loglevel=INFO", "--queues=video_generation", "--concurrency=4"]
