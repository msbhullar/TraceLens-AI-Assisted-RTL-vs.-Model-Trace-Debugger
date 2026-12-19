# TraceLens backend: FastAPI app (and, with another command, the MCP server).
# Build from the repository root so the committed RTL traces are included:
#   docker build -f backend/Dockerfile -t tracelens-backend .
# PYTHON_IMAGE can point at a mirror, e.g. public.ecr.aws/docker/library/python:3.11-slim
ARG PYTHON_IMAGE=python:3.11-slim
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TRACELENS_LABELS=/data/labels.jsonl \
    TRACELENS_RTL_TRACES=/app/rtl/traces

WORKDIR /app/backend
COPY backend/requirements.txt .
RUN pip install -r requirements.txt

COPY backend/ /app/backend/
COPY rtl/traces/ /app/rtl/traces/

RUN useradd --create-home --uid 10001 tracelens \
    && mkdir -p /data && chown tracelens /data
USER tracelens
VOLUME ["/data"]

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
