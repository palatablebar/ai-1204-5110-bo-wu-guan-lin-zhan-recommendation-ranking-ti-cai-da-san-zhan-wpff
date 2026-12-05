FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    EXHIBIT_RANK_HOST=0.0.0.0 \
    EXHIBIT_RANK_PORT=8000 \
    EXHIBIT_RANK_DB_PATH=/app/runtime/exhibit_feed_rank.db \
    EXHIBIT_RANK_POLICY_CONFIG=/app/configs/museum_rerank_policy.json

WORKDIR /app

COPY pyproject.toml requirements.txt ./
COPY configs ./configs
COPY src ./src
COPY tests ./tests
COPY sample_data ./sample_data

RUN mkdir -p /app/runtime

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

CMD ["python3", "-m", "exhibit_feed_rank.server", "--host", "0.0.0.0", "--port", "8000"]
