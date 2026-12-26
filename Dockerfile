FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends redis-server \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
# Redis runs inside this container (in-memory only); the API starts right after it.
CMD ["sh", "-c", "redis-server --daemonize yes --save '' --appendonly no && exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --no-access-log"]
