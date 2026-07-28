FROM python:3.11-slim

# ortools is preinstalled so exact optimization is available to the agent out
# of the box; pytest and the CTRF reporter are preinstalled so the verifier
# runs without network access.
RUN pip install --no-cache-dir \
    ortools==9.15.6755 \
    pandas==2.2.3 \
    pytest==8.3.4 \
    pytest-json-ctrf==0.3.5

WORKDIR /app
COPY data /app/data
