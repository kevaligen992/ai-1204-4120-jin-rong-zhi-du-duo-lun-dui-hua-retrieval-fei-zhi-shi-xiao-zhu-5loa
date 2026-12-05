FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    POLICY_DB_PATH=/app/data/policy_rag_revoker.db \
    POLICY_CONFIG_PATH=/app/configs/compliance_rag.json

COPY src /app/src
COPY configs /app/configs
COPY sample_data /app/sample_data
COPY tests /app/tests

RUN mkdir -p /app/data

EXPOSE 8000

CMD ["python3", "-m", "policy_rag_revoker.api", "--host", "0.0.0.0", "--port", "8000"]
