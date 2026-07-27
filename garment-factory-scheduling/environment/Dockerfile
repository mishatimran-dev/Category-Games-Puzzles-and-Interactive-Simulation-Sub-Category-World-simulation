FROM python:3.11-slim

# OR-Tools is preinstalled so exact optimization approaches are available
# out of the box; pytest is preinstalled for the verifier.
RUN pip install --no-cache-dir \
    ortools==9.15.6755 \
    pytest==8.4.1 \
    pytest-json-ctrf==0.3.5

WORKDIR /app

COPY data/ /app/data/
