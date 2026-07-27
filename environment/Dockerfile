FROM python:3.11-slim

RUN pip install --no-cache-dir \
    ortools==9.15.6755 \
    pandas==2.2.3 \
    pytest==8.3.4

WORKDIR /app
COPY data /app/data
