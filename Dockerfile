FROM python:3.11-slim

WORKDIR /app

RUN pip install --no-cache-dir \
    "fastapi>=0.111.0" \
    "uvicorn[standard]>=0.29.0" \
    "httpx>=0.27.0" \
    "duckdb>=1.0.0" \
    "pandas>=3.0.3"

# Couche séparée : données DGFiP cachées tant que download_data.py ne change pas
COPY download_data.py ./
RUN python download_data.py

COPY app.py ./
COPY static/ ./static/

EXPOSE 80

CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "80"]
