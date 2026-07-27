FROM python:3.13-slim

RUN pip install --no-cache-dir pytest==8.4.1

WORKDIR /app
COPY data/ /app/data/
RUN mkdir -p /app/output
