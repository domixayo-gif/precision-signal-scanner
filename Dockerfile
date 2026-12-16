FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 scanner
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=scanner:scanner *.py ./
USER scanner
ENV PYTHONUNBUFFERED=1 LOG_DIR=/app/logs
# Secrets are NOT baked in: pass them at runtime (see .env.example).
CMD ["python", "supervisor.py"]
